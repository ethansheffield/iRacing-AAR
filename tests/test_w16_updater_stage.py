import zipfile
from pathlib import Path

import pytest

import tempfile

from aar_lib import signing, updater
from aar_lib.updater import UpdateError, download

# Test release key (lane 6, #33): stage() refuses anything not signed by the key it is given.
TEST_SEED = bytes(range(32))
TEST_PUB_HEX = signing.public_key(TEST_SEED).hex()


def sign_for_test(zip_path, version: str | None = None, required: bool = False) -> bytes:
    """What tools/sign_release.py would produce for this zip (version read from the zip unless given);
    64 zero bytes when it cannot be unpacked."""
    with tempfile.TemporaryDirectory() as tmp:
        try:
            top = updater.unpack(zip_path, Path(tmp) / "x")
        except UpdateError:
            return b"\0" * 64
        version = version or updater.read_version(top) or "0.0.0"
        return signing.sign(TEST_SEED, signing.release_message(version, required, signing.manifest_digest(top)))


def stage(zip_path, staged_dir, expected_version):
    """updater.stage with a valid signature, so these older tests keep checking what they checked."""
    return updater.stage(zip_path, staged_dir, expected_version,
                         signature=sign_for_test(zip_path, version=expected_version),
                         public_key_hex=TEST_PUB_HEX)


def make_zip(tmp_path, top="repo-abc", version="2.2.0", skip=(), extra=None, name="r.zip"):
    prefix = f"{top}/" if top else ""
    files = {
        "aar.py": "print('hi')\n",
        "aar_lib/__init__.py": "",
        "aar_lib/version.py": f'"""v"""\nVERSION = "{version}"\n',
        "requirements.txt": "requests\n",
    }
    files = {k: v for k, v in files.items() if k not in skip}
    files.update(extra or {})
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as z:
        for member, text in files.items():
            if member.startswith(("/", "..")) or ":" in member:
                z.writestr(member, text)
            else:
                z.writestr(prefix + member, text)
    return path


class FakeResp:
    def __init__(self, status=200, headers=None, chunks=(), raise_after=None):
        self.status_code = status
        self.headers = headers or {}
        self._chunks = list(chunks)
        self._raise_after = raise_after
        self.closed = False

    def iter_content(self, chunk_size=1):
        for i, c in enumerate(self._chunks):
            if self._raise_after is not None and i >= self._raise_after:
                raise ConnectionError("dropped")
            yield c
        if self._raise_after is not None and len(self._chunks) <= self._raise_after:
            raise ConnectionError("dropped")

    def close(self):
        self.closed = True


class FakeHttp:
    def __init__(self, resp):
        self.resp = resp
        self.calls = []

    def get(self, url, timeout=None, headers=None, stream=False):
        self.calls.append((url, timeout, stream))
        return self.resp


def fake_stream(total=0, raise_after=None, status=200, content_length=None, chunk=64 * 1024):
    chunks = [b"x" * chunk for _ in range(total // chunk)]
    if raise_after is not None and not chunks:
        chunks = [b"x" * chunk] * (raise_after + 2)
    headers = {} if content_length is None else {"Content-Length": str(content_length)}
    return FakeHttp(FakeResp(status, headers, chunks, raise_after))


def test_stage_flattens_github_top_folder(tmp_path):
    z = make_zip(tmp_path, top="ethansheffield-iRacing-AAR-abc123", version="2.2.0")
    out = stage(z, tmp_path / "staged", "2.2.0")
    assert out == tmp_path / "staged"
    assert (out / "aar.py").exists() and (out / "aar_lib" / "version.py").exists()
    assert (out / "requirements.txt").exists()


def test_stage_accepts_files_at_top(tmp_path):
    z = make_zip(tmp_path, top=None, version="2.2.0")
    out = stage(z, tmp_path / "staged", "2.2.0")
    assert (out / "aar.py").exists() and (out / "aar_lib" / "version.py").exists()


def test_stage_wipes_previous_staged_dir(tmp_path):
    old = tmp_path / "staged"
    old.mkdir()
    (old / "stale.txt").write_text("x")
    out = stage(make_zip(tmp_path), old, "2.2.0")
    assert not (out / "stale.txt").exists() and (out / "aar.py").exists()


def test_stage_rejects_version_mismatch(tmp_path):
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError, match="version"):
        stage(make_zip(tmp_path, version="2.1.0"), staged, "2.2.0")
    assert not staged.exists()


def test_stage_rejects_missing_files(tmp_path):
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError, match="requirements.txt"):
        stage(make_zip(tmp_path, skip=("requirements.txt",)), staged, "2.2.0")
    assert not staged.exists()


def test_stage_rejects_missing_aar_lib(tmp_path):
    with pytest.raises(UpdateError, match="aar_lib"):
        stage(make_zip(tmp_path, skip=("aar_lib/__init__.py", "aar_lib/version.py")),
              tmp_path / "staged", "2.2.0")


def test_stage_rejects_path_escape(tmp_path):
    z = make_zip(tmp_path, extra={"../evil.py": "boom"})
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError):
        stage(z, staged, "2.2.0")
    assert not staged.exists() and not (tmp_path / "evil.py").exists()


def test_stage_rejects_nested_escape(tmp_path):
    z = make_zip(tmp_path, extra={"a/../../evil.py": "boom"})
    with pytest.raises(UpdateError):
        stage(z, tmp_path / "staged", "2.2.0")
    assert not (tmp_path / "evil.py").exists()


def test_stage_rejects_absolute_member(tmp_path):
    z = make_zip(tmp_path, extra={"/abs.py": "boom"})
    with pytest.raises(UpdateError):
        stage(z, tmp_path / "staged", "2.2.0")


def test_stage_rejects_drive_member(tmp_path):
    z = make_zip(tmp_path, extra={"C:/abs.py": "boom"})
    with pytest.raises(UpdateError):
        stage(z, tmp_path / "staged", "2.2.0")


def test_stage_rejects_bad_zip(tmp_path):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"this is not a zip")
    staged = tmp_path / "staged"
    with pytest.raises(UpdateError):
        stage(bad, staged, "2.2.0")
    assert not staged.exists()


def test_download_writes_file_and_no_part_left(tmp_path):
    http = fake_stream(total=3 * 64 * 1024)
    out = download("https://u", tmp_path / "d.zip", http)
    assert out == tmp_path / "d.zip" and out.stat().st_size == 3 * 64 * 1024
    assert not (tmp_path / "d.part").exists() and not list(tmp_path.glob("*.part"))
    assert http.calls == [("https://u", 60, True)]


def test_download_non_200_raises_with_status(tmp_path):
    with pytest.raises(UpdateError, match="404"):
        download("https://u", tmp_path / "d.zip", fake_stream(status=404))
    assert not (tmp_path / "d.zip").exists() and not list(tmp_path.glob("*.part"))


def test_download_content_length_over_cap_fails_fast(tmp_path):
    http = fake_stream(total=64 * 1024, content_length=60 * 1024 * 1024)
    with pytest.raises(UpdateError):
        download("https://u", tmp_path / "d.zip", http, max_bytes=50 * 1024 * 1024)
    assert not (tmp_path / "d.zip").exists() and not list(tmp_path.glob("*.part"))


def test_download_over_cap_is_removed(tmp_path):
    with pytest.raises(UpdateError):
        download("https://u", tmp_path / "d.zip", fake_stream(60 * 1024 * 1024), max_bytes=50 * 1024 * 1024)
    assert not (tmp_path / "d.zip").exists() and not list(tmp_path.glob("*.part"))


def test_download_connection_drop_is_removed(tmp_path):
    with pytest.raises(UpdateError):
        download("https://u", tmp_path / "d.zip", fake_stream(raise_after=3))
    assert not (tmp_path / "d.zip").exists() and not list(tmp_path.glob("*.part"))
