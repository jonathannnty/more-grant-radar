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
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "data" / "runs.json"
KEEP = 600   # a month at two runs a day: spent_cents() looks back 30 days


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


DONE = ("ok", "partial", "behind")   # behind: it did its reading, but the page outgrows it (daily_recheck.py)


def worked(run):
    """True when a run did its job: "ok", or "partial" with no more errors than answers."""
    counts = run.get("counts") or {}
    answers = sum(counts.get(k, 0) for k in ("added", "updated", "rejected", "watch"))
    return run.get("status") == "ok" or run.get("status") == "partial" and counts.get("errors", 0) <= answers


def when(run):
    """The time of a stamp, or None when it does not read as one."""
    try:
        return datetime.strptime(run["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError):
        return None


def last_done(phase, runs=None):
    """Timestamp of the latest completed (DONE) run of a phase, or None."""
    done = [when(r) for r in (runs if runs is not None else load())
            if r.get("phase") == phase and r.get("status") in DONE]
    return max((t for t in done if t), default=None)


def is_due(phase, hours, now=None, runs=None):
    """True when the phase has not completed within the last `hours` hours."""
    last = last_done(phase, runs)
    if last is None:
        return True
    now = now or datetime.now(timezone.utc)
    return (now - last).total_seconds() >= hours * 3600


def spent_cents(days, now=None, runs=None, phase=None):
    """What the paid checks (or the one named) cost in the last `days` days: the cost_cents their stamps carry."""
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    return sum((r.get("counts") or {}).get("cost_cents", 0) for r in (runs if runs is not None else load())
               if phase in (None, r.get("phase")) and when(r) and when(r) >= since)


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
