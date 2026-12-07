#!/usr/bin/env python3
"""Bulk cover-art lookup and format conversion -- the two selection-wide
tools that used to quietly do nothing:

  * "Select all -> Fetch cover art" skipped every track whose has_art flag
    was NULL (never recorded) or stale, because the job filtered on
    has_art=0, while the one-track fetch ignores the flag and worked.
  * Convert reported only "X/Y converted": tracks already in the target
    format counted as failures, real ffmpeg failures gave no reason, and
    an ffmpeg without the MP3 encoder failed every MP3 with no explanation.

Scratch library only. Run manually:

    python3 test_convert_and_art_bulk.py
"""
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from time import sleep as _real_sleep  # the art job's politeness sleep is stubbed out below; polling isn't
from unittest import mock

TMPDIR = tempfile.mkdtemp(prefix="jukebox-bulkfix-")
MUSIC = os.path.join(TMPDIR, "music")
os.makedirs(MUSIC)
os.environ["JUKEBOX_DB_PATH"] = os.path.join(TMPDIR, "library.db")
os.environ["JUKEBOX_CONFIG_PATH"] = os.path.join(TMPDIR, "config.json")
os.environ["JUKEBOX_MUSIC_DIR"] = MUSIC

import app as m  # noqa: E402
import convert_audio  # noqa: E402

HAVE_FFMPEG = convert_audio.ffmpeg_available()


def _real_jpeg():
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(out, format="JPEG")
    return out.getvalue()


REAL_JPEG = _real_jpeg()


def _wait(client, path):
    for _ in range(600):
        s = client.get(path).get_json()
        if not s["running"]:
            return s
        _real_sleep(0.05)
    raise AssertionError(f"{path} never finished")


class _ScratchLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = m.app.test_client()
        cls.client.get("/api/facets")  # creates the schema

    def setUp(self):
        conn = sqlite3.connect(m.DB_PATH)
        conn.execute("DELETE FROM tracks")
        conn.commit()
        conn.close()
        shutil.rmtree(m.ART_CACHE_DIR, ignore_errors=True)
        os.makedirs(m.ART_CACHE_DIR, exist_ok=True)
        for name in os.listdir(MUSIC):
            os.remove(os.path.join(MUSIC, name))

    def add_track(self, path, has_art=None, ext=".mp3", title=None, make_file=True):
        if make_file:
            with open(os.path.join(MUSIC, path), "wb") as f:
                f.write(b"\x00" * 64)  # no readable tags, so no embedded art
        conn = sqlite3.connect(m.DB_PATH)
        cur = conn.execute(
            "INSERT INTO tracks (path, artist, title, ext, has_art) VALUES (?,?,?,?,?)",
            (path, "Artist", title or path, ext, has_art),
        )
        conn.commit()
        conn.close()
        return cur.lastrowid

    def has_art_flag(self, track_id):
        conn = sqlite3.connect(m.DB_PATH)
        try:
            return conn.execute("SELECT has_art FROM tracks WHERE id=?", (track_id,)).fetchone()[0]
        finally:
            conn.close()


class BulkCoverArtTest(_ScratchLibrary):
    def run_fill_art(self, track_ids):
        fetched = []

        def fake_fetch(conn, track_id, artist, title):
            fetched.append(track_id)
            with open(os.path.join(m.ART_CACHE_DIR, f"{track_id}.jpg"), "wb") as f:
                f.write(b"jpeg")
            conn.execute("UPDATE tracks SET has_art=1 WHERE id=?", (track_id,))
            conn.commit()
            return True, None

        with mock.patch.object(m, "_fetch_and_cache_art", fake_fetch), mock.patch.object(m.time, "sleep"):
            started = self.client.post("/api/fill-art", json={"track_ids": track_ids}).get_json()
            self.assertTrue(started["started"])
            status = _wait(self.client, "/api/fill-art/progress")
        self.assertIsNone(status["error"])
        return fetched, status["result"]

    def test_selection_fetches_tracks_whose_flag_was_never_recorded(self):
        never_checked = self.add_track("a.mp3", has_art=None)
        seen_in_list = self.add_track("b.mp3", has_art=None)
        open(os.path.join(m.ART_CACHE_DIR, f"{seen_in_list}.none"), "wb").close()  # list scroll's marker
        flagged_missing = self.add_track("c.mp3", has_art=0)

        fetched, result = self.run_fill_art([never_checked, seen_in_list, flagged_missing])

        self.assertEqual(sorted(fetched), sorted([never_checked, seen_in_list, flagged_missing]))
        self.assertEqual(result["checked"], 3)
        self.assertEqual(result["fixed"], 3)

    def test_stale_yes_flag_without_any_art_is_still_fixed(self):
        stale = self.add_track("stale.mp3", has_art=1)
        fetched, _ = self.run_fill_art([stale])
        self.assertEqual(fetched, [stale])

    def test_tracks_that_have_art_are_left_alone_and_their_flag_corrected(self):
        has_cover = self.add_track("cover.mp3", has_art=None)
        with open(os.path.join(m.ART_CACHE_DIR, f"{has_cover}.thumb.jpg"), "wb") as f:
            f.write(b"jpeg")
        wrong_no = self.add_track("wrongno.mp3", has_art=0)
        with open(os.path.join(m.ART_CACHE_DIR, f"{wrong_no}.jpg"), "wb") as f:
            f.write(REAL_JPEG)

        fetched, result = self.run_fill_art([has_cover, wrong_no])

        self.assertEqual(fetched, [])
        self.assertEqual(result["checked"], 0)
        self.assertEqual(result["already_had_art"], 2)
        self.assertEqual(self.has_art_flag(has_cover), 1)
        self.assertEqual(self.has_art_flag(wrong_no), 1)

    def test_an_unreadable_cached_cover_counts_as_missing(self):
        # e.g. an error page saved as a cover: the list shows no art, so it
        # must not count as "has art" (the one-track fetch re-downloads it).
        broken = self.add_track("broken-cover.mp3", has_art=1)
        bad = os.path.join(m.ART_CACHE_DIR, f"{broken}.jpg")
        with open(bad, "wb") as f:
            f.write(b"<html>rate limited</html>")
        fetched, result = self.run_fill_art([broken])
        self.assertEqual(fetched, [broken])
        self.assertEqual(result["checked"], 1)

    def test_a_download_that_isnt_an_image_is_not_cached(self):
        tid = self.add_track("html.mp3", has_art=0)

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"<html>Too Many Requests</html>"

        import art_lookup
        conn = sqlite3.connect(m.DB_PATH)
        try:
            with mock.patch.object(art_lookup, "find_cover_url", return_value=("https://example.invalid/c.jpg", "deezer")), \
                 mock.patch("urllib.request.urlopen", return_value=Resp()):
                ok, err = m._fetch_and_cache_art(conn, tid, "A", "T")
        finally:
            conn.close()
        self.assertFalse(ok)
        self.assertFalse(os.path.exists(os.path.join(m.ART_CACHE_DIR, f"{tid}.jpg")))
        self.assertEqual(self.has_art_flag(tid), 0)

    def test_missing_file_with_nothing_cached_is_skipped_not_guessed(self):
        gone = self.add_track("gone.mp3", has_art=None, make_file=False)
        fetched, result = self.run_fill_art([gone])
        self.assertEqual(fetched, [])
        self.assertEqual(result["unreadable"], 1)

    def test_select_all_on_a_big_library(self):
        # Past the 999-variable IN (...) limit of older SQLite builds.
        conn = sqlite3.connect(m.DB_PATH)
        conn.executemany(
            "INSERT INTO tracks (path, artist, title, ext, has_art) VALUES (?,?,?,?,NULL)",
            [(f"missing-{i}.mp3", "A", f"T{i}", ".mp3") for i in range(2500)],
        )
        conn.commit()
        ids = [r[0] for r in conn.execute("SELECT id FROM tracks")]
        conn.close()
        _fetched, result = self.run_fill_art(ids)
        self.assertEqual(result["selected"], 2500)

    def test_whole_library_run_includes_unrecorded_flags(self):
        unrecorded = self.add_track("u.mp3", has_art=None)
        fetched, _ = self.run_fill_art(None)
        self.assertEqual(fetched, [unrecorded])

    def test_thumbnail_pass_records_flags_the_list_left_unset(self):
        seen = self.add_track("seen.mp3", has_art=None)
        open(os.path.join(m.ART_CACHE_DIR, f"{seen}.none"), "wb").close()
        conn = sqlite3.connect(m.DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            todo_ids = [r["id"] for r in m._art_warm_todo(conn)]
        finally:
            conn.close()
        self.assertIn(seen, todo_ids)


class ConvertResultsTest(_ScratchLibrary):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(TMPDIR, "converted")
        m.jukebox_config.update_config(lambda cfg: cfg.__setitem__("convertOutputDir", self.out))

    def run_convert(self, track_ids, fmt):
        started = self.client.post("/api/convert-tracks", json={"track_ids": track_ids, "format": fmt}).get_json()
        self.assertTrue(started["started"], started)
        status = _wait(self.client, "/api/convert-tracks/progress")
        self.assertIsNone(status["error"])
        return status["results"]

    def test_mp3_to_mp3_is_skipped_not_failed(self):
        tid = self.add_track("song.mp3", ext=".mp3", title="Song")
        # Skipping never runs ffmpeg, but Convert won't start without one --
        # so pretend there is one (a clean build machine has none). The
        # routes reload convert_audio, so the reload is held off meanwhile.
        import importlib
        with mock.patch.object(importlib, "reload", side_effect=lambda mod: mod), \
             mock.patch.object(convert_audio, "FFMPEG_BIN", "/fake/ffmpeg"), \
             mock.patch.object(convert_audio, "_ffmpeg_encoders", return_value={"flac", "alac", "libmp3lame"}):
            res = self.run_convert([tid], "mp3320")
        self.assertEqual((res["converted"], res["skipped"], res["failed"]), (0, 1, 0))
        entry = res["results"][0]
        self.assertTrue(entry["skipped"])
        self.assertEqual(entry["title"], "Song")
        self.assertEqual(entry["error"], "already MP3")

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not installed")
    def test_failures_carry_a_readable_reason_and_the_track_name(self):
        # (The job reloads convert_audio, so a mock of convert() wouldn't
        # survive -- a corrupt file makes the real ffmpeg fail instead.)
        tid = self.add_track("broken.flac", ext=".flac", title="Broken")
        res = self.run_convert([tid], "mp3320")
        self.assertEqual(res["failed"], 1)
        entry = res["results"][0]
        self.assertEqual(entry["title"], "Broken")
        # ffmpeg's wording varies by version ("Invalid data found..." in 6.x,
        # "Invalid argument" in 9.x), so check the shape, not the words:
        # a short reason, without the banner or the generic closing lines.
        error = entry["error"]
        self.assertTrue(error.strip())
        self.assertLess(len(error), 320)
        for noise in ("ffmpeg version", "configuration:", "Conversion failed!"):
            self.assertNotIn(noise, error)
        self.assertFalse(any(n.endswith(".part") for _r, _d, files in os.walk(self.out) for n in files))

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not installed")
    def test_flac_and_aac_convert_to_mp3_and_aac_is_not_mistaken_for_alac(self):
        subprocess.run([convert_audio.FFMPEG_BIN, "-v", "error", "-f", "lavfi", "-i", "sine=duration=1",
                        os.path.join(MUSIC, "real.flac")], check=True)
        subprocess.run([convert_audio.FFMPEG_BIN, "-v", "error", "-f", "lavfi", "-i", "sine=duration=1",
                        "-c:a", "aac", os.path.join(MUSIC, "aac.m4a")], check=True)
        flac_id = self.add_track("real.flac", ext=".flac", title="Real", make_file=False)
        aac_id = self.add_track("aac.m4a", ext=".m4a", title="Aac", make_file=False)

        res = self.run_convert([flac_id, aac_id], "mp3320")
        self.assertEqual(res["converted"], 2, res)
        for entry in res["results"]:
            self.assertTrue(os.path.isfile(entry["output_path"]))

        res = self.run_convert([aac_id], "alac")
        self.assertEqual(res["converted"], 1, res)  # used to be refused as "already ALAC"


class NoFfmpegTest(_ScratchLibrary):
    """The v1.3.1 release notes list ffmpeg as optional for leveling,
    duplicates and song ID -- not for Convert, which needs it too. Without
    it, every track used to fail with the window saying only "0/N
    converted"."""

    def test_status_and_start_both_say_ffmpeg_is_missing(self):
        tid = self.add_track("x.flac", ext=".flac")
        # The routes reload convert_audio on every call, which would re-run
        # the real ffmpeg lookup -- hold the reload off while ffmpeg is "gone".
        import importlib
        with mock.patch.object(importlib, "reload", side_effect=lambda mod: mod), \
             mock.patch.object(convert_audio, "FFMPEG_BIN", None), \
             mock.patch.object(convert_audio.sys, "platform", "darwin"):
            status = self.client.get("/api/convert/status").get_json()
            started = self.client.post("/api/convert-tracks", json={"track_ids": [tid], "format": "mp3320"}).get_json()
        self.assertFalse(status["available"])
        self.assertIn("Optional Features", status["blockers"]["mp3320"])  # one click, no Homebrew
        self.assertFalse(started["started"])
        self.assertIn("Convert needs ffmpeg", started["error"])


class ConvertAudioHelpersTest(unittest.TestCase):
    def test_missing_mp3_encoder_is_explained(self):
        with mock.patch.object(convert_audio, "FFMPEG_BIN", "/usr/bin/ffmpeg"), \
             mock.patch.object(convert_audio, "_ffmpeg_encoders", return_value={"flac", "alac", "aac"}):
            with self.assertRaises(RuntimeError) as ctx:
                convert_audio.convert("/nonexistent.flac", "A", "T", "mp3320", TMPDIR)
        self.assertIn("libmp3lame", str(ctx.exception))
        self.assertIn("brew reinstall ffmpeg", str(ctx.exception))

    def test_unreadable_encoder_list_blocks_nothing(self):
        with mock.patch.object(convert_audio, "_ffmpeg_encoders", return_value=None):
            self.assertTrue(convert_audio.encoder_available("mp3320"))

    def test_short_error_skips_ffmpeg_9_thread_wrappers(self):
        stderr = ("ffmpeg version 9.1\n[flac @ 0x1] Could not find codec parameters for stream 0\n"
                  "[aost#0:0/libmp3lame @ 0x7a0304c000] Task finished with error: Invalid argument\n"
                  "[aost#0:0/libmp3lame @ 0x7a0304c000] Terminating thread with error: Invalid argument\n"
                  "Conversion failed!\n")
        self.assertEqual(convert_audio._short_ffmpeg_error(stderr), "Could not find codec parameters for stream 0")
        # Only wrapper lines left: still says something rather than nothing.
        only = "Task finished with error: Invalid argument\nConversion failed!\n"
        self.assertIn("Invalid argument", convert_audio._short_ffmpeg_error(only))

    def test_short_error_keeps_the_reason_not_the_banner(self):
        stderr = "ffmpeg version 9.1\n  built with clang\nInput #0, flac\n" \
                 "[aost#0:0 @ 0x1] Unknown encoder 'libmp3lame'\nError opening output files: Encoder not found\n"
        short = convert_audio._short_ffmpeg_error(stderr)
        self.assertIn("Unknown encoder 'libmp3lame'", short)
        self.assertNotIn("built with clang", short)

    def test_overlong_names_are_cut_to_a_safe_length(self):
        name = convert_audio._safe_component("Ä" * 300)
        self.assertLessEqual(len(name.encode("utf-8")), 200)
        name.encode("utf-8").decode("utf-8")  # still valid UTF-8 after the cut


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMPDIR, ignore_errors=True)
