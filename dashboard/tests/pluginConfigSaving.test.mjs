import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import * as vue from "vue";
import * as pluginInstallLink from "../src/utils/pluginInstallLink.mjs";

const source = readFileSync(
  new URL("../src/views/extension/useExtensionPage.js", import.meta.url),
  "utf8",
);
const script = new vm.Script(
  ts.transpile(source, {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
  }),
  { filename: "useExtensionPage.js" },
);

function setup(t, config) {
  const saves = [];
  const plugins = {
    config,
    async updateConfig(pluginId, values) {
      saves.push([pluginId, values]);
      return { data: { status: "ok" } };
    },
    async list() {
      return { data: { data: [] } };
    },
    async failed() {
      return { data: { data: {} } };
    },
  };
  const dependencies = {
    "@/api/v1": { pluginApi: plugins },
    "@/composables/usePluginSidebarItems": { pluginSidebarState: {} },
    "@/i18n/composables": {
      useI18n: () => ({ t: (key) => key }),
      useModuleI18n: () => ({ tm: (key) => key }),
    },
    "@/stores/common": { useCommonStore: () => ({}) },
    "@/utils/errorUtils": {
      resolveErrorMessage: (error, fallback) => error.message || fallback,
    },
    "@/utils/pluginI18n": { usePluginI18n: () => ({}) },
    "@/utils/pluginInstallLink.mjs": pluginInstallLink,
    vue: { ...vue, onMounted() {}, onUnmounted() {} },
    "vue-router": { useRoute: () => ({ meta: {} }), useRouter: () => ({}) },
  };
  const exports = {};
  script.runInNewContext({
    exports,
    require: (id) => dependencies[id] ?? {},
    window: { addEventListener() {} },
  });
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  return { page: scope.run(() => exports.useExtensionPage()), saves };
}

const pluginId = "fixture-plugin";
const loaded = (config, metadata = { [pluginId]: { type: "object" } }) => ({
  data: { status: "ok", data: { metadata, config } },
});

test("does not save before the plugin configuration loads", async (t) => {
  const response = Promise.withResolvers();
  const { page, saves } = setup(t, () => response.promise);
  const open = page.openExtensionConfig(pluginId);
  await page.updateConfig();
  assert.equal(saves.length, 0);
  assert.equal(page.configDialog.value, true);

  const values = { greeting: "hello" };
  response.resolve(loaded(values));
  await open;
  await page.updateConfig();
  assert.deepEqual(saves, [[pluginId, values]]);
  assert.equal(page.configDialog.value, false);
});

for (const [label, fail] of [
  ["HTTP error", () => Promise.reject(new Error("Unavailable"))],
  [
    "API error",
    async () => ({ data: { status: "error", message: "Unavailable" } }),
  ],
]) {
  test(`does not save after a plugin configuration ${label}`, async (t) => {
    const { page, saves } = setup(t, fail);
    await page.openExtensionConfig(pluginId);
    await page.updateConfig();
    assert.equal(saves.length, 0);
    assert.equal(page.configDialog.value, true);
  });
}

test("ignores a stale response after reopening the same plugin", async (t) => {
  const firstResponse = Promise.withResolvers();
  const secondResponse = Promise.withResolvers();
  const responses = [firstResponse, secondResponse];
  const { page, saves } = setup(t, () => responses.shift().promise);
  const firstOpen = page.openExtensionConfig(pluginId);
  page.configDialog.value = false;
  const secondOpen = page.openExtensionConfig(pluginId);

  firstResponse.resolve(loaded({ greeting: "stale" }));
  await firstOpen;
  await page.updateConfig();
  assert.equal(saves.length, 0);

  const values = { greeting: "current" };
  secondResponse.resolve(loaded(values));
  await secondOpen;
  await page.updateConfig();
  assert.deepEqual(saves, [[pluginId, values]]);
});

test("does not save when the plugin has no configuration schema", async (t) => {
  const { page, saves } = setup(t, async () => loaded(null, null));
  await page.openExtensionConfig(pluginId);
  await page.updateConfig();
  assert.equal(saves.length, 0);
});
