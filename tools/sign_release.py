"""Sign an iRacing AAR release so the app's updater will install it.

Settings: edit the two constants below.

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
from pathlib import Path

# ======================================================================== settings, edit these
# Where your secret release key lives. Never put it inside the app folder or in the repo.
KEY_FILE = Path.home() / ".aar-release-key" / "release.key"
# Full path of the release's "Source code (zip)" you downloaded from GitHub, for the sign command.
ZIP_FILE = ""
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


def sign_zip(zip_path: Path, key_file: Path) -> tuple[Path, str]:
    """Sign the files inside zip_path. Writes aar-<version>.sig (hex) next to the zip.
    Returns (sig file, asset name to upload)."""
    zip_path = Path(zip_path)
    seed = _read_seed(key_file)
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
    sig = signing.sign(seed, digest)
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
            out, asset = sign_zip(Path(ZIP_FILE), KEY_FILE)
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
