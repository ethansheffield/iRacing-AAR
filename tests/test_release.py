"""tools/release.py: the one command release. Every git, subprocess and GitHub call goes to a fake here;
nothing touches the real repo, the network or the real release key."""
import importlib.util
import io
import sys
import zipfile
from pathlib import Path

import pytest

from aar_lib import signing, updater
from tests.test_w16_updater_stage import TEST_PUB_HEX, TEST_SEED, make_zip

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "github_pat_SECRETtoken1234567890"
REPO = "ethansheffield/iRacing-AAR"
API = f"https://api.github.com/repos/{REPO}"
OLD_SHA = "a" * 40
NEW_SHA = "b" * 40
OTHER_SHA = "c" * 40
PY = "python-under-test"
CODELOAD = "https://codeload.github.com/ethansheffield/iRacing-AAR/legacy.zip/refs/tags/v2.2.0"
VERSION_TEXT = b'"""The one place the app version lives."""\r\nVERSION = "2.1.0"\r\n'
OTHER_PUB_HEX = signing.public_key(bytes(range(1, 33))).hex()


@pytest.fixture(scope="module")
def R():
    spec = importlib.util.spec_from_file_location("release_tool", ROOT / "tools" / "release.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["release_tool"] = mod
    spec.loader.exec_module(mod)
    return mod


class Resp:
    def __init__(self, status=200, body=None, headers=None, chunks=()):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self._chunks = list(chunks)
        self.url = None
        self.text = "" if body is None else repr(body)

    def json(self):
        return self._body

    def iter_content(self, chunk_size=1):
        yield from self._chunks

    def close(self):
        pass


class FakeGit:
    """git, pytest and doctor as one small state machine."""

    def __init__(self, root, events):
        self.root, self.events = root, events
        self.branch, self.dirty = "main", ""
        self.head = self.origin_main = OLD_SHA
        self.ahead = self.behind = 0
        self.subject = "Earlier work"
        self.local_tags, self.remote_tags = {}, {}
        self.pytest_rc = 0
        self.doctor_out = "PASS  Python               3.11\n\n1 pass, 0 warn, 0 fail\n"
        self.doctor_rc = 0
        self.fail_on = None
        self.committed_version = None
        self.interrupt_after_commit = False

    def __call__(self, args):
        a = list(args)
        if a[0] == PY:
            if a[1:] == ["-m", "pytest", "-q"]:
                self.events.append("pytest")
                return self.pytest_rc, ("1 failed" if self.pytest_rc else "5 passed")
            if a[1:] == ["aar.py", "doctor", "--offline"]:
                self.events.append("doctor")
                return self.doctor_rc, self.doctor_out
            raise AssertionError(f"unexpected command {a}")
        assert a[0] == "git", a
        g = a[1:]
        joined = " ".join(g)
        if self.fail_on and joined.startswith(self.fail_on):
            self.events.append("FAILED " + joined)
            return 1, "fatal: simulated failure"
        if g == ["rev-parse", "--abbrev-ref", "HEAD"]:
            return 0, self.branch + "\n"
        if g == ["status", "--porcelain"]:
            return 0, self.dirty
        if g == ["fetch", "origin"]:
            self.events.append("fetch")
            return 0, ""
        if g == ["rev-parse", "HEAD"]:
            return 0, self.head + "\n"
        if g == ["rev-list", "--left-right", "--count", "HEAD...origin/main"]:
            return 0, f"{self.ahead}\t{self.behind}\n"
        if g == ["log", "-1", "--format=%s", "HEAD"]:
            return 0, self.subject + "\n"
        if g[:3] == ["rev-parse", "-q", "--verify"]:
            tag = g[3][len("refs/tags/"):-len("^{commit}")]
            return (0, self.local_tags[tag] + "\n") if tag in self.local_tags else (1, "")
        if g[:3] == ["ls-remote", "--tags", "origin"]:
            tag = g[3][len("refs/tags/"):]
            sha = self.remote_tags.get(tag)
            return 0, (f"{sha}\trefs/tags/{tag}\n" if sha else "")
        if g[:2] == ["commit", "-m"]:
            assert g[2:] == ["Release v2.2.0", "--", "aar_lib/version.py"], g
            self.committed_version = (self.root / "aar_lib" / "version.py").read_bytes()
            self.events.append("commit")
            self.head, self.subject, self.ahead = NEW_SHA, "Release v2.2.0", self.ahead + 1
            if self.interrupt_after_commit:
                raise KeyboardInterrupt
            return 0, ""
        if g == ["tag", "v2.2.0"]:
            self.events.append("tag")
            self.local_tags["v2.2.0"] = self.head
            return 0, ""
        if g == ["push", "origin", "main"]:
            self.events.append("push main")
            self.origin_main, self.ahead = self.head, 0
            return 0, ""
        if g == ["push", "origin", "v2.2.0"]:
            self.events.append("push tag")
            self.remote_tags["v2.2.0"] = self.local_tags["v2.2.0"]
            return 0, ""
        raise AssertionError(f"unexpected git {g}")


class FakeGitHub:
    def __init__(self, events, git, tmp_path):
        self.events, self.git, self.tmp = events, git, tmp_path
        self.releases = []
        self.calls = []
        self.upload_base = "https://uploads.github.com/repos/" + REPO + "/releases/{id}/assets{{?name,label}}"
        self.fail_upload = False
        self.raise_with_token = False
        self.error_body_with_token = False
        self.uploaded = []
        self.create_draft_flag = None

    def _zip_bytes(self):
        path = make_zip(self.tmp, top="ethansheffield-iRacing-AAR-bbbbbbb", version="2.2.0",
                        extra={"aar_lib/updater.py": f'RELEASE_PUBLIC_KEY_HEX = "{TEST_PUB_HEX}"\n'},
                        name="served.zip")
        with zipfile.ZipFile(path, "a") as z:
            z.comment = self.git.remote_tags["v2.2.0"].encode("ascii")
        return path.read_bytes()

    def request(self, method, url, headers=None, json=None, params=None, data=None, timeout=None,
                allow_redirects=True, stream=False):
        self.calls.append((method, url, dict(headers or {}), params))
        if self.raise_with_token:
            raise ConnectionError(f"connection to {url} with Bearer {TOKEN} failed")
        if self.error_body_with_token and method == "POST":
            return Resp(422, {"message": f"Validation Failed for {TOKEN}"})
        if method == "GET" and url == f"{API}/releases":
            return Resp(200, [dict(r, assets=list(r["assets"])) for r in self.releases])
        if method == "POST" and url == f"{API}/releases":
            self.events.append("create draft")
            rid = len(self.releases) + 1
            rel = {"id": rid, "tag_name": json["tag_name"], "name": json["name"], "body": json["body"],
                   "draft": json["draft"] if self.create_draft_flag is None else self.create_draft_flag,
                   "html_url": f"https://github.com/{REPO}/releases/tag/untagged-{rid}",
                   "upload_url": self.upload_base.format(id=rid), "assets": []}
            self.releases.append(rel)
            return Resp(201, dict(rel))
        if method == "GET" and url == f"{API}/zipball/{self.git.remote_tags.get('v2.2.0')}":
            assert allow_redirects is False
            self.events.append("zipball")
            return Resp(302, headers={"Location": CODELOAD})
        if method == "POST" and url.startswith("https://uploads.github.com/"):
            if self.fail_upload:
                self.events.append("FAILED upload")
                return Resp(500, {"message": "Server Error"})
            self.events.append("upload")
            self.uploaded.append((params, data, dict(headers or {})))
            rid = int(url.split("/releases/")[1].split("/")[0])
            rel = next(r for r in self.releases if r["id"] == rid)
            asset = {"name": params["name"], "label": params.get("label"), "state": "uploaded",
                     "browser_download_url": "https://x/" + params["name"]}
            rel["assets"].append(asset)
            return Resp(201, asset)
        if method == "PATCH" and url.startswith(f"{API}/releases/"):
            self.events.append("publish")
            rid = int(url.rsplit("/", 1)[1])
            rel = next(r for r in self.releases if r["id"] == rid)
            rel.update(json)
            return Resp(200, dict(rel))
        raise AssertionError(f"unexpected {method} {url}")

    def get(self, url, timeout=None, headers=None, stream=False):
        self.calls.append(("GET", url, dict(headers or {}), None))
        assert url == CODELOAD
        self.events.append("download")
        return Resp(200, chunks=[self._zip_bytes()])


class Env:
    def __init__(self, R, tmp_path, answers=("n", "y"), notes="Faster report.\n- fixed a bug"):
        self.R = R
        self.root = tmp_path / "repo"
        (self.root / "aar_lib").mkdir(parents=True)
        (self.root / "aar_lib" / "version.py").write_bytes(VERSION_TEXT)
        self.set_key(TEST_PUB_HEX)
        self.key_file = tmp_path / "key" / "release.key"
        self.key_file.parent.mkdir()
        self.key_file.write_text(TEST_SEED.hex() + "\n", encoding="ascii")
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.events = []
        self.said = []
        self.prompts = []
        self.answers = list(answers)
        self.notes = notes
        self.notes_asked = 0
        self.git = FakeGit(self.root, self.events)
        self.gh = FakeGitHub(self.events, self.git, tmp_path)
        self.token = TOKEN

    def set_key(self, hex_key):
        (self.root / "aar_lib" / "updater.py").write_text(f'RELEASE_PUBLIC_KEY_HEX = "{hex_key}"\n', encoding="utf-8")

    def ask(self, prompt):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else ""

    def read_notes(self):
        self.notes_asked += 1
        return self.notes

    def ctx(self):
        return self.R.Ctx(root=self.root, run=self.git, http=self.gh, ask=self.ask, read_notes=self.read_notes,
                          say=self.said.append, token=self.token, repo=REPO, key_file=self.key_file,
                          python=PY, work_dir=self.work)

    def release(self, version="2.2.0", publish_only=False):
        return self.R.release(version, self.ctx(), publish_only=publish_only)

    def cli(self, argv):
        return self.R.cli(argv, self.ctx())

    def version_file(self):
        return (self.root / "aar_lib" / "version.py").read_bytes()

    def mutations(self):
        return [e for e in self.events if e not in ("fetch",)]


@pytest.fixture
def env(R, tmp_path):
    return Env(R, tmp_path)


def stops(env, match, version="2.2.0"):
    with pytest.raises(env.R.ReleaseError, match=match):
        env.release(version)
    assert env.version_file() == VERSION_TEXT
    assert not [e for e in env.events if e in ("commit", "tag", "push main", "push tag", "create draft", "upload",
                                                "publish")]


# ------------------------------------------------------------------ pre-checks

def test_dirty_tree_stops(env):
    env.git.dirty = " M aar.py\n"
    stops(env, "not clean")


def test_not_on_main_stops(env):
    env.git.branch = "feature/x"
    stops(env, "main")


def test_behind_origin_stops(env):
    env.git.behind = 2
    stops(env, "behind")
    assert "fetch" in env.events


def test_diverged_stops(env):
    env.git.ahead, env.git.behind = 1, 1
    stops(env, "diverged")


def test_ahead_with_other_commits_stops(env):
    env.git.ahead = 1
    stops(env, "not on origin")


@pytest.mark.parametrize("version", ["2.1.0", "2.0.9", "1.9.9"])
def test_version_not_newer_stops(env, version):
    stops(env, "newer", version=version)


@pytest.mark.parametrize("version", ["2.2", "v2.2.0", "2.2.0-beta", ""])
def test_version_format_stops(env, version):
    stops(env, "X.Y.Z", version=version)


def test_key_mismatch_stops(env):
    env.set_key(OTHER_PUB_HEX)
    stops(env, "RELEASE_PUBLIC_KEY_HEX")


def test_key_missing_stops(env):
    env.key_file.unlink()
    stops(env, "release key")


def test_no_token_stops(env):
    env.token = ""
    stops(env, "GITHUB_RELEASE_TOKEN")
    assert env.gh.calls == []


# ------------------------------------------------------------------ full run

def test_happy_path_in_order(env):
    env.answers = ["n", "y"]
    assert env.release() == 0
    assert env.events == ["fetch", "pytest", "doctor", "commit", "tag", "push main", "push tag", "create draft",
                          "zipball", "download", "upload", "publish"]
    assert b'VERSION = "2.2.0"\r\n' in env.git.committed_version
    assert env.version_file() == VERSION_TEXT.replace(b"2.1.0", b"2.2.0")
    rel = env.gh.releases[0]
    assert rel["tag_name"] == "v2.2.0" and rel["name"] == "v2.2.0" and rel["draft"] is False
    assert rel["body"] == env.notes.strip()
    assert updater.release_info(rel)["required"] is False
    params, data, headers = env.gh.uploaded[0]
    assert params == {"name": "aar-2.2.0.sig", "label": "required=no"}
    assert headers["Content-Type"] == "application/octet-stream"
    assert list(env.work.iterdir()) == []          # downloaded zip and sig deleted
    assert any("Required update" in p for p in env.prompts) and any("Publish now" in p for p in env.prompts)


def _verifies(env, data, required):
    sig = bytes.fromhex(data.decode("ascii").strip())
    zip_bytes = env.gh._zip_bytes()
    path = env.work.parent / "check.zip"
    path.write_bytes(zip_bytes)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        top = updater.unpack(path, Path(tmp) / "x")
        digest = signing.manifest_digest(top)
    return signing.verify(bytes.fromhex(TEST_PUB_HEX), signing.release_message("2.2.0", required, digest), sig)


def test_signature_not_required_by_default(env):
    env.answers = ["n", "n"]
    env.release()
    assert _verifies(env, env.gh.uploaded[0][1], required=False)
    assert not _verifies(env, env.gh.uploaded[0][1], required=True)


def test_required_release_marks_notes_and_signature(env):
    env.answers = ["y", "y"]
    env.release()
    rel = env.gh.releases[0]
    info = updater.release_info(rel)
    assert info["required"] is True and info["notes"] == env.notes.strip()
    assert rel["body"].startswith("[required]")
    assert _verifies(env, env.gh.uploaded[0][1], required=True)


def test_no_at_publish_prompt_leaves_draft(env):
    env.answers = ["n", "n"]
    assert env.release() == 0
    assert "publish" not in env.events and env.gh.releases[0]["draft"] is True
    text = "\n".join(env.said)
    assert "--publish" in text and env.gh.releases[0]["html_url"] in text


def test_summary_lists_version_commit_required_notes(env):
    env.answers = ["n", "n"]
    env.release()
    text = "\n".join(env.said)
    for part in ("2.2.0", NEW_SHA, "Required: no", "Faster report."):
        assert part in text


def test_zipball_uses_token_only_on_api(env):
    env.answers = ["n", "n"]
    env.release()
    for method, url, headers, _ in env.gh.calls:
        assert url.startswith("https://")
        assert TOKEN not in url
        if url.startswith("https://api.github.com/") or url.startswith("https://uploads.github.com/"):
            assert headers["Authorization"] == f"Bearer {TOKEN}"
        else:
            assert "Authorization" not in headers


# ------------------------------------------------------------------ failures before the commit

def test_pytest_failure_restores_version_file(env):
    env.git.pytest_rc = 1
    stops(env, "pytest")
    assert env.notes_asked == 0


def test_doctor_fail_restores_version_file(env):
    env.git.doctor_rc = 1
    env.git.doctor_out = "FAIL  Database             integrity bad\n\n0 pass, 0 warn, 1 fail\n"
    stops(env, "doctor")


def test_doctor_missing_telemetry_folder_is_allowed(env):
    env.git.doctor_rc = 1
    env.git.doctor_out = ("FAIL  iRacing telemetry    no iRacing telemetry folder at C:/x\n"
                          "WARN  Updates              off\n\n0 pass, 1 warn, 1 fail\n")
    env.answers = ["n", "n"]
    assert env.release() == 0
    assert "commit" in env.events


def test_empty_notes_stop_and_restore(env):
    env.notes = "   \n"
    stops(env, "notes")


# ------------------------------------------------------------------ resume and --publish

def test_resume_after_upload_failure(env):
    env.answers = ["n"]
    env.gh.fail_upload = True
    with pytest.raises(env.R.ReleaseError, match="upload"):
        env.release()
    assert list(env.work.iterdir()) == []
    env.gh.fail_upload = False
    env.events.clear()
    env.answers = ["y"]
    assert env.release() == 0
    assert env.events == ["fetch", "zipball", "download", "upload", "publish"]
    assert env.notes_asked == 1


def test_resume_after_push_failure(env):
    env.answers = ["n"]
    env.git.fail_on = "push origin main"
    with pytest.raises(env.R.ReleaseError, match="push"):
        env.release()
    env.git.fail_on = None
    env.events.clear()
    env.answers = ["n", "n"]
    assert env.release() == 0
    assert env.events == ["fetch", "push main", "push tag", "create draft", "zipball", "download", "upload"]
    assert env.notes_asked == 2


def test_rerun_after_everything_done_publishes_only(env):
    env.answers = ["n", "n"]
    env.release()
    env.events.clear()
    env.answers = ["y"]
    assert env.release() == 0
    assert env.events == ["fetch", "publish"]


def test_tag_at_different_commit_stops(env):
    env.git.remote_tags["v2.2.0"] = OTHER_SHA
    stops(env, "different commit")


def test_local_tag_at_different_commit_stops(env):
    env.git.local_tags["v2.2.0"] = OTHER_SHA
    stops(env, "different commit")


def test_publish_flag_publishes_signed_draft(env):
    env.answers = ["n", "n"]
    env.release()
    env.events.clear()
    env.answers = ["y"]
    assert env.release(publish_only=True) == 0
    assert env.events == ["publish"] and env.gh.releases[0]["draft"] is False


def test_publish_flag_needs_sig_asset(env):
    env.gh.releases.append({"id": 1, "tag_name": "v2.2.0", "name": "v2.2.0", "body": "x", "draft": True,
                            "html_url": "https://github.com/x", "upload_url": env.gh.upload_base.format(id=1),
                            "assets": []})
    env.answers = ["y"]
    with pytest.raises(env.R.ReleaseError, match="aar-2.2.0.sig"):
        env.release(publish_only=True)
    assert "publish" not in env.events


def test_publish_flag_without_draft_stops(env):
    with pytest.raises(env.R.ReleaseError, match="draft"):
        env.release(publish_only=True)


def test_cli_parses_publish_flag(env):
    env.answers = ["n", "n"]
    assert env.cli(["2.2.0"]) == 0
    env.events.clear()
    env.answers = ["y"]
    assert env.cli(["2.2.0", "--publish"]) == 0
    assert env.events == ["publish"]


# ------------------------------------------------------------------ safety

def test_non_https_upload_url_refused(env):
    env.gh.upload_base = "http://uploads.github.com/repos/" + REPO + "/releases/{id}/assets{{?name,label}}"
    with pytest.raises(env.R.ReleaseError, match="https"):
        env.release()
    assert "upload" not in env.events


def test_upload_url_on_other_host_refused(env):
    env.gh.upload_base = "https://evil.example.com/repos/" + REPO + "/releases/{id}/assets{{?name,label}}"
    with pytest.raises(env.R.ReleaseError, match="uploads.github.com"):
        env.release()
    assert "upload" not in env.events


def test_token_never_in_output_on_network_error(env, capsys):
    env.gh.raise_with_token = True
    assert env.cli(["2.2.0"]) == 1
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err + "\n".join(env.said)
    with pytest.raises(env.R.ReleaseError) as e:
        env.release()
    assert TOKEN not in str(e.value) and TOKEN not in repr(e.value)


def test_token_never_in_output_on_github_error(env, capsys):
    env.gh.error_body_with_token = True
    env.answers = ["n", "n"]
    assert env.cli(["2.2.0"]) == 1
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err + "\n".join(env.said)


def test_cli_without_version_shows_usage(env, capsys):
    assert env.cli([]) == 2
    assert "release.py" in capsys.readouterr().out


# ------------------------------------------------------------------ notes and settings

def test_notes_from_editor_text_drops_template(R):
    text = R.NOTES_TEMPLATE.replace("\n", "\r\n")
    assert R.notes_from_editor_text(text) == ""
    assert R.notes_from_editor_text("Line one\r\n\r\nLine two\r\n" + R.NOTES_TEMPLATE) == "Line one\n\nLine two"


def test_notes_from_stdin_stop_at_dot(R):
    assert R.notes_from_stream(io.StringIO("one\ntwo\n.\nignored\n")) == "one\ntwo"


def test_settings_fall_back_to_example(R, tmp_path):
    example = tmp_path / "config.example.py"
    example.write_text('UPDATE_REPO = "a/b"\nGITHUB_RELEASE_TOKEN = ""\n', encoding="utf-8")
    user = tmp_path / "config.py"
    user.write_text('UPDATE_REPO = "c/d"\n', encoding="utf-8")
    assert R.load_settings(example, user) == {"UPDATE_REPO": "c/d", "GITHUB_RELEASE_TOKEN": ""}
    user.write_text('GITHUB_RELEASE_TOKEN = "t"\n', encoding="utf-8")
    assert R.load_settings(example, user)["GITHUB_RELEASE_TOKEN"] == "t"
    user.unlink()
    assert R.load_settings(example, user) == {"UPDATE_REPO": "a/b", "GITHUB_RELEASE_TOKEN": ""}
    assert not user.exists()


def test_example_config_has_empty_release_token():
    text = (ROOT / "config.example.py").read_text(encoding="utf-8")
    assert 'GITHUB_RELEASE_TOKEN = ""' in text


def test_notes_via_editor_waits_for_enter_and_reads_file(R):
    order = []

    def run(args):
        assert args[0] == R.NOTES_EDITOR
        path = Path(args[1])
        assert R.NOTES_MARKER in path.read_text(encoding="utf-8")
        order.append("editor")
        path.write_text("New stuff\r\n" + path.read_text(encoding="utf-8"), encoding="utf-8-sig")
        return 0, ""

    def ask(prompt):
        order.append("enter")
        return ""

    assert R.notes_via_editor(run, ask) == "New stuff"
    assert order == ["editor", "enter"]


def test_real_runner_reports_missing_program(R, tmp_path):
    rc, out = R._real_run(tmp_path)(["definitely-not-a-program-aar"])
    assert rc != 0 and "definitely-not-a-program-aar" in out


# ------------------------------------------------------------------ review fixes

def test_doctor_crash_without_fail_line_stops(env):
    env.git.doctor_rc = 1
    env.git.doctor_out = "Traceback (most recent call last):\n  File aar.py\nImportError: boom\n"
    stops(env, "doctor")


def test_doctor_without_summary_line_stops(env):
    env.git.doctor_rc = 0
    env.git.doctor_out = "PASS  Python               3.11\n"
    stops(env, "doctor")


def test_notes_starting_with_marker_refused(env):
    env.notes = "\n  [required]  \nBig fix"
    stops(env, "Required update")


def test_sig_label_records_required(env):
    env.answers = ["y", "n"]
    env.release()
    assert env.gh.uploaded[0][0] == {"name": "aar-2.2.0.sig", "label": "required=yes"}


def test_publish_refused_when_body_and_label_differ(env):
    env.answers = ["n", "n"]
    env.release()
    env.gh.releases[0]["body"] = "[required]\n\n" + env.gh.releases[0]["body"]
    env.events.clear()
    env.answers = ["y"]
    with pytest.raises(env.R.ReleaseError, match="signed as not required"):
        env.release(publish_only=True)
    with pytest.raises(env.R.ReleaseError, match="signed as not required"):
        env.release()
    assert "publish" not in env.events and env.gh.releases[0]["draft"] is True


def test_old_draft_without_label_warns_and_uses_body(env):
    env.answers = ["n", "n"]
    env.release()
    env.gh.releases[0]["assets"][0]["label"] = None
    env.said.clear()
    env.answers = ["y"]
    assert env.release(publish_only=True) == 0
    assert any("no label" in line for line in env.said)
    assert env.gh.releases[0]["draft"] is False


def test_created_release_not_draft_stops(env):
    env.gh.create_draft_flag = False
    env.answers = ["n", "n"]
    with pytest.raises(env.R.ReleaseError, match="not a draft"):
        env.release()
    assert "upload" not in env.events and "publish" not in env.events


def test_zipball_downloaded_by_commit_sha(env):
    env.answers = ["n", "n"]
    env.release()
    urls = [c[1] for c in env.gh.calls]
    assert f"{API}/zipball/{NEW_SHA}" in urls and f"{API}/zipball/v2.2.0" not in urls


def test_interrupt_after_commit_keeps_version_file(env):
    env.git.interrupt_after_commit = True
    with pytest.raises(KeyboardInterrupt):
        env.release()
    assert b'VERSION = "2.2.0"' in env.version_file()


def test_doctor_nonzero_exit_without_fail_line_stops(env):
    env.git.doctor_rc = 1
    env.git.doctor_out = "PASS  Python               3.11\n\n1 pass, 0 warn, 0 fail\nTraceback: crashed on exit\n"
    stops(env, "doctor")
