"""scripts/daily_recheck.py: which grants of the customer page are read again each day, and what one run does."""
import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import ai_pass  # noqa: E402
import daily_recheck  # noqa: E402
import generate  # noqa: E402
import runlog  # noqa: E402

TODAY = date(2027, 1, 20)
PAGE = "https://example.org/grant"


def ago(days):
    return (TODAY - timedelta(days=days)).isoformat()


def grant(grant_id="example", **changes):
    """A grant on the customer page, read yesterday, with no sign: nothing to do."""
    return {"grant_id": grant_id, "name": "Example grant", "funder": "Example foundation", "channel": "Foundation",
            "state": "US", "path": "Line-item", "likelihood": 2, "heart": "Training budget for clinicians",
            "source_url": PAGE, "last_verified": ago(1), **changes}


def flag(day, *dates):
    return {"date": day, "added_dates": list(dates), "url": PAGE}


def dead(since, last, error="HTTP 404"):
    return {"url": PAGE, "error": error, "since": since, "last": last}


def picked(rows, flags=None, dead_links=None, limit=5):
    return [r["grant_id"] for r, _ in daily_recheck.pick(rows, flags or {}, dead_links or {}, TODAY, limit)]


class SignTests(unittest.TestCase):
    # (sign, the grant's fields, flags, dead links, the day the sign appeared)
    CASES = (
        ("page changed, date to come", {}, {"example": flag(ago(4), "february 15, 2027")}, {}, ago(4)),
        ("dead link", {}, {}, {"example": dead(ago(6), ago(0))}, ago(4)),
        ("look-again date passed", {"cycle_watch": ago(4)}, {}, {}, ago(4)),
        ("closed", {"deadline": ago(5)}, {}, {}, ago(4)),
    )

    def test_each_sign_brings_a_grant_up_until_a_check_has_looked_since_the_day_it_appeared(self):
        for sign, fields, flags, dead_links, day in self.CASES:
            before = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
            for read, expected in (({"last_verified": before}, ["example"]), ({"last_verified": day}, []),
                                   ({"last_verified": before, "recheck_tried": before}, ["example"]),
                                   ({"last_verified": before, "recheck_tried": day}, [])):
                with self.subTest(sign, **read):
                    self.assertEqual(picked([grant(**{**fields, **read})], flags, dead_links), expected)

    def test_a_page_that_gained_only_past_dates_waits_until_a_week_after_the_last_reading(self):
        # They are mostly the posting dates of other news: a site that posts daily would take a reading a day.
        posted = {"example": flag(ago(0), "october 31, 1864")}
        for read, expected in (({"last_verified": ago(6)}, []), ({"last_verified": ago(7)}, ["example"]),
                               ({"last_verified": ago(9), "recheck_tried": ago(6)}, [])):
            with self.subTest(**read):
                self.assertEqual(picked([grant(**read)], posted), expected)
        before = {"example": flag(ago(8), "october 31, 1864")}   # and read since
        self.assertEqual(picked([grant(last_verified=ago(8))], before), [])

    def test_a_date_equal_to_the_day_it_appeared_is_a_posting_date_and_no_round_to_come(self):
        rows = [grant("posted", last_verified=ago(9)), grant("look-again", last_verified=ago(9), cycle_watch=ago(2))]
        for day, order in ((TODAY, ["look-again", "posted"]), (TODAY + timedelta(days=1), ["posted", "look-again"])):
            with self.subTest(day):
                flags = {"posted": flag(ago(0), f"{day:%B} {day.day}, {day.year}".lower())}
                self.assertEqual(picked(rows, flags), order)

    def test_a_link_that_failed_on_two_days_running_is_not_yet_dead(self):
        row = grant(last_verified=ago(10))
        self.assertEqual(picked([row], dead_links={"example": dead(ago(1), ago(0))}), [])
        self.assertEqual(picked([row], dead_links={"example": dead(ago(2), ago(0))}), ["example"])

    def test_a_date_that_is_today_or_later_is_no_sign_except_a_look_again_date(self):
        self.assertEqual(picked([grant(deadline=ago(0)), grant("later", deadline=ago(-9), cycle_watch=ago(-9))]), [])
        self.assertEqual(picked([grant(cycle_watch=ago(0))]), ["example"])

    def test_a_closed_grant_is_looked_at_once_and_only_for_120_days(self):
        self.assertEqual(picked([grant(deadline=ago(120), last_verified=ago(200))]), ["example"])
        self.assertEqual(picked([grant(deadline=ago(121), last_verified=ago(200))]), [])
        self.assertEqual(picked([grant(deadline=ago(100), last_verified=ago(90))]), [])   # read since: not again


class OrderTests(unittest.TestCase):
    def test_signs_come_by_how_much_they_mislead_and_then_the_longest_unread(self):
        rows = [
            grant("unread-22-days", last_verified=ago(22)),
            grant("unread-60-days", last_verified=ago(60)),
            grant("past-dates", last_verified=ago(30)),
            grant("closed", last_verified=ago(30), deadline=ago(2)),
            grant("look-again", last_verified=ago(30), cycle_watch=ago(2)),
            grant("dead-link", last_verified=ago(30)),
            grant("new-round", last_verified=ago(30)),
        ]
        flags = {"past-dates": flag(ago(9), "october 31, 1864"), "new-round": flag(ago(1), "february 15, 2027")}
        self.assertEqual(picked(rows, flags, {"dead-link": dead(ago(8), ago(0))}, limit=9),
                         ["new-round", "dead-link", "look-again", "closed", "past-dates", "unread-60-days",
                          "unread-22-days"])

    def test_the_same_sign_goes_by_the_day_it_appeared_and_then_by_place_in_the_list(self):
        rows = [grant("b", last_verified=ago(30), cycle_watch=ago(3)),
                grant("a", last_verified=ago(30), cycle_watch=ago(3)),
                grant("oldest", last_verified=ago(30), cycle_watch=ago(20))]
        self.assertEqual(picked(rows), ["oldest", "b", "a"])

    def test_a_grant_with_no_sign_rests_for_21_days(self):
        self.assertEqual(picked([grant(last_verified=ago(20))]), [])
        self.assertEqual(picked([grant(last_verified=ago(21))]), ["example"])
        self.assertEqual(picked([grant(last_verified=ago(60), recheck_tried=ago(20))]), [])

    def test_only_grants_of_the_customer_page_are_read(self):
        signs = {"last_verified": ago(30), "cycle_watch": ago(2)}
        rows = [grant(path, path=path, **signs) for path in ("Direct", "Line-item", "Sub", "Direct/Sub")]
        self.assertEqual(picked(rows), ["Line-item", "Sub", "Direct/Sub"])

    def test_a_grant_stays_on_the_page_through_its_award_window(self):
        window = {"subcontract_path": "partner", "award_date": ago(30), "deadline": ago(200), "last_verified": ago(40)}
        self.assertEqual(picked([grant(**window)]), ["example"])
        self.assertEqual(picked([grant(**{**window, "award_date": ago(61)})]), [])

    def test_no_more_than_the_limit(self):
        self.assertEqual(picked([grant(str(n), last_verified=ago(30 + n)) for n in range(9)], limit=5),
                         ["8", "7", "6", "5", "4"])


class ShareTests(unittest.TestCase):
    def test_a_days_share_reads_the_whole_page_in_21_days(self):
        for live, share in ((0, 0), (1, 1), (21, 1), (22, 2), (126, 6), (127, 7), (236, 12)):
            with self.subTest(live=live):
                rows = [grant(str(n)) for n in range(live)]
                rows += [grant("direct", path="Direct"), grant("closed", deadline=ago(1))]   # not on the page
                self.assertEqual(daily_recheck.days_share(rows, TODAY), share)

    def test_a_grant_is_on_the_page_through_its_last_day(self):
        self.assertTrue(daily_recheck.on_page(grant(deadline=ago(0)), TODAY))
        self.assertFalse(daily_recheck.on_page(grant(deadline=ago(1)), TODAY))


class ReasonTests(unittest.TestCase):
    def reason(self, row, flags=None, dead_links=None):
        [(_, why)] = daily_recheck.pick([row], flags or {}, dead_links or {}, TODAY, 5)
        return why

    def test_the_reader_is_told_every_sign(self):
        row = grant(last_verified=ago(30), cycle_watch=ago(2), deadline=ago(3))
        why = self.reason(row, {"example": flag(ago(4), "february 15, 2027")}, {"example": dead(ago(6), ago(0))})
        self.assertEqual(why, (
            "the page watcher saw new dates: february 15, 2027; "
            f"its link has been dead since {ago(6)} (HTTP 404, {PAGE}): find the page that replaced it on the "
            "funder's own site and set nofo_url to an address you fetched; "
            f"its look-again date {ago(2)} has passed: find out whether the next round is announced; "
            f"its deadline {ago(3)} has passed: check whether it was extended, and if not look for the next round"))
        self.assertIn(f"Re-verify this tracked row ({why}).", ai_pass.recheck_task(row, TODAY, {}, why))

    def test_a_grant_with_no_sign_is_a_scheduled_reading(self):
        self.assertEqual(self.reason(grant(last_verified=ago(30))), "scheduled re-verification")

    def test_a_link_that_is_still_dead_is_mentioned_at_the_next_scheduled_reading(self):
        row = grant(last_verified=ago(60), recheck_tried=ago(25))
        self.assertIn("its link has been dead since", self.reason(row, {}, {"example": dead(ago(40), ago(0))}))


class FakeAPIError(Exception):
    """Stands in for anthropic.APIError."""


def fake_anthropic(key_check=None):
    mod = types.ModuleType("anthropic")
    mod.APIError = FakeAPIError
    mod.AuthenticationError = type("AuthenticationError", (FakeAPIError,), {})

    def retrieve(model):
        if key_check:
            raise getattr(mod, key_check)("no")
    mod.Anthropic = lambda: SimpleNamespace(models=SimpleNamespace(retrieve=retrieve))
    return mod


def stamp(phase, hours_ago, status="ok", **counts):
    ts = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return {"phase": phase, "ts": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": status, "note": "", "counts": counts}


def due(grant_id, **changes):
    return grant(grant_id, **{"last_verified": ago(30), **changes})


class RunTests(unittest.TestCase):
    """One run of the script on a throwaway data folder. The API is replaced where the weekly check's reader
    is called (ai_pass.converse); what the answers do to the grants is the real thing."""
    maxDiff = None

    def daily(self, rows, answers=None, runs=(), args=(), key="placeholder, never sent", key_check=None,
              dead_links=None, cost=0.10):
        """`answers`: per grant an exception to raise, "silent" for no verdict, the decision (default update) or
        the fields of an update. Returns the stored grants by id, the stamps this run added, the tasks it sent and
        what it printed; self.saved holds the grants file as it was when each reading began."""
        tasks, self.saved = [], []

        def converse(client, budget, task, **kwargs):
            tasks.append(task)
            self.saved.append({r["grant_id"]: r for r in json.loads(ai_pass.GRANTS.read_bytes())["rows"]})
            budget.spent += cost
            grant_id = json.loads(task.split("ROW:\n", 1)[1])["grant_id"]
            answer = (answers or {}).get(grant_id, "update")
            if isinstance(answer, Exception):
                raise answer
            if answer == "silent":
                return [], set(), []
            fields, answer = (answer, "update") if isinstance(answer, dict) else ({}, answer)
            return [{"decision": answer, "subject": grant_id, "reason": "canned",
                     "row_json": json.dumps({"grant_id": grant_id, **fields})}], set(), []

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "grants.json").write_text(json.dumps({"rows": rows}), encoding="utf-8")
            (data / "runs.json").write_text(json.dumps(list(runs)), encoding="utf-8")
            (data / "dead_links.json").write_text(json.dumps(dead_links or {}), encoding="utf-8")
            with mock.patch.object(ai_pass, "GRANTS", data / "grants.json"), \
                    mock.patch.object(ai_pass, "FLAGS", data / "row_flags.json"), \
                    mock.patch.object(daily_recheck, "DEAD", data / "dead_links.json"), \
                    mock.patch.object(runlog, "RUNS", data / "runs.json"), \
                    mock.patch.object(ai_pass, "TODAY_ISO", ["2099-01-01"]), \
                    mock.patch.object(ai_pass, "converse", side_effect=converse), \
                    mock.patch.dict(sys.modules, {"anthropic": fake_anthropic(key_check)}), \
                    mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": key}), \
                    mock.patch.object(sys, "argv", ["daily_recheck.py", "--today", TODAY.isoformat(), *args]), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                daily_recheck.main()
            self.raw = (data / "grants.json").read_bytes()
            stored = {r["grant_id"]: r for r in json.loads(self.raw)["rows"]}
            stamps = json.loads((data / "runs.json").read_text(encoding="utf-8"))[len(runs):]
        self.asked = [json.loads(t.split("ROW:\n", 1)[1])["grant_id"] for t in tasks]
        return stored, stamps, tasks, out.getvalue()

    def test_a_run_reads_the_days_grants_saves_what_it_learned_and_stamps_it(self):
        rows = [due("a"), grant("resting", details_checked_on=ago(1)), due("b"), due("direct", path="Direct")]
        stored, [stamped], tasks, _ = self.daily(rows, args=["--max-rechecks", "5"])
        self.assertEqual(self.asked, ["a", "b"])
        self.assertEqual({k: r["last_verified"] for k, r in stored.items()},
                         {"a": ago(0), "resting": ago(1), "b": ago(0), "direct": ago(30)})
        self.assertEqual((stamped["phase"], stamped["status"]), ("daily_recheck", "ok"))
        self.assertEqual(stamped["counts"], {
            "checked": 2, "added": 0, "updated": 2, "rejected": 0, "watch": 0, "errors": 0, "waiting": 0,
            "on_page": 3, "read_in_30_days": 3, "with_details": 1, "cost_cents": 20})
        self.assertIn("$0.20 spent", stamped["note"])
        text = json.dumps({"rows": list(stored.values())}, indent=1, ensure_ascii=False) + "\n"
        self.assertEqual(self.raw, text.encode("utf-8"))   # the format every other writer of the file uses

    def test_each_reading_is_saved_before_the_next_begins(self):
        self.daily([due("a"), due("b")], args=["--max-rechecks", "5"])   # a run cut off keeps what it paid for
        self.assertEqual([saved["a"]["last_verified"] for saved in self.saved], [ago(30), ago(0)])

    def test_an_answer_is_judged_by_the_date_of_the_run(self):
        stored, _, _, _ = self.daily([due("a"), due("b")], args=["--max-rechecks", "5"],
                                     answers={"a": {"cycle_watch": ago(-20)}, "b": {"cycle_watch": ago(1)}})
        self.assertEqual([stored[k]["cycle_watch"] for k in "ab"], [ago(-20), None])   # a past one is cleared

    def test_without_a_number_it_reads_the_days_share(self):
        self.daily([due(str(n), last_verified=ago(30 + n)) for n in range(24)])
        self.assertEqual(self.asked, ["23", "22"])

    def test_the_reader_is_given_the_reasons(self):
        _, _, [task], _ = self.daily([grant("example", last_verified=ago(9))],
                                     dead_links={"example": dead(ago(6), ago(0))})
        self.assertIn(f"Re-verify this tracked row (its link has been dead since {ago(6)} (HTTP 404", task)

    def test_two_runs_in_one_day_pay_once(self):
        for hours_ago, status, asked in ((13, "ok", []), (13, "partial", []), (15, "ok", ["a"]),
                                         (1, "error", ["a"]), (1, "skipped", ["a"])):
            with self.subTest(hours_ago=hours_ago, status=status):
                _, stamps, _, _ = self.daily([due("a")], runs=[stamp("daily_recheck", hours_ago, status)])
                self.assertEqual(self.asked, asked)
                self.assertEqual(len(stamps), len(asked))

    def test_it_stands_aside_on_the_day_the_weekly_check_ran_and_says_so(self):
        _, [stamped], _, _ = self.daily([due("a")], runs=[stamp("ai_pass", 1)])
        self.assertEqual(self.asked, [])
        self.assertEqual((stamped["phase"], stamped["status"], stamped["note"], stamped["counts"]),
                         ("daily_recheck", "ok", "the weekly check ran instead", {"checked": 0}))
        self.daily([due("a")], runs=[stamp("ai_pass", 1, "error")])   # a weekly check that failed read nothing
        self.assertEqual(self.asked, ["a"])

    def test_the_30_day_limit_counts_every_paid_check_and_pauses_only_this_one(self):
        spent = [stamp("ai_pass", 24 * 8, cost_cents=6000), stamp("daily_recheck", 24 * 2, cost_cents=476)]
        _, [stamped], _, _ = self.daily([due("a")], runs=spent)
        self.assertEqual(self.asked, [])
        self.assertEqual(stamped["status"], "skipped")
        self.assertEqual(stamped["note"], "paused: $64.76 of the $65 allowed in 30 days is spent")
        self.daily([due("a")], runs=[stamp("ai_pass", 24 * 31, cost_cents=6000), *spent[1:]])   # a month later
        self.assertEqual(self.asked, ["a"])

    def test_a_daily_limit_of_nothing_switches_it_off_and_the_stamp_says_so(self):
        _, [stamped], _, _ = self.daily([due("a")], args=["--max-usd", "0"])
        self.assertEqual((self.asked, stamped["status"], stamped["note"]),
                         ([], "skipped", "the daily limit of $0 pays for no reading"))

    def test_what_is_left_of_the_30_days_can_be_less_than_the_days_limit(self):
        runs = [stamp("ai_pass", 24 * 8, cost_cents=6450)]   # 50 cents left: one reading at 30, not a second
        self.daily([due("a"), due("b")], runs=runs, args=["--max-rechecks", "5"], cost=0.30)
        self.assertEqual(self.asked, ["a"])

    def test_it_stops_before_a_reading_it_could_not_pay_for_in_full(self):
        rows = [due("a"), due("b"), due("c")]
        stored, [stamped], _, _ = self.daily(rows, args=["--max-rechecks", "5"], cost=0.40)   # $1 a day
        self.assertEqual(self.asked, ["a", "b"])
        self.assertEqual((stamped["status"], stamped["counts"]["checked"]), ("ok", 2))
        self.assertEqual(stored["c"], rows[2])   # neither read nor marked as tried

    def test_without_a_usable_key_nothing_is_read_and_the_stamp_says_why(self):
        rows = [due("a")]
        for key, key_check, status, note in (("", None, "skipped", "no ANTHROPIC_API_KEY secret"),
                                             ("wrong", "AuthenticationError", "error", "rejected (401")):
            with self.subTest(status):
                stored, [stamped], _, _ = self.daily(rows, key=key, key_check=key_check)
                self.assertEqual((self.asked, stored["a"]), ([], rows[0]))
                self.assertEqual(stamped["status"], status)
                self.assertIn(note, stamped["note"])

    def test_when_nothing_answers_no_grant_counts_as_tried_and_every_sign_still_waits(self):
        rows = [due("a", cycle_watch=ago(3)), due("b", cycle_watch=ago(2))]
        for answer in (FakeAPIError("credit balance is too low"), "silent"):
            with self.subTest(repr(answer)):
                stored, [stamped], _, _ = self.daily(rows, answers={"a": answer, "b": answer},
                                                     args=["--max-rechecks", "5"])
                self.assertEqual(self.asked, ["a", "b"])
                self.assertEqual(list(stored.values()), rows)
                self.assertEqual(stamped["status"], "error")
                self.assertEqual({k: stamped["counts"][k] for k in ("checked", "errors", "waiting")},
                                 {"checked": 2, "errors": 2, "waiting": 2})

    def test_a_grant_that_fails_while_others_answer_is_marked_so_it_cannot_hold_up_the_line(self):
        rows = [due("bad", cycle_watch=ago(9)), due("mute", cycle_watch=ago(8)), due("good", cycle_watch=ago(7)),
                due("fine", cycle_watch=ago(6))]
        stored, [stamped], _, _ = self.daily(rows, answers={"bad": ValueError("bad block"), "mute": "silent"},
                                             args=["--max-rechecks", "5"])
        self.assertEqual({k: (r["last_verified"], r.get("recheck_tried")) for k, r in stored.items()},
                         {"bad": (ago(30), ago(0)), "mute": (ago(30), ago(0)), "good": (ago(0), None),
                          "fine": (ago(0), None)})
        self.assertEqual((stamped["status"], stamped["counts"]["errors"], stamped["counts"]["updated"]),
                         ("partial", 2, 2))
        self.assertIn("recheck bad: ValueError: bad block", stamped["note"])

    def test_a_rejected_reading_is_an_answer(self):
        stored, [stamped], _, _ = self.daily([due("a")], answers={"a": "reject"})
        self.assertEqual((stamped["status"], stamped["counts"]["rejected"]), ("ok", 1))
        self.assertEqual(stored["a"]["recheck_tried"], ago(0))

    def test_a_dry_run_lists_the_days_grants_and_writes_nothing(self):
        rows = [due("a", cycle_watch=ago(3)), grant("resting")]
        stored, stamps, tasks, printed = self.daily(rows, args=["--dry-run"], key="")
        self.assertEqual((list(stored.values()), stamps, tasks), (rows, [], []))
        self.assertIn(f"a | last read {ago(30)} | its look-again date {ago(3)} has passed", printed)
        self.assertNotIn("resting", printed)


class HealthTests(unittest.TestCase):
    """The daily re-read has its own line in the health list, which the site's banner and the problem email read."""

    def health(self, status, days, **counts):
        run = {"phase": "daily_recheck", "ts": f"{ago(days)}T17:00:00Z", "status": status, "note": "", "counts": counts}
        with mock.patch.object(generate, "read_json", return_value=[run]):
            return {h["phase"]: h for h in generate.build_health(TODAY)}["daily_recheck"]

    def test_a_run_a_day_is_healthy_and_a_third_day_without_one_is_not(self):
        self.assertTrue(self.health("ok", 0, checked=6, updated=6)["ok"])
        self.assertTrue(self.health("ok", 2, checked=0)["ok"])   # the weekly check's day counts as a run
        self.assertFalse(self.health("ok", 3, checked=6)["ok"])

    def test_a_pause_an_error_and_mostly_failed_readings_are_reported(self):
        self.assertFalse(self.health("skipped", 0)["ok"])
        self.assertFalse(self.health("error", 0, checked=6, errors=6)["ok"])
        self.assertFalse(self.health("partial", 0, checked=6, updated=2, errors=4)["ok"])
        self.assertTrue(self.health("partial", 0, checked=6, updated=5, errors=1)["ok"])


class WorkflowStepTests(unittest.TestCase):
    """The step in .github/workflows/radar.yml that runs the script."""

    def test_it_runs_after_the_weekly_check_and_before_the_email_that_reports_on_it(self):
        workflow = (ROOT / ".github/workflows/radar.yml").read_text(encoding="utf-8")
        names = [line.split("- name: ", 1)[1] for line in workflow.splitlines() if "- name: " in line]
        self.assertEqual(names.count("Daily re-read of the customer page"), 1)
        at = names.index("Daily re-read of the customer page")
        self.assertEqual((names[at - 1], names[at + 1]), ("AI verification pass", "Email alerts"))
        step = workflow.split("- name: Daily re-read of the customer page", 1)[1].split("- name: ", 1)[0]
        for part in ("ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}",
                     "DAILY_RECHECK_MAX_USD: ${{ vars.DAILY_RECHECK_MAX_USD || '1' }}",
                     "AI_MONTH_MAX_USD: ${{ vars.AI_MONTH_MAX_USD || '65' }}",
                     "if [ -f agent/AI_PASS_OFF ]; then",
                     'python scripts/daily_recheck.py --today "$(date -u +%F)"',
                     '|| python scripts/runlog.py daily_recheck error --note "daily_recheck crashed"'):
            with self.subTest(part):
                self.assertIn(part, step)


if __name__ == "__main__":
    unittest.main()
