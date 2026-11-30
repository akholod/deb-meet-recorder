"""Detect calls: a call app (see recorder.APPS) holding the microphone means a call is on."""
import json
import subprocess

from recorder import is_call_app

START_POLLS = 2    # consecutive polls with the mic open before a call counts (skips brief mic checks)
END_GRACE_S = 15   # mic closed this long before a call counts as over (mute, device switch, rejoin)


class CallWatcher:
    """One app: turns "is it using the mic right now" samples into started/ended events."""

    def __init__(self):
        self.in_call = False
        self.seen = 0           # consecutive active samples while not in a call
        self.last_active = 0.0

    def update(self, active, now):
        if active:
            self.last_active = now
            if self.in_call:
                return None
            self.seen += 1
            if self.seen >= START_POLLS:
                self.in_call, self.seen = True, 0
                return "started"
            return None
        self.seen = 0
        if self.in_call and now - self.last_active >= END_GRACE_S:
            self.in_call = False
            return "ended"
        return None


class CallsWatcher:
    """All call apps, each tracked on its own: Discord idling in a voice channel must not
    hide a Zoom call that starts later."""

    def __init__(self):
        self.apps = {}

    def update(self, names, now):
        events = []
        for name in set(names) | set(self.apps):
            event = self.apps.setdefault(name, CallWatcher()).update(name in names, now)
            if event:
                events.append((event, name))
        return sorted(events)

    def in_call(self):
        return any(w.in_call for w in self.apps.values())


def prompt_for(event, recording, still_in_call):
    """Which notification an event leads to: "record", "stop", "withdraw" or None."""
    if event == "started":
        return "withdraw" if recording else "record"   # while recording: the call is back
    if event == "ended" and not still_in_call:
        return "stop" if recording else "withdraw"
    return None


def mic_users():
    """Names of call apps that currently capture audio. Raises when PipeWire can't be asked,
    so a hiccup is skipped instead of being read as "the call ended"."""
    r = subprocess.run(["pactl", "-f", "json", "list", "source-outputs"],
                       capture_output=True, text=True, timeout=5)
    if r.returncode:
        raise RuntimeError(f"pactl exited {r.returncode}")
    names = []
    for so in json.loads(r.stdout or "[]"):
        props = so.get("properties") or {}
        if is_call_app(props):
            names.append(props.get("application.name") or props.get("application.process.binary", "?"))
    return names
