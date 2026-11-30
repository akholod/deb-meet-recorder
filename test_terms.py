import unittest

from terms import fit, hotwords_text, is_term_echo, merge, parse_terms


def words(text):
    """Stand-in token counter: one token per word."""
    return len(text.split())


class ParseTermsTest(unittest.TestCase):
    def test_lines_commas_and_semicolons(self):
        self.assertEqual(parse_terms("Олег\nStryker, Vitest; MSW"), ["Олег", "Stryker", "Vitest", "MSW"])

    def test_empty_parts_and_extra_spaces_dropped(self):
        self.assertEqual(parse_terms("  Clean   Code \n\n , ;"), ["Clean Code"])

    def test_duplicates_in_any_case_keep_first(self):
        self.assertEqual(parse_terms("Kubernetes\nkubernetes\nKUBERNETES"), ["Kubernetes"])

    def test_none_is_empty(self):
        self.assertEqual(parse_terms(None), [])


class MergeTest(unittest.TestCase):
    def test_template_terms_first_without_duplicates(self):
        self.assertEqual(merge(["Олег", "Jira"], ["jira", "Confluence"]), ["Олег", "Jira", "Confluence"])

    def test_no_template(self):
        self.assertEqual(merge(None, ["Jira"]), ["Jira"])


class FitTest(unittest.TestCase):
    def test_everything_fits(self):
        self.assertEqual(fit(["a", "b"], words, limit=5), (["a", "b"], []))

    def test_drops_whole_terms_over_limit(self):
        # "a, b c" = 3 words fits a limit of 3; adding "d" or "e" makes 4.
        self.assertEqual(fit(["a", "b c", "d", "e"], words, limit=3), (["a", "b c"], ["d", "e"]))

    def test_oversized_term_skipped_shorter_ones_still_fit(self):
        self.assertEqual(fit(["one two three four five", "a", "b"], words, limit=3),
                         (["a", "b"], ["one two three four five"]))

    def test_exactly_at_limit_is_kept(self):
        self.assertEqual(fit(["a", "b"], words, limit=2), (["a", "b"], []))

    def test_hotwords_text_is_comma_list(self):
        self.assertEqual(hotwords_text(["Олег", "Stryker"]), "Олег, Stryker")


class TermEchoTest(unittest.TestCase):
    TERMS = ["Олег Петренко", "Kubernetes", "Grafana"]

    def test_comma_list_of_terms_is_echo(self):
        self.assertTrue(is_term_echo("Олег Петренко, Kubernetes, Grafana.", self.TERMS))

    def test_speech_mentioning_terms_is_kept(self):
        self.assertFalse(is_term_echo("Олег, подними Grafana на стенде", self.TERMS))

    def test_single_term_alone_is_kept(self):
        self.assertFalse(is_term_echo("Олег?", self.TERMS))

    def test_one_multiword_term_alone_is_kept(self):
        self.assertFalse(is_term_echo("Олег Петренко.", self.TERMS))

    def test_no_terms_no_echo(self):
        self.assertFalse(is_term_echo("Kubernetes Grafana", []))


if __name__ == "__main__":
    unittest.main()
