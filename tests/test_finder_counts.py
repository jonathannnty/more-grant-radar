"""scripts/finder_counts.py: what the public finder lists, counted only from what is recorded."""
import hashlib
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import finder_counts  # noqa: E402
from test_public_grants import build_site, dashboard_data, grant  # noqa: E402

TODAY = date(2026, 12, 9)


def row(grant_id="example", **changes):
    return {**grant(grant_id, "Line-item"), "deadline": None, **changes}


class TimingTests(unittest.TestCase):
    def test_a_deadline_today_or_later_is_upcoming(self):
        self.assertEqual(finder_counts.timing(row(deadline="2026-12-09"), TODAY), "upcoming")
        self.assertEqual(finder_counts.timing(row(deadline="2027-01-04"), TODAY), "upcoming")

    def test_a_deadline_that_has_passed_is_not_upcoming(self):
        self.assertEqual(finder_counts.timing(row(deadline="2026-12-08"), TODAY), "passed")

    def test_rolling_is_read_from_the_name_the_summary_or_the_funders_words(self):
        for changes in ({"name": "County settlement fund (rolling, quarterly awards)"},
                        {"provider_summary": "Rolling city grants for treatment and training."},
                        {"application_status": "open", "status_quote": "Applications are accepted on a rolling basis."}):
            with self.subTest(changes=changes):
                self.assertEqual(finder_counts.timing(row(**changes), TODAY), "rolling")

    def test_rolling_is_never_read_from_the_teams_notes(self):
        changes = {"notes": "The tracker's 'rolling' label is wrong for this year", "heart": "Rolling money"}
        self.assertEqual(finder_counts.timing(row(**changes), TODAY), "watch")

    def test_other_words_that_hold_rolling_do_not_count(self):
        self.assertEqual(finder_counts.timing(row(provider_summary="Pays for enrolling and controlling."), TODAY), "watch")

    def test_a_grant_with_a_deadline_is_counted_under_it_even_when_its_name_says_rolling(self):
        changes = {"name": "Settlement funds, quarter 2 (quarterly, rolling)", "deadline": "2027-01-30"}
        self.assertEqual(finder_counts.timing(row(**changes), TODAY), "upcoming")

    def test_a_recorded_status_that_is_not_open_wins_over_the_word_rolling(self):
        for status in ("watch", "announced", "closed"):
            with self.subTest(status=status):
                self.assertEqual(finder_counts.timing(row(name="Fund (rolling)", application_status=status), TODAY), "watch")

    def test_a_grant_with_no_date_at_all_is_watch(self):
        self.assertEqual(finder_counts.timing(row(cycle_watch="2027-02-01"), TODAY), "watch")
        self.assertEqual(finder_counts.timing(row(), TODAY), "watch")


class NonprofitTests(unittest.TestCase):
    def test_yes_only_when_the_recorded_types_include_nonprofit(self):
        self.assertEqual(finder_counts.nonprofit(row(applicant_types=["government", "nonprofit"])), "yes")
        self.assertEqual(finder_counts.nonprofit(row(applicant_types=["nonprofit"], applicant_types_complete=True)), "yes")

    def test_no_only_when_a_complete_recorded_list_leaves_nonprofit_out(self):
        self.assertEqual(finder_counts.nonprofit(row(applicant_types=["government"], applicant_types_complete=True)), "no")

    def test_an_incomplete_list_without_nonprofit_is_not_yet_confirmed(self):
        self.assertEqual(finder_counts.nonprofit(row(applicant_types=["government"], applicant_types_complete=False)), "not yet confirmed")
        self.assertEqual(finder_counts.nonprofit(row(applicant_types=["government"])), "not yet confirmed")

    def test_nothing_but_the_recorded_types_counts(self):
        for changes in ({}, {"applicant_types": []}, {"applicant_types": None, "applicant_types_complete": True},
                        {"eligibility": "501(c)(3) nonprofits may apply", "provider_summary": "For nonprofit applicants."}):
            with self.subTest(changes=changes):
                self.assertEqual(finder_counts.nonprofit(row(**changes)), "not yet confirmed")


class ReportTests(unittest.TestCase):
    rows = [row("due", deadline="2027-01-04", applicant_types=["nonprofit"]),
            row("late", deadline="2026-12-01"),
            row("rolls", name="County fund (rolling)", applicant_types=["government"], applicant_types_complete=True),
            row("waits", cycle_watch="2027-02-01"),
            {**row("not-for-providers"), "path": "Direct"},
            row("invalid", heart="")]

    def report(self, *options):
        return finder_counts.report(self.rows, TODAY, *options)

    def test_it_leaves_out_what_the_finder_leaves_out(self):
        self.assertEqual([r["grant_id"] for r in finder_counts.finder_rows(self.rows, TODAY)], ["due", "rolls", "waits"])

    def test_every_group_is_reported_with_its_number(self):
        lines = [line.strip() for line in self.report().splitlines()]
        for expected in ("3  grants listed", "1  with an upcoming deadline", "1  rolling, with no closing date",
                         "1  to watch, or with no date", "1  yes, recorded", "1  no, recorded", "1  not yet confirmed"):
            self.assertIn(expected, [re.sub(r"\s{2,}", "  ", line) for line in lines])

    def test_it_says_which_grants_it_counts(self):
        # The date only moves the calendar. The grants are the ones recorded now, so an old date does not
        # show what the finder listed then.
        self.assertEqual(self.report().splitlines()[0],
                         "Public grant finder on 2026-12-09, counted from the grants recorded now")

    def test_the_nonprofit_answer_does_not_read_as_open_now(self):
        self.assertIn("\nNonprofit-eligible, whether or not the round is open\n", self.report())

    def test_the_groups_add_up_to_the_total(self):
        kept_after_its_deadline = row("award-follow-up", deadline="2026-12-01", award_date="2026-12-05",
                                      subcontract_path="Name MORE in the award")
        rows = self.rows + [kept_after_its_deadline]
        self.assertEqual(len(finder_counts.finder_rows(rows, TODAY)), 4)
        numbers = [int(n) for n in re.findall(r"^\s*(\d+)  ", finder_counts.report(rows, TODAY), re.MULTILINE)]
        total, timing, nonprofit = numbers[0], numbers[1:-3], numbers[-3:]
        self.assertEqual(sum(timing), total)
        self.assertEqual(sum(nonprofit), total)
        self.assertIn("1  past its deadline, still listed", re.sub(r" {2,}", "  ", finder_counts.report(rows, TODAY)))

    def test_the_list_option_names_the_grants_in_each_group(self):
        self.assertNotIn("rolls", self.report())
        text = self.report(True)
        self.assertRegex(text, r"rolling, with no closing date\n\s+rolls\n")
        self.assertRegex(text, r"not yet confirmed\n\s+waits")


class CommandTests(unittest.TestCase):
    def test_it_counts_what_the_built_finder_lists_and_changes_no_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(build_site(root).returncode, 0)

            def files():
                return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(root.rglob("*")) if p.is_file()}
            before = files()
            result = subprocess.run([sys.executable, "-B", "scripts/finder_counts.py", "--today", "2026-12-09"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(files(), before)
            listed = dashboard_data((root / "docs/providers/index.html").read_text(encoding="utf-8"))["rows"]
            self.assertRegex(result.stdout, rf"(?m)^\s*{len(listed)}  grants listed$")


if __name__ == "__main__":
    unittest.main()
