"""Audio retention: recordings older than N days lose their audio; text (transcript, summary, meta) stays.
Deletion is final on purpose: the point is to free disk space, which a trash folder would not.
Every doubt keeps the audio: unknown age, empty transcript, a track that was not transcribed,
a setting that can't be read."""
import json
from datetime import datetime, timedelta
from pathlib import Path

AUDIO = ("me.ogg", "them.ogg")
DEFAULT_DAYS = 21


def parse_days(cfg, cfg_unreadable=False):
    """Retention period from the config. Absent -> 21. Present but invalid, or a config file that
    exists but can't be read -> 0 (never delete): a broken setting must not turn deletion on."""
    if cfg_unreadable:
        return 0
    if "audio_days" not in cfg:
        return DEFAULT_DAYS
    d = cfg["audio_days"]
    return d if isinstance(d, int) and not isinstance(d, bool) and d >= 0 else 0


def started(meeting_dir):
    """Start time from meta.json as naive local time, or None when it can't be trusted."""
    try:
        meta = json.loads((Path(meeting_dir) / "meta.json").read_text(encoding="utf-8"))
        t = datetime.fromisoformat(meta["started"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return t.astimezone().replace(tzinfo=None) if t.tzinfo else t


def has_text(meeting_dir):
    """A transcript with words in it. Silence, filtered noise or a failed run gives an empty one."""
    try:
        return bool((Path(meeting_dir) / "transcript.md").read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError):
        return False


def transcribed_tracks(meeting_dir):
    """Tracks the transcript was made from (segments.json "tracks"); older transcripts: both."""
    try:
        tracks = json.loads((Path(meeting_dir) / "segments.json").read_text(encoding="utf-8")).get("tracks")
    except (OSError, ValueError, AttributeError):
        return ()
    return tuple(f for f in AUDIO if f.removesuffix(".ogg") in tracks) if isinstance(tracks, list) else AUDIO


def expired_audio(meeting_dirs, now, days, busy=lambda path: False):
    """Audio files to delete: the recording started more than `days` days ago (and the file itself
    is that old, against a wrong clock), it has a non-empty transcript made from this track, and
    it is not being recorded or processed. days <= 0 means "never delete"."""
    if days <= 0:
        return []
    cutoff = now - timedelta(days=days)
    out = []
    for d in map(Path, meeting_dirs):
        t = started(d)
        if t is None or t >= cutoff or busy(d) or not has_text(d):
            continue
        for name in transcribed_tracks(d):
            f = d / name
            try:
                if f.is_file() and datetime.fromtimestamp(f.stat().st_mtime) < cutoff:
                    out.append(f)
            except OSError:
                continue
    return out


def unique_meetings(dir_lists):
    """Meeting folders from all projects, each real folder once (symlinked or nested projects)."""
    seen, out = set(), []
    for dirs in dir_lists:
        for d in dirs:
            key = Path(d).resolve()
            if key not in seen:
                seen.add(key)
                out.append(Path(d))
    return out


def has_audio(meeting_dir):
    return any((Path(meeting_dir) / name).is_file() for name in AUDIO)
