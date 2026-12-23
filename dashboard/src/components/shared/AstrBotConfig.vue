<script setup>
import { LazyMonacoEditor as VueMonacoEditor } from '@/components/shared/LazyMonacoEditor';
import { ref, computed, watch } from 'vue'
import ConfigItemRenderer from './ConfigItemRenderer.vue'
import ConfigFieldRow from './ConfigFieldRow.vue'
import ConfigFieldDivider from './ConfigFieldDivider.vue'
import ConfigDefaultReset from './ConfigDefaultReset.vue'
import TemplateListEditor from './TemplateListEditor.vue'
import { useI18n, useModuleI18n } from '@/i18n/composables'
import { useConfigTextResolver } from '@/composables/useConfigTextResolver'
import { useToast } from '@/utils/toast'
import { FOLD_STATE_PREFIX, readFoldState, writeFoldState } from '@/utils/configFoldState.mjs'
import { providerApi } from '@/api/v1'

const props = defineProps({
  metadata: {
    type: Object,
    required: true
  },
  iterable: {
    type: Object,
    required: true
  },
  metadataKey: {
    type: String,
    required: true
  },
  pluginName: {
    type: String,
    default: ''
  },
  pluginI18n: {
    type: Object,
    default: () => ({})
  },
  pathPrefix: {
    type: String,
    default: ''
  },
  isEditing: {
    type: Boolean,
    default: false
  },
  enableDefaultReset: {
    type: Boolean,
    default: false
  },
  fieldLinks: {
    type: Object,
    default: () => ({})
  },
  // Opt-in: only the plugin config editor turns group folding on. Provider and
  // platform editors share this component and keep their flat rendering.
  foldable: {
    type: Boolean,
    default: false
  },
  // The plugin config dialog already names the config in its title, so the root
  // section header (which only repeats that name) is suppressed there.
  showSectionHeader: {
    type: Boolean,
    default: true
  }
})

const { t } = useI18n()
const { getRaw } = useModuleI18n('features/config-metadata')
const { translateIfKey, resolveConfigText } = useConfigTextResolver(props)
const currentConfigPath = computed(() => props.pathPrefix || props.metadataKey)

const filteredIterable = computed(() => {
  if (!props.iterable) return {}
  const { hint, ...rest } = props.iterable
  const items = Object.entries(props.metadata[props.metadataKey]?.items || {})
  for (const [itemKey, item] of items) {
    if (item.omit_when_empty && (itemKey in rest || shouldShowItem(item, itemKey))) {
      delete rest[itemKey]
      rest[itemKey] = props.iterable[itemKey]
    }
  }
  for (const [itemKey, item] of items) {
    if (itemKey in rest && item.render_type === 'inline' && !item.invisible && shouldShowItem(item, itemKey)) {
      for (const key of Object.values(item.inline_fields_after || {})) {
        delete rest[key]
      }
    }
  }
  return rest
})

const providerHint = computed(() => {
  const hint = props.iterable?.hint
  if (typeof hint !== 'string' || !hint) return ''

  if (
    hint === 'provider_group.provider.openai_embedding.hint'
    || hint === 'provider_group.provider.gemini_embedding.hint'
  ) {
    return ''
  }

  return hint
})

const getItemHint = (itemKey, itemMeta) => {
  if (itemMeta?.hint) return itemMeta.hint

  if (itemKey !== 'embedding_api_base') return ''

  const providerType = props.iterable?.type
  if (providerType === 'openai_embedding') {
    return getRaw('provider_group.provider.openai_embedding.hint')
      ? 'provider_group.provider.openai_embedding.hint'
      : ''
  }
  if (providerType === 'gemini_embedding') {
    return getRaw('provider_group.provider.gemini_embedding.hint')
      ? 'provider_group.provider.gemini_embedding.hint'
      : ''
  }

  return ''
}

const dialog = ref(false)
const currentEditingKey = ref('')
const currentEditingLanguage = ref('json')
const currentEditingTheme = ref('vs-light')
let currentEditingKeyIterable = null
const loadingEmbeddingDim = ref(false)

function openEditorDialog(key, value, theme, language) {
  currentEditingKey.value = key
  currentEditingLanguage.value = language || 'json'
  currentEditingTheme.value = theme || 'vs-light'
  currentEditingKeyIterable = value
  dialog.value = true
}


function saveEditedContent() {
  dialog.value = false
}

async function getEmbeddingDimensions(providerConfig) {
  if (loadingEmbeddingDim.value) return
  
  loadingEmbeddingDim.value = true
  try {
    const providerId = String(providerConfig?.id || '')
    if (!providerId) {
      useToast().error('缺少提供商 ID')
      return
    }
    const response = await providerApi.embeddingDimension(providerId, providerConfig)
    
    if (response.data.status != "error" && response.data.data?.embedding_dimensions) {
      console.log(response.data.data.embedding_dimensions)
      providerConfig.embedding_dimensions = response.data.data.embedding_dimensions
      useToast().success("获取成功: " + response.data.data.embedding_dimensions)
    } else {
      useToast().error(response.data.message)
    }
  } catch (error) {
    console.error('Error getting embedding dimensions:', error)
  } finally {
    loadingEmbeddingDim.value = false
  }
}

function getValueBySelector(obj, selector) {
  const keys = selector.split('.')
  let current = obj
  for (const key of keys) {
    if (current && typeof current === 'object' && key in current) {
      current = current[key]
    } else {
      return undefined
    }
  }
  return current
}

function shouldShowItem(itemMeta, itemKey) {
  if (!itemMeta?.condition) {
    return true
  }
  for (const [conditionKey, expectedValue] of Object.entries(itemMeta.condition)) {
    const actualValue = getValueBySelector(props.iterable, conditionKey)
    if (actualValue !== expectedValue) {
      return false
    }
  }
  return true
}

function getItemPath(key) {
  return props.pathPrefix ? `${props.pathPrefix}.${key}` : key
}

function hasVisibleItemsAfter(items, currentIndex) {
  const itemEntries = Object.entries(items)

  // 检查当前索引之后是否还有可见的配置项
  for (let i = currentIndex + 1; i < itemEntries.length; i++) {
    const [itemKey, itemValue] = itemEntries[i]
    const itemMeta = props.metadata[props.metadataKey].items[itemKey]
    if (!itemMeta?.invisible && shouldShowItem(itemMeta, itemKey)) {
      return true
    }
  }

  return false
}

// Object groups are foldable only when the caller opts in via `foldable` (the plugin
// config editor); provider and platform editors keep their flat rendering. The root
// config object never folds, so the dialog title keeps behaving as before. The schema's
// `collapsed: true` only decides the initial state, and toggling is remembered for
// this page instance only, so reopening the page follows the schema.
const isFoldable = computed(
  () =>
    props.foldable
    && Boolean(props.pathPrefix)
    && props.metadata?.[props.metadataKey]?.type === 'object'
)
const foldStateKey = computed(
  () => `${FOLD_STATE_PREFIX}${props.pluginName}:${currentConfigPath.value}`
)

// The schema default only seeds the state; a remembered toggle always wins.
const isFolded = ref(
  readFoldState(foldStateKey.value)
    ?? props.metadata?.[props.metadataKey]?.collapsed === true
)
// A hidden header leaves no control to expand the body, so suppression must also
// force the body visible.
const isSectionCollapsed = computed(
  () => props.showSectionHeader && isFoldable.value && isFolded.value
)

// This instance is reused when another config is rendered (switching providers, platforms
// or plugins) and when a reloaded plugin ships a new schema, so both the group identity
// and its declared default have to re-seed the state.
watch(
  () => [
    foldStateKey.value,
    props.metadata?.[props.metadataKey]?.collapsed === true,
  ],
  ([key, collapsed]) => {
    isFolded.value = readFoldState(key) ?? collapsed
  },
)

function toggleSection() {
  if (!isFoldable.value) {
    return
  }
  isFolded.value = !isFolded.value
  writeFoldState(foldStateKey.value, isFolded.value)
}
</script>

<template>
  <div
    class="config-section"
    :class="{ 'config-section--folded': isSectionCollapsed }"
    v-if="showSectionHeader && iterable && metadata[metadataKey]?.type === 'object'"
  >
    <div
      class="config-section-head d-flex align-start"
      :class="{ 'config-section-head--foldable': isFoldable }"
      :role="isFoldable ? 'button' : undefined"
      :tabindex="isFoldable ? 0 : undefined"
      :aria-expanded="isFoldable ? !isSectionCollapsed : undefined"
      :title="isFoldable ? (isSectionCollapsed ? t('core.common.expand') : t('core.common.collapse')) : undefined"
      @click="toggleSection"
      @keydown.enter.prevent="toggleSection"
      @keydown.space.prevent="toggleSection"
    >
      <v-icon v-if="isFoldable" size="18" class="config-section-head__chevron flex-shrink-0">
        {{ isSectionCollapsed ? 'mdi-chevron-right' : 'mdi-chevron-down' }}
      </v-icon>
      <div class="config-section-head__text">
        <v-list-item-title class="config-title">
          {{ resolveConfigText(currentConfigPath, 'description', metadata[metadataKey]?.description) }}
          <span v-if="metadata[metadataKey]?.show_key" class="metadata-key">({{ metadataKey }})</span>
        </v-list-item-title>
        <v-list-item-subtitle class="config-hint">
          <span v-if="metadata[metadataKey]?.obvious_hint && metadata[metadataKey]?.hint" class="important-hint">‼️</span>
          {{ resolveConfigText(currentConfigPath, 'hint', metadata[metadataKey]?.hint) }}
        </v-list-item-subtitle>
      </div>
    </div>
  </div>

  <v-expand-transition>
    <v-card-text class="px-0 py-1" v-show="!isSectionCollapsed">
    <!-- Object Type Configuration -->
    <div v-if="metadata[metadataKey]?.type === 'object' || metadata[metadataKey]?.config_template" class="object-config">
      <!-- Provider-level hint -->
      <v-alert
        v-if="providerHint"
        type="info"
        variant="tonal"
        class="mb-4"
        border="start"
        density="compact"
      >
        {{ translateIfKey(providerHint) }}
      </v-alert>

      <div v-for="(val, key, index) in filteredIterable" :key="key" class="config-item">
        <!-- Nested Object -->
        <div v-if="metadata[metadataKey].items[key]?.type === 'object'" class="nested-object">
          <div v-if="metadata[metadataKey].items[key] && !metadata[metadataKey].items[key]?.invisible && shouldShowItem(metadata[metadataKey].items[key], key)" class="nested-container">
            <v-expand-transition>
              <AstrBotConfig
                :metadata="metadata[metadataKey].items"
                :iterable="iterable[key]"
                :metadataKey="key"
                :pluginName="pluginName"
                :pluginI18n="pluginI18n"
                :pathPrefix="getItemPath(key)"
                :enable-default-reset="enableDefaultReset"
                :foldable="foldable"
              >
              </AstrBotConfig>
            </v-expand-transition>
          </div>
        </div>

        <!-- Template List -->
        <div v-else-if="metadata[metadataKey].items[key]?.type === 'template_list'" class="nested-object w-100">
          <div v-if="!metadata[metadataKey].items[key]?.invisible && shouldShowItem(metadata[metadataKey].items[key], key)" class="nested-container">
            <div class="config-section mb-2">
              <v-list-item-title class="config-title">
                <span v-if="metadata[metadataKey].items[key]?.description">
                  {{ resolveConfigText(getItemPath(key), 'description', metadata[metadataKey].items[key]?.description) }}
                  <span v-if="metadata[metadataKey].items[key]?.show_key" class="property-key">({{ key }})</span>
                </span>
                <span v-else>{{ key }}</span>
              </v-list-item-title>
              <v-list-item-subtitle class="config-hint">
                <span v-if="metadata[metadataKey].items[key]?.obvious_hint && metadata[metadataKey].items[key]?.hint" class="important-hint">‼️</span>
                {{ resolveConfigText(getItemPath(key), 'hint', metadata[metadataKey].items[key]?.hint) }}
              </v-list-item-subtitle>
            </div>
            <ConfigDefaultReset
              :model-value="iterable[key]"
              :item-meta="metadata[metadataKey].items[key]"
              :enabled="enableDefaultReset"
              @reset="iterable[key] = $event"
            >
              <TemplateListEditor
                v-model="iterable[key]"
                :templates="metadata[metadataKey].items[key]?.templates || {}"
                :plugin-name="pluginName"
                :plugin-i18n="pluginI18n"
                :config-path="getItemPath(key)"
                class="config-field"
              />
            </ConfigDefaultReset>
          </div>
        </div>

        <!-- Regular Property -->
        <template v-else>
          <ConfigItemRenderer
            v-if="metadata[metadataKey].items[key]?.render_type === 'inline' && !metadata[metadataKey].items[key]?.invisible && shouldShowItem(metadata[metadataKey].items[key], key)"
            v-model="iterable[key]"
            :item-meta="metadata[metadataKey].items[key]"
            :plugin-name="pluginName"
            :plugin-i18n="pluginI18n"
            :config-key="getItemPath(key)"
          >
            <template #after-template="{ templateKey }">
              <template v-for="fieldKey in [metadata[metadataKey].items[key]?.inline_fields_after?.[templateKey]]" :key="fieldKey">
                <template v-if="fieldKey && fieldKey in iterable && !metadata[metadataKey].items[fieldKey]?.invisible && shouldShowItem(metadata[metadataKey].items[fieldKey], fieldKey)">
                  <ConfigFieldRow>
                    <template #title>{{ resolveConfigText(getItemPath(fieldKey), 'description', metadata[metadataKey].items[fieldKey]?.description) }}</template>
                    <template #hint>{{ resolveConfigText(getItemPath(fieldKey), 'hint', getItemHint(fieldKey, metadata[metadataKey].items[fieldKey])) }}</template>
                    <ConfigDefaultReset
                      :model-value="iterable[fieldKey]"
                      :item-meta="metadata[metadataKey].items[fieldKey]"
                      :enabled="enableDefaultReset"
                      @reset="iterable[fieldKey] = $event"
                    >
                      <ConfigItemRenderer
                        v-model="iterable[fieldKey]"
                        :item-meta="metadata[metadataKey].items[fieldKey]"
                        :plugin-name="pluginName"
                        :plugin-i18n="pluginI18n"
                        :config-key="getItemPath(fieldKey)"
                      />
                    </ConfigDefaultReset>
                  </ConfigFieldRow>
                  <ConfigFieldDivider />
                </template>
              </template>
            </template>
          </ConfigItemRenderer>
          <ConfigFieldRow
            v-else-if="!metadata[metadataKey].items[key]?.invisible && shouldShowItem(metadata[metadataKey].items[key], key)"
            :inline="metadata[metadataKey].items[key]?.type === 'bool'"
          >
            <template #title>
              <span v-if="metadata[metadataKey].items[key]?.description">
                {{ resolveConfigText(getItemPath(key), 'description', metadata[metadataKey].items[key]?.description) }}
                <span v-if="metadata[metadataKey].items[key]?.show_key" class="property-key">({{ key }})</span>
              </span>
              <span v-else>{{ key }}</span>
            </template>

            <template #hint>
              <span :class="{ 'property-hint__content--linked': fieldLinks[key] }">
                <span v-if="metadata[metadataKey].items[key]?.obvious_hint && getItemHint(key, metadata[metadataKey].items[key])"
                      class="important-hint">‼️</span>
                <span>{{ resolveConfigText(getItemPath(key), 'hint', getItemHint(key, metadata[metadataKey].items[key])) }}</span>
                <a
                  v-if="fieldLinks[key]"
                  class="property-link text-no-wrap"
                  :href="fieldLinks[key].href"
                  target="_blank"
                  rel="noopener noreferrer"
                  @click.stop
                >{{ fieldLinks[key].label }}</a>
              </span>
            </template>
            <template #default>
              <ConfigDefaultReset
                :model-value="iterable[key]"
                :item-meta="metadata[metadataKey].items[key]"
                :enabled="enableDefaultReset"
                @reset="iterable[key] = $event"
              >
                <ConfigItemRenderer
                  v-model="iterable[key]"
                  :item-meta="metadata[metadataKey].items[key] || null"
                  :plugin-name="pluginName"
                  :plugin-i18n="pluginI18n"
                  :config-key="getItemPath(key)"
                  :loading="loadingEmbeddingDim"
                  :show-fullscreen-btn="!!metadata[metadataKey].items[key]?.editor_mode"
                  @get-embedding-dim="getEmbeddingDimensions(iterable)"
                  @open-fullscreen="openEditorDialog(key, iterable, metadata[metadataKey].items[key]?.editor_theme, metadata[metadataKey].items[key]?.editor_language)"
                />
              </ConfigDefaultReset>
            </template>
          </ConfigFieldRow>

          <ConfigFieldDivider
            v-if="hasVisibleItemsAfter(filteredIterable, index) && !metadata[metadataKey].items[key]?.invisible && shouldShowItem(metadata[metadataKey].items[key], key)"
           />
        </template>
      </div>
    </div>

    <!-- Simple Value Configuration -->
    <div v-else class="simple-config">
      <ConfigFieldRow :label-columns="7" :inline="metadata[metadataKey]?.type === 'bool'">
        <template #title>
          {{ resolveConfigText(getItemPath(metadataKey), 'description', metadata[metadataKey]?.description) }}
          <span v-if="metadata[metadataKey]?.show_key" class="property-key">({{ metadataKey }})</span>
        </template>

        <template #hint>
          <span v-if="metadata[metadataKey]?.obvious_hint && metadata[metadataKey]?.hint" class="important-hint">‼️</span>
          {{ resolveConfigText(getItemPath(metadataKey), 'hint', metadata[metadataKey]?.hint) }}
        </template>
        <template #default>
          <ConfigDefaultReset
            :model-value="iterable[metadataKey]"
            :item-meta="metadata[metadataKey]"
            :enabled="enableDefaultReset"
            @reset="iterable[metadataKey] = $event"
          >
            <TemplateListEditor
              v-if="metadata[metadataKey]?.type === 'template_list' && !metadata[metadataKey]?.invisible"
              v-model="iterable[metadataKey]"
              :templates="metadata[metadataKey]?.templates || {}"
              :plugin-name="pluginName"
              :plugin-i18n="pluginI18n"
              :config-path="getItemPath(metadataKey)"
              class="config-field"
            />
            <ConfigItemRenderer
              v-else
              v-model="iterable[metadataKey]"
              :item-meta="metadata[metadataKey]"
              :plugin-name="pluginName"
              :plugin-i18n="pluginI18n"
              :config-key="getItemPath(metadataKey)"
            />
          </ConfigDefaultReset>
        </template>
      </ConfigFieldRow>

      <ConfigFieldDivider />
    </div>
  </v-card-text>
  </v-expand-transition>

  <!-- Full Screen Editor Dialog -->
  <v-dialog v-model="dialog" fullscreen transition="dialog-bottom-transition" scrollable>
    <v-card>
      <v-toolbar color="primary" dark>
        <v-btn icon @click="dialog = false">
          <v-icon>mdi-close</v-icon>
        </v-btn>
        <v-toolbar-title>{{ t('core.common.editor.editingTitle') }} - {{ currentEditingKey }}</v-toolbar-title>
        <v-spacer></v-spacer>
        <v-toolbar-items>
          <v-btn variant="text" @click="saveEditedContent">{{ t('core.common.save') }}</v-btn>
        </v-toolbar-items>
      </v-toolbar>
      <v-card-text class="pa-0">
        <VueMonacoEditor
          :theme="currentEditingTheme"
          :language="currentEditingLanguage"
          style="height: calc(100vh - 64px);"
          v-model:value="currentEditingKeyIterable[currentEditingKey]"
        >
        </VueMonacoEditor>
      </v-card-text>
    </v-card>
  </v-dialog>
</template>



<style lang="scss" scoped>
.config-section {
  margin-bottom: var(--astrbot-space-3);
  transition: margin-bottom 0.3s cubic-bezier(0.4, 0, 0.2, 1);
}

.config-title {
  font-weight: var(--astrbot-weight-semibold);
  font-size: 1rem;
  color: var(--astrbot-color-text);
}

.config-section-head {
  gap: var(--astrbot-space-1);
}

/* The hover highlight is painted by a pseudo-element, so the header keeps its natural
   layout. The block reaches into the padding of its container, which publishes it as
   --config-group-inset, and follows the container's inner corner radius published as
   --config-group-radius, so the clipped edge and the rounded corners never leave a
   hairline. */
.config-section-head--foldable {
  position: relative;
  isolation: isolate;
  cursor: pointer;
  user-select: none;
}

.config-section-head--foldable::before {
  content: "";
  position: absolute;
  z-index: -1;
  /* The same block in both states: it starts at the container padding and ends a few px
     past it, which is the empty space above the first row of an expanded group. */
  inset: calc(-1 * var(--config-group-inset, 0px)) calc(-1 * var(--config-group-inset, 0px))
    calc(-1 * (var(--config-group-inset, 0px) + var(--astrbot-space-1)));
  border-radius: var(--config-group-radius, 0px) var(--config-group-radius, 0px) 0 0;
  background-color: transparent;
  pointer-events: none;
  transition: background-color 0.2s ease;
}

.config-section-head--foldable:hover::before {
  background-color: rgba(var(--v-theme-on-surface), 0.045);
}

/* A folded group has no body, so its wrapper must not leave a strip below it. */
.config-section--folded {
  margin-bottom: 0;
}

/* A folded group has no body, so the container clips the block's overshoot and rounds its
   corners instead of the block doing it itself. */
.config-section--folded .config-section-head--foldable::before {
  border-radius: 0;
}

.config-section-head--foldable:focus-visible {
  outline: 2px solid var(--astrbot-color-primary);
  outline-offset: 2px;
}

.config-section-head__chevron {
  margin-top: var(--astrbot-space-1);
  color: var(--astrbot-color-text-secondary);
}

.config-section-head__text {
  flex: 1;
  min-width: 0;
}

.config-hint {
  font-size: 0.75rem;
  color: var(--astrbot-color-text-secondary);
  margin-top: var(--astrbot-space-0-5);
}

.metadata-key, .property-key {
  color: rgba(var(--v-theme-on-surface), 0.45);
  font-size: 0.82em;
  font-weight: normal;
  margin-left: var(--astrbot-space-1);
}

.important-hint {
  opacity: 1;
  margin-right: var(--astrbot-space-1);
}

.object-config, .simple-config {
  width: 100%;
}

.config-item {
  margin-bottom: var(--astrbot-space-0-5);
}

.nested-object {
  padding-left: var(--astrbot-space-4);
}

.nested-container {
  border: 1px solid rgba(0, 0, 0, 0.1);
  border-radius: var(--astrbot-radius-md);
  padding: var(--config-group-inset);
  margin: var(--astrbot-space-3) 0;
  background-color: rgba(0, 0, 0, 0.02);
  box-shadow: var(--astrbot-shadow-sm);
  /* Publish the padding so nested fold headers can make their hover highlight reach
     the border, and clip that highlight to the rounded corners. */
  --config-group-inset: var(--astrbot-space-3);
  /* The inner radius excludes the border. */
  --config-group-radius: calc(var(--astrbot-radius-md) - 1px);
  overflow: hidden;
}





.property-link {
  color: var(--astrbot-color-primary);
  font-size: 0.75rem;
  font-weight: var(--astrbot-weight-medium);
  text-decoration: none;
}

.property-link:hover {
  text-decoration: underline;
}


.property-hint__content--linked {
  display: inline-flex;
  align-items: center;
  gap: var(--astrbot-space-2);
  white-space: nowrap;
}

.type-indicator {
  display: flex;
  justify-content: center;
}


.config-field {
  margin-bottom: 0;
}

.editor-container {
  position: relative;
  display: flex;
  width: 100%;
}

.editor-fullscreen-btn {
  position: absolute;
  top: 4px;
  right: 4px;
  z-index: 10;
  background-color: rgba(0, 0, 0, 0.3);
  border-radius: var(--astrbot-radius-xs);
}

.editor-fullscreen-btn:hover {
  background-color: rgba(0, 0, 0, 0.5);
}

@media (max-width: 600px) {
  .nested-object {
    padding-left: var(--astrbot-space-2);
  }

  .type-indicator {
    padding: var(--astrbot-space-1);
  }
}
</style>
