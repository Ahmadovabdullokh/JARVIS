import tempfile
import unittest
from pathlib import Path

from app.memory import Memory


class MemoryTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "memory.json"
        self.memory = Memory(path=self.path, max_facts=3)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_remember_and_summary(self):
        self.assertTrue(self.memory.remember("Пользователя зовут Ахмад"))
        self.assertIn(
            "Пользователя зовут Ахмад",
            self.memory.summary(),
        )

    def test_duplicate_fact_is_ignored(self):
        self.memory.remember("Любимый браузер — Chrome")
        self.assertFalse(
            self.memory.remember("любимый браузер — chrome")
        )
        self.assertEqual(len(self.memory.facts()), 1)

    def test_search_matches_word_forms(self):
        self.memory.remember("Любимую музыку слушаю вечером")
        results = self.memory.search("любимая музыка")
        self.assertTrue(results)
        self.assertIn("Любимую", results[0])

    def test_search_survives_typos(self):
        self.memory.remember("Встреча с врачом в понедельник")
        results = self.memory.search("встречя с врачём")
        self.assertTrue(results)

    def test_facts_are_limited(self):
        for index in range(5):
            self.memory.remember(f"Факт {index}")

        self.assertEqual(
            self.memory.facts(),
            ["Факт 2", "Факт 3", "Факт 4"],
        )

    def test_profile_and_forget(self):
        self.memory.set_profile("Имя пользователя", "Ахмад")
        self.assertIn("Имя пользователя: Ахмад", self.memory.summary())

        self.memory.forget_all()
        self.assertEqual(self.memory.summary(), "")

    def test_data_persists_between_instances(self):
        self.memory.remember("Тестовый факт")

        restored = Memory(path=self.path)
        self.assertEqual(restored.facts(), ["Тестовый факт"])

    def test_forget_removes_matching_facts(self):
        self.memory.remember("Любимый браузер — Chrome")
        self.memory.remember("Любимый цвет — синий")

        removed = self.memory.forget("браузер")

        self.assertEqual(removed, ["Любимый браузер — Chrome"])
        self.assertEqual(
            self.memory.facts(),
            ["Любимый цвет — синий"],
        )

    def test_forget_without_match_keeps_facts(self):
        self.memory.remember("Любимый браузер — Chrome")

        self.assertEqual(self.memory.forget("квантовая физика"), [])
        self.assertEqual(len(self.memory.facts()), 1)

    def test_purge_preview_does_not_touch_file(self):
        self.memory.remember("Любимый браузер — Chrome")
        self.memory.remember("Любимый цвет — синий")
        before = self.path.read_text(encoding="utf-8")

        plan = self.memory.purge(query="браузер", dry_run=True)

        self.assertTrue(plan["changed"])
        self.assertEqual(plan["facts"], ["Любимый браузер — Chrome"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(len(self.memory.facts()), 2)

    def test_purge_removes_only_matched_facts(self):
        self.memory.remember("Любимый браузер — Chrome")
        self.memory.remember("Любимый цвет — синий")

        plan = self.memory.purge(query="браузер", dry_run=False)

        self.assertEqual(plan["facts"], ["Любимый браузер — Chrome"])
        self.assertEqual(self.memory.facts(), ["Любимый цвет — синий"])

    def test_purge_by_index_and_profile_key(self):
        self.memory.remember("Первый факт")
        self.memory.remember("Второй факт")
        self.memory.set_profile("Имя пользователя", "Ахмад")
        self.memory.set_profile("Город", "Воронеж")

        plan = self.memory.purge(
            indexes=[1],
            profile_keys=["Город"],
            dry_run=False,
        )

        self.assertEqual(plan["facts"], ["Первый факт"])
        self.assertEqual(plan["profile"], ["Город"])
        self.assertEqual(self.memory.facts(), ["Второй факт"])
        self.assertNotIn("Город", self.memory.summary())
        self.assertIn("Имя пользователя", self.memory.summary())

    def test_purge_keep_last_keeps_newest(self):
        for index in range(4):
            self.memory.remember(f"Факт {index}")

        self.memory.purge(keep_last=2, dry_run=False)

        self.assertEqual(self.memory.facts(), ["Факт 2", "Факт 3"])

    def test_purge_creates_backup(self):
        self.memory.remember("Любимый браузер — Chrome")

        plan = self.memory.purge(query="браузер", dry_run=False)

        self.assertTrue(plan["backup"])
        backup = Path(plan["backup"])
        self.assertTrue(backup.exists())
        self.assertIn("Chrome", backup.read_text(encoding="utf-8"))

    def test_purge_without_match_changes_nothing(self):
        self.memory.remember("Любимый браузер — Chrome")

        plan = self.memory.purge(query="квантовая физика", dry_run=False)

        self.assertFalse(plan["changed"])
        self.assertEqual(len(self.memory.facts()), 1)
        self.assertIsNone(plan["backup"])


if __name__ == "__main__":
    unittest.main()
