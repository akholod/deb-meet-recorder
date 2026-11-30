import json
import subprocess
import unittest
from unittest import mock

from calls import CallsWatcher, CallWatcher, mic_users, prompt_for


def feed(w, samples):
    """samples: [(active, t)] -> list of non-None events with their time."""
    return [(t, e) for active, t in samples if (e := w.update(active, t))]


class CallWatcherTest(unittest.TestCase):
    def test_call_starts_on_second_active_poll(self):
        w = CallWatcher()
        self.assertEqual(feed(w, [(True, 0), (True, 1)]), [(1, "started")])

    def test_single_brief_mic_access_is_not_a_call(self):
        w = CallWatcher()
        self.assertEqual(feed(w, [(True, 0), (False, 1), (True, 2), (False, 3)]), [])

    def test_no_repeat_start_while_call_continues(self):
        w = CallWatcher()
        self.assertEqual(feed(w, [(True, t) for t in range(10)]), [(1, "started")])

    def test_call_ends_after_fifteen_seconds_without_mic(self):
        w = CallWatcher()
        events = feed(w, [(True, 0), (True, 1)] + [(False, t) for t in range(2, 18)])
        self.assertEqual(events, [(1, "started"), (16, "ended")])

    def test_ten_second_mute_does_not_end_call(self):
        w = CallWatcher()
        samples = [(True, 0), (True, 1), (False, 5), (False, 10), (True, 11), (False, 20), (False, 25)]
        self.assertEqual(feed(w, samples), [(1, "started")])

    def test_new_call_after_previous_ended(self):
        w = CallWatcher()
        samples = [(True, 0), (True, 1), (False, 16), (True, 30), (True, 31)]
        self.assertEqual(feed(w, samples), [(1, "started"), (16, "ended"), (31, "started")])


class CallsWatcherTest(unittest.TestCase):
    def test_second_app_call_starts_while_first_holds_mic(self):
        w = CallsWatcher()
        w.update(["Discord"], 0)
        w.update(["Discord"], 1)
        w.update(["Discord", "Zoom"], 2)
        self.assertEqual(w.update(["Discord", "Zoom"], 3), [("started", "Zoom")])

    def test_one_app_ending_keeps_the_other_in_call(self):
        w = CallsWatcher()
        for t in (0, 1):
            w.update(["Discord", "Zoom"], t)
        self.assertEqual(w.update(["Zoom"], 16), [("ended", "Discord")])
        self.assertTrue(w.in_call())


class PromptForTest(unittest.TestCase):
    def test_table(self):
        cases = [  # event, recording, still_in_call -> notification
            ("started", False, True, "record"),
            ("started", True, True, "withdraw"),   # call back during recording: drop «stop?»
            ("ended", True, False, "stop"),
            ("ended", True, True, None),           # another call still on: keep recording quietly
            ("ended", False, False, "withdraw"),   # unanswered «record?» is stale
        ]
        for event, recording, still, expected in cases:
            with self.subTest(event=event, recording=recording, still=still):
                self.assertEqual(prompt_for(event, recording, still), expected)


def pactl_result(stdout, code=0):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr="")


class MicUsersTest(unittest.TestCase):
    @mock.patch("calls.subprocess.run")
    def test_returns_only_call_apps(self, run):
        run.return_value = pactl_result(json.dumps([
            {"properties": {"application.name": "Slack", "application.process.binary": "slack"}},
            {"properties": {"application.name": "parec", "application.process.binary": "parec"}},
        ]))
        self.assertEqual(mic_users(), ["Slack"])

    @mock.patch("calls.subprocess.run")
    def test_pactl_failure_raises_instead_of_no_call(self, run):
        run.return_value = pactl_result("", code=1)
        with self.assertRaises(RuntimeError):
            mic_users()


if __name__ == "__main__":
    unittest.main()
