import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { setImmediate as flush } from "node:timers/promises";
import vm from "node:vm";
import ts from "typescript";
import { parse } from "vue/compiler-sfc";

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
    get: async (id) => ({ data: { data: { config: { wake_prefix: [id] } } } }),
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
