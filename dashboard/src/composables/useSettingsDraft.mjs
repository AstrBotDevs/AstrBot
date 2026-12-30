import { computed, ref, shallowRef } from 'vue';
import get from 'lodash/get.js';
import isEqual from 'lodash/isEqual.js';

// These settings are read when the corresponding services start.
const restartKeys = [
  'http_proxy', 'no_proxy', 'pip_install_arg', 'pypi_index_url', 'disable_metrics',
  'dashboard.ssl', 'dashboard.trust_proxy_headers', 'log_level', 'log_file_enable',
  'log_file_path', 'log_file_max_mb', 'trace_enable', 'trace_db_path',
  'trace_db_max_mb', 'trace_retention_days',
];

export function useSettingsDraft(fieldKeys) {
  const draft = ref({});
  const saved = shallowRef({});
  const initial = shallowRef({});

  const modifiedKeys = computed(() => new Set(fieldKeys.value.filter(key => {
    // Secret and recovery code rotations belong to the same control as the switch.
    const path = key === 'dashboard.totp.enable' ? 'dashboard.totp' : key;
    return !isEqual(get(draft.value, path), get(saved.value, path));
  })));

  const restartRequired = computed(() => restartKeys.some(key =>
    !isEqual(get(initial.value, key), get(saved.value, key)),
  ));

  function discard() {
    draft.value = structuredClone(saved.value);
  }

  function load(config) {
    initial.value = saved.value = config;
    discard();
  }

  function snapshot() {
    return JSON.parse(JSON.stringify(draft.value));
  }

  function markSaved(submitted) {
    // A response can arrive after the user has already made more edits.
    saved.value = submitted;
  }

  return { draft, saved, modifiedKeys, restartRequired, load, discard, snapshot, markSaved };
}
