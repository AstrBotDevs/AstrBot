import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { setImmediate } from "node:timers/promises";
import vm from "node:vm";
import { computed, effectScope, ref, watch } from "vue";
import { parse } from "vue/compiler-sfc";

test("failed documents remain retryable while missing documents stay hidden", async (t) => {
  const source = readFileSync(
    new URL("../src/views/extension/PluginDetailPage.vue", import.meta.url),
    "utf8",
  );
  const script = parse(source).descriptor.scriptSetup.content;
  const scope = effectScope();
  t.after(() => scope.stop());

  let attempts = 0;
  const page = scope.run(() =>
    vm.runInNewContext(
      script.replace(/^import .*;$/gm, "") +
        "\n({ activeTab, activeDocument, detailTabs, loadDocument })",
      {
        ref,
        computed,
        watch,
        AbortController,
        onMounted() {},
        onBeforeUnmount() {},
        useI18n: () => ({}),
        usePluginI18n: () => ({}),
        defineProps: () => ({
          sourceTab: "market",
          state: { route: {}, tm: (key) => key },
          plugin: {
            name: "demo",
            readme_url: "/readme",
            changelog_url: "/changes",
          },
        }),
        axios: {
          async get(url, options) {
            if (url === "/changes") {
              if (!options.validateStatus?.(404)) throw new Error("Not found");
              return { status: 404, data: "Not found" };
            }
            if (++attempts === 1) {
              // Simulate a host that never answers unless the client times out.
              if (!options.timeout) return new Promise(() => {});
              throw new Error("Request timed out");
            }
            return { status: 200, data: "Usage" };
          },
        },
      },
    ),
  );
  await setImmediate();
  assert.equal(page.activeTab.value, "overview");
  assert.equal(page.activeDocument.value.failed, true);
  assert.equal(page.activeDocument.value.loading, false);
  assert.equal(
    page.detailTabs.value.some((tab) => tab.value === "changelog"),
    false,
  );

  await page.loadDocument(page.activeDocument.value);
  assert.equal(page.activeDocument.value.content, "Usage");
  assert.equal(page.activeDocument.value.failed, false);
});
