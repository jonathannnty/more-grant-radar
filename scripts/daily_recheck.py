#!/usr/bin/env python3
"""Daily re-read of the customer page (docs/providers/): a few grants a day, on the funder's own site.

The weekly check (ai_pass.py) re-reads ten rows a week, so a moved deadline or a dead link could stand
on the customer page for weeks. This reads a few of its grants every day, with the weekly check's
reader, evidence rules and validation. First come the grants with a sign, most of them from the free
daily scans, that no check has looked into since the day it appeared:
  1. the page changed and shows a date still to come (data/row_flags.json)
  2. the link is dead (data/dead_links.json)
  3. the look-again date (cycle_watch) has passed
  4. on the customer page and about to go 30 days unread: the finder drops who-can-apply details older than that
  5. the deadline passed in the last 120 days: extended, or is there a next round?
  6. the page changed, but only past dates appeared: mostly the posting dates of other news, so this one waits
     until a week after the last reading
Then the ones read longest ago. The number a day grows with the page, so that it is read once in 21 days.

It spends about --max-usd a day (the reading that crosses the line is finished), and stops when the paid
checks together (this one and the weekly) have spent --month-max-usd in 30 days. It runs once in 14 hours,
and not when the weekly check has just done its work. A grant whose reading gave nothing makes way for the
others for a week; one that an outage cut off is first again in the next run. Each run is stamped in
data/runs.json as daily_recheck, which the site and the problem email read. The status "behind" says that
grants go unread for more than 30 days and that it is not getting better: raise the daily limit.

Usage: python scripts/daily_recheck.py [--today YYYY-MM-DD] [--dry-run]
"""
import argparse
import json
import math
import os
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_pass  # noqa: E402
import runlog  # noqa: E402
from ai_pass import PROVIDER_PATHS, flag_has_upcoming_date, flag_is_fresh, last_touched  # noqa: E402
from generate import effective_expiry, validate  # noqa: E402

DEAD = ai_pass.ROOT / "data" / "dead_links.json"
PHASE = "daily_recheck"
GAP_HOURS = 14     # GitHub starts the daily job hours late: two can be 15 hours apart, and a merge starts one more
READING_USD = 0.15  # no reading starts with less than this left (one costs about 0.13): cut short, it tells nothing
ROUND_DAYS = 21    # the page is read once in this many days, which leaves room for the signs before day 30
DEAD_DAYS = 2      # a link is dead when its first and latest failure are this far apart, with no answer between
CLOSED_DAYS = 120  # how long after its deadline a grant is worth a look for the next round
REST_DAYS = 21     # a grant with no new sign is left alone this long after it was last read
DUE_DAYS = 26      # unread this long, a grant on the page goes before closed ones and old news: 4 days to reach it
PAUSE_DAYS = 7     # how long a sign waits after a check that gave nothing, and after any reading when only past
                   # dates appeared: some sites post news every day
UNREAD_DAYS = 30   # the finder drops who-can-apply details older than this
BEHIND_SHARE = 0.05  # some funders' sites never open for the reader: about 3 grants in 100
BEHIND_DAYS = 14   # unread grants are a problem when there were no more of them this long ago: not while catching up


def _days_on(iso, days):
    return (date.fromisoformat(iso) + timedelta(days=days)).isoformat()


def signs(row, today, flags, dead):
    """Why a grant should be read again, most pressing first: [(rank, day the sign appeared, reason)]."""
    out = []
    if flag_is_fresh(row, flags):
        flag = flags[row["grant_id"]]
        next_day = date.fromisoformat(flag["date"]) + timedelta(days=1)   # the day itself is a posting date
        out.append((1 if flag_has_upcoming_date(flag, max(today, next_day)) else 6, flag["date"],
                    "the page watcher saw new dates: " + ", ".join(flag["added_dates"])))
    link = dead.get(row["grant_id"])
    if link and link["last"] >= _days_on(link["since"], DEAD_DAYS):
        out.append((2, _days_on(link["since"], DEAD_DAYS),
                    f"its link has been dead since {link['since']} ({link['error']}, {link['url']}): find the page that "
                    "replaced it on the funder's own site and set nofo_url to an address you fetched"))
    look, closed = row.get("cycle_watch"), row.get("deadline")
    if look and look <= today.isoformat():
        out.append((3, look, f"its look-again date {look} has passed: find out whether the next round is announced"))
    if on_page(row, today) and row["last_verified"] <= _days_on(today.isoformat(), -DUE_DAYS):
        out.append((4, _days_on(row["last_verified"], DUE_DAYS), f"last read on {row['last_verified']}"))
    if closed and _days_on(today.isoformat(), -CLOSED_DAYS) <= closed < today.isoformat():
        out.append((5, _days_on(closed, 1), f"its deadline {closed} has passed: check whether it was extended, and if "
                                            "not look for the next round"))
    return sorted(out)


def usable(rows, today):
    """The rows the site shows. It leaves out one with a broken field, which must not stop this check either."""
    return [r for r in rows if not validate(r, today)]


def on_page(row, today):
    """On the customer page now: a provider route that has not ended."""
    ends = effective_expiry(row)
    return row.get("path") in PROVIDER_PATHS and (ends is None or ends >= today)


def days_share(rows, today):
    """How many grants to read today so that the whole page is read in ROUND_DAYS."""
    return math.ceil(sum(on_page(r, today) for r in rows) / ROUND_DAYS)


def unanswered(row, today, flags, dead):
    """The signs no check has looked into: those that appeared after the grant was last read. A check that gave
    nothing (recheck_tried) answers none, but they wait PAUSE_DAYS behind it, so that a site that never opens takes
    one reading a week. A page that gained only past dates (rank 6) waits as long after any reading."""
    touched = last_touched(row)
    rested = touched <= _days_on(today.isoformat(), -PAUSE_DAYS)
    since = str(row.get("last_verified") or "") if rested else touched
    return [s for s in signs(row, today, flags, dead) if s[1] > since and (s[0] < 6 or rested)]


def pick(rows, flags, dead, today, limit):
    """The grants of the customer page to read now, each with the reasons to give the reader: [(row, reasons)].
    Unanswered signs first, by rank and then by the day they appeared; then the grants on the page that have
    rested, the longest unread first."""
    order = []
    for i, row in enumerate(rows):
        if row.get("path") not in PROVIDER_PATHS:
            continue
        waiting = unanswered(row, today, flags, dead)
        if waiting:
            order.append((*waiting[0][:2], i))
        elif on_page(row, today) and last_touched(row) <= _days_on(today.isoformat(), -REST_DAYS):
            order.append((9, last_touched(row), i))   # after every sign
    chosen = [rows[i] for *_, i in sorted(order)[:limit]]
    return [(row, "; ".join(reason for *_, reason in signs(row, today, flags, dead)) or "scheduled re-verification")
            for row in chosen]


def unread_before():
    """How many grants had gone UNREAD_DAYS unread at the last run at least BEHIND_DAYS ago, or None without one."""
    since = datetime.now(timezone.utc) - timedelta(days=BEHIND_DAYS)
    counts = [r["counts"] for r in runlog.load() if r.get("phase") == PHASE and "on_page" in (r.get("counts") or {})
              and runlog.when(r) and runlog.when(r) <= since]
    return counts[-1]["on_page"] - counts[-1]["read_in_30_days"] if counts else None


def _read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", default=date.today().isoformat())
    ap.add_argument("--max-usd", type=float, default=float(os.environ.get("DAILY_RECHECK_MAX_USD", "1")))
    ap.add_argument("--month-max-usd", type=float, default=float(os.environ.get("AI_MONTH_MAX_USD", "65")))
    ap.add_argument("--max-rechecks", type=int, help="grants to read (default: the day's share of the page)")
    ap.add_argument("--dry-run", action="store_true", help="print the work list and exit")
    args = ap.parse_args()
    today = date.fromisoformat(args.today)

    src, flags, dead = _read(ai_pass.GRANTS), _read(ai_pass.FLAGS), _read(DEAD)
    rows = usable(src["rows"], today)
    share = days_share(rows, today) if args.max_rechecks is None else args.max_rechecks
    picked = pick(rows, flags, dead, today, share)
    if args.dry_run:
        print(f"{PHASE}: {len(picked)} grants to read")
        for row, why in picked:
            print(f"  {row['grant_id']} | last read {last_touched(row)} | {why}")
        return

    if not runlog.is_due(PHASE, GAP_HOURS):
        print(f"{PHASE}: already ran in the last {GAP_HOURS} hours")
        return
    if not runlog.is_due("ai_pass", GAP_HOURS, runs=[r for r in runlog.load() if runlog.worked(r)]):
        runlog.record(PHASE, "ok", note="the weekly check ran instead", checked=0)
        print(f"{PHASE}: the weekly check ran instead")
        return
    spent = runlog.spent_cents(30) / 100
    month_left = args.month_max_usd - spent
    if min(args.max_usd, month_left) < READING_USD:
        note = (f"the daily limit of ${args.max_usd:g} pays for no reading" if args.max_usd < READING_USD else
                f"paused: ${spent:.2f} of the ${args.month_max_usd:g} allowed in 30 days is spent")
        runlog.record(PHASE, "skipped", note=note, pending_rechecks=len(picked))
        print(f"{PHASE}: {note}")
        return
    day_left = args.max_usd - runlog.spent_cents(GAP_HOURS / 24, phase=PHASE) / 100   # a failed run is due again
    if day_left < READING_USD:
        print(f"{PHASE}: a failed run has spent the day's money")   # no stamp, so that the failure stays visible
        return
    budget = ai_pass.Budget(min(day_left, month_left))
    client = ai_pass.connect(PHASE, "the customer page is not re-read", pending_rechecks=len(picked))
    if client is None:
        return

    ai_pass.TODAY_ISO[0] = today.isoformat()
    log, stats, counts, checked, errors = [], Counter(), Counter(), 0, 0
    cut_off = []   # grants whose conversation failed, with none answered since: in an outage no grant was read

    def save():
        ai_pass.GRANTS.write_text(json.dumps(src, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    for row, why in picked:
        if budget.left < READING_USD:
            break
        checked += 1
        name, before = f"recheck {row['grant_id']}", budget.spent
        try:
            verdicts, fetched, texts = ai_pass.converse(client, budget, ai_pass.recheck_task(row, today, flags, why),
                                                        log=log, name=name, stats=stats)
        except Exception as e:   # one bad conversation must not end the run
            log.append(f"{name}: {type(e).__name__}: {str(e)[:120]}")
            errors += 1
            if budget.spent - before < READING_USD:
                cut_off.append(row)
            else:   # it got its answers, at the price of a reading, before it failed
                row["recheck_tried"] = today.isoformat()
                save()
            continue
        for failed in cut_off:   # the service answers, so those failures were the grants' own: they make way
            failed["recheck_tried"] = today.isoformat()
        cut_off.clear()
        if not verdicts:
            log.append(f"{row['grant_id']}: no verdict")
        result = ai_pass.apply_verdicts(src, verdicts, fetched, {row.get("source_url"), row.get("nofo_url")} - {None},
                                        texts, today, log, recheck=row["grant_id"], stats=stats)
        answers = {"added": len(set(result["added"])), "updated": len(set(result["updated"])),
                   "rejected": result["rejected"], "watch": result["watched"]}
        errors += not any(answers.values())   # no verdict, no page opened, or every answer refused
        counts.update(answers)
        save()

    rows = usable(src["rows"], today)
    live = [r for r in rows if on_page(r, today)]
    fresh, detailed = (sum(str(r.get(k) or "") >= _days_on(today.isoformat(), -UNREAD_DAYS) for r in live)
                       for k in ("last_verified", "details_checked_on"))
    waiting = sum(1 for r in rows if r.get("path") in PROVIDER_PATHS and unanswered(r, today, flags, dead))
    # The first four are the ones the site has room for.
    done = {"checked": checked, "waiting": waiting, "read_in_30_days": fresh, "on_page": len(live),
            **{k: counts[k] for k in ("added", "updated", "rejected", "watch")}, "errors": errors,
            "with_details": detailed, "cost_cents": round(budget.spent * 100)}
    note = [ai_pass.MODEL, f"${budget.spent:.2f} spent"] + ([" | ".join(log[:6])] if log else [])
    status = "ok" if not errors else "partial" if errors < checked else "error"
    unread, earlier = len(live) - fresh, unread_before()
    if unread > BEHIND_SHARE * len(live) and earlier is not None and unread >= earlier \
            and runlog.worked({"status": status, "counts": done}):
        status = "behind"
        note.insert(0, f"{unread} of {len(live)} grants have gone {UNREAD_DAYS} days unread"
                    + (f"; the money paid for {checked} of today's {len(picked)}" if checked < len(picked) else ""))
    runlog.record(PHASE, status, note=" · ".join(note)[:900], **done)
    print(f"{PHASE}: {status}, {checked} read, {counts['updated']} updated, {errors} without a usable answer, {waiting} "
          f"signs still waiting, ${budget.spent:.2f}")
    for line in log:
        print("  ", line)


if __name__ == "__main__":
    main()
