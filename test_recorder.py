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
            self.assertEqual(our_modules(), ["536870917", "536870918", "536870919"])


class FollowMicTest(unittest.TestCase):
    """_follow_mic against a fake PipeWire: which pactl calls it makes."""

    def setUp(self):
        self.rec = Recorder(Path("/nonexistent"))
        self.rec._t0 = 0.0
        self.calls = []
        self.state = {"outputs": [], "default": LAPTOP["name"], "modules": [], "fail": set(), "load_fails": set()}

        def pactl(*args, check=False):
            self.calls.append(args)
            if args[0] in self.state["fail"] and check:
                raise PactlError("hiccup")
            if args[0] == "get-default-source":
                return self.state["default"]
            if args[0] == "load-module":
                src = args[2].removeprefix("source=")
                if src in self.state["load_fails"]:
                    raise PactlError("no such source")
                self.state["modules"].append("m%d" % len(self.calls))
                return self.state["modules"][-1]
            return ""

        def json_list(kind, strict=False):
            if kind in self.state["fail"]:
                raise PactlError("hiccup")
            return self.state["outputs"] if kind == "source-outputs" else SOURCES

        def modules(strict=False):   # like the real one: a failure is [] unless strict
            if "modules" in self.state["fail"]:
                if strict:
                    raise PactlError("hiccup")
                return []
            return list(self.state["modules"])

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


if __name__ == "__main__":
    unittest.main()
