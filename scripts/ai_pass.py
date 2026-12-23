#!/usr/bin/env python3
"""Weekly AI verification + discovery pass. Replaces the human Monday triage.

Three jobs, in priority order, inside one cost budget:
  1. Verify new leads (data/leads.json) against their primary pages. Verified
     opportunities become rows in data/grants.json; the rest are marked
     rejected/watch with a reason, so nothing is silently dropped.
  2. Re-check tracked rows that are due (next_check passed, the page watcher saw
     new dates since the last check, or the deadline passed within 120 days, to
     find the next cycle), most needed first (see recheck_order).
  3. Discovery sweep: a rotating slice of states (all 50 + DC every ~10 weeks)
     for open opioid-settlement / behavioral-health money at state, county and
     city level.

Uses Claude (Anthropic API) with the server-side web_search and web_fetch tools
and one strict client tool, submit_verdict. Every row it writes still has to
pass generate.py's validation, must cite a page Claude actually fetched (or the
scanner's own lead URL), and may not cite a known SEO-farm domain.

Needs ANTHROPIC_API_KEY. Without it the pass records "skipped: no key" in
data/runs.json, which the site shows, and exits 0.

Usage: python scripts/ai_pass.py [--today YYYY-MM-DD] [--max-usd 12] [--dry-run]
"""
import argparse
import json
import os
import re
import sys
import unicodedata
import urllib.parse
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runlog  # noqa: E402
from generate import validate, priority  # noqa: E402
import accelerators  # noqa: E402

STR_FIELDS = ("name", "funder", "program", "channel", "state", "path", "forprofit_direct", "category",
              "heart", "eligibility", "nofo_url", "source_url", "portal", "accounts_needed",
              "match_required", "page_limit", "attachments", "scoring_map", "kit_type", "notes",
              "applicant_types_quote", "service_area_quote", "status_quote")
NUM_FIELDS = ("accessible_usd", "pool_usd", "effort_hrs")


def normalize(row):
    """Coerce model output to the shapes the site code expects (strings, numbers). The detail lists
    (applicant_types, service_areas, requirements, milestones) are left as sent: ground_details
    checks their shape and drops one that is not a list. So are provider_summary, service_area_label
    and deadline_time_label, which reach the finder: a value that is not text is dropped by
    clean_provider_summary or ground_details, not turned into text."""
    for k in STR_FIELDS:
        v = row.get(k)
        if isinstance(v, list):
            row[k] = "; ".join(str(x) for x in v)
        elif isinstance(v, dict):
            row[k] = "; ".join(f"{a}: {b}" for a, b in v.items())
        elif v is not None and not isinstance(v, str):
            row[k] = str(v)
    for k in NUM_FIELDS:
        v = row.get(k)
        if isinstance(v, str):
            digits = re.sub(r"[^0-9.]", "", v)
            row[k] = float(digits) if digits.count(".") == 1 else (int(digits) if digits else None)
        elif v is not None and not isinstance(v, (int, float)):
            row[k] = None
    if isinstance(row.get("likelihood"), (int, float, str)):
        try:
            row["likelihood"] = max(1, min(5, int(round(float(row["likelihood"])))))
        except ValueError:
            pass
    if isinstance(row.get("aliases"), str):
        row["aliases"] = [row["aliases"]]
    return row


def smoke(row, today):
    """Run the same per-row code the site build runs; any crash rejects the row."""
    r = dict(row)
    r["priority"] = priority(r)
    accelerators.eligibility_label(r, {"gates": {}})
    accelerators.reg_alert(r, today)
    accelerators.fit_draft(r)
    accelerators.checklist(r, today)
    json.dumps(r, ensure_ascii=False)

ROOT = Path(__file__).resolve().parents[1]
GRANTS = ROOT / "data" / "grants.json"
LEADS = ROOT / "data" / "leads.json"
FLAGS = ROOT / "data" / "row_flags.json"
PROMPT = (ROOT / "agent" / "ai_pass_prompt.md").read_text(encoding="utf-8")

# Sonnet 5.5: half Opus price; every date/amount it writes is checked against the fetched page text.
# Sonnet verifies leads and re-checks rows (comparable to Opus there, ~1/4 the cost on a
# 2026-10-21 side-by-side); Opus keeps the open-ended state sweep, where Sonnet found nothing.
MODEL = os.environ.get("AI_PASS_MODEL", "claude-sonnet-5-5")
SWEEP_MODEL = os.environ.get("AI_PASS_SWEEP_MODEL", "claude-opus-5-5")
SWEEP_RESERVE = float(os.environ.get("AI_PASS_SWEEP_RESERVE_USD", "4"))
RECHECK_RESERVE = 1.5   # dollars above the sweep reserve that leads leave for the re-checks
PRICES = {"claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0)}
PRICE_SEARCH = 10.0 / 1000
MAX_TURNS = 24
MAX_CUT_OFFS = 2   # answers cut off at max_tokens that a conversation may go on after
CUT_OFF_RESEND = "Your answer was cut off. Resend this verdict alone, shorter."
CUT_OFF_CONTINUE = "Your answer was cut off. Continue."
POISONED = ("grantfinder", "grantsights", "grantarchive", "grantwatch", "instrumentl", "grantforward")
STATES_ROTATION = ["CA", "TX", "FL", "NY", "PA", "OH", "IL", "MI", "NC", "GA", "NJ", "VA", "WA", "AZ",
                   "MA", "TN", "IN", "MO", "MD", "WI", "CO", "MN", "SC", "AL", "LA", "KY", "OR", "OK",
                   "CT", "UT", "IA", "NV", "AR", "MS", "KS", "NM", "NE", "ID", "WV", "HI", "NH", "ME",
                   "RI", "MT", "DE", "SD", "ND", "AK", "DC", "VT", "WY"]
STATES_PER_WEEK = 5
# Fields people own (or that record history): the AI pass never overwrites them.
KEEP_HUMAN = {"found_date", "kit_url", "kit_type", "subcontract_path", "award_date", "outreach_by",
              "prep_needed", "funded_list_source"}
# Who-can-apply details: the model sends them with quotes; ground_details keeps only what it finds.
ORG_TYPES = ("nonprofit", "for-profit", "government", "tribal", "higher-education")
APP_STATUS = ("open", "announced", "watch", "closed")
MILESTONE_KINDS = ("letter-of-intent", "registration", "pre-application", "conference", "portal-access", "other")
SERVICE_AREA = re.compile(r"^(US|[A-Z]{2}(:[a-z0-9-]+)?)$")
# The 50 states and DC: the finder's state list (site/dashboard.mjs stateCodes). A service area in any other
# state code could never match a visitor's state.
STATE_CODES = frozenset("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH "
                        "NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
CODE_OWNED = ("details_checked_on", "timing_verified", "recheck_tried")   # never taken from the model
QUOTE_MIN = 20   # letters and digits a quote must have, so a few common words cannot match by chance
# When a trigger field changes, the details of its group that the same check did not supply are removed.
DATE_TRIGGERS = ("deadline", "nofo_url", "source_url")
DATE_DETAILS = ("deadline_at", "deadline_time_label", "timing_verified", "milestones", "milestones_checked",
                "opens_on", "application_status", "status_quote")
APPLICANT_TRIGGERS = ("eligibility", "state", "path", "nofo_url", "source_url")
APPLICANT_DETAILS = ("applicant_types", "applicant_types_complete", "applicant_types_incomplete",
                     "applicant_types_quote", "requirements", "requirements_checked", "service_areas",
                     "service_area_label", "service_area_quote")
# Each group with its triggers and the quote that shows its details were checked against a page.
DETAIL_GROUPS = ((DATE_TRIGGERS, DATE_DETAILS, "status_quote"),
                 (APPLICANT_TRIGGERS, APPLICANT_DETAILS, "applicant_types_quote"))
RECHECK_DAYS = 7          # days to the next re-check
DETAIL_RECHECK_DAYS = 21  # ... after a check that verified everything in DETAILS_CHECKED_NEEDS
# What one check must supply for details_checked_on to be stamped. Not service_area_quote: the finder's
# match does not read service areas.
DETAILS_CHECKED_NEEDS = frozenset({"applicant_types_quote", "status_quote", "requirements_checked",
                                   "milestones_checked"})
PROVIDER_PATHS = ("Line-item", "Sub", "Direct/Sub")   # routes a provider like MORE can take
DUE_SOON_DAYS = 45        # a deadline this close puts any row in the second re-check tier
DETAIL_FRESH_DAYS = 30    # details checked this recently count as covered in the run stamp

VERDICT_TOOL = {
    "name": "submit_verdict",
    "description": ("Record your conclusion on one funding opportunity. Call once per opportunity. "
                    "row_json must be a JSON object encoded as a string (see the brief for the schema). For add/watch it MUST include "
                    "grant_id, name, funder, channel, path, heart, likelihood and source_url."),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "decision": {"type": "string", "enum": ["add", "update", "watch", "reject"]},
            "subject": {"type": "string", "description": "lead key or grant_id this verdict is about, or 'new'"},
            "reason": {"type": "string"},
            "row_json": {"type": "string"},
        },
        "required": ["decision", "subject", "reason", "row_json"],
        "additionalProperties": False,
    },
}
SERVER_TOOLS = [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 8},
    {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 12},
]


def domain(u):
    try:
        return urllib.parse.urlparse(u).netloc.lower()
    except ValueError:
        return ""


class Budget:
    def __init__(self, max_usd):
        self.max, self.spent = max_usd, 0.0

    def add(self, usage, model=MODEL):
        pin, pout = (x / 1e6 for x in PRICES.get(model, (4.0, 20.0)))
        if not usage:
            return
        tin = (getattr(usage, "input_tokens", 0) or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
        tin += 0.1 * (getattr(usage, "cache_read_input_tokens", 0) or 0)
        tout = getattr(usage, "output_tokens", 0) or 0
        stu = getattr(usage, "server_tool_use", None)
        searches = getattr(stu, "web_search_requests", 0) if stu else 0
        self.spent += tin * pin + tout * pout + (searches or 0) * PRICE_SEARCH

    @property
    def left(self):
        return self.max - self.spent


def _row_json_parses(inp):
    """True when a submit_verdict input carries row_json that is a whole JSON object."""
    if not (isinstance(inp, dict) and isinstance(inp.get("row_json"), str)):
        return False
    try:
        return isinstance(json.loads(inp["row_json"]), dict)
    except json.JSONDecodeError:
        return False


def converse(client, budget, task, model=MODEL, log=None, name="conversation", stats=None):
    """Run one task to completion. Returns (verdicts, fetched_urls, fetched_texts).
    An answer cut off at max_tokens is logged (to `log`, as `name`) and counted (stats["cut_off"]); every
    tool call in it is answered in one user message, a submit_verdict whose row_json does not parse with an
    error asking for it again (it is not recorded), and an answer with no tool call is told to continue.
    After MAX_CUT_OFFS cut-offs the next one ends the conversation."""
    log = log if log is not None else []
    stats = stats if stats is not None else Counter()
    messages = [{"role": "user", "content": task}]
    verdicts, fetched, texts = [], set(), []
    cut_offs = 0
    for _ in range(MAX_TURNS):
        if budget.left <= 0:
            break
        resp = client.beta.messages.create(
            model=model, max_tokens=16000,
            system=[{"type": "text", "text": PROMPT, "cache_control": {"type": "ephemeral"}}],
            tools=SERVER_TOOLS + [VERDICT_TOOL],
            output_config={"effort": "medium"},
            messages=messages,
            betas=["server-side-fallback-2026-07-01"],
            extra_body={"fallbacks": "default"},
        )
        budget.add(resp.usage, model)
        if resp.stop_reason == "refusal":
            break
        for b in resp.content:
            if b.type == "server_tool_use" and b.name == "web_fetch":
                u = (b.input or {}).get("url")
                if u:
                    fetched.add(u)
            elif b.type in ("web_fetch_tool_result", "code_execution_tool_result",
                            "bash_code_execution_tool_result"):
                texts.extend(page_texts(b.model_dump()))
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "max_tokens":
            cut_offs += 1
            stats["cut_off"] += 1
            log.append(f"{name}: answer cut off at max_tokens")
            results = []
            for b in resp.content:
                if b.type != "tool_use":
                    continue
                if b.name == "submit_verdict" and not _row_json_parses(b.input):
                    results.append({"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                                    "content": CUT_OFF_RESEND})
                    continue
                if b.name == "submit_verdict":
                    verdicts.append(dict(b.input))
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": "recorded"})
            if cut_offs > MAX_CUT_OFFS:
                log.append(f"{name}: stopped after {cut_offs} answers cut off at max_tokens")
                break
            # Never send a list that ends on the assistant turn: that request is refused.
            messages.append({"role": "user", "content": results or CUT_OFF_CONTINUE})
            continue
        if resp.stop_reason == "pause_turn":
            continue
        calls = [b for b in resp.content if b.type == "tool_use" and b.name == "submit_verdict"]
        if not calls:
            break
        results = []
        for c in calls:
            verdicts.append(dict(c.input))
            results.append({"type": "tool_result", "tool_use_id": c.id, "content": "recorded"})
        messages.append({"role": "user", "content": results})
        if resp.stop_reason == "end_turn":
            break
    return verdicts, fetched, texts


def page_texts(d):
    """Text of fetched pages inside a result block (HTML/markdown text, or a PDF's text)."""
    out = []
    c = d.get("content") or {}
    if isinstance(c, dict) and c.get("type") == "web_fetch_result":
        src = (c.get("content") or {}).get("source") or {}
        if src.get("type") == "text":
            out.append(src.get("data") or "")
        elif src.get("type") == "base64" and "pdf" in (src.get("media_type") or ""):
            try:
                import base64
                import io
                from pypdf import PdfReader
                rd = PdfReader(io.BytesIO(base64.b64decode(src["data"])))
                out.append(" ".join((pg.extract_text() or "") for pg in rd.pages[:40]))
            except Exception:
                pass
    elif isinstance(c, dict) and c.get("stdout"):
        out.append(c["stdout"])  # filtered page text the model printed via code execution
    return out


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december"]


def _flat(t):
    t = t.lower().replace("\\u00a0", " ").replace(" ", " ")
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", t)
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)  # 1,247,611 -> 1247611
    return re.sub(r"[\s,*_]+", " ", t)


def date_on_page(iso, blob):
    """True if the date appears in any common US/ISO spelling."""
    y, m, d = (int(x) for x in iso.split("-"))
    mon = MONTHS[m - 1]
    pats = [rf"\b({mon}|{mon[:3]}\.?|{mon[:4]}\.?) 0?{d} {y}\b", rf"\b0?{d} ({mon}|{mon[:3]}) {y}\b",
            rf"\b0?{m}/0?{d}/({y}|{y % 100:02d})\b", rf"\b{iso}\b", rf"\b0?{m}-0?{d}-{y}\b"]
    return any(re.search(p, blob) for p in pats)


def amount_on_page(n, blob):
    n = int(n)
    forms = {f"{n:,}", str(n)}
    if n >= 1_000_000:
        mm = f"{n / 1e6:.2f}".rstrip("0").rstrip(".")
        forms |= {f"{mm} million", f"{mm}m ", f"{mm} m "}
    if n >= 1000 and n % 1000 == 0:
        forms |= {f"{n // 1000}k", f"{n // 1000},000"}
    return any(f in blob for f in forms)


def quote_key(text):
    """The form in which a quote and a page are compared: NFKC, lowercase, markdown links reduced
    to their text, tags removed, then only a-z and 0-9. Spaces go too, so a word hyphenated across
    a PDF line break still matches, and curly quotes, dashes and markdown marks never matter."""
    t = unicodedata.normalize("NFKC", str(text or "")).lower()
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)   # markdown link -> its text
    t = re.sub(r"<[^>]+>", " ", t)                    # stray tags
    return re.sub(r"[^a-z0-9]+", "", t)


def quote_on_page(quote, pages):
    """True if the quote is on one of the pages (fetched page texts, each kept apart). A quote may
    skip words with ... or the ellipsis character; every piece must then be on the same page.
    False when the quote has fewer than QUOTE_MIN letters and digits."""
    return _quote_on_keyed(quote, map(quote_key, pages))


def _quote_on_keyed(quote, keyed_pages):
    """quote_on_page for pages already put through quote_key, so a check keys each page once."""
    if not isinstance(quote, str):
        return False
    parts = [p for p in (quote_key(s) for s in re.split(r"\.{3,}|\u2026", quote)) if p]
    if sum(len(p) for p in parts) < QUOTE_MIN:
        return False
    return any(all(p in page for p in parts) for page in keyed_pages)


def _iso_date(v):
    """True for a real date written YYYY-MM-DD."""
    if not (isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v)):
        return False
    try:
        date.fromisoformat(v)
    except ValueError:
        return False
    return True


# The only date-time form the finder reads (site/grant-matching.mjs offsetPattern, site/dashboard.mjs actionLabel).
FINDER_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})", re.ASCII)


def _time_on_day(v, day):
    """True for an ISO date-time with a UTC offset, written as FINDER_TIME, that falls on `day` (YYYY-MM-DD)."""
    if not (isinstance(v, str) and v[:10] == day and FINDER_TIME.fullmatch(v)):
        return False
    try:
        return datetime.fromisoformat(v).tzinfo is not None
    except ValueError:
        return False


_TIME_12H = re.compile(r"\b(\d{1,2})(?::([0-5]\d))?\s*([ap])\.?\s*m(?![a-z])\.?")
_TIME_24H = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")


def label_time(label):
    """The (hour, minute) a deadline time label names, on a 24-hour clock: 5PM, 5 p.m., 5:00 PM, 11:59 p.m.,
    17:00 or noon. None when the label is not text, names no time, or names more than one. A label that says
    midnight is None too: "12:00 midnight" is not noon, and which day a midnight closes is not read here."""
    if not isinstance(label, str):
        return None
    t = label.lower()
    if re.search(r"\bmidnight\b", t):
        return None
    times = set()
    for h, m, half in _TIME_12H.findall(t):
        if not 1 <= int(h) <= 12:
            return None
        times.add((int(h) % 12 + (12 if half == "p" else 0), int(m or 0)))
    t = _TIME_12H.sub(" ", t)
    times.update((int(h), int(m)) for h, m in _TIME_24H.findall(t))
    if re.search(r"\bnoon\b", t):
        times.add((12, 0))
    return times.pop() if len(times) == 1 else None


def label_in_quote(label, quote):
    """True when the time label is text that is inside the quote, compared as quote_key compares quotes."""
    key = quote_key(label) if isinstance(label, str) else ""
    return bool(key) and isinstance(quote, str) and key in quote_key(quote)


def at_is_label_time(at, label):
    """True when the date-time `at` is at the hour and minute its label names."""
    t = label_time(label)
    if t is None or not isinstance(at, str):
        return False
    try:
        stamp = datetime.fromisoformat(at)
    except ValueError:
        return False
    return (stamp.hour, stamp.minute) == t


# The who-can-apply detail fields the model may send; ground_details checks each one.
DETAIL_FIELDS = ("applicant_types", "applicant_types_complete", "applicant_types_quote", "service_areas",
                 "service_area_label", "service_area_quote", "requirements", "requirements_checked", "milestones",
                 "milestones_checked", "application_status", "status_quote", "opens_on", "deadline_time_label",
                 "deadline_at")


def ground_details(row, cur, texts, log, urls=None, stats=None):
    """Remove from `row` every who-can-apply detail whose quote is not on a page fetched in this
    check, and every detail sent in the wrong shape; the rest of the row is untouched. `row` is
    what the verdict proposes (for an update, the patch); `cur` is the tracked row, if any.
    `urls`, when given, are the addresses an item's source_url may name (fetched in this check,
    or allowed); any other is replaced by the row's source_url.
    Returns the names of the details left in `row`, all of them verified here. When any page text
    was fetched, the checked marks of the requirement and step lists are always among them if the
    list or its mark was sent: True only when earned in this check, else False. With no page text
    nothing is left and the set is empty.
    `stats`, when given, counts the detail fields sent that were kept (details_kept) and dropped
    (details_dropped), for the run stamp."""
    offered = [k for k in DETAIL_FIELDS if row.get(k) is not None]
    verified = _ground_details(row, cur, texts, log, urls)
    if stats is not None and offered:
        kept = sum(1 for k in offered if k in row)
        stats["details_kept"] += kept
        stats["details_dropped"] += len(offered) - kept
    return verified


def _ground_details(row, cur, texts, log, urls):
    """ground_details without the counting."""
    gid = row.get("grant_id") or "new"
    applicant = ("applicant_types", "applicant_types_complete", "applicant_types_quote")
    area = ("service_areas", "service_area_label", "service_area_quote")
    status = ("application_status", "status_quote", "opens_on")
    deadline_time = ("deadline_time_label", "deadline_at")
    sent = DETAIL_FIELDS   # the groups above, the two lists with their marks between area and status
    not_found = "quote not found on a fetched page"

    for k in CODE_OWNED + ("applicant_types_incomplete",):   # written by code only, or retired
        row.pop(k, None)
    for k in sent:   # null means "not sent"
        if k in row and row[k] is None:
            row.pop(k)

    def drop(keys, why):
        gone = [k for k in keys if k in row]
        for k in gone:
            row.pop(k)
        if gone:
            log.append(f"{gid}: {', '.join(gone)} dropped, {why}")

    pages = [t for t in texts if isinstance(t, str) and t]
    if not pages:
        # Nothing can be checked: every detail sent goes, the marks too, and the tracked row keeps
        # the details it has (an unreachable page is not evidence that they changed).
        gone = [k for k in sent if k in row]
        for k in gone:
            row.pop(k)
        if gone:
            log.append(f"{gid}: {len(gone)} details dropped, no page text was fetched")
        return set()
    blob = _flat(" ".join(pages))
    keyed = [quote_key(p) for p in pages]   # each page put in comparable form once per check

    def found(quote):
        return _quote_on_keyed(quote, keyed)

    def item_url(u):
        fallback = row.get("source_url") or (cur or {}).get("source_url")
        if not (isinstance(u, str) and u):
            return fallback
        if urls is None:
            return u
        listed = any(isinstance(x, str) and u.rstrip("/") == x.rstrip("/") for x in urls)
        return u if listed and not any(p in domain(u) for p in POISONED) else fallback

    verified = set()

    if any(k in row for k in applicant):
        types, unknown = row.get("applicant_types"), []
        if isinstance(types, list):
            unknown = [t for t in types if t not in ORG_TYPES]
            for t in unknown:
                log.append(f"{gid}: applicant type {str(t)[:40]!r} dropped, not one of the five")
            types = list(dict.fromkeys(t for t in types if t in ORG_TYPES))
        if not isinstance(types, list):
            drop(applicant, "applicant_types is not a list")
        elif not types:
            drop(applicant, "no applicant type is one of the five")
        elif not found(row.get("applicant_types_quote")):
            drop(applicant, not_found)
        else:
            row["applicant_types"] = types
            # Complete only on the model's own true, and only if every type it listed was mapped. An
            # unearned mark is stored as False, not left out, so an update cannot keep an old True.
            row["applicant_types_complete"] = row.get("applicant_types_complete") is True and not unknown
            verified.update(k for k in applicant if k in row)

    if any(k in row for k in area):
        def area_ok(a):
            return isinstance(a, str) and SERVICE_AREA.fullmatch(a) is not None and (a == "US" or a[:2] in STATE_CODES)
        areas = row.get("service_areas")
        if isinstance(areas, list):
            for a in areas:
                if not area_ok(a):
                    log.append(f"{gid}: service area {str(a)[:40]!r} dropped, not US, ST or ST:place")
            areas = list(dict.fromkeys(a for a in areas if area_ok(a)))
        label = row.get("service_area_label")
        if not isinstance(areas, list):
            drop(area, "service_areas is not a list")
        elif not areas:
            drop(area, "no service area in the US, ST or ST:place form")
        elif not found(row.get("service_area_quote")):
            drop(area, not_found)
        else:
            row["service_areas"] = areas
            if "service_area_label" in row and not (isinstance(label, str) and label.strip()):
                drop(("service_area_label",), "service_area_label is not text")
            verified.update(k for k in area if k in row)

    def ground_items(key, checked, what, problem):
        """Keep the items of row[key] that have a label and no problem. The checked mark is stored
        True only on the model's own true with nothing dropped (pages exist, or we would have
        returned), and False otherwise, so an update cannot keep an old True beside a new list."""
        earned = row.get(checked) is True
        row[checked] = False
        verified.add(checked)
        if key not in row:
            if earned:
                log.append(f"{gid}: {checked} stored as false, sent without {key}")
            return
        items = row[key]
        if not isinstance(items, list):
            drop((key,), f"{key} is not a list")
            return
        kept = []
        for i, item in enumerate(items, 1):
            label = item.get("label") if isinstance(item, dict) else None
            if not (isinstance(label, str) and label.strip()):
                log.append(f"{gid}: {what} {i} dropped, not an item with a label")
                continue
            why = problem(item)
            if why:
                log.append(f"{gid}: {what} {label[:60]!r} dropped, {why}")
                continue
            item = dict(item)
            if not (isinstance(item.get("id"), str) and item["id"].strip()):
                item["id"] = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:60].strip("-") or f"{what}-{i}"
            url = item_url(item.get("source_url"))
            if isinstance(item.get("source_url"), str) and item["source_url"] and url != item["source_url"]:
                log.append(f"{gid}: source_url of {what} {label[:60]!r} replaced, not a page checked in this run")
            item["source_url"] = url
            kept.append(item)
        row[key] = kept
        row[checked] = earned and len(kept) == len(items)
        verified.add(key)

    def requirement_problem(item):
        return None if found(item.get("quote")) else not_found

    def milestone_problem(item):
        day = item.get("date")
        if not found(item.get("quote")):
            return not_found
        if not _iso_date(day):
            return f"date {str(day)[:20]!r} is not YYYY-MM-DD"
        if not date_on_page(day, blob):
            return f"date {day} not found on a fetched page"
        if not date_on_page(day, _flat(item["quote"])):   # a step's date must be its own, not the deadline's
            return f"date {day} is not in its quote"
        return None

    if "requirements" in row or "requirements_checked" in row:
        ground_items("requirements", "requirements_checked", "requirement", requirement_problem)
    if "milestones" in row or "milestones_checked" in row:
        ground_items("milestones", "milestones_checked", "milestone", milestone_problem)
        for m in row.get("milestones", []):
            if m.get("kind") not in MILESTONE_KINDS:
                m["kind"] = "other"
            m["required"] = m.get("required") is True
            if m.get("due_at") is None:
                m.pop("due_at", None)
            elif not _time_on_day(m["due_at"], m["date"]):
                m.pop("due_at")
                log.append(f"{gid}: due_at of milestone {m['label'][:60]!r} dropped, not a time on {m['date']}")

    if any(k in row for k in status):
        if row.get("application_status") not in APP_STATUS:
            drop(status, "application_status is not one of " + ", ".join(APP_STATUS))
        elif not found(row.get("status_quote")):
            drop(status, not_found)
        else:
            row["timing_verified"] = True
            opens = row.get("opens_on")
            if "opens_on" in row and not _iso_date(opens):
                drop(("opens_on",), f"{str(opens)[:20]!r} is not YYYY-MM-DD")
            elif "opens_on" in row and not date_on_page(opens, blob):
                drop(("opens_on",), f"date {opens} not found on a fetched page")
            verified.update(k for k in status + ("timing_verified",) if k in row)

    if any(k in row for k in deadline_time):
        deadline = row["deadline"] if "deadline" in row else (cur or {}).get("deadline")
        evidence = {}
        for ev in ((cur or {}).get("evidence"), row.get("evidence")):
            if isinstance(ev, dict):
                evidence.update(ev)
        quote = evidence.get("deadline_quote")
        label = row.get("deadline_time_label")
        if not deadline:
            drop(deadline_time, "the row has no deadline")
        elif not found(quote):
            drop(deadline_time, "deadline quote not found on a fetched page")
        else:
            # The label must be in the deadline quote, and deadline_at must be the label's time on the deadline day.
            if "deadline_time_label" in row and not (isinstance(label, str) and label.strip()):
                drop(("deadline_time_label",), "deadline_time_label is not text")
            elif "deadline_time_label" in row and not label_in_quote(label, quote):
                drop(("deadline_time_label",), "it is not in the deadline quote")
            if "deadline_at" in row:
                at = row["deadline_at"]
                if "deadline_time_label" not in row:
                    drop(("deadline_at",), "no deadline_time_label kept beside it")
                elif not _time_on_day(at, deadline):
                    drop(("deadline_at",), f"not a time with offset on the deadline {deadline}")
                elif label_time(label) is None:
                    drop(("deadline_at",), f"the time in {label[:40]!r} cannot be read")
                elif not at_is_label_time(at, label):
                    drop(("deadline_at",), f"its time is not the {label[:40]} of the label")
            verified.update(k for k in deadline_time if k in row)
    return verified


# provider_summary is the one sentence the finder shows under "How MORE fits". These are the rules the
# sentences already on the finder were held to (apply_provider_summaries.py in the support notes of
# plan 3); keep the two in step.
SUMMARY_MAX = 300
SUMMARY_FORBIDDEN = (
    re.compile(r"(?i)more therapy|long shot|volume play|unverified|likelihood|pipeline|\bkit\b"),  # internal words
    re.compile(r"\b(?:[Ww]e|[Oo]ur|us)\b"),                                  # first person ("US" is a place)
    re.compile(r"Garland|UCSD|University of Utah|U\. Utah"),                 # a person or partner
    re.compile("\u2014"),                                                     # em dash
)
SUMMARY_TRIGGERS = ("eligibility", "deadline", "name")   # a check that changes one may replace the sentence


def _figures(value):
    """Every run of digits in a row's values, nested ones included, commas removed. Keys are not values."""
    if isinstance(value, dict):
        return set().union(*map(_figures, value.values()))
    if isinstance(value, list):
        return set().union(*map(_figures, value))
    if isinstance(value, bool) or value is None:
        return set()
    return set(re.findall(r"\d+", str(value).replace(",", "")))


def clean_provider_summary(text, row):
    """The trimmed sentence, or None when it is empty or longer than SUMMARY_MAX, names a figure that is
    not a whole run of digits in the row's own values (its old provider_summary does not count), or
    matches one of SUMMARY_FORBIDDEN."""
    if not isinstance(text, str):
        return None
    t = text.strip()
    if not t or len(t) > SUMMARY_MAX:
        return None
    own = _figures({k: v for k, v in row.items() if k != "provider_summary"})
    if any(run not in own for run in re.findall(r"\d+", t.replace(",", ""))):
        return None
    if any(p.search(t) for p in SUMMARY_FORBIDDEN):
        return None
    return t


def settle_provider_summary(row, cur, log):
    """After the merge of a check onto the tracked row `cur` (None for a new row): a row without a sentence
    takes the one sent if it passes clean_provider_summary; a row with one keeps it unless the check changed
    its eligibility, deadline or name and sent a new sentence that passes. A row whose path is not one of
    PROVIDER_PATHS is not listed on the finder: it takes no new sentence and keeps any it has."""
    old = (cur or {}).get("provider_summary")
    new = row.get("provider_summary")
    if new == old:
        return
    if old:
        row["provider_summary"] = old
    else:
        row.pop("provider_summary", None)
    if new is None:
        return
    if row.get("path") not in PROVIDER_PATHS:
        log.append(f"{row.get('grant_id')}: provider_summary dropped, the path {row.get('path')!r} "
                   "is not listed on the finder")
        return
    clean = clean_provider_summary(new, row)
    if clean is None:
        log.append(f"{row.get('grant_id')}: provider_summary rejected by the sentence rules, "
                   + ("kept the previous one" if old else "the row has none"))
    elif not old or any(row.get(k) != cur.get(k) for k in SUMMARY_TRIGGERS):
        row["provider_summary"] = clean


TODAY_ISO = [date.today().isoformat()]


def grounded(row, cur, texts, log):
    """Every deadline the model sets must appear on a page it fetched; unconfirmed dollar
    figures are cleared rather than shipped. Returns False to refuse the verdict."""
    gid = row.get("grant_id") or "new"
    dl = row.get("deadline")
    if dl and not _iso_date(dl):
        log.append(f"refused {gid}: deadline {str(dl)[:40]!r} is not YYYY-MM-DD")
        return False
    blob = _flat(" ".join(texts))
    cw = row.get("cycle_watch")
    if cw and isinstance(cw, str) and cw[:10] < TODAY_ISO[0]:
        log.append(f"{gid}: cycle_watch {cw} is in the past, cleared")
        row["cycle_watch"] = None
    if dl and dl != (cur or {}).get("deadline"):
        if not blob or not date_on_page(dl, blob):
            log.append(f"refused {gid}: deadline {dl} not found on any fetched page")
            return False
    for k in ("accessible_usd", "pool_usd"):
        v = row.get(k)
        if isinstance(v, (int, float)) and v and v != (cur or {}).get(k) and not amount_on_page(v, blob):
            log.append(f"{gid}: {k}={v:,.0f} not found on a fetched page, cleared")
            row[k] = None
    return True


def clear_stale_details(merged, cur, supplied):
    """After a merge onto the tracked row `cur`: when a date trigger (deadline, nofo_url, source_url)
    changed, the date details this check did not supply are removed; when an applicant trigger
    (eligibility, state, path, nofo_url, source_url) changed, so are the applicant details it did not
    supply. A group whose quote field is missing on `cur` (details typed by hand, never checked
    against a page) is treated as changed. If anything was removed, details_checked_on goes too."""
    removed = False
    for triggers, keys, quote in DETAIL_GROUPS:
        if not cur.get(quote) or any(merged.get(k) != cur.get(k) for k in triggers):
            for key in keys:
                if key in merged and key not in supplied:
                    del merged[key]
                    removed = True
    if removed:
        merged.pop("details_checked_on", None)


def _deadline_quote(row):
    ev = row.get("evidence")
    return ev.get("deadline_quote") if isinstance(ev, dict) else None


def clear_unquoted_deadline_time(merged, cur, supplied, log):
    """After a merge onto the tracked row `cur`: when the check stored a new evidence.deadline_quote and did not
    supply the time fields, the stored deadline_time_label and deadline_at are removed if the label is no
    longer inside the new quote. A rewording that still holds the label keeps them.
    Then, on the merged row: a deadline_at this check did not supply is removed unless the merged label is
    inside the merged deadline quote and deadline_at is at the label's hour and minute. The finder shows the
    label but closes the grant at deadline_at, so a new label must not keep an old time. Each removal is logged."""
    new = _deadline_quote(merged)
    gid = merged.get("grant_id")
    if (new != _deadline_quote(cur) and not {"deadline_time_label", "deadline_at"} & supplied
            and not label_in_quote(merged.get("deadline_time_label"), new)):
        gone = [k for k in ("deadline_time_label", "deadline_at") if k in merged]
        for k in gone:
            del merged[k]
        if gone:
            log.append(f"{gid}: {', '.join(gone)} removed, the label is not in the new deadline quote")
        return
    at, label = merged.get("deadline_at"), merged.get("deadline_time_label")
    if at is not None and "deadline_at" not in supplied and not (label_in_quote(label, new)
                                                                   and at_is_label_time(at, label)):
        del merged["deadline_at"]
        log.append(f"{gid}: deadline_at removed, it is not the time of the label in the deadline quote")


def apply_row(src, row, today, fetched, allowed_urls, log, supplied=None):
    """Validate and add (or merge) a verified row. Returns grant_id or None. `supplied` names the
    fields this check supplied and verified (default: every non-null field of `row`)."""
    supplied = set(supplied) if supplied is not None else {k for k, v in row.items() if v is not None}
    for f in ("source_url", "nofo_url"):
        u = row.get(f) or ""
        if any(p in domain(u) for p in POISONED):
            log.append(f"refused {row.get('grant_id')}: {f} is an SEO-farm domain")
            return None
    cited = [row.get("source_url"), row.get("nofo_url")]
    ok_urls = fetched | allowed_urls
    if not any(c and (c in ok_urls or any(c.rstrip("/") == u.rstrip("/") for u in ok_urls)) for c in cited):
        log.append(f"refused {row.get('grant_id')}: cites no page that was actually fetched")
        return None
    ev = row.get("evidence") or {}
    if row.get("deadline") and not ev.get("deadline_quote"):
        log.append(f"refused {row.get('grant_id')}: deadline without a verbatim quote")
        return None
    ids = {r["grant_id"]: r for r in src["rows"]}
    cur = ids.get(row.get("grant_id"))
    if cur:
        # Merge onto the existing row: a field the model left null keeps its old value
        # (except dates, where null means "closed / not announced"), and human-owned
        # fields are never touched.
        merged = dict(cur)
        for k, v in row.items():
            if k in KEEP_HUMAN:
                continue
            if v is None and k not in ("deadline", "cycle_watch") and cur.get(k) is not None:
                continue
            merged[k] = v
        clear_stale_details(merged, cur, supplied)
        clear_unquoted_deadline_time(merged, cur, supplied, log)
        row = merged
    if supplied & set(DATE_DETAILS + APPLICANT_DETAILS):   # the check writes details: the retired mark goes
        row.pop("applicant_types_incomplete", None)
    row = normalize(row)
    settle_provider_summary(row, cur, log)
    row.setdefault("aliases", [])
    row.setdefault("kit_url", None)
    row["last_verified"] = today.isoformat()
    # The check date says the finder's evidence was all read in this check: the applicant and status quotes,
    # and the requirement and step lists (a mark is supplied whether it was stored True or False).
    details_checked = DETAILS_CHECKED_NEEDS <= supplied
    if details_checked:
        row["details_checked_on"] = today.isoformat()
    row["next_check"] = (today + timedelta(days=DETAIL_RECHECK_DAYS if details_checked else RECHECK_DAYS)).isoformat()
    row.setdefault("found_date", today.isoformat())
    row["verified_by"] = "ai_pass"
    errs = validate(row, today)
    if errs:
        log.append(f"refused {row.get('grant_id')}: {'; '.join(errs)}")
        return None
    try:
        smoke(row, today)
    except Exception as e:
        log.append(f"refused {row.get('grant_id')}: site build would crash ({type(e).__name__}: {e})")
        return None
    if cur:
        cur.clear()
        cur.update(row)
    else:
        src["rows"].append(row)
    return row["grant_id"]


def apply_update(src, patch, today, fetched, allowed_urls, log, verified=frozenset()):
    """Merge a patch onto its tracked row. `verified` is what ground_details returned for the patch:
    only those details count as supplied by this check."""
    gid = patch.get("grant_id")
    cur = next((r for r in src["rows"] if r["grant_id"] == gid), None)
    if not cur:
        log.append(f"refused update: unknown grant_id {gid!r}")
        return None
    merged = {**cur, **{k: v for k, v in patch.items() if k != "evidence"}}
    merged["evidence"] = {**(cur.get("evidence") or {}), **(patch.get("evidence") or {})}
    allowed = allowed_urls | {cur.get("source_url"), cur.get("nofo_url")} - {None}
    supplied = {k for k, v in patch.items() if v is not None} & set(verified)
    return apply_row(src, merged, today, fetched, allowed, log, supplied=supplied)


def parse_row(v, log):
    try:
        row = json.loads(v.get("row_json") or "{}")
        return row if isinstance(row, dict) else {}
    except json.JSONDecodeError:
        log.append(f"bad row_json for {v.get('subject')}")
        return {}


def well_formed(row, log):
    """False (with a log line) for a row whose grant_id is not text or whose evidence is not an object:
    both are used as a key or a mapping before anything else checks them."""
    gid = row.get("grant_id")
    if gid is not None and not isinstance(gid, str):
        log.append(f"refused: grant_id {gid!r:.60} is not text")
        return False
    if row.get("evidence") is not None and not isinstance(row["evidence"], dict):
        log.append(f"refused {gid or 'new'}: evidence is not an object")
        return False
    return True


def apply_verdicts(src, verdicts, fetched, allowed, texts, today, log, recheck=None, stats=None):
    """Ground and apply the verdicts of one conversation to src. No file or network access.
    Returns {"added": [ids], "updated": [ids], "rejected": int, "watched": int,
    "outcome": (status, note) or None}; outcome is what a lead's status becomes.
    `recheck` is the grant_id of the tracked row this conversation re-checked (None for a lead or the
    sweep). If no verdict refreshed that row (none was about it, or it was refused or rejected), it is
    stamped recheck_tried = today, so the next week's order puts it behind rows not yet tried. No other
    row is ever stamped.
    A verdict that raises while it is handled (a shape nothing else caught) is logged, counted as rejected
    and skipped; the next verdict of the conversation is still handled. `stats` is passed to ground_details."""
    added, updated, rejected, watched = [], [], 0, 0
    outcome = None
    cur_by_id = {r["grant_id"]: r for r in src["rows"]}

    for v in verdicts:
        try:
            row = parse_row(v, log)
            d = v.get("decision")
            verified = set()
            if row and d in ("add", "update", "watch"):
                row = normalize(row)
                if not well_formed(row, log):
                    continue
                cur = cur_by_id.get(row.get("grant_id"))
                if not grounded(row, cur, texts, log):
                    continue
                verified = ground_details(row, cur, texts, log, urls=fetched | allowed, stats=stats)
            if d == "add" and row:
                existed = row.get("grant_id") in {r["grant_id"] for r in src["rows"]}
                gid = apply_row(src, row, today, fetched, allowed, log)
                if gid:
                    (updated if existed else added).append(gid)
                    outcome = ("promoted", f"verified as {gid}")
            elif d == "update" and row:
                gid = apply_update(src, row, today, fetched, allowed, log, verified=verified)
                if gid:
                    updated.append(gid)
                    outcome = outcome or ("promoted", f"merged into {gid}")
            elif d == "watch":
                watched += 1
                if row.get("grant_id") and row.get("source_url"):
                    row.setdefault("deadline", None)
                    gid = apply_row(src, row, today, fetched, allowed, log)
                    if gid:
                        added.append(gid)
                        outcome = outcome or ("promoted", f"watching as {gid}")  # don't also list it as a lead
                outcome = outcome or ("watch", v.get("reason", "")[:200])
            elif d == "reject":
                rejected += 1
                outcome = outcome or ("rejected", v.get("reason", "")[:200])
        except Exception as e:   # never BaseException: a stopped job must still stop
            subject = v.get("subject") if isinstance(v, dict) else None
            log.append(f"{str(subject)[:60]}: verdict skipped ({type(e).__name__}: {str(e)[:120]})")
            rejected += 1
    if recheck in cur_by_id and recheck not in added + updated:
        cur_by_id[recheck]["recheck_tried"] = today.isoformat()
    return {"added": added, "updated": updated, "rejected": rejected, "watched": watched, "outcome": outcome}


def flag_is_fresh(row, flags):
    """A page-change flag (data/row_flags.json) counts only if it was raised after the row was last verified."""
    f = flags.get(row["grant_id"])
    return bool(f) and str(f.get("date") or "") > str(row.get("last_verified") or "")


def flag_date(text):
    """A date string of a flag's added_dates, as the page watcher (nofo_watch.py) writes them, read as a
    date: M/D/YY (20YY), M/D/YYYY, "Month D, YYYY" (full month name, the comma optional) or YYYY-MM-DD,
    any case, surrounding spaces ignored. None for anything else, or a date that does not exist."""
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


def flag_has_upcoming_date(flag, today):
    """True when one of the flag's added_dates reads as a date on or after `today`. A page that gained only
    past or unreadable dates (news, an archive, a holiday) has not shown a new round or a moved deadline."""
    dates = flag.get("added_dates")
    return isinstance(dates, list) and any(d is not None and d >= today for d in map(flag_date, dates))


def is_due(row, today, flags):
    """Due for a re-check: next_check reached, a fresh page-change flag, or the deadline passed within
    120 days (to look for the next cycle)."""
    nc, dl = row.get("next_check"), row.get("deadline")
    closed = bool(dl) and 0 < (today - date.fromisoformat(dl)).days <= 120
    return bool(nc and date.fromisoformat(nc) <= today) or flag_is_fresh(row, flags) or closed


def provider_open(row, today):
    """On a provider route and open: application_status "open", or a deadline today or later."""
    if row.get("path") not in PROVIDER_PATHS:
        return False
    dl = row.get("deadline")
    return row.get("application_status") == "open" or bool(dl and date.fromisoformat(dl) >= today)


def _has_own_quote(row, key):
    """True when the detail `key` carries a quote of its own that a check verified it by: a quote on
    every item of a list, the deadline quote for the time of day (holding the label, with deadline_at at the
    label's time, as ground_details keeps them), the service-area quote."""
    v = row.get(key)
    if key in ("milestones", "requirements"):
        return isinstance(v, list) and all(isinstance(i, dict) and i.get("quote") for i in v)
    if key in ("deadline_at", "deadline_time_label"):
        label = row.get("deadline_time_label")
        if not label_in_quote(label, _deadline_quote(row)):
            return False
        return key == "deadline_time_label" or at_is_label_time(row.get("deadline_at"), label)
    if key in ("service_areas", "service_area_label", "service_area_quote"):
        return bool(row.get("service_area_quote"))
    return False


def carries_unquoted_details(row):
    """True for a row whose details were typed by hand and never checked against a page: a group
    without its quote holds a detail that has no quote of its own either (a checked mark alone does
    not count), and no check has stamped details_checked_on or recheck_tried. The first check that
    goes through replaces or removes such details (clear_stale_details), and one that is refused or
    rejected stamps recheck_tried, so a row has this head start once."""
    if row.get("details_checked_on") or row.get("recheck_tried"):
        return False
    marks = ("milestones_checked", "requirements_checked")
    return any(not row.get(quote) and any(row.get(k) is not None and k not in marks and not _has_own_quote(row, k)
                                          for k in keys)
               for _, keys, quote in DETAIL_GROUPS)


def recheck_tier(row, today, flags):
    """0 = carries hand-typed details never checked or tried; 1 = a fresh page-change flag that gained an
    upcoming date, unless a check already tried the row on or after the flag's date and failed (then 2);
    2 = any other fresh flag, open to providers, or a deadline within DUE_SOON_DAYS on any route; 3 = the rest.
    The tried flag still counts as fresh for is_due and the task text (flag_is_fresh is not changed)."""
    if carries_unquoted_details(row):
        return 0
    fresh = flag_is_fresh(row, flags)
    if fresh and flag_has_upcoming_date(flags[row["grant_id"]], today):
        tried = str(flags[row["grant_id"]].get("date") or "") <= str(row.get("recheck_tried") or "")
        if not tried:
            return 1
    dl = row.get("deadline")
    due_soon = bool(dl) and 0 <= (date.fromisoformat(dl) - today).days <= DUE_SOON_DAYS
    return 2 if fresh or provider_open(row, today) or due_soon else 3


def last_touched(row):
    """The later of last_verified and recheck_tried."""
    return max(str(row.get("last_verified") or ""), str(row.get("recheck_tried") or ""))


def recheck_order(rows, flags, today, limit):
    """The due rows by tier, then the longest untouched first (file order breaks ties), cut to `limit`.
    Inside tier 2, rows whose last check failed (recheck_tried later than last_verified) come after the
    rest; then the soonest deadline comes first, and rows without a deadline today or later follow them."""
    def key(i, r):
        tier = recheck_tier(r, today, flags)
        dl = date.fromisoformat(r["deadline"]) if r.get("deadline") else None
        soonest = dl if tier == 2 and dl and dl >= today else date.max
        failed = tier == 2 and str(r.get("recheck_tried") or "") > str(r.get("last_verified") or "")
        return tier, failed, soonest, last_touched(r), i
    due = [(key(i, r), r) for i, r in enumerate(rows) if is_due(r, today, flags)]
    return [r for _, r in sorted(due, key=lambda x: x[0])][:limit]


def recheck_task(row, today, flags, why=None):
    """The task text of one re-check conversation. The row goes last, after "ROW:". `why` is the reason for the
    re-check when the caller knows it (daily_recheck.py); without one it is the page-change flag, if fresh."""
    why = why or ("the page watcher saw new dates: " + ", ".join(flags[row["grant_id"]]["added_dates"])
                  if flag_is_fresh(row, flags) else "scheduled re-verification")
    if row.get("path") not in PROVIDER_PATHS:
        summary = "This grant is not listed on the finder: do not send provider_summary."
    elif not row.get("provider_summary"):
        summary = "This row has no provider_summary: write one (see the brief)."
    else:
        summary = "Send provider_summary only if you change its eligibility, deadline or name."
    return (f"Today is {today}. Re-verify this tracked row ({why}). Fetch its page. If its cycle closed, look for "
            f"the NEXT cycle on the funder's own site and `update` the row to describe it (or `watch` with "
            f"cycle_watch). Always `update` with grant_id, evidence and the who-can-apply details from the brief, "
            f"each with its quote, even if nothing else changed. {summary}\n\n"
            f"ROW:\n{json.dumps(row, ensure_ascii=False, indent=1)}")


def detail_coverage(rows, today):
    """For the run stamp: rows open to providers, and how many of them had their details checked
    0 to DETAIL_FRESH_DAYS days before today."""
    open_rows = [r for r in rows if provider_open(r, today)]

    def recent(r):
        v = r.get("details_checked_on")
        return _iso_date(v) and 0 <= (today - date.fromisoformat(v)).days <= DETAIL_FRESH_DAYS
    return {"provider_open": len(open_rows), "provider_detailed": sum(1 for r in open_rows if recent(r))}


def connect(phase, without_key, **pending):
    """The API client for the check `phase`, or None after stamping why there is none: no key ("skipped") or a
    refused one ("error"). `without_key` says what is left undone; `pending` goes into the stamp's counts."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        runlog.record(phase, "skipped", note=f"no ANTHROPIC_API_KEY secret: {without_key}", **pending)
        print(f"{phase}: skipped (no ANTHROPIC_API_KEY)")
        return None
    import anthropic
    client = anthropic.Anthropic()
    try:  # fail fast and loudly on a bad key instead of 35 identical errors
        client.models.retrieve(MODEL)
    except anthropic.AuthenticationError:
        runlog.record(phase, "error", note="ANTHROPIC_API_KEY was rejected (401 invalid x-api-key): "
                      "re-paste the secret in GitHub Settings > Secrets > Actions", **pending)
        print(f"{phase}: ANTHROPIC_API_KEY rejected (401)")
        return None
    except anthropic.APIError as e:
        print(f"{phase}: key check inconclusive ({type(e).__name__}); continuing")
    return client


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", default=date.today().isoformat())
    ap.add_argument("--max-usd", type=float, default=float(os.environ.get("AI_PASS_MAX_USD", "8")))
    ap.add_argument("--max-leads", type=int, default=20)
    ap.add_argument("--max-rechecks", type=int, default=10)
    ap.add_argument("--sweep-states", type=int, default=STATES_PER_WEEK)
    ap.add_argument("--dry-run", action="store_true", help="print the work list and exit")
    args = ap.parse_args()
    today = date.fromisoformat(args.today)
    TODAY_ISO[0] = today.isoformat()

    src = json.loads(GRANTS.read_text(encoding="utf-8"))
    leads_doc = json.loads(LEADS.read_text(encoding="utf-8")) if LEADS.exists() else {"leads": []}
    flags = json.loads(FLAGS.read_text(encoding="utf-8")) if FLAGS.exists() else {}

    todo_leads = [l for l in leads_doc["leads"] if l.get("status") == "new" and not l.get("ai_checked")]
    todo_leads.sort(key=lambda l: (-len(l.get("fit_terms") or []), l.get("deadline") or "9999"))
    todo_leads = todo_leads[: args.max_leads]

    rechecks = recheck_order(src["rows"], flags, today, args.max_rechecks)
    week = today.isocalendar()[1]
    start = (week * STATES_PER_WEEK) % len(STATES_ROTATION)
    sweep = [STATES_ROTATION[(start + i) % len(STATES_ROTATION)] for i in range(args.sweep_states)]

    print(f"ai_pass: {len(todo_leads)} leads to verify · {len(rechecks)} rows to re-check · sweep {sweep}")
    if args.dry_run:
        for l in todo_leads:
            print("  lead", l["key"], "|", l.get("title", "")[:70])
        for r in rechecks:
            print("  recheck", r["grant_id"], "| tier", recheck_tier(r, today, flags), "| last", last_touched(r))
        return
    client = connect("ai_pass", "leads stay unverified",
                     pending_leads=len(todo_leads), pending_rechecks=len(rechecks))
    if client is None:
        return
    import anthropic
    budget = Budget(args.max_usd)
    log, added, updated, rejected, watched, errors = [], [], [], 0, 0, 0
    stats = Counter()   # cut_off (converse), details_kept and details_dropped (ground_details), for the run stamp
    tracked = sorted(r["grant_id"] for r in src["rows"])

    def checkpoint():
        GRANTS.write_text(json.dumps(src, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        LEADS.write_text(json.dumps(leads_doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    def handle(verdicts, fetched, allowed, lead=None, texts=(), recheck=None):
        nonlocal rejected, watched
        result = apply_verdicts(src, verdicts, fetched, allowed, texts, today, log, recheck=recheck,
                               stats=stats)
        added.extend(result["added"])
        updated.extend(result["updated"])
        rejected += result["rejected"]
        watched += result["watched"]
        checkpoint()
        if lead is not None:
            lead["ai_checked"] = today.isoformat()
            if result["outcome"]:
                st, note = result["outcome"]
                lead["status"] = "new" if st == "watch" else st
                lead["status_note"] = note

    # 1. leads
    for l in todo_leads:
        if budget.left <= SWEEP_RESERVE + RECHECK_RESERVE:  # keep money for the re-checks and the state sweep
            break
        hint = ("\nNOTE: grants.gov detail pages need JavaScript and usually fail to fetch. The LEAD below already "
                "holds the official grants.gov API record (deadline, ceiling, applicant types, synopsis); you may "
                "cite its url as the source. For the full text fetch the agency's NOFO (nofo_url, or the NIH Guide / "
                "bja.ojp.gov / hrsa.gov / samhsa.gov announcement) or simpler.grants.gov/search?query=<number>.\n"
                if l.get("source") == "grants_gov" else "")
        task = (f"Today is {today}. Verify this machine-found lead against its primary source and decide.{hint}\n"
                f"Already tracked grant_ids (do not duplicate; use `update` if it is one of these): "
                f"{', '.join(tracked)}\n\nLEAD:\n{json.dumps(l, ensure_ascii=False, indent=1)}")
        try:
            verdicts, fetched, texts = converse(client, budget, task, log=log, name=f"lead {l['key']}", stats=stats)
            if l.get("source") == "grants_gov":  # the scanner's official API record is primary evidence
                texts = texts + [json.dumps(l, ensure_ascii=False), l.get("deadline_quote") or ""]
            handle(verdicts, fetched, {l.get("url"), l.get("nofo_url")} - {None}, lead=l, texts=texts)
        except anthropic.APIError as e:
            errors += 1
            log.append(f"lead {l['key']}: {type(e).__name__}: {str(e)[:120]}")
        except Exception as e:   # backstop: a fault of ours must not end the pass (it would run again daily)
            errors += 1
            log.append(f"lead {l['key']}: unexpected {type(e).__name__}: {str(e)[:120]}")
            l["ai_checked"] = today.isoformat()   # so the same lead cannot stop the pass again
            checkpoint()

    # 2. re-checks
    for r in rechecks:
        if budget.left <= SWEEP_RESERVE:  # keep money for the state sweep
            break
        try:
            verdicts, fetched, texts = converse(client, budget, recheck_task(r, today, flags), log=log,
                                                name=f"recheck {r['grant_id']}", stats=stats)
            handle(verdicts, fetched, {r.get("source_url"), r.get("nofo_url")} - {None}, texts=texts,
                   recheck=r["grant_id"])
        except anthropic.APIError as e:
            errors += 1
            log.append(f"recheck {r['grant_id']}: {type(e).__name__}: {str(e)[:120]}")
            r["recheck_tried"] = today.isoformat()   # r is the row in src, so a row that fails every week moves back
            checkpoint()
        except Exception as e:   # backstop, as for leads
            errors += 1
            log.append(f"recheck {r['grant_id']}: unexpected {type(e).__name__}: {str(e)[:120]}")
            r["recheck_tried"] = today.isoformat()
            checkpoint()

    # 3. discovery sweep
    dirmap = {s["state"]: s for s in src.get("state_directory", [])}
    names = {v: k for k, v in __import__("scan_states").STATES.items()}
    for code in sweep:
        if budget.left <= 0:
            break
        d = dirmap.get(names.get(code, ""), {})
        task = (f"Today is {today}. Discovery sweep for {names.get(code, code)} ({code}). Find funding that is OPEN "
                f"now or concretely upcoming for MORE clinician training: the state opioid settlement / abatement "
                f"body, the state behavioral-health agency's RFPs/RFAs, and the largest counties and cities' opioid "
                f"settlement grant programs. Known starting pages: {d.get('url')} · {d.get('settlement_url')}. "
                f"Submit a verdict for each opportunity you verify (add or watch); skip anything closed. "
                f"Do not duplicate tracked grant_ids: {', '.join(tracked)}")
        try:
            verdicts, fetched, texts = converse(client, budget, task, model=SWEEP_MODEL, log=log,
                                                name=f"sweep {code}", stats=stats)
            handle(verdicts, fetched, set(), texts=texts)
        except anthropic.APIError as e:
            errors += 1
            log.append(f"sweep {code}: {type(e).__name__}: {str(e)[:120]}")
        except Exception as e:   # backstop, as for leads
            errors += 1
            log.append(f"sweep {code}: unexpected {type(e).__name__}: {str(e)[:120]}")
            checkpoint()

    GRANTS.write_text(json.dumps(src, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    LEADS.write_text(json.dumps(leads_doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    note = f"{MODEL} + {SWEEP_MODEL} sweep · ${budget.spent:.2f} spent · swept {','.join(sweep)}"
    if log:
        note += " · " + " | ".join(log[:6])
    runlog.record("ai_pass", "ok" if not errors else "partial", note=note[:900],
                  added=len(set(added)), updated=len(set(updated)), rejected=rejected, watch=watched,
                  errors=errors, swept=len(sweep), **detail_coverage(src["rows"], today),
                  details_kept=stats["details_kept"], details_dropped=stats["details_dropped"],
                  cut_off=stats["cut_off"], cost_cents=round(budget.spent * 100))
    print(f"ai_pass: +{len(set(added))} rows, {len(set(updated))} updated, {rejected} rejected, "
          f"{watched} watch, {errors} errors, ${budget.spent:.2f}")
    for line in log:
        print("  ", line)


if __name__ == "__main__":
    main()
