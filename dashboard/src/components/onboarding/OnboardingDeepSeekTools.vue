<template>
  <OnboardingWidgetCard icon="mdi-puzzle-outline" :title="tm('guide.deepSeekTools')">
    <div class="d-flex flex-column ga-4">
      <div v-for="row in rows" :key="row.key" class="d-flex align-center justify-space-between ga-4">
        <div>
          <label :for="`deepseek-${row.key}`" class="font-weight-medium">
            {{ tm(row.label) }}
          </label>
          <p :id="`deepseek-${row.key}-hint`" class="text-body-2 text-medium-emphasis mt-1 mb-0">
            {{ tm(row.hint) }}
          </p>
        </div>
        <v-switch
          :id="`deepseek-${row.key}`"
          v-model="draft[row.key]"
          :aria-describedby="`deepseek-${row.key}-hint`"
          :disabled="disabled || saving"
          class="flex-grow-0 flex-shrink-0"
          color="primary"
          density="compact"
          inset
          hide-details
        />
      </div>
    </div>
    <v-alert v-if="error" class="mt-3" type="error" variant="tonal" role="alert">
      {{ error }}
    </v-alert>
    <template #footer>
      <v-btn
        variant="tonal"
        color="primary"
        append-icon="mdi-arrow-right"
        :loading="saving"
        :disabled="disabled"
        @click="save"
      >
        {{ tm('guide.continue') }}
      </v-btn>
    </template>
  </OnboardingWidgetCard>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue';
import { configProfileApi, providerApi, type OpenConfig } from '@/api/v1';
import { useModuleI18n } from '@/i18n/composables';
import OnboardingWidgetCard from './OnboardingWidgetCard.vue';
import {
  getDeepSeekChatKeys,
  getDeepSeekToolsState,
  isOfficialDeepSeekStt,
  readDeepSeekKeys,
} from './onboardingDeepSeekTools';

const props = defineProps<{ profile: OpenConfig; selectedModel: string; disabled?: boolean }>();
const emit = defineEmits<{
  'update:busy': [value: boolean];
  continue: [enabled: boolean];
}>();
const { tm } = useModuleI18n('features/welcome');
const initial = getDeepSeekToolsState(props.profile);
const draft = reactive({ search: initial.searchEnabled, stt: initial.sttEnabled });
const saving = ref(false);
const error = ref('');

const rows = [
  {
    key: 'search',
    label: 'guide.deepSeekSearch',
    hint: initial.otherSearch ? 'guide.deepSeekSearchSwitchHint' : 'guide.deepSeekSearchHint',
  },
  {
    key: 'stt',
    label: 'guide.deepSeekStt',
    hint: initial.otherStt ? 'guide.deepSeekSttSwitchHint' : 'guide.deepSeekSttHint',
  },
] as const;

async function ensureSpeechProvider(state: ReturnType<typeof getDeepSeekToolsState>, key: string) {
  const provider = state.deepSeekStt || state.providers.find(item =>
    isOfficialDeepSeekStt(item) && item.api_key === key,
  );
  if (provider) {
    const id = String(provider.id);
    if (!readDeepSeekKeys(provider.api_key).length) {
      const result = await providerApi.update(id, { ...provider, api_key: key, enable: true });
      if (result.data.status !== 'ok') throw new Error('Could not save DeepSeek STT provider');
    } else if (provider.enable !== true) {
      const result = await providerApi.setEnabled(id, { enabled: true });
      if (result.data.status !== 'ok') throw new Error('Could not enable DeepSeek STT provider');
    }
    return id;
  }

  const ids = new Set(state.providers.map(item => item.id));
  let id = 'deepseek_stt';
  for (let suffix = 2; ids.has(id); suffix++) {
    id = `deepseek_stt_${suffix}`;
  }
  const result = await providerApi.create({
    id,
    provider: 'deepseek',
    type: 'deepseek_stt_api',
    provider_type: 'speech_to_text',
    enable: true,
    api_key: key,
    api_base: 'https://api.deepseek.com/v1',
  });
  if (result.data.status !== 'ok') throw new Error('Could not add DeepSeek STT provider');
  return id;
}

async function save() {
  if (props.disabled || saving.value) return;
  const searchChanged = draft.search !== initial.searchEnabled;
  const sttChanged = draft.stt !== initial.sttEnabled;
  if (!searchChanged && !sttChanged) {
    emit('continue', draft.search || draft.stt);
    return;
  }

  saving.value = true;
  error.value = '';
  emit('update:busy', true);
  try {
    const { data } = await configProfileApi.get('default');
    const profile = data.data?.config as OpenConfig | undefined;
    if (data.status !== 'ok' || !profile) throw new Error('Could not load default profile');

    const keys = getDeepSeekChatKeys(profile, props.selectedModel);
    if (!keys.length && ((searchChanged && draft.search) || (sttChanged && draft.stt))) {
      error.value = tm('guide.deepSeekSourceUnavailable');
      return;
    }

    const state = getDeepSeekToolsState(profile);
    const searchKeys = readDeepSeekKeys(state.search.websearch_deepseek_key);
    let changed = false;
    if (searchChanged && (draft.search
      ? !state.searchEnabled
      : state.search.web_search === true && state.search.websearch_provider === 'deepseek')) {
      profile.provider_settings = draft.search
        ? {
            ...state.search,
            web_search: true,
            websearch_provider: 'deepseek',
            websearch_deepseek_key: searchKeys.length ? searchKeys : keys,
          }
        : { ...state.search, web_search: false };
      changed = true;
    }

    if (sttChanged && (draft.stt
      ? !state.sttEnabled
      : state.stt.enable === true && state.deepSeekStt)) {
      profile.provider_stt_settings = draft.stt
        ? { ...state.stt, enable: true, provider_id: await ensureSpeechProvider(state, keys[0]) }
        : { ...state.stt, enable: false };
      changed = true;
    }

    if (changed) {
      const result = await configProfileApi.update('default', profile);
      if (result.data.status !== 'ok') throw new Error('Could not save default profile');
    }
    emit('continue', draft.search || draft.stt);
  } catch {
    error.value = tm('guide.deepSeekToolsSaveFailed');
  } finally {
    saving.value = false;
    emit('update:busy', false);
  }
}
</script>
