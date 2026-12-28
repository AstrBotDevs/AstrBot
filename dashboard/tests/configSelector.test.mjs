import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { parse } from 'vue/compiler-sfc';
import { reactive, computed } from 'vue';

const source = fs.readFileSync(
  new URL('../src/components/shared/AstrBotConfigV4.vue', import.meta.url),
  'utf8',
);
const { descriptor } = parse(source);
const ast = ts.createSourceFile(
  'AstrBotConfigV4.js', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true,
);
const selectorCode = ast.statements
  .filter(statement => (
    ts.isFunctionDeclaration(statement)
      && ['getValueBySelector', 'setValueBySelector'].includes(statement.name?.text)
  ) || (
    ts.isVariableStatement(statement)
      && statement.declarationList.declarations.some(declaration => declaration.name.getText(ast) === 'BLOCKED_SELECTOR_KEYS')
  ))
  .map(statement => statement.getText(ast)).join('\n');

const { getValueBySelector, setValueBySelector } = vm.runInNewContext(
  selectorCode + '\n;({ getValueBySelector, setValueBySelector })',
);

test('rejects a forbidden selector before creating any prefix', () => {
  const config = {};
  setValueBySelector(config, 'newParent.__proto__.value', true);
  assert.equal(Object.hasOwn(config, 'newParent'), false);
  setValueBySelector(config, 'newParent.child.constructor', true);
  assert.equal(Object.hasOwn(config, 'newParent'), false);
});

test('cannot traverse or modify inherited properties', () => {
  const inherited = { shared: { value: 'original' } };
  const config = Object.create(inherited);
  assert.equal(getValueBySelector(config, 'shared.value'), undefined);
  setValueBySelector(config, 'shared.value', 'changed');
  assert.equal(inherited.shared.value, 'original');
  assert.equal(Object.hasOwn(config, 'shared'), false);

  let setterCalls = 0;
  Object.defineProperty(inherited, 'setter', { set() { setterCalls++; } });
  setValueBySelector(config, 'setter', 'forbidden');
  assert.equal(setterCalls, 0);
  assert.equal(Object.hasOwn(config, 'setter'), false);
});

test('retains reactive nested config writes and object-bound reads', () => {
  const config = reactive({ items: [{ value: 'old' }], scalar: 'abc' });
  const selected = computed(() => getValueBySelector(config, 'items.0.value'));
  assert.equal(selected.value, 'old');
  setValueBySelector(config, 'items.0.value', 'new');
  assert.equal(selected.value, 'new');
  setValueBySelector(config, 'settings.enabled', true);
  assert.equal(getValueBySelector(config, 'settings.enabled'), true);
  assert.equal(getValueBySelector(config, 'scalar.0'), undefined);
});
