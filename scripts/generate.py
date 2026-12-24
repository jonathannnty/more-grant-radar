#!/usr/bin/env python3
"""MORE Grant Radar — engine generator.

Reads data/grants.json (engine-owned source of truth) and emits:
  data/radar.csv          exact Data_Auto schema, engine-sorted (act-now band by
                          deadline, then priority desc) — the Sheet imports this
  data/archive.csv        expired/decided rows, appended with a reason (never deleted)
  ics/<grant_id>.ics      all-day deadline event with a -3 day alarm, per dated row
  docs/index.html         the internal Radar: site/template.html with the data payload injected
  docs/providers/index.html  the grant finder: site/dashboard.html with finder-only data
  docs/team/index.html    the team page: site/dashboard.html with public fields, no owner data
  docs/assets/            the two dashboard pages' scripts, styles, fonts and images
  apps_script/setup.gs    seed CSV + state directory injected between markers

Non-negotiables enforced here: every row needs a primary source URL and a
last_verified stamp; expired rows move to the archive with a reason; humans own
Team, this file owns Data_Auto.

Usage: python scripts/generate.py [--today YYYY-MM-DD]
"""
import argparse
import csv
import io
import json
import math
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta, timezone
from html import escape as escape_html
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import accelerators  # noqa: E402  (feature 3c/4a/4b: eligibility, reg alerts, fit drafts, checklist)
import runlog  # noqa: E402

from public_grants import closed_grants, encode_public_payload, finder_data, team_data

ROOT = Path(__file__).resolve().parents[1]

COLS = [
    "grant_id", "name", "funder", "program", "channel", "state", "path",
    "forprofit_direct", "category", "accessible_usd", "pool_usd", "deadline",
    "cycle_watch", "likelihood", "priority", "heart", "nofo_url", "source_url",
    "portal", "accounts_needed", "match_required", "page_limit", "attachments",
    "scoring_map", "effort_hrs", "kit_type", "kit_url", "last_verified",
    "next_check", "found_date",
    "subcontract_path", "award_date", "outreach_by", "prep_needed", "funded_list_source",
]

DATE_FIELDS = ["deadline", "cycle_watch", "last_verified", "next_check", "found_date",
               "award_date", "outreach_by"]
DIR_COLS = ["state", "agency", "url", "settlement_url", "notes"]
# The finder's Exhibit E wording, for applicants to paste. It is embedded in the finder's data.
LANGUAGE_FILE = "exhibit_e_language.json"
# Copied from site/ to docs/assets/ on every build. A missing one, or a missing site/dashboard.html
# or LANGUAGE_FILE, stops the build before the finder and the team page are written.
DASHBOARD_ASSETS = (
    "dashboard.css", "dashboard.mjs", "grant-matching.mjs", "more-logo.avif",
    "providers.css", "provider-icons.svg", "octicons-license.txt", "more-favicon.ico", "more-favicon.png",
    "provider-share.png", "inter-latin.woff2", "inter-license.txt",
)


def parse_date(v):
    if not v:
        return None
    return date.fromisoformat(str(v))


def validate(row, today):
    errors = []
    for req in ("grant_id", "name", "funder", "channel", "path", "heart"):
        if not row.get(req):
            errors.append(f"missing {req}")
    if not (row.get("nofo_url") or row.get("source_url")):
        errors.append("no primary source URL (nofo_url/source_url)")
    if not row.get("last_verified"):
        errors.append("no last_verified stamp — a row may not enter Data_Auto unverified")
    lk = row.get("likelihood")
    if not isinstance(lk, (int, float)) or not 1 <= lk <= 5:
        errors.append(f"likelihood must be 1-5, got {lk!r}")
    for f in DATE_FIELDS:
        if row.get(f):
            try:
                parse_date(row[f])
            except ValueError:
                errors.append(f"{f} is not YYYY-MM-DD: {row[f]!r}")
    for f in ("accessible_usd", "pool_usd", "effort_hrs"):
        if row.get(f) is not None and not isinstance(row[f], (int, float)):
            errors.append(f"{f} must be a number or null, got {row[f]!r}")
    return errors


def priority(row):
    acc = row.get("accessible_usd") or 10
    return round(row["likelihood"] * math.log10(max(acc, 10)), 1)


OUTREACH_LEAD_DAYS = 35  # ~5 weeks before the award list, to reach the funded cohort first


def outreach_date(r):
    """When to start reaching the funded cohort: an explicit outreach_by if set,
    else award_date minus the lead time (subcontract / post-award rows only)."""
    if r.get("outreach_by"):
        return parse_date(r["outreach_by"])
    if r.get("subcontract_path") and r.get("award_date"):
        return parse_date(r["award_date"]) - timedelta(days=OUTREACH_LEAD_DAYS)
    return None


def effective_date(r):
    """The date that drives urgency/sorting. For a subcontract row it's the
    outreach window (its application deadline isn't MORE's window); else the deadline."""
    if r.get("subcontract_path"):
        od = outreach_date(r)
        if od:
            return od
    return parse_date(r.get("deadline"))


def effective_expiry(r):
    """When a row leaves the radar. A subcontract row lives through the post-award
    outreach window (award_date + 60d), not its application deadline."""
    if r.get("subcontract_path") and r.get("award_date"):
        return parse_date(r["award_date"]) + timedelta(days=60)
    return parse_date(r.get("deadline"))


def sort_rows(rows, today):
    act, watch = [], []
    for r in rows:
        d = effective_date(r)
        if d and 0 <= (d - today).days <= 45:
            act.append(r)
        else:
            watch.append(r)
    act.sort(key=lambda r: effective_date(r))
    watch.sort(key=lambda r: r["priority"], reverse=True)
    return act + watch


def csv_text(rows, cols):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in cols})
    return buf.getvalue()


def ics_escape(s):
    return str(s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def vevent(row, dtstart, title, kind):
    """One all-day VEVENT with −14d and −3d popup reminders."""
    uid = f"{row['grant_id']}-{kind}-{dtstart}@more-grant-radar"
    link = row.get("nofo_url") or row.get("source_url") or ""
    desc = ics_escape(f"{row.get('heart', '')}\n\nPath: {row.get('path', '')} · Priority {row.get('priority', '')}\n{link}")
    lines = [
        "BEGIN:VEVENT", f"UID:{uid}",
        f"DTSTAMP:{date.today().strftime('%Y%m%d')}T120000Z",
        f"DTSTART;VALUE=DATE:{dtstart}", f"SUMMARY:{ics_escape(title)}",
        f"DESCRIPTION:{desc}",
    ]
    if link:
        lines.append(f"URL:{link}")
    for trig in ("-P14D", "-P3D"):
        lines += ["BEGIN:VALARM", f"TRIGGER:{trig}", "ACTION:DISPLAY",
                  f"DESCRIPTION:{ics_escape(title)}", "END:VALARM"]
    lines.append("END:VEVENT")
    return lines


def write_ics(row, out_dir):
    if row.get("subcontract_path") and row.get("outreach_by"):
        d = row["outreach_by"].replace("-", "")
        title = f"[Grant Radar] {row['name']} — outreach window (award list ~{row.get('award_date', 'TBD')})"
        kind = "outreach"
    else:
        d = row["deadline"].replace("-", "")
        title = f"[Grant Radar] {row['name']} — due"
        kind = "due"
    ics = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MORE Grant Radar//EN"]
                      + vevent(row, d, title, kind)
                      + ["END:VCALENDAR", ""])
    (out_dir / f"{row['grant_id']}.ics").write_text(ics, encoding="utf-8", newline="")


def write_combined_ics(rows, out_path):
    """One subscribable feed of every dated deadline + cycle-watch reminder.
    Subscribe in Google Calendar via 'From URL' → the Pages URL of this file;
    it auto-updates as the engine republishes."""
    body = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MORE Grant Radar//EN",
            "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
            "X-WR-CALNAME:MORE Grant Radar — Deadlines",
            "X-WR-CALDESC:Funding deadlines and cycle-watch dates for MORE clinician training.",
            "REFRESH-INTERVAL;VALUE=DURATION:PT12H", "X-PUBLISHED-TTL:PT12H"]
    n = 0
    for r in rows:
        if r.get("subcontract_path") and r.get("outreach_by"):
            body += vevent(r, r["outreach_by"].replace("-", ""),
                           f"[Grant Radar] {r['name']} — outreach window (award ~{r.get('award_date', 'TBD')})", "outreach")
            n += 1
        elif r.get("deadline"):
            body += vevent(r, r["deadline"].replace("-", ""), f"[Grant Radar] {r['name']} — due", "due")
            n += 1
        elif r.get("cycle_watch"):
            body += vevent(r, r["cycle_watch"].replace("-", ""), f"[Grant Radar] {r['name']} — cycle watch", "watch")
            n += 1
    body += ["END:VCALENDAR", ""]
    out_path.write_text("\r\n".join(body), encoding="utf-8", newline="")
    return n


def load_team(path):
    """Optional data/team.csv (exported from the Sheet's Team tab) overlays
    status/owner/next_action onto the site. Humans own that data; we only read it."""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {r["grant_id"].strip(): r for r in csv.DictReader(f) if r.get("grant_id")}


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default
    except (json.JSONDecodeError, OSError):
        return default


# Every automated job and how old its last run may be before the site calls it stalled.
JOBS = [
    ("scan_grants_gov", "Federal grants · grants.gov", 2),
    ("scan_sam", "Federal contracts · SAM.gov", 2),
    ("scan_states", "States, counties & settlement funds", 2),
    ("nofo_watch", "Tracked pages · deadline changes", 2),
    ("promote_leads", "New-lead intake", 2),
    ("ai_pass", "AI verification + state sweep · weekly", 8),
    ("daily_recheck", "Customer page re-read · daily", 2),
    ("winners", "Funded-cohort feed · monthly", 32),
    ("notify", "Email alerts", 2),
    ("check_site", "Site check before publishing", 2),
]


def build_health(today):
    """Latest run of every job from data/runs.json, judged against its cadence."""
    runs = read_json(ROOT / "data" / "runs.json", [])
    latest = {}
    for r in runs:
        latest[r.get("phase")] = r
    out = []
    for phase, label, max_age in JOBS:
        r = latest.get(phase)
        if not r:
            out.append({"phase": phase, "label": label, "last": None, "status": "never", "why": "", "note": "",
                        "counts": {}, "max_age": max_age, "ok": False})
            continue
        last = r["ts"][:10]
        age = (today - date.fromisoformat(last)).days
        # What the job itself says is wrong: the first part of its note (the rest is detail).
        why = r.get("note", "").split(" · ")[0] if r.get("status") in ("skipped", "behind") else ""
        out.append({"phase": phase, "label": label, "last": r["ts"], "status": r.get("status"), "why": why,
                    "note": r.get("note", ""), "counts": r.get("counts", {}), "max_age": max_age,
                    "ok": runlog.worked(r) and age <= max_age})
    return out


def coverage_stamp(c, health, fallback):
    h = next((x for x in health if x["phase"] == c.get("phase")), None)
    if not h:
        return fallback
    if not h["last"]:
        return "not running yet"
    counts = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in list(h["counts"].items())[:3])
    flag = "" if h["ok"] else " · ⚠ overdue" if h["status"] != "skipped" else " · ⚠ skipped"
    return f"last run {h['last'][:10]}" + (f" · {counts}" if counts else "") + flag


def inject(path, start, end, payload, label):
    text = path.read_text(encoding="utf-8")
    i, j = text.find(start), text.find(end)
    if i == -1 or j == -1:
        print(f"  ! marker {start!r} not found in {path.name} — skipped {label}")
        return
    path.write_text(text[: i + len(start)] + "\n" + payload + "\n" + text[j:], encoding="utf-8")
    print(f"  ✓ {label} → {path.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", default=date.today().isoformat())
    args = ap.parse_args()
    today = date.fromisoformat(args.today)

    src = json.loads((ROOT / "data" / "grants.json").read_text(encoding="utf-8"))
    rows, coverage = src["rows"], src.get("coverage", [])

    # Validate — a bad row stops the build rather than shipping bad data.
    # A bad row is left off the site (never shipped) instead of taking the whole
    # site down; the skip is recorded in data/runs.json so the health panel shows it.
    good, skipped = [], []
    for r in rows:
        errs = validate(r, today)
        if errs:
            skipped.append(r.get("grant_id", "<no id>"))
            print(f"INVALID (skipped) {r.get('grant_id', '<no id>')}: {'; '.join(errs)}")
        else:
            good.append(r)
    rows = good

    # Expire → archive with a reason, never silent deletion.
    active, expired = [], []
    for r in rows:
        d = effective_expiry(r)
        if d and d < today:
            expired.append(r)
        else:
            active.append(r)
    if expired:
        arch = ROOT / "data" / "archive.csv"
        new_file = not arch.exists()
        already = set()
        if not new_file:
            with arch.open(encoding="utf-8", newline="") as f:
                already = {(r.get("grant_id"), r.get("deadline")) for r in csv.DictReader(f)}
        fresh = [r for r in expired if (r["grant_id"], r.get("deadline") or "") not in already]
        with arch.open("a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS + ["archived_on", "reason"], extrasaction="ignore", lineterminator="\n")
            if new_file:
                w.writeheader()
            for r in fresh:  # once per (row, cycle): the daily rebuild must not re-append
                w.writerow({**{c: r.get(c, "") for c in COLS}, "archived_on": today.isoformat(), "reason": "expired"})
        ids = ", ".join(r["grant_id"] for r in fresh)
        print(f"  → archived {len(fresh)} newly expired row(s){': ' + ids if ids else ''}")

    for r in active:
        r["priority"] = priority(r)
        od = outreach_date(r)
        if od:
            r["outreach_by"] = od.isoformat()
    active = sort_rows(active, today)

    # Freshness check (warn — the Monday sync fixes these).
    for r in active:
        age = (today - parse_date(r["last_verified"])).days
        if age > 7:
            print(f"  ⚠ stale: {r['grant_id']} last verified {age}d ago")

    # radar.csv
    radar_csv = csv_text(active, COLS)
    (ROOT / "data" / "radar.csv").write_text(radar_csv, encoding="utf-8")
    print(f"  ✓ data/radar.csv — {len(active)} rows")

    # .ics per dated row
    ics_dir = ROOT / "ics"
    ics_dir.mkdir(exist_ok=True)
    for old in ics_dir.glob("*.ics"):
        old.unlink()
    dated = [r for r in active if r.get("deadline") or (r.get("subcontract_path") and r.get("outreach_by"))]
    for r in dated:
        write_ics(r, ics_dir)
    print(f"  ✓ ics/ — {len(dated)} calendar file(s)")

    docs_dir = ROOT / "docs"
    docs_dir.mkdir(exist_ok=True)
    n_feed = write_combined_ics(active, docs_dir / "deadlines.ics")
    print(f"  ✓ docs/deadlines.ics — subscribable feed, {n_feed} event(s)")

    # Internal Radar (docs/index.html): template + payload + Team overlay for status/owner.
    # The finder and the team page get their own data below, without owner data.
    team = load_team(ROOT / "data" / "team.csv")
    profile_file = ROOT / "data" / "profile.json"
    profile = json.loads(profile_file.read_text(encoding="utf-8")) if profile_file.exists() else {"gates": {}}
    site_rows = []
    for r in active:
        t = team.get(r["grant_id"], {})
        try:
            elig_label, elig_note = accelerators.eligibility_label(r, profile)
            extras = {"elig_label": elig_label, "elig_note": elig_note,
                      "reg_alert": "" if r.get("subcontract_path") else accelerators.reg_alert(r, today),
                      "fit_draft": accelerators.fit_draft(r),
                      "checklist": accelerators.checklist(r, today)}
        except Exception as e:  # malformed field: show the row plainly rather than crash the site
            print(f"  ⚠ accelerators failed for {r['grant_id']}: {type(e).__name__}: {e}")
            skipped.append(r["grant_id"] + " (partial)")
            extras = {"elig_label": "Verify eligibility", "elig_note": "", "reg_alert": "",
                      "fit_draft": "", "checklist": []}
        # Only the team page reads team_fit: a fault in its rating must not cost the internal page the details above.
        try:
            extras["team_fit"] = accelerators.direct_application_fit(r, profile)
        except Exception as e:
            print(f"  ⚠ team rating failed for {r['grant_id']}: {type(e).__name__}: {e}")
            skipped.append(r["grant_id"] + " (team rating)")
            extras["team_fit"] = "confirm"
        site_rows.append({**r, "status": t.get("status") or "New", "owner": t.get("owner") or "",
                          "next_action": t.get("next_action") or "", **extras})
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        runlog.record("generate", "ok" if not skipped else "partial",
                      note=("skipped: " + ", ".join(skipped)) if skipped else "", rows=len(site_rows),
                      skipped=len(skipped))
    except Exception:
        pass
    health = build_health(today)
    flags = read_json(ROOT / "data" / "row_flags.json", {})
    for r in site_rows:
        if r["grant_id"] in flags:
            r["page_flag"] = flags[r["grant_id"]]
    leads_doc = read_json(ROOT / "data" / "leads.json", {"leads": []})
    site_leads = [l for l in leads_doc.get("leads", []) if l.get("status") == "new"]
    site_leads.sort(key=lambda l: (l.get("deadline") or "9999", -len(l.get("fit_terms") or [])))
    closed_recent = sum(1 for l in leads_doc.get("leads", []) if l.get("status") == "expired")
    for c in coverage:
        c["stamp"] = coverage_stamp(c, health, c.get("stamp", ""))
    payload = "const RADAR = " + encode_public_payload(
        {"today": today.isoformat(),
         "built_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "rows": site_rows, "coverage": coverage, "health": health,
         "leads": site_leads, "leads_closed": closed_recent}) + ";"
    print(f"  ✓ payload: {len(site_leads)} open leads · health for {len(health)} jobs")
    # Optional live feed URL (Apps Script Web App /exec) — one line in data/feed_url.txt.
    feed_file = ROOT / "data" / "feed_url.txt"
    feed_url = feed_file.read_text(encoding="utf-8").strip() if feed_file.exists() else ""
    html = (ROOT / "site" / "template.html").read_text(encoding="utf-8")
    html = (html.replace("/*__RADAR_DATA__*/", payload)
                .replace("__BUILD_STAMP__", stamp)
                .replace("__TEAM_FEED_URL__", feed_url))
    if feed_url:
        print(f"  ✓ live feed wired: {feed_url}")
    (docs_dir / ".nojekyll").touch()
    (docs_dir / "index.html").write_text(html, encoding="utf-8")
    print("  + docs/index.html (GitHub Pages)")
    missing = [name for name in ("dashboard.html", LANGUAGE_FILE) + DASHBOARD_ASSETS if not (ROOT / "site" / name).exists()]
    if missing:
        raise SystemExit("missing site asset(s): " + ", ".join(missing))
    template = (ROOT / "site/dashboard.html").read_text(encoding="utf-8")
    language = json.loads((ROOT / "site" / LANGUAGE_FILE).read_text(encoding="utf-8"))
    public_site = os.environ.get("RADAR_SITE_URL", "https://jonathannnty.github.io/more-grant-radar/")
    public_site = escape_html(public_site.rstrip("/") + "/")
    for audience, title, data in (
            ("providers", "Grants for healthcare organizations",
             {**finder_data(site_rows, today, closed_grants(expired)), "language": language}),
            ("team", "Grants for More Therapy", team_data(site_rows, today))):
        directory = docs_dir / audience
        directory.mkdir(exist_ok=True)
        dashboard_payload = encode_public_payload(data)
        omit = "team-only" if audience == "providers" else "provider-only"
        audience_template = re.sub(rf"^ *<!-- {omit} -->\n.*?^ *<!-- /{omit} -->\n", "", template, flags=re.MULTILINE | re.DOTALL)
        audience_template = re.sub(r"^ *<!-- /?(?:provider|team)-only -->\n", "", audience_template, flags=re.MULTILINE)
        page = (audience_template.replace("__DASHBOARD_TITLE__", title)
                        .replace("__DASHBOARD_AUDIENCE__", audience)
                        .replace("__RADAR_SITE_URL__", public_site)
                        .replace("/*__DASHBOARD_DATA__*/", dashboard_payload))
        (directory / "index.html").write_text(page, encoding="utf-8")
        print(f"  + docs/{audience}/index.html")
    asset_dir = docs_dir / "assets"
    asset_dir.mkdir(exist_ok=True)
    for filename in DASHBOARD_ASSETS:
        shutil.copyfile(ROOT / "site" / filename, asset_dir / filename)

    # Apps Script seed payload
    gs = ROOT / "apps_script" / "setup.gs"
    if gs.exists():
        inject(gs, "// <<RADAR_CSV>>", "// <<END_RADAR_CSV>>",
               "var SEED_RADAR_CSV = " + json.dumps(radar_csv) + ";", "seed CSV")
        directory = src.get("state_directory", [])
        dir_csv = csv_text(directory, DIR_COLS) if directory else ""
        inject(gs, "// <<DIRECTORY_CSV>>", "// <<END_DIRECTORY_CSV>>",
               "var STATE_DIRECTORY_CSV = " + json.dumps(dir_csv) + ";", "state directory")

    hot = [r for r in active if effective_date(r) and (effective_date(r) - today).days <= 14]
    print(f"Done. {len(active)} active rows · {len(hot)} inside 14 days" +
          (f" ({', '.join(r['grant_id'] for r in hot)})" if hot else ""))


if __name__ == "__main__":
    main()
