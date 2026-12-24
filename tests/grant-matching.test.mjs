import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const matching = await import("../site/grant-matching.mjs").catch(() => ({}));
const evaluate = matching.evaluateOpportunity;
const missingMatchEvidence = matching.missingMatchEvidence;
const grant = {
  grant_id: "ct-recovery",
  state: "CT",
  service_areas: ["CT"],
  applicant_types: ["nonprofit"],
  applicant_types_complete: true,
  applicant_types_quote: "Eligible applicants are private nonprofit organizations.",
  requirements_checked: true,
  milestones_checked: true,
  details_checked_on: "2026-12-01",
  application_status: "open",
  timing_verified: true,
  deadline: "2026-12-18",
  deadline_at: "2026-12-18T15:00:00-05:00",
  path: "Line-item",
  milestones: [{ id: "loi", required: true, date: "2026-10-23", due_at: "2026-10-23T15:00:00-04:00" }],
};
const provider = { state: "CT", organizationType: "nonprofit", now: new Date("2026-12-09T17:00:00Z"), audience: "providers" };

test("missed required LOI closes the route for new applicants", () => {
  assert.equal(evaluate?.(grant, provider).timing, "closed");
  assert.equal(evaluate(grant, provider).blockedMilestones[0].id, "loi");
});
test("completed LOI exposes the later deadline", () => {
  const result = evaluate?.(grant, { ...provider, completedMilestones: ["loi"] });
  assert.equal(result?.fit, "strong");
  assert.equal(result.nextAction.date, "2026-12-18");
});
test("missed optional LOI leaves the route open", () => {
  assert.equal(evaluate?.({ ...grant, milestones: [{ ...grant.milestones[0], required: false }] }, provider).timing, "open");
});
test("same-state provider outside county cannot be a strong match", () => {
  const local = { ...grant, service_areas: ["CT:hartford"], milestones: [] };
  assert.equal(evaluate?.(local, { ...provider, serviceAreas: ["CT:new-haven"] }).fit, "outside");
  assert.equal(evaluate(local, provider).fit, "confirm");
});
test("watch date never makes a grant announced", () => {
  const watch = { state: "CT", path: "Line-item", cycle_watch: "2026-12-12" };
  assert.equal(evaluate?.(watch, provider).timing, "watch");
  assert.equal(evaluate(watch, provider).nextAction, null);
});
test("unknown rules and cutoff are confirmation steps", () => {
  assert.equal(evaluate?.({ ...grant, milestones: [], applicant_types: null }, provider).fit, "confirm");
  const dateOnly = { ...grant, milestones: [], deadline: "2026-12-09", deadline_at: null };
  assert.equal(evaluate(dateOnly, provider).timing, "confirm");
});
test("contradictory dates do not close a newly extended opportunity", () => {
  const conflict = { ...grant, milestones: [], deadline_at: "2026-12-07T15:00:00-05:00" };
  const result = evaluate(conflict, provider);
  assert.equal(result.timing, "confirm");
  assert.equal(result.fit, "confirm");
  assert.equal(result.nextAction.date, "2026-12-18");
  assert.equal(result.nextAction.due_at, null);
});
test("provider-only grant is outside the team view", () => {
  assert.equal(evaluate?.(grant, { ...provider, audience: "team" }).fit, "outside");
});
test("an announced date opens the round without unsigned-internal dates", () => {
  const upcoming = { ...grant, milestones: [], application_status: "announced", opens_on: "2026-12-12" };
  assert.equal(evaluate?.(upcoming, provider).timing, "announced");
  assert.equal(evaluate(upcoming, { ...provider, now: new Date("2026-12-14T17:00:00Z") }).timing, "open");
});
test("organization-specific requirements must be confirmed even with a matching type and area", () => {
  const licensed = { ...grant, milestones: [], requirements: [{ id: "license", label: "Licensed treatment provider" }] };
  assert.equal(evaluate?.(licensed, provider).fit, "confirm");
  assert.equal(evaluate(licensed, { ...provider, confirmedRequirements: ["license"] }).fit, "strong");
});

const open = { ...grant, milestones: [] };
test("a grant with every recorded detail is a match", () => {
  const result = evaluate(open, provider);
  assert.equal(result.fit, "strong");
  assert.deepEqual(result.missingEvidence, []);
});
for (const [name, change, missing] of [
  ["a missing completeness mark", { applicant_types_complete: undefined }, "applicant_types"],
  ["an incomplete applicant list", { applicant_types_complete: false }, "applicant_types"],
  ["a missing funder quote", { applicant_types_quote: " " }, "applicant_types_quote"],
  ["requirements that were never looked for", { requirements_checked: undefined, requirements: [] }, "requirements"],
  ["mandatory steps that were never looked for", { milestones_checked: undefined }, "milestones"],
  ["a missing check date", { details_checked_on: undefined }, "details_checked_on"],
  ["a check older than 30 days", { details_checked_on: "2026-11-08" }, "details_checked_on"],
  ["a check dated in the future", { details_checked_on: "2026-12-11" }, "details_checked_on"],
]) {
  test(name + " shows Check eligibility", () => {
    const result = evaluate({ ...open, ...change }, provider);
    assert.equal(result.fit, "confirm");
    assert.deepEqual(result.missingEvidence, [missing]);
  });
}
test("a check exactly 30 days old still counts", () => {
  assert.equal(evaluate({ ...open, details_checked_on: "2026-11-09" }, provider).fit, "strong");
});
const complete = open;
// The weekly check stamps details_checked_on with its run's UTC date.
function inZone(zone, run) {
  const saved = process.env.TZ;
  process.env.TZ = zone;
  try { return run(); } finally { saved === undefined ? delete process.env.TZ : process.env.TZ = saved; }
}
const lateWest = { ...provider, now: new Date("2026-12-10T03:00:00Z") };
test("a check stamped with today's UTC date counts for a visitor whose local date is still yesterday", () => {
  inZone("America/Los_Angeles", () => {
    assert.equal(lateWest.now.getDate(), 9);
    const result = evaluate({ ...open, details_checked_on: "2026-12-10" }, lateWest);
    assert.equal(result.fit, "strong");
    assert.deepEqual(result.missingEvidence, []);
  });
});
test("a check dated after today's UTC date is not a match", () => {
  inZone("America/Los_Angeles", () => {
    const result = evaluate({ ...open, details_checked_on: "2026-12-11" }, lateWest);
    assert.equal(result.fit, "confirm");
    assert.deepEqual(result.missingEvidence, ["details_checked_on"]);
  });
});
test("today's UTC date does not depend on the visitor's zone", () => {
  for (const zone of ["America/Los_Angeles", "UTC", "Pacific/Kiritimati"]) {
    inZone(zone, () => assert.equal(matching.utcDate?.(new Date("2026-12-10T03:00:00Z")), "2026-12-10"));
  }
});
test("a check 31 days old is not a match", () => {
  const grant = { ...complete, details_checked_on: "2026-11-19" };
  assert.deepEqual(missingMatchEvidence(grant, "2026-12-20"), ["details_checked_on"]);
});
test("applications must be recorded as open", () => {
  const inferred = { ...open, application_status: undefined, opens_on: "2026-12-01" };
  const result = evaluate(inferred, provider);
  assert.equal(result.timing, "open");
  assert.equal(result.fit, "confirm");
  assert.deepEqual(result.missingEvidence, ["application_status"]);
});
test("a grant with no recorded details is never a match", () => {
  const bare = { grant_id: "bare", state: "CT", path: "Line-item", deadline: "2027-03-01" };
  assert.equal(evaluate(bare, provider).fit, "confirm");
});
test("direct-only grants never reach providers", () => {
  assert.equal(evaluate({ ...open, path: "Direct" }, provider).fit, "outside");
  assert.equal(evaluate({ ...open, path: undefined }, provider).fit, "outside");
  assert.deepEqual(["Line-item", "Sub", "Direct/Sub", "Direct", "", undefined].map(path => matching.isProviderGrant({ path })),
    [true, true, true, false, false, false]);
});
test("the team view keeps its own rating", () => {
  const direct = { grant_id: "d", path: "Direct", forprofit_direct: "Y", team_fit: "strong", application_status: "open", timing_verified: true, deadline: "2027-03-01" };
  const result = evaluate(direct, { ...provider, audience: "team" });
  assert.equal(result.fit, "strong");
  assert.deepEqual(result.missingEvidence, []);
});
test("an unlisted organization type is excluded only when the applicant list is complete", () => {
  const forProfit = { ...provider, organizationType: "for-profit" };
  assert.equal(evaluate(open, forProfit).fit, "outside");
  assert.equal(evaluate({ ...open, applicant_types_complete: false }, forProfit).fit, "confirm");
  assert.equal(evaluate({ ...open, applicant_types_complete: undefined }, forProfit).fit, "confirm");
});
const unconfirmed = /may not have found all of the funder’s rules|last checked this grant/;
test("a gap in the rules and an old check each get their own sentence", () => {
  const sentences = grant => evaluate({ ...open, ...grant }, provider).reasons.filter(reason => unconfirmed.test(reason));
  const gap = "We may not have found all of the funder’s rules. Confirm eligibility with the funder.";
  const old = `We last checked this grant more than ${matching.MATCH_MAX_AGE_DAYS} days ago. Confirm eligibility with the funder.`;
  const past = "2026-11-08", never = undefined;
  assert.deepEqual(sentences({ details_checked_on: past }), [old]);
  assert.deepEqual(sentences({ details_checked_on: past, requirements_checked: false }), [gap]);
  for (const grant of [{ requirements_checked: false }, { milestones_checked: false }, { applicant_types_complete: false },
    { applicant_types_quote: "" }, { details_checked_on: never }]) assert.deepEqual(sentences(grant), [gap], JSON.stringify(grant));
  const source = readFileSync(new URL("../site/grant-matching.mjs", import.meta.url), "utf8");
  assert.doesNotMatch(source, /than 30 days/);
});
const bare = { grant_id: "bare", state: "CT", path: "Line-item", deadline: "2027-03-01" };
test("a grant with nothing recorded is not told its rules are unconfirmed, and is still never a match", () => {
  const result = evaluate(bare, provider);
  assert.equal(result.fit, "confirm");
  assert.deepEqual(result.missingEvidence,
    ["applicant_types", "applicant_types_quote", "requirements", "milestones", "application_status", "details_checked_on"]);
  assert.deepEqual(result.reasons.filter(reason => unconfirmed.test(reason)), []);
  assert.ok(result.reasons.length > 0);
});
test("a grant with a funder quote and a check 31 days old is told its rules are unconfirmed", () => {
  const stale = { ...bare, applicant_types_quote: "Eligible applicants are nonprofits.", details_checked_on: "2026-11-08" };
  const result = evaluate(stale, provider);
  assert.equal(result.fit, "confirm");
  assert.ok(result.missingEvidence.includes("details_checked_on"));
  assert.equal(result.reasons.filter(reason => unconfirmed.test(reason)).length, 1);
});
test("any one recorded who-can-apply detail counts as some recorded details", () => {
  const recorded = matching.hasRecordedDetails;
  for (const nothing of [{}, bare, { applicant_types: [] }, { applicant_types: null }, { applicant_types_quote: "  " },
    { applicant_types_quote: null }, { requirements_checked: false }, { milestones_checked: "yes" }, { details_checked_on: "" },
    { details_checked_on: null }, { applicant_types_complete: true }, { application_status: "open", requirements: [], milestones: [] }]) {
    assert.equal(recorded(nothing), false, JSON.stringify(nothing));
  }
  for (const something of [{ applicant_types: ["nonprofit"] }, { applicant_types_quote: "Eligible applicants are nonprofits." },
    { requirements_checked: true }, { milestones_checked: true }, { details_checked_on: "2026-11-08" },
    { requirements: [{ id: "license", label: "Be licensed." }] }, { milestones: [{ id: "loi", label: "Letter of intent" }] }]) {
    assert.equal(recorded(something), true, JSON.stringify(something));
    const reasons = evaluate({ ...bare, ...something }, provider).reasons;
    assert.equal(reasons.filter(reason => unconfirmed.test(reason)).length, 1, JSON.stringify(something));
  }
});
test("a complete, fresh record is not told its rules are unconfirmed", () => {
  assert.deepEqual(evaluate(open, provider).reasons.filter(reason => unconfirmed.test(reason)), []);
  const notOpen = evaluate({ ...open, application_status: undefined, opens_on: "2026-12-01" }, provider);
  assert.deepEqual(notOpen.missingEvidence, ["application_status"]);
  assert.deepEqual(notOpen.reasons.filter(reason => unconfirmed.test(reason)), []);
});
