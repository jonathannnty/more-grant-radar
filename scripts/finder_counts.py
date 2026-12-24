#!/usr/bin/env python3
"""Count the grants on the public finder, only from what is recorded.

Reads data/grants.json and picks the rows generate.py puts on docs/providers/: valid, not expired, on a
provider route. Writes nothing and uses no network.

Every grant is in exactly one of these groups:
  upcoming deadline   the recorded deadline is today or later
  rolling             no deadline, and the grant's name, its public summary or the funder's quoted status says
                      "rolling". No field records this, so check the grants with --list. The team's notes are not
                      read, and a recorded status of announced, watch or closed wins over the word.
  watch or no date    any other grant without a deadline
  past its deadline   shown only when there is one: a grant kept on the page while its award is followed up

Whether a nonprofit is an eligible applicant comes only from applicant_types, which the weekly and daily checks
record with the funder's own words. It says nothing about whether the round is open:
  yes                 the recorded types include nonprofit
  no                  they do not, and the list is recorded as complete
  not yet confirmed   everything else

Usage: python scripts/finder_counts.py [--today YYYY-MM-DD] [--list]
"""
import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate import effective_expiry, parse_date, validate  # noqa: E402
from public_grants import FINDER_PATHS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ROLLING = re.compile(r"\brolling\b", re.IGNORECASE)
TIMING = {"upcoming": "with an upcoming deadline", "rolling": "rolling, with no closing date",
          "watch": "to watch, or with no date", "passed": "past its deadline, still listed"}
NONPROFIT = {"yes": "yes, recorded", "no": "no, recorded", "not yet confirmed": "not yet confirmed"}


def finder_rows(rows, today):
    """The rows generate.py puts on the finder on this day."""
    return [row for row in rows if row.get("path") in FINDER_PATHS and not validate(row, today)
            and (effective_expiry(row) or today) >= today]


def timing(row, today):
    if row.get("deadline"):
        return "upcoming" if parse_date(row["deadline"]) >= today else "passed"
    words = " ".join(str(row.get(name) or "") for name in ("name", "provider_summary", "status_quote"))
    return "rolling" if row.get("application_status") in (None, "open") and ROLLING.search(words) else "watch"


def nonprofit(row):
    types = row.get("applicant_types") or []
    if "nonprofit" in types:
        return "yes"
    return "no" if types and row.get("applicant_types_complete") is True else "not yet confirmed"


def report(rows, today, names=False):
    listed = finder_rows(rows, today)
    lines = [f"Public grant finder on {today.isoformat()}, counted from the grants recorded now", "",
             f"{len(listed):5}  grants listed"]
    for title, labels, group_of in ((None, TIMING, lambda row: timing(row, today)),
                                    ("Nonprofit-eligible, whether or not the round is open", NONPROFIT, nonprofit)):
        if title:
            lines += ["", title]
        for group, label in labels.items():
            ids = [row["grant_id"] for row in listed if group_of(row) == group]
            if ids or group != "passed":
                lines.append(f"{len(ids):5}  {label}")
                lines += [f"         {grant_id}" for grant_id in ids if names]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Count the grants on the public finder, only from what is recorded.")
    ap.add_argument("--today", type=date.fromisoformat, default=date.today(),
                    help="YYYY-MM-DD (default: today); another date still counts the grants recorded now")
    ap.add_argument("--list", action="store_true", help="name the grants in each group")
    args = ap.parse_args()
    rows = json.loads((ROOT / "data/grants.json").read_text(encoding="utf-8"))["rows"]
    print(report(rows, args.today, args.list))


if __name__ == "__main__":
    main()
