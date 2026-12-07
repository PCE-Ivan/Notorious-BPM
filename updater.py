"""In-app updates: download the newest GitHub release, check it, swap it in.

The flow, and why each step is there:

  1. download   -- the release's .dmg, streamed to the app data folder, with
                   its SHA-256 checked against the digest GitHub publishes for
                   every release asset (skipped only if GitHub gave none).
  2. extract    -- the .app copied out of the mounted .dmg into a staging
                   folder: a complete new app, never a half-patched old one
                   (Apple's own advice for self-updating apps).
  3. verify     -- the staged app's code signature must check out AND satisfy
                   the running app's own designated requirement, i.e. it was
                   signed by the same certificate. A tampered or foreign
                   download is refused even if its checksum matched.
                   Same signer also means macOS keeps the folder permissions
                   it granted (see build_macos.sh's signing notes).
  4. install    -- a small shell script, started just before the app quits,
                   waits for this process to exit, moves the old app aside,
                   moves the new one into its place and opens it. If macOS
                   refuses the move (its "App Management" protection can ask
                   once, the first time), the old app goes straight back and
                   the downloaded installer is opened in Finder instead.
  5. report     -- the script leaves a one-line status file; the relaunched
                   app reads it once and says how the update went.

Only the frozen macOS app updates itself. Run from source (or anywhere the
app's folder isn't writable) the About box keeps offering the release page.
Python 3.9-compatible: the build uses Apple's /usr/bin/python3.
"""
import hashlib
import json
import logging
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import config as jukebox_config
import version as app_version

log = logging.getLogger("jukebox.updater")

USER_AGENT = "Notorious-BPM"


class UpdateError(Exception):
    """A step failed; the message is a sentence meant for the user."""


# ------------------------------------------------------------------ where --
def updates_dir():
    path = os.path.join(jukebox_config.get_app_data_dir(), "updates")
    os.makedirs(path, exist_ok=True)
    return path


def status_path():
    return os.path.join(updates_dir(), "last-install.txt")


def running_bundle():
    """The .app this process runs from, or None (running from source, or
    not on a Mac)."""
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    exe = os.path.realpath(sys.executable)  # .../X.app/Contents/MacOS/X
    bundle = os.path.dirname(os.path.dirname(os.path.dirname(exe)))
    return bundle if bundle.endswith(".app") else None


def install_blocker(bundle=None):
    """Why this copy can't update itself in place, as a sentence -- or None."""
    if sys.platform != "darwin":
        return "Automatic updates are only available in the Mac app."
    bundle = bundle if bundle is not None else running_bundle()
    if not bundle:
        return "This copy is running from source, so it can't replace itself -- download the update instead."
    if bundle.startswith("/Volumes/"):
        return "The app is running straight from the installer disk image -- drag it to Applications first."
    if "/AppTranslocation/" in bundle:
        return ("macOS is running this copy from a temporary location -- move the app to "
                "Applications (or run xattr -cr on it) and reopen it to enable automatic updates.")
    if not os.access(os.path.dirname(bundle), os.W_OK):
        return f"Your account can't write to {os.path.dirname(bundle)} -- download the update instead."
    return None


# --------------------------------------------------------------- release --
def fetch_latest_release(timeout=6):
    """The newest published release, trimmed to what the updater needs."""
    req = urllib.request.Request(app_version.RELEASES_API, headers={
        "Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return {
        "tag": data.get("tag_name") or "",
        "url": data.get("html_url") or app_version.RELEASES_PAGE,
        "notes": (data.get("body") or "")[:4000],
        "asset": pick_dmg_asset(data),
    }


def pick_dmg_asset(release):
    """The release's .dmg asset, or None."""
    for a in release.get("assets") or []:
        name = a.get("name") or ""
        if name.lower().endswith(".dmg") and a.get("browser_download_url"):
            digest = (a.get("digest") or "").lower()
            return {
                "name": name,
                "url": a["browser_download_url"],
                "size": int(a.get("size") or 0),
                "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else None,
            }
    return None


# -------------------------------------------------------------- download --
def download(asset, dest_path, progress=None, opener=urllib.request.urlopen):
    """Streams the asset to dest_path and checks its SHA-256. Returns the
    hex digest. `progress(done_bytes, total_bytes)` is called per chunk
    (it may raise to cancel)."""
    req = urllib.request.Request(asset["url"], headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream"})
    part = dest_path + ".part"
    h = hashlib.sha256()
    done = 0
    try:
        with opener(req, timeout=30) as resp, open(part, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0) or asset.get("size") or 0
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except BaseException:
        _remove_quietly(part)
        raise
    digest = h.hexdigest()
    if asset.get("sha256") and digest != asset["sha256"]:
        _remove_quietly(part)
        raise UpdateError("The download doesn't match the checksum GitHub published for it, so it wasn't installed. Try again later.")
    if asset.get("size") and done != asset["size"]:
        _remove_quietly(part)
        raise UpdateError("The download was cut short. Try again.")
    os.replace(part, dest_path)
    return digest


# --------------------------------------------------------------- extract --
def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace")


def extract_app(dmg_path, dest_dir):
    """Copies the .app out of the disk image into dest_dir; returns its path."""
    mount = tempfile.mkdtemp(prefix="nbpm-update-")
    r = _run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mount, dmg_path])
    if r.returncode != 0:
        _remove_quietly(mount)
        log.warning("hdiutil attach failed: %s", r.stderr.strip())
        raise UpdateError("The downloaded installer couldn't be opened.")
    try:
        apps = sorted(n for n in os.listdir(mount) if n.endswith(".app"))
        if not apps:
            raise UpdateError("The downloaded installer doesn't contain the app.")
        staged = os.path.join(dest_dir, apps[0])
        if os.path.exists(staged):
            shutil.rmtree(staged)
        # ditto keeps the bundle exactly as signed (extended attributes,
        # symlinks inside frameworks) -- a plain copy can break the seal.
        r = _run(["ditto", os.path.join(mount, apps[0]), staged])
        if r.returncode != 0:
            log.warning("ditto failed: %s", r.stderr.strip())
            raise UpdateError("The new version couldn't be copied out of the installer.")
        return staged
    finally:
        _run(["hdiutil", "detach", mount, "-force"])
        _remove_quietly(mount)


# ---------------------------------------------------------------- verify --
def designated_requirement(app_path):
    r = _run(["codesign", "-d", "-r-", app_path])
    for line in (r.stdout + "\n" + r.stderr).splitlines():
        if "designated =>" in line:
            return line.split("designated =>", 1)[1].strip()
    return None


def bundle_info(app_path):
    with open(os.path.join(app_path, "Contents", "Info.plist"), "rb") as f:
        return plistlib.load(f)


def verify_staged(staged, expected_version, current_bundle):
    """Raises UpdateError unless the staged app is intact, signed by the
    same certificate as the running one, the same app, and the version the
    release said it was."""
    r = _run(["codesign", "--verify", "--deep", "--strict", staged])
    if r.returncode != 0:
        log.warning("codesign --verify failed for %s: %s", staged, r.stderr.strip())
        raise UpdateError("The new version's code signature doesn't check out, so it wasn't installed.")
    if current_bundle:
        requirement = designated_requirement(current_bundle)
        if requirement:
            r = _run(["codesign", "--verify", "--deep", "--strict", f"-R={requirement}", staged])
            if r.returncode != 0:
                log.warning("staged app doesn't satisfy %s: %s", requirement, r.stderr.strip())
                raise UpdateError(
                    "The new version isn't signed with the same certificate as this one, so it wasn't "
                    "installed automatically. Download it from the release page instead.")
        if bundle_info(staged).get("CFBundleIdentifier") != bundle_info(current_bundle).get("CFBundleIdentifier"):
            raise UpdateError("The downloaded installer contains a different app, so it wasn't installed.")
    staged_version = str(bundle_info(staged).get("CFBundleShortVersionString") or "")
    if app_version.parse(staged_version) != app_version.parse(expected_version):
        raise UpdateError(f"The installer holds version {staged_version or 'unknown'}, not {expected_version}, so it wasn't installed.")


# --------------------------------------------------------------- install --
INSTALL_SCRIPT = r"""#!/bin/bash
# Written by Notorious B.P.M. to finish an update once the app has quit.
# Args: <pid> <installed .app> <staged .app> <backup .app> <status file> <dmg>
PID="$1"; TARGET="$2"; STAGED="$3"; BACKUP="$4"; STATUS="$5"; DMG="$6"
for _ in $(seq 1 240); do kill -0 "$PID" 2>/dev/null || break; sleep 0.25; done
if kill -0 "$PID" 2>/dev/null; then
  echo "error: the app didn't quit in time, so it wasn't replaced" > "$STATUS"
  open "$DMG"
  exit 1
fi
rm -rf "$BACKUP"
if mv "$TARGET" "$BACKUP" 2>"$STATUS.err"; then
  if mv "$STAGED" "$TARGET" 2>>"$STATUS.err"; then
    xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null
    echo "ok" > "$STATUS"
    open "$TARGET"
    exit 0
  fi
  mv "$BACKUP" "$TARGET"
fi
echo "error: macOS didn't allow the app to be replaced ($(head -c 300 "$STATUS.err" | tr '\n' ' '))" > "$STATUS"
open "$TARGET"
open "$DMG"
"""


def start_install(staged, dmg_path, bundle=None, pid=None, popen=subprocess.Popen):
    """Starts the swap script in the background (it waits for this process
    to exit). The caller then has to make the app quit."""
    bundle = bundle or running_bundle()
    problem = install_blocker(bundle)
    if problem:
        raise UpdateError(problem)
    if not os.path.isdir(staged):
        raise UpdateError("The downloaded update is gone -- check for updates again.")
    folder = updates_dir()
    script = os.path.join(folder, "install-update.sh")
    with open(script, "w") as f:
        f.write(INSTALL_SCRIPT)
    os.chmod(script, 0o755)
    _remove_quietly(status_path())
    backup = os.path.join(folder, "previous", os.path.basename(bundle))
    os.makedirs(os.path.dirname(backup), exist_ok=True)
    popen(
        ["/bin/bash", script, str(pid or os.getpid()), bundle, staged, backup, status_path(), dmg_path],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
    )
    log.info("Update install started: %s -> %s", staged, bundle)


def take_last_install_result():
    """How the last update went ({"ok": bool, "error": str|None, "version":
    str}), read once and then forgotten -- or None if there was none."""
    path = status_path()
    try:
        with open(path) as f:
            line = f.read().strip()
    except OSError:
        return None
    _remove_quietly(path)
    _remove_quietly(path + ".err")
    if line == "ok":
        return {"ok": True, "error": None, "version": app_version.VERSION}
    return {"ok": False, "error": line.split(":", 1)[1].strip() if ":" in line else line, "version": app_version.VERSION}


def clean_old_downloads():
    """After a successful update: drops the per-version download folders
    (installer + leftovers). The previous app stays in previous/ as a
    manual fallback until the next update replaces it."""
    folder = updates_dir()
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if name.startswith("v") and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)


def _remove_quietly(path):
    try:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.remove(path)
    except OSError:
        pass
