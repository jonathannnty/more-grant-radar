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
        self.assertEqual([r["source_url"] for r in row["requirements"]], [other, SOURCE, SOURCE])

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
        **changes)


class StaleDetailTests(unittest.TestCase):
    def setUp(self):
        self.saved_today = ai_pass.TODAY_ISO[0]
        ai_pass.TODAY_ISO[0] = TODAY.isoformat()

    def tearDown(self):
        ai_pass.TODAY_ISO[0] = self.saved_today

    def update(self, patch, cur=None, texts=(MARKDOWN_PAGE,)):
        """Apply one update verdict to a source holding `cur` (default checked_row()); return the stored row."""
        src = {"rows": [cur if cur is not None else checked_row()]}
        log = []
        result = ai_pass.apply_verdicts(src, [verdict("update", patch)], set(), {SOURCE}, list(texts), TODAY, log)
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
                self.assertNotIn(key, row)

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
        self.assertGone(row, ("requirements", "requirements_checked", "service_areas", "service_area_label",
                              "service_area_quote", "details_checked_on"))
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
                for group_triggers, keys in groups:
                    if field in group_triggers:
                        self.assertGone(row, keys)
                    else:
                        self.assertKept(row, keys)
                self.assertNotIn("details_checked_on", row)

    def test_check_date_is_not_refreshed_by_checks_that_do_not_re_read_the_lists(self):
        # A full check on 2026-11-01, then three checks that send only the applicant and status details,
        # against a page that no longer carries the requirement or the letter of intent.
        src = {"rows": [tracked_row(deadline="2027-03-15", evidence={"deadline_quote": DEADLINE_QUOTE})]}
        full = {"grant_id": "example", **applicant_details(), **status_details(), **list_details()}
        log = []
        ai_pass.apply_verdicts(src, [verdict("update", full)], set(), {SOURCE}, [MARKDOWN_PAGE], date(2026, 11, 1),
                               log)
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
        cur = tracked_row(deadline="2027-03-15", evidence={"deadline_quote": DEADLINE_QUOTE},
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
                                                                "status_quote"})
        self.assertNotIn("details_checked_on", merged)


RECHECK_DAY = date(2026, 12, 23)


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
                src = {"rows": [tracked_row(path="Direct", deadline="2027-03-15",
                                            evidence={"deadline_quote": DEADLINE_QUOTE})]}
                log = []
                result = ai_pass.apply_verdicts(src, [verdict("update", {"grant_id": "example", **sent})], set(),
                                                {SOURCE}, [MARKDOWN_PAGE], TODAY, log)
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
                self.assertEqual(log, [refusal])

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
            for new, stored in ((moved, moved), (moved + "/", moved + "/"), (unopened, tracked_row().get(field))):
                with self.subTest(field, new=new):
                    src = {"rows": [tracked_row()]}
                    log = []
                    patch = {"grant_id": "example", other: SOURCE, field: new}
                    result = ai_pass.apply_verdicts(src, [verdict("update", patch)], {SOURCE, moved}, {SOURCE},
                                                    [MARKDOWN_PAGE], TODAY, log, recheck="example")
                    self.assertEqual((result["updated"], src["rows"][0].get(field)), (["example"], stored))
                    self.assertEqual(any("was not opened" in line for line in log), new == unopened)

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
            log.append(f"{name}: answer cut off at max_tokens")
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
