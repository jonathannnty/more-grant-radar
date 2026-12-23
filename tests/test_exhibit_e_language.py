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
        self.assertIn("use the list your state adopted", self.language["guidance"][1])
        self.assertRegex(self.language["guidance"][2], r"section letters or numbers to match that list\.$")

    def test_the_first_point_says_what_exhibit_e_is_and_that_a_states_list_can_have_another_name(self):
        # New York's list is Schedule C of its own sharing agreement, South Dakota's and Idaho's an Exhibit A.
        # The passages say "Exhibit E of the National Opioid Settlement", so an applicant there who changed only
        # the letters, or only the letters and the name, would still cite the wrong document. The list can be in a
        # request, a law or an order as well as an agreement, and some lists have numbers instead of letters.
        first, _, change = self.language["guidance"][:3]
        self.assertRegex(first, r"^Exhibit E is the national opioid settlements’ list")
        self.assertIn("a list with another name", first)
        self.assertEqual(change, "Change the list’s name, the agreement or document it is in (“National Opioid "
                                 "Settlement”) and the schedule and section letters or numbers to match that list.")
        self.assertIn("under Exhibit E of the National Opioid Settlement", self.passages["alignment"]["text"])

    def test_the_list_the_notice_names_comes_before_the_states(self):
        # The two can differ: in Colorado "Section L" is training on the state's list and research on the one its
        # notices use. Cobb County asks for a match with four priorities, which a writer may not think of as a list.
        # Delaware asks for two lists. Some notices name none, and Alabama has a list for each settlement.
        self.assertEqual(self.language["guidance"][1],
                         "Use the list of uses or priorities named in the funder’s notice, or both if it names two. "
                         "If it names none, use the list your state adopted. "
                         "If your state has several, ask the funder which one.")

    def test_what_the_list_lacks_is_taken_out(self):
        # Many state lists have no core strategies, and some no section on training or pain: there is no letter to
        # change to, and the narrative would still call pain treatment "an allowable use". Of Delaware's two lists only
        # Exhibit E has letters, so they must not go just because the other list has none.
        self.assertEqual(self.language["guidance"][3],
                         "If the list has no match for a reference, take out the reference and any words that call "
                         "its use allowable. If you cite two lists, give each one only the references it has.")
        self.assertIn("an allowable use under Exhibit E, Schedule B, Section F", self.passages["narrative"]["text"])

    def test_applicants_to_a_fund_with_other_money_are_told_to_take_exhibit_e_out(self):
        # Two listed funds are paid from elsewhere: a state fee on opioid makers, and a city's own cases.
        # A third is mostly West Virginia's own settlements. The city's and West Virginia's notices name a list to use
        # instead; elsewhere the funder may name one only when asked. The state fee has no notice, and without a list
        # nothing can be called allowable: the alignment statement has nothing left to say, and "Schedule B, Section K"
        # is a part of Exhibit E.
        self.assertEqual(self.language["guidance"][4],
                         "If the fund is not national opioid settlement money, take out Exhibit E and the National Opioid "
                         "Settlement, and use the list the funder names for that fund. If the funder names none, leave out "
                         "the alignment statement, every schedule and section reference, and the words “an allowable use "
                         "under.”")
        self.assertEqual(self.passages["alignment"]["label"], "Alignment statement")
        self.assertIn(", an allowable use under Exhibit E", self.passages["narrative"]["text"])

    def test_the_organization_blank_is_where_the_clinicians_work_not_the_applicant(self):
        # A county that applies for its treatment providers does not employ the clinicians.
        blanks = [item for item in self.language["guidance"] if "[ORGANIZATION]" in item]
        self.assertEqual(len(blanks), 1)
        self.assertIn("[ORGANIZATION] with the organization they work for", blanks[0])
        self.assertNotIn("your organization", blanks[0])

    def test_the_intro_fits_a_funding_request_as_well_as_an_application(self):
        self.assertIn("an application or funding request", self.language["intro"])

    def test_it_carries_only_confirmed_figures(self):
        figures = {figure for text in strings(self.language) for figure in re.findall(r"\d[\d,.]*", text)}
        self.assertEqual(figures - CONFIRMED_FIGURES, set())


if __name__ == "__main__":
    unittest.main()
