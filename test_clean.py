import unittest

from clean import apply, batches, parse, request

MD = ("**[00:00:09] Собеседники:** по графону видно что хен снар лежит\n\n"
      "**[00:01:07] Я:** да\n\n"
      "**[00:01:10] Собеседники:** ну ок тогда перезапусти\n")


class ParseTest(unittest.TestCase):
    def test_lines_split_into_prefix_and_text(self):
        self.assertEqual(parse(MD), [("**[00:00:09] Собеседники:**", "по графону видно что хен снар лежит"),
                                     ("**[00:01:07] Я:**", "да"),
                                     ("**[00:01:10] Собеседники:**", "ну ок тогда перезапусти")])

    def test_foreign_line_refused(self):
        with self.assertRaisesRegex(ValueError, "не по формату"):
            parse("# Заголовок\n\n**[00:00:01] Я:** да\n")


class RequestTest(unittest.TestCase):
    def test_claude_gets_numbered_texts_without_timestamps_or_speakers(self):
        _, stdin = request(parse(MD), [])
        self.assertEqual(stdin, "1| по графону видно что хен снар лежит\n2| да\n3| ну ок тогда перезапусти\n")

    def test_dictionary_goes_into_prompt(self):
        prompt, _ = request(parse(MD), ["Hetzner", "Grafana"])
        self.assertTrue(prompt.endswith("Словарь терминов (правильное написание): Hetzner; Grafana"))

    def test_no_dictionary_line_without_terms(self):
        prompt, _ = request(parse(MD), [])
        self.assertNotIn("Словарь", prompt)


class ApplyTest(unittest.TestCase):
    def test_corrections_land_under_original_timestamps_and_speakers(self):
        answer = "1| По Grafana видно, что Hetzner лежит.\n2| Да.\n3| Ну ок, тогда перезапусти.\n"
        self.assertEqual(apply(parse(MD), answer), (
            "**[00:00:09] Собеседники:** По Grafana видно, что Hetzner лежит.\n\n"
            "**[00:01:07] Я:** Да.\n\n"
            "**[00:01:10] Собеседники:** Ну ок, тогда перезапусти.\n", 0))

    def test_preamble_before_first_line_ignored(self):
        text, _ = apply(parse(MD), "Вот исправленный текст:\n\n1| а б в г д е\n2| Да.\n3| ну ок\n")
        self.assertIn("**[00:01:07] Я:** Да.", text)

    def test_text_after_last_line_refused(self):
        with self.assertRaisesRegex(ValueError, "вне пронумерованных"):
            apply(parse(MD), "1| а б в г д е\n2| Да.\n3| Ну ок, тогда\nперезапусти.\n")

    def test_single_line_continued_on_next_row_refused(self):
        lines = [("**[00:00:00] Я:**", "привет давайте обсудим сегодня релиз")]
        with self.assertRaisesRegex(ValueError, "вне пронумерованных"):
            apply(lines, "1| Привет, давайте обсудим.\nСегодня релиз.")

    def test_code_fence_around_answer_ignored(self):
        _, kept = apply(parse(MD), "```\n1| По Grafana видно, что Hetzner лежит.\n2| Да.\n3| Ну ок, тогда перезапусти.\n```\n")
        self.assertEqual(kept, 0)

    def test_note_after_blank_row_ignored(self):
        text, _ = apply(parse(MD), "1| По Grafana видно, что Hetzner лежит.\n2| Да.\n3| Ну ок, тогда перезапусти.\n\nГотово.")
        self.assertIn("**[00:01:10] Собеседники:** Ну ок, тогда перезапусти.", text)

    def test_unnumbered_row_between_lines_refused_even_after_blank(self):
        with self.assertRaisesRegex(ValueError, "вне пронумерованных"):
            apply(parse(MD), "1| По Grafana видно,\n\nчто Hetzner лежит.\n2| Да.\n3| Ну ок.\n")

    def test_blank_rows_between_lines_allowed(self):
        _, kept = apply(parse(MD), "1| По Grafana видно, что Hetzner лежит.\n\n2| Да.\n\n3| Ну ок, тогда перезапусти.\n\n")
        self.assertEqual(kept, 0)

    def test_missing_line_refused(self):
        with self.assertRaisesRegex(ValueError, "2 реплик из 3"):
            apply(parse(MD), "1| a b c d e f\n3| ну ок тогда\n")

    def test_merged_lines_refused(self):
        with self.assertRaisesRegex(ValueError, "нумерацию"):
            apply(parse(MD), "1| a b c d e f\n2| да\n2| ну ок тогда\n")

    def test_added_sentence_reverted_to_original(self):
        answer = ("1| По Grafana видно, что Hetzner лежит, и мы решили сегодня всё перенести в AWS.\n"
                  "2| Да.\n3| Ну ок, тогда перезапусти.\n")
        text, kept = apply(parse(MD), answer)
        self.assertIn("**[00:00:09] Собеседники:** по графону видно что хен снар лежит", text)
        self.assertEqual(kept, 1)

    def test_five_changed_words_of_seven_still_a_correction(self):
        # 7 words: budget 7*0.3 + 3 = 5.1; графону, хен, снар out + Grafana, Hetzner in = 5.
        _, kept = apply(parse(MD), "1| По Grafana видно, что Hetzner лежит.\n2| да\n3| ну ок тогда перезапусти\n")
        self.assertEqual(kept, 0)

    def test_six_changed_words_of_seven_is_a_rewrite(self):
        _, kept = apply(parse(MD), "1| По Grafana видно, что Hetzner совсем лежит.\n2| да\n3| ну ок тогда перезапусти\n")
        self.assertEqual(kept, 1)

    def test_case_and_punctuation_are_not_changes(self):
        _, kept = apply(parse(MD), "1| По графону, видно: что Хен Снар лежит!\n2| Да.\n3| Ну, ок. Тогда перезапусти.\n")
        self.assertEqual(kept, 0)

    def test_long_line_budget_capped_at_23_changes(self):
        old = " ".join(f"слово{i}" for i in range(400))
        lines = [("**[00:00:00] Собеседники:**", old)]
        ten = " ".join(f"Слово{i}" if i % 40 else f"Term{i}" for i in range(400))      # 10 swaps = 20 changes
        twelve = " ".join(f"Слово{i}" if i % 34 else f"Term{i}" for i in range(400))   # 12 swaps = 24 changes
        self.assertEqual(apply(lines, f"1| {ten}")[1], 0)
        self.assertEqual(apply(lines, f"1| {twelve}")[1], 1)

    def test_dropped_passage_of_long_line_reverted(self):
        old = " ".join(f"слово{i}" for i in range(400))
        lines = [("**[00:00:00] Собеседники:**", old)]
        text, kept = apply(lines, "1| " + " ".join(f"слово{i}" for i in range(290)))
        self.assertEqual((text, kept), (f"**[00:00:00] Собеседники:** {old}\n", 1))

    def test_line_broken_over_two_rows_refused(self):
        with self.assertRaisesRegex(ValueError, "вне пронумерованных"):
            apply(parse(MD), "1| По Grafana видно,\nчто Hetzner лежит.\n2| Да.\n3| Ну ок, тогда перезапусти.\n")

    def test_emptied_line_reverted_to_original(self):
        text, kept = apply(parse(MD), "1| По Grafana видно, что Hetzner лежит.\n2|\n3| Ну ок, тогда перезапусти.\n")
        self.assertIn("**[00:01:07] Я:** да", text)
        self.assertEqual(kept, 1)


class BatchesTest(unittest.TestCase):
    def line(self, n):
        return ("**[00:00:00] Я:**", " ".join(["а"] * n))

    def test_split_before_line_that_would_exceed_limit(self):
        got = [[len(t.split()) for _, t in b] for b in batches([self.line(4), self.line(5), self.line(2)], max_words=10)]
        self.assertEqual(got, [[4, 5], [2]])

    def test_exactly_at_limit_stays_together(self):
        got = [[len(t.split()) for _, t in b] for b in batches([self.line(4), self.line(6)], max_words=10)]
        self.assertEqual(got, [[4, 6]])

    def test_line_longer_than_limit_goes_alone(self):
        got = [[len(t.split()) for _, t in b] for b in batches([self.line(2), self.line(15), self.line(1)], max_words=10)]
        self.assertEqual(got, [[2], [15], [1]])


if __name__ == "__main__":
    unittest.main()
