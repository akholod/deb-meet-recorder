"""Record a call as two tracks: me.ogg (default mic) and them.ogg (call apps' audio).
Call apps' streams are moved to a private null sink "meetrec"; a loopback plays it
on the default output so you still hear the call. Everything is undone on stop()."""
import ctypes
import json
import os
import signal
import subprocess
import threading

SINK = "meetrec"
# Matched case-insensitively against application.name and application.process.binary.
APPS = tuple(a.strip().lower() for a in os.environ.get(
    "MEETREC_APPS", "chrome,chromium,firefox,slack,zoom,telegram,discord").split(",") if a.strip())


_prctl = ctypes.CDLL("libc.so.6").prctl   # loaded now: after fork only async-safe calls


def die_with_parent():
    """preexec_fn: the child gets SIGTERM when the app dies, however it dies."""
    _prctl(1, int(signal.SIGTERM))   # PR_SET_PDEATHSIG


def pactl(*args, check=False):
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5)
    if check and r.returncode:
        raise RuntimeError(f"pactl {args[0]} {args[1] if len(args) > 1 else ''}: {r.stderr.strip()}")
    return r.stdout.strip() if not r.returncode else ""


def sink_inputs():
    try:
        return json.loads(pactl("-f", "json", "list", "sink-inputs") or "[]")
    except json.JSONDecodeError:
        return []


def is_call_app(props):
    props = props or {}
    name = (props.get("application.name", "") + " " +
            props.get("application.process.binary", "")).lower()
    return any(app in name for app in APPS)


def our_modules():
    """ids of modules this tool loaded earlier (also after a crash)."""
    ids = []
    for line in pactl("list", "short", "modules").splitlines():
        parts = line.split("\t")
        if len(parts) > 2 and (f"sink_name={SINK}" in parts[2] or f"source={SINK}.monitor" in parts[2]):
            ids.append(parts[0])
    return ids


def sink_index(name):
    for line in pactl("list", "short", "sinks").splitlines():
        parts = line.split("\t")
        if len(parts) > 1 and parts[1] == name:
            return parts[0]
    return None


class Recorder:
    def __init__(self, out_dir):
        self.out_dir = out_dir
        self.procs = []
        self.loop_sink = None
        self.loop_module = None
        self.routed = 0          # call-app streams currently captured
        self.error = None        # set by the watcher when a track stops being written
        self._stop = threading.Event()
        self._watcher = None

    def start(self):
        try:
            self._start()
        except Exception:
            self.stop()
            raise

    def _start(self):
        cleanup()
        default = pactl("get-default-sink")
        if not default or default == SINK:
            raise RuntimeError("Не найден аудиовыход по умолчанию")
        pactl("load-module", "module-null-sink", f"sink_name={SINK}",
              "sink_properties=device.description=MeetRec", check=True)
        self._loopback(default)
        self._route()
        for src, name in (("@DEFAULT_SOURCE@", "me"), (f"{SINK}.monitor", "them")):
            # Low latency: on stop, parec drops its buffer (default ~2 s = the last words).
            parec = subprocess.Popen(["parec", "-d", src, "--format=s16le", "--rate=48000",
                                      "--channels=1", "--latency-msec=100"],
                                     stdout=subprocess.PIPE, preexec_fn=die_with_parent)
            # ffmpeg is not tied to the app: when parec dies it gets EOF and finalizes the file.
            ff = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                                   "-f", "s16le", "-ar", "48000", "-ac", "1", "-i", "-",
                                   "-c:a", "libopus", "-b:a", "32k", "-application", "voip",
                                   str(self.out_dir / f"{name}.ogg")], stdin=parec.stdout)
            parec.stdout.close()
            self.procs += [parec, ff]
        self._watcher = threading.Thread(target=self._watch, daemon=True)
        self._watcher.start()

    def _loopback(self, sink):
        if self.loop_module:
            pactl("unload-module", self.loop_module)
        self.loop_module = pactl("load-module", "module-loopback", f"source={SINK}.monitor",
                                 f"sink={sink}", "latency_msec=30", check=True)
        self.loop_sink = sink

    def _route(self):
        """Move call apps' streams into our sink; new calls/tabs are caught every second."""
        idx = sink_index(SINK)
        n = 0
        for si in sink_inputs():
            if is_call_app(si.get("properties")):
                if str(si.get("sink")) == idx:
                    n += 1
                elif subprocess.run(["pactl", "move-sink-input", str(si["index"]), SINK],
                                    capture_output=True, timeout=5).returncode == 0:
                    n += 1
        self.routed = n

    def _watch(self):
        while not self._stop.wait(1):
            try:
                self._route()
                default = pactl("get-default-sink")
                # Headphones plugged in, or the loopback died with its sink (BT profile switch).
                if default and default != SINK and (default != self.loop_sink
                                                    or self.loop_module not in our_modules()):
                    self.loop_module = None
                    self._loopback(default)
                dead = [p for p in self.procs if p.poll() is not None]
                self.error = "запись прервалась — проверьте микрофон/звук" if dead else None
            except Exception as e:  # noqa: BLE001 — keep routing alive for the rest of the call
                self.error = f"ошибка маршрутизации звука: {e}"

    def stop(self):
        self._stop.set()
        if self._watcher:
            self._watcher.join(timeout=5)
        for p in self.procs[::2]:       # parec: EOF lets ffmpeg finalize the file
            p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        cleanup()


def cleanup():
    """Return captured streams to the default output and unload our modules."""
    idx, default = sink_index(SINK), pactl("get-default-sink")
    if idx and default and default != SINK:
        for si in sink_inputs():
            if str(si.get("sink")) == idx:
                pactl("move-sink-input", str(si["index"]), default)
    for m in our_modules():
        pactl("unload-module", m)
