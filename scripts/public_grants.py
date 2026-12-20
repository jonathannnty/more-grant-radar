"""Explicit projections for the public Radar pages."""

import json


GRANT_FIELDS = (
    "grant_id", "name", "funder", "program", "channel", "state", "path",
    "forprofit_direct", "category", "accessible_usd", "pool_usd", "deadline",
    "cycle_watch", "likelihood", "priority", "heart", "eligibility", "nofo_url",
    "source_url", "portal", "accounts_needed", "match_required", "page_limit",
    "attachments", "scoring_map", "kit_type", "kit_url", "last_verified",
    "next_check", "found_date", "subcontract_path", "award_date", "outreach_by",
    "funded_list_source", "applicant_types", "applicant_types_incomplete", "service_areas", "service_area_label",
    "application_status", "opens_on", "timing_verified",
    "deadline_at", "deadline_time_label", "elig_label", "elig_note", "reg_alert", "fit_draft", "checklist",
    "team_fit",
)
MILESTONE_FIELDS = ("id", "kind", "label", "required", "date", "due_at", "source_url")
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
    grant = fields(row, GRANT_FIELDS)
    if isinstance(row.get("requirements"), list):
        grant["requirements"] = [
            fields(item, ("id", "label", "source_url")) for item in row["requirements"] if isinstance(item, dict)
        ]
    if isinstance(row.get("milestones"), list):
        grant["milestones"] = [
            fields(item, MILESTONE_FIELDS) for item in row["milestones"] if isinstance(item, dict)
        ]
    if isinstance(row.get("page_flag"), dict):
        grant["page_flag"] = fields(row["page_flag"], ("date", "added_dates", "url"))
    return grant


def public_health(record):
    health = fields(record, HEALTH_FIELDS)
    health["counts"] = {key: value for key, value in (record.get("counts") or {}).items()
                        if key in PUBLIC_METRICS and type(value) is int}
    return health


def encode_public_payload(payload):
    # Prevent HTML parsing inside the script element, including a literal </script>.
    return json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
