const datePattern = /^\d{4}-\d{2}-\d{2}$/;
const offsetPattern = /(?:Z|[+-]\d{2}:\d{2})$/;

export const PROVIDER_PATHS = ["Line-item", "Sub", "Direct/Sub"];
export const MATCH_MAX_AGE_DAYS = 30;

export function isProviderGrant(grant) {
  return PROVIDER_PATHS.includes(grant?.path);
}

// Today's date on the UTC clock, which is the clock the weekly check stamps details_checked_on with.
export function utcDate(now) {
  return now.toISOString().slice(0, 10);
}

// A match needs each of these recorded on the grant. Absent, null, or stale all count as missing.
// utcToday is today's date in UTC (see utcDate), so a check stamped today counts in every zone.
export function missingMatchEvidence(grant, utcToday) {
  const missing = [];
  if (!(Array.isArray(grant.applicant_types) && grant.applicant_types.length && grant.applicant_types_complete === true)) {
    missing.push("applicant_types");
  }
  if (typeof grant.applicant_types_quote !== "string" || !grant.applicant_types_quote.trim()) missing.push("applicant_types_quote");
  if (grant.requirements_checked !== true) missing.push("requirements");
  if (grant.milestones_checked !== true) missing.push("milestones");
  if (grant.application_status !== "open") missing.push("application_status");
  const checked = grant.details_checked_on;
  const age = datePattern.test(checked || "")
    ? (Date.parse(utcToday + "T00:00:00Z") - Date.parse(checked + "T00:00:00Z")) / 86400000 : NaN;
  if (!(age >= 0 && age <= MATCH_MAX_AGE_DAYS)) missing.push("details_checked_on");
  return missing;
}

export function hasItems(list) {
  return Array.isArray(list) && list.length > 0;
}

// Whether anything about who can apply has been recorded for the grant. With nothing recorded, the page already
// says "Check eligibility"; only an incomplete or out-of-date record is worth a sentence of its own.
export function hasRecordedDetails(grant) {
  return (Array.isArray(grant.applicant_types) && grant.applicant_types.length > 0)
    || (typeof grant.applicant_types_quote === "string" && Boolean(grant.applicant_types_quote.trim()))
    || grant.requirements_checked === true || grant.milestones_checked === true
    || hasItems(grant.requirements) || hasItems(grant.milestones)
    || datePattern.test(grant.details_checked_on || "");
}

function milestoneState(milestone, now, calendarDate) {
  const timestamp = milestone.due_at;
  if (typeof timestamp === "string" && offsetPattern.test(timestamp)) {
    if (milestone.date && timestamp.slice(0, 10) !== milestone.date) return "confirm";
    const due = Date.parse(timestamp);
    if (Number.isFinite(due)) return due <= now.getTime() ? "passed" : "future";
  }
  if (!datePattern.test(milestone.date || "")) return "confirm";
  if (milestone.date === calendarDate) return "confirm";
  return milestone.date < calendarDate ? "passed" : "future";
}

function providerFit(grant, state, serviceAreas, organizationType, reasons) {
  if (!isProviderGrant(grant)) return "outside";
  if (state && grant.state && !grant.service_areas?.length && ![state, "US"].includes(grant.state)) return "outside";

  const geography = grant.service_areas || [];
  let locationMatches = Boolean(state) && (geography.includes("US") || geography.includes(state));
  const local = geography.filter(area => area.startsWith(state + ":"));
  if (!locationMatches && local.length) {
    const selected = serviceAreas.filter(area => area.startsWith(state + ":"));
    if (selected.length && !selected.some(area => local.includes(area))) return "outside";
    locationMatches = selected.length > 0;
  }
  if (state && geography.length && !locationMatches && !local.length) return "outside";

  const types = grant.applicant_types || [];
  const typeMatches = Boolean(organizationType) && types.includes(organizationType);
  // Hide a grant for an unlisted type only when the list is known complete; otherwise it stays listed as "confirm".
  if (organizationType && types.length && !typeMatches && grant.applicant_types_complete === true) return "outside";
  if (!locationMatches) reasons.push(local.length ? "Select the area your organization serves." : "Confirm the grant’s service area.");
  if (!typeMatches) reasons.push("Confirm the eligible organization type.");
  return locationMatches && typeMatches ? "strong" : "confirm";
}

export function evaluateOpportunity(grant, {
  state = "", serviceAreas = [], organizationType = "", completedMilestones = [],
  confirmedRequirements = [], audience = "providers", now = new Date(),
} = {}) {
  const reasons = [];
  const calendarDate = [now.getFullYear(), now.getMonth() + 1, now.getDate()]
    .map((value, index) => String(value).padStart(index ? 2 : 4, "0")).join("-");
  let fit;
  if (audience === "team") {
    const direct = ["Direct", "Direct/Sub"].includes(grant.path) && !grant.subcontract_path;
    fit = direct && grant.forprofit_direct !== "N" ? grant.team_fit || "confirm" : "outside";
    if (fit === "confirm") reasons.push(grant.elig_note || "Confirm More Therapy’s direct eligibility.");
  } else {
    fit = providerFit(grant, state, serviceAreas, organizationType, reasons);
  }

  const unmet = (grant.requirements || []).filter(item => !confirmedRequirements.includes(item.id));
  reasons.push(...unmet.map(item => item.label));
  if (unmet.length && fit === "strong") fit = "confirm";

  const conflictingDeadline = grant.deadline && grant.deadline_at && grant.deadline_at.slice(0, 10) !== grant.deadline;
  const finalDeadline = grant.deadline || grant.deadline_at
    ? { id: "final", label: "Application deadline", date: grant.deadline,
        due_at: conflictingDeadline ? null : grant.deadline_at, time_label: conflictingDeadline ? null : grant.deadline_time_label }
    : null;
  const mandatory = (grant.milestones || [])
    .filter(item => item.required && !completedMilestones.includes(item.id))
    .sort((a, b) => String(a.date || "").localeCompare(String(b.date || ""))
      || String(a.due_at || "").localeCompare(String(b.due_at || "")));
  const blockedMilestones = mandatory.filter(item => milestoneState(item, now, calendarDate) === "passed");
  const uncertainMilestone = mandatory.find(item => milestoneState(item, now, calendarDate) === "confirm");
  const deadlineState = finalDeadline && milestoneState(finalDeadline, now, calendarDate);
  let nextAction = mandatory[0] || finalDeadline;
  let timing = "confirm";

  if (conflictingDeadline) {
    nextAction = finalDeadline;
    reasons.push("The recorded dates disagree. Confirm the deadline with the funder.");
  } else if (deadlineState === "passed" || grant.application_status === "closed") {
    timing = "closed";
    nextAction = finalDeadline;
  } else if (blockedMilestones.length) {
    timing = "closed";
    nextAction = blockedMilestones[0];
    reasons.push("The required step has passed. Continue only if your organization completed it.");
  } else if (uncertainMilestone || deadlineState === "confirm") {
    nextAction = uncertainMilestone || finalDeadline;
    reasons.push("Confirm the cutoff with the funder.");
  } else if (grant.application_status === "watch" || (!finalDeadline && grant.cycle_watch && !grant.application_status)) {
    timing = "watch";
    nextAction = null;
  } else if (grant.timing_verified) {
    if (grant.opens_on && grant.opens_on >= calendarDate && grant.application_status !== "open") {
      timing = "announced";
      nextAction = { label: "Applications open", date: grant.opens_on };
    } else if (grant.application_status === "open" || (grant.opens_on && grant.opens_on < calendarDate)) {
      timing = "open";
    } else if (grant.application_status === "announced") {
      timing = "announced";
    }
  } else {
    reasons.push("Confirm the application window and prerequisites with the funder.");
  }

  if (timing !== "open" && fit === "strong") fit = "confirm";
  let missingEvidence = [];
  if (audience !== "team" && fit !== "outside") {
    missingEvidence = missingMatchEvidence(grant, utcDate(now));
    if (missingEvidence.length && fit === "strong") fit = "confirm";
    const gaps = missingEvidence.filter(item => item !== "application_status");
    if (gaps.length && hasRecordedDetails(grant)) {
      const onlyOld = gaps.join() === "details_checked_on" && Boolean(grant.details_checked_on);
      reasons.push((onlyOld ? `We last checked this grant more than ${MATCH_MAX_AGE_DAYS} days ago.`
        : "We may not have found all of the funder’s rules.") + " Confirm eligibility with the funder.");
    }
  }
  return { fit, timing, nextAction, reasons, blockedMilestones, finalDeadline, missingEvidence };
}
