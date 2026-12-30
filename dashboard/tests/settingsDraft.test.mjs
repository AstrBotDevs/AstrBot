import assert from 'node:assert/strict';
import test from 'node:test';
import { ref } from 'vue';
import { useSettingsDraft } from '../src/composables/useSettingsDraft.mjs';

test('edits during a save survive the response and undo restores the submitted value', () => {
  const settings = useSettingsDraft(ref(['callback_api_base']));
  settings.load({ callback_api_base: '' });
  settings.draft.value.callback_api_base = 'http://localhost:6185';
  const submitted = settings.snapshot();
  settings.draft.value.callback_api_base = 'https://example.org';
  settings.markSaved(submitted);
  assert.equal(settings.draft.value.callback_api_base, 'https://example.org');
  assert.equal(settings.modifiedKeys.value.size, 1);
  assert.equal(settings.restartRequired.value, false);
  settings.discard();
  assert.equal(settings.draft.value.callback_api_base, 'http://localhost:6185');
  assert.equal(settings.modifiedKeys.value.size, 0);
});

test('rotating recovery codes counts as a change even when the switch stays on', () => {
  const settings = useSettingsDraft(ref(['dashboard.totp.enable']));
  settings.load({ dashboard: { totp: { enable: true, recovery_code_hash: 'old' } } });
  settings.draft.value.dashboard.totp.recovery_code_hash = 'new';
  assert.deepEqual([...settings.modifiedKeys.value], ['dashboard.totp.enable']);
  settings.discard();
  assert.equal(settings.draft.value.dashboard.totp.recovery_code_hash, 'old');
});

test('a pending restart survives unrelated saves until the original value is restored', () => {
  const settings = useSettingsDraft(ref(['http_proxy', 'timezone']));
  settings.load({ http_proxy: '', timezone: 'UTC' });
  settings.draft.value.http_proxy = 'http://localhost:7890';
  assert.equal(settings.restartRequired.value, false);
  settings.markSaved(settings.snapshot(), true);
  settings.draft.value.timezone = 'Asia/Shanghai';
  settings.markSaved(settings.snapshot(), true);
  assert.equal(settings.restartRequired.value, true);
  settings.draft.value.http_proxy = '';
  settings.markSaved(settings.snapshot());
  assert.equal(settings.restartRequired.value, false);
});

test('a lost response is confirmed only if every submitted edit reached the server', () => {
  const settings = useSettingsDraft(ref(['callback_api_base', 'timezone']));
  settings.load({ callback_api_base: 'A', timezone: 'UTC' });
  settings.draft.value.callback_api_base = 'B';
  settings.draft.value.timezone = 'Asia/Shanghai';
  const submitted = settings.snapshot();
  settings.draft.value.callback_api_base = 'C';
  assert.equal(settings.wasApplied(submitted, { ...submitted, timezone: 'UTC' }), false);
  assert.equal(settings.wasApplied(submitted, { ...submitted, unrelated: true }), true);
  settings.markSaved(submitted);
  assert.equal(settings.draft.value.callback_api_base, 'C');
  settings.discard();
  assert.equal(settings.draft.value.callback_api_base, 'B');
});
