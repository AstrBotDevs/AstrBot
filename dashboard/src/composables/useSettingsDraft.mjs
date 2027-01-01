import { computed, ref, shallowRef } from 'vue';
import get from 'lodash/get.js';
import isEqual from 'lodash/isEqual.js';

export function useSettingsDraft(fieldKeys) {
  const draft = ref({});
  const saved = shallowRef({});
  const restartRequired = ref(false);

  const changes = (current, base) => fieldKeys.value.filter(key => {
    // Secret and recovery code rotations belong to the same control as the switch.
    const path = key === 'dashboard.totp.enable' ? 'dashboard.totp' : key;
    return !isEqual(get(current, path), get(base, path));
  });

  const modifiedKeys = computed(() => new Set(changes(draft.value, saved.value)));

  function wasApplied(submitted, current) {
    const different = new Set(changes(submitted, current));
    return changes(submitted, saved.value).every(key => !different.has(key));
  }

  function discard() {
    draft.value = structuredClone(saved.value);
  }

  function load(config, needsRestart = false) {
    markSaved(config, needsRestart);
    discard();
  }

  function snapshot() {
    return JSON.parse(JSON.stringify(draft.value));
  }

  function markSaved(submitted, needsRestart = false) {
    // A response can arrive after the user has already made more edits.
    saved.value = submitted;
    restartRequired.value = needsRestart;
  }

  return { draft, saved, modifiedKeys, restartRequired, load, discard, snapshot, markSaved, wasApplied };
}
