import assert from "node:assert/strict";
import test from "node:test";
import * as dashboard from "../site/dashboard.mjs";

test("provider title omits redundant funding and application wording", () => {
  assert.equal(dashboard.providerGrantTitle?.({
    grant_id: "sd-dss-rfp21517-justice-impacted-fy27",
    name: "Opioid Settlement – Treatment & Recovery for Justice-Impacted Individuals Funding Opportunity",
  }), "Treatment and Recovery for Justice-Impacted Individuals");
});

test("provider title drops watch annotations while retaining the underlying grant name", () => {
  assert.equal(dashboard.providerGrantTitle?.({
    name: "York County PA opioid settlement — next cycle (unverified)",
  }), "York County PA opioid settlement");
});

test("provider title preserves the defining scope and moves award codes out of the heading", () => {
  assert.equal(dashboard.providerGrantTitle?.({
    name: "Tennessee Opioid Abatement Council Community Grants – Cycle 4",
  }), "Tennessee Opioid Abatement Council Community Grants");
  assert.equal(dashboard.providerGrantTitle?.({
    name: "Improving Linkage to Care for People with Opioid Use Disorder (U01)",
  }), "Improving Linkage to Care for People with Opioid Use Disorder");
});

test("provider details separate a funding mechanism and notice number from the full title", () => {
  const row = { name: "NCCIH — Mind and Body Interventions (R61/R33, PAR-25-449)", program: "Exploratory clinical trial" };
  assert.deepEqual(dashboard.providerGrantDetails(row), {
    fullTitle: "NCCIH: Mind and Body Interventions",
    mechanism: "R61/R33",
    notice: "PAR-25-449",
  });
  assert.equal(row.name, "NCCIH — Mind and Body Interventions (R61/R33, PAR-25-449)");
});

// Seven real names that the finder used to cut short in the middle of a phrase.
const onceCutShort = [
  ["fl-pasco-opioid-tpr-fund-year5", "Pasco County Opioid Treatment, Prevention and Recovery Fund (Year 5, next cycle)",
    "Pasco County Opioid Treatment, Prevention and Recovery Fund (Year 5)"],
  ["fl-volusia-opioid-abatement-cycle-6", "Volusia County Opioid Abatement Funding Program (Cycle 6, next cycle)",
    "Volusia County Opioid Abatement Funding Program (Cycle 6)"],
  ["fl-sefbhn-indian-river-opioid-rfa-fy2728", "Indian River County Opioid Abatement RFA via SEFBHN (FY 27/28, next cycle)",
    "Indian River County Opioid Abatement RFA via SEFBHN (FY 27/28)"],
  ["vt-osac-oasf-fy29-watch", "Vermont Opioid Abatement Special Fund – OSAC funding proposals (next open cycle, FY29)",
    "Vermont Opioid Abatement Special Fund – OSAC funding proposals"],
  ["de-dosc-community-grants-round5-watch", "Delaware Opioid Settlement Commission — Community Grant Program (General/Mini/Micro), next round",
    "Delaware Opioid Settlement Commission: Community Grant Program (General/Mini/Micro)"],
  ["de-dsamh-sor-tap-tier-b-c-next-watch", "DSAMH State Opioid Response Tier Award Program (TAP) Tier B/C — new evidence-based practices, next cycle",
    "DSAMH State Opioid Response Tier Award Program (TAP) Tier B/C: new evidence-based practices"],
  ["ma-springfield-orrf-minigrant-2026-27", "Springfield Opioid Recovery and Remediation Fund (ORRF) Mini-Grant Program, next cycle (2026-2027)",
    "Springfield Opioid Recovery and Remediation Fund (ORRF) Mini-Grant Program"],
];
for (const [id, name, title] of onceCutShort) {
  test(`provider title is whole, and so is the full title: ${id}`, () => {
    assert.equal(dashboard.providerGrantTitle({ grant_id: id, name }), title);
    assert.equal(dashboard.providerGrantDetails({ name }).fullTitle, title);
  });
}

test("the full title drops the team's working notes and keeps the round's own details", () => {
  const full = name => dashboard.providerGrantDetails({ name }).fullTitle;
  assert.equal(full("York County PA opioid settlement — next cycle (unverified)"), "York County PA opioid settlement");
  assert.equal(full("Maryland Opioid Restitution Fund Grant Program (MOOR NOFA) — next cycle TBD"),
    "Maryland Opioid Restitution Fund Grant Program (MOOR NOFA)");
  assert.equal(full("Ohio SOS 4.0 (SOR pass-through) — Year 3 RFA watch"), "Ohio SOS 4.0 (SOR pass-through)");
  assert.equal(full("CA HCAI BHSA WET Plan — workforce training vendor watch"), "CA HCAI BHSA WET Plan");
  assert.equal(full("McDowell County High Impact Opioid Abatement Strategies RFA (next cycle, not yet announced)"),
    "McDowell County High Impact Opioid Abatement Strategies RFA");
  assert.equal(full("Nevada State Opioid Response (SOR) subgrant RFA – next cycle after SOR 4"), "Nevada State Opioid Response (SOR) subgrant RFA");
  // The round's number, its year and "rolling" are the funder's own details: the short title trims them, the full title keeps them.
  assert.equal(full("Tennessee Opioid Abatement Council Community Grants – Cycle 4"), "Tennessee Opioid Abatement Council Community Grants – Cycle 4");
  assert.equal(full("BJA Adult Treatment Court Program (FY26)"), "BJA Adult Treatment Court Program (FY26)");
  assert.equal(full("Delaware Opioid Settlement Commission — Local Government Grants (rolling)"),
    "Delaware Opioid Settlement Commission: Local Government Grants (rolling)");
  assert.equal(full("McHenry County Mental Health Board NOFA - Opioid Settlement Funds (FY28 cycle, not yet announced)"),
    "McHenry County Mental Health Board NOFA - Opioid Settlement Funds (FY28 cycle)");
});

// Six real names whose working notes the finder used to show.
const withWorkingNotes = [
  ["wv-wvff-opioid-settlement-next-cycle-watch",
    "West Virginia First Foundation – next opioid settlement grant cycle (after 2026 Community Catalyst Grant)",
    "West Virginia First Foundation opioid settlement grants"],
  ["pa-delaware-county-osf-rfp-watch", "Delaware County PA Opioid Settlement Grant Initiatives RFP (next annual distribution)",
    "Delaware County PA Opioid Settlement Grant Initiatives RFP"],
  ["fl-dcf-cjmhsa-reinvestment-grant-next",
    "Criminal Justice, Mental Health, and Substance Abuse (CJMHSA) Reinvestment Grant (next RFA)",
    "Criminal Justice, Mental Health, and Substance Abuse (CJMHSA) Reinvestment Grant"],
  ["in-morgan-county-mooresville-opioid-settlement-2027", "Morgan County - Mooresville Opioid Settlement Grants (next RFP)",
    "Morgan County - Mooresville Opioid Settlement Grants"],
  ["ga-cobb-opioid-abatement-next-round", "Cobb County Opioid Abatement Fund community grants (second round, not yet scheduled)",
    "Cobb County Opioid Abatement Fund community grants (second round)"],
  ["hi-osp-hosac-county-microgrants-watch", "Hawaii Opioid Settlement Program – County Microgrants (planned)",
    "Hawaii Opioid Settlement Program – County Microgrants"],
];

test("six real titles lose the team's working notes", () => {
  for (const [grant_id, name, title] of withWorkingNotes) {
    assert.equal(dashboard.providerGrantTitle({ grant_id, name }), title, grant_id);
    assert.equal(dashboard.providerGrantDetails({ grant_id, name }).fullTitle, title, grant_id);
  }
});

test("the rules clean those names without the title map", () => {
  // West Virginia's name has no clean form to cut down to: its title is hand-written.
  for (const [, name, title] of withWorkingNotes.filter(([id]) => id !== "wv-wvff-opioid-settlement-next-cycle-watch")) {
    assert.equal(dashboard.providerGrantTitle({ name }), title, name);
    assert.equal(dashboard.providerGrantDetails({ name }).fullTitle, title, name);
  }
});

test("a name that only mentions a watch, a cycle or a round as part of its own words is left alone", () => {
  for (const name of ["Neighborhood Watch Opioid Response Grants", "Watch Me Grow – Family Recovery Grants",
    "Next Step Recovery Grants (Next Generation Peer Workforce)",
    "Planned Recovery Housing Grants (planned giving match)"]) {
    assert.equal(dashboard.providerGrantTitle({ name }), name);
    assert.equal(dashboard.providerGrantDetails({ name }).fullTitle, name);
  }
});

test("provider title drops a working note wherever it sits at the end of the name", () => {
  const short = name => dashboard.providerGrantTitle({ name });
  assert.equal(short("Johnson County Opioid Remediation Grant Program (next annual cycle)"), "Johnson County Opioid Remediation Grant Program");
  assert.equal(short("Orange County Opioid Settlement Funds Awards (2027-2028 cycle, not yet announced)"),
    "Orange County Opioid Settlement Funds Awards (2027-2028 cycle)");
  assert.equal(short("Bartholomew County Opioid Settlement Funding (ASAP) - next review round"), "Bartholomew County Opioid Settlement Funding (ASAP)");
  assert.equal(short("Ohio SOS 4.0 (SOR pass-through) — Year 3 RFA watch"), "Ohio SOS 4.0 (SOR pass-through)");
  assert.equal(short("McHenry County Mental Health Board NOFA - Opioid Settlement Funds (FY28 cycle, not yet announced)"),
    "McHenry County Mental Health Board NOFA - Opioid Settlement Funds");
});

// One trailing part can hide another, so the cuts run again until the name stops changing. Each entry: name,
// short title, full title. As above, the short title leaves the round's year to the full title.
const stackedNotes = [
  ["Example County Opioid Settlement Grants (FY27) (next RFP)",
    "Example County Opioid Settlement Grants", "Example County Opioid Settlement Grants (FY27)"],
  ["Example County Opioid Settlement Grants (unverified) (planned)",
    "Example County Opioid Settlement Grants", "Example County Opioid Settlement Grants"],
  ["Example County Opioid Settlement Grants (next RFP) – watch",
    "Example County Opioid Settlement Grants", "Example County Opioid Settlement Grants"],
  ["Example County Opioid Settlement Grants (FY28 cycle, not yet announced) – watch",
    "Example County Opioid Settlement Grants", "Example County Opioid Settlement Grants (FY28 cycle)"],
];
for (const [name, short, full] of stackedNotes) {
  test(`stacked working notes all go, from the short and the full title: ${name}`, () => {
    assert.deepEqual([dashboard.providerGrantTitle({ name }), dashboard.providerGrantDetails({ name }).fullTitle], [short, full]);
  });
}
