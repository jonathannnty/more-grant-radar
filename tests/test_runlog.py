"""scripts/runlog.py: what the paid checks have cost, read back from their run stamps."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import runlog  # noqa: E402

NOW = datetime(2027, 1, 31, 12, tzinfo=timezone.utc)


def stamp(phase, ts, **counts):
    return {"phase": phase, "ts": ts, "status": "ok", "note": "", "counts": counts}


class SpentTests(unittest.TestCase):
    def test_the_sum_covers_every_paid_check_in_the_window_and_nothing_older(self):
        runs = [
            stamp("ai_pass", "2027-01-01T11:59:59Z", cost_cents=800),      # one second too old
            stamp("ai_pass", "2027-01-01T12:00:00Z", cost_cents=473),
            stamp("ai_pass", "2027-01-08T12:00:00Z"),                      # from before the cost was recorded
            stamp("daily_recheck", "2027-01-30T12:00:00Z", cost_cents=31),
            stamp("notify", "2027-01-30T12:05:00Z", sent=1),
            stamp("ai_pass", "not a time", cost_cents=900),
        ]
        self.assertEqual(runlog.spent_cents(30, now=NOW, runs=runs), 504)
        self.assertEqual(runlog.spent_cents(30, now=NOW, runs=[]), 0)
        self.assertEqual(runlog.spent_cents(30, now=NOW, runs=runs, phase="daily_recheck"), 31)

    def test_the_log_still_holds_a_month_when_the_radar_runs_twice_a_day(self):
        # Ten stamps a run, two runs a day: the first of 30 days is the 600th from the end.
        first = datetime.now(timezone.utc) - timedelta(days=29)
        stamps = [stamp("ai_pass", first.strftime("%Y-%m-%dT%H:%M:%SZ"), cost_cents=473)]
        stamps += [stamp("generate", first.strftime("%Y-%m-%dT%H:%M:%SZ"))] * 598
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "runs.json"
            log.write_text(json.dumps(stamps), encoding="utf-8")
            with mock.patch.object(runlog, "RUNS", log):
                runlog.record("generate")
                self.assertEqual(runlog.spent_cents(30), 473)


class StatusTests(unittest.TestCase):
    def test_a_run_did_its_job_when_it_got_at_least_as_much_done_as_went_wrong(self):
        for status, counts, worked in (("ok", {}, True), ("partial", {"updated": 1, "rejected": 1, "errors": 2}, True),
                                       ("partial", {"updated": 1, "errors": 2}, False), ("error", {}, False),
                                       ("skipped", {}, False), ("behind", {"updated": 6}, False)):
            with self.subTest(status, **counts):
                self.assertEqual(runlog.worked({"status": status, "counts": counts}), worked)

    def test_a_run_that_reports_a_page_falling_behind_is_a_completed_run(self):
        run = {**stamp("daily_recheck", "2027-01-31T11:00:00Z"), "status": "behind"}
        self.assertFalse(runlog.is_due("daily_recheck", 14, now=NOW, runs=[run]))


if __name__ == "__main__":
    unittest.main()
