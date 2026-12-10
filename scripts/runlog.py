#!/usr/bin/env python3
"""Run stamps — every automated step records what it did in data/runs.json.

The site reads this file to show real "last scanned" stamps per channel and to
flag a step that stopped running. This is what keeps the radar from dying
silently again (see specs/2026-10-20-autonomous-radar-design.md).

CLI: python scripts/runlog.py <phase> <status> [--note TEXT] [--count k=v ...]
     python scripts/runlog.py due <phase> --hours N   (exit 0 = due, 1 = not yet)

Weekly and monthly jobs are gated on "due since the last completed run", never on
the calendar day: GitHub starts scheduled workflows many hours late, so a Monday
run can begin on Tuesday UTC and a day-of-week check silently skips the week.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "data" / "runs.json"
KEEP = 300


def load():
    if not RUNS.exists():
        return []
    try:
        data = json.loads(RUNS.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def record(phase, status="ok", note="", **counts):
    runs = load()
    runs.append({
        "phase": phase,
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": status,
        "note": note,
        "counts": counts,
    })
    RUNS.write_text(json.dumps(runs[-KEEP:], indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def latest_by_phase(runs=None):
    out = {}
    for r in runs if runs is not None else load():
        out[r.get("phase")] = r
    return out


DONE = ("ok", "partial")


def last_done(phase, runs=None):
    """Timestamp of the latest completed (ok/partial) run of a phase, or None."""
    ts = None
    for r in runs if runs is not None else load():
        if r.get("phase") == phase and r.get("status") in DONE:
            try:
                t = datetime.strptime(r["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except (KeyError, ValueError):
                continue
            ts = t if ts is None or t > ts else ts
    return ts


def is_due(phase, hours, now=None, runs=None):
    """True when the phase has not completed within the last `hours` hours."""
    last = last_done(phase, runs)
    if last is None:
        return True
    now = now or datetime.now(timezone.utc)
    return (now - last).total_seconds() >= hours * 3600


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "due":
        ap = argparse.ArgumentParser(prog="runlog.py due")
        ap.add_argument("phase")
        ap.add_argument("--hours", type=float, required=True)
        a = ap.parse_args(sys.argv[2:])
        last = last_done(a.phase)
        due = is_due(a.phase, a.hours)
        print(f"runlog: {a.phase} {'due' if due else 'not due'} "
              f"(last completed {last.strftime('%Y-%m-%dT%H:%M:%SZ') if last else 'never'}, every {a.hours:g}h)")
        sys.exit(0 if due else 1)
    ap = argparse.ArgumentParser()
    ap.add_argument("phase")
    ap.add_argument("status")
    ap.add_argument("--note", default="")
    ap.add_argument("--count", action="append", default=[], help="k=v")
    a = ap.parse_args()
    counts = {}
    for kv in a.count:
        k, _, v = kv.partition("=")
        counts[k] = int(v) if v.isdigit() else v
    record(a.phase, a.status, a.note, **counts)
    print(f"runlog: {a.phase} {a.status}")
    sys.exit(0)
