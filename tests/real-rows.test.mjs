// The finder's titles, checked on the real rows of data/grants.json rather than on examples.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import * as dashboard from "../site/dashboard.mjs";
import { isProviderGrant } from "../site/grant-matching.mjs";

const rows = JSON.parse(readFileSync(new URL("../data/grants.json", import.meta.url), "utf8")).rows;
const providerRows = rows.filter(isProviderGrant);

// Working notes the team writes into a grant's name. A grant whose own published name holds one of these words
// is named in publishedWithRefusedWord, with the reason; today there is none.
const refused = [/unverified/i, /TBD/i, /next cycle/i, /next round/i, /\bwatch\b/i, /\(next\b/,
  /not yet (?:announced|scheduled)/i, /\(planned\)/, /\bnext (?:[\w-]+ ){1,3}(?:cycle|round)\b/];
const publishedWithRefusedWord = [];

function balanced(title) {
  const open = [];
  for (const char of title) {
    if (char === "(" || char === "[") open.push(char);
    else if (char === ")" || char === "]") {
      if (open.pop() !== (char === ")" ? "(" : "[")) return false;
    }
  }
  return open.length === 0;
}

function faults(title, id) {
  if (typeof title !== "string" || !title.trim()) return ["is empty"];
  return [
    !balanced(title) && "has unbalanced brackets",
    /[,(\-–—:;]\s*$/.test(title) && "is cut off",
    ...refused.map(word => !publishedWithRefusedWord.includes(id) && word.test(title) && `holds the working note ${word}`),
  ].filter(Boolean);
}

function titleFaults(titleOf) {
  return providerRows.flatMap(row => {
    const title = titleOf(row);
    return faults(title, row.grant_id).map(fault => `${row.grant_id}: "${title}" ${fault}`);
  });
}

test("the real data has provider rows to check", () => {
  assert.ok(providerRows.length > 100, `${providerRows.length} provider rows`);
});

test("no real grant's short title is empty, cut off, or carries a working note", () => {
  assert.deepEqual(titleFaults(dashboard.providerGrantTitle), []);
});

test("no real grant's full title is empty, cut off, or carries a working note", () => {
  assert.deepEqual(titleFaults(row => dashboard.providerGrantDetails(row).fullTitle), []);
});

test("the hand-written title maps name only grants the finder can list", () => {
  const providerIds = new Set(providerRows.map(row => row.grant_id));
  const paths = new Map(rows.map(row => [row.grant_id, row.path]));
  for (const map of ["providerTitles", "providerFullTitles"]) {
    const titles = dashboard[map];
    assert.ok(titles !== null && typeof titles === "object" && Object.getPrototypeOf(titles) === Object.prototype,
      `${map} is not an exported plain object`);
    const strangers = Object.keys(titles)
      .filter(id => !providerIds.has(id))
      .map(id => `${id}: ${paths.has(id) ? "route " + paths.get(id) : "not in data/grants.json"}`);
    assert.deepEqual(strangers, [], map);
  }
  // Only providerTitles must hold an entry: providerFullTitles is empty once its last grant leaves the data.
  assert.ok(Object.keys(dashboard.providerTitles).length > 0, "providerTitles is empty");
});
