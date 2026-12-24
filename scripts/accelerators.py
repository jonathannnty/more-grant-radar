"""Application accelerators + eligibility screen (radar v2, items 3c / 4a / 4b).

Pure functions over a grant row + a More Therapy profile. Imported by generate.py
so every row on the site carries: an eligibility label, a registration lead-time
alert, a first-draft "why MORE fits" paragraph, and an application checklist.
Results for MORE come only from the checked evidence below. A row's scoring_map is
quoted as it is, so it must not claim one.
"""
from datetime import date

# MORE's evidence, checked against the published papers in December 2026, for the draft paragraph below. Use each text
# whole: a result comes with its comparison group, its source and what limits it. The finder's evidence passage
# (site/exhibit_e_language.json) has the same two paragraphs of results, among others, and the partner email
# (outreach_wave.py) gives the results on opioid misuse in fewer words. tests/test_evidence.py holds all of them, so
# change them together.
MORE_EVIDENCE = {
    "trials": (
        "MORE has been tested in at least 16 published randomized controlled trials, covering addiction, chronic "
        "pain and other conditions (as of December 2026). Some were funded by the National Institutes of Health or "
        "the Department of Defense. MORE's developer, Dr. Eric Garland, is an author of each trial described here."
    ),
    # From the papers' own conflict-of-interest statements.
    "income": "Dr. Garland also earns income from MORE training and books.",
    "misuse": (
        "In a randomized trial of 250 people with chronic pain who were misusing their prescribed opioids, 45% of "
        "the MORE participants assessed nine months after treatment (36 of 80) were no longer misusing them, "
        "compared with 24% (19 of 78) in supportive group therapy; the other 92 were not assessed at nine months "
        "(Garland et al., 2022, JAMA Internal Medicine). Another randomized trial, funded by the Department of "
        "Defense, found that MORE reduced pain and opioid dose more than supportive group therapy did in past and "
        "present military personnel prescribed opioids for chronic pain, but found no overall difference in opioid "
        "misuse (Garland et al., 2024, American Journal of Psychiatry). In both trials, therapists trained by Dr. "
        "Garland led the sessions."
    ),
    "methadone": (
        "In a randomized trial of 154 people receiving methadone for opioid use disorder who also had chronic pain, "
        "51% of those who received MORE as well as usual care used an illicit drug (marijuana included) within 16 "
        "weeks, against 57% with usual care alone, and 13% left methadone treatment, against 22%. After adjustment "
        "for factors chosen in advance, such as recent drug use, the risk of drug use was 42% lower with MORE and "
        "the risk of leaving treatment was 59% lower. Without that adjustment, neither difference was statistically "
        "significant. Research clinicians led the MORE sessions; the authors say it is still unknown how well MORE "
        "works when a clinic's own clinicians deliver it (Cooperman et al., 2024, JAMA Psychiatry)."
    ),
}

# Known conditional eligibility gates, matched against a row's eligibility/notes text.
_GATES = [
    ("2+ consecutive years", "2+ yr state (Ohio SoS) registration", "ohio_registration_2yr"),
    ("2-year", "2+ yr state registration", "ohio_registration_2yr"),
    ("in operation for at least two years", "2+ yr in operation", "ohio_registration_2yr"),
    ("certified (or certifiable", "ADMH/state provider certification", "provider_cert"),
    ("certified by", "state provider certification", "provider_cert"),
    ("info session", "mandatory info-session attendance", "info_session"),
    ("info-session", "mandatory info-session attendance", "info_session"),
    ("engage in business in texas", "must show Texas business presence", "tx_presence"),
    ("business in texas", "must show Texas business presence", "tx_presence"),
]


def _text(r):
    return " ".join(str(r.get(k) or "") for k in ("eligibility", "notes", "accounts_needed")).lower()


def eligibility_label(r, profile):
    """Return (label, note). Honest: flags conditions, never fake-resolves an unknown."""
    fp = r.get("forprofit_direct")
    path = r.get("path") or ""
    txt = _text(r)
    conds = []
    for needle, human, key in _GATES:
        if needle in txt and human not in conds:
            # if the profile has a definite answer, fold it in; else flag to verify
            state = profile.get("gates", {}).get(key)
            conds.append(human + ("" if state is None else f" [{'met' if state else 'NOT met'}]"))
    cond = "; ".join(conds)

    if fp == "N":
        return ("Sub / line-item only", "for-profits cannot apply directly" + (f" · {cond}" if cond else ""))
    if fp == "unclear":
        return ("Verify eligibility", cond or "for-profit eligibility not yet confirmed on the primary source")
    # forprofit_direct == 'Y'
    if path.startswith("Direct"):
        return (("Direct-eligible — with conditions" if cond else "Direct-eligible"), cond)
    return ("Eligible (partner path)", cond)


def reg_alert(r, today):
    """True + message when this row needs slow federal registrations before its deadline."""
    acc = (r.get("accounts_needed") or "").lower()
    needs_reg = any(k in acc for k in ("sam", "uei", "era commons", "sba", "grants.gov"))
    if not needs_reg:
        return None
    d = r.get("deadline")
    if not d:
        return None
    days = (date.fromisoformat(d) - today).days
    if 0 <= days <= 70:
        which = []
        if "sam" in acc or "uei" in acc:
            which.append("SAM.gov/UEI")
        if "era commons" in acc:
            which.append("eRA Commons")
        if "sba" in acc:
            which.append("SBA registry")
        return f"Start {', '.join(which) or 'registrations'} now — they take weeks and this closes in {days} days."
    return None


def direct_application_fit(row, profile):
    """Return only the public result of checking More Therapy's profile."""
    if row.get("path") not in ("Direct", "Direct/Sub") or row.get("subcontract_path"):
        return "outside"
    if row.get("forprofit_direct") == "N":
        return "outside"
    label, note = eligibility_label(row, profile)
    if "[NOT met]" in note:
        return "outside"
    areas = row.get("service_areas") or []
    registrations = profile.get("registrations", {})
    accounts = (row.get("accounts_needed") or "").lower()
    required = [
        key for key, terms in (
            ("sam_uei", ("sam.gov", "uei", "grants.gov")),
            ("era_commons", ("era commons",)),
            ("sba_registry", ("sba",)),
        ) if any(term in accounts for term in terms)
    ]
    if (label == "Direct-eligible" and "US" in areas and "for-profit" in (row.get("applicant_types") or [])
            and all(registrations.get(key) is True for key in required)):
        return "strong"
    return "confirm"


def fit_draft(r):
    """A tailored first-draft evidence/EBP paragraph the writer edits, not starts blank.

    More Therapy sells the training and can apply for some of these grants itself, so the paragraph must not call it
    neutral or say that it does not compete for the award. The same goes for the partner email.
    """
    funder = r.get("funder") or "the funder"
    sm = (r.get("scoring_map") or "").strip()
    where = ""
    if sm:
        clip = sm if len(sm) <= 220 else sm[:220].rstrip() + "…"
        stop = "" if clip[-1] in ".!?…" else "."
        where = f" In this opportunity MORE maps directly onto the review criteria — {clip}{stop}"
    return (
        f"More Therapy proposes to train {funder}'s front-line behavioral-health and "
        f"substance-use clinicians in MORE (Mindfulness-Oriented Recovery Enhancement), an "
        f"evidence-based intervention for co-occurring opioid use disorder and chronic pain. "
        f"{' '.join(MORE_EVIDENCE.values())}"
        f"{where} More Therapy's training strengthens this application's evidence-based-practice "
        f"adoption and workforce-development case."
    )


def checklist(r, today):
    """Ordered application pre-flight items from the fine-print we already store."""
    items = []
    if r.get("portal"):
        items.append(("Portal", r["portal"]))
    if r.get("accounts_needed"):
        items.append(("Accounts / registrations", r["accounts_needed"]))
    ra = reg_alert(r, today)
    if ra:
        items.append(("⚠ Lead time", ra))
    if r.get("match_required"):
        items.append(("Match", r["match_required"]))
    if r.get("page_limit"):
        items.append(("Page limits", r["page_limit"]))
    if r.get("attachments"):
        items.append(("Required attachments", r["attachments"]))
    return items
