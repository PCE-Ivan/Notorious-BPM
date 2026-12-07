"""Audio format conversion via ffmpeg. Always writes a new file -- never
touches or deletes the source. FLAC/ALAC are lossless containers; converting
*into* MP3 320 is a one-way, lossy step, and converting a lossy source
(MP3/AAC) into FLAC/ALAC repackages it without recovering any lost quality --
callers should surface that distinction to the user rather than silently
imply a quality gain.
"""
import logging
import os
import re
import shutil
import subprocess
import sys

log = logging.getLogger("jukebox.convert")

FORMATS = {
    "flac": {"ext": ".flac", "label": "FLAC", "lossless": True},
    "alac": {"ext": ".m4a", "label": "ALAC", "lossless": True},
    "mp3320": {"ext": ".mp3", "label": "MP3 320", "lossless": False},
}

OUTPUT_ROOT = os.path.join(os.path.expanduser("~"), "Music", "Notorious BPM Converted")

# GUI-launched apps (double-click / Finder / `open`) don't always inherit a
# shell's PATH, so a package manager's install location won't necessarily be
# found via shutil.which alone -- covers Homebrew on macOS and the common
# manual/Scoop install spots on Windows. winget's own ffmpeg installs add
# themselves to PATH directly, so no extra guessing needed there.
if sys.platform == "win32":
    _FFMPEG_NAME = "ffmpeg.exe"
    _CANDIDATE_PATHS = [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        os.path.join(os.path.expanduser("~"), "scoop", "shims", "ffmpeg.exe"),
    ]
elif sys.platform == "darwin":
    _FFMPEG_NAME = "ffmpeg"
    _CANDIDATE_PATHS = ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"]
else:
    _FFMPEG_NAME = "ffmpeg"
    _CANDIDATE_PATHS = ["/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"]


def _find_ffmpeg():
    found = shutil.which(_FFMPEG_NAME)
    if found:
        return found
    for p in _CANDIDATE_PATHS:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    # Last: a copy the app set up itself (Tools > Optional Features...).
    try:
        import components
        return components.app_copy("ffmpeg")
    except Exception:
        return None


FFMPEG_BIN = _find_ffmpeg()


def ffmpeg_available():
    return FFMPEG_BIN is not None


# The encoder each target format needs. FLAC and ALAC encoders are built into
# every ffmpeg; MP3 is not -- ffmpeg can only write MP3 through the external
# LAME library, so an ffmpeg built without it (some static/minimal builds)
# converts to FLAC/ALAC fine and fails every MP3 with a cryptic "Unknown
# encoder" line. Checked up front so the user is told that plainly instead.
_REQUIRED_ENCODER = {"flac": "flac", "alac": "alac", "mp3320": "libmp3lame"}
_encoder_cache = {}


def _ffmpeg_encoders():
    """Names of the audio encoders this ffmpeg build has, or None if the
    list couldn't be read (then nothing is blocked up front -- ffmpeg's own
    error still comes through). Cached per ffmpeg path."""
    if not FFMPEG_BIN:
        return None
    if FFMPEG_BIN in _encoder_cache:
        return _encoder_cache[FFMPEG_BIN]
    names = None
    try:
        out = subprocess.run(
            [FFMPEG_BIN, "-hide_banner", "-encoders"],
            capture_output=True, text=True, errors="replace", timeout=20,
        ).stdout
        # Lines look like " A....D libmp3lame           libmp3lame MP3 ..."
        names = {
            parts[1] for parts in (line.split() for line in out.splitlines())
            if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] == "A"
        }
        if not names:
            names = None
    except (OSError, subprocess.SubprocessError):
        names = None
    _encoder_cache[FFMPEG_BIN] = names
    return names


def install_hint():
    if sys.platform == "win32":
        return "winget install ffmpeg (or choco install ffmpeg / scoop install ffmpeg)"
    if sys.platform == "darwin":
        return "brew install ffmpeg"
    return "your package manager, e.g. apt install ffmpeg"


def blocker(fmt):
    """Why converting to `fmt` can't work at all on this machine, as a
    sentence for the user -- or None. Checked before a job starts, so a
    missing ffmpeg is reported once instead of as N identical failures."""
    if not FFMPEG_BIN:
        if sys.platform == "darwin":
            return ("Convert needs ffmpeg, which isn't set up yet. Set it up in one click from "
                    "Tools > Optional Features..., then open Convert again.")
        return (
            "Convert needs ffmpeg, which isn't installed. "
            f"Install it with: {install_hint()} -- then open Convert again."
        )
    if fmt in FORMATS and not encoder_available(fmt):
        return (
            f"This copy of ffmpeg ({FFMPEG_BIN}) can't write {FORMATS[fmt]['label']} -- it was built "
            f"without the {_REQUIRED_ENCODER[fmt]} encoder. Reinstall a full ffmpeg (on a Mac: brew reinstall ffmpeg)."
        )
    return None


def encoder_available(fmt):
    """False only when ffmpeg's own encoder list was read and the encoder
    `fmt` needs isn't in it."""
    names = _ffmpeg_encoders()
    return names is None or _REQUIRED_ENCODER[fmt] in names


def source_format(path, ext):
    """Which FORMATS key a source file already is, or None. Goes by the
    codec rather than the extension for .m4a, which can hold either lossless
    ALAC or lossy AAC (most iTunes/iPod files are AAC) -- calling every .m4a
    "ALAC" refused AAC-to-ALAC conversions as "already ALAC"."""
    ext = (ext or "").lstrip(".").lower()
    if ext == "flac":
        return "flac"
    if ext == "mp3":
        return "mp3320"
    if ext in ("m4a", "mp4"):
        try:
            from mutagen.mp4 import MP4
            codec = (MP4(path).info.codec or "").lower()
        except Exception:
            return None
        return "alac" if codec == "alac" else None
    return None


_ERROR_HINTS = ("error", "invalid", "unknown", "not found", "unsupported", "could not", "cannot", "failed", "denied")
# Lines ffmpeg prints after almost every failure, whatever the cause.
_ERROR_NOISE = (
    "conversion failed", "error marking filters", "nothing was written into output file",
    # ffmpeg 7+ threading wrappers around the real error
    "task finished with error", "terminating thread with error",
)
_LOG_PREFIX = re.compile(r"^\[[^\]]*@ 0x[0-9a-fA-F]+\]\s*")  # "[flac @ 0x55d0...] "


def _short_ffmpeg_error(stderr):
    """ffmpeg's stderr is mostly banner and stream listings; the reason a
    conversion failed is in its last couple of error-looking lines. Returns
    those, trimmed, for showing in the app (the full text goes to the log)."""
    lines = [_LOG_PREFIX.sub("", l.strip()) for l in (stderr or "").splitlines() if l.strip()]
    errorish = [l for l in lines if any(h in l.lower() for h in _ERROR_HINTS)]
    picked = [l for l in errorish if not any(n in l.lower() for n in _ERROR_NOISE)]
    text = " / ".join((picked or errorish or lines)[-2:])
    return (text[:300] + "…") if len(text) > 300 else (text or "ffmpeg failed with no message")


_MAX_NAME_BYTES = 200  # APFS/exFAT cap a file name at 255 bytes; leave room for the extension and ".part"


def _safe_component(name):
    name = (name or "Unknown").replace("/", "_").replace(":", "_")
    name = re.sub(r"\s{2,}", " ", name).strip() or "Unknown"
    encoded = name.encode("utf-8")
    if len(encoded) > _MAX_NAME_BYTES:
        name = encoded[:_MAX_NAME_BYTES].decode("utf-8", errors="ignore").rstrip()
    return name


def output_path_for(artist, title, fmt, output_root=None):
    info = FORMATS[fmt]
    folder = os.path.join(output_root or OUTPUT_ROOT, info["label"])
    os.makedirs(folder, exist_ok=True)
    fname = _safe_component(f"{artist} - {title}") + info["ext"]
    return os.path.join(folder, fname)


def convert(src_path, artist, title, fmt, output_root=None):
    """Converts src_path to the given format, writing into output_root (the
    user-configured destination -- see /api/convert/output-dir in app.py --
    falling back to OUTPUT_ROOT if not given).
    Returns (output_path, already_existed: bool).
    Raises RuntimeError on ffmpeg failure.
    """
    if not FFMPEG_BIN:
        raise RuntimeError(blocker(fmt))
    if fmt not in FORMATS:
        raise ValueError(f"Unknown format: {fmt}")
    problem = blocker(fmt)
    if problem:
        raise RuntimeError(problem)
    if not os.path.isfile(src_path):
        raise RuntimeError(f"Source file not found: {src_path}")

    dest = output_path_for(artist, title, fmt, output_root)
    if os.path.isfile(dest):
        return dest, True

    codec_args = {
        "flac": ["-c:a", "flac"],
        "alac": ["-c:a", "alac"],
        "mp3320": ["-c:a", "libmp3lame", "-b:a", "320k", "-id3v2_version", "3"],
    }[fmt]
    # Explicit muxer, since the ".part" temp suffix defeats extension-based
    # auto-detection (ffmpeg would otherwise try to infer the container from
    # a filename ending in ".part" and fail).
    muxer = {"flac": "flac", "alac": "ipod", "mp3320": "mp3"}[fmt]

    tmp_dest = dest + ".part"
    cmd = [
        FFMPEG_BIN, "-y", "-i", src_path,
        "-map", "0:a", "-map", "0:v?",
        "-c:v", "copy",
        *codec_args,
        "-map_metadata", "0",
        "-f", muxer,
        tmp_dest,
    ]
    # errors="replace": ffmpeg echoes tag text and file names back, and one
    # stray non-UTF-8 byte would otherwise raise UnicodeDecodeError here and
    # fail a conversion that ffmpeg itself completed fine.
    result = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if result.returncode != 0 or not os.path.isfile(tmp_dest):
        # Some inputs choke on "-map 0:v?" (e.g. odd attached-pic streams);
        # retry once without touching video/art at all.
        cmd_fallback = [
            FFMPEG_BIN, "-y", "-i", src_path,
            "-map", "0:a",
            *codec_args,
            "-map_metadata", "0",
            "-f", muxer,
            tmp_dest,
        ]
        result2 = subprocess.run(cmd_fallback, capture_output=True, text=True, errors="replace")
        if result2.returncode != 0 or not os.path.isfile(tmp_dest):
            if os.path.isfile(tmp_dest):
                try:
                    os.remove(tmp_dest)  # never leave a half-written .part behind
                except OSError:
                    pass
            full = result2.stderr or result.stderr or ""
            log.warning("ffmpeg could not convert %s to %s:\n%s", src_path, fmt, full[-4000:])
            raise RuntimeError(_short_ffmpeg_error(full))

    os.replace(tmp_dest, dest)
    return dest, False
