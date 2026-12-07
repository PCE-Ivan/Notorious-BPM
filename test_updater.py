#!/usr/bin/env python3
"""The in-app updater (updater.py and the /api/update/* routes), minus the
parts only a Mac can do for real (hdiutil, codesign, `open`): those are
faked here, and the swap script itself is run against throwaway folders
with stand-in `open`/`xattr` commands.

Run manually:

    python3 test_updater.py
"""
import hashlib
import io
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

TMPDIR = tempfile.mkdtemp(prefix="jukebox-updater-")
os.environ["JUKEBOX_DB_PATH"] = os.path.join(TMPDIR, "library.db")
os.environ["JUKEBOX_CONFIG_PATH"] = os.path.join(TMPDIR, "config.json")
os.environ["JUKEBOX_MUSIC_DIR"] = TMPDIR
os.environ["XDG_DATA_HOME"] = os.path.join(TMPDIR, "data")  # keeps updates_dir() in the scratch dir off-Mac

import app as m  # noqa: E402
import updater  # noqa: E402
import version  # noqa: E402

PAYLOAD = b"not really a disk image " * 5000

# On a Mac the real updates_dir() is under ~/Library/Application Support;
# keep every download/staging step of these tests in the scratch dir.
_SCRATCH_UPDATES = os.path.join(TMPDIR, "updates")


def _scratch_updates_dir():
    os.makedirs(_SCRATCH_UPDATES, exist_ok=True)
    return _SCRATCH_UPDATES


updater.updates_dir = _scratch_updates_dir


class FakeResponse(io.BytesIO):
    def __init__(self, data, length=True):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))} if length else {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def asset(sha=None, size=None):
    return {"name": "Notorious-BPM-9.9.9.dmg", "url": "https://example.invalid/x.dmg",
            "size": len(PAYLOAD) if size is None else size,
            "sha256": hashlib.sha256(PAYLOAD).hexdigest() if sha is None else sha}


class ReleaseParsingTest(unittest.TestCase):
    def test_picks_the_dmg_and_its_digest(self):
        release = {"assets": [
            {"name": "Source.zip", "browser_download_url": "https://x/z"},
            {"name": "Notorious-BPM-1.3.2.dmg", "browser_download_url": "https://x/d", "size": 42,
             "digest": "sha256:ABCDEF"},
        ]}
        a = updater.pick_dmg_asset(release)
        self.assertEqual(a["url"], "https://x/d")
        self.assertEqual(a["size"], 42)
        self.assertEqual(a["sha256"], "abcdef")

    def test_no_dmg_means_no_asset(self):
        self.assertIsNone(updater.pick_dmg_asset({"assets": [{"name": "notes.txt", "browser_download_url": "x"}]}))
        self.assertIsNone(updater.pick_dmg_asset({}))


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.dest = os.path.join(TMPDIR, "dl.dmg")
        for p in (self.dest, self.dest + ".part"):
            if os.path.exists(p):
                os.remove(p)

    def test_good_download_lands_with_progress(self):
        seen = []
        digest = updater.download(asset(), self.dest, progress=lambda d, t: seen.append((d, t)),
                                  opener=lambda req, timeout: FakeResponse(PAYLOAD))
        self.assertEqual(digest, hashlib.sha256(PAYLOAD).hexdigest())
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), PAYLOAD)
        self.assertEqual(seen[-1], (len(PAYLOAD), len(PAYLOAD)))

    def test_checksum_mismatch_is_refused_and_cleaned_up(self):
        with self.assertRaises(updater.UpdateError):
            updater.download(asset(sha="0" * 64), self.dest, opener=lambda req, timeout: FakeResponse(PAYLOAD))
        self.assertFalse(os.path.exists(self.dest))
        self.assertFalse(os.path.exists(self.dest + ".part"))

    def test_short_download_is_refused(self):
        with self.assertRaises(updater.UpdateError):
            updater.download(asset(sha="", size=len(PAYLOAD) + 10), self.dest,
                             opener=lambda req, timeout: FakeResponse(PAYLOAD, length=False))
        self.assertFalse(os.path.exists(self.dest))

    def test_cancel_mid_download_leaves_nothing(self):
        def cancel(done, total):
            raise KeyboardInterrupt  # stands in for jobs.JobCancelled (also a BaseException)
        with self.assertRaises(KeyboardInterrupt):
            updater.download(asset(), self.dest, progress=cancel, opener=lambda req, timeout: FakeResponse(PAYLOAD))
        self.assertFalse(os.path.exists(self.dest + ".part"))


class BlockerTest(unittest.TestCase):
    def test_source_runs_and_other_platforms_cannot_self_update(self):
        with mock.patch.object(updater.sys, "platform", "linux"):
            self.assertIn("only available in the Mac app", updater.install_blocker("/Applications/X.app"))
        with mock.patch.object(updater.sys, "platform", "darwin"):
            self.assertIn("running from source", updater.install_blocker(""))

    def test_disk_image_and_translocated_copies_are_refused(self):
        with mock.patch.object(updater.sys, "platform", "darwin"):
            self.assertIn("installer disk image", updater.install_blocker("/Volumes/Notorious B.P.M./Notorious BPM.app"))
            self.assertIn("temporary location",
                          updater.install_blocker("/private/var/folders/x/AppTranslocation/ABC/d/Notorious BPM.app"))

    def test_writable_install_location_is_fine(self):
        apps = os.path.join(TMPDIR, "Applications")
        os.makedirs(os.path.join(apps, "Notorious BPM.app"), exist_ok=True)
        with mock.patch.object(updater.sys, "platform", "darwin"):
            self.assertIsNone(updater.install_blocker(os.path.join(apps, "Notorious BPM.app")))


class SwapScriptTest(unittest.TestCase):
    """Runs the real install script with fake `open`/`xattr` on PATH."""

    def setUp(self):
        self.root = tempfile.mkdtemp(dir=TMPDIR)
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin)
        self.opened = os.path.join(self.root, "opened.txt")
        for name, body in (("open", f'echo "$1" >> "{self.opened}"'), ("xattr", "exit 0")):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(f"#!/bin/bash\n{body}\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.target = os.path.join(self.root, "Applications", "Notorious BPM.app")
        os.makedirs(self.target)
        open(os.path.join(self.target, "old"), "w").close()
        self.staged = os.path.join(self.root, "v9.9.9", "Notorious BPM.app")
        os.makedirs(self.staged)
        open(os.path.join(self.staged, "new"), "w").close()
        self.backup = os.path.join(self.root, "previous", "Notorious BPM.app")
        os.makedirs(os.path.dirname(self.backup))
        self.status = os.path.join(self.root, "last-install.txt")
        self.dmg = os.path.join(self.root, "v9.9.9", "x.dmg")
        self.script = os.path.join(self.root, "install-update.sh")
        with open(self.script, "w") as f:
            f.write(updater.INSTALL_SCRIPT)

    def run_script(self, pid):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        subprocess.run(["/bin/bash", self.script, str(pid), self.target, self.staged, self.backup, self.status, self.dmg],
                       env=env, check=False, timeout=90)
        with open(self.status) as f:
            return f.read().strip()

    def opened_paths(self):
        try:
            with open(self.opened) as f:
                return f.read().split("\n")
        except OSError:
            return []

    def dead_pid(self):
        p = subprocess.Popen(["true"])
        p.wait()
        return p.pid

    def test_swaps_in_the_new_app_and_relaunches_it(self):
        self.assertEqual(self.run_script(self.dead_pid()), "ok")
        self.assertTrue(os.path.exists(os.path.join(self.target, "new")))
        self.assertTrue(os.path.exists(os.path.join(self.backup, "old")))
        self.assertIn(self.target, self.opened_paths())

    def test_failed_swap_puts_the_old_app_back_and_opens_the_installer(self):
        shutil.rmtree(self.staged)  # the second move fails
        status = self.run_script(self.dead_pid())
        self.assertTrue(status.startswith("error:"))
        self.assertTrue(os.path.exists(os.path.join(self.target, "old")))
        self.assertIn(self.dmg, self.opened_paths())
        self.assertIn(self.target, self.opened_paths())

    def test_status_file_is_reported_once(self):
        with mock.patch.object(updater, "status_path", return_value=self.status):
            with open(self.status, "w") as f:
                f.write("error: macOS didn't allow the app to be replaced (Operation not permitted)\n")
            r = updater.take_last_install_result()
            self.assertFalse(r["ok"])
            self.assertIn("Operation not permitted", r["error"])
            self.assertIsNone(updater.take_last_install_result())


class UpdateRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = m.app.test_client()

    def release(self, tag="v99.0.0", with_asset=True):
        return {"tag": tag, "url": "https://example.invalid/r", "notes": "notes",
                "asset": asset() if with_asset else None}

    def check(self, release, blocker=None):
        with mock.patch.object(m, "_fetch_latest_release", return_value=release), \
             mock.patch.object(updater, "install_blocker", return_value=blocker):
            return self.client.get("/api/update-check?force=1").get_json()

    def test_check_offers_one_click_install_only_when_possible(self):
        u = self.check(self.release())
        self.assertTrue(u["newer"])
        self.assertTrue(u["can_install"])
        u = self.check(self.release(), blocker="This copy is running from source.")
        self.assertFalse(u["can_install"])
        self.assertIn("source", u["install_note"])
        u = self.check(self.release(with_asset=False))
        self.assertFalse(u["can_install"])
        self.assertIn("no Mac installer", u["install_note"])

    def test_nothing_to_download_when_up_to_date(self):
        self.check(self.release(tag="v" + version.VERSION))
        r = self.client.post("/api/update/download").get_json()
        self.assertFalse(r["started"])

    def test_download_verify_then_install(self):
        self.check(self.release())
        staged_calls = []

        def fake_download(a, dest, progress=None, opener=None):
            with open(dest, "wb") as f:
                f.write(PAYLOAD)
            progress(len(PAYLOAD), len(PAYLOAD))

        def fake_extract(dmg, folder):
            staged = os.path.join(folder, "Notorious BPM.app")
            os.makedirs(staged, exist_ok=True)
            return staged

        with mock.patch.object(updater, "install_blocker", return_value=None), \
             mock.patch.object(updater, "download", side_effect=fake_download), \
             mock.patch.object(updater, "extract_app", side_effect=fake_extract), \
             mock.patch.object(updater, "verify_staged", side_effect=lambda *a: staged_calls.append(a)):
            self.assertTrue(self.client.post("/api/update/download").get_json()["started"])
            for _ in range(200):
                s = self.client.get("/api/update/progress").get_json()
                if not s["running"]:
                    break
                time.sleep(0.02)
        self.assertIsNone(s["error"])
        self.assertEqual(s["result"]["version"], "99.0.0")
        self.assertEqual(staged_calls[0][1], "99.0.0")

        with mock.patch.object(updater, "start_install") as start, mock.patch.object(m.threading, "Timer") as timer:
            r = self.client.post("/api/update/install").get_json()
        self.assertTrue(r["ok"])
        start.assert_called_once_with(s["result"]["staged"], s["result"]["dmg"])
        timer.return_value.start.assert_called_once()  # the "quit anyway" fallback

    def test_a_refused_signature_surfaces_as_the_error(self):
        self.check(self.release())

        def bad_verify(*a):
            raise updater.UpdateError("The new version isn't signed with the same certificate as this one.")

        with mock.patch.object(updater, "install_blocker", return_value=None), \
             mock.patch.object(updater, "download", side_effect=lambda a, dest, progress=None, opener=None: open(dest, "wb").close()), \
             mock.patch.object(updater, "extract_app", return_value=os.path.join(TMPDIR, "x.app")), \
             mock.patch.object(updater, "verify_staged", side_effect=bad_verify):
            self.client.post("/api/update/download")
            for _ in range(200):
                s = self.client.get("/api/update/progress").get_json()
                if not s["running"]:
                    break
                time.sleep(0.02)
        self.assertIn("same certificate", s["error"])
        self.assertIsNone(s["result"])

    def test_install_needs_a_finished_download(self):
        m._update_state["result"] = None
        r = self.client.post("/api/update/install").get_json()
        self.assertFalse(r["ok"])


class VersionTest(unittest.TestCase):
    def test_spec_takes_its_version_from_version_py(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "jukebox_macos.spec")) as f:
            spec = f.read()
        self.assertIn("from version import VERSION as APP_VERSION", spec)
        self.assertIn('"CFBundleShortVersionString": APP_VERSION', spec)
        self.assertIn('"updater"', spec)  # bundled, or the frozen app can't import it


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMPDIR, ignore_errors=True)
