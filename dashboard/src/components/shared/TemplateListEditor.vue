<template>
  <div class="template-list-editor">
    <div class="top-bar d-flex align-center justify-end mb-3">
      <v-btn
        v-if="showResetList"
        icon
        size="small"
        variant="text"
        color="primary"
        class="top-bar-reset"
        :title="resetListText"
        :aria-label="resetListText"
        @click="resetList"
      >
        <v-icon>mdi-restore</v-icon>
      </v-btn>
      <v-menu v-if="!isReadonly" transition="fade-transition">
        <template #activator="{ props: menuProps }">
          <v-btn
            color="primary"
            variant="tonal"
            size="small"
            v-bind="menuProps"
            prepend-icon="mdi-plus"
          >
            {{ addButtonText }}
          </v-btn>
        </template>
        <v-list density="compact">
          <v-list-item
            v-for="option in templateOptions"
            :key="option.value"
            @click="addEntry(option.value)"
          >
            <v-list-item-title>{{ option.label }}</v-list-item-title>
            <v-list-item-subtitle v-if="option.hint">{{ option.hint }}</v-list-item-subtitle>
          </v-list-item>
        </v-list>
      </v-menu>
    </div>

    <v-alert
      v-if="!modelValue || modelValue.length === 0"
      type="info"
      variant="tonal"
      density="compact"
      class="mb-3"
    >
      {{ emptyHintText }}
    </v-alert>

    <v-card
      v-for="(entry, entryIndex) in modelValue"
      :key="entryIndex"
      variant="outlined"
      class="mb-3"
    >
      <v-card-title 
        class="d-flex align-center justify-space-between entry-header"
        @click="toggleEntry(entryIndex)"
      >
        <div class="d-flex align-center ga-2">
          <v-btn
            icon
            size="small"
            variant="text"
            :title="expandedEntries[entryIndex] ? (t('core.common.collapse') || '收起') : (t('core.common.expand') || '展开')"
          >
            <v-icon>{{ expandedEntries[entryIndex] ? 'mdi-chevron-down' : 'mdi-chevron-right' }}</v-icon>
          </v-btn>
          <div class="d-flex flex-column">
            <v-list-item-title class="property-name">{{ templateLabel(entry.__template_key) }}</v-list-item-title>
            <v-list-item-subtitle class="property-hint entry-display-text" v-if="templateDisplayText(entry)">
              {{ templateDisplayText(entry) }}
            </v-list-item-subtitle>
            <v-list-item-subtitle class="property-hint" v-if="templateHintText(entry)">
              {{ templateHintText(entry) }}
            </v-list-item-subtitle>
          </div>
        </div>
        <div class="d-flex align-center ga-1">
          <v-btn
            v-if="enableDefaultReset && !isReadonly && isEntryModified(entry)"
            icon
            size="small"
            variant="text"
            color="primary"
            :title="resetEntryText"
            :aria-label="resetEntryText"
            @click.stop="resetEntry(entryIndex)"
          >
            <v-icon>mdi-restore</v-icon>
          </v-btn>
          <v-btn v-if="!isReadonly" icon size="small" variant="text" color="error" @click.stop="removeEntry(entryIndex)">
            <v-icon>mdi-delete</v-icon>
          </v-btn>
        </div>
      </v-card-title>
      <v-expand-transition>
        <v-card-text v-show="expandedEntries[entryIndex]" class="px-0 py-1">
          <div v-if="!getTemplate(entry)" class="px-4 py-2">
            <v-alert type="error" variant="tonal" density="compact">{{ t('core.common.templateList.missingTemplate') || '找不到对应模板，请删除后重新添加。' }}</v-alert>
          </div>
          <div v-else class="template-entry-body">
            <template v-for="(itemMeta, itemKey, metaIndex) in getTemplate(entry).items" :key="itemKey">
              <!-- Nested Object -->
              <div
                v-if="itemMeta?.type === 'object' && !itemMeta?.invisible && shouldShowItem(itemMeta, entry)"
                class="nested-container mx-4"
              >
                <div class="config-section mb-2">
                  <v-list-item-title class="config-title">
                    {{ templateItemText(entry.__template_key, itemKey, 'description', itemMeta?.description) || itemKey }}
                  </v-list-item-title>
                  <v-list-item-subtitle class="config-hint" v-if="itemMeta?.hint">
                    {{ templateItemText(entry.__template_key, itemKey, 'hint', itemMeta.hint) }}
                  </v-list-item-subtitle>
                </div>
                <div v-for="(childMeta, childKey, childIndex) in itemMeta.items" :key="childKey">
                  <template v-if="!childMeta?.invisible && shouldShowItem(childMeta, entry)">
                    <v-row class="config-row">
                      <v-col cols="12" sm="6" class="property-info">
                        <v-list-item density="compact">
                          <v-list-item-title class="property-name">
                            {{ templateItemText(entry.__template_key, `${itemKey}.${childKey}`, 'description', childMeta?.description) || childKey }}
                          </v-list-item-title>
                          <v-list-item-subtitle class="property-hint">
                            {{ templateItemText(entry.__template_key, `${itemKey}.${childKey}`, 'hint', childMeta?.hint) }}
                          </v-list-item-subtitle>
                        </v-list-item>
                      </v-col>
                      <v-col cols="12" sm="6" class="config-input">
                        <ConfigDefaultReset
                          :model-value="entry[itemKey][childKey]"
                          :item-meta="childMeta"
                          :enabled="enableDefaultReset && !isReadonly"
                          @reset="entry[itemKey][childKey] = $event"
                        >
                          <ConfigItemRenderer
                            v-model="entry[itemKey][childKey]"
                            :item-meta="childMeta"
                            :plugin-name="pluginName"
                            :plugin-i18n="pluginI18n"
                            :config-key="templateItemPath(entry.__template_key, `${itemKey}.${childKey}`)"
                            :readonly="isReadonly"
                          />
                        </ConfigDefaultReset>
                      </v-col>
                    </v-row>
                    <v-divider
                      v-if="hasVisibleItemsAfter(Object.entries(itemMeta.items), childIndex, entry)"
                      class="config-divider"
                    ></v-divider>
                  </template>
                </div>
              </div>

              <!-- Regular Property -->
              <template v-else-if="!itemMeta?.invisible && shouldShowItem(itemMeta, entry)">
                <v-row class="config-row">
                  <v-col cols="12" sm="6" class="property-info">
                    <v-list-item density="compact">
                      <v-list-item-title class="property-name">
                        <span v-if="itemMeta?.description">{{ templateItemText(entry.__template_key, itemKey, 'description', itemMeta?.description) }} <span class="property-key">({{ itemKey }})</span></span>
                        <span v-else>{{ itemKey }}</span>
                      </v-list-item-title>
                      <v-list-item-subtitle class="property-hint">
                        {{ templateItemText(entry.__template_key, itemKey, 'hint', itemMeta?.hint) }}
                      </v-list-item-subtitle>
                    </v-list-item>
                  </v-col>
                  <v-col cols="12" sm="6" class="config-input">
                    <ConfigDefaultReset
                      :model-value="entry[itemKey]"
                      :item-meta="itemMeta"
                      :enabled="enableDefaultReset && !isReadonly"
                      @reset="entry[itemKey] = $event"
                    >
                      <ConfigItemRenderer
                        v-model="entry[itemKey]"
                        :item-meta="itemMeta"
                        :plugin-name="pluginName"
                        :plugin-i18n="pluginI18n"
                        :config-key="templateItemPath(entry.__template_key, itemKey)"
                        :readonly="isReadonly"
                      />
                    </ConfigDefaultReset>
                  </v-col>
                </v-row>
                <v-divider
                  v-if="hasVisibleItemsAfter(Object.entries(getTemplate(entry).items), metaIndex, entry)"
                  class="config-divider"
                ></v-divider>
              </template>
            </template>
          </div>
        </v-card-text>
      </v-expand-transition>
    </v-card>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import ConfigItemRenderer from './ConfigItemRenderer.vue'
import ConfigDefaultReset from './ConfigDefaultReset.vue'
import { useI18n } from '@/i18n/composables'
import { useConfigTextResolver } from '@/composables/useConfigTextResolver'
import {
  getPluginConfigDefaultValue,
  getTemplateDefaults,
  getTemplateEntryDefaults,
  getTemplateItemDefault,
  isPluginConfigValueModified
} from '@/utils/pluginConfigDefaults.mjs'

const props = defineProps({
  modelValue: {
    type: Array,
    default: () => []
  },
  templates: {
    type: Object,
    default: () => ({})
  },
  pluginName: {
    type: String,
    default: ''
  },
  pluginI18n: {
    type: Object,
    default: () => ({})
  },
  configPath: {
    type: String,
    default: ''
  },
  // Opt-in: when the parent config renderer enables per-field default resets,
  // the whole-list restore action is shown in the top bar next to the add button.
  enableDefaultReset: {
    type: Boolean,
    default: false
  },
  // The metadata of the enclosing template_list field, used to derive the whole-list default.
  listItemMeta: {
    type: Object,
    default: null
  }
})

const emit = defineEmits(['update:modelValue'])
const { t } = useI18n()
const { resolveConfigText } = useConfigTextResolver(props)

const expandedEntries = ref({})

const safeText = (val, fallback) => (val && typeof val === 'string' ? val : fallback)
const addButtonText = computed(() => safeText(t('core.common.templateList.addEntry'), '添加条目'))
const emptyHintText = computed(() => safeText(t('core.common.templateList.empty'), '暂无条目，请先选择模板并添加。'))
const resetEntryText = computed(() => safeText(t('core.common.templateList.resetEntry'), '还原此条目的模板默认值'))
const resetListText = computed(() => safeText(t('core.common.templateList.resetList'), '还原整个列表为默认值'))
// A readonly template_list is frozen: no adding, deleting, editing or restoring.
const isReadonly = computed(() => Boolean(props.listItemMeta?.readonly))
const showResetList = computed(
  () =>
    props.enableDefaultReset &&
    !isReadonly.value &&
    Array.isArray(props.modelValue) &&
    isPluginConfigValueModified(props.modelValue, props.listItemMeta)
)

const templateOptions = computed(() => {
  return Object.entries(props.templates || {}).map(([value, meta]) => ({
    label: templateText(value, 'name', meta?.name || value),
    value,
    hint: templateText(value, 'hint', meta?.hint || meta?.description || '')
  }))
})

function templateLabel(key) {
  if (!key) return t('core.common.templateList.unknownTemplate') || '未指定模板'
  return templateText(key, 'name', props.templates?.[key]?.name || key)
}

function templatePath(templateKey) {
  return props.configPath ? `${props.configPath}.templates.${templateKey}` : `templates.${templateKey}`
}

function templateItemPath(templateKey, itemPath) {
  return `${templatePath(templateKey)}.${itemPath}`
}

function templateText(templateKey, attr, fallback) {
  return resolveConfigText(templatePath(templateKey), attr, fallback)
}

function templateItemText(templateKey, itemPath, attr, fallback) {
  return resolveConfigText(templateItemPath(templateKey, itemPath), attr, fallback)
}

function applyDefaults(target, itemsMeta = {}) {
  let changed = false
  for (const [k, meta] of Object.entries(itemsMeta)) {
    if (!meta || !meta.type) continue
    const hasExplicitDefault = Object.prototype.hasOwnProperty.call(meta, 'default')

    if (meta.type === 'object' && !hasExplicitDefault) {
      if (!target[k] || typeof target[k] !== 'object') {
        target[k] = getTemplateDefaults(meta.items || {})
        changed = true
      } else {
        if (applyDefaults(target[k], meta.items || {})) {
          changed = true
        }
      }
    } else if (!(k in target)) {
      target[k] = getTemplateItemDefault(meta)
      changed = true
    }
  }
  return changed
}

function ensureEntryDefaults() {
  if (!Array.isArray(props.modelValue)) return
  
  let totalChanged = false
  const nextValue = props.modelValue.map((entry, idx) => {
    const template = getTemplate(entry)
    if (!template || !template.items) return entry
    
    // 我们必须克隆以避免就地修改
    const newEntry = JSON.parse(JSON.stringify(entry))
    let entryChanged = applyDefaults(newEntry, template.items)
    
    if (!Object.prototype.hasOwnProperty.call(newEntry, '__template_key')) {
      newEntry.__template_key = ''
      entryChanged = true
    }
    
    if (!(idx in expandedEntries.value)) {
      expandedEntries.value[idx] = false
    }
    
    if (entryChanged) {
      totalChanged = true
    }
    return newEntry
  })
  
  if (totalChanged) {
    emit('update:modelValue', nextValue)
  }
}

watch(
  () => props.modelValue,
  () => ensureEntryDefaults(),
  { immediate: true, deep: true }
)

function addEntry(templateKey) {
  if (isReadonly.value || !templateKey) return
  const template = props.templates?.[templateKey]
  if (!template) return
  const newEntry = getTemplateEntryDefaults(template, templateKey)
  emit('update:modelValue', [...(props.modelValue || []), newEntry])
  expandedEntries.value[props.modelValue.length] = true
}

function removeEntry(index) {
  if (isReadonly.value) return
  const next = [...(props.modelValue || [])]
  next.splice(index, 1)
  const rebuilt = {}
  next.forEach((_, idx) => {
    const sourceIdx = idx >= index ? idx + 1 : idx
    rebuilt[idx] = expandedEntries.value[sourceIdx] ?? false
  })
  expandedEntries.value = rebuilt
  emit('update:modelValue', next)
}

/**
 * Copies values of readonly items from the current entry onto a rebuilt entry,
 * so restoring never overwrites data the normal controls keep untouchable.
 */
function preserveReadonlyValues(target, source, itemsMeta = {}) {
  for (const [key, meta] of Object.entries(itemsMeta)) {
    if (!meta || !meta.type) continue
    if (meta.readonly) {
      if (Object.prototype.hasOwnProperty.call(source, key)) {
        target[key] = JSON.parse(JSON.stringify(source[key]))
      }
      continue
    }
    if (
      meta.type === 'object' &&
      target[key] && typeof target[key] === 'object' &&
      source[key] && typeof source[key] === 'object'
    ) {
      preserveReadonlyValues(target[key], source[key], meta.items || {})
    }
  }
  return target
}

function entryDefault(entry) {
  const template = getTemplate(entry)
  if (!template) return undefined
  const defaults = getTemplateEntryDefaults(template, entry.__template_key)
  // Readonly values are restored as-is, so they must not count as modifications
  // and must survive the reset itself.
  return preserveReadonlyValues(defaults, entry, template.items || {})
}

function isEntryModified(entry) {
  const template = getTemplate(entry)
  if (!template) return false
  return isPluginConfigValueModified(entry, { default: entryDefault(entry) })
}

function resetEntry(index) {
  if (isReadonly.value) return
  const entry = props.modelValue?.[index]
  if (!entry || !isEntryModified(entry)) return
  const next = [...props.modelValue]
  next[index] = getPluginConfigDefaultValue({ default: entryDefault(entry) })
  emit('update:modelValue', next)
}

function resetList() {
  if (!showResetList.value) return
  emit('update:modelValue', getPluginConfigDefaultValue(props.listItemMeta))
}

function toggleEntry(index) {
  expandedEntries.value[index] = !expandedEntries.value[index]
}

function getTemplate(entry) {
  if (!entry) return null
  const key = entry.__template_key
  if (!key) return null
  return props.templates?.[key] || null
}

function templateHintText(entry) {
  const template = getTemplate(entry)
  if (!template || template.hide_hint_in_list) return ''
  return templateText(entry.__template_key, 'hint', template.hint || template.description || '')
}

function getItemMetaBySelector(itemsMeta = {}, selector = '') {
  const keys = selector.split('.').filter(Boolean)
  let currentItems = itemsMeta
  let currentMeta = null

  for (let i = 0; i < keys.length; i++) {
    currentMeta = currentItems?.[keys[i]]
    if (!currentMeta) return null
    if (i < keys.length - 1) {
      if (currentMeta.type !== 'object') return null
      currentItems = currentMeta.items || {}
    }
  }

  return currentMeta
}

function templateDisplayText(entry) {
  const template = getTemplate(entry)
  const displayItem = template?.display_item
  if (!template || typeof displayItem !== 'string' || !displayItem) return ''

  const displayMeta = getItemMetaBySelector(template.items || {}, displayItem)
  if (displayMeta?.type !== 'string') return ''

  const value = getValueBySelector(entry, displayItem)
  if (typeof value !== 'string' || !value.trim()) return ''

  const label = templateItemText(
    entry.__template_key,
    displayItem,
    'description',
    displayMeta.description || displayItem,
  )
  return `${label}: ${value.trim()}`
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

function shouldShowItem(itemMeta, entry) {
  if (!itemMeta?.condition) {
    return true
  }
  for (const [conditionKey, expectedValue] of Object.entries(itemMeta.condition)) {
    const actualValue = getValueBySelector(entry, conditionKey)
    if (actualValue !== expectedValue) {
      return false
    }
  }
  return true
}

function hasVisibleItemsAfter(entries, currentIndex, entry) {
  for (let i = currentIndex + 1; i < entries.length; i++) {
    const [k, meta] = entries[i]
    if (!meta?.invisible && shouldShowItem(meta, entry)) {
      return true
    }
  }
  return false
}
</script>

<style scoped>
.template-list-editor {
  width: 100%;
}

.entry-header {
  cursor: pointer;
  user-select: none;
}

.entry-header:hover {
  background-color: rgba(0, 0, 0, 0.02);
}

.top-bar {
  margin-bottom: 8px;
  gap: 4px;
}

.top-bar-reset {
  flex: 0 0 auto;
}

.config-section {
  margin-bottom: 12px;
}

.config-title {
  font-weight: 600;
  font-size: 1rem;
  color: var(--v-theme-primaryText);
}

.config-hint {
  font-size: 0.75rem;
  color: var(--v-theme-secondaryText);
  margin-top: 2px;
}

.template-entry-body {
  margin-top: 4px;
}

.config-row {
  margin: 0;
  align-items: center;
  padding: 4px 8px;
  border-radius: 4px;
}

.config-row:hover {
  background-color: rgba(0, 0, 0, 0.03);
}

.property-info {
  padding: 0;
}

.property-name {
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--v-theme-primaryText);
}

.property-hint {
  font-size: 0.75rem;
  color: var(--v-theme-secondaryText);
  margin-top: 2px;
}

.entry-display-text {
  color: var(--v-theme-primary);
  font-weight: 500;
}

.property-key {
  font-size: 0.85em;
  opacity: 0.7;
  font-weight: normal;
}

.config-input {
  padding: 4px 8px;
}

.config-field {
  margin-bottom: 0;
}

.config-divider {
  border-color: rgba(0, 0, 0, 0.05);
  margin: 0px 16px;
}

.nested-container {
  border: 1px solid rgba(0, 0, 0, 0.1);
  border-radius: 8px;
  padding: 12px;
  margin: 12px 0;
  background-color: rgba(0, 0, 0, 0.02);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.05);
}

.editor-container {
  position: relative;
  display: flex;
  width: 100%;
}
</style>
