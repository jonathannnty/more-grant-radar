import { evaluateOpportunity } from "./grant-matching.mjs";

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
const timeRank = { open: 0, confirm: 1, announced: 2, watch: 3, closed: 4 };
const dateFormat = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeZone: "UTC" });
const shortDateFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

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

function fact(label, value) {
  return value ? `<div><dt>${label}</dt><dd>${escape(value)}</dd></div>` : "";
}

function section(label, value) {
  return value ? `<div><h4>${label}</h4><p>${escape(value)}</p></div>` : "";
}

function areaName(area) {
  return area.split(":")[1].split("-").map(part => part[0].toUpperCase() + part.slice(1)).join(" ");
}

function initDashboard() {
  const get = id => document.getElementById(id);
  const { audience, rows, asOf } = JSON.parse(get("grants").textContent);
  const providers = audience === "providers";
  const form = get("filters");
  const list = get("grant-list");
  const detail = get("grant-details");
  const completed = new Map();
  const confirmed = new Map();
  let filters = readDashboardURL(new URL(location.href));
  let announcement;

  const option = (label, value) => new Option(label, value);
  const setOptions = (id, options) => get(id).append(...options.map(([label, value]) => option(label, value)));
  setOptions("state", stateCodes.map((code, index) => [stateLabels[index], code]));
  setOptions("organization", Object.entries(organizations).map(([key, label]) => [label, key]));
  get("intro-description").textContent = providers
    ? "Find funding for MORE clinician training based on where your organization serves and who can apply."
    : "Find grants More Therapy LLC can pursue directly and see what needs to happen before the deadline.";
  get("updated").textContent = `Radar updated ${dateLabel(asOf)}`;
  document.querySelector(`[data-nav="${audience}"]`).setAttribute("aria-current", "page");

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
    if (!item) {
      detail.innerHTML = '<div class="empty"><h3>Select an opportunity</h3><p>Review eligibility, deadlines, and the funder’s application requirements.</p></div>';
      return;
    }
    const { row, fit, timing, reasons, nextAction, finalDeadline } = item;
    const notice = httpURL(row.nofo_url) || httpURL(row.source_url);
    const portal = httpURL(row.portal) || httpURL(row.portal?.match(/https?:\/\/[^\s),;]+/)?.[0]);
    const kit = httpURL(row.kit_url);
    const deadline = actionLabel(finalDeadline);
    const stepDate = actionLabel(nextAction);
    const checkGroup = (legend, items, type, values) => items.length
      ? `<fieldset><legend>${legend}</legend>${items.map(entry => `<label class="check-label">
          <input type="checkbox" data-check="${escape(entry.id)}" data-type="${type}" ${values.includes(entry.id) ? "checked" : ""}>
          <span>${escape(entry.label)}${type === "step" && actionLabel(entry) ? " · " + escape(actionLabel(entry)) : ""}</span></label>`).join("")}</fieldset>`
      : "";
    const checks = checkGroup("I have completed these prerequisites", (row.milestones || []).filter(entry => entry.required), "step", completed.get(row.grant_id) || [])
      + checkGroup("My organization meets these requirements", row.requirements || [], "requirement", confirmed.get(row.grant_id) || []);
    const details = [
      fact("Eligible applicants", row.eligibility), fact("Submission method", row.portal),
      fact("Registration", row.accounts_needed), fact("Match", row.match_required),
      fact("Required attachments", row.attachments), fact("Scoring criteria", row.scoring_map),
    ].join("");

    detail.innerHTML = `<div class="detail-head">
      <button type="button" class="text-button back-results" data-back-results>← Back to results</button>
      <div class="detail-top">${badge(timing)}${(timing === "open" || fit === "outside") ? badge(fit, fits) : ""}</div>
      <h3 tabindex="-1" id="detail-title">${escape(row.name)}</h3>
      <p class="grant-funder">${escape(row.funder)} · ${escape(row.service_area_label || stateName(row.state))}</p>
    </div>
    <div class="detail-body">
      ${nextAction ? `<div class="next-step"><h4>${timing === "closed" ? "Last required action" : "Next required action"}</h4>
        <p>${escape(nextAction.label || "Confirm with the funder")}</p><p>${escape(stepDate)}</p>
        ${httpURL(nextAction.source_url) ? `<a href="${escape(httpURL(nextAction.source_url))}">View requirement</a>` : ""}</div>` : ""}
      <dl class="detail-facts">
        ${fact("Final deadline", deadline)}
        ${fact("Award or accessible funding", typeof row.accessible_usd === "number" ? currency.format(row.accessible_usd) : "")}
        ${fact("Total funding pool", typeof row.pool_usd === "number" ? currency.format(row.pool_usd) : "")}
      </dl>
      ${section("How MORE fits", row.heart)}
      ${reasons.length ? `<div><h4>What to confirm</h4><ul>${[...new Set(reasons)].map(reason => "<li>" + escape(reason) + "</li>").join("")}</ul></div>` : ""}
      ${checks}
      ${details ? `<details><summary>Application requirements</summary><dl class="detail-facts">${details}</dl></details>` : ""}
      ${!providers ? section("Registration lead time", row.reg_alert) : ""}
      <div class="detail-actions">
        ${notice ? `<a class="button primary" href="${escape(notice)}">Funder’s notice</a>` : ""}
        ${portal && portal !== notice ? `<a class="button" href="${escape(portal)}">Application portal</a>` : ""}
        ${providers ? (kit
          ? `<a class="button" href="${escape(kit)}">Get the Grant Kit</a>`
          : '<a class="button" href="https://moretherapy.com/contact">Ask about a Grant Kit</a>') : ""}
        <button type="button" class="button" data-copy-link>Copy grant link</button>
      </div>
      ${row.last_verified ? `<p class="verification">Source checked ${escape(dateLabel(row.last_verified))}</p>` : ""}
    </div>`;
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
      .filter(({ row }) => !query || [row.name, row.funder, row.category, row.heart, row.state, row.service_area_label]
        .filter(Boolean).join(" ").toLowerCase().includes(query));
    const visible = candidates.filter(item => hasTiming(item, view, now));
    visible.sort((a, b) => (a.fit !== "strong") - (b.fit !== "strong") || timeRank[a.timing] - timeRank[b.timing]
      || (a.nextAction?.date || "9999").localeCompare(b.nextAction?.date || "9999") || a.row.name.localeCompare(b.row.name));

    const chosen = filters.grantId
      ? evaluated.find(item => item.row.grant_id === filters.grantId && (providers || item.fit !== "outside"))
      : (matchMedia("(min-width: 54.1rem)").matches ? visible[0] : null);
    list.innerHTML = visible.map(({ row, timing, fit, nextAction }) =>
      `<li><a class="grant-link" href="${escape(currentURL(row.grant_id).href)}" data-grant="${escape(row.grant_id)}"
        ${chosen?.row === row ? 'aria-current="true"' : ""}>
        <span><span class="grant-name">${escape(row.name)}</span>
        <span class="grant-funder">${escape(row.funder)} · ${escape(row.service_area_label || stateName(row.state))}</span>
        <span class="list-meta">${badge(timing)}${fit === "strong" ? badge(fit, fits) : ""}
        ${nextAction?.date ? `<span class="grant-date">${escape(nextAction.label)} · ${escape(dateLabel(nextAction.date, shortDateFormat))}</span>` : ""}</span></span>
        <span class="arrow" aria-hidden="true">›</span></a></li>`).join("");
    get("empty").hidden = Boolean(visible.length);
    clearTimeout(announcement);
    announcement = setTimeout(() => {
      get("result-count").textContent = `${visible.length} ${visible.length === 1 ? "result" : "results"}`;
    }, 150);
    const hasProfile = !providers || (filters.state && filters.organizationType);
    get("stat-count").textContent = candidates.filter(item => item.timing !== "closed").length;
    get("stat-strong").textContent = hasProfile ? candidates.filter(item => item.fit === "strong").length : "–";
    get("stat-soon").textContent = candidates.filter(item => isSoon(item, now)).length;
    get("stat-scope").textContent = filters.state ? "Matching current filters" : "Across the Radar";
    get("stat-fit-note").textContent = hasProfile ? "Verified fit and open timing" : "Choose a state and organization type";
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
  get("reset").addEventListener("click", () => {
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
    get("detail-title")?.focus();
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
  detail.addEventListener("click", async event => {
    if (event.target.closest("[data-back-results]")) {
      (list.querySelector("[aria-current]") || get("search")).focus();
      return;
    }
    const button = event.target.closest("[data-copy-link]");
    if (!button) return;
    const selected = filters.grantId || list.querySelector("[aria-current]")?.dataset.grant;
    const url = currentURL(selected).href;
    try {
      await navigator.clipboard.writeText(url);
      button.textContent = "Copied";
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
  if (filters.grantId && !matchMedia("(min-width: 54.1rem)").matches) {
    get("detail-title")?.scrollIntoView();
  }
}

if (typeof document !== "undefined") initDashboard();
