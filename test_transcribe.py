import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from transcribe import (dictionary_hotwords, engine_for, gigaam_transcriber, group_speech, is_noise, load_track,
                        merge, readable, render, segments_doc, transcribe_track, write_wav)

ME, THEM = "Я", "Собеседники"


class Noise(unittest.TestCase):
    def test_stock_phrase_alone_is_noise(self):
        self.assertTrue(is_noise(" ¡Suscríbete!"))

    def test_subtitle_credits_are_noise(self):
        self.assertTrue(is_noise("Субтитры сделал DimaTorzok"))

    def test_stock_words_inside_real_speech_are_kept(self):
        self.assertFalse(is_noise("Спасибо за просмотр макета, давайте обсудим цвета"))

    def test_punctuation_only_is_noise(self):
        self.assertTrue(is_noise(" ... "))


class Merge(unittest.TestCase):
    def test_interleaves_tracks_by_start_time(self):
        out = merge(me=[(0, 2, "Привет")], them=[(3, 5, "Здравствуйте")])
        self.assertEqual(out, [(0, ME, "Привет"), (3, THEM, "Здравствуйте")])

    def test_drops_mic_echo_of_speakers(self):
        out = merge(me=[(10.5, 13.4, "давайте начнем встречу")],
                    them=[(10, 13, "Давайте начнём встречу.")])
        self.assertEqual(out, [(10, THEM, "Давайте начнём встречу.")])

    def test_drops_echo_fragment_of_longer_phrase(self):
        out = merge(me=[(7.5, 10.3, "el fin de semana")],
                    them=[(6.8, 14.1, "especialmente el fin de semana o el verano")])
        self.assertEqual(out, [(6.8, THEM, "especialmente el fin de semana o el verano")])

    def test_keeps_short_reply_with_similar_letters(self):
        out = merge(me=[(1.2, 2, "Туда.")], them=[(0, 1, "Куда?")])
        self.assertEqual(out, [(0, THEM, "Куда?"), (1.2, ME, "Туда.")])

    def test_keeps_da_after_dva(self):
        out = merge(me=[(1.2, 2, "Да.")], them=[(0, 1, "Два?")])
        self.assertEqual(out, [(0, THEM, "Два?"), (1.2, ME, "Да.")])

    def test_drops_short_near_exact_echo(self):
        out = merge(me=[(0.5, 1.5, "Окей, давайте.")], them=[(0, 1, "Окей, давай.")])
        self.assertEqual(out, [(0, THEM, "Окей, давай.")])

    def test_drops_short_exact_echo(self):
        out = merge(me=[(0.3, 1, "да")], them=[(0, 1, "Да.")])
        self.assertEqual(out, [(0, THEM, "Да.")])

    def test_keeps_short_reply_over_other_speech(self):
        out = merge(me=[(10, 11, "Да.")], them=[(9, 13, "Мы перенесли релиз на пятницу")])
        self.assertEqual(out, [(9, THEM, "Мы перенесли релиз на пятницу"), (10, ME, "Да.")])

    def test_keeps_short_reply_that_repeats_a_word_of_the_question(self):
        out = merge(me=[(10, 11, "да")], them=[(9, 12, "вы согласны да или нет")])
        self.assertEqual(out, [(9, THEM, "вы согласны да или нет"), (10, ME, "да")])

    def test_keeps_same_words_said_later(self):
        out = merge(me=[(100, 102, "Да, согласен")], them=[(10, 12, "Да, согласен")])
        self.assertEqual(out, [(10, THEM, "Да, согласен"), (100, ME, "Да, согласен")])

    def test_keeps_overlapping_different_speech(self):
        out = merge(me=[(10, 12, "Подожди, у меня вопрос")], them=[(10, 13, "Итак, по бюджету")])
        self.assertEqual(out, [(10, ME, "Подожди, у меня вопрос"), (10, THEM, "Итак, по бюджету")])

    def test_joins_one_speaker_with_short_pause(self):
        out = merge(me=[(0, 2, "Раз."), (3, 4, "Два.")], them=[])
        self.assertEqual(out, [(0, ME, "Раз. Два.")])

    def test_pause_of_1_5_s_starts_new_paragraph(self):
        out = merge(me=[(0, 2, "Раз."), (3.5, 4, "Два.")], them=[])
        self.assertEqual(out, [(0, ME, "Раз."), (3.5, ME, "Два.")])

    def test_pause_just_under_1_5_s_joins(self):
        out = merge(me=[(0, 2, "Раз."), (3.4, 4, "Два.")], them=[])
        self.assertEqual(out, [(0, ME, "Раз. Два.")])

    def test_paragraph_of_exactly_60_s_kept_whole(self):
        out = merge(me=[], them=[(10, 40, "Раз."), (40.5, 70, "Два.")])
        self.assertEqual(out, [(10, THEM, "Раз. Два.")])

    def test_segment_past_60_s_starts_new_paragraph_with_its_timestamp(self):
        out = merge(me=[], them=[(10, 40, "Раз."), (40.5, 70.5, "Два."), (71, 75, "Три.")])
        self.assertEqual(out, [(10, THEM, "Раз."), (40.5, THEM, "Два. Три.")])

    def test_long_segment_that_would_pass_60_s_starts_new_paragraph(self):
        out = merge(me=[], them=[(0, 10, "Раз."), (10.5, 80, "Два.")])
        self.assertEqual(out, [(0, THEM, "Раз."), (10.5, THEM, "Два.")])

    def test_next_segment_after_paragraph_over_60_s_splits(self):
        out = merge(me=[], them=[(0, 75, "Раз."), (75.5, 77, "Два.")])
        self.assertEqual(out, [(0, THEM, "Раз."), (75.5, THEM, "Два.")])

    def test_pause_counted_from_paragraph_end_not_nested_segment(self):
        out = merge(me=[], them=[(0, 20, "Раз."), (5, 6, "Два."), (21, 22, "Три.")])
        self.assertEqual(out, [(0, THEM, "Раз. Два. Три.")])

    def test_pause_of_1_5_s_in_inexact_floats_splits(self):
        out = merge(me=[(0, 0.8, "Раз."), (2.3, 3, "Два.")], them=[])
        self.assertEqual(out, [(0, ME, "Раз."), (2.3, ME, "Два.")])

    def test_removed_echo_does_not_break_speakers_paragraph(self):
        out = merge(me=[(5, 6, "давайте начнем встречу")], them=[(0, 5, "Давайте начнём встречу."), (5.5, 9, "Итак.")])
        self.assertEqual(out, [(0, THEM, "Давайте начнём встречу. Итак.")])

    def test_other_speaker_breaks_paragraph(self):
        out = merge(me=[(0, 2, "Раз."), (3.5, 4, "Три.")], them=[(2.5, 3, "Два.")])
        self.assertEqual(out, [(0, ME, "Раз."), (2.5, THEM, "Два."), (3.5, ME, "Три.")])


class GroupSpeechTest(unittest.TestCase):
    """Islands split at pauses longer than 10 s (MAX_GAP_S)."""

    def test_short_pauses_stay_in_one_island(self):
        self.assertEqual(group_speech([(1, 3), (4, 6), (12, 14)]), [(1, 14)])

    def test_reply_minutes_later_gets_its_own_island(self):
        # The daily-call case: replies minutes apart must not share an island.
        self.assertEqual(group_speech([(70, 71), (148, 150), (382, 384)]), [(70, 71), (148, 150), (382, 384)])

    def test_11_s_pause_splits(self):
        self.assertEqual(group_speech([(0, 1), (12, 13)]), [(0, 1), (12, 13)])

    def test_pause_of_exactly_10_s_kept(self):
        self.assertEqual(group_speech([(0, 2), (12, 14)]), [(0, 14)])

    def test_islands_have_no_length_limit(self):
        self.assertEqual(group_speech([(0, 10), (11, 20), (21, 30)]), [(0, 30)])

    def test_max_len_cuts_pieces_for_gigaam(self):
        self.assertEqual(group_speech([(0, 10), (11, 20), (21, 30)], max_len=24), [(0, 20), (21, 30)])

    def test_no_speech_no_islands(self):
        self.assertEqual(group_speech([]), [])


def seg(start, end, text, keep=True):
    return SimpleNamespace(start=start, end=end, text=f" {text} ", keep=keep)


class TranscribeTrackTest(unittest.TestCase):
    """The per-group loop against a fake model: times, slices, clamping, filtering, progress."""

    def run_track(self, groups, results, audio_s=200):
        import numpy as np
        audio = np.zeros(audio_s * 16000, np.float32)
        pieces = []

        def transcribe(piece):
            pieces.append(len(piece))
            return results.pop(0)

        out = list(transcribe_track(audio, groups, transcribe, keep=lambda s: s.keep))
        return [v for k, v in out if k == "segment"], [v for k, v in out if k == "progress"], pieces

    def test_times_are_offset_by_group_start(self):
        segs, _, _ = self.run_track([(10, 20), (100, 103)], [[seg(0.5, 2, "а")], [seg(1, 2.5, "б")]])
        self.assertEqual(segs, [(10.5, 12, "а"), (101, 102.5, "б")])

    def test_slices_are_cut_in_samples(self):
        _, _, pieces = self.run_track([(10, 20), (100, 103)], [[], []])
        self.assertEqual(pieces, [160000, 48000])

    def test_segment_kept_inside_its_group(self):
        segs, _, _ = self.run_track([(100, 103)], [[seg(25, 28, "x"), seg(2, 9, "y")]])
        self.assertEqual(segs, [(103, 103, "x"), (102, 103, "y")])

    def test_filtered_segments_dropped(self):
        segs, _, _ = self.run_track([(0, 5)], [[seg(0, 1, "шум", keep=False), seg(1, 2, "да")]])
        self.assertEqual(segs, [(1, 2, "да")])

    def test_progress_after_every_segment_monotonic_up_to_last_group_end(self):
        _, progress, _ = self.run_track([(0, 50), (60, 61)], [[seg(1, 10, "a"), seg(10, 40, "b")], [seg(0, 1, "c")]])
        self.assertEqual(progress, [10, 40, 50, 61, 61])


class EngineForTest(unittest.TestCase):
    """GigaAM knows only Russian: every other language stays on Whisper whatever the setting."""

    def test_russian_with_gigaam_setting(self):
        self.assertEqual(engine_for("ru", "gigaam"), "gigaam")

    def test_russian_with_whisper_setting(self):
        self.assertEqual(engine_for("ru", "whisper"), "whisper")

    def test_other_languages_always_whisper(self):
        self.assertEqual([engine_for(lang, "gigaam") for lang in ("uk", "en", "auto")],
                         ["whisper", "whisper", "whisper"])


class GigaamTranscriberTest(unittest.TestCase):
    """GigaAM reads only files: each piece goes to it as a 16 kHz 16-bit mono WAV,
    at most 24 s at a time (its limit is 25 s), and comes back as segments in piece time."""

    def fake(self, texts):
        calls = []

        def recognize(path):
            import wave
            with wave.open(path) as w:
                calls.append((w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()))
            return texts.pop(0)
        return recognize, calls

    def test_piece_becomes_one_segment_spanning_it(self):
        import numpy as np
        recognize, calls = self.fake([" Привет, Лёш. "])
        segs = gigaam_transcriber(recognize)(np.zeros(3 * 16000, np.float32))
        self.assertEqual([(s.start, s.end, s.text) for s in segs], [(0.0, 3.0, "Привет, Лёш.")])
        self.assertEqual(calls, [(16000, 1, 2, 48000)])

    def test_empty_text_gives_no_segment(self):
        import numpy as np
        recognize, _ = self.fake(["  "])
        self.assertEqual(gigaam_transcriber(recognize)(np.zeros(16000, np.float32)), [])

    def test_piece_over_24_s_sent_in_slices(self):
        import numpy as np
        recognize, calls = self.fake(["раз", "два"])
        segs = gigaam_transcriber(recognize)(np.zeros(30 * 16000, np.float32))
        self.assertEqual([(s.start, s.end, s.text) for s in segs], [(0.0, 24.0, "раз"), (24.0, 30.0, "два")])
        self.assertEqual([c[3] for c in calls], [384000, 96000])

    def test_segments_land_at_track_time(self):
        import numpy as np
        recognize, _ = self.fake(["Да, сегодня добавлю."])
        out = list(transcribe_track(np.zeros(200 * 16000, np.float32), [(100, 103)],
                                    gigaam_transcriber(recognize), keep=lambda s: True))
        self.assertEqual([v for k, v in out if k == "segment"], [(100.0, 103.0, "Да, сегодня добавлю.")])


class WriteWavTest(unittest.TestCase):
    def test_samples_scaled_to_16_bit_and_clipped(self):
        import wave
        import numpy as np
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.wav"
            write_wav(path, np.array([0.5, -0.5, 1.5, -1.5], np.float32))
            with wave.open(str(path)) as w:
                pcm = np.frombuffer(w.readframes(4), "<i2").tolist()
        self.assertEqual(pcm, [16383, -16383, 32767, -32767])


class SegmentsDocTest(unittest.TestCase):
    """segments.json "tracks" lets retention delete audio: only transcribed tracks may be listed."""

    def test_unreadable_and_empty_tracks_not_listed(self):
        import numpy as np
        tracks = readable({"me": None, "them": np.ones(160, np.float32)})
        self.assertEqual(segments_doc({"me": [], "them": []}, tracks, "gigaam")["tracks"], ["them"])

    def test_empty_track_not_listed(self):
        import numpy as np
        tracks = readable({"me": np.zeros(0, np.float32), "them": np.ones(160, np.float32)})
        self.assertEqual(sorted(tracks), ["them"])

    def test_document_keeps_segments_and_engine(self):
        doc = segments_doc({"me": [(0, 1, "да")], "them": []}, {"them": None, "me": None}, "whisper")
        self.assertEqual(doc, {"me": [(0, 1, "да")], "them": [], "tracks": ["me", "them"], "engine": "whisper"})


class ImportBoundaryTest(unittest.TestCase):
    """app.py runs under the system Python (no numpy, no venv) and imports these modules."""

    def test_ui_side_modules_import_under_system_python(self):
        import subprocess
        here = Path(__file__).resolve().parent
        r = subprocess.run(["/usr/bin/python3", "-I", "-c",
                            f"import sys; sys.path.insert(0, {str(here)!r}); import transcribe, clean"],
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))


class Render(unittest.TestCase):
    def test_formats_timestamp_and_speaker(self):
        self.assertEqual(render([(3725.9, ME, "Текст")]), "**[01:02:05] Я:** Текст\n")


def make_audio(path, lavfi):
    import subprocess
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", lavfi, "-ac", "1", "-ar", "48000",
                    "-c:a", "libopus", "-b:a", "64k", str(path)], check=True)


def db(x):
    import numpy as np
    return 20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-12)


class LoadTrackTest(unittest.TestCase):
    """Leveling before recognition, on the real ffmpeg: quiet speech up, clipping down."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_quiet_track_made_at_least_10_db_louder(self):
        import subprocess
        import numpy as np
        make_audio(self.dir / "quiet.ogg", "sine=frequency=300:duration=8,volume=0.1")
        raw = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.dir / "quiet.ogg"), "-ac", "1",
                                            "-ar", "16000", "-f", "f32le", "-"], check=True,
                                           capture_output=True).stdout, np.float32)
        self.assertLess(db(raw), -35)   # setup: really quiet
        self.assertGreater(db(load_track(self.dir / "quiet.ogg")[16000:]), db(raw[16000:]) + 10)

    def test_clipping_track_capped_at_0_9(self):
        make_audio(self.dir / "loud.ogg", "sine=frequency=300:duration=8,volume=8")   # driven into clipping
        audio = load_track(self.dir / "loud.ogg")
        self.assertLessEqual(float(abs(audio).max()), 0.9 + 0.01)

    def test_silence_stays_silent(self):
        make_audio(self.dir / "silence.ogg", "anullsrc=r=48000:cl=mono,atrim=duration=5")
        audio = load_track(self.dir / "silence.ogg")
        self.assertLess(float(abs(audio).max()), 1e-3)

    def raw(self, path):
        import subprocess
        import numpy as np
        return np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "16000",
                                             "-f", "f32le", "-"], check=True, capture_output=True).stdout, np.float32)

    def test_call_side_noise_raised_at_most_20_db(self):
        make_audio(self.dir / "noise.ogg", "anoisesrc=color=pink:amplitude=0.01:duration=20:seed=1")   # ~ -55 dB
        self.assertLessEqual(db(load_track(self.dir / "noise.ogg")), db(self.raw(self.dir / "noise.ogg")) + 21)

    def test_stereo_input_still_capped_at_0_9(self):
        import subprocess
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=300:duration=6,volume=8",
                        "-ac", "2", "-c:a", "libopus", "-b:a", "96k", str(self.dir / "stereo.ogg")], check=True)
        self.assertLessEqual(float(abs(load_track(self.dir / "stereo.ogg")).max()), 0.9 + 0.01)

    def test_no_time_shift_and_same_length(self):
        # A 300 Hz burst starting at exactly 3.0 s must start at 3.0 s after leveling, in both tracks.
        import numpy as np
        make_audio(self.dir / "burst.ogg", "sine=frequency=300:duration=6,volume=0.5,"
                                           "volume=enable='lt(t,3)':volume=0")
        raw = self.raw(self.dir / "burst.ogg")
        onset = lambda x: int(np.argmax(np.abs(x) > 0.01))
        for kind in ("them", "me"):
            with self.subTest(kind=kind):
                out = load_track(self.dir / "burst.ogg", kind)
                self.assertEqual(len(out), len(raw))
                self.assertLessEqual(abs(onset(out) - onset(raw)), 32)   # 2 ms at 16 kHz

    def test_mic_quiet_speech_raised_at_least_10_db(self):
        make_audio(self.dir / "quiet.ogg", "sine=frequency=300:duration=8,volume=0.1")
        self.assertGreater(db(load_track(self.dir / "quiet.ogg", "me")), db(self.raw(self.dir / "quiet.ogg")) + 10)

    def test_mic_keeps_voice_to_echo_ratio(self):
        # 4 s of "voice" then 4 s of "echo" 40 dB quieter: a static gain keeps that 40 dB gap.
        import numpy as np
        make_audio(self.dir / "echo.ogg", "sine=frequency=300:duration=8,volume=0.3,"
                                          "volume=enable='gte(t,4)':volume=0.01")
        raw, out = self.raw(self.dir / "echo.ogg"), load_track(self.dir / "echo.ogg", "me")
        gap = lambda x: db(x[8000:56000]) - db(x[72000:120000])
        self.assertAlmostEqual(gap(out), gap(raw), delta=1.5)

    def test_mic_voice_already_at_target_not_boosted_by_long_pauses(self):
        # 2 s of voice just above the -20 dB target, then 8 s of quiet room noise: the gain follows the voice,
        # not the pauses, so the voice stays where it is.
        import subprocess
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=300:duration=2,volume=1.2",
                        "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.01:duration=8:seed=2",
                        "-filter_complex", "[0][1]concat=n=2:v=0:a=1", "-ac", "1", "-c:a", "libopus", "-b:a", "64k",
                        str(self.dir / "voice_pause.ogg")], check=True)
        raw, out = self.raw(self.dir / "voice_pause.ogg"), load_track(self.dir / "voice_pause.ogg", "me")
        self.assertAlmostEqual(db(out[4000:28000]), db(raw[4000:28000]), delta=1.5)

    def test_mic_noise_raised_at_most_20_db_and_peaks_capped(self):
        make_audio(self.dir / "noise.ogg", "anoisesrc=color=pink:amplitude=0.01:duration=20:seed=1")
        out = load_track(self.dir / "noise.ogg", "me")
        self.assertLessEqual(db(out), db(self.raw(self.dir / "noise.ogg")) + 20.5)
        make_audio(self.dir / "loud.ogg", "sine=frequency=300:duration=4,volume=8")
        self.assertLessEqual(float(abs(load_track(self.dir / "loud.ogg", "me")).max()), 0.9)

    def test_unreadable_track_is_none(self):
        (self.dir / "broken.ogg").write_bytes(b"not audio")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(load_track(self.dir / "broken.ogg"))


# The real large-v3-turbo tokenizer (pinned revision), so counts match faster-whisper exactly.
TOKENIZER_JSON = (Path.home() / ".cache/huggingface/hub/models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"
                  "/snapshots/0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf/tokenizer.json")


class DictionaryHotwordsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tokenizers
        from faster_whisper.tokenizer import Tokenizer
        hf = tokenizers.Tokenizer.from_file(str(TOKENIZER_JSON))
        cls.model = SimpleNamespace(hf_tokenizer=hf, model=SimpleNamespace(is_multilingual=True))
        cls.tok = Tokenizer(hf, True, task="transcribe", language="ru")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_with(self, meta_text):
        (self.dir / "meta.json").write_text(meta_text, encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = dictionary_hotwords(self.dir, self.model)
        return result, out.getvalue()

    def test_no_terms_no_hotwords_no_warning(self):
        self.assertEqual(self.run_with(json.dumps({"title": "x"})), ((None, []), ""))

    def test_short_dictionary_passed_whole(self):
        result, out = self.run_with(json.dumps({"terms": ["Олег", "Jira", 5]}))
        self.assertEqual(result, ("Олег, Jira", ["Олег", "Jira"]))
        self.assertEqual(out, "")

    def test_long_dictionary_fits_whisper_limit_with_warning(self):
        terms = [f"Термин{i} Продукт{i}" for i in range(200)]
        (hotwords, kept), out = self.run_with(json.dumps({"terms": terms}, ensure_ascii=False))
        # faster-whisper keeps hotwords_tokens[: 448 // 2 - 1] of encode(" " + hotwords): nothing is cut there.
        self.assertLessEqual(len(self.tok.encode(" " + hotwords)), 223)
        self.assertEqual(kept, terms[:len(kept)])
        self.assertGreater(len(kept), 0)
        self.assertTrue(out.startswith("WARN "))
        self.assertIn(f"не вошло {200 - len(kept)} из 200", out)

    def test_dictionary_of_exactly_223_tokens_is_kept_whole(self):
        # Counted like faster-whisper: encode(" " + hotwords). "Vitest" costs one token less with the
        # leading space, so a count without it would wrongly drop the last term here.
        from terms import hotwords_text
        count = lambda ts: len(self.tok.encode(" " + hotwords_text(ts)))
        terms = ["Vitest"]
        i = 0
        while count(terms) < 215:
            terms.append(f"Слово{i}")
            i += 1
        for j in range(1000):   # top up to exactly 223 with a short term
            candidate = terms + [f"q{j}"]
            if count(candidate) == 223:
                terms = candidate
                break
        else:
            while count(terms) < 223:
                terms.append(f"z{len(terms)}")
        self.assertEqual(count(terms), 223, "test setup: could not build a 223-token dictionary")
        (hotwords, kept), out = self.run_with(json.dumps({"terms": terms}, ensure_ascii=False))
        self.assertEqual(kept, terms)
        self.assertEqual(out, "")

    def test_unreadable_meta_warns_and_continues(self):
        result, out = self.run_with("{broken")
        self.assertEqual(result, (None, []))
        self.assertTrue(out.startswith("WARN Словарь не применён"))


if __name__ == "__main__":
    unittest.main()
