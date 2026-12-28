import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { computed, ref, shallowReactive } from 'vue';
import { parse } from 'vue/compiler-sfc';

function setup(status, modelValue = {}, os = 'linux') {
  const source = readFileSync(new URL('../src/components/shared/LocalPermissionMatrix.vue', import.meta.url), 'utf8');
  const { descriptor } = parse(source);
  const props = shallowReactive({ modelValue, defaultBlocklist: ['default'] });
  let saved;
  const scope = vm.createContext({
    computed, ref,
    defineProps: () => props,
    defineEmits: () => (_event, value) => { saved = value; props.modelValue = value; },
    onMounted() {},
    useModuleI18n: () => ({ tm: (key, params = {}) => `${key} ${Object.values(params).join(' ')}`.trim() }),
  });
  const script = descriptor.script.content.replace('export const', 'const');
  const setupScript = descriptor.scriptSetup.content.replace(/^import .*$/gm, '');
  const component = vm.runInContext(`${script}\n${setupScript}\n;({ policy, updatePermission, runtime, executionBlockedRoles, isolationFailureReason, executionUnavailableHint, permissionLocks, shellFilters })`, scope);
  component.runtime.value = { os, sandbox: { status, backend: os === 'windows' ? 'appcontainer' : 'bubblewrap' } };
  return {
    component,
    policy: role => JSON.parse(JSON.stringify(component.policy(role))),
    saved: () => JSON.parse(JSON.stringify(saved)),
  };
}

test('default effective permissions are identical with or without Local isolation', () => {
  for (const status of ['detected', 'missing', 'unavailable', 'unsupported']) {
    const { policy } = setup(status);
    assert.deepEqual(policy('member'), { filesystem_scope: 'workspace', allow_execution: false, allow_network: false });
    assert.deepEqual(policy('admin'), { filesystem_scope: 'host', allow_execution: true, allow_network: true });
  }
});

test('unavailable isolation preserves compatible policies and disabled access', () => {
  for (const role of ['member', 'admin']) {
    for (const configured of [
      { filesystem_scope: 'host', allow_execution: true, allow_network: true },
      { filesystem_scope: 'workspace', allow_execution: false, allow_network: false },
      { filesystem_scope: 'host', allow_execution: false, allow_network: false },
      { filesystem_scope: 'none', allow_execution: false, allow_network: false },
    ]) {
      assert.deepEqual(setup('unsupported', { [role]: configured }).policy(role), configured);
    }
  }
});

test('unavailable isolation disables execution without widening any saved policy', () => {
  for (const status of ['missing', 'unavailable', 'unsupported']) {
    for (const [scope, network] of [['workspace', false], ['workspace', true], ['host', false]]) {
      const configured = { filesystem_scope: scope, allow_execution: true, allow_network: network };
      const original = structuredClone(configured);
      const { component, policy } = setup(status, { member: configured, admin: configured });
      for (const role of ['member', 'admin']) {
        assert.deepEqual(policy(role), { filesystem_scope: scope, allow_execution: false, allow_network: false });
        assert.equal(component.policy(role, false).allow_execution, true);
        assert.equal(component.permissionLocks.value[role].execution, false);
        assert.equal(component.permissionLocks.value[role].network, true);
      }
      assert.deepEqual(Array.from(component.executionBlockedRoles.value), ['member', 'admin']);
      component.runtime.value.sandbox.error = 'Probe timed out after 5 seconds';
      assert.match(component.isolationFailureReason.value, /Probe timed out after 5 seconds/);
      assert.deepEqual(configured, original);
      component.runtime.value.sandbox.status = 'detected';
      assert.deepEqual(policy('admin'), original);
      assert.deepEqual(Array.from(component.executionBlockedRoles.value), []);
    }
  }
});

test('a saved execution grant can be unchecked while isolation is unavailable', () => {
  for (const status of ['missing', 'unavailable', 'unsupported']) {
    for (const role of ['member', 'admin']) {
      const { component, saved } = setup(status, {
        [role]: { filesystem_scope: 'workspace', allow_execution: true, allow_network: true },
      });
      assert.equal(component.permissionLocks.value[role].execution, false);
      component.updatePermission(role, { allow_execution: false });
      assert.deepEqual(saved()[role], { filesystem_scope: 'workspace', allow_execution: false, allow_network: false });
      assert.deepEqual(Array.from(component.executionBlockedRoles.value), []);
      assert.equal(component.permissionLocks.value[role].execution, true);
    }
  }
});

test('editing file scope preserves saved execution and network restrictions', () => {
  for (const network of [false, true]) {
    const { component, saved, policy } = setup('unsupported', {
      admin: { filesystem_scope: 'workspace', allow_execution: true, allow_network: network },
    });
    component.updatePermission('admin', { filesystem_scope: 'host' });
    assert.deepEqual(saved().admin, { filesystem_scope: 'host', allow_execution: true, allow_network: network });
    assert.equal(policy('admin').allow_execution, network);
    component.runtime.value.sandbox.status = 'detected';
    assert.equal(policy('admin').allow_execution, true);
    component.updatePermission('admin', { filesystem_scope: 'none' });
    assert.deepEqual(saved().admin, { filesystem_scope: 'none', allow_execution: false, allow_network: false });
  }
});

test('editing another role does not overwrite an execution policy blocked by isolation', () => {
  const configured = { filesystem_scope: 'workspace', allow_execution: true, allow_network: false };
  const { component, saved } = setup('missing', { admin: configured });
  component.updatePermission('member', { filesystem_scope: 'none' });
  assert.deepEqual(saved().admin, configured);
});

test('choosing entire-environment execution synchronizes the hidden network permission', () => {
  const { component, policy, saved } = setup('unsupported', {
    member: { filesystem_scope: 'host', allow_execution: true, allow_network: false },
  });
  assert.equal(policy('member').allow_execution, false);
  component.updatePermission('member', { filesystem_scope: 'host' });
  component.updatePermission('member', { allow_execution: true });
  assert.deepEqual(saved().member, { filesystem_scope: 'host', allow_execution: true, allow_network: true });
  assert.deepEqual(policy('member'), saved().member);
});

test('Windows entire-environment execution always enables and locks networking', () => {
  for (const status of ['detected', 'unavailable']) {
    const { component, saved } = setup(status, {
      admin: { filesystem_scope: 'workspace', allow_execution: true, allow_network: false },
    }, 'windows');
    component.updatePermission('admin', { filesystem_scope: 'host' });
    assert.deepEqual(saved().admin, { filesystem_scope: 'host', allow_execution: true, allow_network: true });
    assert.equal(component.permissionLocks.value.admin.network, true);
    component.updatePermission('admin', { allow_network: false });
    assert.equal(saved().admin.allow_network, true);
    component.updatePermission('admin', { allow_execution: false });
    assert.equal(saved().admin.allow_network, false);
    component.updatePermission('admin', { allow_execution: true });
    assert.equal(saved().admin.allow_network, true);
  }
});

test('Windows workspace execution keeps independent network permission', () => {
  const { component, saved } = setup('detected', {}, 'windows');
  component.updatePermission('member', { allow_execution: true });
  assert.equal(saved().member.allow_network, false);
  assert.equal(component.permissionLocks.value.member.network, false);
  component.updatePermission('member', { allow_network: true });
  assert.equal(saved().member.allow_network, true);
  component.updatePermission('member', { allow_network: false });
  assert.equal(saved().member.allow_network, false);
});

test('Windows startup failures retain saved workspace grants and identify AppContainer', () => {
  const configured = { filesystem_scope: 'workspace', allow_execution: true, allow_network: false };
  const { component, policy, saved } = setup('unavailable', { admin: configured }, 'windows');
  assert.deepEqual(policy('admin'), { ...configured, allow_execution: false });
  assert.equal(component.policy('admin', false).allow_execution, true);
  assert.deepEqual(Array.from(component.executionBlockedRoles.value), ['admin']);
  assert.match(component.isolationFailureReason.value, /AppContainer/);
  assert.doesNotMatch(component.isolationFailureReason.value, /bubblewrap/);
  assert.equal(component.executionUnavailableHint.value, 'runtime.windowsSetupHint');
  component.updatePermission('member', { filesystem_scope: 'none' });
  assert.deepEqual(saved().admin, configured);
  component.runtime.value.sandbox.status = 'detected';
  assert.deepEqual(policy('admin'), configured);
});

test('switching Shell filters and disabling execution preserve both roles’ lists', () => {
  const member = { shell_command_allowlist: ['pwd'] };
  const { component, saved } = setup('detected', {
    member,
    admin: { shell_command_blocklist: ['echo'], shell_command_allowlist: ['git status'] },
  });
  const filter = () => component.shellFilters.value.admin;
  assert.deepEqual(component.shellFilters.value.member.entries, ['default']);
  assert.deepEqual(filter().entries, ['echo']);
  component.updatePermission('admin', { shell_command_mode: 'allowlist' });
  assert.deepEqual(filter().entries, ['git status']);
  component.updatePermission('admin', { [filter().key]: ['pwd'] });
  component.updatePermission('admin', { shell_command_mode: 'none', allow_execution: false });
  assert.ok(!('disabled' in filter()));
  assert.deepEqual(saved().admin.shell_command_allowlist, ['pwd']);
  assert.deepEqual(saved().admin.shell_command_blocklist, ['echo']);
  component.updatePermission('admin', { shell_command_allowlist: ['pwd', ' '] });
  assert.equal(filter().mode, 'none');
  const [inactive] = filter().invalidInactiveLists;
  assert.equal(inactive.key, 'shell_command_allowlist');
  assert.deepEqual(inactive.entries, ['pwd']);
  component.updatePermission('admin', { [inactive.key]: inactive.entries });
  assert.equal(filter().invalidInactiveLists.length, 0);
  assert.equal(saved().admin.shell_command_mode, 'none');
  assert.deepEqual(saved().admin.shell_command_blocklist, ['echo']);
  component.updatePermission('admin', {
    shell_command_mode: 'invalid',
    shell_command_allowlist: ['pwd', ' '],
  });
  assert.equal(filter().invalid, true);
  assert.equal(filter().mode, 'blocklist');
  assert.deepEqual(filter().entries, ['default']);
  const [inactiveWithInvalidMode] = filter().invalidInactiveLists;
  assert.equal(inactiveWithInvalidMode.key, 'shell_command_allowlist');
  assert.deepEqual(inactiveWithInvalidMode.entries, ['pwd']);
  component.updatePermission('admin', { shell_command_mode: 'blocklist' });
  assert.deepEqual(saved().admin.shell_command_allowlist, ['pwd', ' ']);
  component.updatePermission('admin', { shell_command_mode: 'invalid' });
  component.updatePermission('admin', { shell_command_mode: 'allowlist' });
  assert.deepEqual(saved().admin.shell_command_allowlist, ['pwd', ' ']);
  component.runtime.value = { os: 'linux', sandbox: { status: 'missing', backend: 'bubblewrap' } };
  assert.equal(component.permissionLocks.value.member.execution, true);
  assert.ok(!('disabled' in component.shellFilters.value.member));
  component.runtime.value = null;
  assert.ok(!('disabled' in component.shellFilters.value.member));
  assert.ok(!('disabled' in filter()));
  assert.deepEqual(saved().member, member);
});
