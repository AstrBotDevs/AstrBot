import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const VUETIFY_DEFAULT_OVERLAY_Z_INDEX = 2400;

function extractZIndex(source, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = source.match(
    new RegExp(`${escaped}\\s*\\{[^}]*?z-index:\\s*(\\d+)\\s*;`, "s"),
  );
  assert.ok(match, `Expected z-index declaration for ${selector}`);
  return Number(match[1]);
}

test("mobile filter drawer z-index stays below Vuetify overlay default (2400) and above preview panel", () => {
  const source = readFileSync(
    new URL(
      "../src/views/conversation/ConversationWorkspacePage.vue",
      import.meta.url,
    ),
    "utf8",
  );

  const previewPanelZ = extractZIndex(
    source,
    ".workspace-grid--preview .preview-panel",
  );
  const filterBackdropZ = extractZIndex(source, ".mobile-filter-backdrop");
  const filterPanelZ = extractZIndex(source, ".filter-panel");

  assert.ok(
    filterBackdropZ > previewPanelZ,
    `.mobile-filter-backdrop z-index (${filterBackdropZ}) must be above .preview-panel (${previewPanelZ})`,
  );
  assert.ok(
    filterPanelZ > filterBackdropZ,
    `.filter-panel z-index (${filterPanelZ}) must be above .mobile-filter-backdrop (${filterBackdropZ})`,
  );
  assert.ok(
    filterBackdropZ < VUETIFY_DEFAULT_OVERLAY_Z_INDEX,
    `.mobile-filter-backdrop z-index (${filterBackdropZ}) must be below Vuetify v-dialog default (${VUETIFY_DEFAULT_OVERLAY_Z_INDEX})`,
  );
  assert.ok(
    filterPanelZ < VUETIFY_DEFAULT_OVERLAY_Z_INDEX,
    `.filter-panel z-index (${filterPanelZ}) must be below Vuetify v-dialog default (${VUETIFY_DEFAULT_OVERLAY_Z_INDEX})`,
  );
});
