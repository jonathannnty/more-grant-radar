import assert from "node:assert/strict";
import test from "node:test";

const evaluate = (await import("../site/grant-matching.mjs").catch(() => ({}))).evaluateOpportunity;
const grant = {
  grant_id: "ct-recovery",
  state: "CT",
  service_areas: ["CT"],
  applicant_types: ["nonprofit"],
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
