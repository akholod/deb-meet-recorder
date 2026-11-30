import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from retention import expired_audio, has_audio, parse_days, unique_meetings

NOW = datetime(2026, 12, 22, 12, 0, 0)
OLD_MTIME = datetime(2026, 10, 1).timestamp()   # files written long ago (wrong-clock guard)


class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def meeting(self, name, started, transcript="**[00:00:01] Я:** привет\n", audio=("me.ogg", "them.ogg"),
                meta=None, tracks=("me", "them"), mtime=OLD_MTIME):
        d = self.root / name
        d.mkdir()
        (d / "meta.json").write_text(meta if meta is not None else json.dumps({"started": started}))
        if transcript is not None:
            (d / "transcript.md").write_text(transcript)
        if tracks is not None:
            (d / "segments.json").write_text(json.dumps({"me": [], "them": [], "tracks": list(tracks)}))
        for a in audio:
            (d / a).write_bytes(b"ogg")
            os.utime(d / a, (mtime, mtime))
        return d

    def names(self, files):
        return sorted(f"{f.parent.name}/{f.name}" for f in files)

    def test_older_than_21_days_with_transcript_is_deleted(self):
        d = self.meeting("old", "2026-11-30T11:59:59")
        self.assertEqual(self.names(expired_audio([d], NOW, 21)), ["old/me.ogg", "old/them.ogg"])

    def test_exactly_21_days_is_kept(self):
        d = self.meeting("edge", "2026-12-01T12:00:00")
        self.assertEqual(expired_audio([d], NOW, 21), [])

    def test_newer_is_kept(self):
        d = self.meeting("new", "2026-12-20T09:00:00")
        self.assertEqual(expired_audio([d], NOW, 21), [])

    def test_without_transcript_is_kept(self):
        d = self.meeting("untranscribed", "2026-10-01T09:00:00", transcript=None)
        self.assertEqual(expired_audio([d], NOW, 21), [])

    def test_empty_transcript_is_kept(self):
        d = self.meeting("silence", "2026-10-01T09:00:00", transcript="\n  \n")
        self.assertEqual(expired_audio([d], NOW, 21), [])

    def test_busy_meeting_is_kept(self):
        d = self.meeting("processing", "2026-10-01T09:00:00")
        self.assertEqual(expired_audio([d], NOW, 21, busy=lambda p: p == d), [])

    def test_zero_days_means_never(self):
        d = self.meeting("old", "2026-01-01T09:00:00")
        self.assertEqual(expired_audio([d], NOW, 0), [])

    def test_missing_or_broken_date_is_kept(self):
        a = self.meeting("nodate", None, meta=json.dumps({"title": "x"}))
        b = self.meeting("broken", None, meta="{oops")
        c = self.meeting("baddate", "вчера")
        self.assertEqual(expired_audio([a, b, c], NOW, 21), [])

    def test_timezone_aware_date_is_compared_not_crashing(self):
        d = self.meeting("utc", "2026-10-01T09:00:00+00:00")
        self.assertEqual(self.names(expired_audio([d], NOW, 21)), ["utc/me.ogg", "utc/them.ogg"])

    def test_freshly_written_file_is_kept_even_if_date_says_old(self):
        # Clock was wrong at record time (year 2000), but the file is new: keep it.
        d = self.meeting("wrong-clock", "2000-01-01T09:00:00", mtime=datetime(2026, 12, 21).timestamp())
        self.assertEqual(expired_audio([d], NOW, 21), [])

    def test_only_transcribed_track_is_deleted(self):
        d = self.meeting("one-track", "2026-10-01T09:00:00", tracks=("me",))
        self.assertEqual(self.names(expired_audio([d], NOW, 21)), ["one-track/me.ogg"])

    def test_without_segments_info_audio_is_kept(self):
        d = self.meeting("no-segments", "2026-10-01T09:00:00", tracks=None)
        self.assertEqual(expired_audio([d], NOW, 21), [])

    def test_only_existing_audio_files_listed(self):
        d = self.meeting("one-file", "2026-10-01T09:00:00", audio=("them.ogg",))
        self.assertEqual(self.names(expired_audio([d], NOW, 21)), ["one-file/them.ogg"])

    def test_custom_period(self):
        d = self.meeting("week", "2026-12-14T12:00:00")
        self.assertEqual(self.names(expired_audio([d], NOW, 7)), ["week/me.ogg", "week/them.ogg"])

    def test_has_audio(self):
        d = self.meeting("m", "2026-12-20T09:00:00", audio=())
        self.assertFalse(has_audio(d))
        (d / "me.ogg").write_bytes(b"ogg")
        self.assertTrue(has_audio(d))


class UniqueMeetingsTest(unittest.TestCase):
    def test_same_folder_through_a_symlinked_project_listed_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "meet"
            (real / "m1").mkdir(parents=True)
            alias = Path(tmp) / "alias"
            alias.symlink_to(real)
            self.assertEqual(unique_meetings([[real / "m1"], [alias / "m1"]]), [real / "m1"])


class ParseDaysTest(unittest.TestCase):
    def test_absent_is_21(self):
        self.assertEqual(parse_days({}), 21)

    def test_valid_value(self):
        self.assertEqual(parse_days({"audio_days": 7}), 7)

    def test_invalid_value_means_never(self):
        for bad in ("0", "14", -1, None, 0.0, True, [7]):
            with self.subTest(bad=bad):
                self.assertEqual(parse_days({"audio_days": bad}), 0)

    def test_unreadable_config_means_never(self):
        self.assertEqual(parse_days({}, cfg_unreadable=True), 0)


if __name__ == "__main__":
    unittest.main()
