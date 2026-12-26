<template>
  <div class="provider-models-panel" :class="{ 'provider-models-panel--select': isSelecting }">
    <div class="provider-models-toolbar d-flex justify-space-between ga-3 flex-nowrap">
      <div v-if="!isSelecting" class="provider-models-title-wrap">
        <h3 class="provider-models-title ma-0">{{ tm('models.title') }}</h3>
        <small class="provider-models-subtitle d-block">{{ tm('models.available') }} {{ availableCount }}</small>
      </div>

      <div class="provider-models-toolbar__actions d-flex ga-2">
        <v-text-field
          v-model="modelSearchProxy"
          density="compact"
          prepend-inner-icon="mdi-magnify"
          clearable
          hide-details
          variant="solo-filled"
          flat
          class="provider-models-search"
          :placeholder="tm('models.searchPlaceholder')"
        />

        <v-btn
          color="primary"
          prepend-icon="mdi-download"
          :loading="loadingModels"
          variant="tonal"
          rounded="lg"
          @click="emit('fetch-models')"
        >
          {{ isSourceModified ? tm('providerSources.saveAndFetchModels') : tm('providerSources.fetchModels') }}
        </v-btn>

        <v-btn
          color="primary"
          prepend-icon="mdi-pencil-plus"
          variant="text"
          rounded="lg"
          @click="emit('open-manual-model')"
        >
          {{ tm('models.manualAddButton') }}
        </v-btn>
      </div>
    </div>

    <slot name="before-list" />

    <div class="provider-models-sections d-flex flex-column">
      <section v-if="!isSelecting || configuredEntries.length" class="provider-models-section">
        <div class="provider-models-section__head d-flex align-center justify-space-between">
          <div class="provider-models-section__title">{{ tm('models.configured') }}</div>
          <v-chip size="x-small" variant="tonal" label>{{ configuredEntries.length }}</v-chip>
        </div>

        <div v-if="configuredEntries.length" class="provider-models-list d-flex flex-column">
          <v-tooltip
            v-for="entry in configuredEntries"
            :key="entry.provider.id"
            :disabled="isSelecting"
            location="top"
            max-width="400"
          >
            <template #activator="{ props: tooltipProps }">
              <div
                v-bind="tooltipProps"
                class="provider-model-row"
                :class="{ 'provider-model-row--selected': isSelecting && selectedModel === entry.provider.model }"
              >
                <button
                  type="button"
                  class="provider-model-row__main text-left cursor-pointer"
                  :aria-pressed="isSelecting ? selectedModel === entry.provider.model : undefined"
                  @click="isSelecting ? emit('select-model', entry.provider.model) : emit('open-provider-edit', entry.provider)"
                >
                  <div class="provider-model-row__title" :class="{ 'provider-model-row__title--mono': isSelecting }">
                    {{ isSelecting ? entry.provider.model : entry.provider.id }}
                  </div>
                  <div v-if="!isSelecting" class="provider-model-row__subtitle">{{ entry.provider.model }}</div>
                  <div class="provider-model-row__meta flex-wrap align-center">
                    <v-tooltip
                      v-for="item in capabilityBadges(entry)"
                      :key="item.key"
                      location="top"
                      max-width="320"
                    >
                      <template #activator="{ props: badgeTooltipProps }">
                        <span
                          v-bind="badgeTooltipProps"
                          class="provider-model-row__badge"
                          :class="{
                            'provider-model-row__badge--enabled': item.enabled,
                            'provider-model-row__badge--disabled': !item.enabled
                          }"
                          @click.stop
                        >
                          <v-icon size="14">{{ item.icon }}</v-icon>
                        </span>
                      </template>
                      <span>{{ item.tooltip }}</span>
                    </v-tooltip>
                    <v-tooltip
                      v-if="formatContextLimit(entry.metadata)"
                      location="top"
                      max-width="320"
                    >
                      <template #activator="{ props: contextTooltipProps }">
                        <span
                          v-bind="contextTooltipProps"
                          class="provider-model-row__badge provider-model-row__badge--text provider-model-row__badge--enabled"
                          @click.stop
                        >
                          {{ formatContextLimit(entry.metadata) }}
                        </span>
                      </template>
                      <span>{{
                        tm('models.metadata.context', {
                          tokens: formatContextLimit(entry.metadata)
                        })
                      }}</span>
                    </v-tooltip>
                  </div>
                  <v-icon
                    v-if="isSelecting && selectedModel === entry.provider.model"
                    class="provider-model-row__check"
                    icon="mdi-check"
                    color="primary"
                    size="20"
                    aria-hidden="true"
                  />
                </button>

                <div v-if="!isSelecting" class="provider-model-row__actions d-flex flex-shrink-0 align-center" @click.stop>
                  <v-switch
                    :model-value="entry.provider.enable"
                    density="compact"
                    inset
                    hide-details
                    color="primary"
                    class="provider-model-row__switch"
                    :disabled="isProviderSaving(entry.provider.id)"
                    @update:modelValue="emit('toggle-provider-enable', entry.provider, $event)"
                  ></v-switch>

                  <v-tooltip location="top">
                    <template #activator="{ props: testTooltipProps }">
                      <v-btn
                        v-bind="testTooltipProps"
                        icon="mdi-connection"
                        size="small"
                        variant="text"
                        :disabled="!entry.provider.enable || isProviderSaving(entry.provider.id)"
                        :loading="isProviderTesting(entry.provider.id)"
                        @click.stop="emit('test-provider', entry.provider)"
                      ></v-btn>
                    </template>
                    <span>{{ tm('models.testButton') }}</span>
                  </v-tooltip>
                  <v-btn
                    icon="mdi-cog-outline"
                    size="small"
                    variant="text"
                    @click.stop="emit('open-provider-edit', entry.provider)"
                  ></v-btn>
                  <v-btn
                    icon="mdi-delete-outline"
                    size="small"
                    variant="text"
                    @click.stop="emit('delete-provider', entry.provider)"
                  ></v-btn>
                </div>
              </div>
            </template>
            <div>
              <strong>{{ tm('models.tooltips.providerId') }}:</strong>
              {{ entry.provider.id }}
            </div>
            <div>
              <strong>{{ tm('models.tooltips.modelId') }}:</strong>
              {{ entry.provider.model }}
            </div>
          </v-tooltip>
        </div>

        <div v-else class="provider-models-empty">
          <v-icon size="36" color="grey-lighten-1">mdi-package-variant-closed</v-icon>
          <p>{{ tm('models.empty') }}</p>
        </div>
      </section>

      <v-divider v-if="!isSelecting || configuredEntries.length"></v-divider>

      <section class="provider-models-section provider-models-section--available">
        <div class="provider-models-section__head d-flex align-center justify-space-between">
          <div class="provider-models-section__title">{{ tm('models.available') }}</div>
          <v-chip size="x-small" variant="tonal" label>{{ availableEntries.length }}</v-chip>
        </div>

        <LoadingState v-if="loadingModels" />
        <div v-else-if="availableEntries.length" class="provider-models-list provider-models-list--available d-flex flex-column">
          <v-tooltip
            v-for="entry in availableEntries"
            :key="entry.model"
            :disabled="isSelecting"
            location="top"
            max-width="400"
          >
            <template #activator="{ props: tooltipProps }">
              <div
                v-bind="tooltipProps"
                class="provider-model-row"
                :class="{ 'provider-model-row--selected': isSelecting && selectedModel === entry.model }"
              >
                <button
                  type="button"
                  class="provider-model-row__main text-left cursor-pointer"
                  :aria-pressed="isSelecting ? selectedModel === entry.model : undefined"
                  @click="emit(isSelecting ? 'select-model' : 'add-model-provider', entry.model)"
                >
                  <div class="provider-model-row__title provider-model-row__title--mono">{{ entry.model }}</div>
                  <div class="provider-model-row__meta flex-wrap align-center">
                    <v-tooltip
                      v-for="item in capabilityBadges(entry)"
                      :key="item.key"
                      location="top"
                      max-width="320"
                    >
                      <template #activator="{ props: badgeTooltipProps }">
                        <span
                          v-bind="badgeTooltipProps"
                          class="provider-model-row__badge"
                          :class="{
                            'provider-model-row__badge--enabled': item.enabled,
                            'provider-model-row__badge--disabled': !item.enabled
                          }"
                          @click.stop
                        >
                          <v-icon size="14">{{ item.icon }}</v-icon>
                        </span>
                      </template>
                      <span>{{ item.tooltip }}</span>
                    </v-tooltip>
                    <v-tooltip
                      v-if="formatContextLimit(entry.metadata)"
                      location="top"
                      max-width="320"
                    >
                      <template #activator="{ props: contextTooltipProps }">
                        <span
                          v-bind="contextTooltipProps"
                          class="provider-model-row__badge provider-model-row__badge--text provider-model-row__badge--enabled"
                          @click.stop
                        >
                          {{ formatContextLimit(entry.metadata) }}
                        </span>
                      </template>
                      <span>{{
                        tm('models.metadata.context', {
                          tokens: formatContextLimit(entry.metadata)
                        })
                      }}</span>
                    </v-tooltip>
                  </div>
                  <v-icon
                    v-if="isSelecting && selectedModel === entry.model"
                    class="provider-model-row__check"
                    icon="mdi-check"
                    color="primary"
                    size="20"
                    aria-hidden="true"
                  />
                </button>

                <div v-if="!isSelecting" class="provider-model-row__actions d-flex flex-shrink-0 align-center">
                  <v-btn
                    icon="mdi-plus"
                    size="small"
                    variant="text"
                    color="primary"
                    @click.stop="emit('add-model-provider', entry.model)"
                  ></v-btn>
                </div>
              </div>
            </template>
            <div>
              <strong>{{ tm('models.tooltips.modelId') }}:</strong>
              {{ entry.model }}
            </div>
          </v-tooltip>
        </div>

        <div v-else class="provider-models-empty provider-models-empty--small">
          <v-icon size="36" color="grey-lighten-1">mdi-database-search-outline</v-icon>
          <p>{{ tm('models.noModelsFound') }}</p>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup>
import LoadingState from '@/components/shared/LoadingState.vue'
import { computed } from 'vue'
import { normalizeTextInput } from '@/utils/inputValue'

const props = defineProps({
  entries: {
    type: Array,
    default: () => []
  },
  availableCount: {
    type: Number,
    default: 0
  },
  modelSearch: {
    type: String,
    default: ''
  },
  selectedModel: {
    type: String,
    default: null
  },
  loadingModels: {
    type: Boolean,
    default: false
  },
  isSourceModified: {
    type: Boolean,
    default: false
  },
  supportsImageInput: {
    type: Function,
    required: true
  },
  supportsAudioInput: {
    type: Function,
    required: true
  },
  supportsToolCall: {
    type: Function,
    required: true
  },
  supportsReasoning: {
    type: Function,
    required: true
  },
  formatContextLimit: {
    type: Function,
    required: true
  },
  testingProviders: {
    type: Array,
    default: () => []
  },
  savingProviders: {
    type: Array,
    default: () => []
  },
  tm: {
    type: Function,
    required: true
  }
})

const emit = defineEmits([
  'update:modelSearch',
  'fetch-models',
  'open-manual-model',
  'open-provider-edit',
  'toggle-provider-enable',
  'test-provider',
  'delete-provider',
  'add-model-provider',
  'select-model'
])

const isSelecting = computed(() => props.selectedModel !== null)

const modelSearchProxy = computed({
  get: () => props.modelSearch,
  set: (val) => emit('update:modelSearch', normalizeTextInput(val))
})

const configuredEntries = computed(() =>
  (props.entries || []).filter((entry) => entry.type === 'configured')
)

const availableEntries = computed(() =>
  (props.entries || []).filter((entry) => entry.type === 'available')
)

const capabilityBadges = (entry) => {
  const metadata = entry?.metadata
  const provider = entry?.provider
  const modalities = Array.isArray(provider?.modalities) ? provider.modalities : []
  const isConfigured = entry?.type === 'configured'
  const hasModelMetadata = Boolean(entry?.hasModelMetadata)
  const definitions = [
    {
      key: 'image',
      icon: 'mdi-image-outline',
      supported: props.supportsImageInput(metadata),
      enabled: !isConfigured || modalities.includes('image'),
      label: props.tm('models.metadata.image')
    },
    {
      key: 'audio',
      icon: 'mdi-music-note-outline',
      supported: props.supportsAudioInput(metadata),
      enabled: !isConfigured || modalities.includes('audio'),
      label: props.tm('models.metadata.audio')
    },
    {
      key: 'tool_use',
      icon: 'mdi-wrench-outline',
      supported: props.supportsToolCall(metadata),
      enabled: !isConfigured || modalities.includes('tool_use'),
      label: props.tm('models.metadata.toolUse')
    },
    {
      key: 'reasoning',
      icon: 'mdi-brain',
      supported: props.supportsReasoning(metadata),
      enabled: props.supportsReasoning(metadata),
      label: props.tm('models.metadata.reasoning')
    }
  ]

  return definitions
    .filter((item) => item.supported || (isConfigured && item.enabled))
    .map((item) => {
      const enabled = !isConfigured || !hasModelMetadata || item.enabled
      let tooltip = props.tm('models.metadata.available', {
        capability: item.label
      })
      if (isConfigured) {
        tooltip = enabled
          ? props.tm('models.metadata.enabled', { capability: item.label })
          : props.tm('models.metadata.supportedDisabled', {
              capability: item.label
            })
      }
      return {
        key: item.key,
        icon: item.icon,
        enabled,
        tooltip
      }
    })
}

const isProviderTesting = (providerId) => props.testingProviders.includes(providerId)
const isProviderSaving = (providerId) => props.savingProviders.includes(providerId)
</script>

<style lang="scss" scoped>
.provider-models-panel {
  container: provider-models / inline-size;
  display: grid;
  gap: var(--astrbot-space-4-5);
}

.provider-models-panel--select {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
}

.provider-models-panel--select > :not(.provider-models-sections) {
  flex-shrink: 0;
}

.provider-models-panel--select .provider-models-sections {
  min-height: 0;
  overflow-y: auto;
}

.provider-models-toolbar {
  align-items: center;
}

.provider-models-title {
  font-size: var(--astrbot-font-size-lg);
  font-weight: 650;
  line-height: 1.3;
}

.provider-models-title-wrap {
  min-width: 0;
  flex-shrink: 0;
}

.provider-models-subtitle {
  margin-top: var(--astrbot-space-1);
  color: rgba(var(--v-theme-on-surface), 0.56);
  font-size: var(--astrbot-font-size-sm);
}

.provider-models-toolbar__actions {
  align-items: center;
  flex: 1;
  min-width: 0;
  justify-content: flex-end;
  flex-wrap: nowrap;
}

.provider-models-search {
  flex: 0 1 240px;
  min-width: 180px;
  max-width: 260px;
}

.provider-models-section {
  padding: var(--astrbot-space-1) 0;
}

.provider-models-section--available {
  padding-top: var(--astrbot-space-5-5);
}

.provider-models-section__head {
  gap: var(--astrbot-space-2);
  margin-bottom: var(--astrbot-space-3);
}

.provider-models-section__title {
  font-size: var(--astrbot-font-size-body);
  font-weight: 650;
}

.provider-models-list {
  gap: var(--astrbot-space-2);
}

.provider-models-list--available {
  max-height: min(420px, 52vh);
  overflow-y: auto;
  padding-right: var(--astrbot-space-1);
}

.provider-model-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--astrbot-space-3);
  padding: var(--astrbot-space-3-5) var(--astrbot-space-4);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.07);
  border-radius: var(--astrbot-radius-lg);
  background: rgba(var(--v-theme-on-surface), 0.025);
}

.provider-model-row:hover {
  border-color: rgba(var(--v-theme-primary), 0.22);
}

.provider-model-row--selected,
.provider-model-row--selected:hover {
  border-color: rgba(var(--v-theme-primary), 0.5);
}

.provider-models-panel--select .provider-model-row {
  padding: 0;
}

.provider-models-panel--select .provider-model-row__main {
  position: relative;
  padding: var(--astrbot-space-3-5) var(--astrbot-space-4);
  padding-inline-end: 44px;
}

.provider-models-panel--select .provider-model-row__meta:empty {
  display: none;
}

.provider-model-row__check {
  position: absolute;
  inset-inline-end: 16px;
  top: 50%;
  transform: translateY(-50%);
}

.provider-models-panel--select .provider-models-list--available {
  max-height: none;
  overflow: visible;
  padding-right: 0;
}

.provider-models-panel--select .provider-models-section--available:first-child {
  padding-top: var(--astrbot-space-1);
}

.provider-model-row__main {
  flex: 1;
  min-width: 0;
  border: 0;
  background: none;
  color: inherit;
  padding: 0;
}

.provider-model-row__title {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-semibold);
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.provider-model-row__title--mono {
  font-family:
    ui-monospace,
    SFMono-Regular,
    Menlo,
    Monaco,
    Consolas,
    "Liberation Mono",
    "Courier New",
    monospace;
}

.provider-model-row__subtitle {
  margin-top: var(--astrbot-space-1);
  color: rgba(var(--v-theme-on-surface), 0.56);
  font-size: var(--astrbot-font-size-sm);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.provider-model-row__meta {
  display: flex;
  gap: var(--astrbot-space-1-5);
  margin-top: var(--astrbot-space-2);
}

.provider-model-row__badge {
  width: 24px;
  height: 24px;
  border-radius: var(--astrbot-radius-pill);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.provider-model-row__badge--enabled {
  background: var(--astrbot-color-hover);
  color: rgba(var(--v-theme-on-surface), 0.72);
}

.provider-model-row__badge--disabled {
  background: rgba(var(--v-theme-on-surface), 0.04);
  color: rgba(var(--v-theme-on-surface), 0.34);
}

.provider-model-row__badge--text {
  width: auto;
  padding: 0 var(--astrbot-space-2);
  font-size: var(--astrbot-font-size-xs);
  font-weight: var(--astrbot-weight-semibold);
}

.provider-model-row__actions {
  gap: var(--astrbot-space-0-5);
}

.provider-model-row__switch {
  margin-right: var(--astrbot-space-0-5);
}

.provider-models-empty {
  min-height: 160px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--astrbot-space-3);
  color: rgba(var(--v-theme-on-surface), 0.56);
  text-align: center;
  font-size: var(--astrbot-font-size-md);
}

.provider-models-empty--small {
  min-height: 80px;
}

@container provider-models (max-width: 760px) {
  .provider-models-toolbar {
    align-items: stretch;
    flex-direction: column;
  }

  .provider-models-title-wrap {
    flex-shrink: 1;
  }

  .provider-models-toolbar__actions {
    align-items: stretch;
    justify-content: stretch;
    flex-wrap: wrap;
  }

  .provider-models-search {
    flex: 1 1 200px;
    min-width: 0;
    max-width: none;
  }

  .provider-models-toolbar__actions :deep(.v-btn) {
    flex: 0 1 auto;
    min-width: 0;
  }

  .provider-models-toolbar__actions :deep(.v-btn__content) {
    white-space: normal;
  }
}

@container provider-models (max-width: 600px) {
  .provider-models-panel:not(.provider-models-panel--select) .provider-model-row {
    align-items: stretch;
    flex-direction: column;
    gap: var(--astrbot-space-2-5);
    padding: var(--astrbot-space-3-5);
  }

  .provider-model-row__actions {
    align-self: flex-end;
    flex-wrap: wrap;
    justify-content: flex-end;
  }
}

@container provider-models (max-width: 480px) {
  .provider-models-search {
    flex-basis: 100%;
  }

  .provider-models-toolbar__actions :deep(.v-btn) {
    flex: 1 1 120px;
    height: auto;
    min-height: 36px;
    padding-block: var(--astrbot-space-2);
  }
}
</style>
