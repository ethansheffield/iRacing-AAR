"""Release check against GitHub for the auto updater.

Library module: every value (repo, current version, cache path, http client, clock) is an argument.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

from aar_lib import signing

# Ethan's release public key (hex, 64 characters), printed by `python tools/sign_release.py newkey`.
# Empty means every update is refused as not signed.
RELEASE_PUBLIC_KEY_HEX = "fb4a9cb5ec6adc5ba45d2aa74add7cfd324d633b28ea0940f61d28fc8ddf76d0"
NOT_SIGNED = "This update is not signed, so it was not installed."
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
MAX_SIG_BYTES = 4096
MAX_ZIP_ENTRIES = 20000
CHECK_INTERVAL_S = 24 * 3600
TIMEOUT_S = 60
API = "https://api.github.com/repos/{repo}"
MARKER = "[required]"
DEFAULT_RETRY_S = 3600
GOOD_KEYS = ("latest", "newer", "required", "notes", "zipball_url", "html_url", "sig_url")
QUIET_ERRORS = (None, "no public release found")
_TAG = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?$")
STATE_KEYS = ("current", "latest", "newer", "required", "notes", "zipball_url", "html_url", "sig_url",
              "checked_at", "error", "retry_at")


class UpdateError(Exception):
    pass


def _https(url) -> str | None:
    """url when it is an https:// URL, else None. Update downloads never use plain http."""
    return url if isinstance(url, str) and url.lower().startswith("https://") else None


def parse_version(tag: str) -> tuple[int, int, int] | None:
    m = _TAG.match((tag or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def _split_notes(body: str | None) -> tuple[str, bool]:
    lines = (body or "").replace("\r\n", "\n").split("\n")
    for i, line in enumerate(lines):
        if line.strip():
            if line.strip() == MARKER:
                return "\n".join(lines[i + 1:]).strip(), True
            break
    return "\n".join(lines).strip(), False


def release_info(rel: dict) -> dict | None:
    if not isinstance(rel, dict):
        return None
    tag = rel.get("tag_name") or ""
    v = parse_version(tag)
    if v is None:
        return None
    notes, required = _split_notes(rel.get("body"))
    version = "%d.%d.%d" % v
    return {"version": version, "tag": tag, "notes": notes, "required": required,
            "zipball_url": _https(rel.get("zipball_url")), "html_url": rel.get("html_url"),
            "sig_url": _sig_url(rel.get("assets"), version)}


def _sig_url(assets, version: str) -> str | None:
    """Download URL of the release asset aar-<version>.sig, or None."""
    for a in assets if isinstance(assets, list) else []:
        if isinstance(a, dict) and a.get("name") == f"aar-{version}.sig":
            return _https(a.get("browser_download_url"))
    return None


def _read_cache(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _state_of(cache: dict) -> dict:
    return {k: cache.get(k) for k in STATE_KEYS}


def _retry_at(headers, now: float) -> float:
    ra = _num(headers.get("Retry-After"))
    if ra is not None:
        return now + ra
    reset = _num(headers.get("X-RateLimit-Reset"))
    return reset if reset is not None else now + DEFAULT_RETRY_S


class _Failed(Exception):
    def __init__(self, error: str, retry_at: float | None = None):
        super().__init__(error)
        self.error = error
        self.retry_at = retry_at


def _raise_for(resp, now: float):
    status = resp.status_code
    if status in (403, 429):
        raise _Failed("rate limited by GitHub", _retry_at(resp.headers, now))
    raise _Failed(f"GitHub returned HTTP {status}")


def _empty(current: str, now: float) -> dict:
    return {"current": current, "latest": None, "newer": False, "required": False, "notes": "",
            "zipball_url": None, "html_url": None, "sig_url": None, "checked_at": now, "error": None,
            "retry_at": None}


def _get(http, url: str, current: str):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"iracing-aar/{current}"}
    return http.get(url, timeout=TIMEOUT_S, headers=headers, stream=False)


def check(repo: str, current: str, cache_path: Path, http, now: float, force: bool = False) -> dict:
    cache = _read_cache(cache_path)
    retry = _num(cache.get("retry_at"))
    if retry is not None and retry > now:
        return _state_of(cache)
    checked = _num(cache.get("checked_at"))
    if (not force and checked is not None and cache.get("current") == current
            and 0 <= now - checked < CHECK_INTERVAL_S and cache.get("error") in QUIET_ERRORS):
        return _state_of(cache)

    try:
        state = _fetch(repo, current, http, now)
    except _Failed as f:
        state = _failure(cache, current, now, f.error, f.retry_at)
    except Exception as e:  # network, bad JSON: never crash the app
        state = _failure(cache, current, now, f"could not check for updates ({type(e).__name__})", None)

    merged = dict(cache)
    merged.update(state)
    _write_cache(cache_path, merged)
    return state


def _failure(cache: dict, current: str, now: float, error: str, retry_at: float | None) -> dict:
    """A failed check keeps the last good fields (same current) and never shows a partial result."""
    state = _empty(current, now)
    if cache.get("current") == current:
        for k in GOOD_KEYS:
            if k in cache:
                state[k] = cache[k]
        state["newer"] = bool(state["newer"])
        state["required"] = bool(state["required"])
        state["notes"] = state["notes"] or ""
    state["error"] = error
    state["retry_at"] = retry_at
    return state


def _fetch(repo: str, current: str, http, now: float) -> dict:
    state = _empty(current, now)
    resp = _get(http, API.format(repo=repo) + "/releases/latest", current)
    if resp.status_code == 404:
        state["error"] = "no public release found"
    elif resp.status_code != 200:
        _raise_for(resp, now)
    else:
        _fill(state, repo, current, resp.json(), http, now)
    return state


def _fill(state: dict, repo: str, current: str, body, http, now: float) -> None:
    latest = release_info(body)
    cur = parse_version(current)
    if latest is None:
        return
    state["latest"] = latest["version"]
    state["notes"] = latest["notes"]
    state["zipball_url"] = latest["zipball_url"]
    state["html_url"] = latest["html_url"]
    state["sig_url"] = latest["sig_url"]
    lv = parse_version(latest["version"])
    if cur is None or lv <= cur:
        return
    state["newer"] = True
    state["required"] = latest["required"]
    if state["required"]:
        return
    resp = _get(http, API.format(repo=repo) + "/releases?per_page=20", current)
    if resp.status_code != 200:
        _raise_for(resp, now)
    for rel in resp.json() or []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        info = release_info(rel)
        if info is None:
            continue
        v = parse_version(info["version"])
        if info["required"] and cur < v <= lv:
            state["required"] = True
            break


CHUNK = 64 * 1024
REQUIRED_FILES = ("aar.py", "aar_lib", "requirements.txt")
_VERSION_LINE = re.compile(r'^VERSION\s*=\s*["\']([^"\']+)["\']', re.M)


def _drop(path: Path) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


def download(url: str, dest: Path, http, max_bytes: int = 50 * 1024 * 1024, timeout_s: int = 60) -> Path:
    """Stream url to dest in 64 KB chunks via dest.part; the partial file never survives a failure."""
    dest = Path(dest)
    part = dest.with_suffix(".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not _https(url):
        raise UpdateError("download refused: the update URL is not https")
    resp = None
    try:
        resp = http.get(url, timeout=timeout_s, headers={"User-Agent": "iracing-aar"}, stream=True)
        final = getattr(resp, "url", None)
        if isinstance(final, str) and not _https(final):
            raise UpdateError("download refused: redirected to a URL that is not https")
        if resp.status_code != 200:
            raise UpdateError(f"download failed: GitHub returned HTTP {resp.status_code}")
        declared = _num(resp.headers.get("Content-Length"))
        if declared is not None and declared > max_bytes:
            raise UpdateError("download is larger than the allowed size")
        written = 0
        with open(part, "wb") as f:
            for chunk in resp.iter_content(chunk_size=CHUNK):
                if not chunk:
                    continue
                written += len(chunk)
                if written > max_bytes:
                    raise UpdateError("download is larger than the allowed size")
                f.write(chunk)
        os.replace(part, dest)
    except UpdateError:
        _drop(part)
        raise
    except Exception as e:
        _drop(part)
        raise UpdateError(f"download failed ({type(e).__name__})") from e
    finally:
        close = getattr(resp, "close", None)
        if close:
            close()
    return dest


def _safe_parts(name: str) -> tuple[str, ...]:
    norm = name.replace("\\", "/")
    if (not norm or PurePosixPath(norm).is_absolute() or PureWindowsPath(norm).is_absolute()
            or PureWindowsPath(norm).drive):
        raise UpdateError(f"unsafe path in update: {name}")
    parts = tuple(p for p in norm.split("/") if p not in ("", "."))
    if ".." in parts or any(":" in p for p in parts):     # ':' would be a Windows alternate data stream
        raise UpdateError(f"unsafe path in update: {name}")
    return parts


def stage(zip_path: Path, staged_dir: Path, expected_version: str, signature: bytes | None = None,
          public_key_hex: str | None = None) -> Path:
    """Unpack a release zip into staged_dir (app files at its top level) and verify it.

    signature: from fetch_signature(). It must verify with public_key_hex against the unpacked files,
    expected_version and a required flag before anything is staged; otherwise UpdateError(NOT_SIGNED) and
    nothing is staged. The signed required flag is recorded next to staged_dir (see staged_required)."""
    staged_dir = Path(staged_dir)
    work = staged_dir.with_name(staged_dir.name + ".extract")
    marker = _required_marker(staged_dir)
    _drop(marker)
    for d in (staged_dir, work):
        shutil.rmtree(d, ignore_errors=True)
    try:
        if _stage(Path(zip_path), staged_dir, work, expected_version, signature, public_key_hex):
            marker.write_text("1\n", encoding="utf-8")
    except UpdateError:
        shutil.rmtree(staged_dir, ignore_errors=True)
        _drop(marker)
        raise
    except Exception as e:
        shutil.rmtree(staged_dir, ignore_errors=True)
        _drop(marker)
        raise UpdateError(f"could not unpack the update ({type(e).__name__})") from e
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return staged_dir


def fetch_signature(url: str | None, http, public_key_hex: str | None) -> bytes:
    """Download the release's .sig asset (hex, at most MAX_SIG_BYTES) before any zip download.
    No key, no asset or a file that is not a signature raise UpdateError(NOT_SIGNED)."""
    if not _key_bytes(public_key_hex) or not _https(url):
        raise UpdateError(NOT_SIGNED)
    resp = None
    try:
        resp = http.get(url, timeout=TIMEOUT_S, headers={"User-Agent": "iracing-aar"}, stream=True)
        final = getattr(resp, "url", None)
        if isinstance(final, str) and not _https(final):
            raise UpdateError(NOT_SIGNED)
        if resp.status_code != 200:
            raise UpdateError(f"signature download failed: GitHub returned HTTP {resp.status_code}")
        data = b""
        for chunk in resp.iter_content(chunk_size=CHUNK):
            data += chunk or b""
            if len(data) > MAX_SIG_BYTES:
                raise UpdateError(NOT_SIGNED)
    except UpdateError:
        raise
    except Exception as e:
        raise UpdateError(f"signature download failed ({type(e).__name__})") from e
    finally:
        close = getattr(resp, "close", None)
        if close:
            close()
    try:
        sig = bytes.fromhex(data.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        raise UpdateError(NOT_SIGNED) from None
    if len(sig) != 64:
        raise UpdateError(NOT_SIGNED)
    return sig


def release_key_set(public_key_hex: str | None) -> bool:
    """True when public_key_hex is a usable 32 byte ed25519 public key in hex."""
    return _key_bytes(public_key_hex) is not None


def _key_bytes(public_key_hex: str | None) -> bytes | None:
    try:
        key = bytes.fromhex((public_key_hex or "").strip())
    except (TypeError, ValueError, AttributeError):
        return None
    return key if len(key) == 32 and signing.valid_public_key(key) else None


def unpack(zip_path: Path, work: Path) -> Path:
    """Extract a release zip into the new folder work, refusing unsafe paths and more than
    MAX_UNPACKED_BYTES in total. Returns the app folder: work itself, or its single top folder
    (GitHub zipballs). Raises UpdateError."""
    work = Path(work)
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as e:
        raise UpdateError("the downloaded update is not a valid zip file") from e
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise UpdateError("update has too many files")
        all_parts = [_safe_parts(i.filename) for i in infos]
        if sum(max(i.file_size, 0) for i in infos) > MAX_UNPACKED_BYTES:
            raise UpdateError("update is too large when unpacked")
        work.mkdir(parents=True)
        root = work.resolve()
        for info, parts in zip(infos, all_parts):
            if not parts:
                continue
            target = root.joinpath(*parts).resolve()
            if target != root and root not in target.parents:
                raise UpdateError(f"unsafe path in update: {info.filename}")
            if info.is_dir() or info.filename.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    top = work
    children = list(work.iterdir())
    if len(children) == 1 and children[0].is_dir() and not (work / "aar.py").exists():
        top = children[0]
    return top


def read_version(top: Path) -> str | None:
    """VERSION in <top>/aar_lib/version.py, or None when missing or unreadable."""
    try:
        m = _VERSION_LINE.search((Path(top) / "aar_lib" / "version.py").read_text(encoding="utf-8"))
    except OSError:
        return None
    return m.group(1) if m else None


def _required_marker(staged_dir: Path) -> Path:
    return Path(staged_dir).with_name(Path(staged_dir).name + ".required")


def staged_required(staged_dir: Path) -> bool:
    """True when the release staged in staged_dir was signed as required (installs without asking)."""
    return _required_marker(staged_dir).is_file()


def _signed_required(key: bytes | None, version: str, digest: bytes, signature: bytes | None) -> bool | None:
    """The required flag the signature covers (True or False), or None when it verifies with neither."""
    if not key or not signature:
        return None
    for flag in (True, False):
        try:
            msg = signing.release_message(version, flag, digest)
        except ValueError:
            return None
        if signing.verify(key, msg, signature):
            return flag
    return None


def _stage(zip_path: Path, staged_dir: Path, work: Path, expected_version: str, signature: bytes | None,
           public_key_hex: str | None) -> bool:
    """Returns the signed required flag."""
    top = unpack(zip_path, work)
    required = _signed_required(_key_bytes(public_key_hex), expected_version, signing.manifest_digest(top), signature)
    if required is None:
        raise UpdateError(NOT_SIGNED)
    missing = [n for n in REQUIRED_FILES if not (top / n).exists()]
    if missing:
        raise UpdateError("update is missing " + ", ".join(missing))
    version = read_version(top)
    if not version:
        raise UpdateError("update has no readable version in aar_lib/version.py")
    if version != expected_version:
        raise UpdateError(f"update version {version} does not match expected {expected_version}")
    shutil.move(str(top), str(staged_dir))
    return required
