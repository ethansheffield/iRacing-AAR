"""Lane 6: updater hardening. Signed releases (#33), pinned packages (#33), rollback restores packages (#31).

Offline: fake http and runner, tmp_path folders, no real processes.
"""
from pathlib import Path

import pytest

from aar_lib import signing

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


def make_release_zip(path: Path, top="ethansheffield-iRacing-AAR-abc123", files=None, extra=None) -> Path:
    files = dict(RELEASE_FILES if files is None else files, **(extra or {}))
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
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

    z = make_release_zip(tmp_path / "dl" / "iRacing-AAR-2.2.0.zip")
    sig_path, asset = sr.sign_zip(z, key)
    assert asset == "aar-2.2.0.sig" and sig_path == z.parent / asset

    sig = bytes.fromhex(sig_path.read_text().strip())
    unpacked = tmp_path / "unpacked"
    with zipfile.ZipFile(z) as zf:
        zf.extractall(unpacked)
    digest = signing.manifest_digest(unpacked / "ethansheffield-iRacing-AAR-abc123")
    assert signing.verify(bytes.fromhex(pub_hex), digest, sig) is True

    # the same files under another top folder (GitHub re-zipped) still verify
    z2 = make_release_zip(tmp_path / "dl2" / "other.zip", top="iRacing-AAR-2.2.0")
    sig2, _ = sr.sign_zip(z2, key)
    assert sig2.read_text().strip() == sig_path.read_text().strip()


def test_sign_release_main_commands(tmp_path, capsys, monkeypatch):
    sr = load_sign_release()
    key = tmp_path / "release.key"
    z = make_release_zip(tmp_path / "r.zip")
    monkeypatch.setattr(sr, "KEY_FILE", key)
    monkeypatch.setattr(sr, "ZIP_FILE", str(z))
    assert sr.main(["newkey"]) == 0
    assert signing.public_key(bytes.fromhex(key.read_text().strip())).hex() in capsys.readouterr().out
    assert sr.main(["sign"]) == 0
    assert "aar-2.2.0.sig" in capsys.readouterr().out and (tmp_path / "aar-2.2.0.sig").is_file()
    monkeypatch.setattr(sr, "ZIP_FILE", "")
    assert sr.main(["sign"]) != 0                         # no zip set: clear message, no crash
