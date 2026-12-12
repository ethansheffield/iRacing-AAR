"""Sign an iRacing AAR release so the app's updater will install it.

Settings: edit the constants below.

    python tools/sign_release.py newkey   one time: makes your secret release key and prints the public key
    python tools/sign_release.py sign     each release: signs ZIP_FILE and writes aar-<version>.sig next to it

The signature covers the files inside the zip (not the zip bytes), so the GitHub "Source code (zip)" of the
release and the zipball the updater downloads give the same result. Keep KEY_FILE secret and backed up:
anyone with it can sign updates, and without it you cannot sign new ones.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

# ======================================================================== settings, edit these
# Where your secret release key lives. Never put it inside the app folder or in the repo.
KEY_FILE = Path.home() / ".aar-release-key" / "release.key"
# Full path of the release's "Source code (zip)" you downloaded from GitHub, for the sign command.
ZIP_FILE = ""
# The commit SHA you pushed and tagged for this release (full, or at least its first 7 characters).
# sign refuses a zip built from any other commit.
EXPECTED_COMMIT = ""
# True only for a required release: friends' apps then install it without asking the next time they open.
# "[required]" in the release notes alone is not enough; the signature must say so too.
REQUIRED = False
# ========================================================================

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aar_lib import signing, updater  # noqa: E402

_KEY_LINE = re.compile(r'^RELEASE_PUBLIC_KEY_HEX\s*=\s*["\']([^"\']*)["\']', re.M)


def baked_key(top: Path) -> str:
    """RELEASE_PUBLIC_KEY_HEX as written in <top>/aar_lib/updater.py, lower case; "" when missing."""
    try:
        m = _KEY_LINE.search((Path(top) / "aar_lib" / "updater.py").read_text(encoding="utf-8"))
    except OSError:
        return ""
    return m.group(1).strip().lower() if m else ""


def new_key(key_file: Path) -> str:
    """Write a new random seed (hex) to key_file and return the public key hex. Never overwrites."""
    key_file = Path(key_file)
    if key_file.exists():
        raise SystemExit(f"{key_file} already exists; not overwriting your release key.")
    key_file.parent.mkdir(parents=True, exist_ok=True)
    seed = os.urandom(32)
    with open(key_file, "x", encoding="ascii") as f:
        f.write(seed.hex() + "\n")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return signing.public_key(seed).hex()


def _read_seed(key_file: Path) -> bytes:
    try:
        seed = bytes.fromhex(Path(key_file).read_text(encoding="ascii").strip())
    except (OSError, ValueError) as e:
        raise SystemExit(f"could not read the release key at {key_file} ({type(e).__name__})") from e
    if len(seed) != 32:
        raise SystemExit(f"{key_file} is not a release key (expected 64 hex characters)")
    return seed


def zip_commit(zip_path: Path) -> str:
    """The commit SHA GitHub (git archive) writes as the zip comment, lower case; "" when there is none."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            comment = zf.comment.decode("ascii", "replace").strip().lower()
    except (OSError, zipfile.BadZipFile):
        return ""
    return comment if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", comment) else ""


def check_commit(zip_path: Path, expected_commit: str) -> str:
    """The zip's commit when it matches expected_commit (full SHA or a prefix of at least 7). Else SystemExit."""
    expected = (expected_commit or "").strip().lower()
    if len(expected) < 7 or not re.fullmatch(r"[0-9a-f]+", expected):
        raise SystemExit("Not signed: set EXPECTED_COMMIT at the top of tools/sign_release.py to the commit SHA you "
                         "pushed for this release (at least 7 characters).")
    got = zip_commit(zip_path)
    if not got:
        raise SystemExit(f"Not signed: {zip_path} carries no commit SHA in its zip comment. Download the zip from "
                         f"GitHub (archive/refs/tags/vX.Y.Z.zip) instead of making it yourself.")
    if not got.startswith(expected):
        raise SystemExit(f"Not signed: the zip is commit {got}, but EXPECTED_COMMIT is {expected}.")
    return got


def sign_zip(zip_path: Path, key_file: Path, expected_commit: str, required: bool = False) -> tuple[Path, str]:
    """Sign the files inside zip_path when it was built from expected_commit and carries this key.
    Writes aar-<version>.sig (hex) next to the zip. Returns (sig file, asset name to upload)."""
    zip_path = Path(zip_path)
    seed = _read_seed(key_file)
    check_commit(zip_path, expected_commit)
    with tempfile.TemporaryDirectory() as tmp:
        top = updater.unpack(zip_path, Path(tmp) / "x")
        version = updater.read_version(top)
        if not version:
            raise SystemExit(f"{zip_path} has no readable VERSION in aar_lib/version.py")
        mine = signing.public_key(seed).hex()
        if baked_key(top) != mine:
            # A release whose updater.py carries another key (or none) would lock every friend out of
            # all later updates once installed, so it is never signed.
            raise SystemExit(f"Not signed: RELEASE_PUBLIC_KEY_HEX in aar_lib/updater.py of this release is not your "
                             f"key. Paste this into it, commit, tag a new release and sign that zip:\n{mine}")
        digest = signing.manifest_digest(top)
    sig = signing.sign(seed, signing.release_message(version, bool(required), digest))
    asset = f"aar-{version}.sig"
    out = zip_path.parent / asset
    out.write_text(sig.hex() + "\n", encoding="ascii")
    return out, asset


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    try:
        if cmd == "newkey":
            pub = new_key(KEY_FILE)
            print(f"Secret key written to {KEY_FILE}. Back it up somewhere safe and never share it.")
            print("Public key (paste into RELEASE_PUBLIC_KEY_HEX in aar_lib/updater.py):")
            print(pub)
            return 0
        if cmd == "sign":
            if not ZIP_FILE:
                print("Set ZIP_FILE at the top of tools/sign_release.py to the downloaded release zip first.")
                return 2
            print(f"Zip commit: {zip_commit(Path(ZIP_FILE)) or 'none (not a GitHub source zip)'}")
            print(f"Required: {'yes' if REQUIRED else 'no'}")
            out, asset = sign_zip(Path(ZIP_FILE), KEY_FILE, EXPECTED_COMMIT, REQUIRED)
            print(f"Wrote {out}")
            print(f"Upload {asset} to the GitHub release as an asset (drag it onto the release's edit page).")
            return 0
    except SystemExit as e:
        print(e)
        return 1
    except updater.UpdateError as e:
        print(f"could not read {ZIP_FILE}: {e}")
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
