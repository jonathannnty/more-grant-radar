import collections
import contextlib
import copy
import io
import json
import logging
import os
import re
import sys
import tempfile
import types
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import ai_pass  # noqa: E402

SOURCE = "https://example.org/grant"
TODAY = date(2026, 12, 22)

# Canned fetched-page text. A markdown page with a link, bold text and a non-breaking space:
MARKDOWN_PAGE = (
    "## Who may apply\n"
    "**Eligible applicants** are [non-profit organizations](https://example.org/np), units of local "
    "government, and federally recognized Tribes located in Bucks\u00a0County.\n\n"
    "### Requirements\n"
    "- Applicants must hold a current state behavioral health license.\n"
    "- Applicants must be enrolled in Medicaid as a provider.\n\n"
    "### Timeline\n"
    "A letter of intent is required by **February 1, 2027**.\n"
    "Applications are being accepted now. The portal opened January 5, 2027.\n"
    "Applications are due **March 15, 2027 at 5:00 PM ET**.\n"
)
# A page with curly quotes, a curly apostrophe and em dashes:
CURLY_PAGE = ("The Foundation\u2019s \u201cCommunity Recovery\u201d fund \u2014 open to nonprofits and tribal "
              "governments \u2014 accepts applications through March 15, 2027.")
# A PDF's extracted text, with words hyphenated across line breaks:
PDF_PAGE = ("Section 3. Eligibility\nEligible applicants are non-profit organi-\nzations and institutions "
            "of higher edu-\ncation that serve residents of Ohio counties.")


def tracked_row(**changes):
    """A row that passes generate.validate and the site-build smoke test."""
    return {
        "grant_id": "example", "name": "Example grant", "funder": "Example foundation",
        "channel": "Foundation", "state": "US", "path": "Line-item", "likelihood": 2,
        "heart": "Training budget for clinicians", "source_url": SOURCE, "last_verified": "2026-10-01",
        **changes,
    }


def verdict(decision, row, reason="canned verdict"):
    return {"decision": decision, "subject": row.get("grant_id", "new"), "reason": reason,
            "row_json": json.dumps(row)}


class AiPassTests(unittest.TestCase):
    def setUp(self):
        import ai_pass

        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()   # grounded() reads the run's date from here

    def tearDown(self):
        import ai_pass

        ai_pass.TODAY_ISO[0] = self.saved_today

    def test_the_fixture_row_is_what_its_docstring_says(self):
        import generate

        row = tracked_row()
        self.assertEqual(generate.validate(row, TODAY), [])
        ai_pass.smoke(row, TODAY)   # raises if the site build would crash on it
        self.assertEqual(row, tracked_row())   # neither changes the row

    def test_apply_verdicts_refuses_changed_deadline_not_on_page(self):
        from ai_pass import apply_verdicts

        patch = {"grant_id": "example", "deadline": "2027-03-15",
                 "evidence": {"deadline_quote": "Applications are due March 15, 2027."}}
        src = {"rows": [tracked_row()]}
        before = copy.deepcopy(src)
        log = []
        result = apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE},
                                ["Applications are due April 30, 2027."], TODAY, log)
        self.assertEqual(result, {"added": [], "updated": [], "rejected": 0, "watched": 0, "outcome": None})
        self.assertEqual(src, before)
        self.assertEqual(log, ["refused example: deadline 2027-03-15 not found on any fetched page"])

        # The same verdict goes through when the fetched page carries the date.
        log = []
        result = apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE},
                                ["Applications are due **March 15th, 2027**."], TODAY, log)
        self.assertEqual(result["updated"], ["example"])
        self.assertEqual(result["outcome"], ("promoted", "merged into example"))
        self.assertEqual(src["rows"][0]["deadline"], "2027-03-15")
        self.assertEqual(log, [])

    def test_apply_verdicts_reject_leaves_row_untouched(self):
        from ai_pass import apply_verdicts

        src = {"rows": [tracked_row(deadline="2027-01-15")]}
        before = copy.deepcopy(src)
        log = []
        result = apply_verdicts(src, [verdict("reject", {}, reason="Only hospitals may apply.")], set(), {SOURCE},
                                ["Only hospitals may apply."], TODAY, log)
        self.assertEqual(result, {"added": [], "updated": [], "rejected": 1, "watched": 0,
                                  "outcome": ("rejected", "Only hospitals may apply.")})
        self.assertEqual(src, before)
        self.assertEqual(log, [])

    def test_date_on_page_accepts_common_spellings(self):
        from ai_pass import _flat, date_on_page

        for text in ("Due March 5, 2027", "Due Mar. 5th, 2027", "Due MARCH 05 2027", "Due 5 March 2027",
                     "Due 03/05/2027", "Due 3/5/27", "Due 2027-03-05", "Due 3-5-2027", "Due **March 5**, 2027"):
            with self.subTest(text=text):
                self.assertTrue(date_on_page("2027-03-05", _flat(text)))
        self.assertTrue(date_on_page("2027-09-30", _flat("Closes Sept. 30, 2027")))
        for text in ("Due March 15, 2027", "Due March 5, 2026", "Due April 5, 2027", "Due 03/05/2028"):
            with self.subTest(text=text):
                self.assertFalse(date_on_page("2027-03-05", _flat(text)))

    def test_amount_on_page_finds_plain_and_million_forms(self):
        from ai_pass import _flat, amount_on_page

        for n, text in ((1250000, "Awards of up to $1,250,000 each."), (1250000, "A $1.25 million pool."),
                        (1250000, "A $1.25M pool."), (2000000, "Up to $2 million."), (50000, "Grants of $50K."),
                        (50000, "Grants of $50,000.")):
            with self.subTest(n=n, text=text):
                self.assertTrue(amount_on_page(n, _flat(text)))
        self.assertFalse(amount_on_page(750000, _flat("A $1.25 million pool.")))
        self.assertFalse(amount_on_page(1250000, _flat("A $1.5 million pool.")))

    def test_budget_counts_tokens_and_searches(self):
        from ai_pass import Budget

        budget = Budget(8.0)
        budget.add(SimpleNamespace(input_tokens=1_000_000, cache_creation_input_tokens=0,
                                   cache_read_input_tokens=1_000_000, output_tokens=100_000,
                                   server_tool_use=SimpleNamespace(web_search_requests=3)),
                   "claude-sonnet-5-5")
        # 1.1M input-priced tokens x $2 + 0.1M output x $10 + 3 searches x $0.01
        self.assertAlmostEqual(budget.spent, 3.23)
        budget.add(SimpleNamespace(input_tokens=500_000, output_tokens=0), "claude-opus-5-5")
        self.assertAlmostEqual(budget.spent, 5.23)
        budget.add(None, "claude-opus-5-5")
        self.assertAlmostEqual(budget.spent, 5.23)
        self.assertAlmostEqual(budget.left, 2.77)

    def test_keep_human_fields_survive_an_update(self):
        from ai_pass import apply_verdicts

        src = {"rows": [tracked_row(kit_url="https://example.org/kit", found_date="2026-08-04")]}
        patch = {"grant_id": "example", "heart": "Training money for addiction clinicians",
                 "kit_url": "https://example.org/other-kit", "found_date": "2026-12-22",
                 "evidence": {"eligibility_quote": "Clinician training programs may apply."}}
        log = []
        result = apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE},
                                ["Clinician training programs may apply."], TODAY, log)
        self.assertEqual(result["updated"], ["example"])
        row = src["rows"][0]
        self.assertEqual(row["kit_url"], "https://example.org/kit")
        self.assertEqual(row["found_date"], "2026-08-04")
        self.assertEqual(row["heart"], "Training money for addiction clinicians")
        self.assertEqual((row["last_verified"], row["next_check"]), ("2026-12-22", "2026-12-29"))
        self.assertEqual(log, [])


class QuoteCheckTests(unittest.TestCase):
    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()
        self.row = tracked_row()
        self.today = TODAY
        self.page = MARKDOWN_PAGE
        self.quote = "Eligible applicants are non-profit organizations, units of local government"

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def detail_row(self, **changes):
        """self.row carrying one of each detail, every quote on self.page; `changes` override."""
        details = dict(
            applicant_types=["nonprofit", "government", "tribal"], applicant_types_complete=True,
            applicant_types_quote=self.quote,
            service_areas=["PA:bucks-county"], service_area_label="Bucks County, Pennsylvania",
            service_area_quote="federally recognized Tribes located in Bucks County",
            requirements=[{"id": "state-license", "label": "Hold a current state behavioral health license.",
                           "quote": "Applicants must hold a current state behavioral health license.",
                           "source_url": SOURCE}],
            requirements_checked=True,
            milestones=[{"id": "loi", "kind": "letter-of-intent", "label": "Letter of intent", "required": True,
                         "date": "2027-02-01", "quote": "A letter of intent is required by February 1, 2027.",
                         "source_url": SOURCE}],
            milestones_checked=True,
            application_status="open", status_quote="Applications are being accepted now.",
        )
        return {**self.row, **details, **changes}

    # quote_key / quote_on_page

    def test_quote_found_despite_markdown_case_and_curly_punctuation(self):
        self.assertTrue(ai_pass.quote_on_page(
            "ELIGIBLE APPLICANTS ARE NON-PROFIT ORGANIZATIONS, UNITS OF LOCAL GOVERNMENT", [MARKDOWN_PAGE]))
        self.assertTrue(ai_pass.quote_on_page("federally recognized Tribes located in Bucks County",
                                              [MARKDOWN_PAGE]))
        self.assertTrue(ai_pass.quote_on_page(
            "The Foundation's \"Community Recovery\" fund - open to nonprofits and tribal governments - accepts",
            [CURLY_PAGE]))
        self.assertEqual(ai_pass.quote_key("[Non-profit](https://example.org/np) <b>groups</b> \u2014 \u201cok\u201d"),
                         "nonprofitgroupsok")

    def test_quote_found_across_pdf_line_break_hyphen(self):
        self.assertTrue(ai_pass.quote_on_page(
            "non-profit organizations and institutions of higher education that serve residents", [PDF_PAGE]))

    def test_quote_with_ellipsis_needs_every_piece_on_one_page(self):
        pages = [MARKDOWN_PAGE, CURLY_PAGE, PDF_PAGE]
        self.assertTrue(ai_pass.quote_on_page("Eligible applicants are non-profit ... federally recognized Tribes",
                                              pages))
        self.assertTrue(ai_pass.quote_on_page("Eligible applicants are non-profit \u2026 institutions of higher",
                                              pages))
        # Both pieces exist, but on different pages.
        self.assertFalse(ai_pass.quote_on_page("federally recognized Tribes ... institutions of higher education",
                                               pages))

    def test_quote_shorter_than_minimum_is_rejected(self):
        self.assertEqual(ai_pass.QUOTE_MIN, 20)
        self.assertTrue(ai_pass.quote_on_page("of local government, and", [MARKDOWN_PAGE]))    # 20 letters
        self.assertFalse(ai_pass.quote_on_page("local government, and", [MARKDOWN_PAGE]))      # 18 letters
        self.assertFalse(ai_pass.quote_on_page("Tribes ... located ... in", [MARKDOWN_PAGE]))
        for quote in ("", "...", None, ["Eligible applicants are non-profit organizations"]):
            with self.subTest(quote=quote):
                self.assertFalse(ai_pass.quote_on_page(quote, [MARKDOWN_PAGE]))

    def test_quote_not_on_any_page_is_rejected(self):
        quote = "Eligible applicants are for-profit companies and non-profit organizations"
        self.assertFalse(ai_pass.quote_on_page(quote, [MARKDOWN_PAGE, CURLY_PAGE, PDF_PAGE]))
        self.assertFalse(ai_pass.quote_on_page(self.quote, []))

    # ground_details

    def test_ground_details_drops_applicant_types_when_quote_missing(self):
        row = dict(self.row, applicant_types=["nonprofit"], applicant_types_complete=True,
                   applicant_types_quote="Eligible applicants are for-profit companies and hospitals")
        log = []
        verified = ai_pass.ground_details(row, None, [self.page], log)
        for key in ("applicant_types", "applicant_types_complete", "applicant_types_quote"):
            self.assertNotIn(key, row)
        self.assertEqual(verified, set())
        self.assertEqual(log, ["example: applicant_types, applicant_types_complete, applicant_types_quote "
                               "dropped, quote not found on a fetched page"])

        row = dict(self.row, applicant_types=["nonprofit"], applicant_types_quote=self.quote)
        verified = ai_pass.ground_details(row, None, [self.page], [])
        self.assertEqual(row["applicant_types"], ["nonprofit"])
        self.assertIs(row["applicant_types_complete"], False)
        self.assertEqual(verified, {"applicant_types", "applicant_types_complete", "applicant_types_quote"})

    def test_ground_details_keeps_only_requirements_whose_quote_is_found(self):
        row = dict(self.row, requirements=[
            {"label": "Hold a current state behavioral health license.",
             "quote": "Applicants must hold a current state behavioral health license."},
            {"id": "joint-commission", "label": "Be accredited by the Joint Commission.",
             "quote": "Applicants must be accredited by the Joint Commission."},
        ])
        log = []
        verified = ai_pass.ground_details(row, None, [self.page], log)
        self.assertEqual(row["requirements"], [{
            "id": "hold-a-current-state-behavioral-health-license",
            "label": "Hold a current state behavioral health license.",
            "quote": "Applicants must hold a current state behavioral health license.", "source_url": SOURCE}])
        self.assertIn("requirements", verified)
        self.assertEqual(log, ["example: requirement 'Be accredited by the Joint Commission.' dropped, "
                               "quote not found on a fetched page"])

    def test_requirements_checked_is_false_when_any_requirement_was_dropped(self):
        found = {"label": "Hold a license.", "quote": "Applicants must hold a current state behavioral health license."}
        lost = {"label": "Be accredited.", "quote": "Applicants must be accredited by the Joint Commission."}
        row = dict(self.row, requirements=[found, lost], requirements_checked=True)
        verified = ai_pass.ground_details(row, None, [self.page], [])
        self.assertIs(row["requirements_checked"], False)
        self.assertIn("requirements_checked", verified)

        row = dict(self.row, requirements=[found], requirements_checked=True)
        verified = ai_pass.ground_details(row, None, [self.page], [])
        self.assertIs(row["requirements_checked"], True)
        self.assertIn("requirements_checked", verified)

        # "Looked, there are none" is a verified answer too.
        row = dict(self.row, requirements=[], requirements_checked=True)
        ai_pass.ground_details(row, None, [self.page], [])
        self.assertEqual((row["requirements"], row["requirements_checked"]), ([], True))

        # A checked mark without the list it vouches for is stored as False.
        row = dict(self.row, requirements_checked=True)
        verified = ai_pass.ground_details(row, None, [self.page], [])
        self.assertIs(row["requirements_checked"], False)
        self.assertNotIn("requirements", row)
        self.assertEqual(verified, {"requirements_checked"})

    def test_completeness_mark_is_true_only_when_model_sent_true(self):
        # A verified applicant list always carries the mark; it is True only on the model's own true.
        for sent in ("not sent", False, "true", 1, "yes"):
            with self.subTest(sent=sent):
                row = dict(self.row, applicant_types=["nonprofit"], applicant_types_quote=self.quote)
                if sent != "not sent":
                    row["applicant_types_complete"] = sent
                verified = ai_pass.ground_details(row, None, [self.page], [])
                self.assertIs(row["applicant_types_complete"], False)
                self.assertIn("applicant_types_complete", verified)
                self.assertEqual(row["applicant_types"], ["nonprofit"])
        row = dict(self.row, applicant_types=["nonprofit"], applicant_types_quote=self.quote,
                   applicant_types_complete=True)
        verified = ai_pass.ground_details(row, None, [self.page], [])
        self.assertIs(row["applicant_types_complete"], True)
        self.assertIn("applicant_types_complete", verified)

    def test_milestone_date_must_appear_on_page(self):
        def milestone(day, **more):
            return {"id": "loi", "kind": "letter-of-intent", "label": "Letter of intent", "required": True,
                    "date": day, "quote": "A letter of intent is required by February 1, 2027.", **more}

        row = dict(self.row, milestones=[milestone("2027-02-01"), milestone("2027-02-03"), milestone("Feb 1")],
                   milestones_checked=True)
        log = []
        verified = ai_pass.ground_details(row, None, [self.page], log)
        self.assertEqual([m["date"] for m in row["milestones"]], ["2027-02-01"])
        self.assertEqual(row["milestones"][0]["source_url"], SOURCE)
        self.assertIs(row["milestones_checked"], False)
        self.assertEqual(verified, {"milestones", "milestones_checked"})
        self.assertEqual(log, ["example: milestone 'Letter of intent' dropped, date 2027-02-03 not found on a "
                               "fetched page",
                               "example: milestone 'Letter of intent' dropped, date 'Feb 1' is not YYYY-MM-DD"])

        # An unknown kind becomes "other"; required is a true boolean; a due_at on another day is dropped.
        row = dict(self.row, milestones=[milestone("2027-02-01", kind="webinar", required="yes",
                                                   due_at="2027-02-02T17:00:00-05:00")])
        ai_pass.ground_details(row, None, [self.page], [])
        self.assertEqual(row["milestones"][0]["kind"], "other")
        self.assertIs(row["milestones"][0]["required"], False)
        self.assertNotIn("due_at", row["milestones"][0])
        row = dict(self.row, milestones=[milestone("2027-02-01", due_at="2027-02-01T17:00:00-05:00")])
        ai_pass.ground_details(row, None, [self.page], [])
        self.assertEqual(row["milestones"][0]["due_at"], "2027-02-01T17:00:00-05:00")

    def test_a_step_date_must_be_in_its_own_quote(self):
        page = ("All applicants must attend a mandatory pre-proposal conference. Applications are due March 15, 2027. "
                "A letter of intent is required by February 1, 2027.")
        undated = {"id": "conference", "kind": "conference", "label": "Pre-proposal conference", "required": True,
                   "date": "2027-03-15", "quote": "All applicants must attend a mandatory pre-proposal conference."}
        dated = {"id": "loi", "kind": "letter-of-intent", "label": "Letter of intent", "required": True,
                 "date": "2027-02-01", "quote": "A letter of intent is required by February 1, 2027."}
        row = dict(self.row, milestones=[undated, dated], milestones_checked=True)
        log = []
        ai_pass.ground_details(row, None, [page], log)
        self.assertEqual([m["id"] for m in row["milestones"]], ["loi"])
        self.assertIs(row["milestones_checked"], False)
        self.assertEqual(log, ["example: milestone 'Pre-proposal conference' dropped, date 2027-03-15 is not in "
                               "its quote"])
        # The dated step alone is kept and earns the mark.
        row = dict(self.row, milestones=[dated], milestones_checked=True)
        ai_pass.ground_details(row, None, [page], [])
        self.assertEqual(([m["id"] for m in row["milestones"]], row["milestones_checked"]), (["loi"], True))

    def test_status_needs_quote_and_sets_timing_verified(self):
        row = dict(self.row, application_status="open", status_quote="Applications are being accepted now.",
                   opens_on="2027-01-05")
        verified = ai_pass.ground_details(row, None, [self.page], [])
        self.assertEqual((row["application_status"], row["opens_on"], row["timing_verified"]),
                         ("open", "2027-01-05", True))
        self.assertEqual(verified, {"application_status", "status_quote", "opens_on", "timing_verified"})

        row = dict(self.row, application_status="open", status_quote="Applications are accepted on a rolling basis.",
                   opens_on="2027-01-05")
        log = []
        verified = ai_pass.ground_details(row, None, [self.page], log)
        for key in ("application_status", "status_quote", "opens_on", "timing_verified"):
            self.assertNotIn(key, row)
        self.assertEqual(verified, set())
        self.assertEqual(log, ["example: application_status, status_quote, opens_on dropped, quote not found on "
                               "a fetched page"])

        row = dict(self.row, application_status="rolling", status_quote="Applications are being accepted now.")
        ai_pass.ground_details(row, None, [self.page], [])
        self.assertNotIn("application_status", row)
        self.assertNotIn("timing_verified", row)

        # A verified status keeps its place while an opening date not on the page is dropped.
        row = dict(self.row, application_status="announced", status_quote="Applications are being accepted now.",
                   opens_on="2027-01-06")
        ai_pass.ground_details(row, None, [self.page], [])
        self.assertEqual(row["application_status"], "announced")
        self.assertNotIn("opens_on", row)

    def test_model_cannot_set_details_checked_or_timing_verified(self):
        row = dict(self.row, details_checked_on="2026-12-22", timing_verified=True, recheck_tried="2026-12-22",
                   applicant_types_incomplete=True)
        verified = ai_pass.ground_details(row, None, [self.page], [])
        for key in ("details_checked_on", "timing_verified", "recheck_tried", "applicant_types_incomplete"):
            self.assertNotIn(key, row)
        self.assertEqual(verified, set())
        self.assertEqual(row, self.row)

    def test_unknown_applicant_type_is_dropped(self):
        row = dict(self.row, applicant_types=["nonprofit", "hospital"], applicant_types_complete=True,
                   applicant_types_quote=self.quote)
        log = []
        ai_pass.ground_details(row, None, [self.page], log)
        self.assertEqual(row["applicant_types"], ["nonprofit"])
        # The list the model mapped was not all mapped, so it is marked not complete.
        self.assertIs(row["applicant_types_complete"], False)
        self.assertEqual(log, ["example: applicant type 'hospital' dropped, not one of the five"])

        row = dict(self.row, applicant_types=["hospital"], applicant_types_quote=self.quote)
        ai_pass.ground_details(row, None, [self.page], [])
        self.assertNotIn("applicant_types", row)
        self.assertNotIn("applicant_types_quote", row)

    def test_service_areas_need_the_pattern_and_a_quote(self):
        quote = "federally recognized Tribes located in Bucks County"
        row = dict(self.row, service_areas=["PA:bucks-county", "Bucks County", "pa", "US\n"],
                   service_area_label="Bucks County, Pennsylvania", service_area_quote=quote)
        log = []
        verified = ai_pass.ground_details(row, None, [self.page], log)
        self.assertEqual(row["service_areas"], ["PA:bucks-county"])
        self.assertEqual(verified, {"service_areas", "service_area_label", "service_area_quote"})
        self.assertEqual(len(log), 3)

        row = dict(self.row, service_areas=["PA:bucks-county"], service_area_label="Bucks County",
                   service_area_quote="Applicants must serve Bucks County residents only")
        ai_pass.ground_details(row, None, [self.page], [])
        for key in ("service_areas", "service_area_label", "service_area_quote"):
            self.assertNotIn(key, row)

    def test_service_areas_use_the_state_codes_the_finder_knows(self):
        dashboard = (ROOT / "site" / "dashboard.mjs").read_text(encoding="utf-8")
        finder_codes = re.search(r'const stateCodes = "([A-Z ]+)"\.split', dashboard).group(1).split()
        self.assertEqual(len(ai_pass.STATE_CODES), 51)
        self.assertEqual(sorted(ai_pass.STATE_CODES), sorted(finder_codes))
        quote = "federally recognized Tribes located in Bucks County"
        row = dict(self.row, service_areas=["PR", "XX", "PR:san-juan", "SD", "PA:bucks-county", "US"],
                   service_area_quote=quote)
        log = []
        ai_pass.ground_details(row, None, [self.page], log)
        self.assertEqual(row["service_areas"], ["SD", "PA:bucks-county", "US"])
        self.assertEqual(log, [f"example: service area {a!r} dropped, not US, ST or ST:place"
                               for a in ("PR", "XX", "PR:san-juan")])

    def test_deadline_time_needs_the_deadline_quote_and_the_same_day(self):
        cur = tracked_row(deadline="2027-03-15",
                          evidence={"deadline_quote": "Applications are due March 15, 2027 at 5:00 PM ET."})
        patch = {"grant_id": "example", "deadline_time_label": "5:00 PM ET",
                 "deadline_at": "2027-03-15T17:00:00-04:00"}
        verified = ai_pass.ground_details(patch, cur, [self.page], [])
        self.assertEqual(verified, {"deadline_time_label", "deadline_at"})

        patch = {"grant_id": "example", "deadline_time_label": "5:00 PM ET",
                 "deadline_at": "2027-03-16T17:00:00-04:00"}
        ai_pass.ground_details(patch, cur, [self.page], [])
        self.assertEqual(patch, {"grant_id": "example", "deadline_time_label": "5:00 PM ET"})

        # No deadline in force, or its quote is not on this check's pages: both are dropped.
        for row, texts in ((dict(patch, deadline=None), [self.page]), (dict(patch), [CURLY_PAGE])):
            with self.subTest(row=row, texts=texts):
                ai_pass.ground_details(row, cur, texts, [])
                self.assertNotIn("deadline_time_label", row)

    def test_times_are_kept_only_in_the_form_the_finder_reads(self):
        rejected = ("2027-01-04T17:00:00-0600", "2027-01-04T17:00-06", "2027-01-04 17:00:00-06:00",
                    "2027-01-04T17:00:00.5-06:00")
        accepted = ("2027-01-04T17:00:00-06:00", "2027-01-04T17:00-06:00", "2027-01-04T23:00:00Z")
        for value in rejected + accepted:
            with self.subTest(value=value):
                self.assertIs(ai_pass._time_on_day(value, "2027-01-04"), value in accepted)
        page = ("PROPOSALS ARE DUE NO LATER THAN 01/04/27 BY 5PM CST. "
                "A pre-proposal conference is required on January 4, 2027 at 5PM CST.")
        cur = tracked_row(deadline="2027-01-04",
                          evidence={"deadline_quote": "PROPOSALS ARE DUE NO LATER THAN 01/04/27 BY 5PM CST"})
        for value in rejected + ("2027-01-04T17:00:00-06:00",):
            with self.subTest(through="ground_details", value=value):
                step = {"id": "conference", "kind": "conference", "label": "Pre-proposal conference", "required": True,
                        "date": "2027-01-04", "due_at": value,
                        "quote": "A pre-proposal conference is required on January 4, 2027 at 5PM CST."}
                patch = {"grant_id": "example", "deadline_time_label": "5PM CST", "deadline_at": value,
                         "milestones": [step], "milestones_checked": True}
                ai_pass.ground_details(patch, cur, [page], [])
                self.assertEqual(patch.get("deadline_at"), None if value in rejected else value)
                self.assertEqual(patch["milestones"][0].get("due_at"), None if value in rejected else value)

    def test_the_time_in_a_label_is_read_in_the_forms_funders_write(self):
        for label, expected in (("5PM", (17, 0)), ("5 p.m.", (17, 0)), ("5:00 PM", (17, 0)),
                                ("11:59 p.m.", (23, 59)), ("17:00", (17, 0)), ("noon", (12, 0)),
                                ("5PM CST", (17, 0)), ("by 4:30 p.m. Eastern", (16, 30)), ("12 a.m.", (0, 0)),
                                ("12:30 PM", (12, 30)), ("9 AM PT", (9, 0)), ("Noon Central Time", (12, 0)),
                                ("close of business", None), ("midnight", None), ("12:00 midnight", None),
                                ("between 8 a.m. and 5 p.m.", None),
                                ("25:00", None), ("13 PM", None), ("", None), (None, None), (5, None)):
            with self.subTest(label=label):
                self.assertEqual(ai_pass.label_time(label), expected)

    def test_a_deadline_time_must_be_in_the_deadline_quote(self):
        page = ("PROPOSALS ARE DUE NO LATER THAN 01/04/27 BY 5PM CST. Proposals must be received by January 4, "
                "2027 to be considered. Proposals are due January 4, 2027 by close of business Central Time.")

        def ground(quote, **sent):
            cur = tracked_row(deadline="2027-01-04", evidence={"deadline_quote": quote})
            patch = {"grant_id": "example", **sent}
            log = []
            verified = ai_pass.ground_details(patch, cur, [page], log)
            return patch, verified, log

        # An invented time, not in a quote that has none: neither field is stored, and the log says why.
        patch, verified, log = ground("Proposals must be received by January 4, 2027 to be considered",
                                      deadline_time_label="11:59 PM Mountain Time",
                                      deadline_at="2027-01-04T23:59:00-07:00")
        self.assertEqual((patch, verified), ({"grant_id": "example"}, set()))
        self.assertEqual(log, ["example: deadline_time_label dropped, it is not in the deadline quote",
                               "example: deadline_at dropped, no deadline_time_label kept beside it"])

        # The control: the label is in the quote and deadline_at is that time on the deadline day.
        quote = "PROPOSALS ARE DUE NO LATER THAN 01/04/27 BY 5PM CST"
        patch, verified, log = ground(quote, deadline_time_label="5PM CST", deadline_at="2027-01-04T17:00:00-06:00")
        self.assertEqual(patch, {"grant_id": "example", "deadline_time_label": "5PM CST",
                                 "deadline_at": "2027-01-04T17:00:00-06:00"})
        self.assertEqual((verified, log), ({"deadline_time_label", "deadline_at"}, []))

        # A deadline_at at another time than the label's is dropped; the label stays.
        patch, verified, log = ground(quote, deadline_time_label="5PM CST", deadline_at="2027-01-04T23:59:00-06:00")
        self.assertEqual((patch, verified), ({"grant_id": "example", "deadline_time_label": "5PM CST"},
                                             {"deadline_time_label"}))
        self.assertEqual(log, ["example: deadline_at dropped, its time is not the 5PM CST of the label"])

        # A label whose time cannot be read keeps its place; deadline_at goes.
        patch, verified, log = ground("Proposals are due January 4, 2027 by close of business Central Time",
                                      deadline_time_label="close of business Central Time",
                                      deadline_at="2027-01-04T17:00:00-06:00")
        self.assertEqual(patch, {"grant_id": "example", "deadline_time_label": "close of business Central Time"})
        self.assertEqual(log, ["example: deadline_at dropped, the time in 'close of business Central Time' "
                               "cannot be read"])

        # deadline_at sent alone has no label beside it.
        patch, verified, log = ground(quote, deadline_at="2027-01-04T17:00:00-06:00")
        self.assertEqual((patch, verified), ({"grant_id": "example"}, set()))

    def test_ground_details_counts_the_details_it_kept_and_dropped(self):
        stats = collections.Counter()
        row = self.detail_row(status_quote="Applications are taken by invitation only.")
        ai_pass.ground_details(row, None, [self.page], [], stats=stats)
        # Kept: three applicant, three area, two requirement and two step fields; dropped: the two status fields.
        self.assertEqual(stats, {"details_kept": 10, "details_dropped": 2})
        ai_pass.ground_details(self.detail_row(), None, [], [], stats=stats)   # no page text: all twelve go
        self.assertEqual(stats, {"details_kept": 10, "details_dropped": 14})
        ai_pass.ground_details(dict(self.row), None, [self.page], [], stats=stats)   # nothing sent, nothing counted
        self.assertEqual(stats, {"details_kept": 10, "details_dropped": 14})
        # apply_verdicts passes its stats on.
        stats = collections.Counter()
        ai_pass.apply_verdicts({"rows": [tracked_row()]}, [verdict("update", self.detail_row())], set(), {SOURCE},
                               [self.page], TODAY, [], stats=stats)
        self.assertEqual(dict(stats), {"details_kept": 12, "details_dropped": 0})
        # The fields counted are the detail groups' fields the model may send.
        groups = {k for _, keys, _ in ai_pass.DETAIL_GROUPS for k in keys}
        self.assertEqual(set(ai_pass.DETAIL_FIELDS),
                         groups - set(ai_pass.CODE_OWNED) - {"applicant_types_incomplete"})

    def test_no_fetched_text_drops_every_detail(self):
        for texts in ([], ["", None], ()):
            with self.subTest(texts=texts):
                row = self.detail_row()
                log = []
                verified = ai_pass.ground_details(row, None, texts, log)
                # The marks go with the rest: a stored row keeps its own until a page can be read.
                self.assertEqual(row, self.row)
                self.assertEqual(verified, set())
                self.assertEqual(len(log), 1)
                self.assertIn("no page text was fetched", log[0])
        # The same row with the page keeps every detail.
        row = self.detail_row()
        verified = ai_pass.ground_details(row, None, [self.page], [])
        self.assertEqual(row, dict(self.detail_row(), timing_verified=True))
        self.assertEqual(verified, set(row) - set(self.row))

    def test_applicant_types_sent_as_a_string_is_dropped_and_the_row_still_builds(self):
        row = dict(self.row, applicant_types="nonprofit", applicant_types_quote=self.quote)
        ai_pass.ground_details(row, None, [self.page], [])
        self.assertNotIn("applicant_types", row)
        ai_pass.smoke(row, self.today)

    def test_detail_items_in_the_wrong_shape_are_dropped_one_by_one(self):
        row = self.detail_row(
            requirements="Applicants must hold a current state behavioral health license.",
            milestones=["2027-02-01", {"label": "Letter of intent", "date": "2027-02-01",
                                       "quote": "A letter of intent is required by February 1, 2027."}],
            service_areas="PA")
        log = []
        ai_pass.ground_details(row, None, [self.page], log)
        self.assertNotIn("requirements", row)
        self.assertIs(row["requirements_checked"], False)
        self.assertNotIn("service_areas", row)
        self.assertEqual([m["label"] for m in row["milestones"]], ["Letter of intent"])
        self.assertIs(row["milestones_checked"], False)
        self.assertEqual(row["applicant_types"], ["nonprofit", "government", "tribal"])
        self.assertTrue(row["timing_verified"])
        self.assertEqual(len(log), 3)   # requirements, one milestone item, service_areas
        ai_pass.smoke(row, self.today)

    def test_apply_verdicts_applies_the_row_without_the_details_it_could_not_find(self):
        new = tracked_row(grant_id="new-grant", applicant_types=["nonprofit"], applicant_types_complete=True,
                          applicant_types_quote=self.quote, application_status="open",
                          status_quote="Applications are taken by invitation only.", timing_verified=True)
        new.pop("last_verified")
        src = {"rows": [tracked_row()]}
        log = []
        result = ai_pass.apply_verdicts(src, [verdict("add", new)], set(), {SOURCE}, [self.page], TODAY, log)
        self.assertEqual(result["added"], ["new-grant"])
        added = src["rows"][1]
        self.assertEqual((added["applicant_types"], added["applicant_types_complete"]), (["nonprofit"], True))
        for key in ("application_status", "status_quote", "timing_verified"):
            self.assertNotIn(key, added)
        self.assertEqual(log, ["new-grant: application_status, status_quote dropped, quote not found on a "
                               "fetched page"])

    def test_update_with_a_list_not_called_complete_clears_the_old_completeness_mark(self):
        src = {"rows": [tracked_row(applicant_types=["nonprofit", "government", "tribal"],
                                    applicant_types_complete=True, applicant_types_quote=self.quote)]}
        for label, sent in (("model sent false", ["nonprofit"]), ("unknown type dropped", ["nonprofit", "hospital"])):
            with self.subTest(label):
                cur = src["rows"][0]
                cur["applicant_types_complete"] = True
                patch = {"grant_id": "example", "applicant_types": sent, "applicant_types_quote": self.quote,
                         "applicant_types_complete": label == "unknown type dropped"}
                result = ai_pass.apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE}, [self.page],
                                                TODAY, [])
                self.assertEqual(result["updated"], ["example"])
                row = src["rows"][0]
                self.assertEqual(row["applicant_types"], ["nonprofit"])
                self.assertIs(row["applicant_types_complete"], False)

    def test_update_cannot_keep_an_old_true_requirement_or_step_mark(self):
        lost = {"requirements": {"label": "Be accredited.",
                                 "quote": "Applicants must be accredited by the Joint Commission."},
                "milestones": {"label": "Site visit", "date": "2027-02-01",
                               "quote": "A site visit is required by February 1, 2027."}}
        for key, checked in (("requirements", "requirements_checked"), ("milestones", "milestones_checked")):
            good = self.detail_row()[key]
            cases = {"an item's quote is not on the page": {key: good + [lost[key]], checked: True},
                     "the model did not send true": {key: good},
                     "the mark sent without its list": {checked: True}}
            for label, sent in cases.items():
                with self.subTest(mark=checked, case=label):
                    src = {"rows": [self.detail_row()]}
                    self.assertIs(src["rows"][0][checked], True)
                    patch = {"grant_id": "example", **copy.deepcopy(sent)}
                    result = ai_pass.apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE}, [self.page],
                                                    TODAY, [])
                    self.assertEqual(result["updated"], ["example"])
                    self.assertIs(src["rows"][0][checked], False)

    def test_item_source_url_is_kept_only_when_it_is_a_checked_address(self):
        other, unfetched, farm = ("https://example.org/other-page", "https://example.org/unfetched",
                                  "https://www.grantfinder.com/example")

        def requirement(n, url):
            return {"id": f"r{n}", "label": f"Requirement {n}", "source_url": url,
                    "quote": "Applicants must hold a current state behavioral health license."}

        row = dict(self.row, requirements=[requirement(1, other), requirement(2, unfetched), requirement(3, farm)])
        ai_pass.ground_details(row, None, [self.page], [], urls={SOURCE, other + "/", farm})
        self.assertEqual([r["source_url"] for r in row["requirements"]], [other + "/", SOURCE, SOURCE])

        # Without urls, any address the model sends is kept, as before.
        row = dict(self.row, requirements=[requirement(1, unfetched)])
        ai_pass.ground_details(row, None, [self.page], [])
        self.assertEqual(row["requirements"][0]["source_url"], unfetched)

        # apply_verdicts passes the addresses fetched in this check and the allowed ones.
        src = {"rows": [tracked_row()]}
        patch = {"grant_id": "example", "requirements": [requirement(1, other), requirement(2, unfetched)]}
        result = ai_pass.apply_verdicts(src, [verdict("update", patch)], {other}, {SOURCE}, [self.page], TODAY, [])
        self.assertEqual(result["updated"], ["example"])
        self.assertEqual([r["source_url"] for r in src["rows"][0]["requirements"]], [other, SOURCE])

    def test_each_page_is_keyed_once_per_check(self):
        pages = [self.page, CURLY_PAGE]
        row = self.detail_row()
        with mock.patch.object(ai_pass, "quote_key", wraps=ai_pass.quote_key) as key:
            ai_pass.ground_details(row, None, pages, [])
        keyed = [c.args[0] for c in key.call_args_list if c.args and c.args[0] in pages]
        self.assertEqual(sorted(keyed), sorted(pages))
        self.assertEqual(row, dict(self.detail_row(), timing_verified=True))

    def test_normalize_keeps_detail_lists_as_lists(self):
        row = ai_pass.normalize(dict(self.row, applicant_types=["nonprofit"], service_areas=["US"]))
        self.assertEqual(row["applicant_types"], ["nonprofit"])
        self.assertEqual(row["service_areas"], ["US"])


APPLICANT_QUOTE = "Eligible applicants are non-profit organizations, units of local government"
STATUS_QUOTE = "Applications are being accepted now."
DEADLINE_QUOTE = "Applications are due March 15, 2027 at 5:00 PM ET."
# The funder's page for the next cycle: a new deadline, a new status wording and a new letter of intent.
NEW_CYCLE_PAGE = ("Applications for the 2027 cycle are due April 30, 2027 at 5:00 PM ET. "
                  "Applications are open now for the spring round. "
                  "A letter of intent is required by March 1, 2027.")
NEW_MILESTONE = {"id": "loi", "kind": "letter-of-intent", "label": "Letter of intent", "required": True,
                 "date": "2027-03-01", "quote": "A letter of intent is required by March 1, 2027.",
                 "source_url": SOURCE}


def applicant_details():
    return dict(applicant_types=["nonprofit", "government", "tribal"], applicant_types_complete=True,
                applicant_types_quote=APPLICANT_QUOTE)


def status_details():
    return dict(application_status="open", status_quote=STATUS_QUOTE)


def list_details():
    """The requirement and step lists of MARKDOWN_PAGE, each with its checked mark."""
    return dict(requirements=[{"id": "state-license", "label": "Hold a current state behavioral health license.",
                               "quote": "Applicants must hold a current state behavioral health license.",
                               "source_url": SOURCE}],
                requirements_checked=True,
                milestones=[{"id": "loi", "kind": "letter-of-intent", "label": "Letter of intent", "required": True,
                             "date": "2027-02-01", "quote": "A letter of intent is required by February 1, 2027.",
                             "source_url": SOURCE}],
                milestones_checked=True)


# The funder's page later on: the applicant and status sentences are still there, the requirement and the
# letter of intent are gone.
LATER_PAGE = ("Eligible applicants are non-profit organizations, units of local government, and federally "
              "recognized Tribes. Applications are being accepted now.")


def checked_row(**changes):
    """A tracked row whose details were all verified on MARKDOWN_PAGE in the check of 2026-12-10."""
    return tracked_row(
        deadline="2027-03-15", evidence={"deadline_quote": DEADLINE_QUOTE},
        deadline_time_label="5:00 PM ET", deadline_at="2027-03-15T17:00:00-04:00",
        **applicant_details(),
        service_areas=["PA:bucks-county"], service_area_label="Bucks County, Pennsylvania",
        service_area_quote="federally recognized Tribes located in Bucks County",
        **list_details(),
        **status_details(), opens_on="2027-01-05", timing_verified=True,
        details_checked_on="2026-12-10", last_verified="2026-12-10", next_check="2026-12-31",
        **{"nofo_url": SOURCE, **changes})


class StaleDetailTests(unittest.TestCase):
    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def update(self, patch, cur=None, texts=(MARKDOWN_PAGE,)):
        """Apply one update verdict to a source holding `cur` (default checked_row()); return the stored row."""
        src = {"rows": [cur if cur is not None else checked_row()]}
        log, pages = [], [ai_pass.Page(t, [SOURCE]) for t in texts]
        result = ai_pass.apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE}, pages, TODAY, log)
        self.assertEqual(result["updated"], ["example"], log)
        return src["rows"][0]

    def assertKept(self, row, keys, cur=None):
        cur = cur if cur is not None else checked_row()
        for key in keys:
            with self.subTest(kept=key):
                self.assertEqual(row.get(key), cur[key])

    def assertGone(self, row, keys):
        for key in keys:
            with self.subTest(gone=key):
                self.assertIn(row.get(key, "absent"), ("absent", []))

    def test_update_with_new_deadline_and_no_fresh_details_clears_date_details(self):
        row = self.update({"grant_id": "example", "deadline": "2027-04-30",
                           "evidence": {"deadline_quote": "Applications for the 2027 cycle are due April 30, 2027"}},
                          texts=[NEW_CYCLE_PAGE])
        self.assertEqual(row["deadline"], "2027-04-30")
        self.assertGone(row, ai_pass.DATE_DETAILS + ("details_checked_on",))
        applicant = [k for k in ai_pass.APPLICANT_DETAILS if k in checked_row()]
        self.assertEqual(len(applicant), 8)
        self.assertKept(row, applicant)
        self.assertEqual((row["last_verified"], row["next_check"]), ("2026-12-22", "2026-12-29"))

    def test_update_with_new_deadline_keeps_freshly_supplied_status_and_milestones(self):
        row = self.update({"grant_id": "example", "deadline": "2027-04-30",
                           "evidence": {"deadline_quote": "Applications for the 2027 cycle are due April 30, 2027"},
                           "application_status": "open", "status_quote": "Applications are open now for the spring round.",
                           "milestones": [NEW_MILESTONE], "milestones_checked": True},
                          texts=[NEW_CYCLE_PAGE])
        self.assertEqual((row["application_status"], row["status_quote"]),
                         ("open", "Applications are open now for the spring round."))
        self.assertEqual(row["milestones"], [NEW_MILESTONE])
        self.assertIs(row["milestones_checked"], True)
        self.assertIs(row["timing_verified"], True)
        # The old cycle's time of day and opening date were not re-supplied.
        self.assertGone(row, ("deadline_at", "deadline_time_label", "opens_on"))
        # Only the status quote was verified, and old details went: the check date goes with them.
        self.assertNotIn("details_checked_on", row)
        self.assertKept(row, [k for k in ai_pass.APPLICANT_DETAILS if k in checked_row()])
        self.assertEqual(row["next_check"], "2026-12-29")

    def test_update_with_new_eligibility_keeps_freshly_supplied_applicant_types(self):
        cur = checked_row(eligibility="Nonprofits and local governments.")
        row = self.update({"grant_id": "example", "eligibility": "Nonprofits, local governments and Tribes.",
                           "applicant_types": ["nonprofit", "government", "tribal"],
                           "applicant_types_complete": True, "applicant_types_quote": APPLICANT_QUOTE},
                          cur=cur)
        self.assertEqual(row["eligibility"], "Nonprofits, local governments and Tribes.")
        self.assertKept(row, applicant_details(), cur)
        self.assertGone(row, ("requirements_checked", "service_areas", "service_area_label",
                              "service_area_quote", "details_checked_on"))
        self.assertKept(row, ["requirements"], cur)   # a recorded rule stays for its round
        self.assertKept(row, [k for k in ai_pass.DATE_DETAILS if k in cur], cur)

    def test_unchanged_row_keeps_details_and_their_check_date(self):
        cur = checked_row()
        row = self.update({"grant_id": "example", "deadline": "2027-03-15", "source_url": SOURCE, "state": "US",
                           "path": "Line-item", "evidence": {"deadline_quote": DEADLINE_QUOTE}})
        self.assertKept(row, [k for k in ai_pass.DATE_DETAILS + ai_pass.APPLICANT_DETAILS if k in cur])
        self.assertEqual(row["details_checked_on"], "2026-12-10")
        self.assertEqual((row["last_verified"], row["next_check"]), ("2026-12-22", "2026-12-29"))

    def test_details_checked_stamped_only_when_quotes_and_both_list_marks_verified(self):
        full = {**applicant_details(), **status_details(), **list_details()}
        cases = (("both quotes and both list marks", full, "2026-12-22", "2027-01-12"),
                 ("both lists marked false", {**full, "requirements_checked": False, "milestones_checked": False},
                  "2026-12-22", "2027-01-12"),
                 ("both quotes, no list marks", {**applicant_details(), **status_details()},
                  "2026-12-10", "2026-12-29"),
                 ("both quotes, only the requirement mark", {**applicant_details(), **status_details(),
                                                             "requirements_checked": True},
                  "2026-12-10", "2026-12-29"),
                 ("only the applicant quote", applicant_details(), "2026-12-10", "2026-12-29"),
                 ("only the status quote", status_details(), "2026-12-10", "2026-12-29"),
                 ("status quote not on the page",
                  {**full, "status_quote": "Applications are taken by invitation only."}, "2026-12-10", "2026-12-29"))
        for label, sent, checked_on, next_check in cases:
            with self.subTest(label):
                row = self.update({"grant_id": "example", **copy.deepcopy(sent)})
                self.assertEqual((row["details_checked_on"], row["next_check"], row["last_verified"]),
                                 (checked_on, next_check, "2026-12-22"))

        # A new row is stamped the same way.
        for label, sent, stamped in (("all four", full, True),
                                     ("both quotes, no list marks", {**applicant_details(), **status_details()}, False),
                                     ("applicant only", applicant_details(), False)):
            with self.subTest(new_row=label):
                new = dict(tracked_row(grant_id="new-grant"), **sent)
                src = {"rows": []}
                result = ai_pass.apply_verdicts(src, [verdict("add", new)], set(), {SOURCE}, [MARKDOWN_PAGE],
                                                TODAY, [])
                self.assertEqual(result["added"], ["new-grant"])
                row = src["rows"][0]
                self.assertEqual(row.get("details_checked_on"), "2026-12-22" if stamped else None)
                self.assertEqual(row["next_check"], "2027-01-12" if stamped else "2026-12-29")

    def test_bare_update_refreshes_last_verified_but_not_details_checked(self):
        for label, patch, texts in (
                ("a deadline wording", {"grant_id": "example",
                                        "evidence": {"deadline_quote": "due March 15, 2027 at 5:00 PM ET"}},
                 [MARKDOWN_PAGE]),
                ("a re-read with nothing new", {"grant_id": "example"}, [])):
            with self.subTest(label):
                row = self.update(patch, texts=texts)
                self.assertEqual(row["last_verified"], "2026-12-22")
                self.assertEqual(row["details_checked_on"], "2026-12-10")
                self.assertEqual(row["next_check"], "2026-12-29")
                self.assertKept(row, [k for k in ai_pass.DATE_DETAILS + ai_pass.APPLICANT_DETAILS
                                      if k in checked_row()])

    def test_a_reworded_deadline_quote_keeps_the_time_only_while_it_holds_the_label(self):
        cur = checked_row()
        self.assertEqual(cur["deadline_time_label"], "5:00 PM ET")
        kept = {"grant_id": "example", "evidence": {"deadline_quote": "due March 15, 2027 at 5:00 PM ET"}}
        row = self.update(kept)
        self.assertEqual((row["deadline_time_label"], row["deadline_at"]), ("5:00 PM ET", "2027-03-15T17:00:00-04:00"))
        self.assertEqual(row["details_checked_on"], "2026-12-10")

        src = {"rows": [checked_row()]}
        log = []
        reworded = {"grant_id": "example", "evidence": {"deadline_quote": "Applications are due March 15, 2027"}}
        result = ai_pass.apply_verdicts(src, [verdict("update", reworded)], set(), {SOURCE}, [MARKDOWN_PAGE], TODAY,
                                        log)
        self.assertEqual(result["updated"], ["example"], log)
        row = src["rows"][0]
        self.assertGone(row, ("deadline_time_label", "deadline_at"))
        self.assertEqual(row["evidence"]["deadline_quote"], "Applications are due March 15, 2027")
        self.assertKept(row, [k for k in ai_pass.DATE_DETAILS + ai_pass.APPLICANT_DETAILS
                              if k in checked_row() and k not in ("deadline_time_label", "deadline_at")])
        self.assertEqual(log, ["example: deadline_time_label, deadline_at removed, the label is not in the new "
                               "deadline quote"])

        # The same rewording with the time re-supplied from the new quote keeps what was supplied.
        row = self.update({**reworded, "evidence": {"deadline_quote": "Applications are due March 15, 2027 at 5:00 PM"},
                           "deadline_time_label": "5:00 PM", "deadline_at": "2027-03-15T17:00:00-04:00"})
        self.assertEqual((row["deadline_time_label"], row["deadline_at"]), ("5:00 PM", "2027-03-15T17:00:00-04:00"))

    def test_a_stored_deadline_at_stays_only_while_it_is_the_time_of_the_merged_label(self):
        def update(patch, cur=None, texts=(MARKDOWN_PAGE,)):
            src = {"rows": [cur if cur is not None else checked_row()]}
            log = []
            result = ai_pass.apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE}, list(texts), TODAY, log)
            self.assertEqual(result["updated"], ["example"], log)
            return src["rows"][0], log

        removed = ["example: deadline_at removed, it is not the time of the label in the deadline quote"]
        # The reproduced case: a new quote and label at 11:59 PM, no deadline_at; the stored 17:00 goes.
        late = "Applications are due March 15, 2027 at 11:59 PM"
        row, log = update({"grant_id": "example", "evidence": {"deadline_quote": late},
                           "deadline_time_label": "11:59 PM"}, texts=[late + "."])
        self.assertEqual(row["deadline_time_label"], "11:59 PM")
        self.assertEqual(row["evidence"]["deadline_quote"], late)
        self.assertNotIn("deadline_at", row)
        self.assertEqual(log, removed)

        # The quote unchanged and only the label changed to another time in it: the stored 17:00 goes too.
        two_times = "Applications are due March 15, 2027 at 5:00 PM ET; late files are taken until 11:59 PM ET"
        cur = {**checked_row(), "evidence": {"deadline_quote": two_times}}
        row, log = update({"grant_id": "example", "deadline_time_label": "11:59 PM ET"}, cur=cur, texts=[two_times])
        self.assertEqual(row["deadline_time_label"], "11:59 PM ET")
        self.assertNotIn("deadline_at", row)
        self.assertEqual(log, removed)

        # A label re-supplied at the same time keeps the stored deadline_at.
        row, log = update({"grant_id": "example", "deadline_time_label": "5:00 p.m. ET"})
        self.assertEqual((row["deadline_time_label"], row["deadline_at"]),
                         ("5:00 p.m. ET", "2027-03-15T17:00:00-04:00"))
        self.assertEqual(log, [])

        # A new label sent with its matching deadline_at keeps both.
        row, log = update({"grant_id": "example", "evidence": {"deadline_quote": late},
                           "deadline_time_label": "11:59 PM", "deadline_at": "2027-03-15T23:59:00-04:00"},
                          texts=[late + "."])
        self.assertEqual((row["deadline_time_label"], row["deadline_at"]), ("11:59 PM", "2027-03-15T23:59:00-04:00"))
        self.assertEqual(log, [])

    def test_hand_typed_details_are_removed_by_first_check_that_does_not_replace_them(self):
        hand_typed = dict(application_status="open", milestones=[{"label": "Letter of intent", "date": "2027-02-01"}],
                          applicant_types=["nonprofit"], applicant_types_incomplete=True,
                          requirements=[{"label": "Hold a license."}], service_areas=["PA"])
        row = self.update({"grant_id": "example"}, cur=tracked_row(**hand_typed))
        self.assertGone(row, hand_typed)
        self.assertEqual(row["last_verified"], "2026-12-22")

        # The applicant list re-supplied with its quote stays; the rest of the hand-typed details go.
        row = self.update({"grant_id": "example", **applicant_details()}, cur=tracked_row(**hand_typed))
        self.assertKept(row, applicant_details(), applicant_details())
        self.assertGone(row, ("application_status", "milestones", "applicant_types_incomplete", "requirements",
                              "service_areas", "details_checked_on"))

    def test_update_with_no_page_text_leaves_the_stored_details_and_marks_alone(self):
        cur = checked_row()
        for mark in ("applicant_types_complete", "requirements_checked", "milestones_checked"):
            self.assertIs(cur[mark], True)
        # The model sends a new list and every mark, but no page could be fetched.
        patch = {"grant_id": "example", **applicant_details(), "applicant_types_complete": False,
                 "requirements": [], "requirements_checked": False,
                 "milestones": [NEW_MILESTONE], "milestones_checked": True, **status_details()}
        row = self.update(patch, cur=cur, texts=[])
        for mark in ("applicant_types_complete", "requirements_checked", "milestones_checked"):
            with self.subTest(mark=mark):
                self.assertIs(row[mark], True)
        self.assertKept(row, [k for k in ai_pass.DATE_DETAILS + ai_pass.APPLICANT_DETAILS if k in checked_row()])
        self.assertEqual(row["details_checked_on"], "2026-12-10")
        self.assertEqual(row["last_verified"], "2026-12-22")
        self.assertEqual(date.fromisoformat(row["next_check"]) - TODAY, ai_pass.timedelta(days=ai_pass.RECHECK_DAYS))

    def test_each_trigger_removes_only_its_own_groups_details(self):
        new_page = "https://example.org/new-page"
        changes = {"deadline": "2027-04-30", "nofo_url": new_page, "source_url": new_page,
                   "eligibility": "Nonprofits, local governments and Tribes.", "state": "PA", "path": "Direct"}
        triggers = list(dict.fromkeys(ai_pass.DATE_TRIGGERS + ai_pass.APPLICANT_TRIGGERS))
        self.assertEqual(sorted(changes), sorted(triggers))
        groups = ((ai_pass.DATE_TRIGGERS, [k for k in ai_pass.DATE_DETAILS if k in checked_row()]),
                  (ai_pass.APPLICANT_TRIGGERS, [k for k in ai_pass.APPLICANT_DETAILS if k in checked_row()]))
        self.assertEqual([len(keys) for _, keys in groups], [8, 8])
        for field in triggers:
            with self.subTest(trigger=field):
                # An update that changes only this field and supplies no details.
                patch, texts = {"grant_id": "example", field: changes[field]}, [MARKDOWN_PAGE]
                if field == "deadline":
                    patch["evidence"] = {"deadline_quote": "Applications for the 2027 cycle are due April 30, 2027"}
                    texts = [NEW_CYCLE_PAGE]
                src = {"rows": [checked_row()]}
                log = []
                result = ai_pass.apply_verdicts(src, [verdict("update", patch)], {new_page}, {SOURCE}, texts,
                                                TODAY, log)
                self.assertEqual(result["updated"], ["example"], log)
                row = src["rows"][0]
                self.assertEqual(row[field], changes[field])
                # A recorded rule stays for its round, a dated step while the deadline stands.
                stay = ["requirements"] if field == "deadline" else ["requirements", "milestones"]
                for group_triggers, keys in groups:
                    if field in group_triggers:
                        self.assertGone(row, [k for k in keys if k not in stay])
                    else:
                        self.assertKept(row, keys)
                self.assertKept(row, stay)
                self.assertNotIn("details_checked_on", row)

    def test_check_date_is_not_refreshed_by_checks_that_do_not_re_read_the_lists(self):
        # A full check on 2026-11-01, then three checks that send only the applicant and status details,
        # against a page that no longer carries the requirement or the letter of intent.
        src = {"rows": [tracked_row(deadline="2027-03-15", evidence={"deadline_quote": DEADLINE_QUOTE}, nofo_url=SOURCE)]}
        full = {"grant_id": "example", **applicant_details(), **status_details(), **list_details()}
        log = []
        ai_pass.apply_verdicts(src, [verdict("update", full)], set(), {SOURCE}, [ai_pass.Page(MARKDOWN_PAGE, [SOURCE])],
                               date(2026, 11, 1), log)
        row = src["rows"][0]
        self.assertEqual((row["details_checked_on"], row["requirements_checked"], row["milestones_checked"]),
                         ("2026-11-01", True, True), log)
        for day in (date(2026, 11, 22), date(2026, 12, 13), date(2027, 1, 3)):
            with self.subTest(day=day):
                result = ai_pass.apply_verdicts(
                    src, [verdict("update", {"grant_id": "example", **applicant_details(), **status_details()})],
                    set(), {SOURCE}, [LATER_PAGE], day, log)
                self.assertEqual(result["updated"], ["example"], log)
                self.assertEqual(src["rows"][0]["last_verified"], day.isoformat())
                self.assertEqual(src["rows"][0]["details_checked_on"], "2026-11-01")
                self.assertEqual(src["rows"][0]["next_check"], (day + ai_pass.timedelta(days=7)).isoformat())
        self.assertEqual(log, [])
        # A check that sends all four gets the new date.
        control = copy.deepcopy(src)
        result = ai_pass.apply_verdicts(control, [verdict("update", full)], set(), {SOURCE}, [MARKDOWN_PAGE],
                                        date(2027, 1, 3), log)
        self.assertEqual(result["updated"], ["example"], log)
        self.assertEqual((control["rows"][0]["details_checked_on"], control["rows"][0]["next_check"]),
                         ("2027-01-03", "2027-01-24"))

    def test_checked_row_is_due_again_after_21_days_not_7(self):
        self.assertEqual((ai_pass.RECHECK_DAYS, ai_pass.DETAIL_RECHECK_DAYS), (7, 21))
        row = self.update({"grant_id": "example", **applicant_details(), **status_details(), **list_details()})
        self.assertEqual(row["details_checked_on"], "2026-12-22")
        self.assertEqual(date.fromisoformat(row["next_check"]) - TODAY, ai_pass.timedelta(days=21))
        # The next check, if it verifies less, brings the row back after a week.
        src = {"rows": [row]}
        ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example"})], set(), {SOURCE}, [MARKDOWN_PAGE],
                               date(2027, 1, 12), [])
        self.assertEqual((row["next_check"], row["details_checked_on"]), ("2027-01-19", "2026-12-22"))

    def test_apply_verdicts_update_with_quotes_writes_details_and_stamps(self):
        details = {k: v for k, v in checked_row().items()
                   if k in ai_pass.DATE_DETAILS + ai_pass.APPLICANT_DETAILS and k != "timing_verified"}
        cur = tracked_row(deadline="2027-03-15", evidence={"deadline_quote": DEADLINE_QUOTE}, nofo_url=SOURCE,
                          applicant_types_incomplete=True)
        row = self.update({"grant_id": "example", **copy.deepcopy(details)}, cur=cur)
        self.assertEqual({k: row.get(k) for k in details}, details)
        self.assertIs(row["timing_verified"], True)
        self.assertNotIn("applicant_types_incomplete", row)
        self.assertEqual((row["details_checked_on"], row["last_verified"], row["next_check"]),
                         ("2026-12-22", "2026-12-22", "2027-01-12"))

    def test_clear_stale_details_on_a_new_source_keeps_only_what_was_supplied(self):
        cur = checked_row()
        merged = dict(cur, source_url="https://example.org/new-page")
        self.assertIsNone(ai_pass.clear_stale_details(merged, cur, {"applicant_types", "applicant_types_quote",
                                                                     "status_quote"}))
        details = set(ai_pass.DATE_DETAILS + ai_pass.APPLICANT_DETAILS)
        self.assertEqual({k for k in merged if k in details}, {"applicant_types", "applicant_types_quote",
                                                                "status_quote", "requirements", "milestones"})
        self.assertNotIn("details_checked_on", merged)


RECHECK_DAY = date(2026, 12, 23)


class RecordedRuleTests(unittest.TestCase):
    """A requirement once recorded stays for its round. A check lists only what it could open and thought of, so code
    puts back what it left out; the check removes a rule by sending it as removed, with the quote that shows it."""
    RFP, NEXT, TERMS = (f"https://example.org/{name}.pdf" for name in ("rfp", "next-rfp", "terms"))
    # What a page says when it shows this due date. More than 90 days lie between the first and the last: two rounds.
    DUE = {"2027-03-15": "Applications are due March 15, 2027.", "2027-03-29": "Applications are now due March 29, 2027.",
           "2027-07-30": "The next round is due July 30, 2027.", "2027-08-30": "The next round is now due August 30, 2027."}
    LICENSE = {"id": "state-license", "label": "Hold a current state behavioral health license.",
               "quote": "Applicants must hold a current state behavioral health license.", "source_url": SOURCE}
    HISTORY = {"id": "business-history", "label": "Have at least 12 months of business history.",
               "quote": "A minimum of 12 months of verifiable business history is required.", "source_url": RFP}
    MATCH = {"id": "match", "label": "Provide a cash match.", "quote": "A cash match of ten percent is required of every applicant.",
             "source_url": TERMS}
    INTENT = {"id": "intent", "kind": "letter-of-intent", "label": "Notice of intent", "required": True,
              "date": "2027-01-10", "quote": "The notice of intent is due January 10, 2027.", "source_url": RFP}
    OPENED = ai_pass.Page(MARKDOWN_PAGE, [SOURCE])

    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def recheck(self, patch, stored, pages=(OPENED,), asked=(SOURCE, RFP), decision="update"):
        """Re-check a tracked row that has the `stored` fields. `asked` are the addresses the check asked for and
        `pages` those that opened. Returns (the row afterwards, the log)."""
        src, log = {"rows": [tracked_row(**copy.deepcopy(stored))]}, []
        sent = {"grant_id": "example", **({} if decision == "update" else tracked_row()), **copy.deepcopy(patch)}
        result = ai_pass.apply_verdicts(src, [verdict(decision, sent)], set(asked), {SOURCE}, list(pages), TODAY, log,
                                        recheck="example")
        self.assertEqual(result["updated"] + result["added"], ["example"], log)
        return src["rows"][0], log

    def ids(self, row, key="requirements"):
        return [item["id"] for item in row[key]]

    def test_a_rule_the_check_leaves_out_stays(self):
        stored = {"requirements": [self.LICENSE, self.HISTORY]}
        viewer = ai_pass.Page("Thumbnails Document Outline Zoom Out Zoom In", [self.RFP])
        for label, sent, pages in (("its page did not open", [self.LICENSE], [self.OPENED]),
                                   ("its page opened without the text", [self.LICENSE], [self.OPENED, viewer]),
                                   ("none listed", [], [self.OPENED]),
                                   ("sent again, not found", [self.LICENSE, self.HISTORY], [self.OPENED])):
            for decision in ("update", "add", "watch"):
                with self.subTest(label, decision=decision):
                    row, log = self.recheck({"requirements": sent}, stored, pages, decision=decision)
                    self.assertEqual(sorted(self.ids(row)), ["business-history", "state-license"])
                    self.assertIn(self.HISTORY, row["requirements"])
                    self.assertTrue(any("business history" in line and "kept, this check did not confirm it" in line
                                        for line in log), log)

    def test_a_rule_goes_when_the_check_quotes_that_it_was_dropped(self):
        dropped = {"id": "business-history", "removed": True,
                   "quote": "The business history requirement no longer applies to this round."}
        addendum = ai_pass.Page("Addendum 1. " + dropped["quote"], ["https://example.org/addendum"])
        stored = {"requirements": [self.LICENSE, self.HISTORY]}
        row, log = self.recheck({"requirements": [self.LICENSE, dropped]}, stored, [self.OPENED, addendum])
        self.assertEqual(row["requirements"], [self.LICENSE])
        self.assertTrue(any("business-history" in line and "removed" in line for line in log), log)
        row, _ = self.recheck({"requirements": [dropped]}, stored, [self.OPENED, addendum])
        self.assertEqual(row["requirements"], [self.LICENSE])
        # The words may name the sentence they drop.
        for words in ("The following sentence is deleted from the RFP: {}", "Section 3.2 no longer says: {}",
                      "Waived for this round: {}", "{} This requirement is hereby stricken.", "No business history is needed.",
                      "Business history is not required.", "Applicants do not need to show their business history.",
                      "Section 3.2 is replaced in its entirety."):
            words = words.format(self.HISTORY["quote"])
            with self.subTest(words):
                row, log = self.recheck({"requirements": [self.LICENSE, dict(dropped, quote=words)]}, stored,
                                        [self.OPENED, ai_pass.Page("Addendum 1. " + words, ["https://example.org/addendum"])])
                self.assertEqual(row["requirements"], [self.LICENSE], log)
        # Without the quote on a page it stays, and the list is not called complete.
        row, log = self.recheck({"requirements": [self.LICENSE, dropped], "requirements_checked": True},
                                {**stored, "nofo_url": SOURCE})
        self.assertEqual((self.ids(row), row["requirements_checked"]), (["state-license", "business-history"], False))
        self.assertTrue(any("business-history" in line and "not removed" in line for line in log), log)
        # A removed item is never stored, also where there is nothing to remove, and a step needs no date for it.
        for stored in ({}, {"deadline": "2027-09-15"}):
            row, _ = self.recheck({"deadline": None, "requirements": [dropped],
                                   "milestones": [dict(dropped, due_at="2027-01-10T17:00:00-05:00")]}, stored,
                                  [self.OPENED, addendum])
            self.assertEqual((row["requirements"], row["milestones"]), ([], []))

    def test_a_rules_own_sentence_does_not_show_that_it_was_dropped(self):
        removed = {"id": "state-license", "removed": True, "quote": self.LICENSE["quote"]}
        reworded = dict(self.LICENSE, id="license", label="Be licensed.", quote="must hold a current state behavioral health license")
        medicaid = dict(self.LICENSE, id="medicaid", label="Be enrolled in Medicaid.")
        for label, sent, ids in (("alone", [removed], ["state-license"]),
                                 ("inside a longer quote", [dict(removed, quote="Who may apply ... " + removed["quote"])],
                                  ["state-license"]),
                                 ("a part of it", [dict(removed, quote="Applicants must hold a current state")], ["state-license"]),
                                 ("with words left out", [dict(removed, quote="Applicants must hold ... health license.")],
                                  ["state-license"]),
                                 ("its end and the words after it", [dict(removed, quote="behavioral health license. - Applicants must be enrolled")],
                                  ["state-license"]),
                                 ("the words before it and its start", [dict(removed, quote="Requirements - Applicants must hold a current")],
                                  ["state-license"]),
                                 ("other words of the notice", [dict(removed, quote="The portal opened January 5, 2027.")],
                                  ["state-license"]),
                                 ("listed again under a new id", [reworded, removed], ["license"]),
                                 ("listed again with more words", [dict(reworded, quote="Who may apply ... " + removed["quote"]), removed],
                                  ["license"]),
                                 ("another rule in that sentence", [medicaid, removed], ["medicaid", "state-license"])):
            with self.subTest(label):
                row, log = self.recheck({"requirements": sent}, {"requirements": [self.LICENSE] + [medicaid] * (medicaid in sent)},
                                        [ai_pass.Page("Who may apply. " + MARKDOWN_PAGE, [SOURCE])])
                self.assertEqual(self.ids(row), ids, log)
        # Recorded with words left out: the funder's whole sentence is still the rule's own.
        short = dict(self.LICENSE, quote="Applicants must hold ... behavioral health license.")
        row, log = self.recheck({"requirements": [removed], "requirements_checked": True},
                                {"requirements": [short], "nofo_url": SOURCE})
        self.assertEqual(row["requirements"], [short], log)
        # The words around a rule can say that something else is not required, and some only sound like it.
        page = ai_pass.Page("No match is required. " + self.LICENSE["quote"] + " Matching funds are not required.", [SOURCE])
        for quote in ("behavioral health license. Matching funds are not required.", self.LICENSE["quote"] + " Matching funds are not required.",
                      "No match is required. Applicants must hold a current"):
            with self.subTest(quote):
                row, log = self.recheck({"requirements": [dict(removed, quote=quote)]}, {"requirements": [self.LICENSE]}, [page])
                self.assertEqual(self.ids(row), ["state-license"], log)
        for words in ("Applicants must provide withdrawal management services.", "Projects must remove barriers and eliminate stigma.",
                      "Programs under a Medicaid waiver may apply.", "Prescribers must be DATA-waived practitioners.",
                      "No application is accepted without the license that is required.", "Organizations that are not licensed may not apply."):
            with self.subTest(words):
                row, log = self.recheck({"requirements": [dict(removed, quote=words)]}, {"requirements": [self.LICENSE]},
                                        [ai_pass.Page(MARKDOWN_PAGE + words, [SOURCE])])
                self.assertEqual(self.ids(row), ["state-license"], log)
        # Words about dropping something that are part of the rule itself show nothing either.
        barred = dict(self.LICENSE, id="barred", label="Not have been removed from Medicaid.",
                      quote="Applicants must not have been removed from Medicaid.")
        page = ai_pass.Page(MARKDOWN_PAGE + barred["quote"] + " It was removed from the list.", [SOURCE])
        for quote, ids in ((barred["quote"], ["barred"]), (barred["quote"] + " It was removed from the list.", [])):
            row, log = self.recheck({"requirements": [{"id": "barred", "removed": True, "quote": quote}]},
                                    {"requirements": [barred]}, [page])
            self.assertEqual(self.ids(row), ids, log)

    def test_a_rule_in_a_longer_sentence_is_not_replaced_by_its_neighbour(self):
        # Two recorded rules, one quoting a sentence and one a part of it. The other one, sent again, is no rewording.
        sentence = "Applicants must be licensed by the state and must have three years of experience serving clients."
        license = {"id": "license", "label": "Be licensed.", "quote": sentence, "source_url": SOURCE}
        years = {"id": "years", "label": "Have three years of experience.", "source_url": SOURCE,
                 "quote": "must have three years of experience serving clients"}
        page = ai_pass.Page(MARKDOWN_PAGE + sentence, [SOURCE])
        for again, gone in ((years, license), (license, years), (dict(years, id="new"), license),
                            (dict(years, id="new", label="New.", quote="three years of experience"), license)):
            with self.subTest(again=again["id"], gone=gone["id"]):
                row, log = self.recheck({"requirements": [again, {"id": gone["id"], "removed": True, "quote": gone["quote"]}]},
                                        {"requirements": [license, years]}, [page])
                self.assertIn(gone, row["requirements"], log)
        # Nor is a rule that is sent again under its own id, now quoting the other one's sentence.
        again = dict(self.HISTORY, quote=self.LICENSE["quote"], source_url=SOURCE)
        removed = {"id": "state-license", "removed": True, "quote": self.LICENSE["quote"]}
        row, log = self.recheck({"requirements": [again, removed]}, {"requirements": [self.LICENSE, self.HISTORY]})
        self.assertEqual(row["requirements"], [again, self.LICENSE], log)

    def test_one_listed_rule_stands_for_one_recorded_rule(self):
        sentence = "Applicants must be licensed, enrolled in Medicaid, and have three years of experience."
        license, medicaid, years = ({"id": i, "label": label, "quote": sentence, "source_url": SOURCE} for i, label in (
            ("license", "Be licensed."), ("medicaid", "Be enrolled in Medicaid."), ("years", "Have three years of experience.")))
        page = ai_pass.Page(MARKDOWN_PAGE + sentence, [SOURCE])
        for label, stored, sent, ids in (
                ("same id", [self.LICENSE], dict(self.LICENSE, label="Be licensed."), ["state-license"]),
                ("same id, all its words new, and the page still states the old ones", [self.LICENSE],
                 dict(self.LICENSE, label="Be licensed.", quote=sentence), ["state-license-2", "state-license"]),
                ("two rules under one id", [self.LICENSE, dict(self.HISTORY, id="state-license")], self.LICENSE,
                 ["state-license", "state-license-2"]),
                ("same label", [self.LICENSE], dict(self.LICENSE, id="new", quote=sentence), ["new"]),
                ("same quote", [self.LICENSE], dict(self.LICENSE, id="new", label="Be licensed."), ["new", "state-license"]),
                ("three rules in one sentence", [license, medicaid, years], medicaid, ["medicaid", "license", "years"]),
                ("one of them under a new id", [license, medicaid, years], dict(medicaid, id="new"), ["new", "license", "years"]),
                ("a fourth rule in that sentence", [license, medicaid, years], dict(medicaid, id="new", label="Be insured."),
                 ["new", "license", "medicaid", "years"]),
                ("another rule in a longer quote", [dict(license, quote="Applicants must be licensed, enrolled")], medicaid,
                 ["medicaid", "license"]),
                ("an id that is not text", [dict(self.HISTORY, id=["x"])], self.LICENSE, ["state-license", ["x"]]),
                ("a rule typed by hand, without a quote", [{"id": "typed", "label": "Typed."}], self.LICENSE, ["state-license"])):
            with self.subTest(label):
                row, log = self.recheck({"requirements": [sent]}, {"requirements": stored}, [page])
                self.assertEqual(self.ids(row), ids)
                self.assertEqual(any("replaced by" in line for line in log), label == "same id", log)
        # Its old name sent as removed makes it a new name.
        row, log = self.recheck({"requirements": [dict(self.LICENSE, id="new", label="Be licensed."), {**self.LICENSE, "removed": True}]},
                                {"requirements": [self.LICENSE]}, [page])
        self.assertEqual(self.ids(row), ["new"], log)

    def test_a_rule_sent_twice_is_listed_once(self):
        again, other = dict(self.LICENSE, id="again"), dict(self.LICENSE, id="other", label="Show the license.")
        steps = [dict(self.INTENT, source_url=SOURCE)] * 2
        page = self.page(SOURCE, self.LICENSE, self.INTENT)
        for stored in ({}, {"requirements": [self.LICENSE]}, {"requirements": [self.LICENSE], "last_deadline": "2026-03-16"}):
            with self.subTest(stored=stored):
                row, log = self.recheck({"requirements": [self.LICENSE, self.LICENSE, again, other], "milestones": steps}, stored, [page])
                self.assertEqual((self.ids(row), self.ids(row, "milestones")), (["state-license", "other"], ["intent"]), log)

    def test_each_rule_has_an_id_of_its_own(self):
        # The finder keeps one tick for each id. The same slip in two checks, and two rules sent under one id.
        history, page = dict(self.HISTORY, id="state-license"), self.page(SOURCE, self.LICENSE, self.MATCH)
        slip = dict(self.MATCH, id="business-history", source_url=SOURCE)
        for label, stored, sent in (("the same slip twice", [self.LICENSE, self.HISTORY], [self.LICENSE, slip]),
                                    ("two sent under one id", [self.HISTORY], [slip, dict(self.LICENSE, id="business-history")]),
                                    ("two recorded under one id", [self.LICENSE, history], [self.LICENSE, dict(slip, id="state-license-2")])):
            with self.subTest(label):
                for row in self.checks({"requirements": stored}, *[({"requirements": sent}, [page])] * 3):
                    self.assertEqual({i["quote"] for i in row["requirements"]}, {i["quote"] for i in stored + sent})
                    self.assertEqual(len(set(self.ids(row))), 3, self.ids(row))
                    self.assertIn(stored[0]["id"], [i["id"] for i in row["requirements"] if i["quote"] == stored[0]["quote"]])

    def page(self, url, *words, due=None):
        """A page at this address, or at each of several: the one asked for, then the one it led to."""
        text = " ".join([*(w["quote"] if isinstance(w, dict) else w for w in words), self.DUE.get(due, "")])
        return ai_pass.Page(text, [url] if isinstance(url, str) else url)

    def due(self, day):
        return {"deadline": day, "evidence": {"deadline_quote": self.DUE[day]}}

    def checks(self, stored, *checks, gone=()):
        """Several checks of one grant in a row, each (what it sent, the pages that opened). Returns the row after each."""
        src, rows = {"rows": [tracked_row(**copy.deepcopy(stored))]}, []
        for sent, pages in checks:
            log = []
            sent = sent if isinstance(sent, list) else [sent]   # several verdicts of one conversation
            ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example", **copy.deepcopy(s)}) for s in sent],
                                   {SOURCE, self.RFP, self.NEXT, self.TERMS}, {SOURCE}, list(pages), TODAY, log,
                                   recheck="example", gone=gone)
            rows.append(copy.deepcopy(src["rows"][0]))
        return rows

    def waiting(self, row):
        """Each rule on the row, and the page of an earlier round it still waits on (None: it holds in this one)."""
        return {i["id"]: i.get("unconfirmed") for i in row.get("requirements") or []}

    def test_the_deadline_tells_one_round_from_the_next(self):
        pages = [self.page(url, self.LICENSE, *self.DUE.values()) for url in (SOURCE, self.RFP)]
        stored = {"requirements": [self.HISTORY], "nofo_url": self.RFP, **self.due("2027-03-15")}
        extended, later = self.due("2027-03-29"), self.due("2027-07-30")
        kept, new = ["state-license", "business-history"], ["state-license"]
        for label, patch, before, decision, ids in (
                ("the same deadline", {}, stored, "update", kept),
                ("an extension", extended, stored, "update", kept),
                ("no deadline before or after", {}, {"requirements": [self.HISTORY]}, "watch", kept),
                ("a later round", later, stored, "update", new),
                ("a first deadline", later, {"requirements": [self.HISTORY], "nofo_url": self.RFP}, "update", new)):
            with self.subTest(label):
                row, log = self.recheck({**patch, "requirements": [self.LICENSE]}, before, pages, decision=decision)
                self.assertEqual(self.ids(row), ids, log)
                self.assertEqual(any("business-history" in line and "no longer states it" in line for line in log), ids == new, log)
        # The round closed: its rules wait for the next one, also when the check sent no deadline with `watch`.
        for patch, decision in (({"deadline": None}, "update"), ({}, "watch")):
            row, log = self.recheck({**patch, "requirements": [self.LICENSE]}, stored, pages, decision=decision)
            self.assertEqual(self.waiting(row), {"state-license": "source_url", "business-history": "nofo_url"}, log)
        # No page can say what the next round will drop, before that round has a due date.
        undated = [self.page(url, self.LICENSE) for url in (SOURCE, self.RFP)]
        for checks in range(1, 3):
            row = self.checks(stored, *[({"deadline": None, "requirements": [self.LICENSE]}, undated)] * checks)[-1]
            self.assertEqual(self.waiting(row), {"state-license": None, "business-history": "nofo_url"})

    def test_a_rule_waits_for_a_page_of_the_new_round(self):
        license = dict(self.LICENSE, source_url=self.RFP)
        stored = {"nofo_url": self.RFP, "requirements": [license, self.HISTORY, self.MATCH], "requirements_checked": True,
                  **self.due("2027-03-15")}
        first, new = "2027-03-15", "2027-07-30"
        lists = {"requirements": [license, self.MATCH], "requirements_checked": True}
        web, terms, old = self.page(SOURCE, "News.", due=new), self.page(self.TERMS, self.MATCH), self.page(self.RFP, license, self.HISTORY, due=first)
        web_rule, landed = self.page(SOURCE, license, due=new), "https://example.org/landed"
        both, rest = {"state-license": None, "match": None}, {"business-history": "nofo_url", "match": None}
        unread = {"state-license": "nofo_url", **rest}
        for label, sent, pages, rules, complete, notice in (
                ("the notice was updated", lists, [web, self.page(self.RFP, license, due=new), terms], both, True, self.RFP),
                ("it still states a rule left out", lists, [web, self.page(self.RFP, license, self.HISTORY, due=new), terms],
                 {**both, "business-history": None}, True, self.RFP),
                ("the notice moved to another address", lists, [web, self.page([self.RFP, landed], license, due=new), terms], both, True, self.RFP),
                ("one notice with the due dates of both rounds", lists, [self.page(self.RFP, license, self.HISTORY, self.DUE[first], due=new), terms],
                 {**both, "business-history": None}, True, self.RFP),
                ("another page of its rules was not opened", lists, [web, self.page(self.RFP, license, due=new)],
                 {"state-license": None, "match": "other"}, False, self.RFP),
                ("that page is dated to last round", lists, [web, self.page(self.RFP, license, due=new), self.page(self.TERMS, self.MATCH, due=first)],
                 {"state-license": None, "match": "other"}, False, self.RFP),
                ("that page no longer states its rule", {**lists, "requirements": [license]},
                 [web, self.page(self.RFP, license, due=new), self.page(self.TERMS, license)], {"state-license": None}, True, self.RFP),
                ("that page, reached from another address", {**lists, "requirements": [license]},
                 [web, self.page(self.RFP, license, due=new), self.page([landed, self.TERMS], license)], {"state-license": None}, True, self.RFP),
                ("the address of that page now leads elsewhere", {**lists, "requirements": [license]},
                 [web, self.page(self.RFP, license, due=new), self.page([self.TERMS, landed], license, due=new)],
                 {"state-license": None, "match": "other"}, False, self.RFP),
                ("the notice did not open", lists, [web, terms], unread, False, self.RFP),
                ("it did not open, none sent", {}, [web], {**unread, "match": "other"}, None, self.RFP),
                ("last round's notice is still online", {**lists, "requirements": stored["requirements"]}, [web, old, terms], unread, False, self.RFP),
                ("the same, without a date", {**lists, "requirements": stored["requirements"]},
                 [web, self.page(self.RFP, license, self.HISTORY), terms], unread, False, self.RFP),
                ("it has its own notice", {**lists, "nofo_url": self.NEXT}, [web, self.page(self.NEXT, license, due=new), terms], both, True, self.NEXT),
                ("last round's was opened too", {**lists, "nofo_url": self.NEXT}, [web, self.page(self.NEXT, license, due=new), old, terms],
                 both, True, self.NEXT),
                ("its own notice did not open", {"nofo_url": self.NEXT}, [web], {**unread, "match": "other"}, None, self.NEXT),
                ("what the check calls its own notice is dated to last round", {**lists, "nofo_url": self.NEXT},
                 [web, self.page(self.NEXT, license, due=first), terms], unread, False, self.NEXT),
                ("its own notice is a sign-in page", {**lists, "nofo_url": self.NEXT}, [web, self.page(self.NEXT, "Sign in.", due=new), terms],
                 unread, False, self.NEXT),
                ("its own notice does not show the due date", {**lists, "nofo_url": self.NEXT}, [web, self.page(self.NEXT, license), terms],
                 {"state-license": None, **rest}, False, self.NEXT),
                ("the same, and it states another page's rule", {**lists, "nofo_url": self.NEXT},
                 [web, self.page(self.NEXT, license, self.MATCH)], {"state-license": None, **rest}, False, self.NEXT),
                ("last round's notice does not show a due date", {**lists, "nofo_url": self.NEXT}, [web, self.page(self.RFP, license, self.MATCH)],
                 {**unread, "match": "other"}, False, self.NEXT),
                ("one page of its own is web page and notice", {**lists, "nofo_url": self.NEXT, "source_url": self.NEXT},
                 [self.page(self.NEXT, license, due=new), terms], both, True, self.NEXT),
                # The web page the grant had before can leave rules out.
                ("the web page as the notice", {**lists, "nofo_url": SOURCE}, [web_rule, terms], {"state-license": None, **rest}, False, self.RFP),
                ("the web page, and last round's notice is still online", {**lists, "nofo_url": SOURCE}, [web_rule, old, terms],
                 {"state-license": None, **rest}, False, self.RFP),
                ("the web page under the address it leads to", {**lists, "nofo_url": landed},
                 [self.page([SOURCE, landed], license, due=new), terms], {"state-license": None, **rest}, False, self.RFP),
                ("the notice now leads to the web page", lists, [self.page([self.RFP, SOURCE], license, due=new), terms],
                 {"state-license": None, **rest}, False, self.RFP),
                ("an address nobody asked for", {**lists, "nofo_url": "https://example.org/no"}, [web, terms], unread, False, self.RFP),
                ("the same, and the notice was updated", {**lists, "nofo_url": "https://example.org/no"},
                 [web, self.page(self.RFP, license, due=new), terms], both, True, self.RFP)):
            for decision in ("update", "watch"):
                with self.subTest(label, decision=decision):
                    row, log = self.recheck({**self.due(new), **sent}, stored, pages, decision=decision,
                                            asked=(SOURCE, self.RFP, self.NEXT, self.TERMS))
                    self.assertEqual((self.waiting(row), row.get("requirements_checked"), row["nofo_url"]), (rules, complete, notice), log)
        # A list that was complete last round needs this round's due date on the notice, though all its rules hold.
        row, log = self.recheck({**self.due(new), "requirements": [self.LICENSE], "requirements_checked": True},
                                {**stored, "requirements": [self.LICENSE]}, [self.page(SOURCE, self.LICENSE, due=new), self.page(self.RFP, self.LICENSE)])
        self.assertEqual((self.waiting(row), row["requirements_checked"]), ({"state-license": None}, False), log)
        # The link of the notice is dead: the web page takes its place, and may still leave a rule out or show last round's.
        for page, rules in ((web_rule, {"state-license": None, **rest}), (self.page(SOURCE, license), unread)):
            row = self.checks(stored, ({**self.due(new), **lists, "nofo_url": SOURCE}, [page, self.page(self.TERMS, self.MATCH, due=new)]),
                              gone=(self.RFP,))[-1]
            self.assertEqual((self.waiting(row), row["requirements_checked"], row["nofo_url"]), (rules, False, SOURCE))

    def test_a_rule_of_the_notice_needs_a_page_with_this_rounds_due_date(self):
        # A page without a date can be from any round. For a rule that came from such a page, that is all there is.
        stored = {"nofo_url": self.RFP, "requirements": [dict(self.LICENSE, source_url=self.RFP), self.MATCH], **self.due("2027-03-15")}
        web, terms = self.page(SOURCE, "News.", due="2027-07-30"), self.page(self.TERMS, self.LICENSE, self.MATCH)
        for sent in ([], stored["requirements"]):
            row, log = self.recheck({**self.due("2027-07-30"), "requirements": sent}, stored, [web, terms], asked=(SOURCE, self.RFP, self.TERMS))
            self.assertEqual(self.waiting(row), {"state-license": "nofo_url", "match": None}, log)

    def test_a_new_notice_speaks_for_its_round_without_a_date_that_code_knows(self):
        # It says "due on Friday, July 30". Only the notice of the round before can be out of date.
        new, two = "2027-07-30", ["state-license", "business-history"]
        rules = [dict(self.LICENSE, source_url=self.NEXT), dict(self.HISTORY, source_url=self.NEXT)]
        web, own = self.page(SOURCE, "News.", due=new), self.page(self.NEXT, *rules, "Proposals are due on Friday, July 30.")
        sent = {"nofo_url": self.NEXT, "requirements": rules, "requirements_checked": True}
        check, gap = ({**self.due(new), **sent}, [web, own]), (sent, [self.page(SOURCE, "News."), own])
        last, both = {"nofo_url": self.RFP, "requirements": [dict(self.MATCH, source_url=self.RFP)], **self.due("2027-03-15")}, dict.fromkeys(two)
        closed = {"nofo_url": self.RFP, "last_deadline": "2027-03-15",
                  "requirements": [dict(self.MATCH, source_url=self.RFP, unconfirmed="nofo_url")]}
        for label, stored, checks, waiting in (
                ("the first due date", {}, [check], both),
                ("a rule of last round that it leaves out", last, [check], {**both, "match": "nofo_url"}),
                ("last round has closed", closed, [check], {**both, "match": "nofo_url"}),
                ("it was there before the due date", closed, [gap, check], {**both, "match": "nofo_url"}),
                ("last round had one of its rules", {**last, "requirements": [dict(self.LICENSE, source_url=self.RFP)]}, [check], both),
                ("the same, not sent", {**last, "requirements": [dict(self.LICENSE, source_url=self.RFP)]},
                 [({**self.due(new), "nofo_url": self.NEXT}, [web, own])], {"state-license": None}),
                ("it is the notice of last round", {**last, "nofo_url": self.NEXT, "requirements": []}, [check], dict.fromkeys(two, "nofo_url")),
                ("the same, and a rule still waits for the one before", {**last, "nofo_url": self.NEXT, "requirements": closed["requirements"]}, [check],
                 {**dict.fromkeys(two, "nofo_url"), "match": "nofo_url"}),
                ("the same, last round has closed", {"last_deadline": "2027-03-15", "nofo_url": self.NEXT}, [check], dict.fromkeys(two, "nofo_url"))):
            for row in self.checks(stored, *checks, checks[-1])[len(checks) - 1:]:
                with self.subTest(label):
                    self.assertEqual((self.waiting(row), bool(row.get("requirements_checked")), row["nofo_url"]), (waiting, False, self.NEXT))

    def test_a_first_due_date_leaves_the_rules_of_its_notice(self):
        # No round came before it whose rules they could be.
        rules = [dict(self.LICENSE, source_url=self.RFP), self.HISTORY]
        web, notice = self.page(SOURCE, "News.", due="2027-07-30"), self.page(self.RFP, *rules, "See the website for the due date.")
        stored = {"nofo_url": self.RFP, "requirements": rules, "requirements_checked": True}
        lists, closed = {"requirements": rules, "requirements_checked": True}, ({"deadline": None}, [self.page(SOURCE, "The round has closed.")])
        for label, sent, pages in (("sent again", lists, [web, notice]), ("not sent", {}, [web, notice]), ("it did not open", {}, [web]),
                                   ("only another document has them", lists, [web, self.page(self.TERMS, *rules)])):
            with self.subTest(label):
                first, again, after = self.checks(stored, ({**self.due("2027-07-30"), **sent}, pages), (sent, pages), closed)
                for row in (first, again):
                    self.assertEqual((row["requirements"], bool(row.get("requirements_checked"))), (rules, False))
                self.assertEqual(self.waiting(after), dict.fromkeys(("state-license", "business-history"), "nofo_url"))

    def test_a_rule_keeps_the_page_it_came_from(self):
        # The check can cite another page: the web page, which leaves it out or may do so later, or last round's notice.
        first, new = "2027-03-15", "2027-07-30"
        license, history = dict(self.LICENSE, source_url=self.RFP), dict(self.HISTORY, source_url=self.TERMS)
        web, terms, own = self.page(SOURCE, license, due=new), self.page(self.TERMS, history), self.page(self.NEXT, license, due=new)
        old, part = self.page(self.RFP, license, self.HISTORY, due=first), "12 months of verifiable business history"
        for label, recorded, cited, pages, waits, source in (
                ("the web page leaves it out", self.HISTORY, SOURCE, [web, old], "nofo_url", self.RFP),
                ("last round's notice has it too", history, self.RFP, [web, old, terms, own], None, self.TERMS),
                ("this round's notice has it too", history, self.NEXT, [web, terms, self.page(self.NEXT, license, history, due=new)], None, self.TERMS),
                ("only the web page was read", self.HISTORY, SOURCE, [self.page(SOURCE, self.HISTORY, due=new)], None, self.RFP),
                ("it is on this round's notice now", self.HISTORY, SOURCE, [web, old, self.page(self.NEXT, self.HISTORY, due=new)], None, self.NEXT),
                ("another document of this round has it", self.HISTORY, self.TERMS, [web, self.page(self.TERMS, self.HISTORY, due=new)], None, self.TERMS),
                ("the check found the document that the web page quotes", dict(self.HISTORY, source_url=SOURCE), self.TERMS, [web, terms], None, self.TERMS)):
            for sent in ([dict(recorded, source_url=cited)], []) if cited != self.TERMS else ([dict(recorded, source_url=cited)],):
                with self.subTest(label, sent=len(sent)):
                    row = self.checks({"nofo_url": self.RFP, "requirements": [recorded], **self.due(first)},
                                      ({**self.due(new), "nofo_url": self.NEXT, "requirements": sent}, pages))[0]
                    self.assertEqual((self.waiting(row), row["requirements"][0]["source_url"]), ({"business-history": waits}, source))
        row = self.checks({"nofo_url": self.RFP, "requirements": [self.HISTORY], **self.due(first)},
                          ({**self.due(new), "nofo_url": self.NEXT, "requirements": [dict(self.HISTORY, quote=part, source_url=SOURCE)]},
                           [web, self.page(self.NEXT, f"You need {part}.", due=new)]))[0]
        self.assertEqual((self.waiting(row), row["requirements"][0]["source_url"]), ({"business-history": None}, self.NEXT))   # part of its words
        # Then the web page of the round after that can leave it out.
        rows = self.checks({"nofo_url": self.RFP, "requirements": [self.HISTORY], **self.due(first)},
                           ({"requirements": [dict(self.HISTORY, source_url=SOURCE)]}, [self.page(SOURCE, self.HISTORY, due=first)]),
                           (self.due(new), [web]))
        self.assertEqual(self.waiting(rows[-1]), {"business-history": "nofo_url"})

    def test_a_later_check_settles_the_rules_that_wait(self):
        license = dict(self.LICENSE, source_url=self.RFP)
        stored = {"nofo_url": self.RFP, "requirements": [license, self.HISTORY, self.MATCH], "requirements_checked": True,
                  **self.due("2027-03-15")}
        new = "2027-07-30"
        lists = {"requirements": [license, self.MATCH], "requirements_checked": True}
        web, terms = self.page(SOURCE, "News.", due=new), self.page(self.TERMS, self.MATCH)
        old, own = self.page(self.RFP, license, self.HISTORY, due="2027-03-15"), self.page(self.NEXT, license, due=new)
        both = {"state-license": None, "match": None}
        unread = {"state-license": "nofo_url", "business-history": "nofo_url", "match": "other"}
        closed, announced = ({"deadline": None}, [self.page(SOURCE, "The round has closed.")]), (self.due(new), [web])
        named = ({**self.due(new), "nofo_url": self.NEXT}, [web])
        for label, checks, rules, complete, notice in (
                ("the notice opens", [announced, (lists, [self.page(self.RFP, license, due=new), terms])], both, True, self.RFP),
                ("it opens, none sent", [announced, ({}, [self.page(self.RFP, license, due=new), terms])],
                 {"state-license": None, "match": None}, None, self.RFP),
                ("it still does not open", [announced, ({}, [web])], unread, None, self.RFP),
                ("last round's is still online", [announced, ({**lists, "requirements": stored["requirements"]}, [web, old, terms])],
                 {**unread, "match": None}, False, self.RFP),
                ("the round has its own notice", [announced, ({**lists, "nofo_url": self.NEXT}, [web, own, terms])], both, True, self.NEXT),
                ("its own notice opens later", [named, (lists, [own, terms])], both, True, self.NEXT),
                ("and last round's is still online", [named, (lists, [own, old, terms])], both, True, self.NEXT),
                ("only last round's opens", [named, (lists, [web, old, terms])], {**unread, "match": None}, False, self.NEXT),
                ("its web page in place of its own notice", [named, ({**lists, "nofo_url": SOURCE}, [self.page(SOURCE, license, due=new), terms])],
                 {"state-license": None, "business-history": "nofo_url", "match": None}, False, self.NEXT)):
            for before in ([], [closed]):
                with self.subTest(label, closed_first=bool(before)):
                    row = self.checks(stored, *before, *checks)[-1]
                    self.assertEqual((self.waiting(row), row.get("requirements_checked"), row["nofo_url"]), (rules, complete, notice))
        # Once settled, a rule that a later check leaves out stays as any other.
        rows = self.checks(stored, announced, ({**lists, "nofo_url": self.NEXT}, [own, terms]), ({"requirements": []}, [web]))
        self.assertEqual(self.waiting(rows[-1]), both)

    def test_last_rounds_pages_are_known_in_every_check(self):
        license, first, new = dict(self.LICENSE, source_url=self.RFP), "2027-03-15", "2027-07-30"
        asked = dict(self.MATCH, id="asked", label="Match in cash.")   # from the answers to questions of last round
        stored = {"nofo_url": self.RFP, "requirements": [license, asked], "milestones": [self.INTENT], **self.due(first),
                  "requirements_checked": True, "milestones_checked": True}
        lists = {"requirements": [license, self.HISTORY, asked], "requirements_checked": True, "milestones": [self.INTENT], "milestones_checked": True}
        web, old = self.page(SOURCE, "News.", due=new), self.page(self.RFP, license, self.HISTORY, self.INTENT, due=first)
        answers, reviewed = self.page(self.TERMS, asked, due=first), self.page(SOURCE, "Applications are reviewed as they arrive.")
        waiting = {"state-license": "nofo_url", "business-history": "nofo_url", "asked": "other"}
        for label, patch, page in (("another due date", self.due(new), web), ("no due date", {"deadline": None}, reviewed)):
            with self.subTest(label):   # also when the round before had one before it
                for row in self.checks({**stored, "last_deadline": "2026-03-16"}, *[({**patch, **lists}, [page, old, answers])] * 3):
                    self.assertEqual((self.waiting(row), row["requirements_checked"], row["milestones"], row["milestones_checked"], row["last_deadline"]),
                                     (waiting, False, [], False, first))
        # A closed round, then one announced: the due date of the last one is still known.
        closed = ({"deadline": None}, [reviewed])
        rows = self.checks(stored, closed, *[({**self.due(new), **lists}, [web, old, answers])] * 2)
        self.assertEqual([(self.waiting(r), r["requirements_checked"], r["last_deadline"]) for r in rows[1:]], [(waiting, False, first)] * 2)
        # A rule of this round is not put back in the words of last round, and one found later on last round's notice waits.
        own = dict(license, quote="Applicants must hold a state license or show that they applied for one.", source_url=self.NEXT)
        named = ({**self.due(new), "nofo_url": self.NEXT, "requirements": [own]}, [web, self.page(self.NEXT, own, due=new)])
        row = self.checks(stored, named, ({"requirements": [license, self.HISTORY]}, [web, old]))[-1]
        self.assertEqual({i["id"]: (i["quote"], i.get("unconfirmed")) for i in row["requirements"]}, {
            "state-license": (own["quote"], None), "business-history": (self.HISTORY["quote"], "other"), "asked": (asked["quote"], "other")})
        # A page that names both due dates is one of this round.
        letter = dict(self.INTENT, date="2027-05-10", quote="The notice of intent is due May 10, 2027.")
        row = self.checks({**stored, **self.due(new), "last_deadline": first, "requirements": [license], "milestones": []},
                          ({"requirements": [license, self.HISTORY], "milestones": [letter]},
                           [self.page(self.RFP, license, self.HISTORY, letter, self.DUE[first], due=new)]))[-1]
        self.assertEqual((self.waiting(row), self.ids(row, "milestones")), ({"state-license": None, "business-history": None}, ["intent"]))
        # An extension is the same round: a page with the first date still counts, and the round before stays known.
        extended = self.due("2027-08-30")
        row = self.checks({**stored, **self.due(new), "last_deadline": first, "requirements": [license], "milestones": []},
                          ({**extended, "requirements": [license, self.HISTORY], "milestones": [letter]},
                           [self.page(SOURCE, due="2027-08-30"), self.page(self.RFP, license, self.HISTORY, letter, due=new)]))[-1]
        self.assertEqual((self.waiting(row), self.ids(row, "milestones"), row["last_deadline"]),
                         ({"state-license": None, "business-history": None}, ["intent"], first))
        # Only code records it.
        row, _ = self.recheck({"last_deadline": "2026-01-01"}, {"nofo_url": self.RFP})
        self.assertNotIn("last_deadline", row)

    def test_a_rule_that_this_rounds_notice_no_longer_states_goes_though_it_was_sent(self):
        license, new = dict(self.LICENSE, source_url=self.RFP), "2027-07-30"
        stored = {"nofo_url": self.RFP, "requirements": [license, self.HISTORY], **self.due("2027-03-15")}
        old, own = self.page(self.RFP, license, self.HISTORY, due="2027-03-15"), self.page(self.NEXT, license, due=new)
        sent = {**self.due(new), "nofo_url": self.NEXT, "requirements": [license, self.HISTORY], "requirements_checked": True}
        announced = ({**self.due(new), "nofo_url": self.NEXT}, [self.page(SOURCE, "News.", due=new)])
        for before in ([], [announced]):
            row = self.checks(stored, *before, (sent, [own, old]))[-1]
            self.assertEqual((self.waiting(row), row["requirements_checked"]), ({"state-license": None}, True))

    def test_a_due_date_that_has_passed_starts_no_round(self):
        license, first, new = self.LICENSE, "2027-03-15", "2027-07-30"
        wrong = {"deadline": "2026-03-15", "evidence": {"deadline_quote": "Applications were due March 15, 2026."}}
        past = [self.page(SOURCE, license, wrong["evidence"]["deadline_quote"])]
        for label, stored, back in (("a wrong year, corrected", self.due(first), first), ("the last round's, then the next", {"deadline": None}, new)):
            with self.subTest(label):
                rows = self.checks({"nofo_url": self.RFP, "requirements": [license, self.HISTORY], **stored}, (wrong, past),
                                   (self.due(back), [self.page(SOURCE, license, due=back)]))
                self.assertEqual([self.waiting(r) for r in rows], [{"state-license": None, "business-history": None},
                                                                   {"state-license": None, "business-history": "nofo_url"}])
        # One that is due today does.
        today = f"Applications are due {TODAY:%B} {TODAY.day}, {TODAY.year}."
        row = self.checks({"nofo_url": self.RFP, "requirements": [license, self.HISTORY], **self.due(new)},
                          ({"deadline": TODAY.isoformat(), "evidence": {"deadline_quote": today}}, [self.page(SOURCE, license, today)]))[-1]
        self.assertEqual(self.waiting(row), {"state-license": None, "business-history": "nofo_url"})

    def test_a_rule_seen_on_last_rounds_notice_does_not_go_with_the_web_page(self):
        first, new = "2027-03-15", "2027-07-30"
        stored = {"nofo_url": SOURCE, "last_deadline": first, "requirements": [dict(self.HISTORY, source_url=SOURCE, unconfirmed="source_url")]}
        found = ({"requirements": [self.HISTORY]}, [self.page(self.RFP, self.HISTORY, due=first)])
        web = ({**self.due(new), "requirements": [self.LICENSE]}, [self.page(SOURCE, self.LICENSE, due=new)])
        for checks, rules in (([web], {"state-license": None}), ([found, web], {"state-license": None, "business-history": "other"})):
            self.assertEqual(self.waiting(self.checks(stored, *checks)[-1]), rules)

    def test_a_due_date_that_went_and_came_back_is_not_that_of_a_round_before(self):
        # One check found no due date, the next one did. Then it is extended, and the notice still shows the first date.
        license, first = dict(self.LICENSE, source_url=self.RFP), "2027-03-15"
        lists = {"requirements": [license, self.HISTORY], "milestones": [self.INTENT]}
        notice = self.page(self.RFP, license, self.HISTORY, self.INTENT, due=first)
        rows = self.checks({"nofo_url": self.RFP, **self.due(first), **lists}, ({"deadline": None}, [self.page(SOURCE, "News.")]),
                           ({**self.due(first), **lists}, [notice]), ({**self.due("2027-03-29"), **lists}, [self.page(SOURCE, due="2027-03-29"), notice]))
        self.assertEqual([r.get("last_deadline") for r in rows], [first, None, None])
        for row in rows[1:]:
            self.assertEqual((self.waiting(row), self.ids(row, "milestones")), ({"state-license": None, "business-history": None}, ["intent"]))
        # The notice shows no date, and the check that brings the date back reads a rule there for the first time.
        row = self.checks({"nofo_url": self.RFP, **self.due(first), "requirements": [license]}, ({"deadline": None}, [self.page(SOURCE, "News.")]),
                          ({**self.due(first), "requirements": [license, self.HISTORY]},
                           [self.page(SOURCE, due=first), self.page(self.RFP, license, self.HISTORY)]))[-1]
        self.assertEqual(self.waiting(row), {"state-license": None, "business-history": None})
        # It can come back extended.
        row = self.checks({"nofo_url": self.RFP, **self.due(first), **lists}, ({"deadline": None}, [self.page(SOURCE, "News.")]),
                          ({**self.due("2027-03-29"), **lists}, [self.page(SOURCE, due="2027-03-29"), notice]))[-1]
        self.assertEqual((row.get("last_deadline"), self.ids(row, "milestones")), (None, ["intent"]))

    def test_the_grants_new_web_page_settles_the_rules_of_the_old_one(self):
        # Each round of a grant can have its own web page, next to a notice that never opens.
        medicaid = dict(self.LICENSE, id="medicaid", label="Be enrolled in Medicaid.", quote="Applicants must be enrolled in Medicaid as a provider.")
        stored = {"nofo_url": self.RFP, "requirements": [self.LICENSE, medicaid], **self.due("2027-03-15")}
        page, notice = "https://example.org/2028", "https://example.org/2028-rfp.pdf"
        sent = {**self.due("2027-07-30"), "source_url": page, "nofo_url": notice, "requirements": [dict(self.LICENSE, source_url=page)]}
        row, log = self.recheck(sent, stored, [self.page(page, self.LICENSE, due="2027-07-30")], asked=(page, notice))
        self.assertEqual((self.waiting(row), row["nofo_url"]), ({"state-license": None}, notice), log)
        # The web page was the notice too.
        row, log = self.recheck({**sent, "nofo_url": None}, {**stored, "nofo_url": SOURCE}, [self.page(page, self.LICENSE, due="2027-07-30")], asked=(page,))
        self.assertEqual(self.waiting(row), {"state-license": None}, log)
        # It was, and this round has a notice of its own: its rules wait for that one, also when the web page keeps its address.
        both = {**stored, "nofo_url": SOURCE}
        for web in (page, SOURCE):
            with self.subTest(web=web):
                first = ({**sent, "source_url": web}, [self.page(web, self.LICENSE, due="2027-07-30")])
                own = [self.page(notice, *stated, due="2027-07-30") for stated in ((self.LICENSE, medicaid), (self.LICENSE,))]
                src, log = {"rows": [tracked_row(**copy.deepcopy(both))]}, []
                for sent_now, pages, rules in ((*first, {"state-license": None, "medicaid": "nofo_url"}),
                                               ({"requirements": []}, own[:1], {"state-license": None, "medicaid": None})):
                    ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example", **copy.deepcopy(sent_now)})], {web, notice}, {SOURCE},
                                           pages, TODAY, log, recheck="example")
                    self.assertEqual(self.waiting(src["rows"][0]), rules, log)
                row, log = self.recheck({**sent, "source_url": web}, both, [first[1][0], own[1]], asked=(web, notice))
                self.assertEqual(self.waiting(row), {"state-license": None}, log)
        # One new page for both settles them.
        row, log = self.recheck({**sent, "nofo_url": page}, both, [self.page(page, self.LICENSE, due="2027-07-30")], asked=(page,))
        self.assertEqual((self.waiting(row), row["nofo_url"]), ({"state-license": None}, page), log)
        # Also when it does not open at first.
        rows = self.checks(both, ({**sent, "source_url": self.NEXT, "nofo_url": self.NEXT, "requirements": []}, [self.page(self.TERMS, "Terms.", due="2027-07-30")]),
                           ({"requirements": []}, [self.page(self.NEXT, self.LICENSE, due="2027-07-30")]))
        self.assertEqual([self.waiting(r) for r in rows], [{"state-license": "source_url", "medicaid": "source_url"}, {"state-license": None}])
        # The same page, updated for the new round.
        row, log = self.recheck({**self.due("2027-07-30"), "requirements": []}, stored, [self.page(SOURCE, self.LICENSE, due="2027-07-30")])
        self.assertEqual(self.waiting(row), {"state-license": None}, log)
        # Until that page has opened, both wait.
        row, log = self.recheck({**sent, "requirements": []}, stored, [self.page(self.TERMS, "Terms.", due="2027-07-30")], asked=(page, notice))
        self.assertEqual(self.waiting(row), {"state-license": "source_url", "medicaid": "source_url"}, log)

    def test_a_rule_that_no_page_shows_goes_when_a_second_round_has_ended(self):
        waits = [dict(self.HISTORY, unconfirmed="nofo_url"), dict(self.MATCH, unconfirmed="other")]
        license = dict(self.LICENSE, source_url=self.RFP)
        news = self.page(SOURCE, "News.", due="2027-07-30")
        for label, day, patch, rules in (
                ("it has ended", "2026-12-01", self.due("2027-07-30"), {"state-license": "nofo_url"}),
                ("it closed", "2026-12-01", {"deadline": None}, {"state-license": "nofo_url"}),
                ("its due date was corrected", "2027-01-15", self.due("2027-07-30"),
                 {"state-license": "nofo_url", "business-history": "nofo_url", "match": "other"}),
                ("it goes on", "2026-12-01", {}, {"state-license": None, "business-history": "nofo_url", "match": "other"})):
            with self.subTest(label):
                stored = {"nofo_url": self.RFP, "requirements": [license, *waits], "deadline": day, "evidence": {"deadline_quote": "Due."}}
                row, log = self.recheck({**patch, "requirements": [], "requirements_checked": True}, stored, [news])
                self.assertEqual((self.waiting(row), row["requirements_checked"]), (rules, False), log)
        # Sent again with a page that states it, it stays whatever its age.
        row, log = self.recheck({**self.due("2027-07-30"), "requirements": [waits[1]]},
                                {"nofo_url": self.RFP, "requirements": waits, "deadline": "2026-12-01"}, [news, self.page(self.TERMS, self.MATCH)])
        self.assertEqual(self.waiting(row), {"match": None}, log)

    def test_a_grant_without_a_notice_keeps_the_rules_of_its_documents(self):
        web = self.page(SOURCE, self.LICENSE, due="2027-07-30")
        document = self.page(self.RFP, self.HISTORY)
        lists = {"requirements": [self.LICENSE], "requirements_checked": True, "nofo_url": SOURCE,
                 "milestones": [], "milestones_checked": True}
        for label, deadline, waiting in (("the same round", "2027-07-30", None), ("another round", "2027-03-15", "other"),
                                         ("the first due date", None, None)):
            stored = {"requirements": [self.LICENSE, self.HISTORY], "deadline": deadline}
            for opened, pages, complete in (("the web page alone", [web], False), ("the document too", [web, document], True)):
                with self.subTest(label, opened=opened):
                    row, log = self.recheck({**self.due("2027-07-30"), **lists}, stored, pages)
                    self.assertEqual((self.waiting(row), row["requirements_checked"], row["milestones_checked"], row["nofo_url"]),
                                     ({"state-license": None, "business-history": None if complete else waiting}, complete, complete, SOURCE), log)
                    # Nor are the steps of a check that sent no rules.
                    row, log = self.recheck({**self.due("2027-07-30"), "nofo_url": SOURCE, "milestones": [], "milestones_checked": True}, stored, pages)
                    self.assertIs(row["milestones_checked"], complete, log)

    def test_a_notice_gives_way_only_to_one_that_was_read(self):
        license, first = dict(self.LICENSE, source_url=self.RFP), "2027-03-15"
        stored = {"nofo_url": self.RFP, "requirements": [license], **self.due(first)}
        lists = {"requirements": [license], "requirements_checked": True, "milestones": [], "milestones_checked": True}
        other = {**lists, "requirements": [dict(self.MATCH, source_url=self.NEXT)]}
        web, moved = self.page(SOURCE, license, due=first), "https://example.org/moved.pdf"
        for label, sent, pages, gone, notice, complete in (
                ("the web page", {**lists, "nofo_url": SOURCE}, [web], (), self.RFP, False),
                ("the web page, and the notice was read", {**lists, "nofo_url": SOURCE}, [web, self.page(self.RFP, license)], (), SOURCE, True),
                ("the web page, and the notice opened without its text", {**lists, "nofo_url": SOURCE},
                 [web, self.page(self.RFP, "Thumbnails Document Outline")], (), self.RFP, False),
                ("a document that states its rule", {**lists, "nofo_url": self.NEXT}, [self.page(self.NEXT, license, due=first)], (), self.NEXT, True),
                ("one that does not", {**other, "nofo_url": self.NEXT}, [self.page(self.NEXT, self.MATCH, due=first)], (), self.RFP, False),
                ("one that states its rule and not another page's", {**lists, "nofo_url": self.NEXT, "also": self.MATCH},
                 [self.page(self.NEXT, license, due=first)], (), self.NEXT, False),
                ("one without the due date", {**lists, "nofo_url": self.NEXT}, [self.page(self.NEXT, license)], (), self.RFP, False),
                ("one that did not open", {**lists, "nofo_url": self.NEXT}, [web], (), self.RFP, False),
                ("the address it moved to", {**lists, "nofo_url": moved}, [self.page([self.RFP, moved], license, due=first)], (), moved, True),
                ("its link is dead", {**other, "nofo_url": self.NEXT}, [self.page(self.NEXT, self.MATCH, due=first)], (self.RFP,), self.NEXT, False),
                ("its link is dead, the web page", {**lists, "nofo_url": SOURCE}, [web], (self.RFP,), SOURCE, True),
                ("an address nobody asked for", {**lists, "nofo_url": "https://example.org/no"}, [web], (), self.RFP, False),
                # The next check, or the next verdict of this one, starts from the notice that stayed.
                ("two verdicts in one check", [{**lists, "nofo_url": SOURCE}, lists], [web], (), self.RFP, False)):
            with self.subTest(label):
                also = [sent.pop("also")] if "also" in sent else []
                row = self.checks({**stored, "requirements": [license, *also]}, (sent, pages), gone=gone)[-1]
                self.assertEqual((row["nofo_url"], row["requirements_checked"], row["milestones_checked"]), (notice, complete, complete))
                self.assertIn("state-license", self.ids(row))
        # A page with the date and no rule is no notice, also where no rule came from the notice on record.
        row = self.checks({**stored, "requirements": [self.LICENSE]}, ({**lists, "nofo_url": self.NEXT}, [web, self.page(self.NEXT, "Sign in.", due=first)]))[-1]
        self.assertEqual((row["nofo_url"], row["requirements_checked"]), (self.RFP, False))
        # The same address is no change, and a farm's address is still refused with the whole verdict.
        _, log = self.recheck({"nofo_url": self.RFP}, stored)
        self.assertFalse(any("nofo_url" in line for line in log), log)
        with self.assertRaisesRegex(AssertionError, "SEO-farm"):
            self.recheck({"nofo_url": "https://www.grantfinder.com/rfp"}, stored)
        # Where the web page was the notice, a document can take its place before it has opened.
        row = self.checks({**stored, "nofo_url": SOURCE}, ({**lists, "nofo_url": self.NEXT}, [web]))[-1]
        self.assertEqual((row["nofo_url"], row["requirements_checked"]), (self.NEXT, False))
        # Complete lists stay complete for their round when the notice moved, though its new page shows no date.
        whole = {**stored, "requirements_checked": True, "milestones": [], "milestones_checked": True}
        row = self.checks(whole, ({**lists, "nofo_url": moved}, [self.page([self.RFP, moved], license)]))[-1]
        self.assertEqual((row["nofo_url"], row["requirements_checked"], row["milestones_checked"]), (moved, True, True))

    def test_only_code_says_that_a_rule_waits(self):
        license = dict(self.LICENSE, source_url=self.RFP)
        stored = {"nofo_url": self.RFP, "requirements": [dict(license, unconfirmed="nofo_url")], "last_deadline": "2027-03-15", **self.due("2027-07-30")}
        pages, match = [self.page(self.RFP, license, due="2027-03-15"), self.page(self.TERMS, self.MATCH)], dict(self.MATCH, unconfirmed="nofo_url")
        for mine in (None, False, "", "other"):
            with self.subTest(mine):
                row, log = self.recheck({"requirements": [dict(license, unconfirmed=mine), match]}, stored, pages)
                self.assertEqual(self.waiting(row), {"state-license": "nofo_url", "match": None}, log)
        # The web page can still repeat last round's rules, so it settles a rule of the notice only with the due date.
        for due in (None, "2027-07-30"):
            sent = {"requirements": [dict(license, source_url=SOURCE)]}
            row = self.checks(stored, (sent, [self.page(SOURCE, license, due=due)]))[0]
            self.assertEqual(self.waiting(row), {"state-license": None if due else "nofo_url"})

    def test_a_rule_first_read_on_last_rounds_notice_waits_too(self):
        # That notice is still online and shows no date. Code knows it by the rules that wait for this round's.
        license, new = dict(self.LICENSE, source_url=self.RFP), "2027-07-30"
        web, old = self.page(SOURCE, "News.", due=new), self.page(self.RFP, license, self.HISTORY)
        for notice in (self.RFP, self.NEXT):
            row = self.checks({"nofo_url": self.RFP, "requirements": [license], **self.due("2027-03-15")},
                              ({**self.due(new), "nofo_url": notice}, [web]), ({"requirements": [license, self.HISTORY]}, [web, old]))[-1]
            waits = row["requirements"][1].get("unconfirmed")
            self.assertEqual((self.waiting(row)["state-license"], waits), ("nofo_url", "nofo_url" if notice == self.RFP else "other"))
        # Also when the round after that starts, and the notice on record is that of the round in between.
        stored = {"nofo_url": self.NEXT, "requirements": [dict(license, unconfirmed="nofo_url")], "last_deadline": "2026-11-30", **self.due("2027-03-15")}
        row = self.checks(stored, ({**self.due(new), "requirements": [license, self.HISTORY]}, [web, old]))[0]
        self.assertEqual(self.waiting(row), {"state-license": "nofo_url", "business-history": "other"})

    def test_last_rounds_notice_does_not_reword_a_rule_of_this_round(self):
        # Both rounds ask for a match. The check read last round's notice, which shows no date, and this round's did not open.
        license, mine = dict(self.LICENSE, source_url=self.RFP, unconfirmed="nofo_url"), dict(self.MATCH, source_url=self.NEXT)
        theirs = dict(self.MATCH, quote="A cash match of twenty percent is required of every applicant.", source_url=self.RFP)
        stored = {"nofo_url": self.NEXT, "requirements": [license, mine], "last_deadline": "2027-03-15", **self.due("2027-07-30")}
        old = self.page(self.RFP, self.LICENSE, theirs)
        for pages, words in (([old], mine), ([old, self.page(self.NEXT, "The next round.", theirs)], {**theirs, "source_url": self.NEXT})):
            sent = dict(theirs, source_url=self.NEXT) if len(pages) > 1 else theirs
            row = self.checks(stored, ({"requirements": [sent]}, [*pages, self.page(self.TERMS, "Terms.")]))[0]
            self.assertIn(words, row["requirements"])
            self.assertEqual(self.waiting(row), {"match": None, "state-license": "nofo_url"})
        # A notice that stays at one address is this round's as soon as it shows the due date. A step has a date of its own.
        stored = {**stored, "nofo_url": self.RFP, "requirements": [license, dict(self.MATCH, source_url=self.RFP)]}
        for due, words in (("2027-07-30", theirs), (None, dict(self.MATCH, source_url=self.RFP))):
            step = {**self.INTENT, "date": "2027-06-10", "quote": "The notice of intent is due June 10, 2027."}
            row = self.checks(stored, ({"requirements": [theirs], "milestones": [step]}, [self.page(self.RFP, self.LICENSE, theirs, step, due=due)]))[0]
            self.assertIn(words, row["requirements"])
            self.assertEqual((self.waiting(row), row["milestones"]), ({"match": None, "state-license": None if due else "nofo_url"}, [step]))

    def test_a_reworded_rule_is_not_listed_twice(self):
        # Last round's words wait under their id, this round's got a number. The check sends this round's under the first id.
        old = dict(self.MATCH, source_url=self.RFP, unconfirmed="nofo_url")
        words = {"quote": "A cash match of twenty percent is required of every applicant.", "source_url": self.NEXT}
        mine, sent = {"id": "match-2", "label": "Provide a cash match of 20%.", **words}, {"id": "match", "label": "Bring a 20% match.", **words}
        stored = {"nofo_url": self.NEXT, "requirements": [old, mine], "last_deadline": "2027-03-15", **self.due("2027-07-30")}
        # Or an earlier check gave this round's an id of its own, under the same label.
        for listed in (mine, {**sent, "id": "new-match"}):
            row = self.checks({**stored, "requirements": [old, listed]}, ({"requirements": [sent]}, [self.page(self.NEXT, sent, due="2027-07-30")]))[0]
            self.assertEqual(row["requirements"], [sent])
        # Without this round's notice the old words still wait, and each keeps its id.
        row = self.checks(stored, ({"requirements": [sent]}, [self.page(SOURCE, sent)]))[0]
        self.assertEqual(self.waiting(row), {"match-2": None, "match": "nofo_url"})
        # Other words under a number are another rule: it stays when the check sends only the first one.
        ten, again = dict(self.MATCH, source_url=self.NEXT), dict(self.MATCH, source_url=self.NEXT, label="Bring a ten percent match.")
        row = self.checks({**stored, "requirements": [ten, mine]}, ({"requirements": [again]}, [self.page(self.NEXT, ten, mine, due="2027-07-30")]))[0]
        self.assertEqual(row["requirements"], [again, mine])
        # Two rules from one sentence both stay, and so do two steps with a day each.
        row = self.checks({**stored, "requirements": [{**mine, "id": "match-in-cash"}]}, ({"requirements": [sent]}, [self.page(self.NEXT, sent, due="2027-07-30")]))[0]
        self.assertEqual(sorted(self.ids(row)), ["match", "match-in-cash"])
        first, second = {**sent, "id": "part-1", "label": "Bring a match."}, {**sent, "id": "part-2", "label": "Bring cash."}
        steps = [{**self.INTENT, "id": f"notice{n}", "label": f"Notice{n}.", "date": f"2027-06-{day}", "quote": "Notices are due June 10, 2027 and June 20, 2027."}
                 for n, day in (("", 10), ("-2", 20))]
        row = self.checks({**stored, "requirements": [first], "milestones": steps[1:]},
                          ({"requirements": [second], "milestones": steps[:1]}, [self.page(self.NEXT, sent, *steps, due="2027-07-30")]))[0]
        self.assertEqual((sorted(self.ids(row)), sorted(i["date"] for i in row["milestones"])), (["part-1", "part-2"], ["2027-06-10", "2027-06-20"]))

    def test_a_check_that_sends_no_list_leaves_the_recorded_one(self):
        # Rules and counties recorded by hand from a document, on a row without an applicant quote.
        stored = {"requirements": [self.HISTORY], "requirements_checked": True, "service_areas": ["PA:bucks-county"],
                  "service_area_quote": "located in Bucks County", "details_checked_on": "2026-12-10", "eligibility": "Any."}
        row, _ = self.recheck({}, stored)
        self.assertEqual((row["requirements"], row["service_areas"]), ([self.HISTORY], ["PA:bucks-county"]))
        self.assertNotIn("requirements_checked", row)
        # The same address over https is no change; another round keeps the rules without the mark until its notice is read.
        whole = {**stored, **applicant_details(), **status_details(), "source_url": SOURCE.replace("https", "http")}
        row, _ = self.recheck({"source_url": SOURCE}, whole)
        self.assertIs(row["requirements_checked"], True)
        page = ai_pass.Page(MARKDOWN_PAGE + " The next round is due July 30, 2027.", [SOURCE])
        dated = {**whole, "deadline": "2027-03-15", "evidence": {"deadline_quote": DEADLINE_QUOTE}}
        for patch in ({"deadline": None}, {"eligibility": "Nonprofits.", "deadline": None}, {
                "deadline": "2027-07-30", "evidence": {"deadline_quote": "The next round is due July 30, 2027."}}):
            for sent in ({}, {"requirements": None}, {"requirements": "text"}):
                with self.subTest(patch, sent=sent):
                    row, log = self.recheck({**patch, **sent}, dated, [page])
                    self.assertEqual(row["requirements"], [dict(self.HISTORY, unconfirmed="other")], log)
                    self.assertNotIn("details_checked_on", row)
                    self.assertFalse(row.get("requirements_checked"))
                    self.assertTrue(any("no page of this round has settled it" in line for line in log), log)
        for label, patch, before in (("a reworded eligibility", {"eligibility": "Nonprofits."}, {}),
                                     ("a first notice", {"nofo_url": SOURCE}, {})):
            with self.subTest(label):
                row, _ = self.recheck(patch, {**stored, **applicant_details(), **before})
                self.assertEqual(row["requirements"], [self.HISTORY])
                for gone in ("requirements_checked", "details_checked_on", "applicant_types"):
                    self.assertNotIn(gone, row)

    def test_a_grant_added_in_this_conversation_keeps_its_rules_too(self):
        rfp = ai_pass.Page(f"{self.LICENSE['quote']} {self.HISTORY['quote']}", [self.RFP])
        first = tracked_row(nofo_url=self.RFP, requirements=[self.LICENSE, self.HISTORY], requirements_checked=True)
        second = {"grant_id": "example", "requirements": [self.LICENSE], "requirements_checked": True}
        for decision, sent in (("update", second), ("add", {**tracked_row(nofo_url=self.RFP), **second})):
            with self.subTest(decision):
                src, log = {"rows": []}, []
                ai_pass.apply_verdicts(src, copy.deepcopy([verdict("add", first), verdict(decision, sent)]), {SOURCE, self.RFP},
                                       {SOURCE}, [self.OPENED, rfp], TODAY, log)
                self.assertEqual(self.ids(src["rows"][0]), ["state-license", "business-history"], log)

    def test_a_recorded_list_that_is_no_list_does_not_stop_the_check(self):
        for broken in (5, "text", {"id": "x"}, ["text", 5]):
            row, log = self.recheck({"nofo_url": self.NEXT, "requirements": [self.LICENSE]}, {"nofo_url": self.RFP, "requirements": broken},
                                    [self.page(self.NEXT, self.LICENSE)], asked=(SOURCE, self.NEXT))
            self.assertEqual(self.ids(row), ["state-license"], log)

    def test_a_new_round_puts_no_list_on_a_grant_without_one(self):
        row, _ = self.recheck(self.due("2027-07-30"), {"nofo_url": self.RFP, **self.due("2027-03-15")}, [self.page(SOURCE, due="2027-07-30")])
        self.assertFalse({"requirements", "milestones"} & set(row))

    def test_a_removed_list_is_logged(self):
        stored = {"milestones": [self.INTENT], **self.due("2027-03-15")}
        row, log = self.recheck({"deadline": None}, stored)
        self.assertEqual(row["milestones"], [])
        self.assertTrue(any("'intent' not carried over, this is another round" in line for line in log), log)
        # Steps typed by hand were never seen on a page, so they go with the address they were typed for.
        typed = [{"id": "typed", "label": "Typed.", "date": "2027-01-10"}]
        row, log = self.recheck({"nofo_url": SOURCE}, {**stored, "milestones": typed})
        self.assertNotIn("milestones", row)
        self.assertTrue(any("milestones removed" in line for line in log), log)

    def test_a_list_is_complete_only_when_the_notice_was_read(self):
        license, first = dict(self.LICENSE, source_url=self.RFP), "2027-03-15"
        lists = {"requirements": [license], "requirements_checked": True, "milestones": [], "milestones_checked": True}
        notice, dated = self.page(self.RFP, "The full notice.", license), self.page(self.RFP, license, due=first)
        due, whole = self.due(first), {"requirements_checked": True, "milestones": [], "milestones_checked": True}
        who = {"applicant_types": ["nonprofit"], "applicant_types_quote": APPLICANT_QUOTE}
        none = {**lists, **who, "requirements": []}
        for label, stored, sent, pages, complete in (
                ("it did not open", {"nofo_url": self.RFP}, lists, [self.OPENED], False),
                ("it opened without its text", {"nofo_url": self.RFP}, lists, [self.OPENED, self.page(self.RFP, "Zoom Out Zoom In")], False),
                ("it opened and is quoted", {"nofo_url": self.RFP}, lists, [self.OPENED, notice], True),
                ("it shows the due date", {"nofo_url": self.RFP, **due}, lists, [dated], True),
                ("it does not show the due date", {"nofo_url": self.RFP, **due}, lists, [self.OPENED, notice], False),
                ("complete before in this round, it does not either", {"nofo_url": self.RFP, **due, **whole}, lists, [self.OPENED, notice], True),
                ("complete before, but it did not open", {"nofo_url": self.RFP, **due, **whole}, lists, [self.OPENED], False),
                ("only its deadline and status are on it", {"nofo_url": self.RFP, **due}, {**lists, **status_details()},
                 [self.OPENED, self.page(self.RFP, "Log in to see this RFP.", DEADLINE_QUOTE, STATUS_QUOTE)], False),
                ("a page before the log-in says who may apply", {"nofo_url": self.RFP, **due}, {**lists, **who},
                 [self.OPENED, self.page(self.RFP, "Log in to see this RFP.", DEADLINE_QUOTE, APPLICANT_QUOTE)], False),
                ("a notice with no rules says who may apply", {"nofo_url": self.RFP}, none, [self.page(self.RFP, APPLICANT_QUOTE)], True),
                ("no rules, and only its deadline and status are on it", {"nofo_url": self.RFP, **due},
                 {**none, **status_details(), "applicant_types_quote": None}, [self.OPENED, self.page(self.RFP, DEADLINE_QUOTE, STATUS_QUOTE)], False),
                ("a recorded rule is on no page", {"nofo_url": self.RFP, "requirements": [self.HISTORY]}, lists, [notice], False),
                ("it is on another page", {"nofo_url": self.RFP, "requirements": [self.MATCH]}, lists,
                 [notice, self.page(self.TERMS, self.MATCH)], True),
                ("it is on no page, complete before", {"nofo_url": self.RFP, **whole, "requirements": [self.HISTORY]}, lists, [notice], True),
                ("the same, and the check sent it back", {"nofo_url": self.RFP, **whole, "requirements": [license, self.MATCH]},
                 {**lists, "requirements": [license, self.MATCH]}, [notice], True),
                ("only the recorded rule is on it", {"nofo_url": self.RFP, "requirements": [self.HISTORY]}, {**lists, "requirements": []},
                 [self.page(self.RFP, self.HISTORY)], True),
                ("the same address over http", {"nofo_url": "http://www.example.org/grant/#apply"}, lists, [self.OPENED], True),
                ("the same address, encoded", {"nofo_url": "https://example.org/the%20rfp.pdf"}, lists,
                 [self.page("https://example.org/the rfp.pdf", license)], True),
                ("the notice this check found", {}, {**lists, "nofo_url": SOURCE}, [self.OPENED], True),
                ("an amended notice that is a sign-in page", {"nofo_url": self.RFP}, {**lists, "nofo_url": self.NEXT},
                 [self.OPENED, notice, self.page(self.NEXT, "Sign in to continue.")], False),
                ("no notice recorded", {}, lists, [self.OPENED], False)):
            for decision in ("update", "add", "watch"):
                with self.subTest(label, decision=decision):
                    sent_due = {"deadline": stored["deadline"], "evidence": stored["evidence"]} if "deadline" in stored else {}
                    row, log = self.recheck({**sent_due, **sent}, stored, pages, asked=(SOURCE, self.RFP, self.NEXT), decision=decision)
                    self.assertEqual(row["requirements_checked"], complete, log)
                    if complete or "who may apply" not in label:   # that one is about the rules alone
                        self.assertEqual(row["milestones_checked"], complete, log)
                    self.assertEqual(any("requirements_checked false" in line for line in log), not complete, log)
        # A rule that is on no page and not on record either: what else is missing is not known.
        for label, recorded, sent in (("a new rule", [], self.MATCH), ("new words", [self.MATCH], dict(self.MATCH, quote="A cash match of one half is required.")),
                                      ("another rule of its sentence", [self.MATCH], dict(self.MATCH, id="cash", label="Show the cash."))):
            with self.subTest(label):
                row, log = self.recheck({**lists, "requirements": [license, sent]},
                                        {"nofo_url": self.RFP, **whole, "requirements": [license, *recorded]}, [notice])
                self.assertEqual((row["requirements"], row["requirements_checked"]), ([license, *recorded], False), log)
        # A new grant is held to the same rule.
        for nofo, complete in ((SOURCE, True), (self.RFP, False), (None, False)):
            with self.subTest(new_grant=nofo):
                src = {"rows": []}
                ai_pass.apply_verdicts(src, [verdict("add", tracked_row(nofo_url=nofo, **lists, **due))], {SOURCE, self.RFP},
                                       {SOURCE}, [self.OPENED], TODAY, [])
                self.assertIs(src["rows"][0]["requirements_checked"], complete)

    def test_a_dated_step_does_not_show_that_the_rules_were_read(self):
        # A portal can show its dates before one signs in.
        portal = self.page(self.RFP, "Log in to see this RFP.", self.INTENT)
        lists = {"requirements": [self.LICENSE], "requirements_checked": True, "milestones": [self.INTENT],
                 "milestones_checked": True}
        for label, sent in (("sent", lists), ("recorded", {**lists, "milestones": []})):
            with self.subTest(label):
                row, log = self.recheck(sent, {"nofo_url": self.RFP, "milestones": [self.INTENT]}, [self.OPENED, portal])
                self.assertEqual((row["requirements_checked"], row["milestones_checked"]), (False, True), log)

    def test_who_may_apply_shows_that_a_notice_without_rules_was_read(self):
        words = "Applicants must be licensed nonprofits in Pennsylvania."
        for recorded in ({"applicant_types_quote": words}, {"service_area_quote": words},
                         {"evidence": {"eligibility_quote": words}}):
            with self.subTest(recorded):
                row, log = self.recheck({"requirements": [], "requirements_checked": True}, {"nofo_url": self.RFP, **recorded},
                                        [self.OPENED, self.page(self.RFP, words)])
                self.assertIs(row["requirements_checked"], True, log)

    def test_new_words_replace_a_rule_only_when_its_page_was_read(self):
        # The same id with another sentence: a rewording, or another rule under an old id.
        other = {"id": "business-history", "label": "Be an established organization.", "source_url": SOURCE,
                 "quote": "Proposals from established organizations are welcome in this program."}
        web, reworded = self.page(SOURCE, other), dict(other, quote="Applicants need one year of verifiable history.", source_url=self.RFP)
        stored = {"nofo_url": self.RFP, "requirements": [self.HISTORY]}
        for label, sent, pages, ids in (
                ("neither its page nor the notice opened", other, [web], ["business-history-2", "business-history"]),
                ("its page opened without its text", other, [web, self.page(self.RFP, "Zoom Out")], ["business-history-2", "business-history"]),
                ("its page was read", reworded, [self.page(self.RFP, reworded)], ["business-history"]),
                ("its page was read and still states it", reworded, [self.page(self.RFP, reworded, self.HISTORY)],
                 ["business-history-2", "business-history"]),
                ("another page still states it", reworded, [self.page(self.RFP, reworded), self.page(self.TERMS, self.HISTORY)],
                 ["business-history-2", "business-history"]),
                ("the same sentence on another page", dict(self.HISTORY, label="One year.", source_url=SOURCE), [self.page(SOURCE, self.HISTORY)],
                 ["business-history"]),
                ("a part of it on another page", dict(self.HISTORY, label="One year.", quote="12 months of verifiable business history is required",
                                                      source_url=SOURCE), [self.page(SOURCE, self.HISTORY)], ["business-history"])):
            with self.subTest(label):
                row, log = self.recheck({"requirements": [sent]}, stored, pages)
                self.assertEqual(self.ids(row), ids, log)
                self.assertEqual(row["requirements"][0]["label"], sent["label"])
        # So does its own page, when the notice did not open.
        amended = dict(reworded, source_url=self.TERMS)
        row, log = self.recheck({"requirements": [amended]}, {"nofo_url": self.RFP, "requirements": [dict(self.HISTORY, source_url=self.TERMS)]},
                                [self.page(self.TERMS, amended)], asked=(SOURCE, self.RFP, self.TERMS))
        self.assertEqual(self.ids(row), ["business-history"], log)
        # So does the notice, for a rule from another page.
        row, log = self.recheck({"requirements": [reworded]}, {"nofo_url": self.RFP, "requirements": [dict(self.HISTORY, source_url=self.TERMS)]},
                                [self.page(self.RFP, reworded)])
        self.assertEqual(self.ids(row), ["business-history"], log)

    def test_a_step_stays_unless_it_may_have_moved(self):
        stored = {**self.due("2027-03-15"), "milestones": [self.INTENT], "nofo_url": SOURCE, "requirements": [self.LICENSE]}
        page = ai_pass.Page(MARKDOWN_PAGE + " Applications are now due March 29, 2027. No notice of intent is needed.", [SOURCE])
        loi = list_details()["milestones"][0]
        both = "Send a notice of intent by January 10, 2027 and join the bidder conference on January 5, 2027."
        shared = {**stored, "milestones": [dict(self.INTENT, quote=both)]}
        meeting = dict(self.INTENT, id="meeting", label="Bidder conference", kind="conference", date="2027-01-05",
                       required=False, quote=both, source_url=SOURCE)
        page = ai_pass.Page(f"{page} {both}", [SOURCE])
        dropped = {"id": "intent", "removed": True, "quote": "No notice of intent is needed."}
        passed = {**stored, "milestones": [dict(self.INTENT, date="2026-12-21")]}
        optional = {**stored, "milestones": [dict(self.INTENT, date="2026-12-21", required=False)]}
        whole, extended = {"requirements_checked": True, "milestones_checked": True}, self.due("2027-03-29")
        rfp = self.page(self.RFP, self.INTENT, self.DUE["2027-03-15"], due="2027-03-29")
        later = dict(self.INTENT, date="2027-01-20", quote="The notice of intent is now due January 20, 2027.", source_url=self.TERMS)
        ahead = {**stored, "milestones": [dict(self.INTENT, required=False)]}
        for label, patch, before, pages, ids, complete in (
                ("no step listed", {"milestones": []}, stored, [page], ["intent"], False),
                ("no step listed, complete before", {"milestones": []}, {**stored, **whole}, [page], ["intent"], True),
                ("no step listed, its page states it", {"milestones": []}, stored, [page, rfp], ["intent"], True),
                ("another step listed", {"milestones": [loi]}, stored, [page], ["loi"], False),
                ("another step listed, its page states it", {"milestones": [loi]}, stored, [page, rfp], ["loi", "intent"], True),
                ("another step listed, its page states it without the due date", {"milestones": [loi]}, stored,
                 [page, self.page(self.RFP, self.INTENT)], ["loi"], False),
                ("sent again, its page did not open", {"milestones": [loi, self.INTENT]}, stored, [page], ["loi", "intent"], False),
                ("sent again with another date", {"milestones": [loi, dict(self.INTENT, date="2027-01-20")]}, stored, [page, rfp],
                 ["loi"], False),
                ("sent again with another date and new words", {"milestones": [later]}, stored, [page, self.page(self.TERMS, later)], ["intent"], True),
                ("dropped, with words that show it", {"milestones": [loi, dropped]}, stored, [page], ["loi"], True),
                ("dropped, without them", {"milestones": [loi, dict(dropped, quote="The notice was cancelled.")]}, stored, [page],
                 ["loi", "intent"], False),
                ("sent again in other words, neither its page nor the notice opened",
                 {"milestones": [dict(self.INTENT, label="Letter.", quote=both, source_url=SOURCE)]}, {**stored, "nofo_url": self.RFP}, [self.page(SOURCE, both)],
                 ["intent"], False),
                ("another step on its day, not found", {"milestones": [loi, dict(self.INTENT, id="new", label="New.")]}, stored, [page],
                 ["loi"], False),
                ("another step of the same sentence", {"milestones": [meeting]}, shared, [page], ["meeting", "intent"], True),
                ("the same step under a new id", {"milestones": [dict(self.INTENT, id="new", label="New.", quote=both)]}, shared, [page],
                 ["new"], True),
                ("one of two steps of a sentence and a day under a new id", {"milestones": [dict(self.INTENT, id="new", label="New.", quote=both)]},
                 {**shared, "milestones": [*shared["milestones"], dict(self.INTENT, id="form", label="Budget form", quote=both)]}, [page],
                 ["new", "intent", "form"], True),
                ("an item that is not a step", {"milestones": [loi, "text"]}, stored, [page], ["loi"], False),
                ("not a list", {"milestones": 5}, stored, [page], ["intent"], False),
                ("its day has passed", {"milestones": []}, {**passed, **whole}, [page], ["intent"], True),
                ("its day has passed, another step listed", {"milestones": [loi]}, passed, [page], ["loi"], False),
                ("optional and passed, another step listed", {"milestones": [loi]}, optional, [page], ["loi"], True),
                ("optional and still ahead, another step listed", {"milestones": [loi]}, ahead, [page], ["loi"], False),
                ("the deadline moved", {"milestones": [], **extended}, stored, [page], [], False),
                ("the deadline moved, its page states both", {"milestones": [], **extended}, stored, [page, rfp], ["intent"], True),
                ("the round closed", {"milestones": [], "deadline": None}, stored, [page, rfp], [], False)):
            with self.subTest(label):
                row, log = self.recheck({**patch, "milestones_checked": True}, before, pages)
                self.assertEqual((self.ids(row, "milestones"), row["milestones_checked"]), (ids, complete), log)
                if not complete and "intent" not in ids:
                    self.assertTrue(any("'intent' not carried over" in line for line in log), log)
        # The same without a list: the steps stand while the deadline does, also at another address.
        for label, patch, pages, ids in (("nothing changed", {}, [page], ["intent"]),
                                         ("the notice moved", {"nofo_url": self.NEXT}, [page], ["intent"]),
                                         ("the deadline moved", extended, [page], []),
                                         ("the deadline moved, its page states both", extended, [page, rfp], ["intent"]),
                                         ("the round closed", {"deadline": None}, [page], [])):
            with self.subTest(label, sent="no list"):
                row, log = self.recheck(patch, {**stored, **whole, **status_details()}, pages, asked=(SOURCE, self.RFP, self.NEXT))
                self.assertEqual(self.ids(row, "milestones"), ids, log)
                self.assertEqual(row.get("milestones_checked"), True if not patch else None, log)

    def test_another_round_takes_only_its_own_steps(self):
        # The step of last round has passed, or will before this round's notice says so: it would close an open grant.
        new = "2027-07-30"
        stored = {**self.due("2027-03-15"), "nofo_url": self.RFP, "requirements": [dict(self.LICENSE, source_url=self.RFP)],
                  "milestones": [self.INTENT]}
        letter = {"id": "intent", "kind": "letter-of-intent", "label": "Notice of intent", "required": True, "date": "2027-05-10",
                  "quote": "The notice of intent is due May 10, 2027.", "source_url": self.RFP}
        license = stored["requirements"][0]
        old, own = self.page(self.RFP, license, self.INTENT, letter, due="2027-03-15"), self.page(self.RFP, license, self.INTENT, letter, due=new)
        web, words = self.page(SOURCE, "News.", due=new), "Last round, a notice of intent was due January 10, 2027."
        copies = dict(self.INTENT, date="2027-03-15", quote="Paper copies are due March 15, 2027.")
        for label, steps, pages, dates, complete in (
                ("last round's sent back", [self.INTENT], [own], [], False),
                ("in other words", [dict(self.INTENT, quote=words)], [own, self.page(SOURCE, words, due=new)], [], False),
                ("under another id", [dict(self.INTENT, id="new")], [own], [], False),
                ("its own", [letter], [own], ["2027-05-10"], True),
                ("both", [self.INTENT, letter], [own], ["2027-05-10"], False),
                ("one from last round's notice", [letter], [web, old], [], False),
                ("one from a notice without a due date", [letter], [web, self.page(self.RFP, license, letter)], ["2027-05-10"], False),
                ("one of the day last round was due", [copies], [self.page(self.RFP, license, copies, due=new)], [], False),
                ("none", [], [own], [], True)):
            with self.subTest(label):
                row, log = self.recheck({**self.due(new), "requirements": [license], "requirements_checked": True,
                                         "milestones": steps, "milestones_checked": True}, stored, pages)
                self.assertEqual(([m["date"] for m in row["milestones"]], row["milestones_checked"]), (dates, complete), log)
        # One that was recorded before the new due date was: it stays only if a page showing that date states it.
        for sent in ([letter], []):
            for page, dates in ((own, ["2027-05-10"]), (self.page(self.RFP, license, due=new), [])):
                row, log = self.recheck({**self.due(new), "milestones": sent, "milestones_checked": True}, {**stored, "milestones": [letter]}, [web, page])
                self.assertEqual([m["date"] for m in row["milestones"]], dates, log)
        # The round closed, and a page without a date still states its step.
        row, log = self.recheck({"deadline": None, "milestones": [self.INTENT]}, stored, [self.page(self.RFP, license, self.INTENT)])
        self.assertEqual((row["milestones"], row["milestones_checked"]), ([], False), log)

    def test_last_rounds_step_does_not_take_the_place_of_this_rounds(self):
        # Both have the same id, and last round's notice is still online.
        first, new = "2027-03-15", "2027-07-30"
        letter = dict(self.INTENT, date="2027-05-10", quote="The notice of intent is due May 10, 2027.", source_url=self.NEXT)
        stored = {**self.due(new), "last_deadline": first, "nofo_url": self.NEXT, "requirements": [], "milestones": [letter]}
        web = self.page(SOURCE, "News.", due=new)
        # That notice can lack a date or show the one before an extension: a day before the last round ended tells too.
        for due in (first, None, "2027-03-29"):
            for sent in (self.INTENT, dict(self.INTENT, id="letter")):
                with self.subTest(due=due, id=sent["id"]):
                    row, log = self.recheck({"milestones": [sent], "milestones_checked": True}, stored, [web, self.page(self.RFP, self.INTENT, due=due)])
                    self.assertEqual((row["milestones"], row["milestones_checked"]), ([letter], False), log)
        # One that was recorded for this round goes too.
        row, log = self.recheck({"milestones": []}, {**stored, "milestones": [dict(self.INTENT, id="old"), letter]}, [web])
        self.assertEqual(row["milestones"], [letter], log)
        # Not one of a round whose due date was corrected to an earlier day.
        row, log = self.recheck({**self.due(first), "milestones": [self.INTENT]}, {**self.due(new), "nofo_url": self.RFP}, [self.page(self.RFP, self.INTENT, due=first)])
        self.assertEqual(row["milestones"], [self.INTENT], log)

    def test_a_first_due_date_leaves_the_steps_of_its_notice(self):
        stored = {"nofo_url": self.RFP, "requirements": [self.HISTORY], "milestones": [self.INTENT]}
        for sent in ([self.INTENT], []):
            row, log = self.recheck({**self.due("2027-03-15"), "requirements": [self.HISTORY], "requirements_checked": True,
                                     "milestones": sent, "milestones_checked": True}, stored,
                                    [self.page(self.RFP, self.HISTORY, self.INTENT, due="2027-03-15")])
            self.assertEqual((self.ids(row, "milestones"), row["milestones_checked"]), (["intent"], True), log)

    def test_a_notice_sent_under_the_address_it_moved_to_is_recorded(self):
        moved = "https://example.org/moved/rfp.pdf"
        notice = ai_pass.Page("The full notice. " + self.LICENSE["quote"], [self.RFP, moved])
        for sent, stored in ((moved, moved), ("http://www.example.org/rfp.pdf", self.RFP)):
            with self.subTest(sent):
                row, log = self.recheck({"nofo_url": sent, "requirements": [self.LICENSE], "requirements_checked": True},
                                        {}, [self.OPENED, notice])
                self.assertEqual((row.get("nofo_url"), row["requirements_checked"]), (stored, True), log)
        row, log = self.recheck({"nofo_url": "https://example.org/other.pdf"}, {}, [self.OPENED, notice])
        self.assertIsNone(row.get("nofo_url"), log)
        # The grant's own page can be named without opening it again.
        row, log = self.recheck({"nofo_url": SOURCE}, {}, [notice], asked=(self.RFP,))
        self.assertEqual(row.get("nofo_url"), SOURCE, log)

    def test_an_item_is_filed_under_a_page_that_opened(self):
        rfp = ai_pass.Page(self.HISTORY["quote"], ["https://www.grantfinder.com/rfp", self.RFP])   # never a farm's address
        both = self.page(SOURCE, self.LICENSE, self.HISTORY)
        row, _ = self.recheck({"requirements": [self.HISTORY]}, {}, [both, rfp])
        self.assertEqual(row["requirements"][0]["source_url"], self.RFP)   # the one cited, of two pages that state it
        for label, sent, filed in (("the same address over http", "http://www.example.org/rfp.pdf", self.RFP),
                                   ("a page that was not opened", "https://example.org/unopened", self.RFP),
                                   ("a page that does not state it", SOURCE, self.RFP),
                                   ("no address", None, self.RFP)):
            with self.subTest(label):
                row, _ = self.recheck({"requirements": [dict(self.HISTORY, source_url=sent)]}, {}, [self.OPENED, rfp])
                self.assertEqual(row["requirements"][0]["source_url"], filed)

    def test_a_steps_time_label_must_be_in_its_quote(self):
        step = dict(self.INTENT, quote="The notice of intent is due January 10, 2027 by 5 p.m. CST.",
                    due_at="2027-01-10T17:00:00-06:00")
        page = ai_pass.Page(step["quote"], [SOURCE])
        for label, stays in (("5 p.m. CST", True), ("noon", False), (["5 p.m. CST"], False)):
            with self.subTest(label=label):
                row, _ = self.recheck({"milestones": [dict(step, time_label=label)]}, {}, [page])
                self.assertEqual(row["milestones"][0].get("time_label"), label if stays else None)

    def test_an_address_ends_where_its_fragment_begins(self):
        self.assertEqual(ai_pass.address("https://example.org/rfp.pdf#page=2"), "example.org/rfp.pdf")
        self.assertNotEqual(ai_pass.address("https://example.org/rfp%231.pdf"), ai_pass.address("https://example.org/rfp%232.pdf"))

    def test_converse_knows_which_pages_opened(self):
        moved, refused = "https://example.org/moved", "https://example.org/refused"
        source = {"type": "text", "media_type": "text/plain", "data": "The page."}
        pages = [block("server_tool_use", id="s1", name="web_fetch", input={"url": SOURCE}),
                 block("web_fetch_tool_result", tool_use_id="s1", content={
                     "type": "web_fetch_result", "url": moved, "content": {"type": "document", "source": source}}),
                 block("server_tool_use", id="s2", name="web_fetch", input={"url": refused}),
                 block("web_fetch_tool_result", tool_use_id="s2", content={
                     "type": "web_fetch_tool_result_error", "error_code": "url_not_accessible"})]
        _, fetched, texts = ai_pass.converse(FakeClient([("end_turn", pages)]), ai_pass.Budget(1), "task")
        self.assertEqual((fetched, texts), ({SOURCE, refused}, ["The page."]))
        opened = ai_pass.Reading({}, None, texts)
        self.assertTrue(opened.at(SOURCE) and opened.at(moved))
        self.assertEqual(opened.at(refused), [])

    def test_a_long_pdf_is_searched_past_its_40th_page(self):
        reader = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda n=n: f"Page {n} text.") for n in range(1, 91)])
        source = {"type": "base64", "media_type": "application/pdf", "data": ""}
        with mock.patch.dict(sys.modules, {"pypdf": SimpleNamespace(PdfReader=lambda file: reader)}):   # GitHub's test job has no pypdf
            text, = ai_pass.page_texts({"content": {"type": "web_fetch_result", "url": self.RFP, "content": {"source": source}}})
        self.assertIn("Page 77 text.", text)

    def test_the_brief_asks_for_what_the_code_needs(self):
        rules = " ".join(ai_pass.PROMPT.split("- requirements: ", 1)[1].split("- milestones: ", 1)[0].split())
        steps = " ".join(ai_pass.PROMPT.split("- milestones: ", 1)[1].split("- application_status: ", 1)[0].split())
        self.assertIn("each condition you name in `eligibility`", rules)
        self.assertIn("same id", rules)
        self.assertIn("removed: true", rules)
        self.assertIn("quoting only the funder's sentence that drops it (\"deleted\", \"waived\", \"no longer required\")", rules)
        self.assertIn("One marked unconfirmed is from an earlier round: send it only if a page of this round still states it", rules)
        self.assertIn("Leave the nofo_url on the row as it is when that notice does not open, unless its link is dead", rules)
        self.assertIn("Open the page of every rule on the row (its source_url) too", rules)
        self.assertIn("shows this round's due date, if the round has one", rules)
        self.assertIn("requirements_checked: true only when you opened the notice or RFP itself, quoted it", rules)
        self.assertIn("nofo_url", rules)
        self.assertIn("If your wording replaces one under a new id, also send the old id as removed", rules)
        self.assertIn("Send back every step of this round on the row, also one whose day has passed", steps)
        self.assertIn("When the deadline replaces that of an earlier round, the steps on the row are last round's: send only the new round's own", steps)
        self.assertIn("same id", steps)
        self.assertIn("time_label", steps)


class RecheckOrderTests(unittest.TestCase):
    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()
        self.row = tracked_row()

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def ids(self, rows):
        return [r["grant_id"] for r in rows]

    def test_order_is_unverified_details_then_fresh_flags_then_open_provider_then_oldest(self):
        rows = [
            tracked_row(grant_id="old-direct", path="Direct", last_verified="2026-08-04", next_check="2026-08-11"),
            tracked_row(grant_id="checked-direct", path="Direct", **applicant_details(), **status_details(),
                        details_checked_on="2026-11-20", last_verified="2026-11-20", next_check="2026-12-11"),
            tracked_row(grant_id="newer-direct", path="Direct", last_verified="2026-11-01", next_check="2026-11-08"),
            tracked_row(grant_id="open-by-deadline", path="Line-item", deadline="2027-03-01",
                        last_verified="2026-12-10", next_check="2026-12-17"),
            tracked_row(grant_id="open-by-status", path="Sub", **status_details(), last_verified="2026-12-01",
                        next_check="2026-12-08"),
            tracked_row(grant_id="flag-fresh", path="Direct", last_verified="2026-12-10", next_check="2026-12-17"),
            tracked_row(grant_id="hand-typed", path="Line-item", applicant_types=["nonprofit"],
                        last_verified="2026-12-20", next_check="2026-12-23"),
            tracked_row(grant_id="quoted-applicant-bare-steps", path="Direct", **applicant_details(),
                        milestones=[{"label": "Letter of intent", "date": "2027-02-01"}],
                        last_verified="2026-12-21", next_check="2026-12-23"),
        ]
        flags = {"flag-fresh": {"date": "2026-12-15", "added_dates": ["march 1, 2027"], "url": SOURCE}}
        order = ai_pass.recheck_order(rows, flags, RECHECK_DAY, 10)
        # In tier 2 the row with a deadline comes before the older row without one.
        self.assertEqual([(ai_pass.recheck_tier(r, RECHECK_DAY, flags), r["grant_id"]) for r in order], [
            (0, "hand-typed"), (0, "quoted-applicant-bare-steps"), (1, "flag-fresh"), (2, "open-by-deadline"),
            (2, "open-by-status"), (3, "old-direct"), (3, "newer-direct"), (3, "checked-direct")])

    def test_details_a_check_verified_by_their_own_quotes_do_not_put_a_row_in_tier_0(self):
        checked = checked_row()
        cases = (("steps with their quotes", {"milestones": checked["milestones"], "milestones_checked": True}),
                 ("a time of day by the deadline quote", {"deadline_time_label": "5:00 PM ET",
                                                          "deadline_at": "2027-03-15T17:00:00-04:00"}),
                 ("requirements with their quotes", {"requirements": checked["requirements"],
                                                     "requirements_checked": True}),
                 ("service areas by their quote", {k: checked[k] for k in ("service_areas", "service_area_label",
                                                                           "service_area_quote")}))
        next_week = TODAY + ai_pass.timedelta(days=ai_pass.RECHECK_DAYS)
        for label, sent in cases:
            with self.subTest(label):
                # A successful check that verifies these details but neither group quote.
                src = {"rows": [tracked_row(path="Direct", deadline="2027-03-15", nofo_url=SOURCE,
                                            evidence={"deadline_quote": DEADLINE_QUOTE})]}
                log = []
                result = ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example", **sent})], set(),
                                                {SOURCE}, [ai_pass.Page(MARKDOWN_PAGE, [SOURCE])], TODAY, log)
                self.assertEqual(result["updated"], ["example"], log)
                row = src["rows"][0]
                self.assertEqual({k: row.get(k) for k in sent}, sent)
                self.assertNotIn("status_quote", row)
                self.assertNotIn("applicant_types_quote", row)
                self.assertNotIn("recheck_tried", row)
                # Next week it is due again, in its normal tier, behind a fresh page-change flag.
                self.assertIs(ai_pass.is_due(row, next_week, {}), True)
                self.assertEqual(ai_pass.recheck_tier(row, next_week, {}), 3)
                flagged = tracked_row(grant_id="flagged", path="Direct", last_verified="2026-12-24",
                                      next_check="2026-12-31")
                flags = {"flagged": {"date": "2026-12-26", "added_dates": ["march 1, 2027"], "url": SOURCE}}
                self.assertEqual(self.ids(ai_pass.recheck_order([row, flagged], flags, next_week, 10)),
                                 ["flagged", "example"])

    def test_hand_typed_details_get_the_head_start_once(self):
        hand_typed = (("applicant types", {"applicant_types": ["nonprofit"]}),
                      ("the retired incomplete mark", {"applicant_types_incomplete": True}),
                      ("a status", {"application_status": "open"}),
                      ("steps without quotes", {"milestones": [{"label": "Letter of intent", "date": "2027-02-01"}]}),
                      ("requirements without quotes", {"requirements": [{"label": "Hold a license."}]}),
                      ("service areas without their quote", {"service_areas": ["PA"]}),
                      ("a service-area label without its quote", {"service_area_label": "Pennsylvania"}),
                      ("a time of day without a deadline quote", {"deadline": "2027-03-15",
                                                                 "deadline_at": "2027-03-15T17:00:00-04:00"}),
                      ("a time label not in the deadline quote", {
                          "deadline": "2027-03-15",
                          "evidence": {"deadline_quote": "Applications are due March 15, 2027."},
                          "deadline_time_label": "11:59 PM ET"}),
                      ("a deadline_at that is not the label's time", {
                          "deadline": "2027-03-15", "evidence": {"deadline_quote": DEADLINE_QUOTE},
                          "deadline_time_label": "5:00 PM ET", "deadline_at": "2027-03-15T23:59:00-04:00"}))
        for label, details in hand_typed:
            with self.subTest(label):
                row = tracked_row(path="Direct", last_verified="2026-10-01", next_check="2026-10-08", **details)
                self.assertEqual(ai_pass.recheck_tier(row, RECHECK_DAY, {}), 0)
                # A check that was refused or rejected ends the head start: the row is in its normal tier.
                self.assertEqual(ai_pass.recheck_tier(dict(row, recheck_tried="2026-12-16"), RECHECK_DAY, {}), 3)
        # Marks alone, without a list, are not details typed by hand.
        for mark in ("milestones_checked", "requirements_checked"):
            with self.subTest(mark=mark):
                row = tracked_row(path="Direct", next_check="2026-10-08", **{mark: False})
                self.assertEqual(ai_pass.recheck_tier(row, RECHECK_DAY, {}), 3)

        # A check that goes through removes the hand-typed details it did not replace: the head start is over.
        src = {"rows": [tracked_row(path="Direct", applicant_types=["nonprofit"],
                                    milestones=[{"label": "Letter of intent", "date": "2027-02-01"}])]}
        log = []
        result = ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example"})], set(), {SOURCE},
                                        [MARKDOWN_PAGE], TODAY, log)
        self.assertEqual(result["updated"], ["example"], log)
        self.assertEqual(ai_pass.recheck_tier(src["rows"][0], TODAY + ai_pass.timedelta(days=7), {}), 3)

    def test_flag_dates_in_each_format_the_page_watcher_writes_are_read(self):
        for text, expected in (("1/21/26", date(2026, 1, 21)), ("12/09/2026", date(2026, 12, 9)),
                               ("february 15, 2027", date(2027, 2, 15)), ("2027-02-15", date(2027, 2, 15)),
                               ("October 31, 1864", date(1864, 10, 31)), ("TBD", None),
                               # nofo_watch's pattern leaves the comma out at times, and allows 1 or 2 digit days
                               ("march 9 2027", date(2027, 3, 9)), ("march 09, 2027", date(2027, 3, 9)),
                               ("  FEBRUARY 15, 2027 ", date(2027, 2, 15)),
                               # it also matches a three-digit year, and a date may not exist
                               ("1/7/202", None), ("2/30/2027", None), ("13/1/2026", None), ("feb 15, 2027", None),
                               ("smarch 15, 2027", None), ("", None), (None, None)):
            with self.subTest(text=text):
                self.assertEqual(ai_pass.flag_date(text), expected)

    def test_a_flag_with_an_upcoming_date_puts_a_row_first(self):
        row = dict(self.row, path="Direct", last_verified="2026-12-10", next_check="2026-12-17")
        for added in (["march 1, 2027"], ["1/21/26", "december 23, 2026"]):   # today itself counts as upcoming
            with self.subTest(added=added):
                flags = {"example": {"date": "2026-12-15", "added_dates": added, "url": SOURCE}}
                self.assertIs(ai_pass.flag_has_upcoming_date(flags["example"], RECHECK_DAY), True)
                self.assertEqual(ai_pass.recheck_tier(row, RECHECK_DAY, flags), 1)

    def test_a_flag_with_only_past_dates_is_second_not_first(self):
        row = dict(self.row, path="Direct", last_verified="2026-12-10", next_check="2027-01-06")
        for added in (["october 31, 1864"], ["1/21/26", "december 5, 2026"], ["TBD"], []):
            with self.subTest(added=added):
                flags = {"example": {"date": "2026-12-15", "added_dates": added, "url": SOURCE}}
                self.assertIs(ai_pass.flag_has_upcoming_date(flags["example"], RECHECK_DAY), False)
                self.assertIs(ai_pass.is_due(row, RECHECK_DAY, flags), True)   # still due: the page did change
                self.assertEqual(ai_pass.recheck_tier(row, RECHECK_DAY, flags), 2)

    def test_inside_the_second_group_the_soonest_deadline_comes_first(self):
        rows = [
            tracked_row(grant_id="due-feb-22", path="Line-item", deadline="2027-02-22", last_verified="2026-10-20",
                        next_check="2026-10-27"),
            tracked_row(grant_id="due-jan-04", path="Direct", deadline="2027-01-04", last_verified="2026-12-10",
                        next_check="2026-12-17"),
            tracked_row(grant_id="no-deadline", path="Sub", **status_details(), last_verified="2026-11-01",
                        next_check="2026-11-08"),
        ]
        order = ai_pass.recheck_order(rows, {}, RECHECK_DAY, 10)
        self.assertEqual([(ai_pass.recheck_tier(r, RECHECK_DAY, {}), r["grant_id"]) for r in order],
                         [(2, "due-jan-04"), (2, "due-feb-22"), (2, "no-deadline")])

    def test_in_the_second_group_a_passed_deadline_waits_with_the_rows_without_one(self):
        rows = [
            tracked_row(grant_id="no-deadline-newer", path="Sub", **status_details(), last_verified="2026-11-01",
                        next_check="2026-11-08"),
            tracked_row(grant_id="passed-older", path="Sub", **status_details(), deadline="2026-12-01",
                        last_verified="2026-10-01", next_check="2026-10-08"),
            tracked_row(grant_id="due-feb-22", path="Line-item", deadline="2027-02-22", last_verified="2026-12-10",
                        next_check="2026-12-17"),
            tracked_row(grant_id="due-feb-22-older", path="Sub", deadline="2027-02-22", last_verified="2026-11-20",
                        next_check="2026-11-27"),
            tracked_row(grant_id="tier-1", path="Direct", last_verified="2026-12-20", next_check="2026-12-27"),
            tracked_row(grant_id="tier-3", path="Direct", last_verified="2026-08-01", next_check="2026-08-08"),
        ]
        flags = {"tier-1": {"date": "2026-12-21", "added_dates": ["march 1, 2027"], "url": SOURCE}}
        order = ai_pass.recheck_order(rows, flags, RECHECK_DAY, 10)
        self.assertEqual([(ai_pass.recheck_tier(r, RECHECK_DAY, flags), r["grant_id"]) for r in order], [
            (1, "tier-1"), (2, "due-feb-22-older"), (2, "due-feb-22"), (2, "passed-older"), (2, "no-deadline-newer"),
            (3, "tier-3")])

    def test_flag_older_than_last_verified_does_not_count(self):
        row = dict(self.row, path="Direct", last_verified="2026-12-16", next_check="2027-01-06")
        for flag_day, fresh in (("2026-12-14", False), ("2026-12-16", False), ("2026-12-17", True)):
            with self.subTest(flag_day=flag_day):
                flags = {"example": {"date": flag_day, "added_dates": ["march 1, 2027"], "url": SOURCE}}
                self.assertIs(ai_pass.flag_is_fresh(row, flags), fresh)
                self.assertIs(ai_pass.is_due(row, RECHECK_DAY, flags), fresh)
                self.assertEqual(ai_pass.recheck_tier(row, RECHECK_DAY, flags), 1 if fresh else 3)
        self.assertIs(ai_pass.flag_is_fresh(row, {}), False)
        self.assertIs(ai_pass.flag_is_fresh(dict(row, last_verified=None), {"example": {"date": "2026-12-01"}}),
                      True)

    def test_recheck_tried_moves_a_failing_row_behind_untried_rows(self):
        def old(gid):
            return tracked_row(grant_id=gid, path="Direct", last_verified="2026-08-04", next_check="2026-08-11")

        src = {"rows": [old("fails"), old("rejected"), old("untried")]}
        self.assertEqual(self.ids(ai_pass.recheck_order(src["rows"], {}, RECHECK_DAY, 10)),
                         ["fails", "rejected", "untried"])
        tried_on = date(2026, 12, 16)
        refused = {"grant_id": "fails", "deadline": "2027-03-15",
                   "evidence": {"deadline_quote": "Applications are due March 15, 2027."}}
        log = []
        refusal = ai_pass.apply_verdicts(src, [verdict("update", refused)], set(), {SOURCE},
                                         ["Applications are due April 30, 2027."], tried_on, log, recheck="fails")
        rejection = ai_pass.apply_verdicts(src, [verdict("reject", {"grant_id": "rejected"})], set(), {SOURCE},
                                           ["Applications are due April 30, 2027."], tried_on, log, recheck="rejected")
        self.assertEqual((refusal["updated"], rejection["rejected"]), ([], 1))
        stamped = {r["grant_id"]: (r.get("recheck_tried"), r["last_verified"]) for r in src["rows"]}
        self.assertEqual(stamped, {"fails": ("2026-12-16", "2026-08-04"), "rejected": ("2026-12-16", "2026-08-04"),
                                   "untried": (None, "2026-08-04")})
        self.assertEqual(ai_pass.last_touched(src["rows"][0]), "2026-12-16")
        self.assertEqual(self.ids(ai_pass.recheck_order(src["rows"], {}, RECHECK_DAY, 10)),
                         ["untried", "fails", "rejected"])

        # A verdict that goes through refreshes last_verified and stamps nothing.
        ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "untried"})], set(), {SOURCE},
                               ["Applications are due April 30, 2027."], tried_on, [], recheck="untried")
        self.assertNotIn("recheck_tried", src["rows"][2])
        self.assertEqual(ai_pass.last_touched(src["rows"][2]), "2026-12-16")

    def test_a_tier_1_row_that_failed_drops_to_tier_2(self):
        row = tracked_row(path="Direct", last_verified="2026-12-10", next_check="2026-12-17")
        flags = {"example": {"date": "2026-12-15", "added_dates": ["march 1, 2027"], "url": SOURCE}}
        self.assertEqual(ai_pass.recheck_tier(row, RECHECK_DAY, flags), 1)
        for tried, tier in (("2026-12-14", 1), ("2026-12-15", 2), ("2026-12-23", 2)):
            with self.subTest(recheck_tried=tried):
                self.assertEqual(ai_pass.recheck_tier(dict(row, recheck_tried=tried), RECHECK_DAY, flags), tier)
        # The flag still counts as fresh elsewhere: the row is due, and the task text names the new dates.
        tried_row = dict(row, recheck_tried="2026-12-23")
        self.assertIs(ai_pass.flag_is_fresh(tried_row, flags), True)
        self.assertIs(ai_pass.is_due(tried_row, date(2026, 12, 30), flags), True)
        self.assertIn("the page watcher saw new dates", ai_pass.recheck_task(tried_row, RECHECK_DAY, flags))
        # A newer flag after the failed try puts it back in tier 1.
        newer = {"example": dict(flags["example"], date="2026-12-26")}
        self.assertEqual(ai_pass.recheck_tier(tried_row, date(2026, 12, 30), newer), 1)

    def test_a_tier_2_row_that_failed_goes_behind_the_untried_ones(self):
        rows = [tracked_row(grant_id="due-jan-04-failed", path="Line-item", deadline="2027-01-04",
                            last_verified="2026-12-10", next_check="2026-12-17", recheck_tried="2026-12-16"),
                tracked_row(grant_id="due-feb-22", path="Line-item", deadline="2027-02-22",
                            last_verified="2026-12-10", next_check="2026-12-17"),
                tracked_row(grant_id="no-deadline", path="Sub", **status_details(), last_verified="2026-11-01",
                            next_check="2026-11-08"),
                # Tried before it was last verified: the try did not fail for good, so it keeps its place.
                tracked_row(grant_id="due-jan-05-tried-then-verified", path="Line-item", deadline="2027-01-05",
                            last_verified="2026-12-12", next_check="2026-12-19", recheck_tried="2026-12-09")]
        order = ai_pass.recheck_order(rows, {}, RECHECK_DAY, 10)
        self.assertEqual([(ai_pass.recheck_tier(r, RECHECK_DAY, {}), r["grant_id"]) for r in order], [
            (2, "due-jan-05-tried-then-verified"), (2, "due-feb-22"), (2, "no-deadline"), (2, "due-jan-04-failed")])

    def test_rows_that_failed_do_not_keep_their_slots_the_next_week(self):
        # The reviewer's case: ten rows picked for 2026-12-23 (six with a flag that gained an upcoming date,
        # four grants closing soonest), all ten tried and failed. Eight more grants are due too.
        flagged = [tracked_row(grant_id=f"flag-{n}", path="Direct", last_verified="2026-12-01",
                               next_check="2027-01-20") for n in range(6)]
        flags = {r["grant_id"]: {"date": "2026-12-15", "added_dates": ["march 1, 2027"], "url": SOURCE}
                 for r in flagged}
        closing = [tracked_row(grant_id=f"closing-{n:02d}", path="Line-item", deadline=f"2027-01-{n + 4:02d}",
                               last_verified="2026-12-01", next_check="2026-12-08") for n in range(12)]
        rows = flagged + closing
        first = self.ids(ai_pass.recheck_order(rows, flags, RECHECK_DAY, 10))
        self.assertEqual(first, [f"flag-{n}" for n in range(6)] + [f"closing-{n:02d}" for n in range(4)])
        for r in rows:
            if r["grant_id"] in first:
                r["recheck_tried"] = "2026-12-23"
        second = self.ids(ai_pass.recheck_order(rows, flags, date(2026, 12, 30), 10))
        self.assertEqual(second, [f"closing-{n:02d}" for n in range(4, 12)] + ["closing-00", "closing-01"])
        self.assertEqual(len(set(second) - set(first)), 8)

    def test_limit_is_respected_and_not_due_rows_are_left_out(self):
        due = [tracked_row(grant_id=f"due-{n:02d}", path="Direct", last_verified=f"2026-11-{n + 1:02d}",
                           next_check=f"2026-11-{n + 8:02d}") for n in range(12)]
        not_due = [
            tracked_row(grant_id="checked-recently", path="Line-item", deadline="2027-01-20",
                        last_verified="2026-12-20", next_check="2026-12-27"),
            tracked_row(grant_id="closed-long-ago", path="Direct", deadline="2026-06-01",
                        last_verified="2026-12-20", next_check="2026-12-27"),
            tracked_row(grant_id="never-scheduled", path="Direct"),
        ]
        closed_lately = tracked_row(grant_id="closed-lately", path="Direct", deadline="2026-11-30",
                                    last_verified="2026-12-20", next_check="2026-12-27")
        rows = not_due[:2] + due + [closed_lately] + not_due[2:]
        order = ai_pass.recheck_order(rows, {}, RECHECK_DAY, 10)
        self.assertEqual(self.ids(order), [f"due-{n:02d}" for n in range(10)])
        everything = ai_pass.recheck_order(rows, {}, RECHECK_DAY, 100)
        self.assertEqual(self.ids(everything), [f"due-{n:02d}" for n in range(12)] + ["closed-lately"])
        for row in not_due:
            with self.subTest(row=row["grant_id"]):
                self.assertIs(ai_pass.is_due(row, RECHECK_DAY, {}), False)

    def test_provider_open_needs_provider_path_and_open_status_or_future_deadline(self):
        self.assertEqual(ai_pass.PROVIDER_PATHS, ("Line-item", "Sub", "Direct/Sub"))
        for path in ai_pass.PROVIDER_PATHS:
            for changes, expected in (({"application_status": "open"}, True),
                                      ({"deadline": "2026-12-23"}, True),
                                      ({"deadline": "2027-06-30"}, True),
                                      ({"deadline": "2026-12-22"}, False),
                                      ({"application_status": "announced"}, False),
                                      ({"application_status": "open", "deadline": "2026-12-01"}, True),
                                      ({}, False)):
                with self.subTest(path=path, changes=changes):
                    row = dict(self.row, path=path, **changes)
                    self.assertIs(ai_pass.provider_open(row, RECHECK_DAY), expected)
        for path in ("Direct", "Watch", None):
            with self.subTest(path=path):
                row = dict(self.row, path=path, application_status="open", deadline="2027-06-30")
                self.assertIs(ai_pass.provider_open(row, RECHECK_DAY), False)

    def test_a_direct_grant_due_within_45_days_is_in_the_second_tier(self):
        row = dict(self.row, path="Direct", deadline="2027-01-05")
        self.assertEqual(ai_pass.recheck_tier(row, date(2026, 12, 23), {}), 2)

    def test_a_deadline_more_than_45_days_ahead_or_passed_does_not_lift_a_direct_grant(self):
        for deadline, tier in (("2027-02-06", 2), ("2027-02-07", 3), ("2026-12-23", 2), ("2026-12-22", 3)):
            with self.subTest(deadline=deadline):
                row = dict(self.row, path="Direct", deadline=deadline)
                self.assertEqual(ai_pass.recheck_tier(row, RECHECK_DAY, {}), tier)

    def test_detail_coverage_counts_open_provider_rows_checked_in_the_last_30_days(self):
        rows = [
            tracked_row(grant_id="checked-today", application_status="open", details_checked_on="2026-12-23"),
            tracked_row(grant_id="checked-30-days-ago", deadline="2027-01-31", details_checked_on="2026-11-23"),
            tracked_row(grant_id="checked-31-days-ago", deadline="2027-01-31", details_checked_on="2026-11-22"),
            tracked_row(grant_id="dated-tomorrow", deadline="2027-01-31", details_checked_on="2026-12-24"),
            tracked_row(grant_id="never-checked", path="Sub", deadline="2027-01-31"),
            tracked_row(grant_id="not-a-date", path="Direct/Sub", deadline="2027-01-31", details_checked_on="soon"),
            tracked_row(grant_id="direct", path="Direct", deadline="2027-01-31", details_checked_on="2026-12-23"),
            tracked_row(grant_id="closed", deadline="2026-12-01", details_checked_on="2026-12-23"),
        ]
        self.assertEqual(ai_pass.detail_coverage(rows, RECHECK_DAY), {"provider_open": 6, "provider_detailed": 2})
        self.assertEqual(ai_pass.detail_coverage([], RECHECK_DAY), {"provider_open": 0, "provider_detailed": 0})

    def test_coverage_counts_in_the_run_stamp_do_not_change_its_health(self):
        import generate

        base = {"phase": "ai_pass", "ts": "2026-12-22T09:00:00Z", "note": ""}
        stamps = (("ok", {"added": 0, "updated": 0, "rejected": 0, "watch": 0, "errors": 0}, True),
                  ("partial", {"added": 1, "updated": 1, "rejected": 0, "watch": 0, "errors": 2}, True),
                  ("partial", {"added": 1, "updated": 0, "rejected": 0, "watch": 0, "errors": 2}, False))
        for status, counts, ok in stamps:
            for extra in ({}, {"provider_open": 40, "provider_detailed": 0},
                          {"provider_open": 0, "provider_detailed": 0},
                          {"details_kept": 0, "details_dropped": 0, "cut_off": 0},
                          {"details_kept": 30, "details_dropped": 12, "cut_off": 3}, {"cost_cents": 473}):
                with self.subTest(status=status, counts=counts, extra=extra):
                    runs = [dict(base, status=status, counts={**counts, "swept": 5, **extra})]
                    with mock.patch.object(generate, "read_json", return_value=runs):
                        health = {h["phase"]: h for h in generate.build_health(TODAY)}
                    self.assertIs(health["ai_pass"]["ok"], ok)


OLD_SUMMARY = ("Pays for addiction treatment staff training. A treatment provider could include MORE clinician "
               "training as a staff-training cost in its budget.")
NEW_SUMMARY = ("Funds training for clinicians who treat opioid use disorder. Your organization could name MORE "
               "clinician training as the evidence-based practice it adopts.")


class ProviderSummaryTests(unittest.TestCase):
    """provider_summary: the one sentence the finder shows under "How MORE fits"."""

    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()
        self.row = tracked_row(accessible_usd=250000)

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def assertRejected(self, sentences, row=None):
        for sentence in sentences:
            with self.subTest(sentence=sentence):
                self.assertIsNone(ai_pass.clean_provider_summary(sentence, row or self.row))

    def update(self, patch, cur):
        src = {"rows": [cur]}
        log = []
        result = ai_pass.apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE}, [MARKDOWN_PAGE], TODAY, log)
        self.assertEqual(result["updated"], [cur["grant_id"]], log)
        return src["rows"][0], log

    def test_provider_summary_with_dollar_amount_or_first_person_is_rejected(self):
        self.assertRejected([
            "Awards of up to $75,000 pay for clinician training, which could include MORE.",
            "We could deliver MORE clinician training under this award.",
            "Our MORE training could be named as the evidence-based practice.",
            "A provider could name us as its MORE training partner.",
        ])
        # A figure copied from the row is allowed, and "US" is a place, not "us".
        sentence = "Awards of up to $250,000 across the US could include MORE clinician training as a staff cost."
        self.assertEqual(ai_pass.clean_provider_summary(sentence, self.row), sentence)

    def test_provider_summary_naming_the_company_or_a_partner_is_rejected(self):
        self.assertRejected([
            "More Therapy could provide the training.",
            "A clinic could budget MORE THERAPY training as a line item.",
            "Funds research that Dr. Garland could lead with MORE.",
            "A study at UCSD could train clinicians in MORE.",
            "Researchers at the University of Utah or U. Utah could deliver MORE.",
            "A long shot, but a provider could budget MORE clinician training.",
            "Adds to the pipeline: a provider could budget MORE clinician training.",
            "A provider could use the line-item kit to budget MORE clinician training.",
            "The likelihood is low, but a provider could budget MORE clinician training.",
            "A volume play: a provider could budget MORE clinician training.",
            "Unverified, but a provider could budget MORE clinician training.",
            "Funds treatment \u2014 a provider could budget MORE clinician training.",
        ])
        self.assertEqual(ai_pass.clean_provider_summary(OLD_SUMMARY, self.row), OLD_SUMMARY)

    def test_provider_summary_with_a_figure_not_on_the_row_is_rejected(self):
        self.assertRejected(["Awards of up to 50,000 could pay for MORE clinician training.",
                             "Funds 3 years of clinician training, which could include MORE."])
        self.assertEqual(ai_pass.clean_provider_summary("  Awards of up to 250,000 could pay for MORE clinician "
                                                        "training.  ", self.row),
                         "Awards of up to 250,000 could pay for MORE clinician training.")
        # Empty, too long, or not text.
        self.assertRejected(["", "   ", "A" * 301, None, ["Funds clinician training."]])
        self.assertEqual(len(ai_pass.clean_provider_summary("A" * 300, self.row)), 300)
        # A sentence never vouches for its own figures: the row's old sentence does not count.
        self.assertRejected(["Awards of up to 50,000 could pay for MORE clinician training."],
                            row=dict(self.row, provider_summary="Awards of up to 50,000."))

    def test_existing_provider_summary_is_kept_when_row_did_not_change(self):
        cur = tracked_row(provider_summary=OLD_SUMMARY, eligibility="Nonprofit providers")
        stored, log = self.update({"grant_id": "example", "provider_summary": NEW_SUMMARY}, copy.deepcopy(cur))
        self.assertEqual(stored["provider_summary"], OLD_SUMMARY)
        self.assertEqual(log, [])
        # A check that changes eligibility, the deadline or the name takes a new sentence that passes.
        changes = {"eligibility": {"eligibility": "Nonprofit and for-profit providers"},
                   "deadline": {"deadline": "2027-03-15", "evidence": {"deadline_quote": DEADLINE_QUOTE}},
                   "name": {"name": "Example grant, 2027 round"}}
        for label, change in changes.items():
            with self.subTest(changed=label):
                stored, _ = self.update({"grant_id": "example", "provider_summary": NEW_SUMMARY, **change},
                                        copy.deepcopy(cur))
                self.assertEqual(stored["provider_summary"], NEW_SUMMARY)
        # ... but never one that fails the rules, and an update without a sentence keeps the old one.
        stored, log = self.update({"grant_id": "example", "name": "Example grant, 2027 round",
                                   "provider_summary": "More Therapy could provide the training."}, copy.deepcopy(cur))
        self.assertEqual(stored["provider_summary"], OLD_SUMMARY)
        self.assertEqual(log, ["example: provider_summary rejected by the sentence rules, kept the previous one"])
        stored, _ = self.update({"grant_id": "example", "name": "Example grant, 2027 round"}, copy.deepcopy(cur))
        self.assertEqual(stored["provider_summary"], OLD_SUMMARY)

    def test_a_new_row_takes_its_first_provider_summary(self):
        new = tracked_row(grant_id="new-grant", provider_summary=f"  {NEW_SUMMARY} ")
        new.pop("last_verified")
        src = {"rows": [tracked_row()]}
        result = ai_pass.apply_verdicts(src, [verdict("add", new)], set(), {SOURCE}, [MARKDOWN_PAGE], TODAY, [])
        self.assertEqual(result["added"], ["new-grant"])
        self.assertEqual(src["rows"][1]["provider_summary"], NEW_SUMMARY)
        # A tracked row without one takes the first that passes, from any check.
        stored, _ = self.update({"grant_id": "example", "provider_summary": NEW_SUMMARY}, tracked_row())
        self.assertEqual(stored["provider_summary"], NEW_SUMMARY)
        # One that fails leaves the row without a sentence.
        bad = dict(new, grant_id="bad-grant", provider_summary="We could deliver MORE clinician training here.")
        log = []
        ai_pass.apply_verdicts(src, [verdict("add", bad)], set(), {SOURCE}, [MARKDOWN_PAGE], TODAY, log)
        self.assertNotIn("provider_summary", src["rows"][2])
        self.assertEqual(log, ["bad-grant: provider_summary rejected by the sentence rules, the row has none"])

    def test_a_grant_the_finder_does_not_list_takes_no_provider_summary(self):
        dropped = "provider_summary dropped, the path 'Direct' is not listed on the finder"
        # An add for a Direct row that sends a sentence stores none.
        new = tracked_row(grant_id="direct-grant", path="Direct", provider_summary=NEW_SUMMARY)
        new.pop("last_verified")
        src = {"rows": [tracked_row()]}
        log = []
        result = ai_pass.apply_verdicts(src, [verdict("add", new)], set(), {SOURCE}, [MARKDOWN_PAGE], TODAY, log)
        self.assertEqual(result["added"], ["direct-grant"])
        self.assertNotIn("provider_summary", src["rows"][1])
        self.assertEqual(log, [f"direct-grant: {dropped}"])
        # An update for a tracked Direct row stores none either.
        stored, log = self.update({"grant_id": "example", "provider_summary": NEW_SUMMARY}, tracked_row(path="Direct"))
        self.assertNotIn("provider_summary", stored)
        self.assertEqual(log, [f"example: {dropped}"])
        # An update that moves a row from Line-item to Direct leaves the old sentence as it was, even one
        # that also changes the name and sends a new sentence.
        cur = tracked_row(provider_summary=OLD_SUMMARY)
        stored, log = self.update({"grant_id": "example", "path": "Direct"}, copy.deepcopy(cur))
        self.assertEqual((stored["path"], stored["provider_summary"]), ("Direct", OLD_SUMMARY))
        self.assertEqual(log, [])
        stored, log = self.update({"grant_id": "example", "path": "Direct", "name": "Example grant, 2027 round",
                                   "provider_summary": NEW_SUMMARY}, copy.deepcopy(cur))
        self.assertEqual((stored["path"], stored["provider_summary"]), ("Direct", OLD_SUMMARY))
        self.assertEqual(log, [f"example: {dropped}"])
        # Every finder route still takes one.
        for path in ai_pass.PROVIDER_PATHS:
            with self.subTest(path=path):
                stored, _ = self.update({"grant_id": "example", "provider_summary": NEW_SUMMARY},
                                        tracked_row(path=path))
                self.assertEqual(stored["provider_summary"], NEW_SUMMARY)


class NotTextTests(unittest.TestCase):
    """A label or sentence sent as a number, a true/false, an object or a list is dropped, not made text."""

    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def update(self, patch, cur):
        src = {"rows": [cur]}
        log = []
        result = ai_pass.apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE}, [MARKDOWN_PAGE], TODAY, log)
        self.assertEqual(result["updated"], [cur["grant_id"]], log)
        return src["rows"][0]

    def deadline_label(self, value):
        cur = tracked_row(deadline="2027-03-15", evidence={"deadline_quote": DEADLINE_QUOTE})
        return self.update({"grant_id": "example", "deadline_time_label": value}, cur)

    def area_label(self, value):
        return self.update({"grant_id": "example", "service_areas": ["PA:bucks-county"], "service_area_label": value,
                            "service_area_quote": "federally recognized Tribes located in Bucks County"},
                           tracked_row())

    def test_a_label_that_is_not_text_is_not_stored(self):
        for value in (5, True, {"a": "b"}):
            with self.subTest(field="deadline_time_label", value=value):
                self.assertNotIn("deadline_time_label", self.deadline_label(value))
            with self.subTest(field="service_area_label", value=value):
                stored = self.area_label(value)
                self.assertEqual(stored["service_areas"], ["PA:bucks-county"])
                self.assertNotIn("service_area_label", stored)
        # Text is stored as sent.
        self.assertEqual(self.deadline_label("5:00 PM ET")["deadline_time_label"], "5:00 PM ET")
        self.assertEqual(self.area_label("Bucks County, Pennsylvania")["service_area_label"],
                         "Bucks County, Pennsylvania")

    def test_a_provider_summary_sent_as_a_list_is_not_stored(self):
        stored = self.update({"grant_id": "example", "provider_summary": ["a", "b"]}, tracked_row())
        self.assertNotIn("provider_summary", stored)
        self.assertEqual(ai_pass.normalize({"provider_summary": ["a", "b"]}), {"provider_summary": ["a", "b"]})


class BriefTests(unittest.TestCase):
    """The brief (agent/ai_pass_prompt.md) and the re-check task text ask for what the code keeps."""

    def test_every_detail_ground_details_keeps_is_named_in_the_brief(self):
        # The fields: every detail of the groups clear_stale_details uses, less those code writes and the
        # retired mark.
        fields = {k for _, keys, _ in ai_pass.DETAIL_GROUPS for k in keys}
        fields -= set(ai_pass.CODE_OWNED) | {"applicant_types_incomplete"}
        # The keys of a requirement and a milestone, as ground_details keeps them.
        row = checked_row()
        row["milestones"][0]["due_at"] = "2027-02-01T17:00:00-05:00"
        ai_pass.ground_details(row, None, [MARKDOWN_PAGE], [])
        item_keys = {k for key in ("requirements", "milestones") for item in row[key] for k in item}
        self.assertIn("due_at", item_keys)
        names = fields | item_keys | {"provider_summary"}
        for name in sorted(names):
            with self.subTest(name=name):
                self.assertRegex(ai_pass.PROMPT, rf"(?<!\w){name}(?!\w)")
        for value in ai_pass.ORG_TYPES + ai_pass.APP_STATUS + ai_pass.MILESTONE_KINDS:
            with self.subTest(value=value):
                self.assertIn(f"`{value}`", ai_pass.PROMPT)

    def test_the_brief_has_a_channel_for_a_states_own_money(self):
        # The finder shows Exhibit E wording on the two Settlement channels. Without a channel of its own, a fund paid
        # by a state fee and given out by a settlement commission would be set back to Settlement-state on a re-check.
        channels = re.search(r"channel \((.*?)\) · state", ai_pass.PROMPT, re.S).group(1)
        self.assertIn("| `State-fund` |", " ".join(channels.split()))   # in the list, not only in its explanation
        # Opioid money only: a state's grants to its courts, for one, stay in Workforce.
        self.assertRegex(" ".join(channels.split()), r"`State-fund` is opioid money from a state's own source, not from a "
                                                     r"settlement, such as a fee on opioid makers[^)]*settlement commission")

    def test_recheck_task_asks_for_the_details_and_the_sentence_only_when_the_row_needs_one(self):
        row = tracked_row(next_check="2026-12-01")
        task = ai_pass.recheck_task(row, TODAY, {})
        self.assertIn("who-can-apply details", task)
        self.assertIn("This row has no provider_summary", task)
        self.assertEqual(json.loads(task.split("ROW:\n", 1)[1]), row)
        task = ai_pass.recheck_task(dict(row, provider_summary=OLD_SUMMARY), TODAY, {})
        self.assertNotIn("This row has no provider_summary", task)
        self.assertIn("only if you change its eligibility, deadline or name", task)
        flags = {"example": {"date": "2026-12-20", "added_dates": ["March 15, 2027"]}}
        self.assertIn("the page watcher saw new dates: March 15, 2027", ai_pass.recheck_task(row, TODAY, flags))

    def test_recheck_task_gives_the_reason_it_is_handed_in_place_of_its_own(self):
        row = tracked_row()
        flags = {"example": {"date": "2026-12-20", "added_dates": ["March 15, 2027"]}}
        task = ai_pass.recheck_task(row, TODAY, flags, why="its link is dead")
        self.assertIn("Re-verify this tracked row (its link is dead).", task)
        self.assertNotIn("the page watcher saw new dates", task)
        self.assertIn("(scheduled re-verification)", ai_pass.recheck_task(row, TODAY, {}))

    def test_recheck_task_asks_for_the_sentence_only_on_finder_routes(self):
        not_listed = "This grant is not listed on the finder: do not send provider_summary."
        row = tracked_row(next_check="2026-12-01", path="Direct")
        for case in (row, dict(row, provider_summary=OLD_SUMMARY)):
            with self.subTest(has_summary="provider_summary" in case):
                task = ai_pass.recheck_task(case, TODAY, {})
                self.assertIn(not_listed, task)
                self.assertNotIn("write one", task)
                self.assertNotIn("only if you change", task)
        for path in ai_pass.PROVIDER_PATHS:
            with self.subTest(path=path):
                task = ai_pass.recheck_task(dict(row, path=path), TODAY, {})
                self.assertIn("This row has no provider_summary: write one (see the brief).", task)
                self.assertNotIn(not_listed, task)


class BadVerdictTests(unittest.TestCase):
    """Nothing the model sends can stop the pass: a verdict in a shape the code cannot use is refused or
    skipped, and the next verdict of the same conversation still goes through."""

    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def test_the_four_reproduced_crash_shapes_are_refused_not_raised(self):
        good = {"grant_id": "example", "heart": "Training money for addiction clinicians"}
        cases = (("a timestamp as the deadline", {"grant_id": "example", "deadline": "2027-01-04T17:00",
                                                  "evidence": {"deadline_quote": DEADLINE_QUOTE}},
                  "refused example: deadline '2027-01-04T17:00' is not YYYY-MM-DD"),
                 ("TBD as the deadline", {"grant_id": "example", "deadline": "TBD",
                                          "evidence": {"deadline_quote": DEADLINE_QUOTE}},
                  "refused example: deadline 'TBD' is not YYYY-MM-DD"),
                 ("evidence as a string", {"grant_id": "example", "evidence": "x"},
                  "refused example: evidence is not an object"),
                 ("grant_id as a list", {"grant_id": ["example"], "heart": "Training money"},
                  "refused: grant_id ['example'] is not text"))
        for label, bad, refusal in cases:
            with self.subTest(label):
                src = {"rows": [tracked_row()]}
                log = []
                result = ai_pass.apply_verdicts(src, [verdict("update", bad), verdict("update", good)], set(),
                                                {SOURCE}, [MARKDOWN_PAGE], TODAY, log, recheck="example")
                self.assertEqual(log, [refusal])
                self.assertEqual(result["updated"], ["example"])
                self.assertEqual(src["rows"][0]["heart"], "Training money for addiction clinicians")
                self.assertNotIn("recheck_tried", src["rows"][0])
        # The same shapes in an add are refused too.
        for label, bad, refusal in cases:
            with self.subTest(add=label):
                log = []
                result = ai_pass.apply_verdicts({"rows": [tracked_row()]}, [verdict("add", dict(tracked_row(), **bad))],
                                                set(), {SOURCE}, [MARKDOWN_PAGE], TODAY, log)
                self.assertEqual((result["added"], result["updated"], log), ([], [], [refusal]))

    def test_a_verdict_that_raises_is_skipped_and_the_next_one_applied(self):
        src = {"rows": [tracked_row(), tracked_row(grant_id="other")]}
        log = []
        verdicts = [verdict("update", {"grant_id": "example", "likelihood": "inf"}),
                    {"decision": "update", "subject": "row_json not text", "reason": "", "row_json": 5},
                    verdict("update", {"grant_id": "other", "heart": "Training money for addiction clinicians"})]
        result = ai_pass.apply_verdicts(src, verdicts, set(), {SOURCE}, [MARKDOWN_PAGE], TODAY, log, recheck="example")
        self.assertEqual((result["updated"], result["rejected"]), (["other"], 2))
        self.assertEqual(log, ["example: verdict skipped (OverflowError: cannot convert float infinity to integer)",
                               "row_json not text: verdict skipped (TypeError: the JSON object must be str, bytes "
                               "or bytearray, not int)"])
        self.assertEqual(src["rows"][1]["heart"], "Training money for addiction clinicians")
        # The re-checked row was not refreshed, so it is stamped as tried.
        self.assertEqual(src["rows"][0]["recheck_tried"], "2026-12-22")
        self.assertEqual(src["rows"][0]["likelihood"], 2)


def block(kind, **fields):
    """A response content block as the SDK gives it: attributes, and model_dump for result blocks."""
    return SimpleNamespace(type=kind, model_dump=lambda: {"type": kind, **fields}, **fields)


def verdict_call(tool_id, row_json):
    return block("tool_use", id=tool_id, name="submit_verdict",
                 input={"decision": "update", "subject": "example", "reason": "checked", "row_json": row_json})


class FakeClient:
    """Stands in for anthropic.Anthropic(): answers each messages.create with the next canned response and
    keeps the roles of the message list each call was sent. No network, no key."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []   # per call: the list of (role, content) sent
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **request):
        self.sent.append([(m["role"], copy.deepcopy(m["content"])) for m in request["messages"]])
        stop_reason, content = self.responses.pop(0)
        return SimpleNamespace(stop_reason=stop_reason, content=content, usage=None)


class ConverseTests(unittest.TestCase):
    """converse with a fake client: an answer cut off at max_tokens is not lost silently."""

    GOOD = json.dumps({"grant_id": "example", "heart": "Training money"})
    TRUNCATED = '{"grant_id": "example", "heart": "Train'

    def run_converse(self, responses):
        client, log, stats = FakeClient(responses), [], collections.Counter()
        verdicts, _, _ = ai_pass.converse(client, ai_pass.Budget(8.0), "TASK", log=log, name="recheck example",
                                          stats=stats)
        for n, sent in enumerate(client.sent, 1):
            with self.subTest(call=n):
                self.assertEqual(sent[-1][0], "user")   # never a request that ends on the assistant turn
        return client, verdicts, log, stats

    def test_a_verdict_cut_off_mid_way_is_answered_as_an_error_and_its_resend_recorded(self):
        first = [block("text", text="Recording."), verdict_call("t1", self.GOOD), verdict_call("t2", self.TRUNCATED)]
        client, verdicts, log, stats = self.run_converse([
            ("max_tokens", first),
            ("end_turn", [verdict_call("t3", self.GOOD)]),
        ])
        self.assertEqual(len(client.sent), 2)
        answer = client.sent[1][-1][1]
        self.assertEqual(answer, [
            {"type": "tool_result", "tool_use_id": "t1", "content": "recorded"},
            {"type": "tool_result", "tool_use_id": "t2", "is_error": True,
             "content": "Your answer was cut off. Resend this verdict alone, shorter."}])
        self.assertEqual([v["row_json"] for v in verdicts], [self.GOOD, self.GOOD])
        self.assertEqual(log, ["recheck example: answer cut off at max_tokens"])
        self.assertEqual(stats["cut_off"], 1)

    def test_a_cut_off_without_a_tool_call_is_told_to_continue(self):
        client, verdicts, log, stats = self.run_converse([
            ("max_tokens", [block("text", text="Let me look at the eligibility sec")]),
            ("tool_use", [verdict_call("t1", self.GOOD)]),
            ("end_turn", [block("text", text="Done.")]),
        ])
        self.assertEqual(client.sent[1][-1], ("user", "Your answer was cut off. Continue."))
        self.assertEqual(client.sent[1][-2][0], "assistant")
        self.assertEqual(len(client.sent), 3)
        self.assertEqual([v["row_json"] for v in verdicts], [self.GOOD])
        self.assertEqual(stats["cut_off"], 1)

    def test_a_missing_or_broken_row_json_counts_as_cut_off(self):
        for label, call in (("no row_json", block("tool_use", id="t1", name="submit_verdict",
                                                     input={"decision": "update", "subject": "example"})),
                            ("row_json not an object", verdict_call("t1", "[1, 2")),
                            ("no input", block("tool_use", id="t1", name="submit_verdict", input=None))):
            with self.subTest(label):
                client, verdicts, _, _ = self.run_converse([("max_tokens", [call]), ("end_turn", [])])
                self.assertEqual(verdicts, [])
                self.assertIs(client.sent[1][-1][1][0]["is_error"], True)

    def test_a_third_cut_off_ends_the_conversation(self):
        cut = ("max_tokens", [block("text", text="Thinking about")])
        client, verdicts, log, stats = self.run_converse([cut, cut, cut, ("end_turn", [verdict_call("t1", self.GOOD)])])
        self.assertEqual(len(client.sent), 3)
        self.assertEqual(verdicts, [])
        self.assertEqual(stats["cut_off"], 3)
        self.assertEqual(log, ["recheck example: answer cut off at max_tokens"] * 3
                         + ["recheck example: stopped after 3 answers cut off at max_tokens"])

    def test_the_stop_reasons_handled_before_are_handled_as_before(self):
        # pause_turn resends with the assistant turn last (the server resumes it); refusal and a turn
        # without a verdict end the conversation; tool_use gets "recorded" and goes on.
        client, verdicts, log, stats = self.run_converse([
            ("tool_use", [verdict_call("t1", self.GOOD)]),
            ("end_turn", [block("text", text="Nothing else.")]),
        ])
        self.assertEqual((len(client.sent), len(verdicts), log, stats["cut_off"]), (2, 1, [], 0))
        client = FakeClient([("pause_turn", [block("text", text="Searching")]), ("refusal", [])])
        ai_pass.converse(client, ai_pass.Budget(8.0), "TASK")
        self.assertEqual([m[0] for m in client.sent[1]], ["user", "assistant"])
        self.assertEqual(len(client.sent), 2)


class FakeAPIError(Exception):
    """Stands in for anthropic.APIError."""


class RunStopped(BaseException):
    """Stands in for the job being stopped (as KeyboardInterrupt or SystemExit would): not an Exception."""


def fake_anthropic():
    """A stand-in for the anthropic package: a client whose key check passes. The test replaces
    ai_pass.converse, so the client is never asked for a message."""
    mod = types.ModuleType("anthropic")
    mod.APIError = FakeAPIError
    mod.AuthenticationError = type("AuthenticationError", (FakeAPIError,), {})
    mod.Anthropic = lambda: SimpleNamespace(models=SimpleNamespace(retrieve=lambda model: None))
    return mod


class ConnectTests(unittest.TestCase):
    """The key check both paid checks start with: what is stamped when there is no usable key."""

    def stamps_of_the_weekly_check(self, key, anthropic):
        row = tracked_row(path="Direct", last_verified="2026-11-24", next_check="2026-12-01")
        lead = {"key": "lead-1", "title": "A lead", "status": "new", "url": "https://example.org/lead"}
        with tempfile.TemporaryDirectory() as tmp:
            grants, leads = Path(tmp) / "grants.json", Path(tmp) / "leads.json"
            grants.write_text(json.dumps({"rows": [row]}), encoding="utf-8")
            leads.write_text(json.dumps({"leads": [lead]}), encoding="utf-8")
            with mock.patch.object(ai_pass, "GRANTS", grants), mock.patch.object(ai_pass, "LEADS", leads), \
                    mock.patch.object(ai_pass, "FLAGS", Path(tmp) / "row_flags.json"), \
                    mock.patch.object(ai_pass, "converse", side_effect=AssertionError("no conversation")), \
                    mock.patch.object(ai_pass.runlog, "record") as record, \
                    mock.patch.dict(sys.modules, {"anthropic": anthropic}), \
                    mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": key}), \
                    mock.patch.object(sys, "argv", ["ai_pass.py", "--today", "2026-12-23"]), \
                    contextlib.redirect_stdout(io.StringIO()):
                ai_pass.main()
        return record.call_args_list

    @staticmethod
    def refusing(error):
        mod = fake_anthropic()

        def retrieve(model):
            raise getattr(mod, error)("no")
        mod.Anthropic = lambda: SimpleNamespace(models=SimpleNamespace(retrieve=retrieve))
        return mod

    def test_the_weekly_check_without_a_key_is_stamped_as_skipped(self):
        self.assertEqual(self.stamps_of_the_weekly_check("", fake_anthropic()), [mock.call(
            "ai_pass", "skipped", note="no ANTHROPIC_API_KEY secret: leads stay unverified",
            pending_leads=1, pending_rechecks=1)])

    def test_the_weekly_check_with_a_refused_key_is_stamped_as_an_error(self):
        self.assertEqual(self.stamps_of_the_weekly_check("wrong", self.refusing("AuthenticationError")), [mock.call(
            "ai_pass", "error", note="ANTHROPIC_API_KEY was rejected (401 invalid x-api-key): re-paste the secret "
            "in GitHub Settings > Secrets > Actions", pending_leads=1, pending_rechecks=1)])

    def test_another_check_gets_the_client_or_a_stamp_under_its_own_name(self):
        def connect(key, anthropic):
            with mock.patch.object(ai_pass.runlog, "record") as record, \
                    mock.patch.dict(sys.modules, {"anthropic": anthropic}), \
                    mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": key}), \
                    contextlib.redirect_stdout(io.StringIO()):
                return ai_pass.connect("daily_recheck", "nothing is re-read", pending=5), record.call_args_list
        self.assertEqual(connect("", fake_anthropic()), (None, [mock.call(
            "daily_recheck", "skipped", note="no ANTHROPIC_API_KEY secret: nothing is re-read", pending=5)]))
        client, stamps = connect("wrong", self.refusing("AuthenticationError"))
        self.assertIsNone(client)
        self.assertEqual([(c.args, c.kwargs["pending"]) for c in stamps], [(("daily_recheck", "error"), 5)])
        for anthropic in (fake_anthropic(), self.refusing("APIError")):   # an outage at the key check: go on and see
            client, stamps = connect("placeholder, never sent", anthropic)
            self.assertIsNotNone(client)
            self.assertEqual(stamps, [])


class RecheckTriedTests(unittest.TestCase):
    """recheck_tried is stamped only on the row being re-checked, when its re-check did not refresh it."""
    maxDiff = None

    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def test_a_lead_or_sweep_verdict_naming_a_tracked_row_does_not_stamp_it(self):
        verdicts = (("a rejection saying it is already tracked",
                     verdict("reject", {"grant_id": "example"}, reason="Already tracked as example.")),
                    ("a refused update", verdict("update", {"grant_id": "example", "deadline": "2027-03-15",
                                                            "evidence": {"deadline_quote": DEADLINE_QUOTE}})),
                    ("a watch that cannot be applied", verdict("watch", {"grant_id": "example"})))
        for label, v in verdicts:
            with self.subTest(label):
                src = {"rows": [tracked_row()]}
                before = copy.deepcopy(src)
                ai_pass.apply_verdicts(src, [v], set(), {SOURCE}, ["Applications are due April 30, 2027."],
                                       TODAY, [])
                self.assertEqual(src, before)

    def test_a_watch_verdict_for_the_rechecked_row_that_cannot_be_applied_stamps_it(self):
        cases = (("no source_url", {"grant_id": "example"}, []),
                 ("cites a page not fetched", {"grant_id": "example", "source_url": "https://elsewhere.example.org/next"},
                  ["refused example: cites no page that was actually fetched"]))
        for label, row, expected_log in cases:
            with self.subTest(label):
                src = {"rows": [tracked_row()]}
                before = copy.deepcopy(src)
                log = []
                result = ai_pass.apply_verdicts(src, [verdict("watch", row, reason="Next cycle not posted.")], set(),
                                                {SOURCE}, [MARKDOWN_PAGE], TODAY, log, recheck="example")
                self.assertEqual((result["added"], result["watched"]), ([], 1))
                self.assertEqual(src, {"rows": [dict(before["rows"][0], recheck_tried="2026-12-22")]})
                self.assertEqual(log, expected_log)

    def test_a_verdict_refused_by_apply_row_after_grounding_stamps_the_rechecked_row(self):
        cases = (("an SEO-farm source", {"grant_id": "example", "source_url": "https://www.grantwatch.com/grant/1"},
                  "refused example: source_url is an SEO-farm domain"),
                 ("no fetched page cited", {"grant_id": "example", "source_url": "https://elsewhere.example.org/a",
                                            "nofo_url": "https://elsewhere.example.org/b"},
                  "refused example: cites no page that was actually fetched"))
        for label, patch, refusal in cases:
            with self.subTest(label):
                src = {"rows": [tracked_row()]}
                before = copy.deepcopy(src)
                log = []
                result = ai_pass.apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE}, [MARKDOWN_PAGE],
                                                TODAY, log, recheck="example")
                self.assertEqual(result["updated"], [])
                self.assertEqual(src, {"rows": [dict(before["rows"][0], recheck_tried="2026-12-22")]})
                self.assertEqual(log[-1:], [refusal])

    def test_a_recheck_with_no_verdict_for_its_row_stamps_it(self):
        for label, verdicts in (("no verdict at all", []),
                                ("a verdict for another row", [verdict("update", {"grant_id": "other"})])):
            with self.subTest(label):
                src = {"rows": [tracked_row(), tracked_row(grant_id="other")]}
                result = ai_pass.apply_verdicts(src, verdicts, set(), {SOURCE}, [MARKDOWN_PAGE], TODAY, [],
                                                recheck="example")
                rows = {r["grant_id"]: r for r in src["rows"]}
                self.assertEqual(rows["example"]["recheck_tried"], "2026-12-22")
                self.assertEqual(rows["example"]["last_verified"], "2026-10-01")
                self.assertNotIn("recheck_tried", rows["other"])
                self.assertEqual(result["updated"], [v["subject"] for v in verdicts])

    def test_a_recheck_that_opened_no_page_refreshes_nothing(self):
        # "The page could not be fetched, so nothing was re-read", with an update that moved the check date on.
        src = {"rows": [tracked_row()]}
        log = []
        result = ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example", "notes": "Not re-read."})],
                                        {SOURCE}, {SOURCE}, [], TODAY, log, recheck="example")
        self.assertEqual(result["updated"], [])
        self.assertEqual(src, {"rows": [tracked_row(recheck_tried="2026-12-22")]})
        self.assertEqual(log, ["example: no page was opened, so nothing was checked"])

    def test_a_page_opened_as_a_pdf_without_text_still_counts_as_opened(self):
        logging.disable(logging.CRITICAL)   # the PDF library reports the broken file, which is the point here
        self.addCleanup(logging.disable, logging.NOTSET)
        pdf = {"type": "web_fetch_tool_result", "content": {"type": "web_fetch_result", "content": {"source": {
            "type": "base64", "media_type": "application/pdf", "data": "bm90IGEgcGRm"}}}}   # "not a pdf"
        self.assertEqual(ai_pass.page_texts(pdf), [""])
        refused = {"type": "web_fetch_tool_result", "content": {"type": "web_fetch_tool_result_error",
                                                                "error_code": "url_not_accessible"}}
        self.assertEqual(ai_pass.page_texts(refused), [])

    def test_a_new_link_is_stored_only_when_it_was_opened(self):
        # The link visitors click. That the row cites one page it fetched is not enough: its other link does.
        moved, unopened = "https://example.org/grant-2027", "https://example.org/never-opened"
        for field, other in (("nofo_url", "source_url"), ("source_url", "nofo_url")):
            for new, stored in ((moved, moved), (moved + "/", moved), (unopened, tracked_row().get(field))):
                with self.subTest(field, new=new):
                    src = {"rows": [tracked_row()]}
                    log = []
                    patch = {"grant_id": "example", other: SOURCE, field: new}
                    result = ai_pass.apply_verdicts(src, [verdict("update", patch)], {SOURCE, moved}, {SOURCE},
                                                    [MARKDOWN_PAGE], TODAY, log, recheck="example")
                    self.assertEqual((result["updated"], src["rows"][0].get(field)), (["example"], stored))
                    self.assertEqual(any("was not opened" in line for line in log), new == unopened)

    def test_an_address_is_stored_as_it_was_opened(self):
        # Two spellings of one address are the same page to the code, but not to every server.
        rfp = "https://example.org/Docs/RFP%2027-01.pdf"
        for sent in ("https://example.org/Docs/RFP 27-01.pdf", "https://example.org/docs/rfp%2027-01.pdf", "http://www." + rfp[8:]):
            for asked in ({SOURCE}, {SOURCE, rfp}):
                with self.subTest(sent, asked=len(asked)):
                    src = {"rows": [tracked_row(nofo_url=rfp)]}
                    ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example", "nofo_url": sent})], asked, {SOURCE},
                                           [MARKDOWN_PAGE], TODAY, [], recheck="example")
                    self.assertEqual(src["rows"][0]["nofo_url"], rfp)
            with self.subTest(sent, new=True):
                src = {"rows": []}
                ai_pass.apply_verdicts(src, [verdict("add", tracked_row(nofo_url=sent))], {SOURCE, rfp}, set(),
                                       [MARKDOWN_PAGE], TODAY, [])
                self.assertEqual(src["rows"][0]["nofo_url"], rfp)
        src = {"rows": []}
        asked = {SOURCE, "http://example.org/rfp.pdf", "https://example.org/rfp.pdf"}
        ai_pass.apply_verdicts(src, [verdict("add", tracked_row(nofo_url="https://www.example.org/rfp.pdf"))], asked, set(),
                               [MARKDOWN_PAGE], TODAY, [])
        self.assertEqual(src["rows"][0]["nofo_url"], "https://example.org/rfp.pdf")

    def test_an_address_without_https_is_not_an_opened_page(self):
        farm = "https://www.grantfinder.com/x"
        for sent in ("grantfinder.com/x", "www.grantfinder.com/x", "//grantfinder.com/x", " grantfinder.com/x", farm):
            for links in ({"source_url": sent, "nofo_url": None}, {"source_url": sent, "nofo_url": SOURCE},
                          {"source_url": SOURCE, "nofo_url": sent}):
                with self.subTest(links):
                    src, log = {"rows": []}, []
                    ai_pass.apply_verdicts(src, [verdict("add", tracked_row(**links))], {farm, SOURCE}, set(),
                                           [ai_pass.Page(MARKDOWN_PAGE, [farm]), ai_pass.Page(MARKDOWN_PAGE, [SOURCE])], TODAY, log)
                    self.assertEqual(src["rows"], [])
                    self.assertTrue(any("SEO-farm" in line for line in log), log)
        rfp = "https://example.org/rfp.pdf"
        row = tracked_row(nofo_url=rfp)
        for sent in ("example.org/rfp.pdf", "www.example.org/rfp.pdf", "ftp://example.org/rfp.pdf"):
            with self.subTest(sent):
                src, log = {"rows": [copy.deepcopy(row)]}, []
                rule = {"id": "a", "label": "A rule.", "quote": MARKDOWN_PAGE[:60], "source_url": sent}
                ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example", "source_url": sent, "nofo_url": sent, "requirements": [rule]})],
                                       {rfp, "example.org/rfp.pdf"}, {SOURCE}, [ai_pass.Page(MARKDOWN_PAGE, [rfp])], TODAY, log)
                self.assertEqual((src["rows"][0]["source_url"], src["rows"][0]["nofo_url"]), (SOURCE, rfp))
                self.assertEqual([r["source_url"] for r in src["rows"][0]["requirements"]], [rfp], log)
        self.assertEqual(ai_pass.Reading({}, None, [ai_pass.Page("text", ["example.org/x", "example.org/y"])]).at("example.org/x"), [])

    def test_the_recheck_loop_stamps_its_row_when_the_conversation_fails_or_says_nothing(self):
        # The seam: main() calls the module-level converse and imports anthropic; both are replaced here,
        # and the data files are temporary ones. No network, no key, no package.
        def due(gid):
            return tracked_row(grant_id=gid, path="Direct", last_verified="2026-11-24", next_check="2026-12-01")
        rows = [due("errors"), due("silent"), due("answers-for-another"), due("answered"),
                tracked_row(grant_id="bystander", path="Direct", last_verified="2026-12-20", next_check="2027-01-10"),
                tracked_row(grant_id="quiet", path="Direct", last_verified="2026-12-20", next_check="2027-01-10")]
        lead = {"key": "lead-1", "title": "A lead", "status": "new", "url": "https://example.org/lead"}
        rechecked = []

        def converse(client, budget, task, model=ai_pass.MODEL, **kwargs):
            if "LEAD:" in task:   # a lead and a sweep verdict that name tracked rows not being re-checked
                return [verdict("reject", {"grant_id": "bystander"}, reason="Already tracked.")], set(), []
            if "Discovery sweep" in task:
                return [verdict("reject", {"grant_id": "quiet"}, reason="Already tracked.")], set(), []
            gid = json.loads(task.split("ROW:\n", 1)[1])["grant_id"]
            rechecked.append(gid)
            if gid == "errors":
                raise FakeAPIError("overloaded")
            if gid == "silent":
                return [], set(), []
            if gid == "answers-for-another":
                return [verdict("update", {"grant_id": "bystander"})], {SOURCE}, [MARKDOWN_PAGE]
            return [verdict("update", {"grant_id": gid})], {SOURCE}, [MARKDOWN_PAGE]

        with tempfile.TemporaryDirectory() as tmp:
            grants, leads = Path(tmp) / "grants.json", Path(tmp) / "leads.json"
            grants.write_text(json.dumps({"rows": rows}), encoding="utf-8")
            leads.write_text(json.dumps({"leads": [lead]}), encoding="utf-8")
            with mock.patch.object(ai_pass, "GRANTS", grants), mock.patch.object(ai_pass, "LEADS", leads), \
                    mock.patch.object(ai_pass, "FLAGS", Path(tmp) / "row_flags.json"), \
                    mock.patch.object(ai_pass, "converse", side_effect=converse), \
                    mock.patch.object(ai_pass.runlog, "record") as record, \
                    mock.patch.dict(sys.modules, {"anthropic": fake_anthropic()}), \
                    mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "placeholder, never sent"}), \
                    mock.patch.object(sys, "argv", ["ai_pass.py", "--today", "2026-12-23", "--max-usd", "8"]), \
                    contextlib.redirect_stdout(io.StringIO()):
                ai_pass.main()
            stored = {r["grant_id"]: r for r in json.loads(grants.read_text(encoding="utf-8"))["rows"]}

        self.assertEqual(rechecked, ["errors", "silent", "answers-for-another", "answered"])
        self.assertEqual({gid: (r.get("recheck_tried"), r["last_verified"]) for gid, r in stored.items()}, {
            "errors": ("2026-12-23", "2026-11-24"),
            "silent": ("2026-12-23", "2026-11-24"),
            "answers-for-another": ("2026-12-23", "2026-11-24"),
            "answered": (None, "2026-12-23"),
            "bystander": (None, "2026-12-23"),
            "quiet": (None, "2026-12-20"),
        })
        self.assertEqual(record.call_args.kwargs["errors"], 1)

    def test_an_unexpected_error_in_any_conversation_is_counted_and_the_pass_goes_on(self):
        # The backstop in main(): a conversation that raises something other than an API error (here from
        # converse) is logged and counted as an error; the lead or re-checked row is stamped and saved, and
        # the rest of the pass still runs.
        rows = [tracked_row(grant_id=gid, path="Direct", last_verified="2026-11-24", next_check="2026-12-01")
                for gid in ("crashes", "answered")]
        leads = [{"key": "lead-crashes", "title": "A lead", "status": "new", "url": "https://example.org/a"},
                 {"key": "lead-ok", "title": "Another lead", "status": "new", "url": "https://example.org/b"}]
        sweeps = []

        def converse(client, budget, task, model=ai_pass.MODEL, **kwargs):
            budget.spent += 0.156   # nine conversations: two leads, two re-checks, five states
            if "LEAD:" in task:
                if "lead-crashes" in task:
                    raise KeyError("content")
                return [verdict("reject", {}, reason="Not for providers.")], set(), []
            if "Discovery sweep" in task:
                sweeps.append(task)
                if len(sweeps) == 1:
                    raise TypeError("'NoneType' object is not iterable")
                return [], set(), []
            gid = json.loads(task.split("ROW:\n", 1)[1])["grant_id"]
            if gid == "crashes":
                raise ValueError("bad block")
            return [verdict("update", {"grant_id": gid})], {SOURCE}, [MARKDOWN_PAGE]

        with tempfile.TemporaryDirectory() as tmp:
            grants, leads_file = Path(tmp) / "grants.json", Path(tmp) / "leads.json"
            grants.write_text(json.dumps({"rows": rows}), encoding="utf-8")
            leads_file.write_text(json.dumps({"leads": leads}), encoding="utf-8")
            with mock.patch.object(ai_pass, "GRANTS", grants), mock.patch.object(ai_pass, "LEADS", leads_file), \
                    mock.patch.object(ai_pass, "FLAGS", Path(tmp) / "row_flags.json"), \
                    mock.patch.object(ai_pass, "converse", side_effect=converse), \
                    mock.patch.object(ai_pass.runlog, "record") as record, \
                    mock.patch.dict(sys.modules, {"anthropic": fake_anthropic()}), \
                    mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "placeholder, never sent"}), \
                    mock.patch.object(sys, "argv", ["ai_pass.py", "--today", "2026-12-23", "--max-usd", "8"]), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                ai_pass.main()
            stored = {r["grant_id"]: r for r in json.loads(grants.read_text(encoding="utf-8"))["rows"]}
            stored_leads = {l["key"]: l for l in json.loads(leads_file.read_text(encoding="utf-8"))["leads"]}

        self.assertEqual(len(sweeps), ai_pass.STATES_PER_WEEK)   # the sweep went on after its first state failed
        self.assertEqual({gid: (r.get("recheck_tried"), r["last_verified"]) for gid, r in stored.items()},
                         {"crashes": ("2026-12-23", "2026-11-24"), "answered": (None, "2026-12-23")})
        self.assertEqual({k: (l.get("ai_checked"), l["status"]) for k, l in stored_leads.items()},
                         {"lead-crashes": ("2026-12-23", "new"), "lead-ok": ("2026-12-23", "rejected")})
        self.assertEqual(record.call_args.args[:2], ("ai_pass", "partial"))
        self.assertEqual(record.call_args.kwargs["errors"], 3)
        self.assertEqual(record.call_args.kwargs["cost_cents"], 140)   # 9 x $0.156, what the 30-day limit adds up
        printed = out.getvalue()
        for line in ("lead lead-crashes: unexpected KeyError: 'content'",
                     "recheck crashes: unexpected ValueError: bad block",
                     "unexpected TypeError: 'NoneType' object is not iterable"):
            with self.subTest(line=line):
                self.assertIn(line, printed)

    def test_the_run_stamp_counts_details_kept_and_dropped_and_cut_offs(self):
        rows = [tracked_row(grant_id="due", path="Direct", last_verified="2026-11-24", next_check="2026-12-01")]
        names = []

        def converse(client, budget, task, model=ai_pass.MODEL, log=None, name=None, stats=None):
            names.append(name)
            if "ROW:" not in task:
                return [], set(), []
            stats["cut_off"] += 2   # as converse counts them
            log += [f"{name}: requirements_checked false, its notice was not read"] * 9 + [f"{name}: answer cut off at max_tokens"]
            patch = {"grant_id": "due", **applicant_details(),
                     "application_status": "open", "status_quote": "Applications are taken by invitation only."}
            return [verdict("update", patch)], set(), [MARKDOWN_PAGE]

        with tempfile.TemporaryDirectory() as tmp:
            grants, leads_file = Path(tmp) / "grants.json", Path(tmp) / "leads.json"
            grants.write_text(json.dumps({"rows": rows}), encoding="utf-8")
            leads_file.write_text(json.dumps({"leads": [{"key": "lead-1", "title": "A lead", "status": "new",
                                                          "url": "https://example.org/lead"}]}), encoding="utf-8")
            with mock.patch.object(ai_pass, "GRANTS", grants), mock.patch.object(ai_pass, "LEADS", leads_file), \
                    mock.patch.object(ai_pass, "FLAGS", Path(tmp) / "row_flags.json"), \
                    mock.patch.object(ai_pass, "converse", side_effect=converse), \
                    mock.patch.object(ai_pass.runlog, "record") as record, \
                    mock.patch.dict(sys.modules, {"anthropic": fake_anthropic()}), \
                    mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "placeholder, never sent"}), \
                    mock.patch.object(sys, "argv", ["ai_pass.py", "--today", "2026-12-23", "--max-usd", "8",
                                                    "--sweep-states", "1"]), \
                    contextlib.redirect_stdout(io.StringIO()):
                ai_pass.main()

        self.assertEqual(names[:2], ["lead lead-1", "recheck due"])
        self.assertTrue(names[2].startswith("sweep "))
        counts = record.call_args.kwargs
        self.assertEqual((counts["details_kept"], counts["details_dropped"], counts["cut_off"]), (3, 2, 2))
        self.assertIn("recheck due: answer cut off at max_tokens", counts["note"])

    def test_the_run_note_names_what_changed_before_the_lists_that_are_not_complete(self):
        unread = [f"row-{n}: {mark}_checked false, its notice was not read (none recorded)" for n in range(4) for mark in ("requirements", "milestones")]
        note = ai_pass.for_the_note([*unread, "refused row-9: deadline 2027-03-15 not found on any fetched page"])
        self.assertTrue(note.startswith("refused row-9: "), note)
        self.assertEqual(note.count(" | "), 5)

    def test_the_weekly_check_lets_another_page_take_the_place_of_a_dead_notice(self):
        gone = "https://example.org/gone.pdf"
        failed = {"url": gone, "error": "HTTP 404", "last": "2026-12-23"}
        for dead, notice in (({}, gone), ({"due": {**failed, "since": "2026-12-22"}}, gone), ({"due": {**failed, "since": "2026-12-21"}}, SOURCE)):
            with self.subTest(dead=dead), tempfile.TemporaryDirectory() as tmp:
                grants = Path(tmp) / "grants.json"
                grants.write_text(json.dumps({"rows": [tracked_row(grant_id="due", nofo_url=gone, last_verified="2026-11-24",
                                                                   next_check="2026-12-01")]}), encoding="utf-8")
                (Path(tmp) / "dead_links.json").write_text(json.dumps(dead), encoding="utf-8")
                answer = ([verdict("update", {"grant_id": "due", "nofo_url": SOURCE})], {SOURCE}, [ai_pass.Page(MARKDOWN_PAGE, [SOURCE])])
                with mock.patch.object(ai_pass, "GRANTS", grants), mock.patch.object(ai_pass, "LEADS", Path(tmp) / "leads.json"), \
                        mock.patch.object(ai_pass, "FLAGS", Path(tmp) / "row_flags.json"), \
                        mock.patch.object(ai_pass, "DEAD", Path(tmp) / "dead_links.json"), \
                        mock.patch.object(ai_pass, "converse", return_value=answer), \
                        mock.patch.object(ai_pass.runlog, "record"), \
                        mock.patch.dict(sys.modules, {"anthropic": fake_anthropic()}), \
                        mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "placeholder, never sent"}), \
                        mock.patch.object(sys, "argv", ["ai_pass.py", "--today", "2026-12-23", "--sweep-states", "0"]), \
                        contextlib.redirect_stdout(io.StringIO()):
                    ai_pass.main()
                self.assertEqual(json.loads(grants.read_text(encoding="utf-8"))["rows"][0]["nofo_url"], notice)

    def test_leads_leave_money_for_the_rechecks(self):
        self.assertEqual((ai_pass.SWEEP_RESERVE, ai_pass.RECHECK_RESERVE), (4.0, 1.5))
        rows = [tracked_row(grant_id=f"due-{n}", path="Direct", last_verified="2026-11-24", next_check="2026-12-01")
                for n in range(3)]
        leads = [{"key": f"lead-{n}", "title": "A lead", "status": "new", "url": f"https://example.org/{n}"}
                 for n in range(6)]
        calls = []

        def converse(client, budget, task, model=ai_pass.MODEL, **kwargs):
            # Every conversation costs $1, counted by the budget class: 0.5M input tokens at Sonnet's $2/M.
            budget.add(SimpleNamespace(input_tokens=500_000, output_tokens=0), "claude-sonnet-5-5")
            calls.append(("lead" if "LEAD:" in task else "sweep" if "Discovery sweep" in task else "recheck",
                          round(budget.left, 2)))
            return [], set(), []

        with tempfile.TemporaryDirectory() as tmp:
            grants, leads_file = Path(tmp) / "grants.json", Path(tmp) / "leads.json"
            grants.write_text(json.dumps({"rows": rows}), encoding="utf-8")
            leads_file.write_text(json.dumps({"leads": leads}), encoding="utf-8")
            with mock.patch.object(ai_pass, "GRANTS", grants), mock.patch.object(ai_pass, "LEADS", leads_file), \
                    mock.patch.object(ai_pass, "FLAGS", Path(tmp) / "row_flags.json"), \
                    mock.patch.object(ai_pass, "converse", side_effect=converse), \
                    mock.patch.object(ai_pass.runlog, "record"), \
                    mock.patch.dict(sys.modules, {"anthropic": fake_anthropic()}), \
                    mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "placeholder, never sent"}), \
                    mock.patch.object(sys, "argv", ["ai_pass.py", "--today", "2026-12-23", "--max-usd", "8"]), \
                    contextlib.redirect_stdout(io.StringIO()):
                ai_pass.main()

        # Leads stop once $5.50 or less is left; re-checks go on to $4; the sweep spends the rest.
        self.assertEqual(calls, [("lead", 7.0), ("lead", 6.0), ("lead", 5.0), ("recheck", 4.0),
                                 ("sweep", 3.0), ("sweep", 2.0), ("sweep", 1.0), ("sweep", 0.0)])

    def test_the_data_files_are_written_with_unix_line_endings(self):
        rows = [tracked_row(grant_id="due", path="Direct", last_verified="2026-11-24", next_check="2026-12-01")]
        lead = {"key": "lead-1", "title": "A lead", "status": "new", "url": "https://example.org/lead"}
        for stop in (False, True):   # the final write, and the checkpoint a stopped run leaves
            with self.subTest(stopped_in_the_sweep=stop):
                def converse(client, budget, task, model=ai_pass.MODEL, **kwargs):
                    if stop and "Discovery sweep" in task:
                        raise RunStopped("stopped")
                    return [verdict("reject", {}, reason="Not for providers.")], set(), []

                with tempfile.TemporaryDirectory() as tmp:
                    grants, leads_file = Path(tmp) / "grants.json", Path(tmp) / "leads.json"
                    grants.write_bytes(json.dumps({"rows": rows}).encode("utf-8"))
                    leads_file.write_bytes(json.dumps({"leads": [lead]}).encode("utf-8"))
                    with mock.patch.object(ai_pass, "GRANTS", grants), \
                            mock.patch.object(ai_pass, "LEADS", leads_file), \
                            mock.patch.object(ai_pass, "FLAGS", Path(tmp) / "row_flags.json"), \
                            mock.patch.object(ai_pass, "converse", side_effect=converse), \
                            mock.patch.object(ai_pass.runlog, "record"), \
                            mock.patch.dict(sys.modules, {"anthropic": fake_anthropic()}), \
                            mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "placeholder, never sent"}), \
                            mock.patch.object(sys, "argv", ["ai_pass.py", "--today", "2026-12-23"]), \
                            contextlib.redirect_stdout(io.StringIO()):
                        try:
                            ai_pass.main()
                        except RunStopped:
                            self.assertTrue(stop)
                    for path in (grants, leads_file):
                        data = path.read_bytes()
                        self.assertGreater(data.count(b"\n"), 5, path.name)   # rewritten, indented
                        self.assertNotIn(b"\r", data, path.name)
                    self.assertEqual(json.loads(leads_file.read_bytes())["leads"][0]["ai_checked"], "2026-12-23")

    def test_a_failed_recheck_is_marked_once_a_later_one_is_answered_and_an_outage_marks_none(self):
        # First the run is stopped in the sweep, before anything else is saved: the mark must already be in the
        # file. (The stop is a BaseException, which the backstop in main() does not catch, as a killed job
        # would be.) Then it ends normally, and the last save must not mark the rows an outage cut off.
        for stopped in (True, False):
            rows = [tracked_row(grant_id=gid, path="Direct", last_verified="2026-11-24", next_check="2026-12-01")
                    for gid in ("errors", "answered", "cut-off", "cut-off-too")]

            def converse(client, budget, task, model=ai_pass.MODEL, **kwargs):
                if "Discovery sweep" in task:
                    if stopped:
                        raise RunStopped("the run crashed")
                    return [], set(), []
                gid = json.loads(task.split("ROW:\n", 1)[1])["grant_id"]
                if gid != "answered":
                    raise FakeAPIError("overloaded")
                return [verdict("update", {"grant_id": gid})], {SOURCE}, [MARKDOWN_PAGE]

            with self.subTest(stopped=stopped), tempfile.TemporaryDirectory() as tmp:
                grants, leads = Path(tmp) / "grants.json", Path(tmp) / "leads.json"
                grants.write_text(json.dumps({"rows": rows}), encoding="utf-8")
                leads.write_text(json.dumps({"leads": []}), encoding="utf-8")
                with mock.patch.object(ai_pass, "GRANTS", grants), mock.patch.object(ai_pass, "LEADS", leads), \
                        mock.patch.object(ai_pass, "FLAGS", Path(tmp) / "row_flags.json"), \
                        mock.patch.object(ai_pass, "converse", side_effect=converse), \
                        mock.patch.object(ai_pass.runlog, "record"), \
                        mock.patch.dict(sys.modules, {"anthropic": fake_anthropic()}), \
                        mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "placeholder, never sent"}), \
                        mock.patch.object(sys, "argv", ["ai_pass.py", "--today", "2026-12-23", "--max-usd", "8"]), \
                        contextlib.redirect_stdout(io.StringIO()):
                    with (self.assertRaisesRegex(RunStopped, "the run crashed") if stopped
                          else contextlib.nullcontext()):
                        ai_pass.main()
                stored = json.loads(grants.read_text(encoding="utf-8"))["rows"]
                self.assertEqual([(r["grant_id"], r.get("recheck_tried"), r["last_verified"]) for r in stored], [
                    ("errors", "2026-12-23", "2026-11-24"), ("answered", None, "2026-12-23"),
                    ("cut-off", None, "2026-11-24"), ("cut-off-too", None, "2026-11-24")])


if __name__ == "__main__":
    unittest.main()
