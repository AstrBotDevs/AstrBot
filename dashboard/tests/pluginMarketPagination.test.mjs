import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { computed, nextTick, reactive, ref, watch } from "vue";
import { hasPluginInstallLink } from "../src/utils/pluginInstallLink.mjs";
import * as pluginSearch from "../src/utils/pluginSearch.js";

test("market pagination stays in range when a locale change reduces search results", async () => {
  const locale = ref("en-US");
  const context = vm.createContext({
    computed,
    reactive,
    ref,
    watch,
    ...pluginSearch,
    hasPluginInstallLink,
    useI18n: () => ({ locale }),
    useModuleI18n: () => ({ tm: (key) => key }),
    useCommonStore: () => ({}),
    useRoute: () => ({
      meta: { extensionTab: "market" },
      path: "/extension/marketplace",
      query: {},
    }),
    useRouter: () => ({}),
    onMounted: () => {},
    onUnmounted: () => {},
    window: { addEventListener() {} },
  });
  for (const path of [
    "../src/utils/pluginI18n.js",
    "../src/views/extension/useExtensionPage.js",
  ]) {
    const source = readFileSync(new URL(path, import.meta.url), "utf8");
    vm.runInContext(
      source.replace(/^import [^;]+;/gm, "").replace(/^export /gm, ""),
      context,
      { filename: path },
    );
  }

  const market = vm.runInContext('useExtensionPage("market")', context);
  market.debouncedMarketSearch.value = "Forecast";
  market.pluginMarketData.value = Array.from({ length: 20 }, (_, index) => ({
    name: `plugin_${index}`,
    i18n: {
      "en-US": { metadata: { short_desc: "Forecast" } },
      "fr-FR": { metadata: { short_desc: "Forecast" } },
      ...(index < 10
        ? { "zh-CN": { metadata: { short_desc: "Forecast" } } }
        : {}),
    },
  }));

  market.currentPage.value = 3;
  assert.equal(market.totalPages.value, 3);
  assert.equal(market.paginatedPlugins.value.length, 2);

  locale.value = "fr-FR";
  await nextTick();
  assert.equal(market.currentPage.value, 3);

  locale.value = "zh-CN";
  await nextTick();
  assert.equal(market.totalPages.value, 2);
  assert.equal(
    market.paginatedPlugins.value.length,
    1,
    "show the last page, not an empty list",
  );
  assert.equal(market.currentPage.value, 2);

  locale.value = "ja-JP";
  await nextTick();
  assert.equal(market.totalPages.value, 0);
  assert.equal(market.currentPage.value, 1);
  assert.equal(market.paginatedPlugins.value.length, 0);
});
