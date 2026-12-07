"""Optional components: the two command-line tools some features need,
installed by the app itself (first-launch setup step, or Tools ▸ Optional
Features…) instead of asking people to set up Homebrew.

  ffmpeg  -- Convert, volume leveling, the radio level meters
  fpcalc  -- (Chromaprint) duplicates by sound, Identify this song, tag
             verification

Both go into the app's own data folder (tools/), never anywhere system-wide.
A copy the user already has (Homebrew etc.) is found first and used as is.

Nothing downloaded runs until it's checked:
  * fpcalc must match the SHA-256 pinned below (GitHub's published digest
    for that exact release asset);
  * ffmpeg must match the checksum file its build server publishes next to
    it, AND carry a valid Apple-issued Developer ID signature by the
    expected developer, AND be able to encode MP3;
  * both must then actually run.
The release workflow re-downloads both and runs these same checks
(`python3 components.py --verify`), so a wrong pin or a changed signer
stops a release instead of shipping a setup step that can't succeed.

Python 3.9-compatible: the Mac build uses Apple's /usr/bin/python3.
"""
import hashlib
import logging
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

import config as jukebox_config

log = logging.getLogger("jukebox.components")

USER_AGENT = "Notorious-BPM"

COMPONENTS = {
    "ffmpeg": {
        "label": "ffmpeg",
        "features": "Convert (FLAC / ALAC / MP3), volume leveling, radio level meters",
        "binary": "ffmpeg",
        "version": "9.1",
        # Martin Riedl's static Apple Silicon builds (ffmpeg.martin-riedl.de):
        # signed, include LAME for MP3. A fixed, versioned URL -- bump it
        # (and run --verify) to move to a newer ffmpeg.
        "url": "https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffmpeg.zip",
        "sha256_url": "https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffmpeg.zip.sha256",
        "sha256": None,
        "signer": "Martin Riedl",
        "approx_mb": 30,
        "needs_encoder": "libmp3lame",
    },
    "fpcalc": {
        "label": "Chromaprint (fpcalc)",
        "features": "Duplicates by sound, Identify this song, tag verification",
        "binary": "fpcalc",
        "version": "1.6.2",
        "url": "https://github.com/acoustid/chromaprint/releases/download/v1.6.2/chromaprint-fpcalc-1.6.2-macos-arm64.tar.gz",
        "sha256_url": None,
        "sha256": "f3bc56cb42d89a01237bb3f3629329e4ec75f7c1b0217acf6e9bf952ac47979b",
        "size": 1322220,
        "signer": None,
        "approx_mb": 2,
        "needs_encoder": None,
    },
}

# Where an installed copy may already be (GUI apps don't get a shell's PATH).
_SYSTEM_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin", "/usr/bin")


class ComponentError(Exception):
    """An install step failed; the message is a sentence for the user."""


# ------------------------------------------------------------------ where --
def tools_dir():
    path = os.path.join(jukebox_config.get_app_data_dir(), "tools")
    os.makedirs(path, exist_ok=True)
    return path


def app_copy(name):
    """The app's own installed copy of a component's binary, or None."""
    path = os.path.join(tools_dir(), COMPONENTS[name]["binary"])
    return path if os.path.isfile(path) and os.access(path, os.X_OK) else None


def find(name):
    """(path, source) for a component: "system" for one already on the Mac
    (PATH, Homebrew), "app" for one this app installed; (None, None) if
    there's none. A system copy wins -- the user manages that one."""
    binary = COMPONENTS[name]["binary"] if name in COMPONENTS else name
    found = shutil.which(binary)
    if found:
        return found, "system"
    for d in _SYSTEM_DIRS:
        candidate = os.path.join(d, binary)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate, "system"
    if name in COMPONENTS:
        mine = app_copy(name)
        if mine:
            return mine, "app"
    return None, None


def find_binary(binary):
    """Path to `binary` (e.g. "ffmpeg") wherever it is, the app's own tools
    folder included -- what every feature that shells out should call."""
    for name, spec in COMPONENTS.items():
        if spec["binary"] == binary:
            return find(name)[0]
    return find(binary)[0]


def can_install_here():
    """The downloads are Apple Silicon Mac builds."""
    return sys.platform == "darwin" and platform.machine() == "arm64"


def status():
    out = []
    for name, spec in COMPONENTS.items():
        path, source = find(name)
        out.append({
            "name": name, "label": spec["label"], "features": spec["features"],
            "installed": bool(path), "path": path, "source": source,
            "version": spec["version"], "approx_mb": spec["approx_mb"],
            "can_install": can_install_here() and not path,
        })
    return out


# --------------------------------------------------------------- install --
def _fetch(url, dest, progress=None, opener=urllib.request.urlopen):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    h = hashlib.sha256()
    done = 0
    with opener(req, timeout=60) as resp, open(dest, "wb") as f:
        total = int(resp.headers.get("Content-Length") or 0)
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    return h.hexdigest(), done


def _expected_sha256(spec, opener=urllib.request.urlopen):
    if spec.get("sha256"):
        return spec["sha256"].lower()
    req = urllib.request.Request(spec["sha256_url"], headers={"User-Agent": USER_AGENT})
    with opener(req, timeout=30) as resp:
        text = resp.read(4096).decode("ascii", errors="replace")
    token = text.strip().split()[0].lower() if text.strip() else ""
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise ComponentError("The download's published checksum couldn't be read, so it wasn't installed.")
    return token


def _extract_binary(archive_path, binary, dest):
    """Copies the member named `binary` out of a .zip or .tar.gz."""
    if archive_path.endswith(".zip"):
        with zipfile.ZipFile(archive_path) as z:
            members = [m for m in z.namelist() if os.path.basename(m) == binary and not m.endswith("/")]
            if not members:
                raise ComponentError(f"The download doesn't contain {binary}.")
            with z.open(members[0]) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    else:
        with tarfile.open(archive_path, "r:*") as t:
            members = [m for m in t.getmembers() if m.isfile() and os.path.basename(m.name) == binary]
            if not members:
                raise ComponentError(f"The download doesn't contain {binary}.")
            src = t.extractfile(members[0])
            with src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    os.chmod(dest, 0o755)


def _run(cmd, timeout=30):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)


def _check_signature(path, signer):
    """Valid Developer ID signature (Apple-anchored chain) by `signer`."""
    r = _run(["codesign", "--verify", "--strict", "-R=anchor apple generic", path])
    if r.returncode != 0:
        log.warning("codesign --verify failed for %s: %s", path, r.stderr.strip())
        raise ComponentError("The download isn't validly signed, so it wasn't installed.")
    info = _run(["codesign", "-dvv", path])
    authorities = [l.split("=", 1)[1] for l in (info.stdout + info.stderr).splitlines() if l.startswith("Authority=")]
    leaf = authorities[0] if authorities else ""
    if not (leaf.startswith("Developer ID Application:") and signer.lower() in leaf.lower()):
        log.warning("unexpected signer for %s: %s", path, authorities)
        raise ComponentError(
            f"The download is signed by \"{leaf or 'nobody'}\", not {signer}, so it wasn't installed.")
    return leaf


def _runs(path):
    """It starts and answers -version (ffmpeg and fpcalc both take it)."""
    try:
        r = _run([path, "-version"])
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 or "version" in (r.stdout + r.stderr).lower()


def _check_runs(path, spec):
    ok = _runs(path)
    if not ok and sys.platform == "darwin" and not spec.get("signer"):
        # Apple Silicon refuses to run arm64 code with no signature at all;
        # an ad-hoc one (what the linker normally adds) is all it needs. Only
        # for checksum-pinned downloads -- the bytes are already verified.
        _run(["codesign", "--force", "--sign", "-", path])
        ok = _runs(path)
    if not ok:
        raise ComponentError(f"{spec['label']} was downloaded but won't run on this Mac.")
    if spec.get("needs_encoder"):
        enc = _run([path, "-hide_banner", "-encoders"])
        if spec["needs_encoder"] not in enc.stdout:
            raise ComponentError(f"This {spec['label']} build can't encode MP3, so it wasn't installed.")


def install(name, progress=None, opener=urllib.request.urlopen, dest_dir=None, check_signature=True):
    """Downloads, verifies and installs one component into the tools folder
    (or dest_dir). Returns the installed path. Raises ComponentError."""
    spec = COMPONENTS[name]
    if dest_dir is None and not can_install_here():
        raise ComponentError("Automatic setup is only available on Apple Silicon Macs.")
    dest_dir = dest_dir or tools_dir()
    work = tempfile.mkdtemp(prefix=f"nbpm-{name}-", dir=dest_dir)
    try:
        archive = os.path.join(work, os.path.basename(spec["url"]))
        try:
            expected = _expected_sha256(spec, opener=opener)
            got, size = _fetch(spec["url"], archive, progress=progress, opener=opener)
        except ComponentError:
            raise
        except (OSError, ValueError) as e:  # URLError, timeouts, disk full
            log.warning("Downloading %s failed: %s", name, e)
            raise ComponentError(f"{spec['label']} couldn't be downloaded -- check your connection and try again.")
        if got != expected:
            log.warning("%s checksum mismatch: got %s, expected %s", name, got, expected)
            raise ComponentError(f"The {spec['label']} download doesn't match its published checksum, so it wasn't installed.")
        if spec.get("size") and size != spec["size"]:
            raise ComponentError(f"The {spec['label']} download was the wrong size, so it wasn't installed.")

        staged = os.path.join(work, spec["binary"])
        _extract_binary(archive, spec["binary"], staged)
        if sys.platform == "darwin":
            _run(["xattr", "-d", "com.apple.quarantine", staged])
            if spec.get("signer") and check_signature:
                _check_signature(staged, spec["signer"])
        _check_runs(staged, spec)

        final = os.path.join(dest_dir, spec["binary"])
        os.replace(staged, final)
        log.info("Installed %s %s -> %s", name, spec["version"], final)
        return final
    finally:
        shutil.rmtree(work, ignore_errors=True)


def remove(name):
    """Deletes the app's own copy (never a system one)."""
    path = os.path.join(tools_dir(), COMPONENTS[name]["binary"])
    if os.path.isfile(path):
        os.remove(path)


def verify_all():
    """Release check: download every component into a scratch folder and run
    the full install checks. Prints what it found; exit status 1 on any
    failure. Needs a Mac (codesign) and the network."""
    ok = True
    scratch = tempfile.mkdtemp(prefix="nbpm-verify-")
    try:
        for name, spec in COMPONENTS.items():
            try:
                path = install(name, dest_dir=scratch)
                signer = _check_signature(path, spec["signer"]) if spec.get("signer") else "(checksum-pinned)"
                print(f"OK   {name} {spec['version']}: {signer}")
            except Exception as e:
                ok = False
                print(f"FAIL {name} {spec['version']}: {e}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return ok


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")  # show the details in CI logs
    if "--verify" in sys.argv:
        sys.exit(0 if verify_all() else 1)
    print(__doc__)
