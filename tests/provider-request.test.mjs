import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import * as dashboard from "../site/dashboard.mjs";

const request = { grantId: "tx-oafc-core-2026f", grantName: "Texas CORE Grants", state: "TX", organizationType: "nonprofit" };

test("kit request carries the grant, state, and organization type to the contact page", () => {
  const url = dashboard.kitRequestURL(request);
  assert.equal(url.origin + url.pathname, "https://moretherapy.com/contact");
  assert.deepEqual(Object.fromEntries(url.searchParams), {
    message: "Grant kit request: Texas CORE Grants (tx-oafc-core-2026f). State: Texas. Organization type: Nonprofit.",
    grant_id: "tx-oafc-core-2026f", grant_name: "Texas CORE Grants", grant_state: "TX", grant_org_type: "nonprofit",
  });
  assert.equal(url.href, "https://moretherapy.com/contact?message=Grant%20kit%20request%3A%20Texas%20CORE%20Grants%20%28tx-oafc-core-2026f%29.%20State%3A%20Texas.%20Organization%20type%3A%20Nonprofit.&grant_id=tx-oafc-core-2026f&grant_name=Texas%20CORE%20Grants&grant_state=TX&grant_org_type=nonprofit");
});

test("kit request leaves out filters the visitor has not chosen", () => {
  const url = dashboard.kitRequestURL({ ...request, state: "", organizationType: "???" });
  assert.deepEqual([...url.searchParams.keys()], ["message", "grant_id", "grant_name"]);
  assert.equal(url.searchParams.get("message"), "Grant kit request: Texas CORE Grants (tx-oafc-core-2026f).");
});

test("kit request encodes markup in a grant name", () => {
  const grantName = 'Pain + OUD <script>alert("x")</script> & more';
  const url = dashboard.kitRequestURL({ ...request, grantName });
  assert.equal(url.searchParams.get("grant_name"), grantName);
  assert.doesNotMatch(url.href, /[<>"]|&\s/);
});

test("finder code holds no kit document address", () => {
  const source = readFileSync(new URL("../site/dashboard.mjs", import.meta.url), "utf8");
  assert.doesNotMatch(source, /kit_url|docs\.google\.com|Get the Grant Kit|Ask about a Grant Kit/);
  assert.match(source, />Request the grant kit</);
});

test("providers see what was found, never a claim about every rule, and the team keeps its own label", () => {
  assert.equal(dashboard.fitLabels.providers.strong, "Meets the rules we found");
  assert.equal(dashboard.fitLabels.providers.confirm, "Check eligibility");
  assert.equal(dashboard.fitLabels.team.strong, "Strong match");
});

test("rating shows the standing line, the quote as plain text, and the check date", () => {
  const html = dashboard.providerRatingHTML({
    applicant_types_quote: 'Eligible — "nonprofits" <a href="https://evil.example">click</a> & <script>alert(1)</script>',
    details_checked_on: "2026-12-01",
  }, "strong");
  assert.match(html, /<h4>Meets the rules we found<\/h4>/);
  assert.match(html, /<p>The funder’s notice may have other rules\. The funder decides eligibility\.<\/p>/);
  assert.match(html, /<blockquote class="funder-quote">Eligible — &quot;nonprofits&quot; &lt;a href=&quot;https:\/\/evil\.example&quot;&gt;click&lt;\/a&gt; &amp; &lt;script&gt;alert\(1\)&lt;\/script&gt;<\/blockquote>/);
  assert.match(html, /Who can apply: checked Dec 1, 2026/);
  assert.doesNotMatch(html, /<a |<script/);
});

test("rating without a quote or date still shows a standing line, and names other rules only beside some", () => {
  const html = dashboard.providerRatingHTML({}, "confirm");
  assert.match(html, /<h4>Check eligibility<\/h4>/);
  assert.match(html, /<p>Read the funder’s notice for its rules\. The funder decides eligibility\.<\/p>/);
  assert.doesNotMatch(html, /blockquote|checked|other rules/);
  for (const row of [{ requirements: [{ id: "license", label: "Be licensed." }] }, { milestones: [{ id: "loi", label: "Letter of intent" }] },
    { applicant_types_quote: "Nonprofits may apply." }]) assert.match(dashboard.providerRatingHTML(row, "confirm"), /may have other rules/);
  assert.match(dashboard.providerRatingHTML({ requirements: [], milestones: [] }, "confirm"), /Read the funder’s notice/);
});

test("a rule with a tick box is not repeated under What to confirm on the finder", () => {
  const row = { requirements: [{ id: "license", label: "Be licensed." }] };
  const reasons = ["Confirm the grant’s service area.", "Be licensed.", "Confirm the grant’s service area."];
  assert.deepEqual(dashboard.reasonsToShow(row, reasons, true), ["Confirm the grant’s service area.", "Check off the requirements below."]);
  assert.deepEqual(dashboard.reasonsToShow(row, ["Be licensed."], true), ["Check off the requirements below."]);
  assert.deepEqual(dashboard.reasonsToShow(row, [], true), [], "every box is ticked: nothing is left to say");
  assert.deepEqual(dashboard.reasonsToShow(row, reasons, false), ["Confirm the grant’s service area.", "Be licensed."]);
  assert.deepEqual(dashboard.reasonsToShow({}, reasons, true), ["Confirm the grant’s service area.", "Be licensed."]);
  const page = readFileSync(new URL("../site/dashboard.mjs", import.meta.url), "utf8");
  assert.match(page, /reasonsToShow\(row, item\.reasons, providers\)/);
});

test("a rule that binds only some applicants can be ticked by the others", () => {
  const page = readFileSync(new URL("../site/dashboard.mjs", import.meta.url), "utf8");
  assert.match(page, /"My organization meets these requirements, or they don’t apply to it"/);
});

test("a link to a closed grant says it closed and when", () => {
  const closed = [{ grant_id: "ct-old", name: "Recovery Centers — next cycle (unverified)", deadline: "2026-12-18" }, { grant_id: "no-date", name: "Rolling Fund" }];
  assert.deepEqual(dashboard.missingGrantNotice("ct-old", closed, dashboard.providerGrantTitle), {
    title: "This grant has closed", body: "Recovery Centers closed on Dec 18, 2026. Choose another grant from the list.",
  });
  assert.equal(dashboard.missingGrantNotice("no-date", closed).body, "Rolling Fund is no longer accepting applications. Choose another grant from the list.");
  assert.equal(dashboard.missingGrantNotice("never-listed", closed).title, "This grant is no longer listed");
  assert.equal(dashboard.missingGrantNotice("", closed).title, "Select an opportunity");
});

test("providers never read the team-facing sentence", () => {
  const row = { heart: "Team with Garland/U. Utah.", provider_summary: "Funds clinician training in evidence-based care." };
  assert.equal(dashboard.fitSentence(row, "providers"), "Funds clinician training in evidence-based care.");
  assert.equal(dashboard.fitSentence({ heart: row.heart }, "providers"), "");
  assert.equal(dashboard.fitSentence(row, "team"), "Team with Garland/U. Utah.");
});

test("a closed grant shows no rating block, as its header shows no rating", () => {
  const row = { applicant_types_quote: "Eligible applicants are nonprofits.", details_checked_on: "2026-12-01" };
  assert.equal(dashboard.providerRatingHTML(row, "confirm", "closed"), "");
  assert.equal(dashboard.providerRatingHTML(row, "outside", "closed"), "");
  assert.match(dashboard.providerRatingHTML(row, "confirm", "open"), /<h4>Check eligibility<\/h4>/);
  assert.match(dashboard.providerRatingHTML(row, "confirm", "announced"), /<h4>Check eligibility<\/h4>/);
});

test("the missing and closed notices are for the finder only", () => {
  const closed = [{ grant_id: "ct-old", name: "Old Grant", deadline: "2026-12-18" }];
  const before = { title: "Select an opportunity", body: "Review eligibility, deadlines, and the funder’s application requirements.", focusable: false };
  assert.deepEqual(dashboard.emptyDetailNotice("filtered-out", "team", closed), before);
  assert.deepEqual(dashboard.emptyDetailNotice("ct-old", "team", closed), before);
  assert.deepEqual(dashboard.emptyDetailNotice("", "team", closed), before);
  assert.deepEqual(dashboard.emptyDetailNotice("nope", "providers", closed), {
    title: "This grant is no longer listed", body: "It may have closed or been withdrawn. Choose another grant from the list.", focusable: true,
  });
  assert.equal(dashboard.emptyDetailNotice("ct-old", "providers", closed).title, "This grant has closed");
  assert.deepEqual(dashboard.emptyDetailNotice("", "providers", closed), before);
});

test("the detail actions container is written only when it has content", () => {
  const notice = "https://example.org/notice";
  const portal = "https://example.org/portal";
  assert.equal(dashboard.detailActionsHTML({ notice, portal: notice, primaryLink: notice, providers: true }), "");
  assert.equal(dashboard.detailActionsHTML({ notice: "", portal: "", primaryLink: "", providers: true }), "");
  assert.equal(dashboard.detailActionsHTML({ notice, portal, primaryLink: portal, providers: true }),
    `<div class="detail-actions"><a class="button" href="${notice}">Funder’s notice</a></div>`);
  assert.match(dashboard.detailActionsHTML({ notice: "", portal: "", primaryLink: "", providers: false }),
    /^<div class="detail-actions"><button type="button" class="button" data-copy-link>Copy grant link<\/button><\/div>$/);
});

test("the cost-share requirement reads Matching funds", () => {
  assert.equal(dashboard.requirementLabels.match_required, "Matching funds");
  assert.ok(!Object.values(dashboard.requirementLabels).includes("Match"));
});

test("the finder lists only provider routes and the team page lists every row", () => {
  const rows = ["Line-item", "Sub", "Direct/Sub", "Direct", undefined].map((path, index) => ({ grant_id: "g" + index, path }));
  assert.deepEqual(dashboard.audienceRows(rows, "providers").map(row => row.path), ["Line-item", "Sub", "Direct/Sub"]);
  assert.equal(dashboard.audienceRows(rows, "team"), rows);
  const source = readFileSync(new URL("../site/dashboard.mjs", import.meta.url), "utf8");
  assert.match(source, /audienceRows\(allRows, audience\)/);
});

test("on narrow screens the header sticks at the top of its badge row", () => {
  assert.equal(dashboard.stickOffset(100, 340), 240);
  assert.equal(dashboard.stickOffset(100, null), 0);
  assert.equal(dashboard.stickOffset(100, 90), 0);
});

test("the check date reads as stored in every zone", () => {
  const saved = process.env.TZ;
  try {
    for (const zone of ["America/Los_Angeles", "UTC", "Pacific/Kiritimati"]) {
      process.env.TZ = zone;
      assert.match(dashboard.providerRatingHTML({ details_checked_on: "2026-12-21" }, "strong", "open"), /Who can apply: checked Dec 21, 2026/);
    }
  } finally {
    saved === undefined ? delete process.env.TZ : process.env.TZ = saved;
  }
});

test("on narrow screens focus on a header control above the screen brings the header's start back", () => {
  assert.equal(dashboard.revealsHeadStart(true, -291), true);
  assert.equal(dashboard.revealsHeadStart(true, 0), false);
  assert.equal(dashboard.revealsHeadStart(true, 63), false);
  assert.equal(dashboard.revealsHeadStart(false, -291), false);
  const source = readFileSync(new URL("../site/dashboard.mjs", import.meta.url), "utf8");
  assert.match(source, /addEventListener\("focusin"[\s\S]*?revealsHeadStart\(!splitView\.matches, event\.target\.getBoundingClientRect\(\)\.top\)/);
});

test("the finder's application link comes from portal_url and the team page's from the portal text", () => {
  const row = { portal: "Funder portal (https://example.org/team-portal), then email", portal_url: "https://example.org/apply" };
  assert.equal(dashboard.portalLink(row, true), "https://example.org/apply");
  assert.equal(dashboard.portalLink(row, false), "https://example.org/team-portal");
  assert.equal(dashboard.portalLink({ portal: row.portal }, true), "");
  assert.equal(dashboard.portalLink({ portal_url: row.portal_url }, false), "");
  assert.equal(dashboard.portalLink({ portal: "https://example.org/whole" }, false), "https://example.org/whole");
  assert.equal(dashboard.portalLink({ portal_url: "javascript:alert(1)" }, true), "");
  assert.equal(dashboard.portalLink({}, true), "");
  assert.equal(dashboard.portalLink({ portal: null }, false), "");
});

const workingNotes = {
  eligibility: "Nonprofits & counties", portal: "Grants.gov (partner applies)", accounts_needed: "None for More Therapy",
  match_required: "None", page_limit: "10 pages", attachments: "Budget <draft>", scoring_map: "C EBP 5 pts (name MORE)",
};

test("the finder writes no Application requirements block, whatever the row carries", () => {
  assert.equal(dashboard.applicationRequirementsHTML({}, true), "");
  assert.equal(dashboard.applicationRequirementsHTML(workingNotes, true), "");
  // Recorded requirements and mandatory steps are check lists above the block, on both pages; they are not its content.
  const recorded = {
    requirements: [{ id: "license", label: "State license", quote: "Must hold a license" }],
    milestones: [{ id: "loi", label: "Letter of intent", required: true, date: "2027-01-15" }],
  };
  assert.equal(dashboard.applicationRequirementsHTML(recorded, true), "");
  assert.equal(dashboard.applicationRequirementsHTML({ ...workingNotes, ...recorded }, true), "");
});

test("the team page writes the Application requirements block only when it has content", () => {
  assert.equal(dashboard.applicationRequirementsHTML({}, false), "");
  assert.equal(dashboard.applicationRequirementsHTML({ page_limit: "10 pages", eligibility: "", portal: null }, false), "");
  assert.equal(dashboard.applicationRequirementsHTML(workingNotes, false),
    '<details><summary>Application requirements</summary><dl class="detail-facts">'
    + "<div><dt>Eligible applicants</dt><dd>Nonprofits &amp; counties</dd></div>"
    + "<div><dt>Submission method</dt><dd>Grants.gov (partner applies)</dd></div>"
    + "<div><dt>Registration</dt><dd>None for More Therapy</dd></div>"
    + "<div><dt>Matching funds</dt><dd>None</dd></div>"
    + "<div><dt>Required attachments</dt><dd>Budget &lt;draft&gt;</dd></div>"
    + "<div><dt>Scoring criteria</dt><dd>C EBP 5 pts (name MORE)</dd></div>"
    + "</dl></details>");
  assert.equal(dashboard.applicationRequirementsHTML({ match_required: "25% — cash" }, false),
    '<details><summary>Application requirements</summary><dl class="detail-facts">'
    + "<div><dt>Matching funds</dt><dd>25% — cash</dd></div></dl></details>");
});

test("the page builds its portal link and its requirements block through the tested functions", () => {
  const source = readFileSync(new URL("../site/dashboard.mjs", import.meta.url), "utf8");
  assert.match(source, /const portal = portalLink\(row, providers\);/);
  assert.match(source, /\$\{applicationRequirementsHTML\(row, providers\)\}/);
  assert.equal(source.match(/<summary>Application requirements<\/summary>/g).length, 1);
});
