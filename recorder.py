"""Record a call as two tracks: me.ogg (your mic) and them.ogg (call apps' audio).
Call apps' streams are moved to a private null sink "meetrec"; a loopback plays it
on the default output so you still hear the call. The mic goes through a second null sink
"meetrec_mic" fed by a loopback from the mic the call app uses (or the default one), so
switching mics re-links that loopback while the recording stream stays continuous.
Everything is undone on stop()."""
import ctypes
import json
import os
import signal
import subprocess
import threading
import time

SINK = "meetrec"
MIC_SINK = "meetrec_mic"
# Matched case-insensitively against application.name and application.process.binary.
APPS = tuple(a.strip().lower() for a in os.environ.get(
    "MEETREC_APPS", "chrome,chromium,firefox,slack,zoom,telegram,discord").split(",") if a.strip())


_prctl = ctypes.CDLL("libc.so.6").prctl   # loaded now: after fork only async-safe calls


def die_with_parent():
    """preexec_fn: the child gets SIGTERM when the app dies, however it dies."""
    _prctl(1, int(signal.SIGTERM))   # PR_SET_PDEATHSIG


class PactlError(RuntimeError):
    pass


def pactl(*args, check=False):
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5)
    if check and r.returncode:
        raise PactlError(f"pactl {args[0]} {args[1] if len(args) > 1 else ''}: {r.stderr.strip()}")
    return r.stdout.strip() if not r.returncode else ""


def _json_list(kind, strict=False):
    """strict: raise when PipeWire can't be asked, instead of reading that as "nothing there"."""
    try:
        return json.loads(pactl("-f", "json", "list", kind, check=strict) or "[]")
    except json.JSONDecodeError:
        if strict:
            raise PactlError(f"pactl list {kind}: bad JSON")
        return []


def sink_inputs():
    return _json_list("sink-inputs")


def pick_mic(source_outputs, sources, default):
    """(name, description) of the mic to record "me" from: the source captured by the most
    recently opened call-app stream, else the default source. Monitors are never a mic: system
    or call audio, and our own sinks (they only expose .monitor sources)."""
    by_index = {s.get("index"): s for s in sources}
    usable = lambda s: bool(s) and not s.get("name", "").endswith(".monitor") \
        and not s.get("name", "").startswith(SINK)   # our sinks' sources, if one became the default
    # Some USB devices have no description; pactl then prints the literal string "(null)".
    describe = lambda s, name: (s.get("description") if s and s.get("description") not in (None, "", "(null)")
                                else None) or name
    for so in sorted(source_outputs, key=lambda so: so.get("index", -1), reverse=True):
        src = by_index.get(so.get("source"))
        if is_call_app(so.get("properties")) and usable(src):
            return src["name"], describe(src, src["name"])
    src = next((s for s in sources if s.get("name") == default), None)
    if usable(src):
        return default, describe(src, default)
    return None, None   # stale or unusable default (just unplugged, a monitor): try again later


def is_call_app(props):
    props = props or {}
    name = (props.get("application.name", "") + " " +
            props.get("application.process.binary", "")).lower()
    return any(app in name for app in APPS)


def our_modules(strict=False):
    """ids of modules this tool loaded earlier (also after a crash). strict: raise on failure,
    so a failed listing is not read as "our loopback is gone"."""
    ids = []
    for line in pactl("list", "short", "modules", check=strict).splitlines():
        parts = line.split("\t")
        if len(parts) > 2 and (f"sink_name={SINK}" in parts[2] or f"source={SINK}.monitor" in parts[2]
                               or f"sink={MIC_SINK}" in parts[2]):   # sink_name= covers meetrec_mic too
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
        self.mic = self.mic_module = None
        self.mic_error = None
        self.mic_log = []        # [{"at": seconds, "name", "description"}] for meta.json
        self._t0 = None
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
        if not default or default in (SINK, MIC_SINK):
            raise RuntimeError("Не найден аудиовыход по умолчанию")
        pactl("load-module", "module-null-sink", f"sink_name={SINK}",
              "sink_properties=device.description=MeetRec", check=True)
        self._loopback(default)
        self._route()
        pactl("load-module", "module-null-sink", f"sink_name={MIC_SINK}",
              "sink_properties=device.description=MeetRecMic", check=True)
        self._t0 = time.monotonic()
        for _ in range(3):   # a PipeWire hiccup right at start: try a couple of times
            self._follow_mic()
            if self.mic:
                break
            time.sleep(0.3)
        if not self.mic:
            raise RuntimeError(self.mic_error or "Не найден микрофон")
        for src, name in ((f"{MIC_SINK}.monitor", "me"), (f"{SINK}.monitor", "them")):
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

    def _follow_mic(self):
        """Feed meetrec_mic from the mic the call app uses; re-link when it changes or when the
        loopback died with its device (headset unplugged) — then the default mic takes over.
        A failed PipeWire query skips the round: guessing would flip mics or double the loopback."""
        if self._stop.is_set():
            return
        try:
            default = pactl("get-default-source", check=True)
            name, desc = pick_mic(_json_list("source-outputs", strict=True),
                                  _json_list("sources", strict=True), default)
            alive = self.mic_module in our_modules(strict=True) if self.mic_module else False
        except (PactlError, subprocess.TimeoutExpired):
            return
        if not name or (name == self.mic and alive):
            return
        candidates = [(name, desc)] + ([(default, default)] if default and default != name else [])
        if self.mic_module:   # unconditionally: unloading an already dead id just fails
            pactl("unload-module", self.mic_module)
            self.mic_module = None
        for src, label in candidates:   # the call's mic, else the default one
            try:
                # *_dont_move: when the device goes away the loopback ends instead of wandering off.
                self.mic_module = pactl("load-module", "module-loopback", f"source={src}",
                                        f"sink={MIC_SINK}", "latency_msec=30", "source_dont_move=true",
                                        "sink_dont_move=true", check=True)
            except (PactlError, subprocess.TimeoutExpired) as e:
                self.mic_error = f"микрофон {src} не подключился: {e}"
                continue
            self.mic, self.mic_error = src, None
            self.mic_log.append({"at": round(time.monotonic() - self._t0, 1), "name": src,
                                 "description": label})
            return
        self.mic = None   # nothing loaded: retried next second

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
                self._follow_mic()
            except Exception as e:  # noqa: BLE001 — must not stop routing and the speaker loopback
                self.mic_error = f"микрофон: {e}"
            try:
                self._route()
                default = pactl("get-default-sink")
                # Headphones plugged in, or the loopback died with its sink (BT profile switch).
                # Never our own null sinks: that would pipe the call into the "Я" track.
                if default and default not in (SINK, MIC_SINK) and (default != self.loop_sink
                                                    or self.loop_module not in our_modules()):
                    self.loop_module = None
                    self._loopback(default)
                dead = [p for p in self.procs if p.poll() is not None]
                self.error = ("запись прервалась — проверьте микрофон/звук" if dead else
                              None if self.mic else self.mic_error or "микрофон не подключён")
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
    if idx and default and default not in (SINK, MIC_SINK):
        for si in sink_inputs():
            if str(si.get("sink")) == idx:
                pactl("move-sink-input", str(si["index"]), default)
    for m in our_modules():
        pactl("unload-module", m)
