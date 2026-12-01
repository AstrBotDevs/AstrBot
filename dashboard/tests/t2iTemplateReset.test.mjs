import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { computed, ref } from 'vue';
import { parse } from 'vue/compiler-sfc';

const source = readFileSync(
  new URL('../src/components/shared/T2ITemplateEditor.vue', import.meta.url),
  'utf8',
);
const { descriptor } = parse(source);
const setupScript = descriptor.scriptSetup.content.replace(/^import .*$/gm, '');

function setup({ selected = 'custom', active = 'base', creating = false, updateError = null } = {}) {
  const calls = { update: [], reset: 0, activate: [], remove: [] };
  const errors = [];
  const t2iApi = {
    listTemplates: async () => ({ data: { status: 'ok', data: [] } }),
    getActiveTemplate: async () => ({ data: { status: 'ok', data: { active_template: active } } }),
    getTemplate: async () => ({ data: { status: 'ok', data: { content: 'loaded' } } }),
    createTemplate: async () => ({ data: { data: { name: 'created' } } }),
    updateTemplate: async (name, content) => {
      calls.update.push([name, content]);
      if (updateError) throw updateError;
    },
    resetDefaultTemplate: async () => { calls.reset += 1; },
    setActiveTemplate: async name => { calls.activate.push(name); },
    deleteTemplate: async name => { calls.remove.push(name); },
  };
  const scope = vm.createContext({
    ref,
    computed,
    nextTick: callback => callback(),
    watch: () => {},
    defineExpose: () => {},
    VueMonacoEditor: {},
    useI18n: () => ({ t: key => key }),
    useModuleI18n: () => ({ tm: (key, params = {}) => `${key} ${Object.values(params).join(' ')}`.trim() }),
    useToast: () => ({ error: message => errors.push(message) }),
    statsApi: { version: async () => ({ data: { data: { version: 'test' } } }) },
    t2iApi,
  });
  const component = vm.runInContext(`${setupScript}\n;({
    resetToDefault,
    confirmReset,
    templates,
    activeTemplate,
    selectedTemplate,
    templateContent,
    isCreatingNew,
    resetDialog,
    resetLoading,
  })`, scope);
  component.selectedTemplate.value = selected;
  component.activeTemplate.value = active;
  component.isCreatingNew.value = creating;
  component.templateContent.value = 'unsaved editor content';
  component.templates.value = [{ name: 'base' }, { name: 'custom' }, { name: 'other' }];
  return { component, calls, errors };
}

test('reset clears only the selected template and preserves active and other templates', async () => {
  const { component, calls, errors } = setup({ selected: 'custom', active: 'custom' });
  component.resetToDefault();
  await component.confirmReset();

  assert.deepEqual(calls.update, [['custom', '']]);
  assert.equal(calls.reset, 0);
  assert.deepEqual(calls.activate, []);
  assert.deepEqual(calls.remove, []);
  assert.equal(component.activeTemplate.value, 'custom');
  assert.equal(component.selectedTemplate.value, 'custom');
  assert.equal(component.templateContent.value, '');
  assert.deepEqual(component.templates.value.map(item => item.name), ['base', 'custom', 'other']);
  assert.equal(component.resetDialog.value, false);
  assert.equal(component.resetLoading.value, false);
  assert.deepEqual(errors, []);
});

test('reset uses the template captured when confirmation opened', async () => {
  const { component, calls } = setup({ selected: 'custom', active: 'other' });
  component.resetToDefault();
  component.selectedTemplate.value = 'other';
  component.templateContent.value = 'other template remains open';
  await component.confirmReset();

  assert.deepEqual(calls.update, [['custom', '']]);
  assert.equal(calls.reset, 0);
  assert.deepEqual(calls.activate, []);
  assert.equal(component.activeTemplate.value, 'other');
  assert.equal(component.selectedTemplate.value, 'other');
  assert.equal(component.templateContent.value, 'other template remains open');
});

test('reset cannot clear base, an empty selection, or a new unsaved template', async () => {
  for (const options of [
    { selected: 'base', active: 'base' },
    { selected: null, active: 'custom' },
    { selected: null, active: 'custom', creating: true },
  ]) {
    const { component, calls } = setup(options);
    component.resetToDefault();
    await component.confirmReset();

    assert.equal(component.resetDialog.value, false);
    assert.deepEqual(calls.update, []);
    assert.equal(calls.reset, 0);
    assert.deepEqual(calls.activate, []);
    assert.deepEqual(calls.remove, []);
  }
});

test('a failed single-template reset preserves state and allows retry', async () => {
  const failure = new Error('synthetic update failure');
  const { component, calls, errors } = setup({ selected: 'custom', active: 'other', updateError: failure });
  component.resetToDefault();
  await component.confirmReset();

  assert.deepEqual(calls.update, [['custom', '']]);
  assert.equal(component.resetDialog.value, true);
  assert.equal(component.activeTemplate.value, 'other');
  assert.equal(component.selectedTemplate.value, 'custom');
  assert.equal(component.templateContent.value, 'unsaved editor content');
  assert.equal(component.resetLoading.value, false);
  assert.deepEqual(errors, ['synthetic update failure']);
});
