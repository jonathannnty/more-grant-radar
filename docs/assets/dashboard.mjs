import { evaluateOpportunity, hasItems, isProviderGrant } from "./grant-matching.mjs";

const stateCodes = "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(" ");
const organizations = {
  nonprofit: "Nonprofit",
  "for-profit": "For-profit organization",
  government: "Government agency",
  tribal: "Tribal government or organization",
  "higher-education": "College or university",
};
const timings = {
  open: "Open",
  announced: "Announced",
  watch: "Watch",
  closed: "Closed or prerequisite passed",
  confirm: "Confirm timing",
};
const timingOptions = ["open", "soon", "confirm", "future", "closed"];
const fits = { strong: "Strong match", confirm: "Check eligibility", outside: "Outside selected criteria" };
// The rating covers the rules the checks recorded. They can miss one, so the page never says it knows them all.
export const fitLabels = { team: fits, providers: { ...fits, strong: "Meets the rules we found" } };
export const kitRequestBase = "https://moretherapy.com/contact";
const timeRank = { open: 0, confirm: 1, announced: 2, watch: 3, closed: 4 };
const dateFormat = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeZone: "UTC" });
const shortDateFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

export const providerTitles = {
  "ct-dmhas-recovery-centers-2027": "Recovery Community Centers",
  "sd-dss-rfp21517-justice-impacted-fy27": "Treatment and Recovery for Justice-Impacted Individuals",
  "sd-dss-rfp21518-treatment-recovery-continuum-fy27": "Treatment and Recovery Continuum of Care",
  "wi-dhs-reentry-navigation-tac-fy27": "Reentry Navigation and Training Assistance Center",
  "nccih-mind-body-ewb-par-25-449": "Mind and Body Interventions for Emotional Well-Being",
  "nih-heal-impowr-rm1": "Research Centers for Chronic Pain and Opioid Use Disorder",
  "nih-heal-impowr-beacon": "IMPOWR BEACON Coordination Center",
  "nida-sud-interventions-par-25-446": "Preventing and Treating Substance Use Disorders and Overdose",
  "tx-oafc-core-2026f": "Texas CORE Grants",
  "va-oaa-fy28": "Virginia Opioid Abatement Grants for Local Governments",
  "allegheny-osf-2026": "Allegheny County Opioid Settlement Grants",
  "ca-hcai-wet-obj1": "California Behavioral Health Workforce Training",
  "hrsa-rcorp-csd-fy27": "Rural Opioid Response: Behavioral Health Network Advancement",
  "hrsa-rcorp-overdose-response-fy27": "Rural Opioid Response: Overdose Response",
  "hrsa-rcorp-cabh-fy27": "Rural Opioid Response: Child, Adolescent, and Family Behavioral Health",
  "nida-pilot-feasibility-r34-par-28-093": "Pilot Studies for Substance Use and HIV Prevention Trials",
  "al-admh-rfp-2027-09-adolescent-tx": "Region 4 Adolescent Early Intervention and Outpatient Treatment",
  "la-ebr-baton-rouge-opioid-abatement-nofa-watch": "Baton Rouge and East Baton Rouge Opioid Abatement",
  "ok-oag-opioid-abatement-government-2027": "Oklahoma Opioid Abatement Grants for Local Government",
  // Hand-written: the name is mostly the team's note ("next … grant cycle (after …)"), with no clean title to cut down to.
  "wv-wvff-opioid-settlement-next-cycle-watch": "West Virginia First Foundation opioid settlement grants",
};

// Hand-written full titles, for names the rules below cannot clean (providerGrantDetails reads it).
export const providerFullTitles = {
  // Hand-written: the name is mostly the team's note ("next … grant cycle (after …)"), with no clean title to cut down to.
  "wv-wvff-opioid-settlement-next-cycle-watch": "West Virginia First Foundation opioid settlement grants",
};

const mechanismCode = /\b[RUKPTF]\d{2}(?:\/[RUKPTF]\d{2})*\b/g;
const noticeCode = /\b(?:RFA-[A-Z]{2,6}-\d{2}-\d{3}|(?:PAR|PA|SM|TI|SP|HRSA)-\d{2}-\d{3}|RFP[ -]\d{4}-\d{2}|RFP DMHAS-OSU-RECOVERY CENTERS-\d{4})\b/g;

// What a grant's name says after its title. `tail` starts a trailing part (" – Cycle 4", ", next cycle (2026-2027)");
// `bracket` opens a trailing bracket that goes whole ("(rolling, quarterly awards)"). A trailing part never starts
// inside a bracket: cutting "(Year 5, next cycle)" at "next cycle" left "(Year 5," as the title.
// `noteBracket` is a whole trailing bracket's text, matched case-sensitively ("(next RFP)", "(planned)").
function trailingCut(tail, bracket, noteBracket) {
  const part = new RegExp(String.raw`(?:,\s*|\s+(?:[—–-]\s+)?)(?:${tail})(?:[^()]|\([^()]*\))*$`, "i");
  const whole = new RegExp(String.raw`\s*\((?:${bracket})[^()]*\)\s*$`, "i");
  const note = new RegExp(String.raw`\s*\((?:${noteBracket})\)\s*$`);
  return name => name.replace(part, "").replace(whole, "").replace(note, "");
}

// One trailing part can hide another ("(FY27) (next RFP)", "(next RFP) – watch"), so a title's cuts run again
// until the name stops changing. Every cut only takes text away, so this ends.
function untilSettled(cut) {
  return function settle(name) {
    const cutName = cut(name);
    return cutName === name ? name : settle(cutName);
  };
}

// The team's working notes in a grant's name: neither title shows them.
const nextRound = String.raw`next (?:[\w-]+ )?(?:cycle|round)\b`;
const workingNote = `${nextRound}|not yet (?:announced|scheduled)|unverified`;
// A trailing bracket that opens with a lowercase "next " ("(next RFA)", "(next annual distribution)") or is
// "(planned)". Case-sensitive: a capital "(Next Generation …)" or "(Planned …)" is the funder's own words.
const noteBracket = String.raw`next [^()]*|planned`;
const cutWorkingNotes = trailingCut(nextRound, workingNote, noteBracket);
const noteLaterInBracket = new RegExp(String.raw`[,;]\s*(?:${workingNote})[^()]*\)\s*$`, "i");
const watchPart = /\s+[—–-]\s+(?:(?!\s[—–-]\s).)*\bwatch\s*$/i;
// The short title also leaves one round's number, its year and "rolling" to the full title.
const cutRoundDetails = trailingCut(String.raw`${nextRound}|cycle\s+\d|FY\d{2,4}\b|\d{4}\s+launch\b`,
  String.raw`rolling|${workingNote}|FY\d{2,4}`, noteBracket);

const withoutWorkingNotes = untilSettled(name => cutWorkingNotes(name).replace(noteLaterInBracket, ")").replace(watchPart, ""));
// The short title's own cuts settle together with the working-note cuts: "(FY28 cycle, not yet announced) – watch"
// shows its round's year only once the watch and the note have gone.
const withoutRoundDetails = untilSettled(name => withoutWorkingNotes(
  cutRoundDetails(name).replace(/\s+Funding (?:Opportunity|Application)\s*$/i, "")));

function providerFullTitle(name) {
  return withoutWorkingNotes(name).replace(/\s*\(([^()]*)\)/g, (group, content) => {
    if (!content.match(noticeCode) && !content.match(mechanismCode)) return group;
    const descriptor = content.replace(noticeCode, "").replace(mechanismCode, "")
      .replace(/\b(?:clinical trial(?: optional|required| not allowed)?|forecast)\b/gi, "").replace(/^[\s,;]+|[\s,;]+$/g, "");
    return descriptor ? ` (${descriptor})` : "";
  }).replace(noticeCode, "").replace(mechanismCode, "").replace(/\s{2,}/g, " ").trim()
    .replace(/\s*—\s*/g, ": ");
}

export function providerGrantDetails({ grant_id: id, name, program = "" }) {
  return {
    fullTitle: Object.hasOwn(providerFullTitles, id) ? providerFullTitles[id] : providerFullTitle(name),
    mechanism: (name.match(mechanismCode) || program?.match(mechanismCode))?.[0] || program,
    notice: (name.match(noticeCode) || program?.match(noticeCode))?.[0] || "",
  };
}

export function providerGrantTitle(grant) {
  const { grant_id: id, name } = grant;
  if (Object.hasOwn(providerTitles, id)) return providerTitles[id];
  return providerFullTitle(withoutRoundDetails(name));
}

function providerIcon(name) {
  return `<svg class="octicon" aria-hidden="true" focusable="false"><use href="../assets/provider-icons.svg#${name}"></use></svg>`;
}

function dashboardFilters(values) {
  const state = String(values.state || "").toUpperCase();
  return {
    state: stateCodes.includes(state) ? state : "",
    organizationType: Object.hasOwn(organizations, values.organizationType) ? values.organizationType : "",
    serviceArea: stateCodes.includes(state) && new RegExp("^" + state + ":[a-z0-9-]+$").test(values.serviceArea || "") ? values.serviceArea : "",
    grantId: /^[a-z0-9][a-z0-9-]*$/i.test(values.grantId || "") ? values.grantId : "",
  };
}

export function readDashboardURL(url) {
  const query = url.searchParams;
  return dashboardFilters({
    state: query.get("state"), organizationType: query.get("org"),
    serviceArea: query.get("area"), grantId: query.get("grant"),
  });
}

export function writeDashboardURL(url, filters) {
  const result = new URL(url);
  const clean = dashboardFilters(filters);
  for (const [name, key] of Object.entries({ state: "state", org: "organizationType", area: "serviceArea", grant: "grantId" })) {
    clean[key] ? result.searchParams.set(name, clean[key]) : result.searchParams.delete(name);
  }
  return result;
}

const escape = value => String(value ?? "").replace(/[&<>"']/g,
  char => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);

function httpURL(value) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" || url.protocol === "http:") return url.href;
  } catch { /* A plain-text portal name has no URL. */ }
  return "";
}

function stateName(state) {
  return state === "US" ? "Nationwide" : stateLabels[stateCodes.indexOf(state)] || state || "Service area varies";
}

const stateLabels = [
  "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut",
  "Delaware", "District of Columbia", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois",
  "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts",
  "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada",
  "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota",
  "Ohio", "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island", "South Carolina",
  "South Dakota", "Tennessee", "Texas", "Utah", "Vermont", "Virginia", "Washington",
  "West Virginia", "Wisconsin", "Wyoming",
];

function dateLabel(date, formatter = dateFormat) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date || "")) return "";
  const parsed = new Date(date + "T00:00:00Z");
  return Number.isNaN(parsed.getTime()) ? "" : formatter.format(parsed);
}

export function kitRequestText({ grantId, grantName, state = "", organizationType = "" }) {
  const clean = dashboardFilters({ state, organizationType });
  return [
    `Grant kit request: ${grantName} (${grantId})`,
    clean.state && `State: ${stateName(clean.state)}`,
    clean.organizationType && `Organization type: ${organizations[clean.organizationType]}`,
  ].filter(Boolean).join(". ") + ".";
}

export function kitRequestURL(request, base = kitRequestBase) {
  const clean = dashboardFilters(request);
  const url = new URL(base);
  const fields = {
    message: kitRequestText(request), grant_id: request.grantId, grant_name: request.grantName,
    grant_state: clean.state, grant_org_type: clean.organizationType,
  };
  for (const [name, value] of Object.entries(fields)) if (value) url.searchParams.set(name, value);
  // The contact form was checked with %20 spaces; URLSearchParams writes "+".
  url.search = url.search.replace(/\+/g, "%20");
  return url;
}

export function fitSentence(row, audience) {
  return (audience === "providers" ? row.provider_summary : row.heart) || "";
}

export function missingGrantNotice(grantId, closed = [], titleOf = grant => grant.name) {
  if (!grantId) {
    return { title: "Select an opportunity", body: "Review eligibility, deadlines, and the funder’s application requirements." };
  }
  const grant = closed.find(item => item.grant_id === grantId);
  if (!grant) {
    return { title: "This grant is no longer listed", body: "It may have closed or been withdrawn. Choose another grant from the list." };
  }
  const date = dateLabel(grant.deadline);
  return {
    title: "This grant has closed",
    body: `${titleOf(grant)} ${date ? "closed on " + date : "is no longer accepting applications"}. Choose another grant from the list.`,
  };
}

// The team page keeps its pre-finder notice; only the finder explains a missing or closed grant.
export function emptyDetailNotice(grantId, audience, closed = [], titleOf) {
  const providers = audience === "providers";
  return { ...missingGrantNotice(providers ? grantId : "", closed, titleOf), focusable: Boolean(providers && grantId) };
}

export function audienceRows(rows, audience) {
  return audience === "providers" ? rows.filter(isProviderGrant) : rows;
}

const factHTML = (label, value, text = escape) => value ? `<div><dt>${label}</dt><dd>${text(value)}</dd></div>` : "";

// The team page lists these under "Application requirements". They were written as the team's working notes,
// so the finder's rows do not carry them (FINDER_HELD_BACK in scripts/public_grants.py) and the finder shows none.
export const requirementLabels = {
  eligibility: "Eligible applicants", portal: "Submission method", accounts_needed: "Registration",
  match_required: "Matching funds", attachments: "Required attachments", scoring_map: "Scoring criteria",
};

export function applicationRequirementsHTML(row, providers) {
  const facts = providers ? "" : Object.entries(requirementLabels).map(([key, label]) => factHTML(label, row[key])).join("");
  return facts ? `<details><summary>Application requirements</summary><dl class="detail-facts">${facts}</dl></details>` : "";
}

// Exhibit E wording to paste into an application, on settlement grants only. It is shown word for word from
// site/exhibit_e_language.json; [N] and [ORGANIZATION] stay in it, marked, for the applicant to fill in.
export function applicationLanguageHTML(row, language) {
  if (!language || !["Settlement-state", "Settlement-county"].includes(row.channel)) return "";
  const withBlanks = value => escape(value).replace(/\[[A-Z]+\]/g, "<mark>$&</mark>");
  return `<section class="application-language" aria-labelledby="application-language-title">
    <h4 id="application-language-title">${escape(language.heading)}</h4>
    <p>${escape(language.intro)}</p>
    <ul>${language.guidance.map(item => `<li>${withBlanks(item)}</li>`).join("")}</ul>
    ${language.passages.map(({ id, label, hint, text }) => `<div class="passage">
      <h5>${escape(label)}</h5>
      <p class="passage-hint">${escape(hint)}</p>
      <p class="passage-text" id="passage-${escape(id)}">${withBlanks(text)}</p>
      <div class="passage-actions"><button type="button" class="button" data-copy-passage="passage-${escape(id)}">Copy ${escape(label.toLowerCase())}</button>
        <span class="copy-feedback" role="status"></span></div>
    </div>`).join("")}
  </section>`;
}

// Copies a passage as shown and returns the message for the visitor. A browser can refuse, for example when
// another site frames this page; the passage is then left selected for the visitor to copy.
export async function copyPassage(passage, clipboard, selection) {
  try {
    await clipboard.writeText(passage.textContent);
    return "Copied";
  } catch {
    selection.selectAllChildren(passage);
    return "Your browser blocked copying. The text is selected, so you can copy it yourself.";
  }
}

// The finder's rows carry the portal's address alone (portal_url); the team page reads it out of the portal text.
export function portalLink(row, providers) {
  if (providers) return httpURL(row.portal_url);
  return httpURL(row.portal) || httpURL(row.portal?.match(/https?:\/\/[^\s),;]+/)?.[0]);
}

export function detailActionsHTML({ notice, portal, primaryLink, providers }) {
  const actions = [
    notice && (!providers || notice !== primaryLink) ? `<a class="button${providers ? "" : " primary"}" href="${escape(notice)}">Funder’s notice</a>` : "",
    portal && portal !== notice && (!providers || portal !== primaryLink) ? `<a class="button" href="${escape(portal)}">Application portal</a>` : "",
    providers ? "" : '<button type="button" class="button" data-copy-link>Copy grant link</button>',
  ].filter(Boolean).join("\n        ");
  return actions ? `<div class="detail-actions">${actions}</div>` : "";
}

// A closed grant's header shows no rating, so its body shows none either.
export function providerRatingHTML(row, fit, timing) {
  if (timing === "closed") return "";
  const quote = String(row.applicant_types_quote ?? "").trim();
  const checked = dateLabel(row.details_checked_on);
  const someRules = quote || hasItems(row.requirements) || hasItems(row.milestones);
  return `<div class="rating"><h4>${escape(fitLabels.providers[fit] ?? "")}</h4>
      <p>${someRules ? "The funder’s notice may have other rules." : "Read the funder’s notice for its rules."} The funder decides eligibility.</p>
      ${quote ? `<blockquote class="funder-quote">${escape(quote)}</blockquote>` : ""}
      ${checked ? `<p class="verification">Who can apply: checked ${escape(checked)}</p>` : ""}</div>`;
}

// The lines under "What to confirm". On the finder each rule has its tick box right below, so it is not listed twice.
export function reasonsToShow(row, reasons, providers) {
  const boxes = providers ? (row.requirements || []).map(item => item.label) : [];
  const all = [...new Set(reasons)], shown = all.filter(reason => !boxes.includes(reason));
  return shown.length < all.length ? [...shown, "Check off the requirements below."] : shown;
}

// How far the narrow-screen header scrolls before it sticks: the back link, title and funder line above its badge row.
export function stickOffset(headTop, rowTop) {
  return rowTop === null ? 0 : Math.max(0, Math.round(rowTop - headTop));
}

// Chrome can leave a focused back link above the screen once the header has stuck; the page then scrolls to the header's start.
export function revealsHeadStart(narrow, targetTop) {
  return narrow && targetTop < 0;
}

function actionLabel(action) {
  if (!action) return "";
  const date = dateLabel(action.date);
  if (action.time_label) return [date, action.time_label].filter(Boolean).join(" · ");
  const stamp = action.due_at;
  if (!stamp) return date;
  const match = stamp.match(/T(\d{2}):(\d{2})(?::\d{2})?(Z|[+-]\d{2}:\d{2})$/);
  if (!match) return date;
  const [, hours, minutes, offset] = match;
  const hour = Number(hours);
  return [date || dateLabel(stamp.slice(0, 10)), `${hour % 12 || 12}:${minutes} ${hour < 12 ? "a.m." : "p.m."} ${offset === "Z" ? "UTC" : "UTC" + offset}`]
    .filter(Boolean).join(" · ");
}

function badge(state, labels = timings) {
  return `<span class="badge" data-state="${state}">${labels[state]}</span>`;
}

function isSoon(item, now) {
  if (item.timing === "closed" || item.timing === "watch" || item.timing === "announced") return false;
  const date = item.nextAction?.date;
  if (!date) return false;
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  const cutoff = Date.parse(date + "T00:00:00Z");
  return cutoff >= today && cutoff - today <= 30 * 86400000;
}

function hasTiming(item, filter, now) {
  if (!filter) return item.timing !== "closed";
  if (filter === "soon") return isSoon(item, now);
  if (filter === "future") return ["announced", "watch"].includes(item.timing);
  return item.timing === filter;
}

function areaName(area) {
  return area.split(":")[1].split("-").map(part => part[0].toUpperCase() + part.slice(1)).join(" ");
}

function initDashboard() {
  const get = id => document.getElementById(id);
  const { audience, rows: allRows, asOf, closed = [], language } = JSON.parse(get("grants").textContent);
  const providers = audience === "providers";
  const rows = audienceRows(allRows, audience);
  const fitLabel = fitLabels[providers ? "providers" : "team"];
  const grantTitle = providers ? providerGrantTitle : row => row.name;
  const text = providers ? value => escape(String(value ?? "").replace(/\s*—\s*/g, ", ")) : escape;
  const fact = (label, value) => factHTML(label, value, text);
  const section = (label, value) => value ? `<div><h4>${label}</h4><p>${text(value)}</p></div>` : "";
  const form = get("filters");
  const list = get("grant-list");
  const detail = get("grant-details");
  const headerSize = providers ? new ResizeObserver(([entry]) => {
    const head = entry.target;
    const row = head.querySelector(".detail-top");
    detail.style.setProperty("--detail-header-height", `${head.offsetHeight}px`);
    detail.style.setProperty("--detail-stick-offset",
      `${stickOffset(head.getBoundingClientRect().top, row ? row.getBoundingClientRect().top : null)}px`);
  }) : null;
  const completed = new Map();
  const confirmed = new Map();
  let filters = readDashboardURL(new URL(location.href));
  let announcement;
  let renderedGrantId;
  const splitView = matchMedia("(min-width: 54.1rem)");

  const option = (label, value) => new Option(label, value);
  const setOptions = (id, options) => get(id).append(...options.map(([label, value]) => option(label, value)));
  setOptions("state", stateCodes.map((code, index) => [stateLabels[index], code]));
  setOptions("organization", Object.entries(organizations).map(([key, label]) => [label, key]));
  get("intro-description").textContent = providers
    ? "Find funding for MORE clinician training based on where your organization serves and who can apply."
    : "Find grants More Therapy LLC can pursue directly and see what needs to happen before the deadline.";
  get("updated").textContent = `Radar updated ${dateLabel(asOf)}`;
  document.querySelector(`[data-nav="${audience}"]`)?.setAttribute("aria-current", "page");

  function syncArea() {
    const available = [...new Set(rows.flatMap(row => row.service_areas || []))]
      .filter(area => area.startsWith(filters.state + ":")).sort();
    get("area-field").hidden = !available.length;
    get("area").replaceChildren(option("Choose an area", ""), ...available.map(area => option(areaName(area), area)));
    if (!available.includes(filters.serviceArea)) filters.serviceArea = "";
    get("area").value = filters.serviceArea;
  }

  function applyURL() {
    const url = new URL(location.href);
    filters = readDashboardURL(url);
    get("state").value = filters.state;
    get("organization").value = filters.organizationType;
    get("search").value = url.searchParams.get("q") || "";
    const timing = url.searchParams.get("when");
    get("timing").value = timingOptions.includes(timing) ? timing : "";
    syncArea();
  }

  function currentURL(grantId = filters.grantId) {
    const url = writeDashboardURL(new URL(location.href), { ...filters, grantId });
    for (const [name, field] of [["q", "search"], ["when", "timing"]]) {
      const value = get(field).value.trim();
      value ? url.searchParams.set(name, value) : url.searchParams.delete(name);
    }
    return url;
  }

  function renderDetail(item) {
    headerSize?.disconnect();
    if (!item) {
      renderedGrantId = undefined;
      const missing = emptyDetailNotice(filters.grantId, audience, closed, grantTitle);
      detail.innerHTML = `<div class="empty"><h3${missing.focusable ? ' tabindex="-1" id="detail-title"' : ""}>${text(missing.title)}</h3><p>${text(missing.body)}</p></div>`;
      return;
    }
    const { row, fit, timing, nextAction, finalDeadline } = item;
    const reasons = reasonsToShow(row, item.reasons, providers);
    const title = grantTitle(row);
    const funder = `${text(row.funder)} · ${text(row.service_area_label || stateName(row.state))}`;
    const notice = httpURL(row.nofo_url) || httpURL(row.source_url);
    const portal = portalLink(row, providers);
    const kitRequest = { grantId: row.grant_id, grantName: title, state: filters.state, organizationType: filters.organizationType };
    const deadline = actionLabel(finalDeadline);
    const stepDate = actionLabel(nextAction);
    const badges = `${badge(timing)}${((providers ? timing !== "closed" : timing === "open") || fit === "outside") ? badge(fit, fitLabel) : ""}`;
    const headerTitle = `<h3 tabindex="-1" id="detail-title">${text(title)}</h3><p class="grant-funder">${funder}</p>`;
    const checkGroup = (legend, items, type, values) => items.length
      ? `<fieldset><legend>${legend}</legend>${items.map(entry => `<label class="check-label">
          <input type="checkbox" data-check="${escape(entry.id)}" data-type="${type}" ${values.includes(entry.id) ? "checked" : ""}>
          <span>${text(entry.label)}${type === "step" && actionLabel(entry) ? " · " + text(actionLabel(entry)) : ""}</span></label>`).join("")}</fieldset>`
      : "";
    const checks = checkGroup("I have completed these prerequisites", (row.milestones || []).filter(entry => entry.required), "step", completed.get(row.grant_id) || [])
      + checkGroup("My organization meets these requirements, or they don’t apply to it", row.requirements || [], "requirement", confirmed.get(row.grant_id) || []);

    const prerequisite = Boolean(nextAction?.required);
    const stepSource = httpURL(nextAction?.source_url);
    const applicationLink = portal || notice;
    const canApply = timing === "open" || timing === "confirm";
    const primaryLink = canApply && prerequisite ? stepSource || notice || applicationLink : canApply ? applicationLink : notice || applicationLink;
    const primaryLabel = canApply && prerequisite ? nextAction.label : canApply ? "View application" : "View funder’s notice";
    const timingLabel = timing === "announced" ? "Opens" : timing === "closed" ? "Was due" : prerequisite ? "Due" : "Deadline";
    const providerHeader = providers ? `
      ${headerTitle}
      <div class="detail-top">${badges}</div>
      ${stepDate ? `<p class="detail-deadline">${timingLabel} · <time datetime="${escape(nextAction.due_at || nextAction.date)}">${text(stepDate)}</time></p>` : ""}
      <div class="header-actions">
        <a class="button primary" href="${escape(kitRequestURL(kitRequest).href)}">Request the grant kit</a>
        ${primaryLink ? `<a class="button" href="${escape(primaryLink)}">${text(primaryLabel)}</a>` : ""}
        <button type="button" class="button copy-grant" data-copy-link aria-label="Copy grant link" title="Copy grant link">${providerIcon("link")}</button>
        <span class="copy-feedback" role="status"></span>
      </div>` : `<div class="detail-top">${badges}</div>${headerTitle}`;
    const { fullTitle, mechanism, notice: noticeCode } = providers ? providerGrantDetails(row) : {};
    const fullTitleBlock = providers ? `<div class="official-title">
      <h4>Full grant title</h4><p>${text(fullTitle)}</p>
      <dl class="grant-identifiers">
        ${fact("Funder", row.funder)}${fact("Funding mechanism", mechanism)}${fact("Notice number", noticeCode)}
      </dl></div>` : "";
    const fundingFacts = [
      !providers || nextAction?.id !== "final" ? fact("Final deadline", deadline) : "",
      fact("Award or accessible funding", typeof row.accessible_usd === "number" ? currency.format(row.accessible_usd) : ""),
      fact("Total funding pool", typeof row.pool_usd === "number" ? currency.format(row.pool_usd) : ""),
    ].join("");

    detail.innerHTML = `<div class="detail-head">
      <button type="button" class="text-button back-results" data-back-results>${providers ? providerIcon("arrow-left") : "←"} Back to results</button>
      ${providerHeader}
    </div>
    <div class="detail-body">
      ${!providers && nextAction ? `<div class="next-step"><h4>${timing === "closed" ? "Last required action" : "Next required action"}</h4>
        <p>${escape(nextAction.label || "Confirm with the funder")}</p><p>${escape(stepDate)}</p>
        ${stepSource ? `<a href="${escape(stepSource)}">View requirement</a>` : ""}</div>` : ""}
      ${providers ? providerRatingHTML(row, fit, timing) : ""}
      ${fundingFacts ? `<dl class="detail-facts">${fundingFacts}</dl>` : ""}
      ${fullTitleBlock}
      ${section("How MORE fits", fitSentence(row, audience))}
      ${reasons.length ? `<div><h4>What to confirm</h4><ul>${reasons.map(reason => "<li>" + text(reason) + "</li>").join("")}</ul></div>` : ""}
      ${checks}
      ${applicationRequirementsHTML(row, providers)}
      ${applicationLanguageHTML(row, language)}
      ${!providers ? section("Registration lead time", row.reg_alert) : ""}
      ${providers ? `<p class="kit-reference">When you request the kit, mention <strong>${text(title)}</strong> (grant ID <code>${escape(row.grant_id)}</code>).
        <button type="button" class="text-button" data-copy-text="${escape(kitRequestText(kitRequest))}">Copy grant details</button>
        <span class="copy-feedback" role="status"></span></p>` : ""}
      ${detailActionsHTML({ notice, portal, primaryLink, providers })}
      ${row.last_verified ? `<p class="verification">Source checked ${escape(dateLabel(row.last_verified))}</p>` : ""}
    </div>`;
    if (providers && renderedGrantId !== row.grant_id) {
      detail.scrollTop = 0;
      renderedGrantId = row.grant_id;
    }
    headerSize?.observe(detail.querySelector(".detail-head"));
  }

  function render() {
    const now = new Date();
    const query = get("search").value.trim().toLowerCase();
    const view = get("timing").value;
    const evaluated = rows.map(row => ({
      row, ...evaluateOpportunity(row, {
        ...filters, serviceAreas: filters.serviceArea ? [filters.serviceArea] : [], audience, now,
        completedMilestones: completed.get(row.grant_id), confirmedRequirements: confirmed.get(row.grant_id),
      }),
    }));
    const candidates = evaluated.filter(item => item.fit !== "outside")
      .filter(({ row }) => !query || [row.name, grantTitle(row), row.funder, row.category, fitSentence(row, audience), row.state, row.service_area_label]
        .filter(Boolean).join(" ").toLowerCase().includes(query));
    const visible = candidates.filter(item => hasTiming(item, view, now));
    visible.sort((a, b) => (a.fit !== "strong") - (b.fit !== "strong") || timeRank[a.timing] - timeRank[b.timing]
      || (a.nextAction?.date || "9999").localeCompare(b.nextAction?.date || "9999") || a.row.name.localeCompare(b.row.name));

    const chosen = filters.grantId
      ? evaluated.find(item => item.row.grant_id === filters.grantId && (providers || item.fit !== "outside"))
      : (splitView.matches ? visible[0] : null);
    list.innerHTML = visible.map(({ row, timing, fit, nextAction }) => {
      const date = dateLabel(nextAction?.date || nextAction?.due_at?.slice(0, 10), shortDateFormat);
      const due = timing === "announced" ? "Opens" : nextAction?.required ? "Prerequisite due" : "Deadline";
      const funder = providers
        ? `<span>${text(row.funder.replace(/\s+\(with [^()]+\)$/, ""))}</span><span>${text(row.state === "US" ? "Nationwide" : row.state || stateName(row.state))}</span>`
        : `${text(row.funder)} · ${text(row.service_area_label || stateName(row.state))}`;
      const deadline = date ? `<span class="grant-date">${providers ? due : text(nextAction.label)} · ${date}</span>` : "";
      return `<li><a class="grant-link" href="${escape(currentURL(row.grant_id).href)}" data-grant="${escape(row.grant_id)}"
        ${chosen?.row === row ? 'aria-current="true"' : ""}>
        <span><span class="grant-name">${text(grantTitle(row))}</span>
        <span class="grant-funder">${funder}</span>
        <span class="list-meta">${badge(timing)}${fit === "strong" ? badge(fit, fitLabel) : ""}${providers ? "" : deadline}</span>
        ${providers ? deadline : ""}</span>
        ${providers ? "" : '<span class="arrow" aria-hidden="true">›</span>'}</a></li>`;
    }).join("");
    get("empty").hidden = Boolean(visible.length);
    clearTimeout(announcement);
    announcement = setTimeout(() => {
      get("result-count").textContent = `${visible.length} ${visible.length === 1 ? "result" : "results"}`;
    }, 150);
    if (!providers) {
      get("stat-count").textContent = candidates.filter(item => item.timing !== "closed").length;
      get("stat-strong").textContent = candidates.filter(item => item.fit === "strong").length;
      get("stat-soon").textContent = candidates.filter(item => isSoon(item, now)).length;
      get("stat-scope").textContent = "Across the Radar";
      get("stat-fit-note").textContent = "Verified fit and open timing";
    }
    renderDetail(chosen);
  }

  function changeFilters() {
    filters = { ...filters, state: get("state").value, organizationType: get("organization").value, serviceArea: get("area").value };
    syncArea();
    history.replaceState(null, "", currentURL());
    render();
  }

  form.addEventListener("submit", event => event.preventDefault());
  form.addEventListener("change", changeFilters);
  get("search").addEventListener("input", changeFilters);
  get(providers ? "clear-filters" : "reset").addEventListener("click", () => {
    form.reset();
    changeFilters();
    get("search").focus();
  });
  list.addEventListener("click", event => {
    const link = event.target.closest("[data-grant]");
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    filters.grantId = link.dataset.grant;
    history.pushState(null, "", currentURL());
    render();
    if (providers && !splitView.matches) {
      detail.scrollIntoView({ block: "start" });
      get("detail-title")?.focus({ preventScroll: true });
    } else {
      get("detail-title")?.focus();
    }
  });
  detail.addEventListener("change", event => {
    const { check, type } = event.target.dataset;
    if (!check) return;
    const selected = filters.grantId || list.querySelector("[aria-current]")?.dataset.grant;
    if (!selected) return;
    const map = type === "step" ? completed : confirmed;
    const updated = new Set(map.get(selected));
    event.target.checked ? updated.add(check) : updated.delete(check);
    map.set(selected, [...updated]);
    // Retain the selected item if the new answers change its rank.
    filters.grantId = selected;
    history.replaceState(null, "", currentURL());
    render();
    [...detail.querySelectorAll("[data-check]")].find(input => input.dataset.check === check && input.dataset.type === type)?.focus({ preventScroll: true });
  });
  detail.addEventListener("focusin", event => {
    if (!providers || !event.target.closest(".detail-head")) return;
    if (revealsHeadStart(!splitView.matches, event.target.getBoundingClientRect().top)) detail.scrollIntoView({ block: "start" });
  });
  detail.addEventListener("click", async event => {
    if (event.target.closest("[data-back-results]")) {
      (list.querySelector("[aria-current]") || get("search")).focus();
      return;
    }
    const copyButton = event.target.closest("[data-copy-passage], [data-copy-text], [data-copy-link]");
    // Only the latest copy is on the clipboard, so only its message stays.
    if (copyButton) for (const message of detail.querySelectorAll(".copy-feedback")) message.textContent = "";
    if (copyButton?.dataset.copyPassage) {
      const feedback = copyButton.parentElement.querySelector(".copy-feedback");
      feedback.textContent = await copyPassage(get(copyButton.dataset.copyPassage), navigator.clipboard, getSelection());
      feedback.scrollIntoView({ block: "nearest" });
      return;
    }
    const copyText = event.target.closest("[data-copy-text]");
    if (copyText) {
      const feedback = copyText.parentElement.querySelector(".copy-feedback");
      try {
        await navigator.clipboard.writeText(copyText.dataset.copyText);
        feedback.textContent = "Grant details copied";
      } catch {
        feedback.textContent = copyText.dataset.copyText;
      }
      return;
    }
    const button = event.target.closest("[data-copy-link]");
    if (!button) return;
    const selected = filters.grantId || list.querySelector("[aria-current]")?.dataset.grant;
    const url = currentURL(selected).href;
    try {
      await navigator.clipboard.writeText(url);
      const feedback = detail.querySelector(".copy-feedback");
      if (feedback) feedback.textContent = "Link copied";
      else button.textContent = "Copied";
    } catch {
      const field = document.createElement("input");
      field.type = "url";
      field.readOnly = true;
      field.value = url;
      field.setAttribute("aria-label", "Shareable grant URL");
      button.replaceWith(field);
      field.select();
    }
  });
  addEventListener("popstate", () => { applyURL(); render(); });
  applyURL();
  render();
  // Shared grant links should land on the detail, including on narrow screens.
  if (filters.grantId && !splitView.matches) {
    if (providers && get("detail-title")) detail.scrollIntoView({ block: "start" });
    else get("detail-title")?.scrollIntoView();
  }
}

if (typeof document !== "undefined") initDashboard();
