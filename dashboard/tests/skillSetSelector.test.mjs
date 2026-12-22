import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { computed, ref, shallowReactive } from 'vue';
import { parse } from 'vue/compiler-sfc';

test('only a new all-selection grants future skills, including a same-name plugin skill', () => {
  const source = readFileSync(new URL('../src/components/shared/SkillSetSelector.vue', import.meta.url), 'utf8');
  const { descriptor } = parse(source);
  const script = descriptor.scriptSetup.content.replace(/^import .*$/gm, '');
  const local = 'skills/translate';
  const plugin = 'plugin/team%2Fdemo/skills/translate';
  const props = shallowReactive({ modelValue: [local] });
  const { selected, skills, includeFutureSkills } = vm.runInNewContext(
    `${script}\n;({ selected, skills, includeFutureSkills })`,
    {
      computed, ref, onMounted: () => {},
      defineProps: () => props,
      defineEmits: () => (_event, value) => { props.modelValue = value; },
      useModuleI18n: () => ({ tm: key => key }),
    },
  );

  skills.value = [{ resource: { key: local, source: 'local', name: 'translate' } }];
  assert.deepEqual(selected.value, [local]);
  skills.value.push({ resource: { key: plugin, source: 'plugin', name: 'translate' } });
  assert.deepEqual(selected.value, [local]);
  selected.value = [local, plugin];
  assert.deepEqual([...props.modelValue], ['*']);
  skills.value.push({ resource: { key: 'skills/report', source: 'local', name: 'report' } });
  assert.deepEqual([...selected.value], [local, plugin, 'skills/report']);
  selected.value = [plugin];
  assert.deepEqual(props.modelValue, [plugin]);
  selected.value = [];
  assert.deepEqual(props.modelValue, []);

  skills.value = [];
  assert.equal(includeFutureSkills.value, false);
  includeFutureSkills.value = true;
  assert.deepEqual([...props.modelValue], ['*']);
  skills.value = [{ resource: { key: local, source: 'local', name: 'translate' } }];
  assert.deepEqual([...selected.value], [local]);
  skills.value = [];
  includeFutureSkills.value = false;
  assert.deepEqual([...props.modelValue], []);
});
