import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { parse } from 'vue/compiler-sfc';

const source = fs.readFileSync(
  new URL('../src/components/shared/UmoSelector.vue', import.meta.url),
  'utf8',
);
const { descriptor } = parse(source);
const ast = ts.createSourceFile(
  'UmoSelector.js', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true,
);
const functions = ast.statements
  .filter(statement => ts.isFunctionDeclaration(statement)
    && ['toggleUmo', 'addManual'].includes(statement.name?.text))
  .map(statement => statement.getText(ast)).join('\n');

function loadSelector({ maxItems = 0 } = {}) {
  const scope = {
    props: {
      disabled: false,
      readonly: false,
      allowManual: true,
      multiple: true,
      excludedUmos: [],
      platformId: '',
      maxItems,
      maxItemsMessage: 'Selection limit reached',
    },
    draft: { value: ['first', 'second'] },
    filteredUmos: { value: ['first', 'second', 'third'] },
    selectionError: { value: '' },
    manual: { value: '' },
    manualError: { value: '' },
  };
  vm.createContext(scope);
  vm.runInContext(functions, scope);
  return scope;
}

test('prevents selecting beyond the limit and allows selection after removal', () => {
  const selector = loadSelector({ maxItems: 2 });

  selector.toggleUmo('third');
  assert.deepEqual(Array.from(selector.draft.value), ['first', 'second']);
  assert.equal(selector.selectionError.value, 'Selection limit reached');

  selector.toggleUmo('first');
  assert.deepEqual(Array.from(selector.draft.value), ['second']);
  assert.equal(selector.selectionError.value, '');

  selector.toggleUmo('third');
  assert.deepEqual(Array.from(selector.draft.value), ['second', 'third']);
});

test('rejects manual additions that would exceed the limit', () => {
  const selector = loadSelector({ maxItems: 2 });
  selector.manual.value = 'third\nfourth';

  selector.addManual();

  assert.deepEqual(Array.from(selector.draft.value), ['first', 'second']);
  assert.equal(selector.manualError.value, 'Selection limit reached');
});

test('keeps multiple selection unlimited when no limit is configured', () => {
  const selector = loadSelector();

  selector.toggleUmo('third');

  assert.deepEqual(Array.from(selector.draft.value), ['first', 'second', 'third']);
});
