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
