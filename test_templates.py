import os
import tempfile
import unittest
from datetime import datetime

from projects import Projects
from templates import Templates, project_for, title_for


class TemplatesTest(unittest.TestCase):
    def test_add_stores_name_lang_and_project(self):
        t = Templates()
        t.add("Daily Standup", "en", "/work/a")
        self.assertEqual(t.to_list(), [{"name": "Daily Standup", "lang": "en", "project": "/work/a"}])

    def test_same_name_in_other_case_updates_instead_of_duplicating(self):
        t = Templates()
        t.add("Daily", "ru", "/work/a")
        t.add("daily", "uk", "/work/b")
        self.assertEqual(t.to_list(), [{"name": "Daily", "lang": "uk", "project": "/work/b"}])

    def test_find_ignores_case_and_spaces(self):
        t = Templates()
        t.add("Daily", "ru", None)
        self.assertEqual(t.find("  DAILY ")["name"], "Daily")
        self.assertIsNone(t.find("Weekly"))
        self.assertIsNone(t.find(""))

    def test_empty_name_rejected(self):
        with self.assertRaises(ValueError):
            Templates().add("   ", "ru", None)

    def test_rename(self):
        t = Templates()
        t.add("Daily", "ru", None)
        t.rename("Daily", "  Daily Standup ")
        self.assertEqual([x["name"] for x in t.items], ["Daily Standup"])

    def test_rename_to_existing_name_rejected(self):
        t = Templates()
        t.add("Daily", "ru", None)
        t.add("Weekly", "ru", None)
        with self.assertRaises(ValueError):
            t.rename("Weekly", "daily")

    def test_rename_changing_only_case_allowed(self):
        t = Templates()
        t.add("daily", "ru", None)
        t.rename("daily", "Daily")
        self.assertEqual(t.items[0]["name"], "Daily")

    def test_remove(self):
        t = Templates()
        t.add("Daily", "ru", None)
        t.add("Weekly", "ru", None)
        t.remove("daily")
        self.assertEqual([x["name"] for x in t.items], ["Weekly"])

    def test_survives_restart(self):
        t = Templates()
        t.add("Daily", "uk", "/work/a")
        self.assertEqual(Templates(t.to_list()).to_list(), [{"name": "Daily", "lang": "uk", "project": "/work/a"}])

    def test_malformed_config_entries_skipped(self):
        t = Templates(["Daily", {"lang": "ru"}, {"name": "  "}, {"name": "Weekly", "project": 5}])
        self.assertEqual(t.to_list(), [{"name": "Weekly", "lang": "ru", "project": None}])

    def test_duplicate_names_in_config_keep_first(self):
        t = Templates([{"name": "Daily", "lang": "ru"}, {"name": "daily", "lang": "en"}])
        self.assertEqual(t.to_list(), [{"name": "Daily", "lang": "ru", "project": None}])

    def test_rename_missing_template_is_a_value_error(self):
        with self.assertRaises(ValueError):
            Templates().rename("Daily", "Weekly")

    def test_rename_to_empty_rejected(self):
        t = Templates()
        t.add("Daily", "ru", None)
        with self.assertRaises(ValueError):
            t.rename("Daily", "  ")

    def test_loaded_path_normalised_and_unknown_lang_replaced(self):
        t = Templates([{"name": " Daily ", "lang": 5, "project": "/work/a/"}], langs=("ru", "en"))
        self.assertEqual(t.to_list(), [{"name": "Daily", "lang": "ru", "project": "/work/a"}])

    def test_old_default_becomes_default_reference(self):
        t = Templates([{"name": "Daily", "lang": "ru", "project": "/home/u/Meetings"},
                       {"name": "Client", "lang": "ru", "project": "/work/a"}])
        t.forget_default("/home/u/Meetings")
        self.assertEqual([x["project"] for x in t.items], [None, "/work/a"])

    def test_config_that_is_not_a_list(self):
        self.assertEqual(Templates({"name": "x"}).to_list(), [])


class ProjectForTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.default, self.a = os.path.join(self.tmp.name, "Meetings"), os.path.join(self.tmp.name, "a")
        os.mkdir(self.default)
        os.mkdir(self.a)
        self.projects = Projects(self.default)
        self.projects.add(self.a)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_project_means_default(self):
        self.assertEqual(project_for({"name": "D", "project": None}, self.projects), (self.default, None))

    def test_listed_available_project(self):
        self.assertEqual(project_for({"name": "D", "project": self.a}, self.projects), (self.a, None))

    def test_removed_project_stays_on_current_with_warning(self):
        path, warning = project_for({"name": "D", "project": "/gone"}, self.projects)
        self.assertIsNone(path)
        self.assertIn("убран", warning)

    def test_unavailable_project_stays_on_current_with_warning(self):
        os.rmdir(self.a)
        path, warning = project_for({"name": "D", "project": self.a}, self.projects)
        self.assertIsNone(path)
        self.assertIn("недоступна", warning)


class TitleTest(unittest.TestCase):
    def test_title_is_template_and_date(self):
        self.assertEqual(title_for("Daily Standup", datetime(2026, 3, 5, 9, 30)), "Daily Standup 05.03.2026")


if __name__ == "__main__":
    unittest.main()
