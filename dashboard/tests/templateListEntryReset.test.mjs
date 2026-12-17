import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { parse } from 'vue/compiler-sfc';
import {
  getPluginConfigDefaultValue,
  isPluginConfigValueModified,
} from '../src/utils/pluginConfigDefaults.mjs';

const sourcePath = process.env.TEMPLATE_LIST_EDITOR_SOURCE
  || new URL('../src/components/shared/TemplateListEditor.vue', import.meta.url).pathname;
const { descriptor } = parse(readFileSync(sourcePath, 'utf8'));
const ast = ts.createSourceFile(
  'TemplateListEditor.js',
  descriptor.scriptSetup.content,
  ts.ScriptTarget.Latest,
  true,
);
const functionNames = new Set([
  'buildDefaults',
  'entryDefaults',
  'isEntryModified',
  'resetEntry',
  'getTemplateKey',
  'getTemplate',
]);
const declarations = ast.statements.filter(statement => (
  (ts.isFunctionDeclaration(statement) && functionNames.has(statement.name?.text))
  || (ts.isVariableStatement(statement)
    && statement.declarationList.declarations.some(declaration => declaration.name.getText(ast) === 'defaultValueMap'))
)).map(statement => statement.getText(ast)).join('\n');

function setup({ readonly = false } = {}) {
  const emitted = [];
  const modelValue = [
    {
      __template_key: 'prompt',
      name: 'first sibling',
      nested: { retries: 1, label: 'first', locked: 'first-lock' },
    },
    {
      __template_key: 'prompt',
      name: 'edited target',
      immutable: 'preserve me',
      nested: { retries: 9, label: 'edited', locked: 'saved lock' },
      aliases: ['edited'],
      stale: 'remove on reset',
    },
    {
      __template_key: 'prompt',
      name: 'third sibling',
      nested: { retries: 4, label: 'third', locked: 'third-lock' },
    },
  ];
  const templates = {
    prompt: {
      items: {
        name: { type: 'string', default: 'default name' },
        immutable: { type: 'string', default: 'replace me', readonly: true },
        nested: {
          type: 'object',
          default: { label: 'explicit default' },
          items: {
            retries: { type: 'int', default: 2 },
            label: { type: 'string', default: 'child default' },
            locked: { type: 'string', default: 'schema lock', readonly: true },
          },
        },
        aliases: { type: 'list', default: ['default alias'] },
      },
    },
  };
  const props = { modelValue, templates, readonly };
  const scope = vm.createContext({
    props,
    emit: (event, value) => emitted.push([event, value]),
    getPluginConfigDefaultValue,
    isPluginConfigValueModified,
  });
  vm.runInContext(declarations, scope);
  return { scope, emitted, modelValue, templates };
}

test('reset restores only the selected entry and preserves readonly values and siblings', () => {
  const { scope, emitted, modelValue } = setup();
  assert.equal(typeof scope.resetEntry, 'function');
  scope.resetEntry(1);

  assert.equal(emitted.length, 1);
  const next = emitted[0][1];
  assert.equal(next[0], modelValue[0]);
  assert.equal(next[2], modelValue[2]);
  assert.deepEqual(next[1], {
    __template_key: 'prompt',
    name: 'default name',
    immutable: 'preserve me',
    nested: { retries: 2, label: 'explicit default', locked: 'saved lock' },
    aliases: ['default alias'],
  });
});

test('reset normalizes legacy template keys and respects readonly or no-op boundaries', () => {
  const { scope, emitted, modelValue } = setup();
  modelValue[1] = { template: 'prompt', name: 'legacy edited' };
  scope.resetEntry(1);
  assert.equal(emitted[0][1][1].__template_key, 'prompt');
  assert.equal('template' in emitted[0][1][1], false);
  modelValue[1] = emitted[0][1][1];

  emitted.length = 0;
  scope.resetEntry(-1);
  scope.resetEntry(20);
  scope.resetEntry(1);
  modelValue[1].__template_key = 'missing';
  scope.resetEntry(1);
  assert.deepEqual(emitted, []);

  const readonlySetup = setup({ readonly: true });
  readonlySetup.scope.resetEntry(1);
  assert.deepEqual(readonlySetup.emitted, []);
});

test('reset deep-clones defaults and modified detection ignores key order', () => {
  const { scope, emitted, templates } = setup();
  scope.resetEntry(1);
  const restored = emitted[0][1][1];
  assert.equal(scope.isEntryModified(restored), false);
  assert.equal(scope.isEntryModified({
    aliases: ['default alias'],
    nested: { locked: 'saved lock', label: 'explicit default', retries: 2 },
    immutable: 'preserve me',
    name: 'default name',
    __template_key: 'prompt',
  }), false);
  assert.equal(scope.isEntryModified({ __template_key: 'missing' }), false);

  restored.nested.label = 'changed after reset';
  restored.aliases.push('changed after reset');
  assert.equal(templates.prompt.items.nested.default.label, 'explicit default');
  assert.deepEqual(templates.prompt.items.aliases.default, ['default alias']);
});
