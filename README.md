# Meet Recorder

Ubuntu (GNOME) app that records calls — Google Meet, Slack, Zoom, Telegram, Discord —
transcribes them locally (GigaAM-v3 for Russian, faster-whisper for the rest) and summarizes
them with Claude.

- Two tracks: `me.ogg` (your mic) and `them.ogg` (call app audio, routed through a
  private PipeWire null sink). The transcript labels lines **Я** / **Собеседники**.
  `me.ogg` follows the mic the call app uses (default mic without a call), switches when
  the call switches and falls back to the default mic when a headset is unplugged; the
  mics used are stored in `meta.json` → `mics`.
- Tray icon: start/stop, red dot while recording, open window. Closing the window keeps
  the app (and a recording) running in the tray.
- Call detection: when a call app (see `MEETREC_APPS`) opens the microphone, a notification
  offers to record; when the call ends during a recording, it offers to stop. Toggle in ☰.
- Projects: each project is a folder you pick (＋ next to the project list); new meetings go
  to the current project's folder. Rename or remove a project in ☰ — files stay on disk.
  The default project is `~/Meetings`.
- Templates of regular meetings (▾ next to the title): a template keeps the language and the
  project and applies them when picked (or typed in full); after that the dropdowns decide.
  A recording from it is titled `<template> DD.MM.YYYY`. Save, update, rename or delete
  templates in the same list.
- Dictionary of terms (☰ → Словарь терминов…, and per template in the ▾ list): names and
  jargon passed to Whisper as `hotwords` for every 30 s window (not `initial_prompt`, which
  faster-whisper drops after the first window here). Whisper keeps ~223 tokens, roughly
  20–40 Russian terms; the rest is cut with a warning. Applied on every (re)transcription.
  GigaAM takes no hints: with it the dictionary works through the correction pass below.
- Correction (☰ → Исправлять транскрипт через Claude, on by default): after recognition
  Claude fixes misheard words, names and terms (with the dictionary), punctuation and case
  into `transcript.clean.md`; `transcript.md` stays as recognized. Claude sees only the
  numbered texts (in parts of ~3000 words), timestamps and speakers are put back line for
  line. A line it rewrote rather than corrected (more changed words than 30% of the line, at
  most 20, + 3; case and punctuation don't count) keeps the original text; an answer with
  lines missing, merged or broken is not saved. The window shows the corrected copy with a
  switch to the original; **Исправить** runs the pass again (also with the setting off). The
  summary is made from the corrected copy. A re-transcription drops the old corrected copy;
  a failed one skips the correction and summary queued with it, a failed correction does not
  stop the summary. **Исправить** writes the current dictionary to the meeting first. The text
  goes to Anthropic, as for the summary; `claude -p` runs with `--setting-sources ""`, without
  your own hooks, plugins and CLAUDE.md.
- Recognition: Russian goes to GigaAM-v3 (`ai-sage/GigaAM-v3`, e2e_rnnt, pinned commit) —
  on a real call it gave better text (punctuation, names, anglicisms) and ran ~3x faster on CPU
  than Whisper large-v3-turbo; uk/en/auto go to Whisper. ☰ → Модель для русского switches
  Russian back to Whisper (with the dictionary); it applies to new and repeated transcriptions.
- Audio retention (☰ → Хранить аудио…, default 21 days, 0 = keep): audio of transcribed
  recordings older than that is deleted for good at start and daily, in every project;
  transcript, summary and meta stay. Kept whenever in doubt: no or empty transcript, a track
  that was not transcribed, unknown age, busy recording, unreadable settings. Shortening
  the period asks before deleting.
- Files: `<project folder>/<date>_<title>/` — audio, `transcript.md`, `summary.md`, `meta.json`.

## Requirements

- PipeWire with `pactl`/`parec`, `ffmpeg` with libopus
- System Python with GTK 4 + libadwaita (`python3-gi`, `gir1.2-adw-1`)
- Recognition venv at `~/.local/share/meet-rec/venv` (Python 3.12, `requirements.txt`, ~1.2 GB):

  ```sh
  V=~/.local/share/meet-rec/venv; uv venv --python 3.12 $V
  uv pip install --python $V/bin/python -r requirements.txt \
    --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
  ```

  Models download to `~/.cache/huggingface` on first use (Whisper turbo ~1.6 GB, GigaAM ~0.4 GB).
- `claude` CLI (summary), GNOME AppIndicator extension (tray)

## Install

```sh
sed "s|@DIR@|$PWD|" local.MeetRec.desktop > ~/.local/share/applications/local.MeetRec.desktop
```

Run from the app menu, or `./meet-rec`. `./meet-rec --hidden` starts in the tray without a window.
To start at login, tick **Запускать при входе в систему** in the ☰ menu.

## Settings (env)

- `MEETREC_DIR` — folder of the default project (default `~/Meetings`)
- Config: `$XDG_CONFIG_HOME/meet-rec.json` (default `~/.config/meet-rec.json`)
- `MEETREC_APPS` — comma list matched against the app/process name of audio streams
  (default `chrome,chromium,firefox,slack,zoom,telegram,discord`)

## Tests

```sh
~/.local/share/meet-rec/venv/bin/python -m unittest test_transcribe test_clean test_autostart test_calls test_projects test_templates test_terms test_retention test_recorder
```

Quitting leaves nothing behind: «Выход» stops the recording at once (PipeWire modules unloaded,
mic released) and quits when the transcription and summary are done; SIGTERM or logout stops
the recording and the transcription/summary processes and quits (a few seconds while the
audio files are finalized). PipeWire keeps modules after the process that loaded them dies, so
each recording runs a small guard (`recorder.py --guard`, in its own systemd scope): if the
app is killed or crashes, even with its whole scope (systemd-oomd), it moves the call audio
back to the speakers and unloads the modules within a second; its errors go to
`~/.local/state/meet-rec-guard.log`. Audio is flushed page by page, so such a kill loses under
a second of it. GigaAM's temporary audio slices are removed on SIGTERM, and slices of a
process killed outright are removed by the next transcription.
Closing the window keeps the app in the tray.

Tell other participants the call is being recorded.
