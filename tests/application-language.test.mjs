// The "Language for your application" block on settlement grants. Its wording is site/exhibit_e_language.json.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import * as dashboard from "../site/dashboard.mjs";

const language = JSON.parse(readFileSync(new URL("../site/exhibit_e_language.json", import.meta.url), "utf8"));
const settlement = { channel: "Settlement-county" };
const entities = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" };
const shownText = html => html.replace(/<[^>]*>/g, "").replace(/&(?:amp|lt|gt|quot|#39);/g, entity => entities[entity]);
const passageHTML = (html, id) => html.match(new RegExp(`<p class="passage-text" id="passage-${id}">(.*?)</p>`, "s"))?.[1];

test("the wording shows on state and county settlement grants and on no other channel", () => {
  for (const channel of ["Settlement-state", "Settlement-county"]) {
    assert.match(dashboard.applicationLanguageHTML({ channel }, language), /<h4[^>]*>Language for your application<\/h4>/, channel);
  }
  for (const channel of ["Federal-discretionary", "Fed-state-passthrough", "State-fund", "Workforce", "Foundation", "Settlement", "", undefined]) {
    assert.equal(dashboard.applicationLanguageHTML({ channel }, language), "", String(channel));
  }
});

test("a page that carries no wording shows no block", () => {
  assert.equal(dashboard.applicationLanguageHTML(settlement, undefined), "");
});

test("each passage is shown word for word, under a button that names it and a status the button does not hold", () => {
  const html = dashboard.applicationLanguageHTML(settlement, language);
  for (const { id, label, text } of language.passages) {
    assert.equal(shownText(passageHTML(html, id)), text, id);
    assert.ok(html.includes(`data-copy-passage="passage-${id}">Copy ${label.toLowerCase()}</button>`), id);
  }
  const buttons = html.match(/<button type="button" class="button" data-copy-passage="[^"]+">[^<]+<\/button>\s*<span class="copy-feedback" role="status"><\/span>/g);
  assert.equal(buttons.length, language.passages.length);
});

test("the evidence keeps its paragraphs apart, on the page and in what is copied", () => {
  const paragraphs = language.passages.find(passage => passage.id === "evidence").text.split("\n\n");
  const html = passageHTML(dashboard.applicationLanguageHTML(settlement, language), "evidence");
  assert.deepEqual(html.split("\n\n").map(shownText), paragraphs);
  // A browser shows a line break in the text as a space unless the style says otherwise.
  const css = readFileSync(new URL("../site/providers.css", import.meta.url), "utf8");
  assert.match(css, /\.passage-text \{[^}]*white-space: pre-line;/);
});

test("the applicant's blanks stay in the text and are marked", () => {
  const narrative = passageHTML(dashboard.applicationLanguageHTML(settlement, language), "narrative");
  assert.deepEqual(narrative.match(/<mark[^>]*>[^<]*<\/mark>/g).map(shownText), ["[N]", "[ORGANIZATION]"]);
});

test("the guidance is shown, with the points on state lists first", () => {
  const html = dashboard.applicationLanguageHTML(settlement, language);
  const guidance = html.match(/<li>.*?<\/li>/gs).map(shownText);
  assert.deepEqual(guidance, language.guidance);
  assert.match(guidance[0], /Some states changed Exhibit E/);
  assert.match(guidance[1], /list your state adopted/);
});

test("markup in the wording is shown, not run", () => {
  const html = dashboard.applicationLanguageHTML(settlement, {
    heading: "<b>H</b>", intro: "<i>I</i>", guidance: ["<script>n</script>"],
    passages: [{ id: "a", label: "<u>L</u>", hint: "<s>h</s>", text: '<img src=x onerror="alert(1)"> [N]' }],
  });
  assert.doesNotMatch(html, /<(?:b|i|script|u|s|img)\b/);
  assert.equal(shownText(passageHTML(html, "a")), '<img src=x onerror="alert(1)"> [N]');
});

test("copying takes the passage as shown", async () => {
  const written = [];
  const message = await dashboard.copyPassage({ textContent: "Train [N] clinicians" },
    { writeText: async value => { written.push(value); } }, { selectAllChildren: () => assert.fail("nothing to select") });
  assert.deepEqual(written, ["Train [N] clinicians"]);
  assert.equal(message, "Copied");
});

test("when the browser refuses to copy, the passage is left selected and the visitor is told", async () => {
  const refusals = [undefined, { writeText: async () => { throw new Error("blocked"); } }];
  for (const clipboard of refusals) {
    const passage = { textContent: "Train [N] clinicians" }, selected = [];
    const message = await dashboard.copyPassage(passage, clipboard, { selectAllChildren: node => selected.push(node) });
    assert.deepEqual(selected, [passage]);
    assert.match(message, /blocked copying\. The text is selected/);
  }
});

test("the page builds the block and copies from it through the tested functions", () => {
  const source = readFileSync(new URL("../site/dashboard.mjs", import.meta.url), "utf8");
  assert.match(source, /\$\{applicationLanguageHTML\(row, language\)\}/);
  assert.match(source, /await copyPassage\(/);
  // On a phone the message can wrap to a line below the visible area, where a refusal would go unseen.
  assert.match(source, /feedback\.scrollIntoView\(\{ block: "nearest" \}\)/);
});
