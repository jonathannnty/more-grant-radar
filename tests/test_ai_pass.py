import copy
import json
import sys
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

SOURCE = "https://example.org/grant"
TODAY = date(2026, 12, 22)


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


if __name__ == "__main__":
    unittest.main()
