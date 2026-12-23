"""The wording applicants paste into their own settlement applications: site/exhibit_e_language.json.

It is read here as a reviewer would read it. What the finder does with it is tested in
test_public_grants.py (the build and its check) and application-language.test.mjs (the page)."""
import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "site/exhibit_e_language.json"
# Figures the wording may carry. More Therapy confirms a figure before it is added here: applicants
# put these words in front of a funder.
CONFIRMED_FIGURES = {"8"}   # MORE's eight sessions


def strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


class ExhibitELanguageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.language = json.loads(FILE.read_text(encoding="utf-8"))
        cls.passages = {passage["id"]: passage for passage in cls.language["passages"]}

    def test_it_holds_the_three_passages_in_order(self):
        self.assertEqual(list(self.passages), ["alignment", "narrative", "budget"])
        for name, passage in self.passages.items():
            with self.subTest(passage=name):
                self.assertTrue(passage["label"].strip())
                self.assertGreater(len(passage["text"].split()), 20)

    def test_it_never_says_approved(self):
        said = [text for text in strings(self.language) if re.search("approv", text, re.IGNORECASE)]
        self.assertEqual(said, [])

    def test_the_wording_is_allowable_use_or_aligns_with(self):
        self.assertIn("allowable use under Exhibit E", self.passages["narrative"]["text"])
        guidance = " ".join(self.language["guidance"])
        self.assertIn("allowable use under Exhibit E", guidance)
        self.assertIn("aligns with Exhibit E", guidance)

    def test_the_two_blanks_stay_for_the_applicant_to_fill_in(self):
        self.assertEqual(re.findall(r"\[[^\]]*\]", self.passages["narrative"]["text"]), ["[N]", "[ORGANIZATION]"])
        for name in ("alignment", "budget"):
            self.assertNotIn("[", self.passages[name]["text"])

    def test_applicants_are_told_to_match_the_letters_to_their_states_list(self):
        first = self.language["guidance"][0]
        self.assertIn("the list your state adopted", first)
        self.assertIn("some states changed Exhibit E", first)

    def test_it_carries_only_confirmed_figures(self):
        figures = {figure for passage in self.language["passages"]
                   for figure in re.findall(r"\d[\d,.]*", passage["text"])}
        self.assertEqual(figures - CONFIRMED_FIGURES, set())


if __name__ == "__main__":
    unittest.main()
