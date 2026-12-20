import assert from "node:assert/strict";
import test from "node:test";

import { readDashboardURL as read, writeDashboardURL as write } from "../site/dashboard.mjs";
const base = "https://example.org/more-grant-radar/providers/";

test("shared links restore state, organization, service area, and grant", () => {
  const url = new URL(base + "?state=SD&org=nonprofit&area=SD%3Aminnehaha&grant=sd-example");
  assert.deepEqual(read(url), {
    state: "SD", organizationType: "nonprofit", serviceArea: "SD:minnehaha", grantId: "sd-example",
  });
});

test("invalid filters fall back to browsing", () => {
  const url = new URL(base + "?state=XX&org=???&area=SD%3Aminnehaha&grant=bad/id");
  assert.deepEqual(read(url), { state: "", organizationType: "", serviceArea: "", grantId: "" });
});

test("clearing a geographic filter preserves the selected opportunity", () => {
  const url = new URL(base + "?state=SD&grant=sd-example&area=SD%3Aminnehaha");
  const filters = { ...read(url), state: "", serviceArea: "" };
  const result = write(url, filters);
  assert.equal(result.href, base + "?grant=sd-example");
});
