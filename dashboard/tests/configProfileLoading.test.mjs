import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { setImmediate as flush } from "node:timers/promises";
import vm from "node:vm";
import ts from "typescript";
import { parse } from "vue/compiler-sfc";

const getProfile = async (id) => ({ data: { data: { config: { wake_prefix: [id] } } } });

function setup(configProfileApi) {
  const source = readFileSync(new URL("../src/views/ConfigPage.vue", import.meta.url), "utf8");
  const { descriptor } = parse(source);
  const ast = ts.createSourceFile("config.js", descriptor.script.content, ts.ScriptTarget.Latest, true);
  const definition = ast.statements.find(ts.isExportAssignment);
  const options = definition.expression.properties
    .filter((prop) => ["data", "methods"].includes(prop.name?.text))
    .map((prop) => prop.getText(ast));
  const component = vm.runInNewContext(`({${options.join(",")}})`, { configProfileApi });
  return Object.assign(component.data(), component.methods, {
    $refs: {},
    $nextTick: queueMicrotask,
    messages: {},
    tm: (key) => key,
  });
}

test("saving a profile uses the latest selection even when earlier loads finish last", async () => {
  const replies = [];
  const saves = [];
  const page = setup({
    get: () => new Promise((resolve) => {
      replies.push((prefix) => resolve({ data: { data: { config: { wake_prefix: [prefix] } } } }));
    }),
    async update(id, config) {
      saves.push([id, config.wake_prefix[0]]);
      return { data: { status: "ok" } };
    },
  });

  await page.onConfigSelect("B");
  await page.onConfigSelect("A");
  await page.onConfigSelect("B");
  const [oldB, a, latestB] = replies;
  latestB("/b");
  await flush();
  page.config_data.wake_prefix[0] = "/edited";
  oldB("/old");
  a("/a");
  await flush();

  await page.updateConfig();
  assert.deepEqual(saves, [["B", "/edited"]]);
});

test("validation for the previous profile cannot submit the current profile", async () => {
  const saves = [];
  const page = setup({
    get: getProfile,
    async update(id) {
      saves.push(id);
      return { data: { status: "ok" } };
    },
  });
  const validation = Promise.withResolvers();
  page.$refs.configForm = { validate: () => validation.promise };

  await page.onConfigSelect("A");
  await flush();
  const saving = page.updateConfig();
  await page.onConfigSelect("B");
  await flush();
  validation.resolve({ valid: true });
  await saving;

  assert.deepEqual(saves, []);
});

test("a pending or failed menu refresh keeps the draft and the switch prompt", async () => {
  const list = Promise.withResolvers();
  const page = setup({ get: getProfile, list: () => list.promise });
  await page.onConfigSelect("A");
  await flush();
  page.config_data.wake_prefix[0] = "/edited";
  page.hasUnsavedChanges = true;
  page.$refs.unsavedChangesDialog = { open: async () => "close" };

  page.getConfigInfoList("A");
  await page.onConfigSelect("B");
  list.reject(new Error("offline"));
  await flush();

  assert.equal(page.selectedConfigID, "A");
  assert.equal(page.fetched, true);
  assert.equal(page.config_data.wake_prefix[0], "/edited");
});

test("a menu refresh can rename a profile without reloading its edited form", async () => {
  const renamed = { id: "A", name: "Renamed" };
  const page = setup({
    get: getProfile,
    list: async () => ({ data: { data: { info_list: [renamed] } } }),
  });
  await page.onConfigSelect("A");
  await flush();
  page.getConfigInfoList("A");
  page.config_data.wake_prefix[0] = "/edited";
  page.hasUnsavedChanges = true;
  await flush();

  assert.equal(page.configInfoList[0].name, "Renamed");
  assert.equal(page.config_data.wake_prefix[0], "/edited");
});

test("only the current profile can retry a save after two-factor confirmation", async () => {
  const saves = [];
  const page = setup({
    get: getProfile,
    async update(id, config, { headers }) {
      saves.push(id);
      return headers["X-2FA-Code"]
        ? { status: 200, data: { status: "ok" } }
        : { status: 401, data: { data: { totp_required: true } } };
    },
  });
  await page.onConfigSelect("A");
  await flush();
  await page.updateConfig();
  assert.equal(page.configSave2faDialogVisible, true);

  await page.onConfigSelect("B");
  await flush();
  page.config_data.wake_prefix[0] = "/edited";
  page.hasUnsavedChanges = true;
  await page.handleConfigSave2faConfirm("123456");
  assert.deepEqual(saves, ["A"]);
  assert.equal(page.hasUnsavedChanges, true);
  assert.equal(page.configSave2faDialogVisible, false);

  await page.updateConfig();
  await page.handleConfigSave2faConfirm("123456");
  assert.deepEqual(saves, ["A", "B", "B"]);
  assert.equal(page.hasUnsavedChanges, false);
});
