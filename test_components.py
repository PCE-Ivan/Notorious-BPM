#!/usr/bin/env python3
"""Optional features setup (components.py and the /api/components routes).
Downloads are faked and the "tools" are small stand-in scripts, so this
runs offline and anywhere; the Mac-only signature check is covered by the
release workflow's `python3 components.py --verify`, which runs against the
real downloads.

Run manually:

    python3 test_components.py
"""
import hashlib
import io
import os
import shutil
import tarfile
import tempfile
import time
import unittest
import zipfile
from unittest import mock

TMPDIR = tempfile.mkdtemp(prefix="jukebox-components-")
os.environ["JUKEBOX_DB_PATH"] = os.path.join(TMPDIR, "library.db")
os.environ["JUKEBOX_CONFIG_PATH"] = os.path.join(TMPDIR, "config.json")
os.environ["JUKEBOX_MUSIC_DIR"] = TMPDIR
os.environ["XDG_DATA_HOME"] = os.path.join(TMPDIR, "data")

import app as m  # noqa: E402
import components  # noqa: E402

TOOLS = os.path.join(TMPDIR, "tools")


def _scratch_tools_dir():
    os.makedirs(TOOLS, exist_ok=True)
    return TOOLS


components.tools_dir = _scratch_tools_dir  # never the real app data folder

FAKE_FFMPEG = b"""#!/bin/sh
case "$*" in
  *-encoders*) echo " A....D libmp3lame  libmp3lame MP3"; echo " A....D flac  FLAC";;
  *) echo "ffmpeg version 9.1";;
esac
"""
FAKE_FFMPEG_NO_MP3 = FAKE_FFMPEG.replace(b"libmp3lame", b"aac_at")
FAKE_FPCALC = b"#!/bin/sh\necho 'fpcalc version 1.6.2'\n"


def zip_of(name, data):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name, data)
    return out.getvalue()


def targz_of(name, data):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = 0o755
        t.addfile(info, io.BytesIO(data))
    return out.getvalue()


class Resp(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def opener_for(files):
    """urlopen stand-in serving {url: bytes}."""
    def opener(req, timeout=None):
        url = req.full_url
        if url not in files:
            raise OSError(f"no such url {url}")
        return Resp(files[url])
    return opener


def ffmpeg_spec_files(payload=FAKE_FFMPEG, sha=None):
    spec = components.COMPONENTS["ffmpeg"]
    archive = zip_of("ffmpeg", payload)
    digest = sha or hashlib.sha256(archive).hexdigest()
    return {spec["url"]: archive, spec["sha256_url"]: f"{digest}  ffmpeg.zip\n".encode()}


def fpcalc_files_and_spec(payload=FAKE_FPCALC):
    archive = targz_of("chromaprint-fpcalc-1.6.2-macos-arm64/fpcalc", payload)
    spec = dict(components.COMPONENTS["fpcalc"], sha256=hashlib.sha256(archive).hexdigest(), size=len(archive))
    return {spec["url"]: archive}, spec


class InstallTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TOOLS, ignore_errors=True)
        self.dest = tempfile.mkdtemp(dir=TMPDIR)

    def test_ffmpeg_installs_after_checksum_and_mp3_check(self):
        seen = []
        path = components.install("ffmpeg", progress=lambda d, t: seen.append((d, t)),
                                  opener=opener_for(ffmpeg_spec_files()), dest_dir=self.dest, check_signature=False)
        self.assertEqual(path, os.path.join(self.dest, "ffmpeg"))
        self.assertTrue(os.access(path, os.X_OK))
        self.assertTrue(seen and seen[-1][0] == seen[-1][1])
        self.assertEqual(os.listdir(self.dest), ["ffmpeg"])  # the scratch work folder is gone

    def test_fpcalc_installs_from_a_tar_gz_with_a_pinned_checksum(self):
        files, spec = fpcalc_files_and_spec()
        with mock.patch.dict(components.COMPONENTS, {"fpcalc": spec}):
            path = components.install("fpcalc", opener=opener_for(files), dest_dir=self.dest)
        self.assertTrue(path.endswith("/fpcalc"))

    def test_checksum_mismatch_installs_nothing(self):
        with self.assertRaises(components.ComponentError) as ctx:
            components.install("ffmpeg", opener=opener_for(ffmpeg_spec_files(sha="0" * 64)),
                               dest_dir=self.dest, check_signature=False)
        self.assertIn("checksum", str(ctx.exception))
        self.assertEqual(os.listdir(self.dest), [])

    def test_wrong_size_installs_nothing(self):
        files, spec = fpcalc_files_and_spec()
        spec["size"] += 1
        with mock.patch.dict(components.COMPONENTS, {"fpcalc": spec}):
            with self.assertRaises(components.ComponentError):
                components.install("fpcalc", opener=opener_for(files), dest_dir=self.dest)
        self.assertEqual(os.listdir(self.dest), [])

    def test_unreadable_published_checksum_is_refused(self):
        files = ffmpeg_spec_files()
        files[components.COMPONENTS["ffmpeg"]["sha256_url"]] = b"<html>not a checksum</html>"
        with self.assertRaises(components.ComponentError):
            components.install("ffmpeg", opener=opener_for(files), dest_dir=self.dest, check_signature=False)

    def test_an_ffmpeg_that_cannot_encode_mp3_is_refused(self):
        with self.assertRaises(components.ComponentError) as ctx:
            components.install("ffmpeg", opener=opener_for(ffmpeg_spec_files(FAKE_FFMPEG_NO_MP3)),
                               dest_dir=self.dest, check_signature=False)
        self.assertIn("MP3", str(ctx.exception))
        self.assertEqual(os.listdir(self.dest), [])

    def test_archive_without_the_binary_is_refused(self):
        spec = components.COMPONENTS["ffmpeg"]
        archive = zip_of("README.txt", b"hello")
        files = {spec["url"]: archive, spec["sha256_url"]: hashlib.sha256(archive).hexdigest().encode()}
        with self.assertRaises(components.ComponentError):
            components.install("ffmpeg", opener=opener_for(files), dest_dir=self.dest, check_signature=False)

    def test_network_failure_is_a_readable_error(self):
        with self.assertRaises(components.ComponentError) as ctx:
            components.install("ffmpeg", opener=opener_for({}), dest_dir=self.dest, check_signature=False)
        self.assertIn("couldn't be downloaded", str(ctx.exception))

    def test_install_into_the_tools_folder_refused_off_apple_silicon(self):
        with mock.patch.object(components, "can_install_here", return_value=False):
            with self.assertRaises(components.ComponentError):
                components.install("ffmpeg", opener=opener_for(ffmpeg_spec_files()))


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TOOLS, ignore_errors=True)

    def test_app_copy_is_found_when_nothing_else_is(self):
        with mock.patch.object(components.shutil, "which", return_value=None), \
             mock.patch.object(components, "_SYSTEM_DIRS", ()):
            self.assertEqual(components.find("fpcalc"), (None, None))
            path = os.path.join(_scratch_tools_dir(), "fpcalc")
            with open(path, "wb") as f:
                f.write(FAKE_FPCALC)
            os.chmod(path, 0o755)
            self.assertEqual(components.find("fpcalc"), (path, "app"))
            self.assertEqual(components.find_binary("fpcalc"), path)

    def test_a_system_copy_wins(self):
        with mock.patch.object(components.shutil, "which", return_value="/opt/homebrew/bin/ffmpeg"):
            self.assertEqual(components.find("ffmpeg"), ("/opt/homebrew/bin/ffmpeg", "system"))


class RoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = m.app.test_client()

    def setUp(self):
        m.jukebox_config.update_config(lambda cfg: cfg.pop("componentsSetupSeen", None))

    def status(self, missing=True, here=True):
        found = (None, None) if missing else ("/opt/homebrew/bin/x", "system")
        with mock.patch.object(components, "find", return_value=found), \
             mock.patch.object(components, "can_install_here", return_value=here):
            return self.client.get("/api/components").get_json()

    def test_first_launch_prompts_once(self):
        self.assertTrue(self.status()["prompt"])
        self.client.post("/api/components/seen")
        self.assertFalse(self.status()["prompt"])

    def test_no_prompt_when_all_present_or_not_installable(self):
        self.assertFalse(self.status(missing=False)["prompt"])
        self.assertFalse(self.status(here=False)["prompt"])

    def test_install_job_reports_each_component(self):
        def fake_install(name, progress=None):
            progress(10, 10)
            if name == "fpcalc":
                raise components.ComponentError("The Chromaprint (fpcalc) download doesn't match its published checksum.")
            return "/x/" + name

        with mock.patch.object(components, "can_install_here", return_value=True), \
             mock.patch.object(components, "install", side_effect=fake_install):
            r = self.client.post("/api/components/install", json={"names": ["ffmpeg", "fpcalc", "bogus"]}).get_json()
            self.assertTrue(r["started"])
            for _ in range(200):
                s = self.client.get("/api/components/progress").get_json()
                if not s["running"]:
                    break
                time.sleep(0.02)
        self.assertTrue(s["result"]["ffmpeg"]["ok"])
        self.assertFalse(s["result"]["fpcalc"]["ok"])
        self.assertNotIn("bogus", s["result"])
        self.assertTrue(m.jukebox_config.load_config().get("componentsSetupSeen"))

    def test_install_refused_where_it_cannot_work(self):
        with mock.patch.object(components, "can_install_here", return_value=False):
            r = self.client.post("/api/components/install", json={"names": ["ffmpeg"]}).get_json()
        self.assertFalse(r["started"])


class PinsTest(unittest.TestCase):
    def test_pins_are_well_formed(self):
        for name, spec in components.COMPONENTS.items():
            self.assertTrue(spec["url"].startswith("https://"), name)
            self.assertTrue(spec.get("sha256") or spec.get("sha256_url"), name)
            if spec.get("sha256"):
                self.assertRegex(spec["sha256"], r"^[0-9a-f]{64}$")
            if not spec.get("sha256"):
                self.assertTrue(spec.get("signer"), f"{name}: an unpinned download must at least be signature-checked")


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMPDIR, ignore_errors=True)
