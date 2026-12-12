"""Lane 6: updater hardening. Signed releases (#33), pinned packages (#33), rollback restores packages (#31).

Offline: fake http and runner, tmp_path folders, no real processes.
"""
import tempfile
from pathlib import Path

import pytest

from aar_lib import signing
from aar_lib import update_helper as uh

# RFC 8032 section 7.1, TEST 1 to 3: (secret seed, public key, message, signature), all hex.
RFC8032_VECTORS = [
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
     "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
     "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
     "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
     "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
     "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
     "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
]

TEST_SEED = bytes(range(32))


# ---------------------------------------------------------------- 6.1 ed25519 and content digest

@pytest.mark.parametrize("seed,pub,msg,sig", RFC8032_VECTORS)
def test_ed25519_rfc8032_vectors(seed, pub, msg, sig):
    seed_b, pub_b, msg_b, sig_b = (bytes.fromhex(x) for x in (seed, pub, msg, sig))
    assert signing.public_key(seed_b) == pub_b
    assert signing.sign(seed_b, msg_b) == sig_b
    assert signing.verify(pub_b, msg_b, sig_b) is True


def test_verify_rejects_tampered_message():
    seed, pub, msg, sig = (bytes.fromhex(x) for x in RFC8032_VECTORS[2])
    assert signing.verify(pub, msg + b"x", sig) is False
    assert signing.verify(pub, b"\x00\x82", sig) is False
    bad_sig = bytearray(sig)
    bad_sig[5] ^= 1
    assert signing.verify(pub, msg, bytes(bad_sig)) is False
    other_pub = bytes.fromhex(RFC8032_VECTORS[0][1])
    assert signing.verify(other_pub, msg, sig) is False
    # junk input never raises
    assert signing.verify(b"", msg, sig) is False
    assert signing.verify(pub, msg, b"") is False
    assert signing.verify(pub, msg, sig[:32] + b"\xff" * 32) is False      # S >= group order
    assert signing.verify(b"\xff" * 32, msg, sig) is False                 # not a curve point
    assert signing.verify(None, msg, sig) is False
    assert signing.verify(pub, None, sig) is False


def _tree(root: Path, files: dict) -> Path:
    for rel, data in files.items():
        p = root.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def test_manifest_digest_stable_and_order_independent(tmp_path):
    files = {"aar.py": b"print(1)\n", "aar_lib/version.py": b'VERSION = "2.2.0"\n', "b/c/d.txt": b"x"}
    a = _tree(tmp_path / "a", files)
    b = _tree(tmp_path / "b", dict(reversed(list(files.items()))))
    (b / "empty_dir").mkdir()                       # empty folders do not count
    da = signing.manifest_digest(a)
    assert isinstance(da, bytes) and len(da) == 32
    assert da == signing.manifest_digest(a) == signing.manifest_digest(b)
    import hashlib
    lines = b"".join(rel.encode() + b"\0" + hashlib.sha256(data).digest() + b"\n"
                     for rel, data in sorted(files.items()))
    assert da == hashlib.sha256(lines).digest()


def test_manifest_digest_changes_on_any_file_change(tmp_path):
    files = {"aar.py": b"print(1)\n", "aar_lib/version.py": b'VERSION = "2.2.0"\n'}
    base = signing.manifest_digest(_tree(tmp_path / "base", files))
    changed = signing.manifest_digest(_tree(tmp_path / "c1", dict(files, **{"aar.py": b"print(2)\n"})))
    added = signing.manifest_digest(_tree(tmp_path / "c2", dict(files, **{"extra.py": b""})))
    renamed = signing.manifest_digest(_tree(tmp_path / "c3", {"aar2.py": b"print(1)\n",
                                                              "aar_lib/version.py": files["aar_lib/version.py"]}))
    removed = signing.manifest_digest(_tree(tmp_path / "c4", {"aar.py": files["aar.py"]}))
    assert len({base, changed, added, renamed, removed}) == 5


# ---------------------------------------------------------------- 6.2 signing script

import importlib.util
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def load_sign_release():
    spec = importlib.util.spec_from_file_location("sign_release", ROOT / "tools" / "sign_release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RELEASE_FILES = {
    "aar.py": "print('hi')\n",
    "aar_lib/__init__.py": "",
    "aar_lib/version.py": '"""v"""\nVERSION = "2.2.0"\n',
    "requirements.txt": "requests==2.34.2\n",
}


COMMIT = "3f2a9c0d1e4b5a6978877665544332211a0b9c8d"      # git archive puts the commit SHA in the zip comment


def make_release_zip(path: Path, top="ethansheffield-iRacing-AAR-abc123", files=None, extra=None,
                     pub: str | None = "", comment: str | None = COMMIT) -> Path:
    """pub: the RELEASE_PUBLIC_KEY_HEX baked into aar_lib/updater.py inside the zip (None: no updater.py)."""
    files = dict(RELEASE_FILES if files is None else files, **(extra or {}))
    if pub is not None:
        files["aar_lib/updater.py"] = f'"""u"""\nRELEASE_PUBLIC_KEY_HEX = "{pub}"\n'
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        if comment is not None:
            z.comment = comment.encode("ascii")
        if top:
            z.writestr(top + "/", "")
        for member, text in files.items():
            z.writestr((top + "/" if top else "") + member, text)
    return path


def test_sign_release_roundtrip(tmp_path, capsys):
    sr = load_sign_release()
    key = tmp_path / "keys" / "release.key"
    pub_hex = sr.new_key(key)
    assert key.is_file() and len(bytes.fromhex(pub_hex)) == 32
    with pytest.raises(SystemExit):
        sr.new_key(key)                                   # never overwrites a key
    assert signing.public_key(bytes.fromhex(key.read_text().strip())).hex() == pub_hex

    z = make_release_zip(tmp_path / "dl" / "iRacing-AAR-2.2.0.zip", pub=pub_hex)
    sig_path, asset = sr.sign_zip(z, key, COMMIT)
    assert asset == "aar-2.2.0.sig" and sig_path == z.parent / asset

    sig = bytes.fromhex(sig_path.read_text().strip())
    unpacked = tmp_path / "unpacked"
    with zipfile.ZipFile(z) as zf:
        zf.extractall(unpacked)
    digest = signing.manifest_digest(unpacked / "ethansheffield-iRacing-AAR-abc123")
    assert signing.verify(bytes.fromhex(pub_hex), signing.release_message("2.2.0", False, digest), sig) is True

    # the same files under another top folder (GitHub re-zipped) still verify
    z2 = make_release_zip(tmp_path / "dl2" / "other.zip", top="iRacing-AAR-2.2.0", pub=pub_hex)
    sig2, _ = sr.sign_zip(z2, key, COMMIT[:7])
    assert sig2.read_text().strip() == sig_path.read_text().strip()


def test_sign_release_main_commands(tmp_path, capsys, monkeypatch):
    sr = load_sign_release()
    key = tmp_path / "release.key"
    monkeypatch.setattr(sr, "KEY_FILE", key)
    assert sr.main(["newkey"]) == 0
    pub_hex = signing.public_key(bytes.fromhex(key.read_text().strip())).hex()
    assert pub_hex in capsys.readouterr().out
    z = make_release_zip(tmp_path / "r.zip", pub=pub_hex)
    monkeypatch.setattr(sr, "ZIP_FILE", str(z))
    monkeypatch.setattr(sr, "EXPECTED_COMMIT", COMMIT[:12])
    assert sr.main(["sign"]) == 0
    out = capsys.readouterr().out
    assert COMMIT in out and "aar-2.2.0.sig" in out and (tmp_path / "aar-2.2.0.sig").is_file()
    monkeypatch.setattr(sr, "ZIP_FILE", "")
    assert sr.main(["sign"]) != 0                         # no zip set: clear message, no crash


@pytest.mark.parametrize("baked", ["", "wrong", None])
def test_sign_release_refuses_zip_without_this_key(tmp_path, baked):
    sr = load_sign_release()
    key = tmp_path / "release.key"
    pub_hex = sr.new_key(key)
    if baked == "wrong":
        baked = signing.public_key(b"\x05" * 32).hex()
    z = make_release_zip(tmp_path / "dl" / "r.zip", pub=baked)
    with pytest.raises(SystemExit) as e:
        sr.sign_zip(z, key, COMMIT)
    assert "RELEASE_PUBLIC_KEY_HEX" in str(e.value) and pub_hex in str(e.value)
    assert not list((tmp_path / "dl").glob("*.sig"))
    ok = make_release_zip(tmp_path / "dl" / "ok.zip", pub=pub_hex.upper())     # case does not matter
    assert sr.sign_zip(ok, key, COMMIT)[0].is_file()


@pytest.mark.parametrize("expected,comment", [
    ("", COMMIT),                                   # EXPECTED_COMMIT not set
    (COMMIT[:6], COMMIT),                           # prefix too short
    ("a" * 40, COMMIT),                             # another commit
    (COMMIT, None),                                 # zip without a commit comment
    (COMMIT, "hello"),                              # comment that is not a SHA
])
def test_sign_release_refuses_unexpected_commit(tmp_path, expected, comment):
    sr = load_sign_release()
    key = tmp_path / "release.key"
    pub_hex = sr.new_key(key)
    z = make_release_zip(tmp_path / "dl" / "r.zip", pub=pub_hex, comment=comment)
    with pytest.raises(SystemExit, match="EXPECTED_COMMIT|commit"):
        sr.sign_zip(z, key, expected)
    assert not list((tmp_path / "dl").glob("*.sig"))


def test_sign_release_accepts_full_sha_or_7_char_prefix(tmp_path):
    sr = load_sign_release()
    key = tmp_path / "release.key"
    z = make_release_zip(tmp_path / "dl" / "r.zip", pub=sr.new_key(key))
    assert sr.zip_commit(z) == COMMIT
    for expected in (COMMIT, COMMIT[:7], COMMIT.upper()):
        assert sr.sign_zip(z, key, expected)[0].is_file()


def test_sign_release_main_prints_commit_even_when_refused(tmp_path, capsys, monkeypatch):
    sr = load_sign_release()
    key = tmp_path / "release.key"
    z = make_release_zip(tmp_path / "r.zip", pub=sr.new_key(key))
    monkeypatch.setattr(sr, "KEY_FILE", key)
    monkeypatch.setattr(sr, "ZIP_FILE", str(z))
    monkeypatch.setattr(sr, "EXPECTED_COMMIT", "")
    assert sr.main(["sign"]) != 0
    out = capsys.readouterr().out
    assert COMMIT in out and "EXPECTED_COMMIT" in out and not (tmp_path / "aar-2.2.0.sig").exists()


# ---------------------------------------------------------------- 6.3 updater verifies before staging

from aar_lib import updater
from aar_lib.updater import UpdateError, stage
from tests.test_w16_updater_stage import TEST_PUB_HEX, TEST_SEED, make_zip, sign_for_test
from tests.test_w16_app_update import FakeHttp as AppHttp, make_core, pending_required_install


def test_stage_refuses_missing_sig(tmp_path):
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError, match="not signed"):
        stage(make_zip(tmp_path), staged, "2.2.0", signature=None, public_key_hex=TEST_PUB_HEX)
    assert not staged.exists()


def test_stage_refuses_bad_sig(tmp_path):
    good = make_zip(tmp_path, name="good.zip")
    sig = sign_for_test(good)
    tampered = make_zip(tmp_path, extra={"aar_lib/evil.py": "import os\n"}, name="bad.zip")
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError, match="not signed"):
        stage(tampered, staged, "2.2.0", signature=sig, public_key_hex=TEST_PUB_HEX)
    assert not staged.exists()
    other_key = signing.public_key(b"\x07" * 32).hex()
    with pytest.raises(UpdateError, match="not signed"):
        stage(good, staged, "2.2.0", signature=sig, public_key_hex=other_key)
    for key in ("", "zz", None):                     # no key pasted in yet: every update refused
        with pytest.raises(UpdateError, match="not signed"):
            stage(good, staged, "2.2.0", signature=sig, public_key_hex=key)
    assert not staged.exists()


def test_stage_accepts_good_sig(tmp_path):
    z = make_zip(tmp_path, top="ethansheffield-iRacing-AAR-abc123")
    out = stage(z, tmp_path / "staged", "2.2.0", signature=sign_for_test(z), public_key_hex=TEST_PUB_HEX)
    assert (out / "aar.py").is_file() and (out / "aar_lib" / "version.py").is_file()


def test_stage_signature_survives_rezip_with_other_top_folder(tmp_path):
    sig = sign_for_test(make_zip(tmp_path, top="iRacing-AAR-2.2.0", name="release-page.zip"))
    z = make_zip(tmp_path, top="ethansheffield-iRacing-AAR-abc123", name="zipball.zip")
    assert (stage(z, tmp_path / "staged", "2.2.0", signature=sig, public_key_hex=TEST_PUB_HEX)
            / "aar.py").is_file()


def test_unsigned_message_is_the_banner_text():
    assert updater.NOT_SIGNED == "This update is not signed, so it was not installed."
    assert updater.RELEASE_PUBLIC_KEY_HEX == "" or len(bytes.fromhex(updater.RELEASE_PUBLIC_KEY_HEX)) == 32


def test_release_info_finds_sig_asset():
    rel = {"tag_name": "v2.2.0", "body": "x", "zipball_url": "z", "html_url": "h",
           "assets": [{"name": "other.txt", "browser_download_url": "https://a/other"},
                      {"name": "aar-2.2.0.sig", "browser_download_url": "https://a/sig"}]}
    assert updater.release_info(rel)["sig_url"] == "https://a/sig"
    assert updater.release_info(dict(rel, assets=[]))["sig_url"] is None
    assert updater.release_info(dict(rel, assets=None))["sig_url"] is None


def test_fetch_signature_caps_size_and_refuses_missing():
    from tests.test_w16_updater_stage import FakeHttp as StreamHttp, FakeResp as StreamResp
    sig = signing.sign(TEST_SEED, b"m")
    http = StreamHttp(StreamResp(200, {}, [sig.hex().encode() + b"\n"]))
    assert updater.fetch_signature("https://a/sig", http, TEST_PUB_HEX) == sig
    with pytest.raises(UpdateError, match="not signed"):
        updater.fetch_signature(None, http, TEST_PUB_HEX)
    with pytest.raises(UpdateError, match="not signed"):
        updater.fetch_signature("https://a/sig", http, "")
    with pytest.raises(UpdateError, match="not signed"):
        updater.fetch_signature("https://a/sig", StreamHttp(StreamResp(200, {}, [b"not hex"])), TEST_PUB_HEX)
    with pytest.raises(UpdateError):
        updater.fetch_signature("https://a/sig", StreamHttp(StreamResp(200, {}, [b"0" * 100_000])), TEST_PUB_HEX)


def test_required_release_unsigned_not_installed(tmp_path):
    c = make_core(tmp_path, http=AppHttp(required=True, signed=False))
    c.run_check()
    st = c.update
    assert st["required"] is True and st["staged"] is False and st["busy"] is None
    assert st["error"] == updater.NOT_SIGNED
    assert "https://z/zip" not in c.http.calls                 # refused before downloading the zip
    assert not (tmp_path / ".update" / "staged").exists() and c.launched == []
    assert pending_required_install(tmp_path, tmp_path / "data", "2.0.0", driving=False) is None


def test_required_release_bad_sig_not_installed(tmp_path):
    c = make_core(tmp_path, http=AppHttp(required=True, sig_for="9.9.9"))   # signature of other contents
    c.run_check()
    st = c.update
    assert st["error"] == updater.NOT_SIGNED and st["staged"] is False
    assert not (tmp_path / ".update" / "staged").exists() and c.launched == []


def test_update_now_unsigned_goes_to_apply_error(tmp_path):
    c = make_core(tmp_path, http=AppHttp(signed=False))
    c.run_check()
    assert c.apply_update() is None
    from tests.test_w16_app_update import wait_for
    assert wait_for(lambda: c.update["busy"] is None and c.update["apply_error"])
    assert c.update["apply_error"] == updater.NOT_SIGNED and c.launched == [] and not c.stop.is_set()


def test_no_public_key_refuses_every_update(tmp_path):
    c = make_core(tmp_path, http=AppHttp(required=True))
    c.release_key = ""
    c.run_check()
    assert c.update["error"] == updater.NOT_SIGNED and c.update["staged"] is False
    assert "https://z/zip" not in c.http.calls


def test_stage_rejects_oversize_uncompressed(tmp_path, monkeypatch):
    assert updater.MAX_UNPACKED_BYTES == 200 * 1024 * 1024
    monkeypatch.setattr(updater, "MAX_UNPACKED_BYTES", 4096)
    z = make_zip(tmp_path, extra={"big.bin": "0" * 5000})      # compresses to a few bytes
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError, match="too large"):
        stage(z, staged, "2.2.0", signature=b"\0" * 64, public_key_hex=TEST_PUB_HEX)
    assert not staged.exists() and not (tmp_path / "staged.extract").exists()


def test_stage_rejects_path_traversal(tmp_path):
    # already refused before this lane (unpack checks every member); kept here with a valid key and sig shape
    z = make_zip(tmp_path, extra={"../evil.py": "boom", "a/../../evil2.py": "boom"})
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError, match="unsafe path"):
        stage(z, staged, "2.2.0", signature=b"\0" * 64, public_key_hex=TEST_PUB_HEX)
    assert not staged.exists() and not (tmp_path / "evil.py").exists() and not (tmp_path / "evil2.py").exists()


def test_banner_shows_why_a_required_update_was_not_staged():
    html = (ROOT / "aar_lib" / "templates" / "app.html").read_text(encoding="utf-8")
    assert "(u.apply_error||(u.required&&!u.staged&&u.error))" in html
    assert "esc(u.apply_error||u.error)" in html


# ---------------------------------------------------------------- 6.4 pinned packages, rollback restores them (#31)

import re

from tests.test_w16_update_helper import Recorder, _apply, _write, app, data, staged  # noqa: F401  fixtures

PINS = {"jinja2": "3.1.6", "numpy": "2.5.5", "pandas": "3.1.2", "pillow": "13.0.0", "pyirsdk": "1.3.7",
        "pytest": "9.2.0", "pyyaml": "6.0.4", "requests": "2.34.2", "scipy": "1.18.1"}


def test_requirements_all_pinned():
    lines = [l.strip() for l in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()]
    lines = [l for l in lines if l and not l.startswith("#")]
    got = {}
    for line in lines:
        m = re.match(r"^([A-Za-z0-9_.-]+)==([0-9][0-9A-Za-z.]*)\s*(;.*)?$", line)
        assert m, f"not pinned with ==: {line}"
        got[m.group(1).lower()] = m.group(2)
        if m.group(1).lower() == "pyirsdk":
            assert m.group(3) and 'sys_platform == "win32"' in m.group(3)      # marker kept
    assert got == PINS


class FileRecorder(Recorder):
    """Recorder that also keeps what <app>/requirements.txt held at each pip call."""

    def __init__(self, app_dir, **kw):
        super().__init__(**kw)
        self.app_dir = app_dir
        self.pip_reqs = []

    def __call__(self, args):
        if "pip" in args:
            self.pip_reqs.append((self.app_dir / "requirements.txt").read_text(encoding="utf-8"))
        return super().__call__(args)


def test_rollback_reinstalls_restored_requirements(app, staged, data):
    _write(staged / "requirements.txt", "requests==2.34.2\nnumpy==2.5.5\n")
    run = FileRecorder(app, version="2.0.0")                    # smoke test fails after pip upgraded packages
    ok, lines = _apply(app, data, run=run)
    assert ok is False and (app / "old_only.py").exists() and not (app / "new_only.py").exists()
    pip = [c for c in run.calls if "pip" in c]
    assert len(pip) == 2
    assert pip[1][1:] == ["-m", "pip", "install", "-r", "requirements.txt", "--quiet"]
    assert run.pip_reqs == ["requests==2.34.2\nnumpy==2.5.5\n", "requests\n"]   # second run: the restored file
    assert any("old packages" in l for l in lines)


def test_rollback_after_failed_pip_reinstalls_old_requirements(app, staged, data):
    _write(staged / "requirements.txt", "requests==2.34.2\nnumpy==2.5.5\n")
    run = FileRecorder(app)
    run.fail_on = None
    first = {"done": False}

    def flaky(args):
        if "pip" in args and not first["done"]:
            first["done"] = True
            run.calls.append(list(args))
            run.pip_reqs.append((app / "requirements.txt").read_text(encoding="utf-8"))
            return 1, ""                                         # pip half upgraded, then failed
        return run(args)
    ok, _ = _apply(app, data, run=flaky)
    assert ok is False and (app / "old_only.py").exists()
    assert run.pip_reqs == ["requests==2.34.2\nnumpy==2.5.5\n", "requests\n"]


def test_rollback_without_requirements_change_runs_no_pip(app, staged, data):
    run = Recorder(version="2.0.0")
    ok, _ = _apply(app, data, run=run)
    assert ok is False and not any("pip" in c for c in run.calls)


def test_rollback_pip_failure_is_reported_but_code_stays_restored(app, staged, data):
    _write(staged / "requirements.txt", "requests==2.34.2\nnumpy==2.5.5\n")
    calls = []

    def run(args):
        calls.append(list(args))
        if "pip" in args:
            return (0, "") if len([c for c in calls if "pip" in c]) == 1 else (1, "")
        return 0, "2.0.0\n"                                      # wrong version: roll back
    lines = []
    ok, error = uh.apply_detail(app, data, "2.0.0", "2.1.0", run, lambda: True, lines.append)
    assert ok is False and (app / "old_only.py").exists() and not (app / "new_only.py").exists()
    assert "still on 2.0.0" in error and "old packages" in error and uh.ROLLBACK_FAILED not in error


def test_release_docs_have_the_signing_steps():
    text = (ROOT / "docs" / "releasing.md").read_text(encoding="utf-8")
    section = text.split("## Publishing a release", 1)[1].split("\n## ", 1)[0]
    for s in ("tools/sign_release.py newkey", "tools/sign_release.py sign", "RELEASE_PUBLIC_KEY_HEX",
              "aar-X.Y.Z.sig", "archive/refs/tags/vX.Y.Z.zip", "This update is not signed",
              "EXPECTED_COMMIT", "REQUIRED = True", "delete the release", "lost or leaked"):
        assert s in section, s
    assert "nothing needs uploading" not in section
    assert chr(0x2014) not in section and chr(0x2013) not in section     # no em or en dashes


# ---------------------------------------------------------------- doctor warns while no release key is set

from aar_lib import doctor
from tests.test_w16_doctor_update import cfg  # noqa: F401,F811  reuse the doctor fixture

KEY_WARN = "Updates are switched off until a release key is set (see Publishing a release in docs/releasing.md)"


def _doctor_rows(cfg, online):
    return {name: (status, detail) for status, name, detail in doctor.run(cfg, online=online)}


@pytest.mark.parametrize("online", [False, True])
def test_doctor_warns_when_release_key_empty(cfg, monkeypatch, online):
    monkeypatch.setattr(updater, "RELEASE_PUBLIC_KEY_HEX", "")
    calls = []
    monkeypatch.setattr(updater, "check", lambda *a, **k: calls.append(a) or {})
    assert _doctor_rows(cfg, online)["Updates"] == ("WARN", KEY_WARN)
    assert calls == []                                    # no GitHub call when nothing could install


def test_doctor_no_key_warning_when_key_set_or_updates_off(cfg, monkeypatch):
    monkeypatch.setattr(updater, "RELEASE_PUBLIC_KEY_HEX", TEST_PUB_HEX)
    assert "Updates" not in _doctor_rows(cfg, False)
    monkeypatch.setattr(updater, "RELEASE_PUBLIC_KEY_HEX", "")
    cfg["UPDATE_CHECK"] = False
    assert "Updates" not in _doctor_rows(cfg, False)


# ---------------------------------------------------------------- security review follow ups (#33)

def test_decompress_rejects_noncanonical_zero_x_with_sign_bit():
    p = 2 ** 255 - 19
    enc = int.to_bytes((p - 1) | (1 << 255), 32, "little")      # y = p - 1 gives x = 0, so sign bit 1 is invalid
    assert signing._decompress(enc) is None
    assert signing._decompress(int.to_bytes(p - 1, 32, "little")) is not None


@pytest.mark.parametrize("bad_key", ["01" + "00" * 31, "00" * 32])
def test_small_order_release_key_refused(tmp_path, bad_key):
    assert signing.valid_public_key(bytes.fromhex(bad_key)) is False
    assert updater.release_key_set(bad_key) is False
    z = make_zip(tmp_path)
    with pytest.raises(UpdateError, match="not signed"):
        stage(z, tmp_path / "staged", "2.2.0", signature=b"\0" * 64, public_key_hex=bad_key)


def test_real_release_key_is_valid():
    assert signing.valid_public_key(bytes.fromhex(TEST_PUB_HEX)) is True
    assert updater.release_key_set(TEST_PUB_HEX) is True


def test_stage_rejects_too_many_entries(tmp_path, monkeypatch):
    assert updater.MAX_ZIP_ENTRIES == 20000
    monkeypatch.setattr(updater, "MAX_ZIP_ENTRIES", 6)
    z = make_zip(tmp_path, extra={f"pad/{i}.txt": "" for i in range(5)})
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError, match="too many files"):
        stage(z, staged, "2.2.0", signature=b"\0" * 64, public_key_hex=TEST_PUB_HEX)
    assert not staged.exists() and not (tmp_path / "staged.extract").exists()


@pytest.mark.parametrize("member", ["aar_lib/x.py:stream", "aar_lib:evil/x.py", "repo-abc/a:b.txt"])
def test_stage_rejects_colon_in_path(tmp_path, member):
    z = make_zip(tmp_path, extra={member: "boom"})
    with pytest.raises(UpdateError, match="unsafe path"):
        stage(z, tmp_path / "staged", "2.2.0", signature=b"\0" * 64, public_key_hex=TEST_PUB_HEX)
    assert not (tmp_path / "staged").exists()


def test_update_urls_must_be_https(tmp_path):
    from tests.test_w16_updater_stage import FakeHttp as StreamHttp, FakeResp as StreamResp, fake_stream
    rel = {"tag_name": "v2.2.0", "body": "x", "zipball_url": "http://api.github.com/z", "html_url": "h",
           "assets": [{"name": "aar-2.2.0.sig", "browser_download_url": "http://a/sig"}]}
    info = updater.release_info(rel)
    assert info["zipball_url"] is None and info["sig_url"] is None
    ok = updater.release_info(dict(rel, zipball_url="https://api.github.com/z",
                                   assets=[{"name": "aar-2.2.0.sig", "browser_download_url": "https://a/sig"}]))
    assert ok["zipball_url"] == "https://api.github.com/z" and ok["sig_url"] == "https://a/sig"

    http = StreamHttp(StreamResp(200, {}, [signing.sign(TEST_SEED, b"m").hex().encode()]))
    with pytest.raises(UpdateError, match="not signed"):
        updater.fetch_signature("http://a/sig", http, TEST_PUB_HEX)
    assert http.calls == []

    plain = fake_stream(total=64 * 1024)
    with pytest.raises(UpdateError, match="https"):
        updater.download("http://u/zip", tmp_path / "d.zip", plain)
    assert plain.calls == [] and not (tmp_path / "d.zip").exists()

    redirected = fake_stream(total=64 * 1024)
    redirected.resp.url = "http://evil/zip"                   # https request redirected to plain http
    with pytest.raises(UpdateError, match="https"):
        updater.download("https://u/zip", tmp_path / "d.zip", redirected)
    assert not (tmp_path / "d.zip").exists() and not list(tmp_path.glob("*.part"))


# ---------------------------------------------------------------- signed version and required flag

def test_release_message_layout():
    d = bytes(range(32))
    assert signing.release_message("2.2.0", True, d) == b"aar-release-v1\n2.2.0\n1\n" + d
    assert signing.release_message("2.2.0", False, d) == b"aar-release-v1\n2.2.0\n0\n" + d
    with pytest.raises(ValueError):
        signing.release_message("2.2.0\n1", False, d)          # a version can never smuggle in a flag


def test_stage_rejects_signature_for_another_version(tmp_path):
    z = make_zip(tmp_path)
    other = sign_for_test(z, version="2.2.1")
    with pytest.raises(UpdateError, match="not signed"):
        stage(z, tmp_path / "staged", "2.2.0", signature=other, public_key_hex=TEST_PUB_HEX)
    assert not (tmp_path / "staged").exists()


def test_stage_records_signed_required_flag(tmp_path):
    z = make_zip(tmp_path)
    staged = tmp_path / "staged"
    stage(z, staged, "2.2.0", signature=sign_for_test(z, required=True), public_key_hex=TEST_PUB_HEX)
    assert updater.staged_required(staged) is True
    stage(z, staged, "2.2.0", signature=sign_for_test(z, required=False), public_key_hex=TEST_PUB_HEX)
    assert updater.staged_required(staged) is False
    stage(z, staged, "2.2.0", signature=sign_for_test(z, required=True), public_key_hex=TEST_PUB_HEX)
    with pytest.raises(UpdateError):
        stage(z, staged, "2.2.0", signature=b"\0" * 64, public_key_hex=TEST_PUB_HEX)
    assert updater.staged_required(staged) is False                  # a failed stage leaves no flag behind


def test_required_notes_without_signed_flag_ask_first(tmp_path):
    c = make_core(tmp_path, http=AppHttp(required=True, signed_required=False))
    c.run_check()
    st = c.update
    assert st["staged"] is True and st["newer"] is True
    assert st["required"] is False                                   # banner asks first
    assert pending_required_install(tmp_path, tmp_path / "data", "2.0.0", driving=False) is None


def test_signed_required_flag_installs_on_launch(tmp_path):
    c = make_core(tmp_path, http=AppHttp(required=True))
    c.run_check()
    assert c.update["staged"] is True and c.update["required"] is True
    assert pending_required_install(tmp_path, tmp_path / "data", "2.0.0", driving=False) == "2.1.0"


def test_sign_release_signs_version_and_required_flag(tmp_path, capsys, monkeypatch):
    sr = load_sign_release()
    assert sr.REQUIRED is False
    key = tmp_path / "release.key"
    pub = sr.new_key(key)
    z = make_release_zip(tmp_path / "dl" / "r.zip", pub=pub)
    with tempfile.TemporaryDirectory() as tmp:
        digest = signing.manifest_digest(updater.unpack(z, Path(tmp) / "x"))
    for required in (False, True):
        sig = bytes.fromhex(sr.sign_zip(z, key, COMMIT, required=required)[0].read_text().strip())
        pk = bytes.fromhex(pub)
        assert signing.verify(pk, signing.release_message("2.2.0", required, digest), sig) is True
        assert signing.verify(pk, signing.release_message("2.2.0", not required, digest), sig) is False
    monkeypatch.setattr(sr, "KEY_FILE", key)
    monkeypatch.setattr(sr, "ZIP_FILE", str(z))
    monkeypatch.setattr(sr, "EXPECTED_COMMIT", COMMIT)
    monkeypatch.setattr(sr, "REQUIRED", True)
    assert sr.main(["sign"]) == 0
    assert "required: yes" in capsys.readouterr().out.lower()


def test_helper_success_clears_signed_required_flag(app, staged, data):
    _write(app / ".update" / "staged.required", "1\n")
    ok, _ = _apply(app, data)
    assert ok is True and not (app / ".update" / "staged.required").exists()
