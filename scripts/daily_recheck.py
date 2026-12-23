#!/usr/bin/env python3
"""Daily re-read of the customer page (docs/providers/): a few grants a day, on the funder's own site.

The weekly check (ai_pass.py) re-reads ten rows a week, so a moved deadline or a dead link could stand
on the customer page for weeks. This reads a few of its grants every day, with the weekly check's
reader, evidence rules and validation. First come the grants with a sign from the free daily scans
that no check has looked into since the day it appeared:
  1. the page changed and shows a date still to come (data/row_flags.json)
  2. the link is dead (data/dead_links.json)
  3. the look-again date (cycle_watch) has passed
  4. the deadline passed in the last 120 days: extended, or is there a next round?
  5. the page changed, but only past dates appeared: mostly the posting dates of other news, so this one waits
     until a week after the last reading
Then the ones read longest ago. The number a day grows with the page, so that each grant is read at
least once a month: the finder drops who-can-apply details older than 30 days.

It spends at most --max-usd a day, and stops when the paid checks together (this one and the weekly)
have spent --month-max-usd in 30 days. It runs once in 14 hours, and not when the weekly check has just
run. When nothing answers (no credit, an outage), no grant is marked, so every sign waits for the next
run. Each run is stamped in data/runs.json as daily_recheck, which the site and the problem email read.

Usage: python scripts/daily_recheck.py [--today YYYY-MM-DD] [--dry-run]
"""
import argparse
import json
import math
import os
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_pass  # noqa: E402
import runlog  # noqa: E402
from ai_pass import PROVIDER_PATHS, flag_has_upcoming_date, flag_is_fresh, last_touched  # noqa: E402
from generate import effective_expiry  # noqa: E402

DEAD = ai_pass.ROOT / "data" / "dead_links.json"
PHASE = "daily_recheck"
GAP_HOURS = 14     # GitHub starts the daily job hours late: two can be 15 hours apart, and a merge starts one more
READING_USD = 0.25  # no reading starts with less than this left: one cut short tells nothing
ROUND_DAYS = 21    # the page is read once in this many days, which leaves room for the signs before day 30
DEAD_DAYS = 2      # a link is dead when its first and latest failure are this far apart, with no answer between
CLOSED_DAYS = 120  # how long after its deadline a grant is worth a look for the next round
REST_DAYS = 21     # a grant with no new sign is left alone this long after it was last read
NEWS_DAYS = 7      # and this long when its page gained only past dates: some sites post news every day


def _days_on(iso, days):
    return (date.fromisoformat(iso) + timedelta(days=days)).isoformat()


def signs(row, today, flags, dead):
    """What the free scans say about a grant, most pressing first: [(rank, day it appeared, reason)]."""
    out = []
    if flag_is_fresh(row, flags):
        flag = flags[row["grant_id"]]
        next_day = date.fromisoformat(flag["date"]) + timedelta(days=1)   # the day itself is a posting date
        out.append((1 if flag_has_upcoming_date(flag, max(today, next_day)) else 5, flag["date"],
                    "the page watcher saw new dates: " + ", ".join(flag["added_dates"])))
    link = dead.get(row["grant_id"])
    if link and link["last"] >= _days_on(link["since"], DEAD_DAYS):
        out.append((2, _days_on(link["since"], DEAD_DAYS),
                    f"its link has been dead since {link['since']} ({link['error']}, {link['url']}): find the page that "
                    "replaced it on the funder's own site and set nofo_url to an address you fetched"))
    look, closed = row.get("cycle_watch"), row.get("deadline")
    if look and look <= today.isoformat():
        out.append((3, look, f"its look-again date {look} has passed: find out whether the next round is announced"))
    if closed and _days_on(today.isoformat(), -CLOSED_DAYS) <= closed < today.isoformat():
        out.append((4, _days_on(closed, 1), f"its deadline {closed} has passed: check whether it was extended, and if "
                                            "not look for the next round"))
    return sorted(out)


def on_page(row, today):
    """On the customer page now: a provider route that has not ended."""
    ends = effective_expiry(row)
    return row.get("path") in PROVIDER_PATHS and (ends is None or ends >= today)


def days_share(rows, today):
    """How many grants to read today so that the whole page is read in ROUND_DAYS."""
    return math.ceil(sum(on_page(r, today) for r in rows) / ROUND_DAYS)


def unanswered(row, today, flags, dead):
    """The signs no check has looked into: those that appeared after the grant was last read or tried. A page that
    gained only past dates (rank 5) counts once the grant has gone NEWS_DAYS unread."""
    read = last_touched(row)
    rested = read <= _days_on(today.isoformat(), -NEWS_DAYS)
    return [s for s in signs(row, today, flags, dead) if s[1] > read and (s[0] < 5 or rested)]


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
    share = days_share(src["rows"], today) if args.max_rechecks is None else args.max_rechecks
    picked = pick(src["rows"], flags, dead, today, share)
    if args.dry_run:
        print(f"{PHASE}: {len(picked)} grants to read")
        for row, why in picked:
            print(f"  {row['grant_id']} | last read {last_touched(row)} | {why}")
        return

    if not runlog.is_due(PHASE, GAP_HOURS):
        print(f"{PHASE}: already ran in the last {GAP_HOURS} hours")
        return
    if not runlog.is_due("ai_pass", GAP_HOURS):
        runlog.record(PHASE, "ok", note="the weekly check ran instead", checked=0)
        print(f"{PHASE}: the weekly check ran instead")
        return
    spent = runlog.spent_cents(30) / 100
    budget = ai_pass.Budget(min(args.max_usd, args.month_max_usd - spent))
    if budget.left < READING_USD:
        note = (f"the daily limit of ${args.max_usd:g} pays for no reading" if args.max_usd < READING_USD else
                f"paused: ${spent:.2f} of the ${args.month_max_usd:g} allowed in 30 days is spent")
        runlog.record(PHASE, "skipped", note=note, pending_rechecks=len(picked))
        print(f"{PHASE}: {note}")
        return
    client = ai_pass.connect(PHASE, "the customer page is not re-read", pending_rechecks=len(picked))
    if client is None:
        return

    ai_pass.TODAY_ISO[0] = today.isoformat()
    log, stats, counts, tried, failed = [], Counter(), Counter(), 0, []

    def save():
        ai_pass.GRANTS.write_text(json.dumps(src, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    for row, why in picked:
        if budget.left < READING_USD:
            break
        tried += 1
        name = f"recheck {row['grant_id']}"
        try:
            verdicts, fetched, texts = ai_pass.converse(client, budget, ai_pass.recheck_task(row, today, flags, why),
                                                        log=log, name=name, stats=stats)
        except Exception as e:   # one bad conversation must not end the run
            log.append(f"{name}: {type(e).__name__}: {str(e)[:120]}")
            verdicts = []
        if not verdicts:
            failed.append(row)
            continue
        result = ai_pass.apply_verdicts(src, verdicts, fetched, {row.get("source_url"), row.get("nofo_url")} - {None},
                                        texts, today, log, recheck=row["grant_id"], stats=stats)
        counts.update(added=len(set(result["added"])), updated=len(set(result["updated"])),
                      rejected=result["rejected"], watch=result["watched"])
        save()
    if len(failed) < tried:   # something answered, so these failures are the grants' own: let others go first
        for row in failed:
            row["recheck_tried"] = today.isoformat()
        save()

    status = "ok" if not failed else "partial" if len(failed) < tried else "error"
    live = [r for r in src["rows"] if on_page(r, today)]
    fresh, detailed = (sum(str(r.get(k) or "") >= _days_on(today.isoformat(), -30) for r in live)
                       for k in ("last_verified", "details_checked_on"))
    waiting = sum(1 for r in src["rows"] if r.get("path") in PROVIDER_PATHS and unanswered(r, today, flags, dead))
    note = " · ".join([ai_pass.MODEL, f"${budget.spent:.2f} spent"] + ([" | ".join(log[:6])] if log else []))
    runlog.record(PHASE, status, note=note[:900], checked=tried, added=counts["added"], updated=counts["updated"],
                  rejected=counts["rejected"], watch=counts["watch"], errors=len(failed), waiting=waiting,
                  on_page=len(live), read_in_30_days=fresh, with_details=detailed,
                  cost_cents=round(budget.spent * 100))
    print(f"{PHASE}: {tried} read, {counts['updated']} updated, {len(failed)} without an answer, {waiting} signs still "
          f"waiting, ${budget.spent:.2f}")
    for line in log:
        print("  ", line)


if __name__ == "__main__":
    main()
