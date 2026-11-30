import os
import tempfile
import unittest
from pathlib import Path

from projects import Projects, list_meetings

DEFAULT = "/home/u/Meetings"


class ProjectsTest(unittest.TestCase):
    def test_fresh_config_has_only_default_project_selected(self):
        p = Projects(DEFAULT)
        self.assertEqual(p.items, [{"name": "Встречи", "path": DEFAULT}])
        self.assertEqual(p.current, DEFAULT)

    def test_add_names_project_after_folder_and_selects_it(self):
        p = Projects(DEFAULT)
        p.add("/work/ClientA/meetings")
        self.assertEqual(p.items[1], {"name": "meetings", "path": "/work/ClientA/meetings"})
        self.assertEqual(p.current, "/work/ClientA/meetings")

    def test_adding_same_folder_again_selects_existing(self):
        p = Projects(DEFAULT)
        p.add("/work/a", "Клиент A")
        p.add("/work/b")
        p.add("/work/a")
        self.assertEqual(p.paths(), [DEFAULT, "/work/a", "/work/b"])
        self.assertEqual(p.get("/work/a")["name"], "Клиент A")
        self.assertEqual(p.current, "/work/a")

    def test_removing_current_project_falls_back_to_default(self):
        p = Projects(DEFAULT)
        p.add("/work/a")
        p.remove("/work/a")
        self.assertEqual(p.paths(), [DEFAULT])
        self.assertEqual(p.current, DEFAULT)

    def test_remove_keeps_folder_and_meetings_on_disk(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "2026-11-30_1000" / "meta.json").parent.mkdir()
            (Path(d) / "2026-11-30_1000" / "meta.json").write_text("{}")
            p = Projects(DEFAULT)
            p.add(d)
            p.remove(d)
            self.assertTrue((Path(d) / "2026-11-30_1000" / "meta.json").is_file())

    def test_default_project_cannot_be_removed(self):
        p = Projects(DEFAULT)
        with self.assertRaises(ValueError):
            p.remove(DEFAULT)

    def test_rename_trims_and_rejects_empty(self):
        p = Projects(DEFAULT)
        p.rename(DEFAULT, "  Личное ")
        self.assertEqual(p.get(DEFAULT)["name"], "Личное")
        with self.assertRaises(ValueError):
            p.rename(DEFAULT, "   ")

    def test_state_survives_restart(self):
        p = Projects(DEFAULT)
        p.rename(DEFAULT, "Личное")
        p.add("/work/a", "Клиент A")
        restored = Projects(DEFAULT, p.to_dict())
        self.assertEqual(restored.items, [{"name": "Личное", "path": DEFAULT},
                                          {"name": "Клиент A", "path": "/work/a"}])
        self.assertEqual(restored.current, "/work/a")

    def test_unknown_saved_current_falls_back_to_default(self):
        p = Projects(DEFAULT, {"projects": [], "current": "/gone"})
        self.assertEqual(p.current, DEFAULT)

    def test_available_only_for_existing_folder(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(Projects.available(d))
        self.assertFalse(Projects.available(d))

    def test_read_only_folder_is_not_available(self):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o500)
            try:
                self.assertFalse(Projects.available(d))
            finally:
                os.chmod(d, 0o700)

    def test_moved_default_does_not_duplicate_name_and_current_follows(self):
        old = Projects("/home/u/Meetings").to_dict()   # saved while MEETREC_DIR was ~/Meetings
        p = Projects("/data/Meetings", old)
        self.assertEqual(p.items, [{"name": "Встречи", "path": "/data/Meetings"},
                                   {"name": "Meetings", "path": "/home/u/Meetings"}])
        self.assertEqual(p.current, "/data/Meetings")

    def test_malformed_saved_entries_are_skipped(self):
        data = {"projects": ["/work/a", {"name": "x"}, {"path": 5}, {"path": "/work/b", "name": "B"}],
                "current": 7}
        p = Projects(DEFAULT, data)
        self.assertEqual(p.items, [{"name": "Встречи", "path": DEFAULT}, {"name": "B", "path": "/work/b"}])
        self.assertEqual(p.current, DEFAULT)

    def test_trailing_slash_is_the_same_folder(self):
        p = Projects(DEFAULT)
        p.add("/work/a/")
        p.add("/work/a")
        self.assertEqual(p.paths(), [DEFAULT, "/work/a"])


class ListMeetingsTest(unittest.TestCase):
    def test_only_folders_with_meta_newest_first(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("2026-11-01_1000", "2026-11-30_0900"):
                (Path(d) / name).mkdir()
                (Path(d) / name / "meta.json").write_text("{}")
            (Path(d) / "photos").mkdir()
            self.assertEqual([p.name for p in list_meetings(d)], ["2026-11-30_0900", "2026-11-01_1000"])

    def test_missing_folder_gives_empty_list(self):
        self.assertEqual(list_meetings("/nonexistent/meet-rec-test"), [])

    def test_unreadable_folder_gives_empty_list(self):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o300)   # can enter, can't list
            try:
                self.assertEqual(list_meetings(d), [])
            finally:
                os.chmod(d, 0o700)


if __name__ == "__main__":
    unittest.main()
