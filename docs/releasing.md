# Releasing

## Publishing a release

Every release needs a signature file uploaded with it: the app only installs updates signed with your release key,
and refuses anything else with "This update is not signed, so it was not installed." `tools/release.py` does the
whole release in one command, signature included. Run everything below in your git copy of the app, with its venv.

### One time setup

1. Make your release key: `.\.venv\Scripts\python.exe tools/sign_release.py newkey`. It writes your secret key to
   `KEY_FILE` (set at the top of `tools/sign_release.py`, default `%USERPROFILE%\.aar-release-key\release.key`) and
   prints the public key. It refuses to overwrite an existing key. Back the key file up somewhere safe and offline.
   Never commit it or put it in the app folder. Anyone with it can push code to friends' PCs.
   If the key is lost or leaked, make a new one and ship it in a release that every friend installs by hand (unzip, run install.bat);
   their apps will not take an update signed with a new key, and a leaked key must never sign again.
2. Paste the printed public key into `RELEASE_PUBLIC_KEY_HEX = "..."` near the top of `aar_lib/updater.py`, commit
   and push it to main. It ships with the next release. Copies older than that release do not check signatures, so
   they install that one as before; from then on every update must be signed. While the constant is empty, every
   update is refused and the release command stops.
3. Make a GitHub token for the release command. On GitHub: your picture, Settings, Developer settings, Personal
   access tokens, Fine-grained tokens, Generate new token. Repository access: Only select repositories, pick
   `iRacing-AAR`. Repository permissions: Contents, Read and write (Metadata read only is added by itself). Pick an
   expiry you are fine renewing.
4. Put it in your own settings file, `Documents\iRacing AAR\config.py` (not the one in the app folder):
   `GITHUB_RELEASE_TOKEN = "github_pat_..."`. If your config.py is older and has no such line, add it. This file is
   outside the repo and config.py is gitignored, so it is never committed. Never paste the token anywhere else. The
   release command never prints it.

### Each release

```
.\.venv\Scripts\python.exe tools\release.py 2.2.0
```

Use the new version number (three numbers, newer than `VERSION` in `aar_lib/version.py`). It does, in order:

1. Checks: version is `X.Y.Z` and newer; you are on main; the working tree is clean; main equals origin/main after
   `git fetch` (it stops if you are behind or diverged); your release key matches `RELEASE_PUBLIC_KEY_HEX`; the
   token is set. Any failure stops it with a plain message and nothing changed.
2. Sets `VERSION` in `aar_lib/version.py`, runs `pytest` and `aar.py doctor --offline`. If either fails, it puts
   `version.py` back and stops.
3. Opens Notepad for the release notes friends will see. Write them, save, close Notepad and press Enter in the
   terminal. Empty notes stop the release. Then it asks `Required update? y/N`.
4. Commits `aar_lib/version.py` as "Release vX.Y.Z", tags `vX.Y.Z`, pushes main and the tag.
5. Creates a draft release on GitHub with your notes, downloads the source zip of the commit it just pushed (by its
   SHA), checks the zip was built from that commit, signs it and uploads `aar-X.Y.Z.sig` to the draft with the label
   `required=yes` or `required=no`. The zip is deleted afterwards.
6. Shows a summary (version, commit, required, notes, draft link) and asks `Publish now? y/N`. Only `y` publishes.
   If someone edited the draft's notes so `[required]` no longer matches the signature's label, it refuses to
   publish; edit the notes back, or delete the draft and run the command again.
   Anything else leaves the draft; publish it later with
   `.\.venv\Scripts\python.exe tools\release.py 2.2.0 --publish` or by clicking Publish release on the draft.

Do not type `[required]` in the notes yourself; the command refuses that. A required release (answer `y` at step 3) puts `[required]` as the first line of the notes (removed from the notes
friends see) and signs it as required. Both are needed: the notes make the app download it right away, the
signature makes it install without asking the next time the app opens. Use it for database format changes, Garage
61 API changes that would waste requests, or bugs that write bad data. Not for features. Only the newest release's
signature counts: a friend who skipped a required release is asked first about a newer one unless that one is
signed required too, so make the next release required as well when it carries the required change.

If it stops partway (network, a failed push, GitHub error), fix what it says and run the same command again. It
finds what is already done (the release commit, the tag at that commit locally or on GitHub, the draft, an uploaded
`.sig`) and continues from there without doing any step twice. It never moves or deletes a tag: if `vX.Y.Z` already
points to a different commit it stops and you sort that out by hand.

Settings for the command (branch, remote, timeouts) are constants at the top of `tools/release.py`. The repo comes
from `UPDATE_REPO` in your config.py.

### Tests on GitHub

Every push and pull request runs `pytest` on GitHub Actions (Linux, Python 3.13), and a release tag (`v*`) also runs
it on Windows. See the Actions tab of the repository (https://github.com/ethansheffield/iRacing-AAR/actions), or the
check mark or cross next to a commit or tag on GitHub. The workflow is `.github/workflows/tests.yml`; it has read
only access and no secrets, and does not run doctor (there is no iRacing folder there). The release command does
not wait for it, so glance at the tag's run before you publish.

### If the release command stops

You can always finish a release by hand:

1. Set `VERSION` in `aar_lib/version.py`. It must be three numbers (`X.Y.Z`, for example `1.4.0`) and exactly match the tag without the `v` (tag `v1.4.0` means `VERSION = "1.4.0"`). The updater reads the tag as `X.Y.Z` and refuses a download whose `VERSION` differs, so with a mismatch friends never get the release.
2. Commit, tag `vX.Y.Z`, push the commit and the tag.
3. On GitHub, Releases, Draft a new release from that tag, write the notes friends will see, and Save draft (do not publish yet).
4. Download the tag's source zip: `https://github.com/ethansheffield/iRacing-AAR/archive/refs/tags/vX.Y.Z.zip`
   (the same files as the release's "Source code (zip)"; the signature covers the files inside, so either zip works).
5. Set `ZIP_FILE` at the top of `tools/sign_release.py` to that zip's full path, and `EXPECTED_COMMIT` to the commit
   SHA you pushed and tagged in step 2 (copy it from `git log -1` or the commit page; at least 7 characters). Run
   `python tools/sign_release.py sign`. It prints the zip's commit and refuses a zip built from any other commit.
   It writes `aar-X.Y.Z.sig` next to the zip and prints its name.
   It refuses when `RELEASE_PUBLIC_KEY_HEX` in that release's `aar_lib/updater.py` is not your key, because such a
   release would lock friends out of every later update; paste the key it prints, commit and tag again.
6. Drag `aar-X.Y.Z.sig` onto the draft release's assets box, then Publish. If you publish without it, friends see
   the not signed message until you upload the file and their next check (daily, or Check for updates).

For a required release by hand, make the first line of the notes exactly `[required]` and set `REQUIRED = True` at
the top of `tools/sign_release.py` before step 5 (set it back to `False` afterwards).

To pull a bad release, delete the release from GitHub; hiding it (draft or pre release) is not enough, because its `.sig` stays valid and it could be offered again. Then publish a fixed, higher version.

Before sharing a release, test it on a second plain install (unzipped release, run install.bat), because your git copy never updates itself.
