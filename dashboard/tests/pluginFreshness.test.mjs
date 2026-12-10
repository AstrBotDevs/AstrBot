import test from "node:test";
import assert from "node:assert/strict";

import {
  MARKET_WINDOW_CUSTOM_INPUT,
  MS_PER_DAY,
  isMarketPluginReleasedBefore,
} from "../src/utils/pluginFreshness.mjs";

const NOW = Date.parse("2026-12-10T00:00:00Z");
const CUTOFF = NOW - 365 * MS_PER_DAY;

const releasedAt = (timestamp, extra = {}) => ({
  updated_at: new Date(timestamp).toISOString(),
  ...extra,
});

test("entries are filtered by the cutoff boundary, not by a rounded day", () => {
  assert.equal(
    isMarketPluginReleasedBefore(releasedAt(CUTOFF - 1), CUTOFF),
    true,
  );
  assert.equal(
    isMarketPluginReleasedBefore(releasedAt(CUTOFF), CUTOFF),
    false,
  );
  assert.equal(
    isMarketPluginReleasedBefore(releasedAt(CUTOFF + MS_PER_DAY), CUTOFF),
    false,
  );
});

test("a missing cutoff disables the filter", () => {
  for (const cutoff of [null, undefined, 0, -1]) {
    assert.equal(
      isMarketPluginReleasedBefore(releasedAt(CUTOFF - 1), cutoff),
      false,
    );
  }
});

test("pinned entries and entries without a usable timestamp stay visible", () => {
  const pinned = releasedAt(CUTOFF - 800 * MS_PER_DAY, { pinned: true });
  assert.equal(isMarketPluginReleasedBefore(pinned, CUTOFF), false);

  for (const plugin of [
    {},
    { updated_at: "" },
    { updated_at: "not-a-date" },
    { updated_at: 1733702400000 },
    null,
  ]) {
    assert.equal(isMarketPluginReleasedBefore(plugin, CUTOFF), false);
  }
});

test("a custom cutoff stays anchored to its date regardless of when it is read", () => {
  // A "days since picked" window used to move the cutoff forward on every
  // clock read, so a plugin released after the picked date could drop out.
  const pickedDay = Date.parse("2025-12-10T00:00:00");
  const plugin = releasedAt(Date.parse("2025-12-11T00:00:00"));
  const olderThanPickedDay = releasedAt(Date.parse("2025-12-09T00:00:00"));

  assert.equal(isMarketPluginReleasedBefore(plugin, pickedDay), false);
  assert.equal(isMarketPluginReleasedBefore(olderThanPickedDay, pickedDay), true);
  assert.equal(MARKET_WINDOW_CUSTOM_INPUT, "custom-input");
});
