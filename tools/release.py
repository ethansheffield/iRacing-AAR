"""One command release for iRacing AAR: tests, commit, tag, push, signed GitHub draft, then publish when you say y.

    .\\.venv\\Scripts\\python.exe tools\\release.py 2.2.0              make (or continue) release v2.2.0
    .\\.venv\\Scripts\\python.exe tools\\release.py 2.2.0 --publish    only publish the signed draft of v2.2.0

Run it in your git copy of the app on branch main. It needs your release key (tools/sign_release.py newkey) and
GITHUB_RELEASE_TOKEN in your config.py (Documents/iRacing AAR/config.py). If it stops partway, fix what it says and
run the same command again: finished steps (commit, tag, pushes, draft, signature upload) are found and skipped.
It never publishes unless you type y at the last question, and it never moves or deletes a tag.

This is the only script allowed to run git and call the GitHub API (CLAUDE.md, hard rule 1).
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

# ======================================================================== settings, edit these
MAIN_BRANCH = "main"                 # the branch releases are made from
REMOTE = "origin"                    # the git remote that GitHub is
NOTES_EDITOR = "notepad.exe"         # Windows: opened for the release notes (it waits until you close it)
HTTP_TIMEOUT_S = 60                  # per GitHub request
ZIP_MAX_BYTES = 200 * 1024 * 1024    # largest source zip it will download for signing
# ========================================================================
# Not settings: where it talks to. Anything else, or anything not https, is refused.
API_BASE = "https://api.github.com"
UPLOAD_HOST = "uploads.github.com"
NOTES_MARKER = "===== Write the release notes ABOVE this line"
NOTES_TEMPLATE = (
    "\n\n"
    f"{NOTES_MARKER}, then save (Ctrl+S) and close Notepad. =====\n"
    "Friends see these notes in the app when the update is offered. Everything from the line above down is ignored.\n"
    "Leave the notes empty to stop without releasing. The terminal asks whether the update is required next.\n"
)

TOOLS_DIR = Path(__file__).resolve().parent
APP_DIR = TOOLS_DIR.parent
for _p in (str(APP_DIR), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import sign_release  # noqa: E402
from aar_lib import updater  # noqa: E402

_VERSION = re.compile(r"\d+\.\d+\.\d+")
_VERSION_LINE = re.compile(rb'^(VERSION\s*=\s*)["\']([^"\']*)["\']', re.M)
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_SHA = re.compile(r"[0-9a-f]{40}")
_DOCTOR_SUMMARY = re.compile(r"^\d+ pass, \d+ warn, \d+ fail\s*$", re.M)


class ReleaseError(Exception):
    pass


@dataclass
class Ctx:
    root: Path                                   # the git copy of the app
    run: Callable[[list], tuple]                 # run(args) -> (returncode, output); git, pytest, doctor, editor
    http: object                                 # requests.Session or a test fake (request() and get())
    ask: Callable[[str], str]
    read_notes: Callable[[], str]
    say: Callable[[str], None]
    token: str
    repo: str                                    # owner/name
    key_file: Path
    python: str = sys.executable
    work_dir: Path | None = None                 # where the zip is downloaded for signing (a temp folder inside)


# ------------------------------------------------------------------ settings

def load_settings(example: Path, user: Path) -> dict:
    """UPDATE_REPO and GITHUB_RELEASE_TOKEN from config.example.py, overridden by config.py when it exists
    (the same fallback aar.py uses). Never creates config.py."""
    cfg: dict = {}
    exec(compile(Path(example).read_text(encoding="utf-8"), str(example), "exec"), cfg)
    if Path(user).is_file():
        exec(compile(Path(user).read_text(encoding="utf-8"), str(user), "exec"), cfg)
    return {"UPDATE_REPO": cfg.get("UPDATE_REPO", ""), "GITHUB_RELEASE_TOKEN": cfg.get("GITHUB_RELEASE_TOKEN", "")}


# ------------------------------------------------------------------ notes

def notes_from_editor_text(text: str) -> str:
    lines = text.replace("\r\n", "\n").split("\n")
    for i, line in enumerate(lines):
        if line.startswith(NOTES_MARKER):
            lines = lines[:i]
            break
    return "\n".join(lines).strip()


def notes_from_stream(stream) -> str:
    lines = []
    for line in stream:
        line = line.rstrip("\r\n")
        if line == ".":
            break
        lines.append(line)
    return "\n".join(lines).strip()


def notes_via_editor(run, ask, editor: str = NOTES_EDITOR) -> str:
    """Opens the editor on a template, then waits for Enter: Windows 11 Notepad can hand the file to an
    already open window and return at once, so closing the editor alone is not a reliable signal."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "release-notes.txt"
        path.write_text(NOTES_TEMPLATE, encoding="utf-8")
        print("Notepad opens for the release notes. Write them, save (Ctrl+S) and close it.")
        run([editor, str(path)])
        ask("Press Enter here once the notes are saved... ")
        return notes_from_editor_text(path.read_text(encoding="utf-8-sig", errors="replace"))


def notes_via_stdin() -> str:
    print("Type the release notes. End with a line that has only a dot (.) on it.")
    return notes_from_stream(sys.stdin)


# ------------------------------------------------------------------ git and local checks

def _git(ctx: Ctx, *args: str, what: str | None = None) -> str:
    rc, out = ctx.run(["git", *args])
    if rc != 0:
        raise ReleaseError(f"git {what or args[0]} failed:\n{(out or '').strip()}")
    return out or ""


def _read_version_file(root: Path) -> tuple[bytes, str]:
    data = (Path(root) / "aar_lib" / "version.py").read_bytes()
    m = _VERSION_LINE.search(data)
    if not m:
        raise ReleaseError("aar_lib/version.py has no VERSION line")
    return data, m.group(2).decode("ascii", "replace")


def _write_version(root: Path, data: bytes, version: str) -> None:
    new = _VERSION_LINE.sub(lambda m: m.group(1) + b'"' + version.encode("ascii") + b'"', data, count=1)
    (Path(root) / "aar_lib" / "version.py").write_bytes(new)


def _local_tag(ctx: Ctx, tag: str) -> str:
    rc, out = ctx.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}"])
    return (out or "").strip().lower() if rc == 0 else ""


def _remote_tag(ctx: Ctx, tag: str) -> str:
    """The commit the tag on GitHub points to ("" when there is none). Annotated tags report their ^{} line."""
    out = _git(ctx, "ls-remote", "--tags", REMOTE, f"refs/tags/{tag}", what="ls-remote")
    plain = peeled = ""
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            if parts[1] == f"refs/tags/{tag}^{{}}":
                peeled = parts[0].lower()
            elif parts[1] == f"refs/tags/{tag}":
                plain = parts[0].lower()
    return peeled or plain


def _check_key(ctx: Ctx) -> None:
    key_file = Path(ctx.key_file)
    if not key_file.is_file():
        raise ReleaseError(f"No release key at {key_file}. Make one once with: python tools/sign_release.py newkey")
    try:
        mine = sign_release.signing.public_key(sign_release._read_seed(key_file)).hex()
    except SystemExit as e:
        raise ReleaseError(str(e)) from None
    if sign_release.baked_key(ctx.root) != mine:
        raise ReleaseError("RELEASE_PUBLIC_KEY_HEX in aar_lib/updater.py is not the public key of your release key "
                           f"({key_file}). Paste this into it and commit first:\n{mine}")


def _doctor_problems(output: str) -> list[str]:
    """FAIL lines of doctor, except a missing iRacing telemetry folder (normal on a PC without iRacing)."""
    bad = []
    for line in (output or "").splitlines():
        if not line.startswith("FAIL"):
            continue
        rest = line[4:].strip()
        if rest.startswith("iRacing telemetry") and "no iRacing telemetry folder" in rest:
            continue
        bad.append(line.strip())
    return bad


def _tail(text: str, n: int = 25) -> str:
    return "\n".join((text or "").strip().splitlines()[-n:])


# ------------------------------------------------------------------ GitHub

def _scrub(ctx: Ctx, text: str) -> str:
    text = str(text)
    return text.replace(ctx.token, "***") if ctx.token else text


def _headers(ctx: Ctx, extra: dict | None = None) -> dict:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
         "User-Agent": "iracing-aar-release", "Authorization": f"Bearer {ctx.token}"}
    h.update(extra or {})
    return h


def _check_url(url: str, host: str) -> str:
    parts = urlsplit(url or "")
    if parts.scheme != "https":
        raise ReleaseError(f"Refused a GitHub URL that is not https: {parts.scheme or 'none'}://{parts.netloc}")
    if parts.hostname != host:
        raise ReleaseError(f"Refused a GitHub URL on {parts.hostname}; only {host} is allowed here")
    return url


def _call(ctx: Ctx, what: str, method: str, url: str, ok: tuple, host: str = "api.github.com", **kw):
    _check_url(url, host)
    try:
        resp = ctx.http.request(method, url, headers=_headers(ctx, kw.pop("headers", None)),
                                timeout=HTTP_TIMEOUT_S, **kw)
    except Exception as e:
        raise ReleaseError(f"GitHub {what} failed ({type(e).__name__}). Check your connection and rerun.") from None
    if resp.status_code not in ok:
        msg = ""
        try:
            body = resp.json()
            msg = body.get("message", "") if isinstance(body, dict) else ""
        except Exception:
            pass
        hint = " Check GITHUB_RELEASE_TOKEN (Contents read and write on this repository)." \
            if resp.status_code in (401, 403, 404) else ""
        raise ReleaseError(_scrub(ctx, f"GitHub {what} failed: HTTP {resp.status_code} {msg}".rstrip() + "." + hint))
    return resp


def _api(ctx: Ctx, path: str) -> str:
    return f"{API_BASE}/repos/{ctx.repo}/{path}"


def find_release(ctx: Ctx, tag: str) -> dict | None:
    resp = _call(ctx, "release list", "GET", _api(ctx, "releases"), (200,), params={"per_page": 100})
    for rel in resp.json() or []:
        if isinstance(rel, dict) and rel.get("tag_name") == tag:
            return rel
    return None


def _sig_asset(rel: dict, asset: str) -> dict | None:
    for a in rel.get("assets") or []:
        if isinstance(a, dict) and a.get("name") == asset:
            return a
    return None


def _create_draft(ctx: Ctx, tag: str, body: str) -> dict:
    resp = _call(ctx, "draft release", "POST", _api(ctx, "releases"), (201,),
                 json={"tag_name": tag, "name": tag, "body": body, "draft": True})
    rel = resp.json()
    if not isinstance(rel, dict) or rel.get("draft") is not True:
        raise ReleaseError(f"GitHub created {tag} but it is not a draft. Check the release on GitHub before "
                           f"anything else; nothing more was done.")
    return rel


def _download_zipball(ctx: Ctx, commit: str, dest: Path) -> Path:
    """The source zip of the release commit (by sha, so a tag moved meanwhile cannot change it). The API answers with a redirect; the token is only sent to api.github.com."""
    resp = _call(ctx, "source zip", "GET", _api(ctx, f"zipball/{commit}"), (301, 302, 303, 307, 308),
                 allow_redirects=False)
    location = (resp.headers or {}).get("Location") or ""
    if not location.lower().startswith("https://"):
        raise ReleaseError("Refused the source zip download: GitHub did not redirect to an https URL")
    try:
        return updater.download(location, dest, ctx.http, max_bytes=ZIP_MAX_BYTES, timeout_s=HTTP_TIMEOUT_S)
    except updater.UpdateError as e:
        raise ReleaseError(f"Source zip {e}") from None


def _label(required: bool) -> str:
    return "required=yes" if required else "required=no"


def _upload_sig(ctx: Ctx, rel: dict, sig_path: Path, asset: str, required: bool) -> None:
    base = re.sub(r"\{[^}]*\}$", "", rel.get("upload_url") or "")
    _check_url(base, UPLOAD_HOST)
    _call(ctx, "signature upload", "POST", base, (201,), host=UPLOAD_HOST, params={"name": asset, "label": _label(required)},
          headers={"Content-Type": "application/octet-stream"}, data=Path(sig_path).read_bytes())


def _sign_and_upload(ctx: Ctx, rel: dict, tag: str, version: str, commit: str, required: bool) -> None:
    asset = f"aar-{version}.sig"
    ctx.say(f"Downloading the source zip of {tag} and signing it{' as required' if required else ''}...")
    with tempfile.TemporaryDirectory(dir=ctx.work_dir) as tmp:
        zip_path = _download_zipball(ctx, commit, Path(tmp) / f"aar-{version}-source.zip")
        try:
            sig_path, name = sign_release.sign_zip(zip_path, ctx.key_file, commit, required)
        except SystemExit as e:
            raise ReleaseError(str(e)) from None
        except updater.UpdateError as e:
            raise ReleaseError(f"Could not read the source zip: {e}") from None
        if name != asset:
            raise ReleaseError(f"The source zip of {tag} says version {name[4:-4]}, not {version}")
        _upload_sig(ctx, rel, sig_path, asset, required)
    ctx.say(f"Uploaded {asset}.")


def _publish(ctx: Ctx, rel: dict) -> dict:
    resp = _call(ctx, "publish", "PATCH", _api(ctx, f"releases/{rel['id']}"), (200,), json={"draft": False})
    return resp.json()


# ------------------------------------------------------------------ the release

def _required_body(notes: str, required: bool) -> str:
    # The updater treats the release as required when the first non empty line is exactly the marker.
    return f"{updater.MARKER}\n\n{notes}" if required else notes


def _summary_and_publish(ctx: Ctx, rel: dict, version: str, commit: str) -> int:
    asset = f"aar-{version}.sig"
    a = _sig_asset(rel, asset)
    if not a or a.get("state", "uploaded") != "uploaded":
        raise ReleaseError(f"The draft for v{version} has no uploaded {asset}. Run without --publish to sign it.")
    info = updater.release_info(rel) or {"notes": rel.get("body") or "", "required": False}
    label = a.get("label") or ""
    if label not in (_label(True), _label(False)):
        ctx.say(f"Warning: {asset} has no label saying how it was signed (an older draft); going by the notes, "
                f"which say {'required' if info['required'] else 'not required'}.")
    elif (label == _label(True)) != bool(info["required"]):
        signed = "required" if label == _label(True) else "not required"
        body = "required" if info["required"] else "not required"
        raise ReleaseError(f"The signature was signed as {signed}, but the draft's notes now say {body} "
                           f"({updater.MARKER} at the top or not). Not published. Edit the notes on GitHub back to "
                           f"match, or delete the draft and run the release command again.")
    ctx.say("")
    ctx.say(f"Release v{version}")
    ctx.say(f"  Commit:   {commit or 'unknown'}")
    ctx.say(f"  Required: {'yes' if info['required'] else 'no'}")
    ctx.say(f"  Draft:    {rel.get('html_url')}")
    ctx.say("  Notes:")
    for line in (info["notes"] or "(none)").splitlines():
        ctx.say(f"    {line}")
    if (ctx.ask("Publish now? y/N ") or "").strip().lower() == "y":
        done = _publish(ctx, rel)
        ctx.say(f"Published v{version}: {done.get('html_url') or rel.get('html_url')}")
        return 0
    ctx.say(f"Left as a draft: {rel.get('html_url')}")
    ctx.say(f"To publish later, run: .\\.venv\\Scripts\\python.exe tools\\release.py {version} --publish")
    ctx.say("or open the draft on GitHub and click Publish release.")
    return 0


def _ask_notes(ctx: Ctx) -> tuple[str, bool]:
    notes = (ctx.read_notes() or "").strip()
    if not notes:
        raise ReleaseError("The release notes are empty, so nothing was released.")
    if notes.splitlines()[0].strip() == updater.MARKER:
        raise ReleaseError(f"Do not write {updater.MARKER} in the notes yourself; answer y to the "
                           f"'Required update?' question instead. Nothing was released.")
    required = (ctx.ask("Required update? y/N ") or "").strip().lower() == "y"
    return notes, required


def _prechecks(ctx: Ctx, version: str, tag: str) -> tuple[bool, str, str, str]:
    """Returns (fresh, head, local tag commit, remote tag commit). fresh means the release commit is not made yet."""
    _check_key(ctx)
    branch = _git(ctx, "rev-parse", "--abbrev-ref", "HEAD", what="rev-parse").strip()
    if branch != MAIN_BRANCH:
        raise ReleaseError(f"You are on branch {branch}. Switch to {MAIN_BRANCH} first.")
    if _git(ctx, "status", "--porcelain", what="status").strip():
        raise ReleaseError("The working tree is not clean. Commit or stash your changes first (git status).")
    ctx.say(f"Checking {REMOTE}/{MAIN_BRANCH} (git fetch)...")
    _git(ctx, "fetch", REMOTE, what="fetch")
    counts = _git(ctx, "rev-list", "--left-right", "--count", f"HEAD...{REMOTE}/{MAIN_BRANCH}", what="rev-list").split()
    ahead, behind = int(counts[0]), int(counts[1])
    head = _git(ctx, "rev-parse", "HEAD", what="rev-parse").strip().lower()
    subject = _git(ctx, "log", "-1", "--format=%s", "HEAD", what="log").strip()
    _, current = _read_version_file(ctx.root)
    release_commit = subject == f"Release {tag}" and current == version
    if behind and ahead:
        raise ReleaseError(f"Local {MAIN_BRANCH} and {REMOTE}/{MAIN_BRANCH} have diverged. Sort that out first.")
    if behind:
        raise ReleaseError(f"Local {MAIN_BRANCH} is behind {REMOTE}/{MAIN_BRANCH} by {behind} commit(s). Pull first.")
    if ahead and not (ahead == 1 and release_commit):
        raise ReleaseError(f"Local {MAIN_BRANCH} has {ahead} commit(s) not on {REMOTE}. Push them first.")
    local, remote = _local_tag(ctx, tag), _remote_tag(ctx, tag)
    for where, sha in (("local", local), ("GitHub", remote)):
        if sha and sha != head:
            raise ReleaseError(f"Tag {tag} ({where}) points to a different commit ({sha}) than {MAIN_BRANCH} "
                               f"({head}). Nothing was changed; tags are never moved automatically.")
    if (local or remote) and not release_commit:
        raise ReleaseError(f"Tag {tag} exists but HEAD is not the release commit for it.")
    if not release_commit:
        cur = updater.parse_version(current)
        if cur is None or updater.parse_version(version) <= cur:
            raise ReleaseError(f"Version {version} is not newer than the current version {current}.")
    return not release_commit, head, local, remote


def _release_committed(ctx: Ctx, tag: str) -> bool:
    """True when HEAD already is the release commit (Ctrl+C right after git commit): version.py stays as committed."""
    try:
        rc, out = ctx.run(["git", "log", "-1", "--format=%s", "HEAD"])
    except BaseException:
        return False
    return rc == 0 and (out or "").strip() == f"Release {tag}"


def _run_tests(ctx: Ctx) -> None:
    ctx.say("Running the tests (pytest), this takes a moment...")
    rc, out = ctx.run([ctx.python, "-m", "pytest", "-q"])
    if rc != 0:
        raise ReleaseError(f"pytest failed, nothing was released:\n{_tail(out)}")
    ctx.say("Running doctor --offline...")
    rc, out = ctx.run([ctx.python, "aar.py", "doctor", "--offline"])
    bad = _doctor_problems(out)
    if bad:
        raise ReleaseError("doctor --offline has FAIL lines, nothing was released:\n" + "\n".join(bad))
    has_fail = any(line.startswith("FAIL") for line in (out or "").splitlines())
    if not _DOCTOR_SUMMARY.search(out or "") or (rc != 0 and not has_fail):
        raise ReleaseError(f"doctor --offline did not finish normally (exit code {rc}), nothing was released:\n"
                           f"{_tail(out)}")


def release(version: str, ctx: Ctx, publish_only: bool = False) -> int:
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ReleaseError(f"The version must be X.Y.Z, three numbers (for example 2.2.0), got {version!r}.")
    if not ctx.token:
        raise ReleaseError("GITHUB_RELEASE_TOKEN is empty. Put your fine grained GitHub token in config.py "
                           "(Documents/iRacing AAR/config.py). See Publishing a release in docs/releasing.md.")
    if not _REPO.fullmatch(ctx.repo or ""):
        raise ReleaseError(f"UPDATE_REPO must look like owner/name, got {ctx.repo!r}.")
    tag = f"v{version}"
    if publish_only:
        rel = find_release(ctx, tag)
        if rel is None or not rel.get("draft"):
            raise ReleaseError(f"There is no draft release for {tag} on GitHub to publish.")
        return _summary_and_publish(ctx, rel, version, _remote_tag(ctx, tag))

    fresh, head, local, remote = _prechecks(ctx, version, tag)
    rel = find_release(ctx, tag)
    if rel is not None and not rel.get("draft"):
        raise ReleaseError(f"{tag} is already published on GitHub: {rel.get('html_url')}")

    if fresh:
        original, _ = _read_version_file(ctx.root)
        _write_version(ctx.root, original, version)
        try:
            _run_tests(ctx)
            notes, required = _ask_notes(ctx) if rel is None else (None, None)
            _git(ctx, "commit", "-m", f"Release {tag}", "--", "aar_lib/version.py", what="commit")
        except BaseException:
            if not _release_committed(ctx, tag):
                (Path(ctx.root) / "aar_lib" / "version.py").write_bytes(original)
            raise
        head = _git(ctx, "rev-parse", "HEAD", what="rev-parse").strip().lower()
        ctx.say(f"Committed Release {tag} ({head}).")
    elif rel is None:
        notes, required = _ask_notes(ctx)

    if not local and not remote:
        _git(ctx, "tag", tag, what="tag")
        local = head
    counts = _git(ctx, "rev-list", "--left-right", "--count", f"HEAD...{REMOTE}/{MAIN_BRANCH}", what="rev-list").split()
    if int(counts[0]):
        _git(ctx, "push", REMOTE, MAIN_BRANCH, what=f"push {REMOTE} {MAIN_BRANCH}")
    if not remote:
        _git(ctx, "push", REMOTE, tag, what=f"push {REMOTE} {tag}")
        ctx.say(f"Pushed {MAIN_BRANCH} and {tag}.")

    if rel is None:
        rel = _create_draft(ctx, tag, _required_body(notes, required))
        ctx.say(f"Draft release created: {rel.get('html_url')}")
    required = bool((updater.release_info(rel) or {}).get("required"))

    asset = f"aar-{version}.sig"
    existing = _sig_asset(rel, asset)
    if existing and existing.get("state", "uploaded") != "uploaded":
        raise ReleaseError(f"{asset} on the draft did not finish uploading. Delete that asset on the draft's edit "
                           f"page on GitHub, then run this again.")
    if not existing:
        _sign_and_upload(ctx, rel, tag, version, head, required)
        rel = find_release(ctx, tag) or rel
    return _summary_and_publish(ctx, rel, version, head)


# ------------------------------------------------------------------ command line

USAGE = ("usage: .\\.venv\\Scripts\\python.exe tools\\release.py X.Y.Z [--publish]\n"
         "  X.Y.Z        make (or continue) that release\n"
         "  --publish    only publish the already signed draft of X.Y.Z")


def cli(argv: list[str], ctx: Ctx) -> int:
    args = [a for a in argv if a != "--publish"]
    if len(args) != 1 or args[0].startswith("-"):
        print(USAGE)
        return 2
    try:
        return release(args[0], ctx, publish_only="--publish" in argv)
    except ReleaseError as e:
        ctx.say("")
        ctx.say(_scrub(ctx, f"Stopped: {e}"))
        return 1
    except KeyboardInterrupt:
        ctx.say("\nStopped (Ctrl+C). Run the same command again to continue.")
        return 1


def _real_run(root: Path):
    def run(args: list) -> tuple[int, str]:
        try:
            if args and args[0] == NOTES_EDITOR:
                return subprocess.run(args, cwd=root).returncode, ""
            p = subprocess.run(args, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
        except OSError as e:
            return 127, f"could not start {args[0]} ({type(e).__name__})"
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    return run


def main(argv: list[str]) -> int:
    import requests
    from aar_lib import paths

    settings = load_settings(APP_DIR / "config.example.py", paths.default_data_dir() / "config.py")
    run = _real_run(APP_DIR)
    read_notes = (lambda: notes_via_editor(run, input)) if sys.platform == "win32" else notes_via_stdin
    ctx = Ctx(root=APP_DIR, run=run, http=requests.Session(), ask=input, read_notes=read_notes, say=print,
              token=str(settings["GITHUB_RELEASE_TOKEN"] or "").strip(), repo=str(settings["UPDATE_REPO"] or ""),
              key_file=sign_release.KEY_FILE)
    return cli(argv, ctx)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
