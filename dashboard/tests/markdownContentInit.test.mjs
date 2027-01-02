import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";
import { compileScript, parse } from "vue/compiler-sfc";

const GLOBAL_INIT_CALLS = [
  "setCustomComponents",
  "enableKatex",
  "enableMermaid",
];

function collectCallCounts(node) {
  const counts = Object.fromEntries(GLOBAL_INIT_CALLS.map((name) => [name, 0]));
  const visit = (current) => {
    if (
      ts.isCallExpression(current) &&
      ts.isIdentifier(current.expression) &&
      Object.prototype.hasOwnProperty.call(counts, current.expression.text)
    ) {
      counts[current.expression.text] += 1;
    }
    ts.forEachChild(current, visit);
  };
  visit(node);
  return counts;
}

function findSetupMethod(sourceFile) {
  let setupNode = null;
  const visit = (current) => {
    if (setupNode) return;
    if (
      (ts.isMethodDeclaration(current) || ts.isPropertyAssignment(current)) &&
      ts.isIdentifier(current.name) &&
      current.name.text === "setup"
    ) {
      setupNode = current;
      return;
    }
    ts.forEachChild(current, visit);
  };
  visit(sourceFile);
  return setupNode;
}

test("MarkdownContent initializes markstream globals once at module load, not per instance", () => {
  const source = readFileSync(
    new URL("../src/components/shared/MarkdownContent.vue", import.meta.url),
    "utf8",
  );
  const { descriptor } = parse(source);

  assert.ok(
    descriptor.script?.content,
    "MarkdownContent.vue must keep global initialization in a module-level <script> block",
  );
  assert.ok(descriptor.scriptSetup?.content);

  const moduleAst = ts.createSourceFile(
    "MarkdownContent.module.ts",
    descriptor.script.content,
    ts.ScriptTarget.Latest,
    true,
  );
  const setupBlockAst = ts.createSourceFile(
    "MarkdownContent.setup.ts",
    descriptor.scriptSetup.content,
    ts.ScriptTarget.Latest,
    true,
  );

  const moduleCounts = collectCallCounts(moduleAst);
  const setupBlockCounts = collectCallCounts(setupBlockAst);
  for (const name of GLOBAL_INIT_CALLS) {
    assert.equal(
      moduleCounts[name],
      1,
      `${name} should be called once at module level`,
    );
    assert.equal(
      setupBlockCounts[name],
      0,
      `${name} must not be called inside <script setup>`,
    );
  }

  const compiled = compileScript(descriptor, { id: "markdown-content-init" });
  const compiledAst = ts.createSourceFile(
    "MarkdownContent.compiled.ts",
    compiled.content,
    ts.ScriptTarget.Latest,
    true,
  );
  const setupMethod = findSetupMethod(compiledAst);
  assert.ok(setupMethod, "compiled component should define setup()");
  const compiledSetupCounts = collectCallCounts(setupMethod);
  for (const name of GLOBAL_INIT_CALLS) {
    assert.equal(
      compiledSetupCounts[name],
      0,
      `compiled setup() must not call ${name} on every component mount`,
    );
  }
});
