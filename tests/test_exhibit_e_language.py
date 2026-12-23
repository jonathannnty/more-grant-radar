"""The wording applicants paste into their own settlement applications: site/exhibit_e_language.json.

It is read here as a reviewer would read it. What the finder does with it is tested in
test_public_grants.py (the build and its check) and application-language.test.mjs (the page)."""
import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "site/exhibit_e_language.json"
# The evidence passage, a paragraph each, checked against the papers it cites. More Therapy confirms a change before
# it is merged: applicants put these words in front of a funder. The whole paragraph is kept, because a number alone
# could move to another claim. MORE is spelled out in the first one: the passage goes in a box of its own.
EVIDENCE = [
    "Mindfulness-Oriented Recovery Enhancement (MORE) has been tested in at least 16 published randomized controlled "
    "trials, covering addiction, chronic pain and other conditions (as of December 2026). MORE's developer, Dr. Eric "
    "Garland, is an author of each trial described here.",
    "MORE has been studied in clinical trials funded by the National Institutes of Health and the Department of "
    "Defense.",
    "In a randomized trial of 154 people receiving methadone for opioid use disorder who also had chronic pain, 51% "
    "of those who received MORE as well as usual care used an illicit drug (marijuana included) within 16 weeks, "
    "against 57% with usual care alone, and 13% left methadone treatment, against 22%. After adjustment for factors "
    "chosen in advance, such as recent drug use, the risk of drug use was 42% lower with MORE and the risk of "
    "leaving treatment was 59% lower. Without that adjustment, neither difference was statistically significant. "
    "Research clinicians led the MORE sessions; the authors say it is still unknown how well MORE works when a clinic's "
    "own clinicians deliver it (Cooperman et al., 2024, JAMA Psychiatry).",
    "In a randomized trial of 250 people with chronic pain who were misusing their prescribed opioids, 45% of the "
    "MORE participants assessed nine months after treatment (36 of 80) were no longer misusing them, compared with "
    "24% (19 of 78) in supportive group therapy; the other 92 were not assessed at nine months (Garland et al., 2022, "
    "JAMA Internal Medicine). Another randomized trial, funded by the Department of Defense, found that MORE reduced pain "
    "and opioid dose more than supportive group therapy did in past and present military personnel prescribed opioids for "
    "chronic pain, but found no overall difference in opioid misuse (Garland et al., 2024, American Journal of "
    "Psychiatry). In both trials, therapists trained by Dr. Garland led the sessions.",
    "In a secondary analysis of the trial by Garland et al. (2022, JAMA Internal Medicine), in people with chronic "
    "pain who were misusing their prescribed opioids, PTSD symptoms improved more with MORE than with supportive "
    "group therapy over nine months (Parisi et al., 2023, Nature Mental Health). A trial in past and present "
    "military personnel prescribed opioids for chronic pain found no such difference (Garland et al., 2024, American "
    "Journal of Psychiatry).",
    "A June 2026 review from the Department of Veterans Affairs Evidence Synthesis Program (Goldsmith et al., 2026) "
    "calls MORE a promising therapy for chronic pain that occurs with opioid use disorder or prescription opioid "
    "misuse, and notes that the evidence is limited by methodological concerns. For people taking methadone for opioid "
    "use disorder, it reports better results with MORE on some pain measures, but perhaps little to no difference in "
    "days of illicit opioid use at 16 weeks (low certainty). For people with chronic pain who reported signs of "
    "misusing their prescribed opioids, it reports better pain and opioid outcomes with MORE than with supportive "
    "group therapy in the trial by Garland et al. (2022, JAMA Internal Medicine).",
]
# Everything the wording may say with a digit in it: the evidence, MORE's eight sessions and one item of Exhibit E.
CONFIRMED = [*EVIDENCE, "8-session", "F.4"]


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

    def test_it_holds_the_four_passages_in_order(self):
        self.assertEqual(list(self.passages), ["alignment", "narrative", "evidence", "budget"])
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
        for name in ("alignment", "evidence", "budget"):
            self.assertNotIn("[", self.passages[name]["text"])

    def test_applicants_are_told_to_match_the_letters_to_their_states_list(self):
        self.assertRegex(self.language["guidance"][0], r"\bSome states changed Exhibit E\b")
        self.assertIn("use the list your state adopted", self.language["guidance"][1])
        self.assertRegex(self.language["guidance"][2], r"section and item letters or numbers to match that list\.$")

    def test_the_first_point_says_what_exhibit_e_is_and_that_a_states_list_can_have_another_name(self):
        # New York's list is Schedule C of its own sharing agreement, South Dakota's and Idaho's an Exhibit A.
        # The passages say "Exhibit E of the National Opioid Settlement", so an applicant there who changed only
        # the letters, or only the letters and the name, would still cite the wrong document. The list can be in a
        # request, a law or an order as well as an agreement, and some lists have numbers instead of letters. The
        # passages cite an item, F.4, and a list with the same sections can number its items differently.
        first, _, change = self.language["guidance"][:3]
        self.assertRegex(first, r"^Exhibit E is the national opioid settlements’ list")
        self.assertIn("a list with another name", first)
        self.assertEqual(change, "Change the list’s name, the agreement or document it is in (“National Opioid "
                                 "Settlement”) and the schedule, section and item letters or numbers to match that list.")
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

    def test_pain_treatment_cites_item_f_4_not_the_whole_section(self):
        # Section F is about over-prescribing. Its item 4 is non-opioid pain treatment, training for providers included.
        self.assertIn(" F.4 (support for non-opioid pain treatment alternatives) ", self.passages["alignment"]["text"])
        self.assertIn("a non-opioid treatment for pain, an allowable use under Exhibit E, Schedule B, Section F.4. ",
                      self.passages["narrative"]["text"])
        for text in strings(self.language):
            self.assertNotRegex(text, r"\bF\b(?!\.4\b)")

    def test_section_l_is_cited_for_evaluation_and_not_for_reporting(self):
        # Section L is research, which includes evaluating programs. It says nothing about reporting.
        self.assertTrue(self.passages["narrative"]["text"].endswith(
            " will support the jurisdiction's program evaluation (Schedule B, Section L)."))
        self.assertEqual([text for text in strings(self.language) if "reporting" in text.lower()], [])

    def test_an_applicant_whose_project_is_larger_is_told_not_to_speak_for_all_of_it(self):
        # On most of these grants MORE training is one line in a larger project's budget.
        self.assertIn("If MORE is only part of your project, change “This project” to “The MORE training in this "
                      "project” in the alignment statement.", self.language["guidance"])
        self.assertTrue(self.passages["alignment"]["text"].startswith("This project is an allowable "))
        self.assertEqual(self.passages["alignment"]["text"].count("This project"), 1)

    def test_the_evidence_is_the_confirmed_paragraphs_and_nothing_else(self):
        # An applicant can keep the ones that fit and drop the others, but not a part of one. The first stays: it says
        # what MORE stands for, and that its developer is an author of the trials.
        self.assertEqual(self.passages["evidence"]["text"].split("\n\n"), EVIDENCE)
        self.assertEqual(self.passages["evidence"]["hint"], "Goes where the funder asks for evidence. Keep the first "
                         "paragraph and add the ones that fit your project, each one whole and word for word.")

    def test_the_narrative_gives_its_results_with_what_limits_them(self):
        # It can be pasted without the evidence passage. Its craving result comes from the two trials of people
        # prescribed opioids for chronic pain: in the methadone trial, craving fell about equally in both groups. Its
        # drug use and dropout results come from the methadone trial alone, where everyone also had chronic pain, and
        # are statistically significant only after that trial's adjustment. It lasted sixteen weeks and compared MORE
        # added to usual care with usual care alone.
        text = self.passages["narrative"]["text"]
        self.assertIn(" In people prescribed opioids for chronic pain, craving fell more with MORE than with supportive "
                      "group therapy. In a sixteen-week trial of people taking methadone who also had chronic pain, fewer "
                      "people used drugs and fewer left treatment with MORE added to usual care than with usual care "
                      "alone, but the differences were statistically significant only after adjustment for factors chosen "
                      "in advance. MORE works alongside ", text)
        self.assertNotIn("relapse", text)

    def test_each_result_is_shown_with_what_limits_it(self):
        # A funder can look all of these up, and a paragraph can be pasted alone, so the limit has to be in it.
        # The methadone trial's differences depend on the adjustment, and its sessions were not led by the clinics' own
        # staff, which is what the grant would pay to train. The other two trials' therapists were trained by MORE's
        # developer. More than a third of the people in the 2022 trial were not assessed at nine months; the paper does
        # not say that all of them had left. The military trial is later than that one, with the same comparison, and did
        # not repeat its results for opioid misuse and PTSD.
        trials, _, methadone, misuse, ptsd, review = self.passages["evidence"]["text"].split("\n\n")
        self.assertIn("MORE's developer, Dr. Eric Garland, is an author of each trial", trials)
        self.assertIn("receiving methadone for opioid use disorder who also had chronic pain", methadone)
        self.assertIn("Without that adjustment, neither difference was statistically significant", methadone)
        self.assertIn("Research clinicians led the MORE sessions", methadone)
        self.assertIn("still unknown how well MORE works when a clinic's own clinicians deliver it", methadone)
        self.assertIn("the other 92 were not assessed at nine months", misuse)
        self.assertIn("In both trials, therapists trained by Dr. Garland led the sessions.", misuse)
        self.assertIn("no overall difference in opioid misuse", misuse)
        self.assertIn("found no such difference", ptsd)
        self.assertIn("the evidence is limited by methodological concerns", review)
        self.assertIn("little to no difference in days of illicit opioid use", review)

    def test_a_promise_to_measure_outcomes_can_be_taken_out(self):
        # It can become a condition of the award, and only the applicant knows whether anyone will measure.
        self.assertIn("If you will not collect outcome measures, take out the last sentence of the short narrative.",
                      self.language["guidance"][6])
        self.assertEqual(self.passages["narrative"]["label"], "Short narrative")
        self.assertTrue(self.passages["narrative"]["text"].split(". ")[-1].startswith("Standardized outcome measures "))

    def test_applicants_to_a_fund_with_other_money_are_told_to_take_exhibit_e_out(self):
        # Two listed funds are paid from elsewhere: a state fee on opioid makers, and a city's own cases.
        # A third is mostly West Virginia's own settlements. The city's and West Virginia's notices name a list to use
        # instead; elsewhere the funder may name one only when asked. The state fee has no notice, and without a list
        # nothing can be called allowable: the alignment statement has nothing left to say, and "Schedule B, Section K"
        # is a part of Exhibit E. Nothing on the page says where a fund's money comes from, so an applicant may have to ask.
        self.assertEqual(self.language["guidance"][4],
                         "If the fund is not national opioid settlement money, take out Exhibit E and the National Opioid "
                         "Settlement, and use the list the funder names for that fund. If the funder names none, leave out "
                         "the alignment statement, every schedule and section reference, and the words “an allowable use "
                         "under.” If you are not sure whether it is national settlement money, ask the funder.")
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

    def test_it_has_no_digit_outside_what_is_confirmed(self):
        for text in strings(self.language):
            rest = text
            for confirmed in CONFIRMED:
                rest = rest.replace(confirmed, "")
            with self.subTest(text=text[:60]):
                self.assertNotRegex(rest, r"\d")


if __name__ == "__main__":
    unittest.main()
