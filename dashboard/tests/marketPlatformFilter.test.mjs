import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import * as vue from "vue";
import * as pluginInstallLink from "../src/utils/pluginInstallLink.mjs";
import * as pluginSearch from "../src/utils/pluginSearch.js";

const require = createRequire(import.meta.url);
const source = readFileSync(new URL("../src/views/extension/useExtensionPage.js", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const platformUtilsSource = readFileSync(new URL("../src/utils/platformUtils.js", import.meta.url), "utf8").replaceAll(
  "import.meta.url",
  JSON.stringify(new URL("../src/utils/platformUtils.js", import.meta.url).href),
);
const compiledPlatformUtils = ts.transpileModule(platformUtilsSource, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function loadLocaleExtension(locale) {
  return JSON.parse(
    readFileSync(new URL(`../src/i18n/locales/${locale}/features/extension.json`, import.meta.url), "utf8"),
  );
}

function setup(t, plugins = [], options = {}) {
  const route = vue.reactive({
    path: "/extension/plugins",
    fullPath: "/extension/plugins",
    query: {},
    hash: "",
    meta: { extensionTab: "market" },
  });
  const i18nComposables = options.i18nComposables ?? {
    useI18n: () => ({ t: (key) => key }),
    useModuleI18n: () => ({ tm: (key) => key }),
  };
  const platformUtils = options.useRealPlatformUtils
    ? (() => {
        const utilsImports = {
          vue,
          "@/api/v1": {},
          "@/i18n/composables": i18nComposables,
          "@/assets/images/platform_logos/matrix.svg?no-inline": "matrix.svg",
          "@/assets/images/platform_logos/mattermost.svg?no-inline": "mattermost.svg",
        };
        const utilsContext = vm.createContext({
          exports: {},
          require: (id) => utilsImports[id] ?? require(id),
        });
        vm.runInContext(compiledPlatformUtils, utilsContext);
        return utilsContext.exports;
      })()
    : { getPlatformDisplayName: (id) => id };
  const imports = {
    vue: { ...vue, onMounted() {}, onUnmounted() {} },
    "vue-router": { useRoute: () => route, useRouter: () => ({}) },
    "@/api/v1": {},
    "@/composables/usePluginSidebarItems": {},
    "@/i18n/composables": i18nComposables,
    "@/stores/common": { useCommonStore: () => ({}) },
    "@/utils/errorUtils": {},
    "@/utils/hashRouteTabs.mjs": {},
    "@/utils/platformUtils": platformUtils,
    "@/utils/pluginI18n": {
      usePluginI18n: () => ({
        categoryName: (category) => category?.display_name || category?.id || "",
      }),
    },
    "@/utils/pluginInstallLink.mjs": pluginInstallLink,
    "@/utils/pluginSearch": pluginSearch,
  };
  const context = vm.createContext({
    exports: {},
    require: (id) => imports[id] ?? require(id),
    window: { addEventListener() {} },
    setTimeout,
    clearTimeout,
  });
  vm.runInContext(compiled, context);
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const state = scope.run(() => context.exports.useExtensionPage("market"));
  state.pluginMarketData.value = plugins;
  return state;
}

const category = (id, order = 1) => ({ id, display_name: id, order });

const fixture = [
  { name: "qq", market_category: category("tools", 1), support_platforms: ["qq_official"], stars: 2 },
  { name: "both", market_category: category("tools", 1), support_platforms: ["telegram", "discord"], stars: 5 },
  { name: "telegram", market_category: category("other", 2), support_platforms: ["telegram"], stars: 1 },
  { name: "missing", market_category: category("tools", 1) },
  { name: "empty", support_platforms: [] },
  { name: "invalid", support_platforms: "telegram" },
  { name: "blank", support_platforms: [null, 3, " "] },
];

const names = (items) => Array.from(items, (plugin) => plugin.name);

test("no selection preserves the complete market; multiple platforms use OR", (t) => {
  const state = setup(t, fixture);
  assert.deepEqual(names(state.filteredMarketPlugins.value), names(fixture));
  state.marketPlatformFilter.value = ["qq_official", "discord"];
  assert.deepEqual(names(state.filteredMarketPlugins.value), ["qq", "both"]);
  state.marketPlatformFilter.value = [];
  assert.deepEqual(names(state.filteredMarketPlugins.value), names(fixture));
});

test("undeclared metadata is selectable independently or alongside a platform", (t) => {
  const state = setup(t, fixture);
  state.marketPlatformFilter.value = ["__undeclared__"];
  assert.deepEqual(names(state.filteredMarketPlugins.value), ["missing", "empty", "invalid", "blank"]);
  state.marketPlatformFilter.value.push("qq_official");
  assert.deepEqual(names(state.filteredMarketPlugins.value), ["qq", "missing", "empty", "invalid", "blank"]);
  state.marketPlatformFilter.value = ["telegram"];
  assert.deepEqual(names(state.filteredMarketPlugins.value), ["both", "telegram"]);
});

test("options and matching normalize legacy declarations and retain community platforms", (t) => {
  const state = setup(t, [
    { name: "aliases", support_platforms: [" OneBot ", "aiocqhttp(OneBot v11)", "FEISHU", "lark", "weixin_official_accounts"] },
    { name: "community", support_platforms: [" custom_adapter ", "custom_adapter"] },
  ]);
  assert.deepEqual(Array.from(state.marketPlatformItems.value, (item) => item.value), [
    "__undeclared__", "aiocqhttp", "custom_adapter", "lark", "weixin_official_account",
  ]);
  for (const platform of ["aiocqhttp", "lark", "weixin_official_account"]) {
    state.marketPlatformFilter.value = [platform];
    assert.deepEqual(names(state.filteredMarketPlugins.value), ["aliases"]);
  }
  state.marketPlatformFilter.value = ["custom_adapter"];
  assert.deepEqual(names(state.filteredMarketPlugins.value), ["community"]);
});

test("platform, category and real text search intersect before sorting and recommendations", (t) => {
  const state = setup(t, [
    { name: "first", desc: "天气", market_category: category("tools", 1), support_platforms: ["telegram"], stars: 2 },
    { name: "second", desc: "天气", market_category: category("tools", 1), support_platforms: ["telegram"], stars: 10 },
    { name: "other-platform", desc: "天气", market_category: category("tools", 1), support_platforms: ["qq_official"] },
    { name: "other-category", desc: "天气", market_category: category("other", 2), support_platforms: ["telegram"] },
    { name: "other-text", desc: "Music", market_category: category("tools", 1), support_platforms: ["telegram"] },
  ]);
  state.marketPlatformFilter.value = ["telegram"];
  state.marketCategoryFilter.value = "tools";
  state.debouncedMarketSearch.value = "tianqi";
  state.sortBy.value = "stars";
  state.randomPluginNames.value = [state.getMarketPluginKey(state.pluginMarketData.value[2])];
  assert.deepEqual(names(state.sortedPlugins.value), ["second", "first"]);
  assert.deepEqual(names(state.randomPlugins.value), ["first", "second"]);
  state.debouncedMarketSearch.value = "absent";
  assert.equal(state.paginatedPlugins.value.length, 0);
  assert.equal(state.totalPages.value, 0);
  assert.equal(state.randomPlugins.value.length, 0);
});

test("filter changes reset pagination, including selections mutated in place", async (t) => {
  const state = setup(t, Array.from({ length: 20 }, (_, i) => ({
    name: `plugin-${i}`, support_platforms: [i % 2 ? "telegram" : "qq_official"],
  })));
  await vue.nextTick();
  state.currentPage.value = 3;
  state.marketPlatformFilter.value = ["telegram"];
  await vue.nextTick();
  assert.equal(state.currentPage.value, 1);
  assert.equal(state.totalPages.value, 2);
  assert.equal(state.paginatedPlugins.value.length, 9);
  state.currentPage.value = 2;
  state.marketPlatformFilter.value.push("qq_official");
  await vue.nextTick();
  assert.equal(state.currentPage.value, 1);
  assert.equal(state.totalPages.value, 3);
});

test("source changes clear platform selections and rebuild options from the new data", async (t) => {
  const state = setup(t, fixture);
  state.marketPlatformFilter.value = ["qq_official"];
  state.selectedSource.value = "https://example.com/registry.json";
  await vue.nextTick();
  assert.equal(state.marketPlatformFilter.value.length, 0);
  assert.equal(state.pluginMarketData.value.length, 0);
  state.pluginMarketData.value = [{ name: "custom", support_platforms: ["custom_adapter"] }];
  await vue.nextTick();
  assert.deepEqual(names(state.filteredMarketPlugins.value), ["custom"]);
  assert.deepEqual(Array.from(state.marketPlatformItems.value, (item) => item.value), ["__undeclared__", "custom_adapter"]);
});

test("installed metadata backfill updates platform options and matching", (t) => {
  const state = setup(t, [{ name: "local", repo: "https://github.com/example/local" }]);
  state.marketPlatformFilter.value = ["telegram"];
  assert.equal(state.filteredMarketPlugins.value.length, 0);
  state.extension_data.data = [{ name: "local", repo: "https://github.com/example/local", support_platforms: ["telegram"] }];
  state.checkAlreadyInstalled();
  assert.deepEqual(names(state.filteredMarketPlugins.value), ["local"]);
  assert.ok(state.marketPlatformItems.value.some((item) => item.value === "telegram"));
});

test("category counts update with search and platform filters without hiding empty categories", (t) => {
  const state = setup(t, [
    { name: "weather-tg", desc: "天气", market_category: category("tools", 1), support_platforms: ["telegram"] },
    { name: "weather-qq", desc: "天气", market_category: category("tools", 1), support_platforms: ["qq_official"] },
    { name: "weather-other", desc: "天气", market_category: category("other", 2), support_platforms: ["telegram"] },
    { name: "music-tg", desc: "Music", market_category: category("media", 3), support_platforms: ["telegram"] },
    { name: "undeclared-weather", desc: "天气", market_category: category("other", 2) },
  ]);
  const counts = () =>
    Object.fromEntries(state.marketCategoryItems.value.map((item) => [item.value, item.count]));

  assert.deepEqual(counts(), { "": 5, tools: 2, other: 2, media: 1 });

  state.debouncedMarketSearch.value = "tianqi";
  assert.deepEqual(counts(), { "": 4, tools: 2, other: 2, media: 0 });

  state.marketPlatformFilter.value = ["telegram"];
  assert.deepEqual(counts(), { "": 2, tools: 1, other: 1, media: 0 });

  state.marketCategoryFilter.value = "tools";
  assert.deepEqual(names(state.filteredMarketPlugins.value), ["weather-tg"]);
  assert.deepEqual(counts(), { "": 2, tools: 1, other: 1, media: 0 });

  state.marketPlatformFilter.value = ["__undeclared__"];
  assert.deepEqual(counts(), { "": 1, tools: 0, other: 1, media: 0 });
  assert.deepEqual(names(state.filteredMarketPlugins.value), []);

  state.debouncedMarketSearch.value = "";
  state.marketPlatformFilter.value = ["telegram"];
  assert.deepEqual(counts(), { "": 3, tools: 1, other: 1, media: 1 });
});

test("platform option labels reuse localized platformTypes names and react to locale changes", (t) => {
  const bundles = {
    "zh-CN": loadLocaleExtension("zh-CN"),
    "en-US": loadLocaleExtension("en-US"),
  };
  const locale = vue.ref("zh-CN");
  const lookup = (key) =>
    key.split(".").reduce((acc, part) => (acc && typeof acc === "object" ? acc[part] : null), bundles[locale.value]);
  const state = setup(
    t,
    [
      { name: "aliases", support_platforms: ["OneBot", "FEISHU", "weixin_official_accounts"] },
      { name: "community", support_platforms: ["custom_adapter"] },
    ],
    {
      useRealPlatformUtils: true,
      i18nComposables: {
        useI18n: () => ({ t: (key) => key }),
        useModuleI18n: () => ({
          tm: (key) => lookup(key) ?? key,
          getRaw: (key) => lookup(key),
        }),
      },
    },
  );

  const items = () =>
    Array.from(state.marketPlatformItems.value, ({ value, title }) => ({ value, title }));

  assert.deepEqual(items(), [
    { value: "__undeclared__", title: bundles["zh-CN"].market.undeclaredPlatform },
    { value: "aiocqhttp", title: bundles["zh-CN"].platformTypes.aiocqhttp },
    { value: "custom_adapter", title: "custom_adapter" },
    { value: "lark", title: bundles["zh-CN"].platformTypes.lark },
    { value: "weixin_official_account", title: bundles["zh-CN"].platformTypes.weixin_official_account },
  ]);

  locale.value = "en-US";
  assert.deepEqual(items(), [
    { value: "__undeclared__", title: bundles["en-US"].market.undeclaredPlatform },
    { value: "aiocqhttp", title: bundles["en-US"].platformTypes.aiocqhttp },
    { value: "custom_adapter", title: "custom_adapter" },
    { value: "lark", title: bundles["en-US"].platformTypes.lark },
    { value: "weixin_official_account", title: bundles["en-US"].platformTypes.weixin_official_account },
  ]);
});
