"""The evidence for MORE in the team's draft paragraph and in the partner email."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import accelerators  # noqa: E402
import outreach_wave  # noqa: E402

# Checked against the published papers. To change one, check it against its paper, have More Therapy confirm it, and
# change it here, in scripts/accelerators.py, in the partner email and in the finder's evidence passage.
TRIALS = (
    "MORE has been tested in at least 16 published randomized controlled trials, covering addiction, chronic pain "
    "and other conditions (as of December 2026). Some were funded by the National Institutes of Health or the "
    "Department of Defense. MORE's developer, Dr. Eric Garland, is an author of each trial described here."
)
# From the papers' own conflict-of-interest statements, for example PubMed 35226053 (2022) and 42284007 (2026).
INCOME = "Dr. Garland also earns income from MORE training and books."
MISUSE = (
    "In a randomized trial of 250 people with chronic pain who were misusing their prescribed opioids, 45% of the "
    "MORE participants assessed nine months after treatment (36 of 80) were no longer misusing them, compared with "
    "24% (19 of 78) in supportive group therapy; the other 92 were not assessed at nine months (Garland et al., 2022, "
    "JAMA Internal Medicine). Another randomized trial, funded by the Department of Defense, found that MORE reduced pain "
    "and opioid dose more than supportive group therapy did in past and present military personnel prescribed opioids for "
    "chronic pain, but found no overall difference in opioid misuse (Garland et al., 2024, American Journal of "
    "Psychiatry). In both trials, therapists trained by Dr. Garland led the sessions."
)
METHADONE = (
    "In a randomized trial of 154 people receiving methadone for opioid use disorder who also had chronic pain, 51% "
    "of those who received MORE as well as usual care used an illicit drug (marijuana included) within 16 weeks, "
    "against 57% with usual care alone, and 13% left methadone treatment, against 22%. After adjustment for factors "
    "chosen in advance, such as recent drug use, the risk of drug use was 42% lower with MORE and the risk of "
    "leaving treatment was 59% lower. Without that adjustment, neither difference was statistically significant. "
    "Research clinicians led the MORE sessions; the authors say it is still unknown how well MORE works when a clinic's "
    "own clinicians deliver it (Cooperman et al., 2024, JAMA Psychiatry)."
)
FINDER_WORDING = ROOT / "site" / "exhibit_e_language.json"

# Both texts are held whole, because a claim could be added anywhere in them. MORE is the therapy: the trials did not
# test the training. More Therapy sells the training and can apply for some of these grants itself, so neither text
# may call it neutral or say that it does not compete for the award.
PARAGRAPH = (
    "More Therapy proposes to train Example County's front-line behavioral-health and substance-use clinicians in MORE "
    "(Mindfulness-Oriented Recovery Enhancement), an evidence-based intervention for co-occurring opioid use disorder "
    f"and chronic pain. {TRIALS} {INCOME} {MISUSE} {METHADONE} In this opportunity MORE maps directly onto the review "
    "criteria — Need; Approach; Staffing. More Therapy's training strengthens this application's evidence-based-practice "
    "adoption and workforce-development case."
)
EMAIL = """Hi Sam,

I'm reaching out from More Therapy about Example County settlement grant (due 2027-01-15). Example Clinic looks like a strong fit for this funding.

We train clinicians in MORE (Mindfulness-Oriented Recovery Enhancement), an evidence-based therapy for chronic pain and prescription opioid misuse, also studied alongside methadone treatment. In a randomized trial of 250 people with chronic pain who were misusing their prescribed opioids, 45% of those assessed nine months after MORE (36 of 80) were no longer misusing them, compared with 24% (19 of 78) after supportive group therapy; the other 92 were not assessed at nine months (Garland et al., 2022, JAMA Internal Medicine). A later trial in military personnel and veterans prescribed opioids for chronic pain found less pain and lower opioid doses with MORE than with that therapy, but no overall difference in misuse (Garland et al., 2024, American Journal of Psychiatry). MORE's developer, Dr. Eric Garland, is an author of both, trained the therapists who led the sessions, and earns income from MORE training and books.

We upskill your existing counselors. For this application, MORE training gives you concrete evidence-based-practice and workforce-development language to cite — it maps to Need; Approach; Staffing. If you're preparing a submission, we can provide a ready-to-drop line item, a letter of support, and a summary of the evidence.

Would a short call this week make sense to see whether it fits your application and timeline?

Best,
[SENDER NAME], More Therapy
[SENDER EMAIL] · [SENDER PHONE]
"""


def gives_a_result(notes):
    """Whether a grant's scoring notes say how much better MORE is, or name a result for it."""
    times_better = (r"(?i)(?:\d\s*(?:×|x\b|-?fold\b)|\b(?:\d+|two|three|four|five) times\b|\btwice\b)"
                    r"[^.;]*\b(?:effect\w*|better|CBT|therapy)\b")
    result = r"\bMORE\b[^.;]*\b(?:outcomes|reduc\w*|dropout|relapse|craving)\b"
    return bool(re.search(times_better, notes) or re.search(result, notes))


class EvidenceTests(unittest.TestCase):
    maxDiff = None

    def test_the_draft_paragraph(self):
        notes = "Need; Approach; Staffing."
        self.assertEqual(PARAGRAPH, accelerators.fit_draft({"funder": "Example County", "scoring_map": notes}))
        # Many grants' notes end without a full stop, and the closing sentence follows them.
        self.assertEqual(PARAGRAPH, accelerators.fit_draft({"funder": "Example County", "scoring_map": notes[:-1]}))
        long_notes = "Need; " * 50
        self.assertEqual(PARAGRAPH.replace(notes, long_notes[:220].rstrip() + "…"),
                         accelerators.fit_draft({"funder": "Example County", "scoring_map": long_notes}))
        without = PARAGRAPH.replace(f" In this opportunity MORE maps directly onto the review criteria — {notes}", "")
        self.assertNotEqual(PARAGRAPH, without)
        self.assertEqual(without, accelerators.fit_draft({"funder": "Example County"}))

    def test_the_partner_email(self):
        grant = {"grant_id": "example", "name": "Example County settlement grant", "deadline": "2027-01-15",
                 "scoring_map": "Need; Approach; Staffing"}
        partner = {"org": "Example Clinic", "contact": "Sam Example", "email": "sam@example.org"}
        draft = outreach_wave.build(grant, [partner])[0]
        self.assertEqual("MORE — an evidence-based-practice line for your Example County settlement grant application",
                         draft["subject"])
        self.assertEqual(EMAIL, draft["body"])
        partner["why"] = 'same state  |  their project: "Rural Recovery Project"'
        opening = "Example Clinic looks like a strong fit for this funding."
        self.assertIn(opening, EMAIL)
        self.assertEqual(
            EMAIL.replace(opening, 'I see Example Clinic is behind "Rural Recovery Project" — this would strengthen that work.'),
            outreach_wave.build(grant, [partner])[0]["body"])

    def test_the_email_gives_the_checked_misuse_results_in_fewer_words(self):
        for fact in ("In a randomized trial of 250 people with chronic pain who were misusing their prescribed opioids, 45% of",
                     "assessed nine months after",
                     "(36 of 80) were no longer misusing them, compared with 24% (19 of 78)",
                     "supportive group therapy; the other 92 were not assessed at nine months (Garland et al., 2022, JAMA "
                     "Internal Medicine)",
                     "military personnel", "prescribed opioids for chronic pain", "no overall difference in",
                     "misuse (Garland et al., 2024, American Journal of Psychiatry)"):
            with self.subTest(fact):
                self.assertIn(fact, MISUSE)
                self.assertIn(fact, EMAIL)

    def test_no_grants_scoring_notes_give_a_result_for_more(self):
        # Both texts quote the notes. The other numbers in them are the funder's points.
        for notes in ("Innovation (~3× CBT effect)", "MORE has twice the effect of CBT",
                      "three times better than group therapy", "MORE evidence (59% dropout reduction)",
                      "Reduce OUD -> MORE RCT outcomes on opioid misuse"):
            self.assertTrue(gives_a_result(notes), notes)
        for notes in ("Need 20; weighted 2x; Approach 30", "MORE evidence base; outcomes and evaluation 15",
                      "more reduction in overdose deaths 10"):
            self.assertFalse(gives_a_result(notes), notes)
        rows = json.loads((ROOT / "data" / "grants.json").read_text(encoding="utf-8"))["rows"]
        self.assertEqual([], [r["grant_id"] for r in rows if gives_a_result(r.get("scoring_map") or "")])

    def test_the_weekly_check_is_told_to_keep_results_for_more_out_of_what_it_writes(self):
        brief = (ROOT / "agent" / "ai_pass_prompt.md").read_text(encoding="utf-8")
        self.assertIn("scoring_map (the funder's criteria and points, never a result for MORE)", brief)
        self.assertIn("heart (1-2 sentences: what the money is and why MORE wins it, with no result for MORE)", brief)
        self.assertNotIn("2,500", brief)

    @unittest.skipUnless(FINDER_WORDING.exists(), "the finder's evidence passage is not on this branch")
    def test_the_finder_gives_the_same_evidence(self):
        passages = json.loads(FINDER_WORDING.read_text(encoding="utf-8"))["passages"]
        finder = next(p["text"] for p in passages if p["id"] == "evidence").split("\n\n")
        self.assertIn(MISUSE, finder)
        self.assertIn(METHADONE, finder)
        # The finder spells MORE out here, and names the funders in a paragraph of its own.
        self.assertIn(TRIALS.partition(". ")[0].removeprefix("MORE"), finder[0])
        self.assertIn(TRIALS.partition("Department of Defense. ")[2], finder[0])


if __name__ == "__main__":
    unittest.main()
