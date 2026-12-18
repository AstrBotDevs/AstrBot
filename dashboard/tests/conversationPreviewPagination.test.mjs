import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

function loadPreviewWindow() {
  const source = readFileSync(
    new URL("../src/utils/conversationPreviewWindow.ts", import.meta.url),
    "utf8",
  );
  const code = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
  }).outputText;
  const context = vm.createContext({ exports: {} });
  vm.runInContext(code, context);
  return context.exports;
}

const { previewWindow, PREVIEW_INITIAL_MESSAGES } = loadPreviewWindow();
const plain = (value) => JSON.parse(JSON.stringify(value));

test("preview window starts with the latest page and keeps earlier messages reachable", () => {
  assert.deepEqual(plain(previewWindow(120, PREVIEW_INITIAL_MESSAGES)), {
    start: 90,
    count: 30,
    hasEarlier: true,
  });
  assert.deepEqual(plain(previewWindow(120, 60)), {
    start: 60,
    count: 60,
    hasEarlier: true,
  });
  assert.deepEqual(plain(previewWindow(45, PREVIEW_INITIAL_MESSAGES)), {
    start: 15,
    count: 30,
    hasEarlier: true,
  });
  assert.deepEqual(plain(previewWindow(45, 60)), {
    start: 0,
    count: 45,
    hasEarlier: false,
  });
});

test("preview window handles short, empty, and invalid counts", () => {
  assert.deepEqual(plain(previewWindow(12, 30)), {
    start: 0,
    count: 12,
    hasEarlier: false,
  });
  assert.deepEqual(plain(previewWindow(0, 30)), {
    start: 0,
    count: 0,
    hasEarlier: false,
  });
  assert.deepEqual(plain(previewWindow(-1, 30)), {
    start: 0,
    count: 0,
    hasEarlier: false,
  });
  assert.deepEqual(plain(previewWindow(5, Number.NaN)), {
    start: 5,
    count: 0,
    hasEarlier: true,
  });
});
