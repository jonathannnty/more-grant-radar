#!/usr/bin/env python3
"""Check the generated pages before they are published.

Reads only docs/: the three pages, their embedded data and docs/assets/.
  1. each page exists, has no unreplaced placeholder, and its embedded data parses with rows
  2. every local file a page, stylesheet or module refers to exists under docs/
  3. the finder's data has no kit address and no owner data; the team page has no owner data;
     neither carries the live team feed address
  4. the finder's rows, their requirement and milestone items, and its closed entries carry only
     the keys the projection in public_grants.py allows; a field held back from the finder
     (FINDER_HELD_BACK) is refused like any other; every finder row is on a provider route
     (FINDER_PATHS)
  5. the original Radar still carries owner and status
  6. the finder has no noindex instruction; the other two pages have one
  7. the finder loads no script from another site
  8. the finder carries its Exhibit E wording with every part the page needs, and neither that wording,
     the page's fixed text nor the scripts that write the rest of it say "approved" or "pre-approved" in
     any form. The grants' own summaries are not read for this: the settlement calls its list "approved
     uses", and a check that stopped the site over a funder's words would stop every update

Usage: python scripts/check_site.py [--docs DIR] [--no-record]
Exit 0: every check passed.  Exit 1: one "FAIL <page>: <reason>" line per failed check.
Exit 2: bad command line.
Unless --no-record, the result is stamped in data/runs.json as phase "check_site".
"""
import argparse
import json
import re
import sys
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from public_grants import (  # noqa: E402
    CLOSED_FIELDS, FINDER_DERIVED, FINDER_FIELDS, FINDER_FORBIDDEN, FINDER_PATHS, MILESTONE_FIELDS,
    REQUIREMENT_FIELDS, TEAM_FORBIDDEN)

ROOT = Path(__file__).resolve().parents[1]
RADAR, FINDER, TEAM = "index.html", "providers/index.html", "team/index.html"
PLACEHOLDERS = ("/*__RADAR_DATA__*/", "__BUILD_STAMP__", "__TEAM_FEED_URL__", "/*__DASHBOARD_DATA__*/",
                "__DASHBOARD_TITLE__", "__DASHBOARD_AUDIENCE__", "__RADAR_SITE_URL__")
DATA_BLOCK = re.compile(r'<script type="application/json" id="grants">(.*?)</script>', re.DOTALL)
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\ssrc=)[^>]*>.*?</script>", re.DOTALL)
REFERENCE = re.compile(r'\b(?:href|src)="([^"]*)"')
SHARE_IMAGE = re.compile(r'<meta property="og:image" content="[^"]*/assets/([^"/]+)"')
MODULE_IMPORT = re.compile(r'\b(?:from|import)\s*"(\.[^"]+)"')
CSS_URL = re.compile(r'url\(\s*["\']?([^"\')]+)["\']?\s*\)')
NOINDEX = re.compile(r'<meta name="robots" content="[^"]*noindex')
FEED = re.compile(r'const TEAM_FEED_URL = "([^"]*)"')
EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", re.IGNORECASE)
SCRIPT_SOURCE = re.compile(r"""<script\b[^>]*?\ssrc\s*=\s*["']?([^"'\s>]+)""", re.IGNORECASE)
OTHER_SITE = re.compile(r"^(?:https?:)?//", re.IGNORECASE)
# Exhibit E lists kinds of uses, not vendors or products, so the finder never calls MORE approved.
APPROVED = re.compile(r"[\w-]*approv\w*", re.IGNORECASE)
FINDER_ITEM_FIELDS = {"requirements": REQUIREMENT_FIELDS, "milestones": MILESTONE_FIELDS}


def page_data(route, html):
    if route == RADAR:
        start = html.find("const RADAR = ")
        if start == -1:
            raise ValueError("no 'const RADAR = ' block")
        return json.JSONDecoder().raw_decode(html, start + len("const RADAR = "))[0]
    block = DATA_BLOCK.search(html)
    if not block:
        raise ValueError('no <script type="application/json" id="grants"> block')
    return json.loads(block.group(1))


def keys_found(value, names, found=None):
    found = set() if found is None else found
    if isinstance(value, dict):
        found.update(key for key in value if key in names)
        for item in value.values():
            keys_found(item, names, found)
    elif isinstance(value, list):
        for item in value:
            keys_found(item, names, found)
    return found


def strings(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [text for item in value for text in strings(item)]
    return [value] if isinstance(value, str) else []


def language_is_whole(language):
    """Whether the finder can show its application wording. Its script reads every one of these parts, so with
    one missing a settlement grant's details do not open, or a copy button copies nothing. A copy button finds
    its passage by id, so with an id used twice it copies the wrong one."""
    def filled(value):
        return isinstance(value, str) and bool(value.strip())

    def filled_list(value, whole):
        return isinstance(value, list) and bool(value) and all(whole(item) for item in value)

    return (isinstance(language, dict) and filled(language.get("heading")) and filled(language.get("intro"))
            and filled_list(language.get("guidance"), filled)
            and filled_list(language.get("passages"), lambda passage: isinstance(passage, dict) and all(
                filled(passage.get(name)) for name in ("id", "label", "hint", "text")))
            and len({passage["id"] for passage in language["passages"]}) == len(language["passages"]))


def dicts(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def unexpected_finder_keys(data):
    """Every key in the finder's data that public_grants.finder_data would never write.

    FINDER_FORBIDDEN keys are left out: "data carries <key>" already reports them, once."""
    failures = set()
    row_keys = set(FINDER_FIELDS) | set(FINDER_DERIVED) | set(FINDER_ITEM_FIELDS) | set(FINDER_FORBIDDEN)
    for row in dicts(data.get("rows")):
        failures.update(f"row carries unexpected key {key}" for key in set(row) - row_keys)
        for name, allowed in FINDER_ITEM_FIELDS.items():
            for item in dicts(row.get(name)):
                failures.update(f"{name} item carries unexpected key {key}"
                                for key in set(item) - set(allowed) - set(FINDER_FORBIDDEN))
    for entry in dicts(data.get("closed")):
        failures.update(f"closed entry carries {key}"
                        for key in set(entry) - set(CLOSED_FIELDS) - set(FINDER_FORBIDDEN))
    return sorted(failures)


def missing_targets(docs, base, references):
    missing = []
    for reference in references:
        if not reference or EXTERNAL.match(reference):
            continue
        target = (base / reference.split("#")[0].split("?")[0]).resolve()
        if target.is_dir():
            target = target / "index.html"
        if docs.resolve() not in target.parents or not target.is_file():
            missing.append(reference)
    return missing


def check(docs):
    failures, html, data = [], {}, {}
    for route in (RADAR, FINDER, TEAM):
        page = docs / route
        if not page.is_file():
            failures.append(f"{route}: page is missing")
            continue
        html[route] = page.read_text(encoding="utf-8")
        for token in PLACEHOLDERS:
            if token in html[route]:
                failures.append(f"{route}: placeholder {token} was not replaced")
        try:
            data[route] = page_data(route, html[route])
        except ValueError as error:   # json.JSONDecodeError is a ValueError
            failures.append(f"{route}: embedded data does not parse ({error})")
            continue
        rows = data[route].get("rows") if isinstance(data[route], dict) else None
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) and r.get("grant_id") for r in rows):
            failures.append(f"{route}: embedded data has no usable rows")
            data.pop(route)
        static = INLINE_SCRIPT.sub("", html[route])
        references = REFERENCE.findall(static) + ["../assets/" + name for name in SHARE_IMAGE.findall(static)]
        for reference in sorted(set(missing_targets(docs, page.parent, references))):
            failures.append(f"{route}: refers to {reference}, which is not in {docs.name}/")
    assets = docs / "assets"
    for asset in sorted(assets.glob("*")) if assets.is_dir() else []:
        pattern = MODULE_IMPORT if asset.suffix == ".mjs" else CSS_URL if asset.suffix == ".css" else None
        if pattern:
            for reference in missing_targets(docs, assets, pattern.findall(asset.read_text(encoding="utf-8"))):
                failures.append(f"assets/{asset.name}: refers to {reference}, which is not in {docs.name}/")

    radar_rows = data.get(RADAR, {}).get("rows", [])
    kit_addresses = sorted({row["kit_url"] for row in radar_rows if row.get("kit_url")})
    feed = (FEED.search(html.get(RADAR, "")) or [None, ""])[1]
    if RADAR in data:
        for name in ("owner", "status"):
            if not all(name in row for row in radar_rows):
                failures.append(f"{RADAR}: rows have lost {name}")
    for route, forbidden in ((FINDER, FINDER_FORBIDDEN), (TEAM, TEAM_FORBIDDEN)):
        if route in data:
            for name in sorted(keys_found(data[route], set(forbidden))):
                failures.append(f"{route}: data carries {name}")
        if feed and feed in html.get(route, ""):
            failures.append(f"{route}: carries the live team feed address")
    if FINDER in data:
        failures.extend(f"{FINDER}: {reason}" for reason in unexpected_finder_keys(data[FINDER]))
        # The projection and the page's own filter keep other routes out; this is the check on both.
        routes = {str(row.get("path")) for row in dicts(data[FINDER].get("rows"))} - set(FINDER_PATHS)
        failures.extend(f"{FINDER}: row has route {route}" for route in sorted(routes))
        language = data[FINDER].get("language")
        if not language_is_whole(language):
            failures.append(f"{FINDER}: application language is missing or incomplete")
        for label, text in (("application language", " ".join(strings(language))),
                            ("page", INLINE_SCRIPT.sub("", html[FINDER]))):
            failures.extend(f"{FINDER}: {label} says {word}" for word in sorted(set(APPROVED.findall(text))))
    # The whole page, not the static markup: INLINE_SCRIPT would strip `<script src = "...">`.
    # The finder's only inline block is its data, which escapes every "<".
    for source in sorted(set(SCRIPT_SOURCE.findall(html.get(FINDER, "")))):
        if OTHER_SITE.match(source):
            failures.append(f"{FINDER}: loads a script from another site ({source})")
    finder_text = [(FINDER, html.get(FINDER, ""))] + [
        (f"assets/{name}", (assets / name).read_text(encoding="utf-8"))
        for name in ("dashboard.mjs", "grant-matching.mjs") if (assets / name).is_file()]
    for label, text in finder_text:
        if any(address in text for address in kit_addresses):
            failures.append(f"{label}: carries a kit address")
    for label, text in finder_text[1:]:   # the page itself is checked above, without its grants' data
        failures.extend(f"{label}: says {word}" for word in sorted(set(APPROVED.findall(text))))
    for route in (RADAR, TEAM):
        if route in html and not NOINDEX.search(html[route]):
            failures.append(f"{route}: noindex instruction is missing")
    if FINDER in html and NOINDEX.search(html[FINDER]):
        failures.append(f"{FINDER}: has a noindex instruction; the finder is meant to be indexed")
    return failures


def main():
    ap = argparse.ArgumentParser(description="Check the generated pages before they are published.")
    ap.add_argument("--docs", default=str(ROOT / "docs"))
    ap.add_argument("--no-record", action="store_true", help="do not stamp data/runs.json")
    args = ap.parse_args()
    failures = check(Path(args.docs))
    for failure in failures:
        print("FAIL " + failure)
    print(f"check_site: {len(failures)} failed check(s)" if failures else "check_site: ok")
    if not args.no_record:
        try:
            import runlog
            runlog.record("check_site", "error" if failures else "ok",
                          note="; ".join(failures[:3]), errors=len(failures))
        except Exception as error:   # the check's own result still decides the exit code
            print(f"check_site: could not record run ({error})", file=sys.stderr)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
