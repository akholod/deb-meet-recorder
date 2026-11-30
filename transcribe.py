"""Transcribe a meeting folder: me.ogg (mic) + them.ogg (call app) -> transcript.md.
Usage: transcribe.py DIR [--lang ru|uk|en|auto] [--model large-v3-turbo]
Runs under the faster-whisper venv. Prints 'PROGRESS <0..1>' lines for the UI."""
import re
import unicodedata
from pathlib import Path

from terms import is_term_echo
from difflib import SequenceMatcher

ME, THEM = "Я", "Собеседники"
ECHO_RATIO = 0.6     # text similarity above which a mic segment is the speakers' echo
ECHO_SLACK_S = 2.0   # time tolerance when matching an echo to the original
ECHO_MIN_WORDS = 3   # shorter fragments are only dropped on a near-exact text match
JOIN_GAP_S = 5.0     # same speaker, pause shorter than this -> one paragraph
HALLUCINATION = re.compile(
    r"DimaTorzok|Amara\.org|Редактор субтитров|Субтитры (создавал|сделал)")
# What Whisper "hears" in silence or room noise; dropped only when it is the whole segment.
STOCK_PHRASES = {"продолжение следует", "спасибо за просмотр", "подписывайтесь на канал",
                 "дякую за перегляд", "thanks for watching", "thank you for watching",
                 "subscribe", "suscríbete", "gracias por ver el video"}


def norm(text):
    text = "".join(c for c in text.lower() if not unicodedata.category(c).startswith("P"))
    return " ".join(text.split())


def is_noise(text):
    return not norm(text) or norm(text) in STOCK_PHRASES or bool(HALLUCINATION.search(text))


def is_echo(seg, them):
    """A mic segment that repeats what the speakers played at the same time."""
    start, end, text = seg
    near = [norm(o) for s, e, o in them if s - ECHO_SLACK_S <= end and start <= e + ECHO_SLACK_S]
    t = norm(text)
    if any(SequenceMatcher(None, t, o).ratio() >= ECHO_RATIO for o in near):
        return True
    # A quiet echo is often heard only in part: most of its words appear in what was played.
    # Not for 1-2 words: a real "да" in answer to "...да или нет?" would match too.
    words = t.split()
    if len(words) < ECHO_MIN_WORDS:
        return False
    m = SequenceMatcher(None, words, " ".join(near).split(), autojunk=False)
    return sum(b.size for b in m.get_matching_blocks()) / len(words) >= ECHO_RATIO


def merge(me, them):
    """(start, end, text) lists per track -> [(start, speaker, text)] in time order,
    echo removed, consecutive lines of one speaker joined into paragraphs."""
    tagged = [(s, e, ME, t) for s, e, t in me if not is_echo((s, e, t), them)]
    tagged += [(s, e, THEM, t) for s, e, t in them]
    tagged.sort(key=lambda x: x[0])
    out, last_end = [], 0.0
    for s, e, who, text in tagged:
        if out and out[-1][1] == who and s - last_end < JOIN_GAP_S:
            out[-1] = (out[-1][0], who, out[-1][2] + " " + text)
            last_end = max(last_end, e)
        else:
            out.append((s, who, text))
            last_end = e
    return out


def hms(sec):
    s = int(sec)
    return f"{s // 3600:02}:{s // 60 % 60:02}:{s % 60:02}"


def render(lines):
    return "\n\n".join(f"**[{hms(s)}] {who}:** {text}" for s, who, text in lines) + "\n"


# Level the tracks before VAD and Whisper (in memory; the recorded .ogg stay as they are).
# A quiet mic (-43 dB on a real call) left Whisper with two 4-minute segments; the call side
# clipped at 0 dB.
# - Call side ("them"): dynaudnorm evens out speech per 150 ms frame (max gain 20 dB), then a
#   limiter caps peaks at 0.9. Downmixed to mono first, so the limiter is the last stage;
#   level=0: no auto make-up gain; latency=1: no 5 ms shift.
# - Mic ("me"): one static gain for the whole track from the level of your speech. Dynamic gain
#   would lift pauses where only the speakers' echo plays by up to 20 dB relative to your voice
#   and turn that echo into "Я" lines; a static gain keeps the voice/echo ratio as recorded.
LEVELING = "aformat=channel_layouts=mono,dynaudnorm=f=150:g=15:p=0.9,alimiter=limit=0.9:level=0:latency=1"
MIC_TARGET_DB, MIC_MAX_GAIN_DB, PEAK = -20, 20, 0.9


def mic_gain(x):
    """Static gain (linear) bringing speech to MIC_TARGET_DB: the 95th percentile of 50 ms frame
    RMS above -60 dB is "speech level", not pauses. Never attenuates, never more than +20 dB."""
    import numpy as np
    frames = x[: len(x) // 800 * 800].reshape(-1, 800)
    rms = np.sqrt((frames.astype(np.float64) ** 2).mean(1)) if len(frames) else np.zeros(0)
    loud = rms[rms > 10 ** (-60 / 20)]
    if not loud.size:
        return 1.0
    return float(min(10 ** (MIC_MAX_GAIN_DB / 20), max(1.0, 10 ** (MIC_TARGET_DB / 20) / np.percentile(loud, 95))))


def load_track(path, kind="them"):
    """16 kHz mono float32 of a recorded track, leveled for its kind ("me" or "them");
    None if ffmpeg can't read it."""
    import subprocess, sys
    import numpy as np
    flt = ["-af", LEVELING] if kind != "me" else []
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), *flt, "-ac", "1", "-ar", "16000",
                        "-f", "f32le", "-"], capture_output=True)
    if r.returncode:   # one broken track must not cost the other one
        print(f"skip {Path(path).name}: {r.stderr.decode(errors='replace').strip()}", file=sys.stderr)
        return None
    x = np.frombuffer(r.stdout, dtype=np.float32)
    if kind == "me":   # soft limit after the gain: tanh is ~linear for speech, rounds off peaks
        x = (np.tanh(x * mic_gain(x) / PEAK) * PEAK).astype(np.float32)
    return x


# Recognize speech in groups cut from the track (VAD), each with its true start time. Without
# this, Whisper's own VAD packs speech separated by minutes of silence into one window and a
# segment's timestamps stretch over the silence (a reply said at 06:22 came out as 02:30-06:24),
# which misplaces it and makes the echo check compare it with dozens of other-side lines.
# Whisper gets "islands": speech between pauses longer than MAX_GAP_S, of any length; inside an island
# its own VAD still packs speech densely (speed and context as before). GigaAM will cut islands
# further to 24 s pieces (its short-form limit) with max_len.
MAX_GAP_S = 10.0    # a longer pause always starts a new group, so no segment can span it


def group_speech(chunks, max_gap=MAX_GAP_S, max_len=None):
    """VAD speech chunks [(start_s, end_s)] in order -> contiguous groups [(start_s, end_s)]: a group
    keeps short pauses inside and ends at a pause longer than max_gap (or before exceeding max_len)."""
    groups = []
    for s, e in chunks:
        if groups and s - groups[-1][1] <= max_gap and (max_len is None or e - groups[-1][0] <= max_len):
            groups[-1] = (groups[-1][0], e)
        else:
            groups.append((s, e))
    return groups


def speech_groups(audio, sr=16000):
    """Speech groups of a 16 kHz track, found by faster-whisper's Silero VAD."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    chunks = get_speech_timestamps(audio, VadOptions(max_speech_duration_s=20), sampling_rate=sr)
    return group_speech([(c["start"] / sr, c["end"] / sr) for c in chunks])


def transcribe_track(audio, groups, transcribe, keep, sr=16000):
    """Recognize each speech group separately and yield ("segment", (start, end, text)) in track
    time, plus ("progress", seconds) after every segment and group. transcribe(slice) -> segments
    with .start/.end/.text (relative to the slice); keep(segment) decides what goes in."""
    for g0, g1 in groups:
        piece = audio[int(round(g0 * sr)):int(round(g1 * sr))]
        for s in transcribe(piece):
            st = g0 + min(max(s.start, 0.0), g1 - g0)   # never outside the group, never start > end
            en = max(st, min(g1, g0 + s.end))
            if keep(s):
                yield "segment", (st, en, s.text.strip())
            yield "progress", en
        yield "progress", g1


def dictionary_hotwords(d, model):
    """(hotwords text or None, kept terms) from meta.json, cut to whole terms within Whisper's
    hotwords limit. Prints "WARN ..." for the app when terms were dropped or unreadable;
    a broken dictionary never stops the transcription."""
    import json
    from terms import fit, hotwords_text, parse_terms
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        raw = meta.get("terms") if isinstance(meta, dict) else None
        wanted = parse_terms("\n".join(x for x in raw if isinstance(x, str))) if isinstance(raw, list) else []
        if not wanted:
            return None, []
        from faster_whisper.tokenizer import Tokenizer
        tok = Tokenizer(model.hf_tokenizer, model.model.is_multilingual, task="transcribe", language="en")
        # Same count as faster-whisper's get_prompt: encode(" " + hotwords), limit max_length // 2 - 1.
        kept, dropped = fit(wanted, lambda text: len(tok.encode(" " + text)))
    except Exception as e:  # noqa: BLE001 — optional feature: transcribe without it
        print(f"WARN Словарь не применён: {type(e).__name__}: {e}", flush=True)
        return None, []
    if dropped:
        print(f"WARN Словарь длиннее лимита Whisper: не вошло {len(dropped)} из {len(wanted)} "
              f"терминов (первый не вошедший: {dropped[0]})", flush=True)
    return hotwords_text(kept) or None, kept


def main():
    import argparse, json, os, subprocess, sys
    from pathlib import Path
    import numpy as np
    from faster_whisper import WhisperModel

    p = argparse.ArgumentParser()
    p.add_argument("dir")
    p.add_argument("--lang", default="ru")
    p.add_argument("--model", default="large-v3-turbo")
    a = p.parse_args()
    d = Path(a.dir)
    revisions = {"large-v3-turbo": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"}

    tracks = {name: load_track(d / f"{name}.ogg", name) for name in ("me", "them") if (d / f"{name}.ogg").exists()}
    tracks = {k: v for k, v in tracks.items() if v is not None and v.size}
    if not tracks:
        sys.exit("нет пригодных аудиодорожек")
    total = sum(x.size for x in tracks.values()) / 16000 or 1
    model = WhisperModel(a.model, device="cpu", compute_type="int8",
                         cpu_threads=os.cpu_count(), revision=revisions.get(a.model))
    hotwords, kept_terms = dictionary_hotwords(d, model)
    print("PROGRESS 0", flush=True)
    done, segs = 0.0, {"me": [], "them": []}
    def keep(s):
        silent = s.no_speech_prob > 0.6 and s.avg_logprob < -0.7   # noise read as words
        return not silent and not is_noise(s.text) and not is_term_echo(s.text, kept_terms)

    for name, audio in tracks.items():
        lang = None if a.lang == "auto" else a.lang
        if lang is None:   # once per track: a lone "окей" island would otherwise be detected as English
            lang = model.detect_language(audio, vad_filter=True)[0]

        def transcribe(piece, lang=lang):
            # hotwords, not initial_prompt: without condition_on_previous_text faster-whisper drops
            # the initial prompt after the first 30 s window; hotwords go into every window.
            return model.transcribe(piece, language=lang, hotwords=hotwords, vad_filter=True,
                                    beam_size=5, condition_on_previous_text=False)[0]

        for kind, value in transcribe_track(audio, speech_groups(audio), transcribe, keep):
            if kind == "segment":
                segs[name].append(value)
            else:
                print(f"PROGRESS {min(1, (done + value) / total):.3f}", flush=True)
        done += audio.size / 16000

    def atomic(name, text):   # a crash mid-write must not leave a truncated transcript behind
        tmp = d / (name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, d / name)
    # "tracks": which audio the transcript was made from; retention deletes only those.
    atomic("segments.json", json.dumps({**segs, "tracks": sorted(tracks)}, ensure_ascii=False))
    atomic("transcript.md", render(merge(segs["me"], segs["them"])))
    print("PROGRESS 1", flush=True)


if __name__ == "__main__":
    main()
