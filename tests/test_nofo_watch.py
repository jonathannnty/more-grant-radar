"""scripts/nofo_watch.py: what the daily page watcher records about a grant's page, run on a throwaway data folder."""
import contextlib
import io
import json
import socket
import sys
import tempfile
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import nofo_watch  # noqa: E402
import runlog  # noqa: E402

PAGE = "https://example.org/grant"
NEW_PAGE = "https://example.org/grant-2027"


def http_error(code):
    error = urllib.error.HTTPError(PAGE, code, "", None, None)
    error.close()   # it holds a file, which the watcher never reads
    return error


class WatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "data").mkdir()
        self.link(PAGE)

    def link(self, url, grant_id="example", **fields):
        """The tracked list becomes one grant whose page is `url`."""
        rows = [{"grant_id": grant_id, "name": "Example grant", "source_url": url, **fields}]
        (self.root / "data/grants.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")

    def watch(self, day, answer):
        """One daily run on `day`. `answer` is the page's text, or the exception its request raises."""
        class Day(date):
            @classmethod
            def today(cls):
                return cls.fromisoformat(day)

        def fetch(url):
            if isinstance(answer, Exception):
                raise answer
            return answer

        data = self.root / "data"
        with mock.patch.object(nofo_watch, "ROOT", self.root), \
                mock.patch.object(nofo_watch, "SNAP", data / "nofo_snapshots.json"), \
                mock.patch.object(runlog, "RUNS", data / "runs.json"), \
                mock.patch.object(nofo_watch, "fetch", fetch), \
                mock.patch.object(nofo_watch, "date", Day), \
                mock.patch.object(sys, "argv", ["nofo_watch.py", "--update"]), \
                contextlib.redirect_stdout(io.StringIO()):
            nofo_watch.main()

    def read(self, name):
        return json.loads((self.root / "data" / name).read_text(encoding="utf-8"))

    def test_a_page_that_is_gone_is_recorded_from_its_first_day_to_its_latest(self):
        unknown_host = urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))
        for answer, why in ((http_error(404), "HTTP 404"), (http_error(410), "HTTP 410"),
                            (unknown_host, "no such site")):
            with self.subTest(why):
                self.watch("2027-01-03", "a page that still answers")
                self.watch("2027-01-04", answer)
                self.watch("2027-01-05", answer)
                self.assertEqual(self.read("dead_links.json"), {
                    "example": {"url": PAGE, "error": why, "since": "2027-01-04", "last": "2027-01-05"}})
                self.assertEqual(self.read("runs.json")[-1]["counts"]["dead_links"], 1)

    def test_a_page_that_refuses_scripts_or_is_slow_is_not_recorded(self):
        for answer in (http_error(401), http_error(403), http_error(429), http_error(500), http_error(503),
                       TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out")),
                       ConnectionResetError("reset")):
            with self.subTest(repr(answer)):
                self.watch("2027-01-04", answer)
                self.assertEqual(self.read("dead_links.json"), {})
                self.assertEqual(self.read("runs.json")[-1]["counts"]["unreachable"], 1)

    def test_a_timeout_neither_confirms_nor_clears_the_record(self):
        self.watch("2027-01-04", http_error(404))
        self.watch("2027-01-05", TimeoutError("timed out"))
        self.assertEqual(self.read("dead_links.json")["example"]["last"], "2027-01-04")
        self.watch("2027-01-06", http_error(404))
        entry = self.read("dead_links.json")["example"]
        self.assertEqual((entry["since"], entry["last"]), ("2027-01-04", "2027-01-06"))

    def test_an_answer_clears_the_record(self):
        self.watch("2027-01-04", http_error(404))
        self.watch("2027-01-05", "the page is back")
        self.assertEqual(self.read("dead_links.json"), {})

    def test_a_corrected_link_starts_its_own_record(self):
        self.watch("2027-01-04", http_error(404))
        self.link(NEW_PAGE)
        self.watch("2027-01-05", TimeoutError("timed out"))
        self.assertEqual(self.read("dead_links.json"), {})
        self.watch("2027-01-06", http_error(404))
        self.assertEqual(self.read("dead_links.json")["example"],
                         {"url": NEW_PAGE, "error": "HTTP 404", "since": "2027-01-06", "last": "2027-01-06"})

    def test_a_grant_that_left_the_list_is_dropped_from_the_record(self):
        self.watch("2027-01-04", http_error(404))
        self.link(PAGE, grant_id="another")
        self.watch("2027-01-05", "a page that answers")
        self.assertEqual(self.read("dead_links.json"), {})

    def test_a_new_date_on_the_same_page_is_flagged(self):
        self.watch("2027-01-04", "applications are due january 5, 2027")
        self.watch("2027-01-05", "applications are now due february 9, 2027")
        self.assertEqual(self.read("row_flags.json"), {
            "example": {"date": "2027-01-05", "added_dates": ["february 9, 2027"], "url": PAGE}})

    def test_a_flag_keeps_the_latest_dates_when_the_page_gained_more_than_it_holds(self):
        posted = ", ".join(f"posted december {n}, 2026" for n in range(1, 9))
        self.watch("2027-01-04", "nothing yet")
        self.watch("2027-01-05", f"{posted}, applications are due february 9, 2027, questions by 1/20/2027")
        self.assertEqual(self.read("row_flags.json")["example"]["added_dates"], [
            "february 9, 2027", "1/20/2027", "december 8, 2026", "december 7, 2026", "december 6, 2026",
            "december 5, 2026"])

    def test_a_second_change_keeps_the_dates_of_the_first_until_the_grant_is_read(self):
        first = "applications are due february 9, 2027"
        for read, dates in ((None, ["february 9, 2027", "january 6, 2027"]), ("2027-01-05", ["january 6, 2027"])):
            with self.subTest(read=read):
                self.link(PAGE)
                self.watch("2027-01-04", "nothing yet")
                self.watch("2027-01-05", first)
                self.link(PAGE, last_verified="2027-01-01", recheck_tried=read)
                self.watch("2027-01-06", first + ", other news: posted january 6, 2027")
                self.assertEqual(self.read("row_flags.json")["example"], {
                    "date": "2027-01-06", "added_dates": dates, "url": PAGE})

    def test_a_date_that_left_the_page_leaves_the_flag(self):
        self.watch("2027-01-04", "nothing yet")
        self.watch("2027-01-05", "applications are due february 9, 2027")
        self.watch("2027-01-06", "applications are due march 1, 2027")
        self.assertEqual(self.read("row_flags.json")["example"]["added_dates"], ["march 1, 2027"])

    def test_a_corrected_link_is_a_new_baseline_and_not_a_changed_page(self):
        self.watch("2027-01-04", "applications are due january 5, 2027")
        self.link(NEW_PAGE)
        self.watch("2027-01-05", "the next round is due march 1, 2027")
        self.assertEqual(self.read("row_flags.json"), {})
        self.watch("2027-01-06", "the next round is due march 1, 2027, and opens april 2, 2027")
        self.assertEqual(self.read("row_flags.json")["example"]["added_dates"], ["april 2, 2027"])


if __name__ == "__main__":
    unittest.main()
