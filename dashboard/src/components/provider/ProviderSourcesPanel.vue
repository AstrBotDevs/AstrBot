<template>
  <div class="provider-sources-panel d-flex flex-column">
    <div class="provider-sources-head d-flex justify-space-between">
      <div class="provider-sources-head__copy">
        <h3 class="provider-sources-title">{{ title || tm('providerSources.title') }}</h3>
      </div>

      <div class="provider-sources-controls d-flex align-center ga-2">
        <div class="provider-sources-mobile-select">
          <v-select
            :model-value="selectedSourceValue"
            :items="sourceOptions"
            item-title="title"
            item-value="value"
            density="compact"
            variant="solo-filled"
            flat
            hide-details
            :placeholder="selectHint || tm('providerSources.selectHint')"
            @update:model-value="selectSourceByValue"
        >
            <template #selection="{ item }">
              <div class="provider-source-select-value d-inline-flex align-center ga-2">
                <v-avatar size="22" rounded="lg" class="provider-source-avatar">
                  <v-img
                    v-if="item.raw.source?.provider"
                    :src="resolveSourceIcon(item.raw.source)"
                    :class="{ 'provider-icon--monochrome': isMonochromeSourceIcon(item.raw.source) }"
                    alt="provider logo"
                    cover
                  ></v-img>
                  <v-icon v-else size="14">mdi-creation</v-icon>
                </v-avatar>
                <span>{{ item.raw.title }}</span>
              </div>
            </template>

            <template #item="{ props: itemProps, item }">
              <v-list-item
                v-bind="itemProps"
                :subtitle="item.raw.subtitle"
              >
                <template #prepend>
                  <v-avatar size="24" rounded="lg" class="provider-source-avatar me-2">
                    <v-img
                      v-if="item.raw.source?.provider"
                      :src="resolveSourceIcon(item.raw.source)"
                      :class="{ 'provider-icon--monochrome': isMonochromeSourceIcon(item.raw.source) }"
                      alt="provider logo"
                      cover
                    ></v-img>
                    <v-icon v-else size="14">mdi-creation</v-icon>
                  </v-avatar>
                </template>
              </v-list-item>
            </template>
          </v-select>
        </div>

        <v-btn
          v-if="canDeleteSelectedSource"
          class="provider-sources-mobile-delete"
          icon="mdi-delete-outline"
          variant="text"
          size="small"
          color="error"
          :aria-label="deleteLabel || tm('providerSources.delete')"
          :title="deleteLabel || tm('providerSources.delete')"
          @click.stop="deleteSelectedSource"
        ></v-btn>

        <ProviderSourceDialog
          :source-types="availableSourceTypes"
          :tm="tm"
          @select="emitAddSource"
        />
      </div>

      <v-progress-linear
        v-if="loading"
        class="provider-sources-progress"
        color="primary"
        height="2"
        indeterminate
      />
    </div>

    <div v-if="displayedProviderSources.length > 0" class="provider-sources-list">
      <button
        v-for="source in displayedProviderSources"
        :key="source.isPlaceholder ? `template-${source.templateKey}` : source.id"
        type="button"
        :class="[
          'provider-source-item',
          {
            'provider-source-item--active': isActive(source)
          }
        ]"
        @click="emitSelectSource(source)"
      >
        <v-avatar size="28" rounded="lg" class="provider-source-item__avatar provider-source-avatar">
          <v-img
            v-if="source?.provider"
            :src="resolveSourceIcon(source)"
            :class="{ 'provider-icon--monochrome': isMonochromeSourceIcon(source) }"
            alt="provider logo"
            cover
          ></v-img>
          <v-icon v-else size="16">mdi-creation</v-icon>
        </v-avatar>

        <div class="provider-source-item__content">
          <div class="provider-source-item__title text-truncate">
            {{ getSourceDisplayName(source) }}
          </div>
          <div class="provider-source-item__subtitle text-truncate">
            {{ source.api_base || sourceBadge(source) }}
          </div>
        </div>

        <div class="provider-source-item__actions">
          <v-btn
            v-if="!source.isPlaceholder"
            icon="mdi-delete-outline"
            variant="text"
            size="small"
            :aria-label="deleteLabel || tm('providerSources.delete')"
            :title="deleteLabel || tm('providerSources.delete')"
            @click.stop="emitDeleteSource(source)"
          ></v-btn>
        </div>
      </button>
    </div>

    <div v-else-if="!loading" class="provider-sources-empty d-flex flex-column align-center justify-center ga-3">
      <v-icon size="44" color="grey-lighten-1">mdi-api-off</v-icon>
      <p class="provider-sources-empty__text">
        {{ emptyText || tm('providerSources.empty') }}
      </p>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import ProviderSourceDialog from '@/components/provider/ProviderSourceDialog.vue'

const props = defineProps({
  displayedProviderSources: {
    type: Array,
    default: () => []
  },
  selectedProviderSource: {
    type: Object,
    default: null
  },
  availableSourceTypes: {
    type: Array,
    default: () => []
  },
  title: {
    type: String,
    default: ''
  },
  emptyText: {
    type: String,
    default: ''
  },
  selectHint: {
    type: String,
    default: ''
  },
  deleteLabel: {
    type: String,
    default: ''
  },
  loading: {
    type: Boolean,
    default: false
  },
  tm: {
    type: Function,
    required: true
  },
  resolveSourceIcon: {
    type: Function,
    required: true
  },
  isMonochromeSourceIcon: {
    type: Function,
    required: true
  },
  getSourceDisplayName: {
    type: Function,
    required: true
  }
})

const emit = defineEmits([
  'add-provider-source',
  'select-provider-source',
  'delete-provider-source'
])

const selectedId = computed(() => props.selectedProviderSource?.id || null)
const canDeleteSelectedSource = computed(() =>
  Boolean(props.selectedProviderSource && !props.selectedProviderSource.isPlaceholder)
)

const isActive = (source) => {
  if (source.isPlaceholder) return false
  return selectedId.value !== null && selectedId.value === source.id
}

const sourceBadge = (source) => source.provider || source.templateKey || 'source'

const sourceValue = (source) => (
  source.isPlaceholder ? `template:${source.templateKey}` : `source:${source.id}`
)

const sourceOptions = computed(() =>
  props.displayedProviderSources.map((source) => ({
    title: props.getSourceDisplayName(source),
    subtitle: source.api_base || sourceBadge(source),
    value: sourceValue(source),
    source
  }))
)

const selectedSourceValue = computed(() => {
  if (!props.selectedProviderSource) return null
  return sourceValue(props.selectedProviderSource)
})

const emitAddSource = (type) => emit('add-provider-source', type)
const emitSelectSource = (source) => emit('select-provider-source', source)
const emitDeleteSource = (source) => emit('delete-provider-source', source)

const deleteSelectedSource = () => {
  if (canDeleteSelectedSource.value) {
    emitDeleteSource(props.selectedProviderSource)
  }
}

const selectSourceByValue = (value) => {
  const option = sourceOptions.value.find((item) => item.value === value)
  if (option?.source) {
    emitSelectSource(option.source)
  }
}
</script>

<style lang="scss" scoped>
.provider-sources-panel {
  height: 100%;
  min-height: 0;
  overflow: hidden;
}

.provider-sources-head {
  align-items: center;
  flex: 0 0 auto;
  gap: var(--astrbot-space-3);
  padding: var(--astrbot-space-6) var(--astrbot-space-5) var(--astrbot-space-4);
  position: relative;
}

.provider-sources-progress {
  bottom: 0;
  left: 0;
  position: absolute;
  right: 0;
}

.provider-sources-head__copy {
  min-width: 0;
}

.provider-sources-controls {
  min-width: 0;
}

.provider-sources-title {
  margin: 0;
  font-size: var(--astrbot-font-size-body);
  font-weight: 650;
  line-height: 1.3;
}

.provider-sources-mobile {
  padding: var(--astrbot-space-2) var(--astrbot-space-5) var(--astrbot-space-4);
}

.provider-sources-mobile-select {
  display: none;
  min-width: 0;
  flex: 1;
}

.provider-sources-mobile-delete {
  display: none;
  flex-shrink: 0;
}

.provider-source-select-value {
  min-width: 0;
}

.provider-source-select-value span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.provider-sources-list {
  flex: 1;
  min-height: 0;
  overscroll-behavior: contain;
  overflow-y: auto;
  padding: var(--astrbot-space-1-5) var(--astrbot-space-3) var(--astrbot-space-4);
  display: flex;
  flex-direction: column;
  gap: var(--astrbot-space-1);
}

.provider-source-item {
  width: 100%;
  border: 1px solid transparent;
  border-radius: var(--astrbot-radius-lg);
  background: transparent;
  color: inherit;
  display: flex;
  align-items: center;
  gap: var(--astrbot-space-2-5);
  padding: var(--astrbot-space-3);
  cursor: pointer;
  text-align: left;
}

.provider-source-item:hover {
  background: rgba(var(--v-theme-on-surface), 0.05);
}

.provider-source-item--active {
  background: rgba(var(--v-theme-primary), 0.08);
  border-color: rgba(var(--v-theme-primary), 0.2);
}

.provider-source-item:focus-visible {
  outline: 2px solid var(--astrbot-color-primary);
  outline-offset: 2px;
}

.provider-source-avatar {
  background: transparent !important;
}

.provider-source-item__content {
  min-width: 0;
  flex: 1;
}

.provider-source-item__title {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-semibold);
}

.provider-source-item__subtitle {
  margin-top: var(--astrbot-space-1);
  color: rgba(var(--v-theme-on-surface), 0.54);
  font-size: var(--astrbot-font-size-sm);
  line-height: 1.4;
}

.provider-source-item__actions {
  opacity: 0;
}

.provider-source-item:hover .provider-source-item__actions,
.provider-source-item:focus-within .provider-source-item__actions,
.provider-source-item--active .provider-source-item__actions {
  opacity: 1;
}

.provider-sources-empty {
  flex: 1;
  padding: var(--astrbot-space-6);
  text-align: center;
}

.provider-sources-empty__text {
  margin: 0;
  color: rgba(var(--v-theme-on-surface), 0.56);
  font-size: var(--astrbot-font-size-md);
}

@container provider-workbench (max-width: 960px) {
  .provider-sources-panel {
    height: auto;
  }

  .provider-sources-head {
    padding: var(--astrbot-space-4) var(--astrbot-space-6);
    gap: var(--astrbot-space-5);
  }

  .provider-sources-mobile-select {
    display: block;
  }

  .provider-sources-mobile-delete {
    display: inline-flex;
  }

  .provider-sources-controls {
    flex: 1;
  }

  .provider-sources-list {
    display: none;
  }

  .provider-sources-empty {
    min-height: 160px;
  }
}

@container provider-workbench (max-width: 600px) {
  .provider-sources-head {
    padding: var(--astrbot-space-3-5) var(--astrbot-space-5);
    flex-direction: column;
    align-items: stretch;
    gap: var(--astrbot-space-2-5);
  }

  .provider-sources-controls :deep(.v-btn) {
    min-width: max-content;
  }
}
</style>
