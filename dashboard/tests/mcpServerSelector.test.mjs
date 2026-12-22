import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { computed, ref, shallowReactive } from 'vue';
import { parse } from 'vue/compiler-sfc';

test('selecting all servers includes future additions while saved lists stay explicit', () => {
  const source = readFileSync(new URL('../src/components/shared/McpServerSelector.vue', import.meta.url), 'utf8');
  const { descriptor } = parse(source);
  const script = descriptor.scriptSetup.content.replace(/^import .*$/gm, '');
  const props = shallowReactive({
    modelValue: { mode: 'selected', servers: ['team'] },
    metadata: { options: ['team'] },
  });
  const { selected, items, includeFutureServers } = vm.runInNewContext(
    `${script}\n;({ selected, items, includeFutureServers })`,
    {
      computed,
      defineProps: () => props,
      defineEmits: () => (_event, value) => { props.modelValue = value; },
      useModuleI18n: () => ({ tm: key => key }),
    },
  );

  assert.deepEqual(selected.value, ['team']);
  // Removing the last missing server leaves every row selected, but the
  // profile must only gain access to future servers after selecting all.
  props.modelValue = { mode: 'selected', servers: ['team', 'removed'] };
  const list = readFileSync(new URL('../src/components/shared/ProfileResourceList.vue', import.meta.url), 'utf8');
  const listScript = parse(list).descriptor.scriptSetup.content.replace(/^import .*$/gm, '');
  const { toggle, toggleAll } = vm.runInNewContext(`${listScript}\n;({ toggle, toggleAll })`, {
    computed, ref,
    defineProps: () => ({
      get modelValue() { return selected.value; },
      get items() { return items.value; },
      get allSelected() { return includeFutureServers.value; },
    }),
    defineEmits: () => (_event, value) => { selected.value = value; },
    useModuleI18n: () => ({ tm: key => key }),
  });
  toggle('removed');
  assert.deepEqual(structuredClone(props.modelValue), { mode: 'selected', servers: ['team'] });
  toggleAll();
  assert.equal(includeFutureServers.value, true);
  toggleAll();
  assert.equal(props.modelValue.mode, 'disabled');

  props.modelValue = { mode: 'selected', servers: ['team'] };
  props.metadata = { options: ['team', 'personal'] };
  assert.deepEqual(selected.value, ['team']);
  selected.value = ['team', 'personal'];
  assert.deepEqual(structuredClone(props.modelValue), { mode: 'inherit', servers: [] });
  props.metadata = { options: ['team', 'personal', 'other'] };
  assert.deepEqual(selected.value, ['team', 'personal', 'other']);
  selected.value = ['team'];
  assert.deepEqual(structuredClone(props.modelValue), { mode: 'selected', servers: ['team'] });
  props.metadata = { options: ['personal', 'other'] };
  assert.deepEqual(selected.value, ['team']);
  assert.equal(items.value.find(item => item.name === 'team').badge, 'mcpServers.profile.missing');
  selected.value = [];
  assert.deepEqual(structuredClone(props.modelValue), { mode: 'disabled', servers: [] });
  assert.equal(items.value.some(item => item.name === 'team'), false);
  props.metadata = { options: ['only'] };
  selected.value = ['only'];
  assert.deepEqual(structuredClone(props.modelValue), { mode: 'inherit', servers: [] });

  props.metadata = { options: [] };
  assert.equal(includeFutureServers.value, true);
  includeFutureServers.value = false;
  assert.deepEqual(structuredClone(props.modelValue), { mode: 'disabled', servers: [] });
  props.metadata = { options: ['first'] };
  assert.deepEqual([...selected.value], []);
  props.metadata = { options: [] };
  assert.equal(includeFutureServers.value, false);
  includeFutureServers.value = true;
  assert.deepEqual(structuredClone(props.modelValue), { mode: 'inherit', servers: [] });
  props.metadata = { options: ['first'] };
  assert.deepEqual(selected.value, ['first']);
});
