"""Explicit projections for the public Radar pages."""

import json
import re
from urllib.parse import urlsplit


GRANT_FIELDS = (
    "grant_id", "name", "funder", "program", "channel", "state", "path",
    "forprofit_direct", "category", "accessible_usd", "pool_usd", "deadline",
    "cycle_watch", "likelihood", "priority", "heart", "eligibility", "nofo_url",
    "source_url", "portal", "accounts_needed", "match_required", "page_limit",
    "attachments", "scoring_map", "kit_type", "kit_url", "last_verified",
    "next_check", "found_date", "subcontract_path", "award_date", "outreach_by",
    "funded_list_source", "applicant_types", "applicant_types_complete", "applicant_types_quote",
    "service_areas", "service_area_label", "requirements_checked", "milestones_checked",
    "application_status", "opens_on", "timing_verified",
    "deadline_at", "deadline_time_label", "details_checked_on", "provider_summary",
    "elig_label", "elig_note", "reg_alert", "fit_draft", "checklist",
    "team_fit",
)
REQUIREMENT_FIELDS = ("id", "label", "quote", "source_url")
MILESTONE_FIELDS = ("id", "kind", "label", "required", "date", "due_at", "time_label", "quote", "source_url")
LEAD_FIELDS = (
    "title", "funder", "url", "nofo_url", "source", "state", "found_date", "deadline",
    "cycle_watch", "deadline_quote", "forprofit_eligible", "synopsis", "award_ceiling",
)
COVERAGE_FIELDS = ("channel", "cadence", "what", "stamp", "gap")
HEALTH_FIELDS = ("phase", "label", "last", "status", "ok")
PUBLIC_METRICS = {
    "active", "added", "changed", "checked", "errors", "expired", "new_links", "pages",
    "queries", "read", "rejected", "relevant", "rows", "skipped", "swept", "tracker_open",
    "unknown", "unreachable", "updated", "watch",
}


def fields(record, keys):
    return {key: record[key] for key in keys if key in record}


def public_grant(row):
    """A row for the team page: GRANT_FIELDS, cut requirement and milestone items, and page_flag."""
    grant = _nested(row, fields(row, GRANT_FIELDS))
    if isinstance(row.get("page_flag"), dict):
        grant["page_flag"] = fields(row["page_flag"], ("date", "added_dates", "url"))
    return grant


# The customer-facing finder: its own allow-list. A finder row carries exactly the fields
# named here, plus the FINDER_DERIVED ones, `requirements` (items cut to REQUIREMENT_FIELDS)
# and `milestones` (items cut to MILESTONE_FIELDS). Nothing else reaches it: not page_flag,
# and not a field added to GRANT_FIELDS for the team page unless it is also named here.
# scripts/check_site.py fails the build on any other key.
FINDER_FIELDS = (
    "grant_id", "name", "funder", "program", "channel", "state", "path", "category",
    "accessible_usd", "pool_usd", "deadline", "cycle_watch",
    "nofo_url", "source_url", "last_verified", "applicant_types",
    "applicant_types_complete", "applicant_types_quote", "service_areas", "service_area_label",
    "requirements_checked", "milestones_checked",
    "application_status", "opens_on", "timing_verified", "deadline_at", "deadline_time_label",
    "details_checked_on", "provider_summary",
)
# Held back from the finder: these were written as the team's working notes, and some say
# things an applicant must not read. The team page still shows them. A field returns to
# FINDER_FIELDS only after its text has been written for applicants and read with that
# question in mind.
FINDER_HELD_BACK = (
    "eligibility", "portal", "accounts_needed", "match_required", "page_limit",
    "attachments", "scoring_map",
)
# Worked out for the finder from a held-back field, never copied from the row.
FINDER_DERIVED = ("portal_url",)
# Notice and portal addresses of a round that has closed, which the finder must not offer as the
# next one's: finder_grant leaves them out of a row's nofo_url, source_url and portal address
# (requirement and milestone items are not read). A new address recorded for the next round passes
# through; one trailing "/" or "." does not make an address new (is_past_round_link). The team page
# and the internal Radar keep them.
FINDER_PAST_ROUND_LINKS = frozenset((
    # Morgan County - Mooresville's 2026-27 RFP and its Smarter Select program (closed per its task force page, 2026-12-22).
    "https://kendrickfoundation.org/wp-content/uploads/2026/01/RFP-MCMHTF-2026_FINAL-1.pdf",
    "https://smr.to/p107639",
))
WEB_ADDRESS = re.compile(r"https?://[^\s),;]+")
FINDER_PATHS = ("Line-item", "Sub", "Direct/Sub")
# A grant the finder lists as closed carries only these.
CLOSED_FIELDS = ("grant_id", "name", "deadline")
# Never in the finder's data, at any depth (tests and scripts/check_site.py read these).
FINDER_FORBIDDEN = (
    "owner", "status", "next_action", "notes", "contact", "likelihood", "priority",
    "kit_url", "fit_draft", "checklist", "team_fit", "heart",
)
TEAM_FORBIDDEN = ("owner", "status", "next_action", "notes", "contact")


def _nested(row, grant):
    """Add the row's requirement and milestone lists, each item cut to its allowed fields. A rule that no page of this
    round has settled (`unconfirmed`, written by ai_pass.py) is last round's, and its label says so, if there was one."""
    if isinstance(row.get("requirements"), list):
        grant["requirements"] = [
            {**fields(item, REQUIREMENT_FIELDS), **(
                {"label": f"Last round’s rule: {item.get('label')}"} if item.get("unconfirmed") and row.get("last_deadline") else {})}
            for item in row["requirements"] if isinstance(item, dict)
        ]
    if isinstance(row.get("milestones"), list):
        grant["milestones"] = [
            fields(item, MILESTONE_FIELDS) for item in row["milestones"] if isinstance(item, dict)
        ]
    return grant


def is_past_round_link(address, past=FINDER_PAST_ROUND_LINKS):
    """Whether address is among `past`, each side read without one trailing "/" or "."."""
    def key(link):
        return link[:-1] if link.endswith(("/", ".")) else link
    return isinstance(address, str) and key(address) in {key(link) for link in past if isinstance(link, str)}


def portal_address(portal):
    """The first web address in a row's portal text that is not a closed round's, or "" when it holds none."""
    if not isinstance(portal, str):
        return ""
    for found in WEB_ADDRESS.finditer(portal):
        address = found.group()
        try:
            parts = urlsplit(address)
        except ValueError:
            continue
        if parts.scheme in ("http", "https") and parts.netloc and not is_past_round_link(address):
            return address
    return ""


def finder_grant(row):
    """A row for the finder: FINDER_FIELDS, cut requirement and milestone items, and the
    application portal's address (portal_url) when the portal text holds one. A notice, source or
    portal address of a closed round (is_past_round_link) is left out, and so is a notice whose
    rules wait for this round's (`unconfirmed`): it is that of the round before."""
    grant = _nested(row, fields(row, FINDER_FIELDS))
    rules = row["requirements"] if row.get("last_deadline") and isinstance(row.get("requirements"), list) else []
    if is_past_round_link(grant.get("nofo_url"), {item.get("source_url") for item in rules if isinstance(item, dict)
                                                  and item.get("unconfirmed") == "nofo_url"}):
        del grant["nofo_url"]
    for name in ("nofo_url", "source_url"):
        if is_past_round_link(grant.get(name)):
            del grant[name]
    address = portal_address(row.get("portal"))
    if address:
        grant["portal_url"] = address
    return grant


def closed_grants(expired_rows):
    """Expired provider-route grants, cut to id, name and deadline, for the finder's closed list."""
    return [{key: row.get(key) or "" for key in CLOSED_FIELDS}
            for row in expired_rows if row.get("path") in FINDER_PATHS]


def finder_data(rows, today, closed=()):
    """Embedded data for docs/providers/index.html: provider routes only, finder fields only."""
    return {"audience": "providers", "asOf": today.isoformat(),
            "rows": [finder_grant(row) for row in rows if row.get("path") in FINDER_PATHS],
            "closed": [fields(item, CLOSED_FIELDS) for item in closed]}


def team_data(rows, today):
    """Embedded data for docs/team/index.html: every active grant, public fields, no owner data."""
    return {"audience": "team", "asOf": today.isoformat(), "rows": [public_grant(row) for row in rows]}


def public_health(record):
    health = fields(record, HEALTH_FIELDS)
    health["counts"] = {key: value for key, value in (record.get("counts") or {}).items()
                        if key in PUBLIC_METRICS and type(value) is int}
    return health


def encode_public_payload(payload):
    # Prevent HTML parsing inside the script element, including a literal </script>.
    return json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
