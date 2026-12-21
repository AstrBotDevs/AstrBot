<template>
  <div class="onboarding-model">
    <v-btn
      v-if="selectedProviderSource"
      class="model-step onboarding-action-card"
      prepend-icon="mdi-pencil-outline"
      variant="text"
      rounded="lg"
      :disabled="disabled || loadingModels"
      @click="configureSource()"
    >
      {{ t('guide.editProviderStep') }}
      <small>{{ selectedProviderSource.id }}</small>
    </v-btn>
    <ProviderSourceDialog
      v-else
      :source-types="availableSourceTypes"
      :tm="tm"
      @select="configureSource"
    >
      <template #activator="{ props: activatorProps }">
        <v-btn
          v-bind="activatorProps"
          class="model-step onboarding-action-card"
          prepend-icon="mdi-plus"
          variant="text"
          rounded="lg"
          :loading="initializing"
          :disabled="disabled || loadingModels || !availableSourceTypes.length"
        >
          {{ t('guide.addProviderStep') }}
        </v-btn>
      </template>
    </ProviderSourceDialog>

    <v-dialog
      v-model="modelOpen"
      max-width="640"
      max-height="min(540px, 78dvh)"
      scrollable
      :aria-label="t('guide.chooseModelStep')"
    >
      <template #activator="{ props: activatorProps }">
        <v-btn
          v-bind="activatorProps"
          class="model-step onboarding-action-card"
          prepend-icon="mdi-format-list-bulleted"
          variant="text"
          rounded="lg"
          :disabled="disabled || initializing || !selectedProviderSource"
        >
          {{ t('guide.chooseModelStep') }}
          <small v-if="model">{{ model }}</small>
        </v-btn>
      </template>
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ t('guide.chooseModelStep') }}</v-card-title>
        <v-card-text class="model-picker-body">
          <ProviderModelsPanel
            v-model:model-search="modelSearch"
            :entries="visibleModelEntries"
            :selected-model="editingManualModel ? '' : (modelDraft || '')"
            :loading-models="loadingModels"
            :supports-image-input="supportsImageInput"
            :supports-audio-input="supportsAudioInput"
            :supports-tool-call="supportsToolCall"
            :supports-reasoning="supportsReasoning"
            :format-context-limit="formatContextLimit"
            :tm="tm"
            @fetch-models="fetchAvailableModels"
            @open-manual-model="editingManualModel = true"
            @select-model="modelDraft = $event; editingManualModel = false"
          >
            <template #before-list>
              <v-text-field
                v-if="editingManualModel"
                v-model="modelDraft"
                :label="tm('models.manualDialogModelLabel')"
                variant="outlined"
                density="compact"
                hide-details
                autofocus
                clearable
              />
              <p v-if="modelListMessage" class="text-body-2" role="status">{{ modelListMessage }}</p>
            </template>
          </ProviderModelsPanel>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="modelOpen = false">{{ common('cancel') }}</v-btn>
          <v-btn
            color="primary"
            variant="tonal"
            :disabled="!modelDraft?.trim()"
            @click="model = modelDraft?.trim() || ''; modelOpen = false; nextTick(test)"
          >
            {{ common('save') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <div
      class="model-step onboarding-action-card model-test-card rounded-lg"
      :class="{ 'onboarding-action-card--disabled': !model || disabled }"
    >
      <span v-if="testPassed" class="model-test-result d-inline-flex align-center ga-2" role="status">
        <v-icon icon="mdi-check-circle-outline" color="success" size="18" aria-hidden="true" />
        <span>{{ t('guide.testModelStep') }}</span>
        <span class="d-sr-only">{{ t('guide.testSuccess') }}</span>
      </span>
      <v-btn
        v-else
        class="model-test-trigger"
        variant="text"
        rounded="lg"
        :disabled="disabled || !model || testing"
        :aria-busy="testing"
        @click="test"
      >
        <template #prepend>
          <v-progress-circular v-if="testing" indeterminate :size="18" :width="2" aria-hidden="true" />
          <v-icon v-else icon="mdi-connection" />
        </template>
        {{ t('guide.testModelStep') }}
      </v-btn>
      <v-btn
        v-if="testPassed || testMessage"
        color="primary"
        variant="tonal"
        size="small"
        class="model-continue"
        :loading="disabled && !testing"
        :disabled="disabled"
        @click="emit('continue')"
      >
        {{ t('guide.saveContinue') }}
      </v-btn>
    </div>

    <p v-if="testMessage" class="model-feedback" role="status">
      <v-icon icon="mdi-alert-circle-outline" color="error" size="16" />
      <span>{{ testMessage }}</span>
    </p>
    <p v-if="saveError" class="model-feedback" role="alert">
      <v-icon icon="mdi-alert-circle-outline" color="error" size="16" />
      <span>{{ saveError }}</span>
    </p>

    <v-btn variant="text" size="small" class="model-skip" :disabled="disabled" @click="emit('skip')">
      {{ t('guide.skipStep') }}
    </v-btn>
    <v-btn v-if="!initializing && !availableSourceTypes.length" variant="text" size="small" @click="loadConfig">
      {{ t('guide.retry') }}
    </v-btn>

    <v-dialog
      v-model="sourceOpen"
      scrollable
      max-width="640"
      :persistent="savingSource"
      :aria-label="sourceDialogTitle"
    >
      <v-card v-if="sourceDraft">
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ sourceDialogTitle }}</v-card-title>
        <v-card-text class="config-form">
          <v-alert v-if="sourceError" type="error" variant="tonal" density="compact" role="alert">
            {{ sourceError }}
          </v-alert>
          <div :inert="savingSource">
            <AstrBotConfig
              :key="sourceDraft.id"
              :iterable="sourceDraft"
              :metadata="sourceFormSchema"
              metadata-key="provider"
              :is-editing="true"
            />
          </div>
        </v-card-text>
        <v-card-actions class="source-dialog-actions">
          <ProviderSourceDialog
            v-if="selectedProviderSource"
            :source-types="availableSourceTypes"
            :tm="tm"
            @select="configureSource"
          >
            <template #activator="{ props: activatorProps }">
              <v-btn
                v-bind="activatorProps"
                prepend-icon="mdi-swap-horizontal"
                variant="text"
                :disabled="savingSource || !availableSourceTypes.length"
              >
                {{ t('guide.switchProvider') }}
              </v-btn>
            </template>
          </ProviderSourceDialog>
          <v-spacer />
          <v-btn variant="text" :disabled="savingSource" @click="sourceOpen = false">
            {{ common('cancel') }}
          </v-btn>
          <v-btn color="primary" variant="tonal" :loading="savingSource" @click="saveSource">
            {{ common('save') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { configProfileApi, providerApi } from '@/api/v1';
import { useModuleI18n } from '@/i18n/composables';
import { useProviderSources } from '@/composables/useProviderSources';
import ProviderModelsPanel from '@/components/provider/ProviderModelsPanel.vue';
import ProviderSourceDialog from '@/components/provider/ProviderSourceDialog.vue';
import AstrBotConfig from '@/components/shared/AstrBotConfig.vue';

defineProps<{ disabled?: boolean }>();
const emit = defineEmits<{ 'update:busy': [value: boolean]; skip: []; continue: [] }>();
const { tm } = useModuleI18n('features/provider');
const { tm: t } = useModuleI18n('features/welcome');
const { tm: common } = useModuleI18n('core/common');

const sourceOpen = ref(false);
const sourceDraft = ref<Record<string, any>>();
const sourceError = ref('');
const savingSource = ref(false);
const loadingDefault = ref(false);
const modelOpen = ref(false);
const modelDraft = ref<string | null>('');
const editingManualModel = ref(false);
const model = ref('');
const modelListMessage = ref('');
const testing = ref(false);
const testPassed = ref(false);
const testMessage = ref('');
const saveError = ref('');

const {
  availableSourceTypes, displayedProviderSources, providerSources, selectedProviderSource,
  loadingSources, loadingModels, sourceProviders, providers, providerSourceSchema,
  modelSearch, mergedModelEntries, filteredMergedModelEntries,
  supportsImageInput, supportsAudioInput, supportsToolCall, supportsReasoning, formatContextLimit,
  addProviderSource, selectProviderSource,
  fetchAvailableModels, buildModelProviderConfig, loadConfig,
} = useProviderSources({
  defaultTab: 'chat_completion',
  tm: (key, params) => tm(key, params as Record<string, string | number>),
  showMessage: (message, color) => { modelListMessage.value = color === 'error' ? message : ''; },
});

const initializing = computed(() => loadingSources.value || loadingDefault.value);
const sourceDialogTitle = computed(() =>
  t(sourceDraft.value?.id && sourceDraft.value.id === selectedProviderSource.value?.id
    ? 'guide.editProviderStep' : 'guide.configureProvider'),
);
const existingSources = computed(() => displayedProviderSources.value.filter(
  source => source.id && !source.isPlaceholder && source.enable !== false,
));
const sourceFormSchema = computed(() => {
  const section = providerSourceSchema.value.provider;
  if (!section) return {};
  return {
    provider: {
      ...section,
      items: {
        ...section.items,
        id: { invisible: true },
        enable: { invisible: true },
        provider: { invisible: true },
      },
    },
  };
});
const visibleModelEntries = computed(() => {
  const seen = new Set<string>();
  return filteredMergedModelEntries.value.filter(entry => {
    const name = entry.type === 'configured' ? entry.provider?.model : entry.model;
    if (!name || seen.has(name)) return false;
    seen.add(name);
    return true;
  });
});

let initialized = false;
watch(loadingSources, async (loading, _, onCleanup) => {
  if (loading || initialized || !existingSources.value.length) return;
  initialized = true;
  loadingDefault.value = true;
  let active = true;
  onCleanup(() => { active = false; });
  try {
    const profile = await configProfileApi.get('default');
    if (!active) return;
    const config = profile.data.data?.config as Record<string, any> | undefined;
    const defaultId = config?.agent?.config?.model?.provider_id ||
      config?.agent_runner?.config?.model?.provider_id;
    const existing = providers.value.filter(provider => provider.enable !== false && provider.model &&
      existingSources.value.some(source => source.id === provider.provider_source_id));
    const preferred = existing.find(provider => provider.id === defaultId) || existing[0];
    selectProviderSource(existingSources.value.find(source => source.id === preferred?.provider_source_id)
      || existingSources.value[0]);
    model.value = preferred?.model || '';
  } catch {
    if (active) selectProviderSource(existingSources.value[0]);
  } finally {
    loadingDefault.value = false;
  }
  if (active && selectedProviderSource.value) void fetchAvailableModels();
});

watch([savingSource, testing], ([saving, checking]) => emit('update:busy', saving || checking));
watch(loadingModels, loading => {
  if (loading) modelListMessage.value = '';
}, { flush: 'sync' });
watch(modelOpen, open => {
  if (!open) return;
  modelDraft.value = model.value;
  modelSearch.value = '';
  editingManualModel.value = Boolean(model.value) && !mergedModelEntries.value.some(entry =>
    (entry.type === 'configured' ? entry.provider?.model : entry.model) === model.value,
  );
});
watch([selectedProviderSource, model], () => {
  testPassed.value = false;
  testMessage.value = '';
  saveError.value = '';
});

function configureSource(choice?: string) {
  sourceDraft.value = choice
    ? addProviderSource(choice, { draftOnly: true })
    : JSON.parse(JSON.stringify(selectedProviderSource.value));
  if (!sourceDraft.value) return;
  sourceError.value = '';
  sourceOpen.value = true;
}

async function saveSource() {
  const draft = sourceDraft.value;
  if (!draft || savingSource.value) return;
  savingSource.value = true;
  sourceError.value = '';
  try {
    const result = await providerApi.upsertSource(draft.id, draft);
    if (result.data.status !== 'ok') {
      throw new Error(result.data.message || tm('providerSources.saveError'));
    }
    if (selectedProviderSource.value?.id !== draft.id) {
      model.value = providers.value.find(provider =>
        provider.provider_source_id === draft.id && provider.enable !== false)?.model || '';
    }
    providerSources.value = [...providerSources.value.filter(source => source.id !== draft.id), draft];
    selectProviderSource(draft);
    sourceOpen.value = false;
    void fetchAvailableModels();
  } catch (cause: any) {
    sourceError.value = cause?.response?.data?.message || cause?.message || tm('providerSources.saveError');
  } finally {
    savingSource.value = false;
  }
}

async function save(assignDefault = false) {
  if (!selectedProviderSource.value || !model.value) return;
  saveError.value = '';
  try {
    const config = buildModelProviderConfig(model.value);
    if (!config) return;
    const existing = sourceProviders.value.find(provider => provider.model === model.value);
    const providerId = String(existing?.id || config.id);
    if (!existing || existing.enable === false) {
      const savedConfig = existing ? { ...existing, enable: true } : config;
      const result = existing
        ? await providerApi.update(providerId, savedConfig)
        : await providerApi.createInSource(String(config.provider_source_id), savedConfig);
      if (result.data.status !== 'ok') {
        throw new Error(result.data.message || tm('providerSources.saveError'));
      }
      providers.value = [...providers.value.filter(provider => provider.id !== providerId), savedConfig];
    }

    if (assignDefault) {
      const profile = await configProfileApi.get('default');
      if (profile.data.status !== 'ok') {
        throw new Error(profile.data.message || t('onboard.providerLoadFailed'));
      }
      const profileConfig = profile.data.data?.config as Record<string, any> | undefined;
      const usesAstrBot = profileConfig?.agent
        ? profileConfig.agent.runtime === 'astrbot'
        : profileConfig?.agent_runner?.runner_type === 'local';
      const defaultModel = (profileConfig?.agent || profileConfig?.agent_runner)?.config?.model;
      if (profileConfig && usesAstrBot && defaultModel && !defaultModel.provider_id) {
        defaultModel.provider_id = providerId;
        const result = await configProfileApi.update('default', profileConfig);
        if (result.data.status !== 'ok') {
          throw new Error(result.data.message || t('onboard.providerUpdateFailed'));
        }
      }
    }
    return { providerId, modelName: model.value };
  } catch (cause: any) {
    saveError.value = cause?.response?.data?.message || cause?.message || tm('providerSources.saveError');
  }
}

async function test() {
  if (testing.value) return;
  testing.value = true;
  testPassed.value = false;
  testMessage.value = '';
  try {
    const saved = await save();
    if (!saved) {
      testMessage.value = saveError.value || t('guide.testFailed');
      saveError.value = '';
      return;
    }
    const response = await providerApi.test(saved.providerId);
    testPassed.value = response.data.status === 'ok' && response.data.data?.status === 'available';
    if (!testPassed.value) {
      testMessage.value = response.data.data?.error || response.data.message || t('guide.testFailed');
    }
  } catch (cause: any) {
    testMessage.value = cause?.response?.data?.message || cause?.message || t('guide.testFailed');
  } finally {
    testing.value = false;
  }
}

defineExpose({ save });
</script>

<style lang="scss" scoped>
@use "./onboardingActionCard";
@use "@/styles/config-form";

.onboarding-model {
  display: grid;
  justify-items: start;
  gap: var(--astrbot-space-2);
  width: min(100%, 280px);
  margin-top: var(--astrbot-space-1);
}

.model-picker-body {
  display: flex;
  min-height: 0;
}

.source-dialog-actions {
  flex-wrap: wrap;
}

.model-feedback {
  display: flex;
  align-items: flex-start;
  gap: var(--astrbot-space-2);
  padding-inline: var(--astrbot-space-3);
  font-size: var(--astrbot-font-size-md);
  overflow-wrap: anywhere;
}

.model-feedback .v-icon {
  flex-shrink: 0;
  margin-top: var(--astrbot-space-0-5);
}

.model-test-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0;
}

.model-test-result {
  padding-inline: var(--astrbot-space-3-5);
  font-size: 0.875rem;
}

.model-test-trigger.v-btn {
  align-self: stretch;
  height: auto;
  flex: 1 1 auto;
  min-width: 0;
  justify-content: flex-start;
  padding-inline: var(--astrbot-space-3-5);
  color: inherit;
  font-weight: inherit;
}

.model-test-trigger :deep(.v-btn__content) {
  white-space: normal;
  text-align: start;
}

.model-test-trigger.v-btn--disabled {
  opacity: 1;
}

.model-continue {
  flex-shrink: 0;
  margin-inline-end: var(--astrbot-space-2);
}

.model-test-trigger,
.model-skip,
.model-continue {
  text-transform: none;
  letter-spacing: 0;
}
</style>
