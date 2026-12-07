#!/usr/bin/env python3
"""Unit tests for art_lookup.py's fallback chain -- mocked HTTP, no real
network calls (the manual verification against real tracks/APIs already
happened in-session; these lock in the fallback ORDER and short-circuit
behavior without depending on any external service being up).

Run manually:

    python3 test_art_lookup.py
"""
import unittest
from unittest import mock

import art_lookup


class FindCoverUrlTest(unittest.TestCase):
    def test_stops_at_first_source_that_finds_something(self):
        with mock.patch.object(art_lookup, "_deezer_cover_url", return_value="http://deezer/x.jpg") as deezer, \
             mock.patch.object(art_lookup, "_itunes_cover_url") as itunes, \
             mock.patch.object(art_lookup, "_musicbrainz_cover_url") as mb:
            url, source = art_lookup.find_cover_url("Artist", "Title")
        self.assertEqual((url, source), ("http://deezer/x.jpg", "deezer"))
        deezer.assert_called_once()
        itunes.assert_not_called()
        mb.assert_not_called()

    def test_falls_through_to_second_source(self):
        with mock.patch.object(art_lookup, "_deezer_cover_url", return_value=None), \
             mock.patch.object(art_lookup, "_itunes_cover_url", return_value="http://itunes/x.jpg") as itunes, \
             mock.patch.object(art_lookup, "_musicbrainz_cover_url") as mb:
            url, source = art_lookup.find_cover_url("Artist", "Title")
        self.assertEqual((url, source), ("http://itunes/x.jpg", "itunes"))
        itunes.assert_called_once()
        mb.assert_not_called()

    def test_falls_through_to_third_source(self):
        with mock.patch.object(art_lookup, "_deezer_cover_url", return_value=None), \
             mock.patch.object(art_lookup, "_itunes_cover_url", return_value=None), \
             mock.patch.object(art_lookup, "_musicbrainz_cover_url", return_value="http://coverartarchive/x.jpg"):
            url, source = art_lookup.find_cover_url("Artist", "Title")
        self.assertEqual((url, source), ("http://coverartarchive/x.jpg", "musicbrainz"))

    def test_no_source_matches(self):
        with mock.patch.object(art_lookup, "_deezer_cover_url", return_value=None), \
             mock.patch.object(art_lookup, "_itunes_cover_url", return_value=None), \
             mock.patch.object(art_lookup, "_musicbrainz_cover_url", return_value=None):
            url, source = art_lookup.find_cover_url("Artist", "Title")
        self.assertEqual((url, source), (None, None))

    def test_a_source_raising_is_treated_as_a_miss_not_a_crash(self):
        with mock.patch.object(art_lookup, "_deezer_cover_url", side_effect=RuntimeError("network blip")), \
             mock.patch.object(art_lookup, "_itunes_cover_url", return_value="http://itunes/x.jpg"), \
             mock.patch.object(art_lookup, "_musicbrainz_cover_url") as mb:
            url, source = art_lookup.find_cover_url("Artist", "Title")
        self.assertEqual((url, source), ("http://itunes/x.jpg", "itunes"))
        mb.assert_not_called()

    def test_itunes_upsizes_thumbnail_url(self):
        with mock.patch.object(art_lookup, "_http_json", return_value={
            "results": [{"artistName": "Artist", "artworkUrl100": "http://a/100x100bb.jpg"}]
        }):
            url = art_lookup._itunes_cover_url("Artist", "Title")
        self.assertEqual(url, "http://a/1200x1200bb.jpg")


class ThrottlingTest(unittest.TestCase):
    """A refusal for going too fast is retried after a pause, not taken
    as "no cover" -- the cause of bulk fetches finding far less than
    one-at-a-time ones."""

    class _Resp:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return self.body

    def test_http_429_pauses_and_retries(self):
        import urllib.error
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
            return self._Resp(b'{"results": [1]}')

        with mock.patch.object(art_lookup.urllib.request, "urlopen", side_effect=fake_urlopen), \
             mock.patch.object(art_lookup.time, "sleep") as sleep:
            data = art_lookup._http_json("https://example.invalid/x")
        self.assertEqual(data, {"results": [1]})
        sleep.assert_called_with(art_lookup._THROTTLE_PAUSE)

    def test_deezer_quota_error_body_pauses_and_retries(self):
        bodies = [b'{"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}',
                  b'{"data": [{"album": {"cover_big": "http://deezer/c.jpg"}}]}']
        with mock.patch.object(art_lookup.urllib.request, "urlopen",
                               side_effect=lambda req, timeout=None: self._Resp(bodies.pop(0))), \
             mock.patch.object(art_lookup.time, "sleep") as sleep:
            data = art_lookup._http_json("https://example.invalid/x")
        self.assertIn("data", data)
        sleep.assert_called_once_with(art_lookup._THROTTLE_PAUSE)

    def test_a_plain_miss_is_not_retried(self):
        with mock.patch.object(art_lookup.urllib.request, "urlopen",
                               side_effect=lambda req, timeout=None: self._Resp(b'{"data": []}')) as op, \
             mock.patch.object(art_lookup.time, "sleep") as sleep:
            self.assertEqual(art_lookup._http_json("https://example.invalid/x"), {"data": []})
        self.assertEqual(op.call_count, 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
