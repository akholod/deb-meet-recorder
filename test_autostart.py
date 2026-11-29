import tempfile
import unittest
from pathlib import Path

from autostart import is_enabled, set_enabled


class Autostart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "autostart"   # does not exist yet, like on a fresh system

    def tearDown(self):
        self.tmp.cleanup()

    def test_disabled_when_no_entry(self):
        self.assertFalse(is_enabled(self.dir))

    def test_enable_writes_hidden_launch_entry(self):
        set_enabled(True, "/opt/meet-rec/meet-rec", self.dir)

        text = (self.dir / "local.MeetRec.desktop").read_text()
        self.assertIn("\nExec=/opt/meet-rec/meet-rec --hidden\n", text)
        self.assertTrue(is_enabled(self.dir))

    def test_disable_removes_entry(self):
        set_enabled(True, "/opt/meet-rec/meet-rec", self.dir)

        set_enabled(False, "/opt/meet-rec/meet-rec", self.dir)

        self.assertFalse((self.dir / "local.MeetRec.desktop").exists())

    def test_disable_when_already_disabled_is_noop(self):
        set_enabled(False, "/opt/meet-rec/meet-rec", self.dir)

        self.assertFalse(is_enabled(self.dir))


if __name__ == "__main__":
    unittest.main()
