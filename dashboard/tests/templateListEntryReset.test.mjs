import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { computed, ref } from 'vue';
import { parse } from 'vue/compiler-sfc';
import {
  getPluginConfigDefaultValue,
  isPluginConfigValueModified,
} from '../src/utils/pluginConfigDefaults.mjs';

const source = readFileSync(
  new URL('../src/components/shared/TemplateListEditor.vue', import.meta.url),
  'utf8',
);
const { descriptor } = parse(source);
const setupScript = descriptor.scriptSetup.content.replace(/^import[\s\S]*?from .*$/gm, '');

function setup() {
  const emitted = [];
  const modelValue = [
    {
      __template_key: 'prompt',
      name: 'first entry remains edited',
      enabled: false,
      nested: { retries: 1, label: 'first' },
      aliases: ['first'],
    },
    {
      __template_key: 'prompt',
      name: 'edited target',
      enabled: false,
      nested: { retries: 9, label: 'edited' },
      aliases: ['edited'],
      stale: 'remove on reset',
    },
    {
      __template_key: 'prompt',
      name: 'third entry remains edited',
      enabled: true,
      nested: { retries: 4, label: 'third' },
      aliases: ['third'],
    },
  ];
  const templates = {
    prompt: {
      name: 'Prompt template',
      items: {
        name: { type: 'string', default: 'default name' },
        enabled: { type: 'bool', default: true },
        nested: {
          type: 'object',
          items: {
            retries: { type: 'int', default: 2 },
            label: { type: 'string', default: 'default label' },
          },
        },
        aliases: { type: 'list', default: ['default alias'] },
      },
    },
  };
  const scope = vm.createContext({
    computed,
    ref,
    watch: () => {},
    defineProps: () => ({
      modelValue,
      templates,
      pluginName: 'example',
      pluginI18n: {},
      configPath: 'settings.prompts',
    }),
    defineEmits: () => (event, value) => emitted.push([event, value]),
    useI18n: () => ({ t: key => key }),
    useConfigTextResolver: () => ({
      resolveConfigText: (_path, _attribute, fallback) => fallback,
    }),
    ConfigItemRenderer: {},
    getPluginConfigDefaultValue,
    isPluginConfigValueModified,
  });
  const component = vm.runInContext(`${setupScript}\n;({
    resetEntry: typeof resetEntry === 'function' ? resetEntry : undefined,
    isEntryModified: typeof isEntryModified === 'function' ? isEntryModified : undefined,
    expandedEntries,
  })`, scope);
  component.expandedEntries.value = { 0: true, 1: true, 2: false };
  return { component, emitted, modelValue, templates };
}

test('reset restores one entry to template defaults without touching its siblings', () => {
  const { component, emitted, modelValue } = setup();
  assert.equal(typeof component.resetEntry, 'function');
  component.resetEntry(1);

  assert.equal(emitted.length, 1);
  assert.equal(emitted[0][0], 'update:modelValue');
  const next = emitted[0][1];
  assert.equal(next.length, 3);
  assert.equal(next[0], modelValue[0]);
  assert.equal(next[2], modelValue[2]);
  assert.notEqual(next[1], modelValue[1]);
  assert.deepEqual(next[1], {
    __template_key: 'prompt',
    name: 'default name',
    enabled: true,
    nested: { retries: 2, label: 'default label' },
    aliases: ['default alias'],
  });
  assert.equal(modelValue[1].name, 'edited target');
  assert.deepEqual(component.expandedEntries.value, { 0: true, 1: true, 2: false });
});

test('reset ignores invalid, missing-template, and already-default entries', () => {
  const { component, emitted, modelValue } = setup();
  assert.equal(typeof component.resetEntry, 'function');
  component.resetEntry(-1);
  component.resetEntry(3);
  modelValue[1].__template_key = 'missing';
  component.resetEntry(1);
  modelValue[1] = {
    __template_key: 'prompt',
    name: 'default name',
    enabled: true,
    nested: { retries: 2, label: 'default label' },
    aliases: ['default alias'],
  };
  component.resetEntry(1);
  assert.deepEqual(emitted, []);
});

test('reset deep-clones default arrays and objects', () => {
  const { component, emitted, templates } = setup();
  assert.equal(typeof component.resetEntry, 'function');
  component.resetEntry(1);
  const reset = emitted[0][1][1];
  reset.nested.label = 'changed after reset';
  reset.aliases.push('changed after reset');

  assert.equal(templates.prompt.items.nested.items.label.default, 'default label');
  assert.deepEqual(templates.prompt.items.aliases.default, ['default alias']);
});

test('modified detection compares values rather than key order', () => {
  const { component, modelValue } = setup();
  assert.equal(typeof component.isEntryModified, 'function');
  const defaults = {
    __template_key: 'prompt',
    name: 'default name',
    enabled: true,
    nested: { retries: 2, label: 'default label' },
    aliases: ['default alias'],
  };
  assert.equal(component.isEntryModified(defaults), false);
  assert.equal(component.isEntryModified({
    aliases: ['default alias'],
    nested: { label: 'default label', retries: 2 },
    enabled: true,
    name: 'default name',
    __template_key: 'prompt',
  }), false);
  assert.equal(component.isEntryModified(modelValue[1]), true);
  assert.equal(component.isEntryModified({ __template_key: 'missing' }), false);
});

test('template wires an accessible reset action to only the current entry', () => {
  const template = descriptor.template.content;
  const resetButton = template.match(
    /<v-btn\s+v-if="isEntryModified\(entry\)"[\s\S]*?<\/v-btn>/,
  )?.[0];
  assert.ok(resetButton);
  assert.match(resetButton, /v-if="isEntryModified\(entry\)"/);
  assert.match(resetButton, /:title="resetEntryText"/);
  assert.match(resetButton, /:aria-label="resetEntryText"/);
  assert.match(resetButton, /<v-icon>mdi-restore<\/v-icon>/);
  assert.doesNotMatch(resetButton, /removeEntry|toggleEntry/);
});
