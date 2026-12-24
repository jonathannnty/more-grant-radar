// The internal Radar's cards. That page has no module to import, so the function is read out of its template.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const template = readFileSync(new URL("../site/template.html", import.meta.url), "utf8").replaceAll("\r\n", "\n");
const source = template.match(/^  function searchedText\(card\) \{\n[\s\S]*?^  \}$/m)?.[0];

const card = (details, draft = "") => ({
  dataset: { text: "example-grant example county" },
  textContent: details + draft,
  querySelector: selector => (selector === ".draft" && draft ? { textContent: draft } : null),
});

test("the search box does not read the draft paragraph, which has the same evidence on every grant", () => {
  assert.ok(source, "searchedText is in the template");
  const searchedText = new Function(`${source}\nreturn searchedText;`)();
  const draft = "Draft opener In a randomized trial of 154 people receiving methadone";
  assert.ok(!searchedText(card("Eligibility Counties only ", draft)).includes("methadone"));
  assert.ok(searchedText(card("Eligibility Methadone clinics only ", draft)).includes("methadone"));
  assert.ok(searchedText(card("Eligibility Counties only")).includes("counties only"), "a card without a draft");
  assert.ok(searchedText(card("Eligibility Counties only")).includes("example-grant"), "the grant's own words");
  assert.match(template, /const okQ = !q \|\| searchedText\(c\)\.includes\(q\);/);
  // The box it skips is the one the page puts the paragraph in.
  assert.match(template, /<div class="draft"[^>]*><h4>[^<]*<\/h4><p>' \+ esc\(r\.fit_draft\) \+ '<\/p><\/div>/);
});

test("the draft paragraph's heading says to keep a result's limits with it", () => {
  assert.match(template, /<h4>Draft opener — edit before use, but keep each result with its limits and the sentences on Dr\. Garland<\/h4>/);
});
