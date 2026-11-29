"""Start at login hidden in the tray, via an XDG autostart entry."""
import os
from pathlib import Path

NAME = "local.MeetRec.desktop"


def autostart_dir():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart"


def entry(launcher):
    return ("[Desktop Entry]\nType=Application\nName=Meet Recorder\n"
            f"Exec={launcher} --hidden\nIcon=audio-input-microphone\nTerminal=false\n"
            "X-GNOME-Autostart-enabled=true\nNoDisplay=true\n")


def is_enabled(directory=None):
    return ((directory or autostart_dir()) / NAME).is_file()


def set_enabled(on, launcher, directory=None):
    path = (directory or autostart_dir()) / NAME
    if on:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(entry(launcher), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
