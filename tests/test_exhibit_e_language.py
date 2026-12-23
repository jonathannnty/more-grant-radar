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
        self.assertRegex(self.language["guidance"][0], r"\bSome states changed Exhibit E\b")
        self.assertIn("section letters to match the list your state adopted", self.language["guidance"][1])

    def test_the_first_point_says_what_exhibit_e_is_and_that_a_states_list_can_have_another_name(self):
        # New York's list is Schedule C of its own sharing agreement, South Dakota's and Idaho's an Exhibit A.
        # The passages say "Exhibit E of the National Opioid Settlement", so an applicant there who changed only
        # the letters, or only the letters and the name, would still cite the wrong document.
        first, second = self.language["guidance"][:2]
        self.assertRegex(first, r"^Exhibit E is the national opioid settlements’ list")
        self.assertIn("a list with another name", first)
        self.assertRegex(first, r"Check the funder’s notice before you paste\.$")
        self.assertRegex(second, r"^Change the list’s name, the agreement it belongs to \(“National Opioid Settlement”\) "
                                 r"and the schedule and section letters to match")
        self.assertIn("under Exhibit E of the National Opioid Settlement", self.passages["alignment"]["text"])

    def test_the_funders_own_list_counts_and_what_it_lacks_is_taken_out(self):
        # A notice can name a city's or county's own list, or attach the state's under another letter. Many state
        # lists have no core strategies, and some no section on training or pain: there is no letter to change to.
        self.assertRegex(self.language["guidance"][1],
                         r"or the list the notice names\. Take out any reference that list does not have\.$")

    def test_applicants_to_a_fund_with_other_money_are_told_to_take_exhibit_e_out(self):
        # Two listed funds are paid from elsewhere: a state fee on opioid makers, and a city's own cases.
        # "Schedule B, Section K" is a part of Exhibit E, so it has to go as well.
        self.assertRegex(self.language["guidance"][2],
                         r"not national opioid settlement money, take out Exhibit E, the National Opioid Settlement "
                         r"and every schedule and section reference")

    def test_the_organization_blank_is_where_the_clinicians_work_not_the_applicant(self):
        # A county that applies for its treatment providers does not employ the clinicians.
        blanks = [item for item in self.language["guidance"] if "[ORGANIZATION]" in item]
        self.assertEqual(len(blanks), 1)
        self.assertIn("[ORGANIZATION] with the organization they work for", blanks[0])
        self.assertNotIn("your organization", blanks[0])

    def test_the_intro_fits_a_funding_request_as_well_as_an_application(self):
        self.assertIn("an application or funding request", self.language["intro"])

    def test_it_carries_only_confirmed_figures(self):
        figures = {figure for passage in self.language["passages"]
                   for figure in re.findall(r"\d[\d,.]*", passage["text"])}
        self.assertEqual(figures - CONFIRMED_FIGURES, set())


if __name__ == "__main__":
    unittest.main()
