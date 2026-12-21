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

test("providers see the funder-rules label and the team keeps its own", () => {
  assert.equal(dashboard.fitLabels.providers.strong, "Matches the funder’s published rules");
  assert.equal(dashboard.fitLabels.providers.confirm, "Check eligibility");
  assert.equal(dashboard.fitLabels.team.strong, "Strong match");
  assert.equal(dashboard.eligibilityNotice, "The funder decides eligibility.");
});

test("rating shows the standing line, the quote as plain text, and the check date", () => {
  const html = dashboard.providerRatingHTML({
    applicant_types_quote: 'Eligible — "nonprofits" <a href="https://evil.example">click</a> & <script>alert(1)</script>',
    details_checked_on: "2026-12-01",
  }, "strong");
  assert.match(html, /<h4>Matches the funder’s published rules<\/h4>/);
  assert.match(html, /<p>The funder decides eligibility\.<\/p>/);
  assert.match(html, /<blockquote class="funder-quote">Eligible — &quot;nonprofits&quot; &lt;a href=&quot;https:\/\/evil\.example&quot;&gt;click&lt;\/a&gt; &amp; &lt;script&gt;alert\(1\)&lt;\/script&gt;<\/blockquote>/);
  assert.match(html, /Funder’s rules checked Dec 1, 2026/);
  assert.doesNotMatch(html, /<a |<script/);
});

test("rating without a quote or date still shows the standing line", () => {
  const html = dashboard.providerRatingHTML({}, "confirm");
  assert.match(html, /<h4>Check eligibility<\/h4>/);
  assert.match(html, /The funder decides eligibility\./);
  assert.doesNotMatch(html, /blockquote|checked/);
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
