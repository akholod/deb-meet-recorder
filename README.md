# Meet Recorder

Ubuntu (GNOME) app that records calls — Google Meet, Slack, Zoom, Telegram, Discord —
transcribes them locally with faster-whisper and summarizes them with Claude.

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
- Audio retention (☰ → Хранить аудио…, default 21 days, 0 = keep): audio of transcribed
  recordings older than that is deleted for good at start and daily, in every project;
  transcript, summary and meta stay. Kept whenever in doubt: no or empty transcript, a track
  that was not transcribed, unknown age, busy recording, unreadable settings. Shortening
  the period asks before deleting.
- Files: `<project folder>/<date>_<title>/` — audio, `transcript.md`, `summary.md`, `meta.json`.

## Requirements

- PipeWire with `pactl`/`parec`, `ffmpeg` with libopus
- System Python with GTK 4 + libadwaita (`python3-gi`, `gir1.2-adw-1`)
- faster-whisper venv at `~/.local/share/faster-whisper/venv`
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
~/.local/share/faster-whisper/venv/bin/python -m unittest test_transcribe test_autostart test_calls test_projects test_templates test_terms test_retention test_recorder
```

If the app is killed mid-recording, its PipeWire loopbacks may keep the mic open (GNOME shows
the mic in use) until the app starts again and cleans them up.

Tell other participants the call is being recorded.
