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
  const ast = ts.createSourceFile("config.js", parse(source).descriptor.script.content, ts.ScriptTarget.Latest, true);
  const options = ast.statements.find(ts.isExportAssignment).expression.properties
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

test("out-of-order loads and stale JSON editor cannot overwrite the active profile", async () => {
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

  page.configToString();
  page.codeEditorDialog = true;
  await page.updateConfig();
  assert.deepEqual(saves, [["B", "/edited"]]);

  await page.onConfigSelect("A");
  replies.at(-1)("/a-fresh");
  await flush();
  assert.equal(page.codeEditorDialog, false);
  page.applyStrConfig();
  assert.equal(page.config_data.wake_prefix[0], "/a-fresh");
});

test("pending validation and mid-save edits prevent stale submits and lost changes", async () => {
  const saves = [];
  const validation = Promise.withResolvers();
  const pendingSave = Promise.withResolvers();
  const page = setup({
    get: getProfile,
    update(id, config) {
      saves.push([id, config.wake_prefix[0]]);
      return pendingSave.promise;
    },
  });
  page.$refs.configForm = { validate: () => validation.promise };

  await page.onConfigSelect("A");
  await flush();
  const staleSave = page.updateConfig();
  await page.onConfigSelect("B");
  await flush();
  validation.resolve({ valid: true });
  await staleSave;
  assert.deepEqual(saves, []);

  page.$refs.configForm = { validate: async () => ({ valid: true }) };
  page.config_data.wake_prefix[0] = "/b1";
  const inFlight = page.updateConfig();
  await flush();
  page.config_data.wake_prefix[0] = "/b2";
  pendingSave.resolve({ data: { status: "ok" } });
  await inFlight;
  assert.deepEqual(saves, [["B", "/b1"]]);
  assert.equal(page.hasUnsavedChanges, true);
});

test("menu refresh keeps drafts and does not strand an in-flight load", async () => {
  const loadA = Promise.withResolvers();
  const listReq = Promise.withResolvers();
  let listCalls = 0;
  const page = setup({
    get: () => loadA.promise,
    list: () => (++listCalls === 1
      ? listReq.promise
      : Promise.resolve({ data: { data: { info_list: [{ id: "A", name: "Renamed" }] } } })),
  });

  await page.onConfigSelect("A");
  page.getConfigInfoList();
  listReq.reject(new Error("offline"));
  await flush();
  loadA.resolve(await getProfile("A"));
  await flush();
  assert.equal(page.fetched, true);

  page.config_data.wake_prefix[0] = "/edited";
  page.hasUnsavedChanges = true;
  page.getConfigInfoList();
  await flush();
  assert.equal(page.configInfoList[0].name, "Renamed");
  assert.equal(page.config_data.wake_prefix[0], "/edited");
});

test("only the current profile can retry a save after two-factor confirmation", async () => {
  const saves = [];
  const page = setup({
    get: getProfile,
    async update(id, _config, { headers }) {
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
