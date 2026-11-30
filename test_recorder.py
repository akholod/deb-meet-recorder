import unittest
from pathlib import Path
from unittest import mock

import recorder
from recorder import PactlError, Recorder, our_modules, pick_mic

LAPTOP = {"index": 67, "name": "alsa_input.laptop", "description": "Digital Microphone"}
HEADSET = {"index": 60, "name": "alsa_input.usb-headset", "description": "AB13X Headset Adapter Mono"}
SPEAKER_MONITOR = {"index": 65, "name": "alsa_output.speaker.monitor", "description": "Monitor of Speaker"}
OUR_MONITOR = {"index": 90, "name": "meetrec.monitor", "description": "Monitor of MeetRec"}
SOURCES = [LAPTOP, HEADSET, SPEAKER_MONITOR, OUR_MONITOR]


def stream(index, source, app="Slack", binary="slack"):
    return {"index": index, "source": source,
            "properties": {"application.name": app, "application.process.binary": binary}}


class PickMicTest(unittest.TestCase):
    def test_mic_of_the_call_app(self):
        self.assertEqual(pick_mic([stream(100, 60)], SOURCES, LAPTOP["name"]),
                         ("alsa_input.usb-headset", "AB13X Headset Adapter Mono"))

    def test_no_call_uses_default(self):
        self.assertEqual(pick_mic([], SOURCES, LAPTOP["name"]), ("alsa_input.laptop", "Digital Microphone"))

    def test_most_recent_call_stream_wins(self):
        streams = [stream(100, 67, "Google Chrome", "chrome"), stream(130, 60)]
        self.assertEqual(pick_mic(streams, SOURCES, LAPTOP["name"])[0], "alsa_input.usb-headset")

    def test_other_apps_ignored(self):
        self.assertEqual(pick_mic([stream(100, 60, "OBS", "obs")], SOURCES, LAPTOP["name"])[0], "alsa_input.laptop")

    def test_monitors_are_not_a_mic(self):
        streams = [stream(140, 65), stream(150, 90)]   # tab/system audio capture, our own sink
        self.assertEqual(pick_mic(streams, SOURCES, LAPTOP["name"])[0], "alsa_input.laptop")

    def test_call_source_gone_falls_back_to_default(self):
        self.assertEqual(pick_mic([stream(100, 999)], SOURCES, LAPTOP["name"])[0], "alsa_input.laptop")

    def test_stale_default_not_in_sources_means_try_later(self):
        self.assertEqual(pick_mic([], SOURCES, "alsa_input.just-unplugged"), (None, None))

    def test_default_that_is_a_monitor_or_ours_is_not_a_mic(self):
        ours = {"index": 91, "name": "meetrec_mic", "description": "MeetRecMic"}
        self.assertEqual(pick_mic([], SOURCES, SPEAKER_MONITOR["name"]), (None, None))
        self.assertEqual(pick_mic([], SOURCES + [ours], "meetrec_mic"), (None, None))

    def test_missing_description_falls_back_to_name(self):
        nodesc = {"index": 61, "name": "alsa_input.benq", "description": None}
        self.assertEqual(pick_mic([stream(100, 61)], [nodesc], LAPTOP["name"]), ("alsa_input.benq", "alsa_input.benq"))

    def test_literal_null_description_falls_back_to_name(self):
        usb = {"index": 60, "name": "alsa_input.usb-headset", "description": "(null)"}
        self.assertEqual(pick_mic([stream(100, 60)], [usb], LAPTOP["name"]),
                         ("alsa_input.usb-headset", "alsa_input.usb-headset"))


MODULES_LINE = ("536870917\tmodule-loopback\tsource=alsa_input.laptop sink=meetrec_mic latency_msec=30 "
                "source_dont_move=true sink_dont_move=true\t\n"
                "536870918\tmodule-null-sink\tsink_name=meetrec_mic sink_properties=device.description=MeetRecMic\t\n"
                "536870919\tmodule-loopback\tsource=meetrec.monitor sink=alsa_output.speaker latency_msec=30\t\n"
                "4\tmodule-alsa-card\tdevice_id=0\t")


class OurModulesTest(unittest.TestCase):
    def test_finds_mic_loopback_mic_sink_and_speaker_loopback_only(self):
        with mock.patch.object(recorder, "pactl", return_value=MODULES_LINE):
            self.assertEqual(list(our_modules()), ["536870917", "536870918", "536870919"])


class FollowMicTest(unittest.TestCase):
    """_follow_mic against a fake PipeWire: which pactl calls it makes."""

    def setUp(self):
        self.rec = Recorder(Path("/nonexistent"))
        self.rec._t0 = 0.0
        self.calls = []
        # modules: {id: arguments}; next_id: like PipeWire, a freed id can be handed out again.
        self.state = {"outputs": [], "default": LAPTOP["name"], "modules": {}, "fail": set(), "load_fails": set(),
                      "sources": SOURCES, "sink": "alsa_output.speaker", "next_id": iter(range(1, 10**6))}

        def pactl(*args, check=False):
            self.calls.append(args)
            if args[0] in self.state["fail"] and check:
                raise PactlError("hiccup")
            if args[0] == "get-default-source":
                return self.state["default"]
            if args[0] == "get-default-sink":
                return self.state["sink"]
            if args[0] == "unload-module":
                self.state["modules"].pop(args[1], None)
            if args[0] == "load-module":
                src = args[2].removeprefix("source=")
                if src in self.state["load_fails"]:
                    raise PactlError("no such source")
                mid = "m%d" % next(self.state["next_id"])
                self.state["modules"][mid] = " ".join(args[2:])
                return mid
            return ""

        def json_list(kind, strict=False):
            if kind in self.state["fail"]:
                raise PactlError("hiccup")
            return self.state["outputs"] if kind == "source-outputs" else self.state["sources"]

        def modules(strict=False):   # like the real one: a failure is [] unless strict
            if "modules" in self.state["fail"]:
                if strict:
                    raise PactlError("hiccup")
                return []
            return dict(self.state["modules"])

        for name, fake in (("pactl", pactl), ("_json_list", json_list), ("our_modules", modules)):
            patcher = mock.patch.object(recorder, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def loads(self):
        return [c for c in self.calls if c[0] == "load-module"]

    def test_first_call_loads_default_mic(self):
        self.rec._follow_mic()
        self.assertEqual(self.rec.mic, LAPTOP["name"])
        self.assertEqual(len(self.loads()), 1)

    def test_same_mic_and_alive_does_nothing(self):
        self.rec._follow_mic()
        self.calls.clear()
        self.rec._follow_mic()
        self.assertEqual(self.loads(), [])

    def test_switch_leaves_only_the_new_loopback(self):
        self.rec._follow_mic()
        self.state["outputs"] = [stream(100, 60)]
        self.rec._follow_mic()
        self.assertEqual(list(self.state["modules"]), [self.rec.mic_module])

    def test_only_mic_unplugged_without_replacement_is_reported(self):
        self.rec._follow_mic()
        self.state["modules"].clear()   # USB mic pulled out: its loopback ended
        self.state["sources"] = [SPEAKER_MONITOR, OUR_MONITOR]
        self.state["default"] = SPEAKER_MONITOR["name"]
        self.rec._follow_mic()
        self.assertEqual((self.rec.mic, self.rec.mic_module, self.rec.mic_error),
                         (None, None, "микрофон отключён, другого нет"))

    def test_mic_back_after_unplug_is_linked_again(self):
        self.rec._follow_mic()
        self.state["modules"].clear()
        self.state["sources"] = [SPEAKER_MONITOR]
        self.rec._follow_mic()
        self.state["sources"] = SOURCES
        self.rec._follow_mic()
        self.assertEqual((self.rec.mic, self.rec.mic_error), (LAPTOP["name"], None))

    def test_unusable_default_while_loopback_alive_keeps_mic(self):
        self.rec._follow_mic()
        self.state["default"] = SPEAKER_MONITOR["name"]   # a stale default for a moment
        self.rec._follow_mic()
        self.assertEqual((self.rec.mic, self.rec.mic_error), (LAPTOP["name"], None))

    def speaker_loops(self):
        return [c for c in self.calls if c[0] == "load-module" and c[2] == "source=meetrec.monitor"]

    def test_speakers_first_round_plays_call_on_default_output(self):
        self.rec._follow_speakers()
        self.assertEqual((self.rec.loop_sink, list(self.state["modules"])), ("alsa_output.speaker", [self.rec.loop_module]))

    def test_headphones_plugged_in_leave_only_their_loopback(self):
        self.rec._follow_speakers()
        self.state["sink"] = "bluez_output.headphones"
        self.rec._follow_speakers()
        self.assertEqual((self.rec.loop_sink, list(self.state["modules"])),
                         ("bluez_output.headphones", [self.rec.loop_module]))

    def test_same_output_alive_loopback_not_touched(self):
        self.rec._follow_speakers()
        self.calls.clear()
        self.rec._follow_speakers()
        self.assertEqual(self.speaker_loops(), [])

    def test_dead_speaker_loopback_relinked_once_to_same_output(self):
        self.rec._follow_speakers()
        self.state["modules"].clear()   # BT profile switch ended the loopback
        self.calls.clear()
        self.rec._follow_speakers()
        self.assertEqual((len(self.speaker_loops()), self.rec.loop_sink), (1, "alsa_output.speaker"))

    def test_failed_module_listing_adds_no_speaker_loopback(self):
        self.rec._follow_speakers()
        self.state["fail"] = {"modules"}
        self.calls.clear()
        self.rec._follow_speakers()
        self.assertEqual(self.speaker_loops(), [])

    def test_our_null_sinks_as_default_never_get_the_call(self):
        self.rec._follow_speakers()
        for ours in ("meetrec_mic", "meetrec"):
            self.state["sink"] = ours
            self.calls.clear()
            self.rec._follow_speakers()
            self.assertEqual((self.speaker_loops(), self.rec.loop_sink), ([], "alsa_output.speaker"))

    def test_speaker_id_reused_by_mic_loopback_is_not_taken_for_alive(self):
        # BT profile switch: both loopbacks end; the mic one is reloaded first and gets the
        # speakers' old id. The call must still be re-linked, and the mic loopback must survive.
        self.rec._follow_speakers()
        speaker_id = self.rec.loop_module
        self.rec._follow_mic()
        self.state["modules"].clear()
        self.state["next_id"] = iter([int(speaker_id[1:])] + list(range(100, 200)))
        self.rec._follow_mic()
        self.assertEqual(self.rec.mic_module, speaker_id)
        self.rec._follow_speakers()
        self.assertEqual(sorted(self.state["modules"].values()),
                         sorted(["source=alsa_input.laptop sink=meetrec_mic latency_msec=30 source_dont_move=true "
                                 "sink_dont_move=true",
                                 "source=meetrec.monitor sink=alsa_output.speaker latency_msec=30 sink_dont_move=true"]))

    def test_dead_mic_id_reused_by_speakers_is_not_unloaded(self):
        self.rec._follow_mic()
        mic_id = self.rec.mic_module
        self.state["modules"].clear()   # mic loopback ended; its id goes to the speaker loopback
        self.state["next_id"] = iter([int(mic_id[1:])] + list(range(100, 200)))
        self.rec._follow_speakers()
        self.state["outputs"] = [stream(100, 60)]   # now the call picks the headset
        self.rec._follow_mic()
        self.assertIn(mic_id, self.state["modules"])   # still the speaker loopback
        self.assertEqual(self.state["modules"][mic_id],
                         "source=meetrec.monitor sink=alsa_output.speaker latency_msec=30 sink_dont_move=true")

    def test_monitor_as_default_is_not_a_fallback_mic(self):
        self.state["outputs"] = [stream(100, 60)]
        self.state["load_fails"] = {HEADSET["name"]}
        self.state["default"] = SPEAKER_MONITOR["name"]
        self.rec._follow_mic()
        self.assertEqual(self.loads(), [c for c in self.loads() if "source=alsa_input.usb-headset" in c])

    def test_call_switches_to_its_mic_and_logs_it(self):
        self.rec._follow_mic()
        self.state["outputs"] = [stream(100, 60)]
        self.rec._follow_mic()
        self.assertEqual(self.rec.mic, HEADSET["name"])
        self.assertEqual([m["name"] for m in self.rec.mic_log], [LAPTOP["name"], HEADSET["name"]])

    def test_loopback_gone_loads_exactly_one_new(self):
        self.rec._follow_mic()
        self.state["modules"].clear()   # device unplugged, loopback ended
        self.calls.clear()
        self.rec._follow_mic()
        self.assertEqual(len(self.loads()), 1)

    def test_failed_module_listing_does_not_double_the_loopback(self):
        self.rec._follow_mic()
        self.state["fail"] = {"modules"}
        self.calls.clear()
        self.rec._follow_mic()
        self.assertEqual(self.loads(), [])

    def test_failed_stream_listing_does_not_flip_mic(self):
        self.state["outputs"] = [stream(100, 60)]
        self.rec._follow_mic()
        self.state["fail"] = {"source-outputs"}
        self.calls.clear()
        self.rec._follow_mic()
        self.assertEqual((self.rec.mic, self.loads()), (HEADSET["name"], []))

    def test_call_mic_that_fails_to_load_falls_back_to_default(self):
        self.state["outputs"] = [stream(100, 60)]
        self.state["load_fails"] = {HEADSET["name"]}
        self.rec._follow_mic()
        self.assertEqual(self.rec.mic, LAPTOP["name"])

    def test_after_stop_does_nothing(self):
        self.rec._stop.set()
        self.rec._follow_mic()
        self.assertEqual(self.calls, [])


class GuardTest(unittest.TestCase):
    """The crash guard: a real process, against a fake pactl that only logs its calls."""

    def setUp(self):
        import os, subprocess, tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "pactl.log"
        fake = Path(self.tmp.name) / "pactl"
        fake.write_text(f'#!/bin/sh\necho "$*" >> {self.log}\n')
        fake.chmod(0o755)
        patcher = mock.patch.dict(os.environ, {"PATH": f"{self.tmp.name}:{os.environ['PATH']}"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = subprocess.Popen(["sleep", "30"])   # stands in for the app
        self.addCleanup(lambda: self.app.poll() is None and self.app.kill())

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def guard(self):
        g = recorder.start_guard(self.app.pid)
        self.addCleanup(lambda: g.poll() is None and g.kill())   # before the fake pactl goes away
        return g

    def test_app_killed_guard_cleans_up(self):
        g = self.guard()
        self.app.kill()
        g.wait(timeout=10)
        self.assertIn("list short modules", self.calls())

    def test_guard_stopped_after_normal_stop_does_nothing(self):
        import time
        g = self.guard()
        time.sleep(0.5)   # let it start waiting
        self.assertIsNone(g.poll())   # it is watching, not gone
        g.terminate()
        g.wait(timeout=10)
        self.app.kill()
        time.sleep(0.5)
        self.assertEqual(self.calls(), [])


class GuardWaitTest(unittest.TestCase):
    def test_pidfd_error_falls_back_to_waiting_and_still_cleans_up(self):
        import os, subprocess
        dead = subprocess.Popen(["true"]); dead.wait()
        cleaned = []
        with mock.patch.object(os, "pidfd_open", side_effect=OSError(38, "Function not implemented"), create=True), \
                mock.patch.object(recorder, "cleanup", lambda: cleaned.append(True)):
            recorder.guard(dead.pid)
        self.assertEqual(cleaned, [True])


class StopTest(unittest.TestCase):
    def test_guard_stopped_only_after_cleanup(self):
        order = []
        rec = Recorder(Path("/nonexistent"))
        rec._guard = mock.Mock(terminate=lambda: order.append("guard"), wait=lambda timeout: None)
        with mock.patch.object(recorder, "cleanup", lambda: order.append("cleanup")):
            rec.stop()
        self.assertEqual((order, rec._guard), (["cleanup", "guard"], None))

    def test_failed_cleanup_keeps_guard_for_the_crash_case(self):
        rec = Recorder(Path("/nonexistent"))
        guard = rec._guard = mock.Mock()
        with mock.patch.object(recorder, "cleanup", side_effect=PactlError("stalled")):
            with self.assertRaises(PactlError):
                rec.stop()
        guard.terminate.assert_not_called()


class DropSlicesTest(unittest.TestCase):
    def test_only_folders_of_dead_processes_removed(self):
        import os, subprocess, tempfile
        from transcribe import drop_slices
        dead = subprocess.Popen(["true"]); dead.wait()
        with tempfile.TemporaryDirectory() as root:
            for pid in (dead.pid, os.getpid()):
                (Path(root) / f"meetrec-{pid}-x").mkdir()
                (Path(root) / f"meetrec-{pid}-x" / "piece.wav").write_bytes(b"x")
            (Path(root) / "meetrec-abc").mkdir()   # not ours by name: left alone
            drop_slices(root)
            self.assertEqual(sorted(f.name for f in Path(root).iterdir()), sorted(["meetrec-abc", f"meetrec-{os.getpid()}-x"]))

    def test_own_folders_removed_on_termination(self):
        import os, tempfile
        from transcribe import drop_slices
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / f"meetrec-{os.getpid()}-x").mkdir()
            drop_slices(root, only_dead=False)
            self.assertEqual(list(Path(root).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
