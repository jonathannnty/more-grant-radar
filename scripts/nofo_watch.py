#!/usr/bin/env python3
"""NOFO change detection (radar v2, item 3b).

Fetches each tracked opportunity's primary page, fingerprints it, and reports
NEW / CHANGED / UNREACHABLE against the last snapshot (data/nofo_snapshots.json).
Amendments and deadline extensions happen (Alabama R4, Allegheny OSF both ran
amended RFPs) — this catches them between full re-verifications. Flags for a
human to verify; it never edits a verified field.

It also keeps data/dead_links.json: the pages that are gone, from the first day
of the failure to the latest. daily_recheck.py reads it, with the flags, to pick
the grants to read again.

Run from a machine with network (Claude Code on Ty's box).
Usage: python scripts/nofo_watch.py [--update]   # --update writes the new baseline
"""
import argparse
import hashlib
import json
import re
import socket
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
SNAP = ROOT / "data" / "nofo_snapshots.json"
UA = "Mozilla/5.0 (MORE Grant Radar NOFO watch)"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december"]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=45) as r:
        raw = r.read(600_000).decode("utf-8", "replace")
    text = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", raw, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def gone(error):
    """Why the page is gone for a visitor too ("HTTP 404"), or None for a page that only refused this script,
    was too slow or had a fault of its own."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}" if error.code in (404, 410) else None
    return "no such site" if isinstance(getattr(error, "reason", None), socket.gaierror) else None


def fingerprint(text):
    # date-like tokens are the highest-signal change; keep a sorted set + a content hash
    dates = sorted(set(re.findall(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b(?:january|february|march|april|may|june|july|"
                                  r"august|september|october|november|december)\s+\d{1,2},?\s+\d{4}\b", text)))
    return {"hash": hashlib.sha256(text.encode()).hexdigest()[:16], "len": len(text), "dates": dates[:40]}


def flag_date(text):
    """A date string of a flag's added_dates, as fingerprint() finds them, read as a date: M/D/YY (20YY),
    M/D/YYYY, "Month D, YYYY" (full month name, the comma optional) or YYYY-MM-DD, any case, surrounding
    spaces ignored. None for anything else, or a date that does not exist."""
    if not isinstance(text, str):
        return None
    t = text.strip().lower()
    try:
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})", t)
        if m:
            month, day, year = (int(x) for x in m.groups())
            return date(2000 + year if len(m.group(3)) == 2 else year, month, day)
        m = re.fullmatch(r"([a-z]+)\s+(\d{1,2}),?\s+(\d{4})", t)
        if m and m.group(1) in MONTHS:
            return date(int(m.group(3)), MONTHS.index(m.group(1)) + 1, int(m.group(2)))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
            return date.fromisoformat(t)
    except ValueError:
        pass
    return None


def write_findings(path, source, generated, findings):
    """Also-emit the shared findings JSON contract (stdout stays unchanged)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(
        {"source": source, "generated": generated, "findings": findings},
        indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--update", action="store_true", help="write the fetched fingerprints as the new baseline")
    ap.add_argument("--json", dest="json_path", metavar="PATH",
                    help="also write findings to PATH (shared JSON contract)")
    args = ap.parse_args()

    rows = json.loads((ROOT / "data" / "grants.json").read_text(encoding="utf-8"))["rows"]
    names = {r["grant_id"]: (r.get("name") or r["grant_id"]) for r in rows}
    old = json.loads(SNAP.read_text(encoding="utf-8")) if SNAP.exists() else {}
    new, changes = {}, []
    flags_path = ROOT / "data" / "row_flags.json"
    flags = json.loads(flags_path.read_text(encoding="utf-8")) if flags_path.exists() else {}
    live_ids = {r["grant_id"] for r in rows}
    flags = {k: v for k, v in flags.items() if k in live_ids
             and (date.today() - date.fromisoformat(v["date"])).days <= 21}
    dead_path = ROOT / "data" / "dead_links.json"
    dead = json.loads(dead_path.read_text(encoding="utf-8")) if dead_path.exists() else {}
    links = {r["grant_id"]: r.get("nofo_url") or r.get("source_url") for r in rows}
    dead = {k: v for k, v in dead.items() if links.get(k) == v["url"]}  # a corrected link starts its own record

    for r in rows:
        url = r.get("nofo_url") or r.get("source_url")
        if not url:
            continue
        gid = r["grant_id"]
        try:
            fp = fingerprint(fetch(url))
        except Exception as e:
            changes.append(("UNREACHABLE", gid, f"{type(e).__name__}: {str(e)[:60]}", url))
            new[gid] = old.get(gid, {})  # keep prior baseline
            why, today = gone(e), date.today().isoformat()
            if why:
                dead[gid] = {"url": url, "error": why, "since": dead.get(gid, {}).get("since", today), "last": today}
            continue
        dead.pop(gid, None)
        new[gid] = {**fp, "url": url}
        prev = old.get(gid)
        # A corrected link is another page: its dates are not news against the old page's.
        if not prev or prev.get("url", url) != url:
            changes.append(("NEW", gid, "no prior snapshot of this page — baseline set", url))
        elif prev.get("hash") != fp["hash"]:
            # Only new dates on the page are a signal; byte churn from rotating
            # banners and tokens caused ~110 false alarms in v3.
            added = set(fp["dates"]) - set(prev.get("dates", []))
            if added:
                earlier = flags.get(gid) or {}
                if earlier and earlier["date"] > max(str(r.get(k) or "") for k in ("last_verified", "recheck_tried")):
                    added |= set(earlier["added_dates"]) & set(fp["dates"])   # no check has looked into those yet
                # A flag holds six: the latest, so that a pile of posting dates never hides a deadline.
                added = sorted(added, key=lambda d: (flag_date(d) or date.min, d), reverse=True)[:6]
                changes.append(("CHANGED", gid, f"new dates on the page: {', '.join(added)}", url))
                flags[gid] = {"date": date.today().isoformat(), "added_dates": added, "url": url}

    flags_path.write_text(json.dumps(flags, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    dead_path.write_text(json.dumps(dead, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import runlog
    runlog.record("nofo_watch", "ok", checked=len(new),
                  changed=sum(1 for c in changes if c[0] == "CHANGED"),
                  unreachable=sum(1 for c in changes if c[0] == "UNREACHABLE"), dead_links=len(dead))
    print(f"NOFO watch — {date.today()} · {len(new)} pages checked\n" + "=" * 70)
    order = {"CHANGED": 0, "UNREACHABLE": 1, "NEW": 2}
    for kind, gid, detail, url in sorted(changes, key=lambda c: order[c[0]]):
        print(f"  [{kind:11}] {gid:30} {detail}")
        if kind in ("CHANGED", "UNREACHABLE"):
            print(f"                {url}")
    if not any(c[0] == "CHANGED" for c in changes):
        print("  no content changes vs the last snapshot.")

    if args.update or not SNAP.exists():
        SNAP.write_text(json.dumps(new, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"\n  ✓ baseline written to {SNAP.relative_to(ROOT)}")
    else:
        print("\n  (run with --update to save this as the new baseline)")

    if args.json_path:
        kind_map = {"CHANGED": "changed", "UNREACHABLE": "unreachable"}
        findings = []
        for kind, gid, detail, url in changes:
            if kind not in kind_map:  # omit NEW first-seen baseline entries
                continue
            fp_hash = new.get(gid, {}).get("hash", "") if kind == "CHANGED" else ""
            findings.append({
                "kind": kind_map[kind],
                "id": gid,
                "title": names.get(gid, gid),
                "detail": detail,
                "url": url,
                "fingerprint": fp_hash,
            })
        write_findings(args.json_path, "nofo_watch", date.today().isoformat(), findings)


if __name__ == "__main__":
    main()
