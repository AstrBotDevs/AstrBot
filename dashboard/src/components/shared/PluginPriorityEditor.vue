<template>
  <div class="priority-editor">
    <v-progress-linear v-if="loading" indeterminate color="primary" class="mb-4" />

    <template v-else>
      <div
        v-if="visibleStages.length > 0 || staleOverrideKeys.length > 0 || totalOverrideCount > 0"
        class="priority-editor__toolbar"
      >
        <span class="priority-editor__hint">
          {{ tm('pluginPriorityEditor.toolbarHint') }}
        </span>
        <div class="priority-editor__toolbar-actions">
          <v-btn
            v-if="staleOverrideKeys.length > 0"
            size="small"
            variant="tonal"
            color="warning"
            prepend-icon="mdi-alert-circle-outline"
            @click="staleDialog = true"
          >
            {{ tm('pluginPriorityEditor.staleCount', { count: staleOverrideKeys.length }) }}
          </v-btn>
          <v-btn
            size="small"
            variant="text"
            prepend-icon="mdi-restore"
            :disabled="readonly || totalOverrideCount === 0"
            @click="resetAllOverrides"
          >
            {{ tm('pluginPriorityEditor.resetAll') }}
          </v-btn>
        </div>
      </div>

      <div v-if="visibleStages.length > 0" class="priority-editor__layout">
        <!-- Left sticky directory tree -->
        <aside class="priority-editor__tree" :aria-label="tm('pluginPriorityEditor.treeTitle')">
          <div class="priority-editor__tree-search">
            <v-text-field
              v-model="treeKeyword"
              :placeholder="tm('pluginPriorityEditor.searchPlaceholder')"
              prepend-inner-icon="mdi-magnify"
              variant="outlined"
              density="compact"
              hide-details
              clearable
            />
          </div>

          <div v-if="pluginTree.length > 0" class="priority-editor__tree-list">
            <div
              v-for="group in pluginTree"
              :key="group.pluginName"
              class="priority-tree-group"
            >
              <button
                type="button"
                class="priority-tree-group__header"
                :class="{ 'priority-tree-group__header--active': activePluginName === group.pluginName }"
                @click="onSelectPluginNode(group)"
              >
                <v-icon size="15" class="priority-tree-group__chevron">
                  {{ isTreeExpanded(group.pluginName) ? 'mdi-chevron-down' : 'mdi-chevron-right' }}
                </v-icon>
                <span class="priority-tree-group__name" :title="group.displayName">
                  {{ group.displayName }}
                </span>
                <span v-if="group.hasOverride" class="priority-tree-group__dot" />
                <span class="priority-tree-group__count">{{ group.handlers.length }}</span>
              </button>

              <div v-show="isTreeExpanded(group.pluginName)" class="priority-tree-group__children">
                <button
                  v-for="item in group.handlers"
                  :key="item.handler_full_name"
                  type="button"
                  class="priority-tree-item"
                  :class="{ 'priority-tree-item--active': highlightedHandler === item.handler_full_name }"
                  :title="`${item.handler_name} (${item.event_type_label})`"
                  @click="scrollToHandler(item.handler_full_name, item.event_type)"
                >
                  <span class="priority-tree-item__name">{{ item.trigger || item.handler_name }}</span>
                  <span class="priority-tree-item__stage">{{ shortStageLabel(item.event_type, item.event_type_label) }}</span>
                </button>
              </div>
            </div>
          </div>

          <div v-else class="priority-editor__tree-empty">
            {{ tm('pluginPriorityEditor.noMatchingPlugins') }}
          </div>
        </aside>

        <!-- Right stage-grouped drag lists -->
        <div class="priority-editor__stages">
          <section
            v-for="stage in visibleStages"
            :key="stage.key"
            class="priority-stage"
          >
            <header class="priority-stage__header" @click="toggleStageCollapse(stage.key)">
              <div class="priority-stage__title-wrap">
                <v-icon size="18" class="priority-stage__chevron">
                  {{ collapsedStages[stage.key] ? 'mdi-chevron-right' : 'mdi-chevron-down' }}
                </v-icon>
                <h3 class="priority-stage__title">{{ stage.label }}</h3>
                <span class="priority-stage__count">{{ stage.handlers.length }}</span>
              </div>
              <v-btn
                v-if="stage.hasOverrides"
                size="x-small"
                variant="text"
                :disabled="readonly"
                @click.stop="resetStageOverrides(stage)"
              >
                {{ tm('pluginPriorityEditor.resetStage') }}
              </v-btn>
            </header>

            <div v-show="!collapsedStages[stage.key]" class="priority-stage__body">
              <div
                v-if="stage.handlers.length > 0"
                class="priority-list"
                :class="{ 'priority-list--dragging': draggingStage === stage.key }"
                @dragleave="onListDragLeave($event, stage.key)"
              >
                <div
                  v-for="(item, idx) in stage.handlers"
                  :key="item.handler_full_name"
                  :ref="(el) => setHandlerRowRef(item.handler_full_name, el)"
                  class="priority-row"
                  :class="{
                    'priority-row--overridden': item.isOverridden,
                    'priority-row--dragging': draggingKey === item.handler_full_name,
                    'priority-row--drag-over': dragOverKey === item.handler_full_name && draggingStage === stage.key,
                    'priority-row--highlighted': highlightedHandler === item.handler_full_name || activePluginName === item.plugin_name
                  }"
                  :draggable="!readonly"
                  @dragstart="onDragStart($event, stage.key, item.handler_full_name, idx)"
                  @dragenter.prevent="onDragEnter(stage.key, item.handler_full_name)"
                  @dragover.prevent
                  @drop.prevent="onDrop(stage.key, idx)"
                  @dragend="onDragEnd"
                >
                  <span class="priority-row__handle" :title="tm('pluginPriorityEditor.dragTooltip')">
                    <v-icon size="16">mdi-drag-vertical</v-icon>
                  </span>

                  <span class="priority-row__rank">{{ idx + 1 }}</span>

                  <div class="priority-row__info">
                    <div class="priority-row__main">
                      <span class="priority-row__plugin" :title="item.plugin_display_name">{{ item.plugin_display_name }}</span>
                      <span class="priority-row__sep">/</span>
                      <span
                        v-if="item.trigger"
                        class="priority-row__trigger"
                        :title="`${item.handler_name} (${item.trigger})`"
                      >
                        {{ item.trigger }}
                      </span>
                      <span
                        v-else
                        class="priority-row__handler"
                        :title="item.handler_name"
                      >
                        {{ item.handler_name }}
                      </span>
                    </div>
                  </div>

                  <div class="priority-row__badge-wrap">
                    <span
                      class="priority-badge"
                      :class="{ 'priority-badge--custom': item.isOverridden }"
                      :title="priorityTooltip(item)"
                    >
                      <template v-if="item.isOverridden && item.effectivePriority !== item.default_priority">
                        {{ item.default_priority }} → {{ item.effectivePriority }}
                      </template>
                      <template v-else-if="item.isOverridden">
                        {{ item.effectivePriority }} · {{ tm('pluginPriorityEditor.tuned') }}
                      </template>
                      <template v-else>
                        {{ tm('pluginPriorityEditor.defaultPriority', { priority: item.default_priority }) }}
                      </template>
                    </span>
                  </div>

                  <div class="priority-row__actions">
                    <v-btn
                      icon="mdi-arrow-up"
                      size="x-small"
                      variant="text"
                      :disabled="readonly || idx === 0"
                      :title="tm('pluginPriorityEditor.moveUp')"
                      @click="reorderStageHandler(stage.key, idx, idx - 1)"
                    />
                    <v-btn
                      icon="mdi-arrow-down"
                      size="x-small"
                      variant="text"
                      :disabled="readonly || idx === stage.handlers.length - 1"
                      :title="tm('pluginPriorityEditor.moveDown')"
                      @click="reorderStageHandler(stage.key, idx, idx + 1)"
                    />
                    <v-btn
                      icon="mdi-tune-vertical"
                      size="x-small"
                      variant="text"
                      :title="tm('pluginPriorityEditor.editDetails')"
                      @click="openDetailDialog(item)"
                    />
                    <v-btn
                      v-if="item.isOverridden"
                      icon="mdi-restore"
                      size="x-small"
                      variant="text"
                      :disabled="readonly"
                      :title="tm('pluginPriorityEditor.resetItem')"
                      @click="resetSingleOverride(item.handler_full_name)"
                    />
                  </div>
                </div>
              </div>

              <!-- Collapsed reserved system handlers -->
              <div v-if="stage.reservedHandlers.length > 0" class="priority-reserved">
                <button
                  type="button"
                  class="priority-reserved__toggle"
                  @click="toggleReservedCollapse(stage.key)"
                >
                  <v-icon size="14">mdi-lock-outline</v-icon>
                  <span>
                    {{ tm('pluginPriorityEditor.reservedHandlers', { count: stage.reservedHandlers.length }) }}
                  </span>
                  <v-icon size="15">
                    {{ expandedReserved[stage.key] ? 'mdi-chevron-up' : 'mdi-chevron-down' }}
                  </v-icon>
                </button>

                <div v-show="expandedReserved[stage.key]" class="priority-reserved__list">
                  <div
                    v-for="sysItem in stage.reservedHandlers"
                    :key="sysItem.handler_full_name"
                    class="priority-reserved__row"
                  >
                    <v-icon size="14" class="priority-reserved__lock">mdi-lock-outline</v-icon>
                    <span class="priority-reserved__name">
                      {{ sysItem.plugin_display_name }} / {{ sysItem.handler_name }}
                    </span>
                    <span class="priority-badge">
                      {{ formatPriorityDisplay(sysItem.default_priority) }}
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </section>
        </div>
      </div>
      <div v-else class="priority-editor__empty">
        <v-icon size="38">mdi-sort-variant</v-icon>
        <span>{{ tm('pluginPriorityEditor.emptyHandlers') }}</span>
      </div>
    </template>

    <!-- Detail & exact priority edit dialog -->
    <v-dialog v-model="detailDialog" max-width="480">
      <v-card v-if="editingHandler">
        <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center justify-space-between">
          <span>{{ tm('pluginPriorityEditor.detailDialogTitle') }}</span>
          <v-btn icon="mdi-close" size="small" variant="text" @click="detailDialog = false" />
        </v-card-title>
        <v-card-text class="priority-detail">
          <div class="priority-detail__meta">
            <div class="priority-detail__row">
              <span class="priority-detail__label">{{ tm('pluginPriorityEditor.fieldPlugin') }}</span>
              <span class="priority-detail__value">{{ editingHandler.plugin_display_name }} ({{ editingHandler.plugin_name }})</span>
            </div>
            <div class="priority-detail__row">
              <span class="priority-detail__label">{{ tm('pluginPriorityEditor.fieldHandler') }}</span>
              <span class="priority-detail__value priority-detail__mono">{{ editingHandler.handler_full_name }}</span>
            </div>
            <div class="priority-detail__row">
              <span class="priority-detail__label">{{ tm('pluginPriorityEditor.fieldStage') }}</span>
              <span class="priority-detail__value">{{ localizedStageLabel(editingHandler.event_type, editingHandler.event_type_label) }}</span>
            </div>
            <div v-if="editingHandler.description" class="priority-detail__row">
              <span class="priority-detail__label">{{ tm('pluginPriorityEditor.fieldDescription') }}</span>
              <span class="priority-detail__value">{{ editingHandler.description }}</span>
            </div>
            <div class="priority-detail__row">
              <span class="priority-detail__label">{{ tm('pluginPriorityEditor.fieldDefaultPriority') }}</span>
              <span class="priority-detail__value">{{ editingHandler.default_priority }}</span>
            </div>
          </div>

          <v-text-field
            v-model.number="editingPriorityInput"
            type="number"
            variant="outlined"
            density="compact"
            :label="tm('pluginPriorityEditor.customPriorityLabel')"
            :hint="tm('pluginPriorityEditor.customPriorityHint')"
            persistent-hint
            :disabled="readonly"
            class="mt-4"
          />
        </v-card-text>
        <v-card-actions>
          <v-btn
            variant="text"
            :disabled="readonly || !editingHandler.isOverridden"
            @click="resetEditingHandler"
          >
            {{ tm('pluginPriorityEditor.resetItem') }}
          </v-btn>
          <v-spacer />
          <v-btn variant="text" @click="detailDialog = false">
            {{ tm('pluginSetSelector.cancelSelection') }}
          </v-btn>
          <v-btn color="primary" variant="tonal" :disabled="readonly" @click="saveEditingHandler">
            {{ tm('pluginSetSelector.confirmSelection') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Stale overrides cleanup dialog -->
    <v-dialog v-model="staleDialog" max-width="520">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center justify-space-between">
          <span>{{ tm('pluginPriorityEditor.staleDialogTitle') }}</span>
          <v-btn icon="mdi-close" size="small" variant="text" @click="staleDialog = false" />
        </v-card-title>
        <v-card-text>
          <p class="text-body-2 text-medium-emphasis mb-3">
            {{ tm('pluginPriorityEditor.staleDialogDesc') }}
          </p>
          <div class="priority-stale-list">
            <div v-for="key in staleOverrideKeys" :key="key" class="priority-stale-item">
              <span class="priority-stale-item__key">{{ key }}</span>
              <v-btn
                icon="mdi-delete-outline"
                size="x-small"
                variant="text"
                :disabled="readonly"
                @click="resetSingleOverride(key)"
              />
            </div>
          </div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="staleDialog = false">
            {{ tm('pluginSetSelector.cancelSelection') }}
          </v-btn>
          <v-btn color="warning" variant="tonal" :disabled="readonly" @click="clearStaleOverrides">
            {{ tm('pluginPriorityEditor.clearAllStale') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import axios from 'axios'
import { useModuleI18n } from '@/i18n/composables'

const SUB_ORDER_STEP = 100

const props = defineProps({
  modelValue: {
    type: Object,
    default: () => ({})
  },
  pluginSet: {
    type: Array,
    default: () => ['*']
  },
  disabledPlugins: {
    type: Array,
    default: () => []
  },
  searchKeyword: {
    type: String,
    default: ''
  },
  readonly: {
    type: Boolean,
    default: false
  }
})

const emit = defineEmits(['update:modelValue'])
const { tm } = useModuleI18n('core/shared')

const loading = ref(false)
const hasLoadedHandlers = ref(false)
const eventTypes = ref([])
const rawHandlers = ref([])
const treeKeyword = ref('')
const expandedPlugins = reactive({})
const collapsedStages = reactive({})
const expandedReserved = reactive({})
const highlightedHandler = ref('')
const activePluginName = ref('')
const handlerRowRefs = new Map()
let highlightTimer = null

// Drag state
const draggingKey = ref('')
const draggingStage = ref('')
const draggingIndex = ref(-1)
const dragOverKey = ref('')

// Dialog state
const detailDialog = ref(false)
const editingHandler = ref(null)
const editingPriorityInput = ref(0)
const staleDialog = ref(false)

const overridesMap = computed(() => {
  if (!props.modelValue || typeof props.modelValue !== 'object' || Array.isArray(props.modelValue)) {
    return {}
  }
  return props.modelValue
})

const allLoadedHandlerKeys = computed(() => new Set(rawHandlers.value.map(h => h.handler_full_name)))

const staleOverrideKeys = computed(() => {
  if (loading.value || !hasLoadedHandlers.value) return []
  return Object.keys(overridesMap.value).filter(key => !allLoadedHandlerKeys.value.has(key))
})

const totalOverrideCount = computed(() => Object.keys(overridesMap.value).length)

function isPluginAllowedInProfile(pluginName, reserved) {
  if (reserved) return true
  const disabledSet = new Set(Array.isArray(props.disabledPlugins) ? props.disabledPlugins : [])
  if (disabledSet.has(pluginName)) return false
  const set = Array.isArray(props.pluginSet) ? props.pluginSet : ['*']
  if (set.includes('*')) return true
  return set.includes(pluginName)
}

function parseIntOrNull(val) {
  if (typeof val === 'number' && Number.isInteger(val)) return val
  return null
}

function enrichHandler(handler, baseIdx) {
  const rawOverride = !handler.reserved ? overridesMap.value[handler.handler_full_name] : null
  const overrideObj = rawOverride && typeof rawOverride === 'object' ? rawOverride : null
  const overridePriority = overrideObj ? parseIntOrNull(overrideObj.priority) : null
  const overrideSubOrder = overrideObj ? parseIntOrNull(overrideObj.sub_order) : null

  const effectivePriority = overridePriority !== null ? overridePriority : handler.default_priority
  const subOrder = overrideSubOrder !== null ? overrideSubOrder : 0
  const isOverridden = Boolean(
    overrideObj && (effectivePriority !== handler.default_priority || subOrder !== 0)
  )

  return {
    ...handler,
    baseIdx,
    effectivePriority,
    subOrder,
    isOverridden
  }
}

function compareHandlers(a, b) {
  if (a.effectivePriority !== b.effectivePriority) {
    return b.effectivePriority - a.effectivePriority
  }
  if (a.subOrder !== b.subOrder) {
    return b.subOrder - a.subOrder
  }
  return a.baseIdx - b.baseIdx
}

const visibleStages = computed(() => {
  const stageMap = new Map()
  for (const et of eventTypes.value) {
    stageMap.set(et.key, {
      key: et.key,
      label: localizedStageLabel(et.key, et.label),
      handlers: [],
      reservedHandlers: [],
      hasOverrides: false
    })
  }

  rawHandlers.value.forEach((handler, baseIdx) => {
    if (!handler.activated || !handler.enabled) return
    if (!isPluginAllowedInProfile(handler.plugin_name, handler.reserved)) return

    const bucket = stageMap.get(handler.event_type)
    if (!bucket) return

    const enriched = enrichHandler(handler, baseIdx)
    if (handler.reserved) {
      bucket.reservedHandlers.push(enriched)
    } else {
      bucket.handlers.push(enriched)
      if (enriched.isOverridden) {
        bucket.hasOverrides = true
      }
    }
  })

  const result = []
  for (const stage of stageMap.values()) {
    if (stage.handlers.length === 0 && stage.reservedHandlers.length === 0) continue
    stage.handlers.sort(compareHandlers)
    stage.reservedHandlers.sort(compareHandlers)
    result.push(stage)
  }
  return result
})

const pluginTree = computed(() => {
  const keywords = [props.searchKeyword, treeKeyword.value]
    .map(k => String(k || '').trim().toLowerCase())
    .filter(Boolean)

  const byPlugin = new Map()
  for (const stage of visibleStages.value) {
    for (const h of stage.handlers) {
      if (!byPlugin.has(h.plugin_name)) {
        byPlugin.set(h.plugin_name, {
          pluginName: h.plugin_name,
          displayName: h.plugin_display_name,
          handlers: [],
          hasOverride: false
        })
      }
      const entry = byPlugin.get(h.plugin_name)
      entry.handlers.push(h)
      if (h.isOverridden) entry.hasOverride = true
    }
  }

  let list = Array.from(byPlugin.values())
  if (keywords.length > 0) {
    list = list
      .map(group => {
        const groupText = `${group.pluginName} ${group.displayName}`.toLowerCase()
        const groupMatched = keywords.every(k => groupText.includes(k))
        if (groupMatched) return group
        const matchedHandlers = group.handlers.filter(h => {
          const text = `${h.handler_name} ${h.trigger} ${h.event_type_label} ${h.description}`.toLowerCase()
          return keywords.every(k => text.includes(k))
        })
        if (matchedHandlers.length === 0) return null
        return { ...group, handlers: matchedHandlers }
      })
      .filter(Boolean)
  }
  return list
})

function isTreeExpanded(pluginName) {
  if (expandedPlugins[pluginName] === undefined) return true
  return expandedPlugins[pluginName]
}

function setHandlerRowRef(key, el) {
  if (el) {
    handlerRowRefs.set(key, el)
  } else {
    handlerRowRefs.delete(key)
  }
}

function localizedStageLabel(key, fallback) {
  const translated = tm(`pluginPriorityEditor.stageLabel.${key}`)
  if (translated && !translated.startsWith('[MISSING:') && !translated.startsWith('[INVALID:')) {
    return translated
  }
  return fallback || key
}

function shortStageLabel(key, fallback) {
  const map = {
    AdapterMessageEvent: tm('pluginPriorityEditor.shortStage.message'),
    OnWaitingLLMRequestEvent: tm('pluginPriorityEditor.shortStage.waitingLlm'),
    OnLLMRequestEvent: tm('pluginPriorityEditor.shortStage.llmReq'),
    OnLLMResponseEvent: tm('pluginPriorityEditor.shortStage.llmResp'),
    OnAgentBeginEvent: tm('pluginPriorityEditor.shortStage.agentBegin'),
    OnAgentDoneEvent: tm('pluginPriorityEditor.shortStage.agentDone'),
    OnDecoratingResultEvent: tm('pluginPriorityEditor.shortStage.decorate'),
    OnCallingFuncToolEvent: tm('pluginPriorityEditor.shortStage.funcTool'),
    OnUsingLLMToolEvent: tm('pluginPriorityEditor.shortStage.usingTool'),
    OnLLMToolRespondEvent: tm('pluginPriorityEditor.shortStage.toolResp'),
    OnAfterMessageSentEvent: tm('pluginPriorityEditor.shortStage.afterSent'),
    OnPluginErrorEvent: tm('pluginPriorityEditor.shortStage.error')
  }
  return map[key] || fallback
}

function formatPriorityDisplay(priority) {
  if (priority >= 1e15) return 'MAX'
  return String(priority)
}

function priorityTooltip(item) {
  if (!item.isOverridden) {
    return tm('pluginPriorityEditor.tooltipDefault', { priority: item.default_priority })
  }
  return tm('pluginPriorityEditor.tooltipCustom', {
    defaultPriority: item.default_priority,
    effectivePriority: item.effectivePriority,
    subOrder: item.subOrder
  })
}

function triggerHighlight(handlerFullName, pluginName = '') {
  if (highlightTimer) clearTimeout(highlightTimer)
  highlightedHandler.value = handlerFullName
  activePluginName.value = pluginName
  highlightTimer = setTimeout(() => {
    highlightedHandler.value = ''
    activePluginName.value = ''
  }, 1800)
}

async function scrollToHandler(handlerFullName, stageKey) {
  if (collapsedStages[stageKey]) {
    collapsedStages[stageKey] = false
    await nextTick()
  }
  const el = handlerRowRefs.get(handlerFullName)
  if (el && typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
  triggerHighlight(handlerFullName)
}

function onSelectPluginNode(group) {
  expandedPlugins[group.pluginName] = !isTreeExpanded(group.pluginName)
  const first = group.handlers[0]
  if (first) {
    scrollToHandler(first.handler_full_name, first.event_type)
    triggerHighlight('', group.pluginName)
  }
}

function toggleStageCollapse(stageKey) {
  collapsedStages[stageKey] = !collapsedStages[stageKey]
}

function toggleReservedCollapse(stageKey) {
  expandedReserved[stageKey] = !expandedReserved[stageKey]
}

function emitOverrides(nextMap) {
  emit('update:modelValue', { ...nextMap })
}

function setHandlerOverride(nextMap, handler, effectivePriority, subOrder) {
  if (effectivePriority === handler.default_priority && subOrder === 0) {
    delete nextMap[handler.handler_full_name]
  } else {
    const entry = {}
    if (effectivePriority !== handler.default_priority) {
      entry.priority = effectivePriority
    }
    if (subOrder !== 0) {
      entry.sub_order = subOrder
    }
    nextMap[handler.handler_full_name] = entry
  }
}

/**
 * Sparse minimal-diff reorder:
 * Only updates the dragged handler unless same-priority sub_order integers collide,
 * in which case only items in that single priority bucket are rebalanced.
 */
function reorderStageHandler(stageKey, fromIdx, toIdx) {
  if (props.readonly || fromIdx === toIdx) return
  const stage = visibleStages.value.find(s => s.key === stageKey)
  if (!stage) return
  if (fromIdx < 0 || fromIdx >= stage.handlers.length || toIdx < 0 || toIdx >= stage.handlers.length) {
    return
  }

  const list = [...stage.handlers]
  const [moved] = list.splice(fromIdx, 1)
  const prev = toIdx > 0 ? list[toIdx - 1] : null
  const next = toIdx < list.length ? list[toIdx] : null
  const nextMap = { ...overridesMap.value }

  let targetPriority = moved.default_priority
  let targetSubOrder = 0
  let needsBucketRebalance = false

  if (!prev && next) {
    if (moved.default_priority > next.effectivePriority) {
      targetPriority = moved.default_priority
      targetSubOrder = 0
    } else {
      targetPriority = next.effectivePriority
      targetSubOrder = next.subOrder + SUB_ORDER_STEP
    }
  } else if (prev && !next) {
    if (moved.default_priority < prev.effectivePriority) {
      targetPriority = moved.default_priority
      targetSubOrder = 0
    } else {
      targetPriority = prev.effectivePriority
      targetSubOrder = prev.subOrder - SUB_ORDER_STEP
    }
  } else if (prev && next) {
    if (prev.effectivePriority === next.effectivePriority) {
      targetPriority = prev.effectivePriority
      if (prev.subOrder - next.subOrder >= 2) {
        targetSubOrder = Math.floor((prev.subOrder + next.subOrder) / 2)
      } else {
        needsBucketRebalance = true
      }
    } else {
      // Cross-bucket boundary: prev.effectivePriority > next.effectivePriority
      if (moved.default_priority < prev.effectivePriority && moved.default_priority > next.effectivePriority) {
        targetPriority = moved.default_priority
        targetSubOrder = 0
      } else if (prev.effectivePriority - next.effectivePriority >= 2) {
        targetPriority = Math.floor((prev.effectivePriority + next.effectivePriority) / 2)
        targetSubOrder = 0
      } else if (moved.default_priority === next.effectivePriority) {
        targetPriority = next.effectivePriority
        targetSubOrder = next.subOrder + SUB_ORDER_STEP
      } else {
        targetPriority = prev.effectivePriority
        targetSubOrder = prev.subOrder - SUB_ORDER_STEP
      }
    }
  }

  if (needsBucketRebalance) {
    const newOrder = [...list]
    newOrder.splice(toIdx, 0, moved)
    const bucketItems = newOrder.filter(
      item => item.handler_full_name === moved.handler_full_name || item.effectivePriority === targetPriority
    )
    const movedBucketIdx = bucketItems.findIndex(item => item.handler_full_name === moved.handler_full_name)
    const above = bucketItems.slice(0, movedBucketIdx)
    const below = bucketItems.slice(movedBucketIdx + 1)

    // Minimal sparse rebalance: only adjust the smaller side relative to sub_order=0,
    // leaving untouched default items on the larger side completely clean!
    const aboveNeedsLift = above.filter(item => item.subOrder <= 0).length
    const belowNeedsDrop = below.filter(item => item.subOrder >= 0).length

    if (aboveNeedsLift <= belowNeedsDrop) {
      // Lift `moved` and all items above it into positive sub_order space
      setHandlerOverride(nextMap, moved, targetPriority, SUB_ORDER_STEP)
      for (let i = above.length - 1; i >= 0; i--) {
        const minSubOrder = (above.length - i + 1) * SUB_ORDER_STEP
        const nextSub = Math.max(above[i].subOrder, minSubOrder)
        setHandlerOverride(nextMap, above[i], targetPriority, nextSub)
      }
    } else {
      // Drop `moved` and all items below it into negative sub_order space
      setHandlerOverride(nextMap, moved, targetPriority, -SUB_ORDER_STEP)
      for (let i = 0; i < below.length; i++) {
        const maxSubOrder = -(i + 2) * SUB_ORDER_STEP
        const nextSub = Math.min(below[i].subOrder, maxSubOrder)
        setHandlerOverride(nextMap, below[i], targetPriority, nextSub)
      }
    }
  } else {
    setHandlerOverride(nextMap, moved, targetPriority, targetSubOrder)
  }

  emitOverrides(nextMap)
}

function onDragStart(event, stageKey, handlerFullName, idx) {
  if (props.readonly) return
  draggingKey.value = handlerFullName
  draggingStage.value = stageKey
  draggingIndex.value = idx
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', handlerFullName)
  }
}

function onDragEnter(stageKey, handlerFullName) {
  if (draggingStage.value !== stageKey || draggingKey.value === handlerFullName) return
  if (dragOverKey.value !== handlerFullName) {
    dragOverKey.value = handlerFullName
  }
}

function onListDragLeave(event, stageKey) {
  if (draggingStage.value !== stageKey) return
  const container = event.currentTarget
  if (container && event.relatedTarget && container.contains(event.relatedTarget)) {
    return
  }
  dragOverKey.value = ''
}

function onDrop(stageKey, targetIdx) {
  if (draggingStage.value !== stageKey || draggingIndex.value < 0) return
  // The drop indicator is drawn at the top of targetIdx, so when dragging downward,
  // removing fromIdx shifts targetIdx left by 1 to insert immediately before it.
  const adjustedIdx = draggingIndex.value < targetIdx ? targetIdx - 1 : targetIdx
  reorderStageHandler(stageKey, draggingIndex.value, adjustedIdx)
  onDragEnd()
}

function onDragEnd() {
  draggingKey.value = ''
  draggingStage.value = ''
  draggingIndex.value = -1
  dragOverKey.value = ''
}

function openDetailDialog(item) {
  editingHandler.value = item
  editingPriorityInput.value = item.effectivePriority
  detailDialog.value = true
}

function saveEditingHandler() {
  if (!editingHandler.value || props.readonly) return
  const parsed = Number(editingPriorityInput.value)
  if (!Number.isInteger(parsed)) return
  const nextMap = { ...overridesMap.value }
  setHandlerOverride(nextMap, editingHandler.value, parsed, 0)
  emitOverrides(nextMap)
  detailDialog.value = false
}

function resetEditingHandler() {
  if (!editingHandler.value || props.readonly) return
  resetSingleOverride(editingHandler.value.handler_full_name)
  detailDialog.value = false
}

function resetSingleOverride(handlerFullName) {
  if (props.readonly) return
  const nextMap = { ...overridesMap.value }
  delete nextMap[handlerFullName]
  emitOverrides(nextMap)
}

function resetStageOverrides(stage) {
  if (props.readonly) return
  const nextMap = { ...overridesMap.value }
  for (const h of stage.handlers) {
    delete nextMap[h.handler_full_name]
  }
  emitOverrides(nextMap)
}

function resetAllOverrides() {
  if (props.readonly) return
  emitOverrides({})
}

function clearStaleOverrides() {
  if (props.readonly) return
  const nextMap = { ...overridesMap.value }
  for (const key of staleOverrideKeys.value) {
    delete nextMap[key]
  }
  emitOverrides(nextMap)
  staleDialog.value = false
}

async function fetchHandlers() {
  loading.value = true
  try {
    const res = await axios.get('/api/plugin/handlers')
    if (res.data?.status === 'ok' && res.data?.data) {
      eventTypes.value = Array.isArray(res.data.data.event_types) ? res.data.data.event_types : []
      rawHandlers.value = Array.isArray(res.data.data.handlers) ? res.data.data.handlers : []
      hasLoadedHandlers.value = true
    }
  } catch (err) {
    console.error('Failed to load plugin handlers:', err)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  fetchHandlers()
})
</script>

<style scoped>
.priority-editor {
  width: 100%;
}

.priority-editor__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.priority-editor__hint {
  color: rgba(var(--v-theme-on-surface), 0.62);
  font-size: 0.8rem;
  line-height: 1.45;
}

.priority-editor__toolbar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.priority-editor__layout {
  display: grid;
  grid-template-columns: 224px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}

.priority-editor__tree {
  position: sticky;
  top: 16px;
  max-height: calc(100vh - 220px);
  display: flex;
  flex-direction: column;
  border: 1px solid var(--config-border, rgba(var(--v-theme-on-surface), 0.12));
  border-radius: var(--astrbot-radius-card, 12px);
  background: rgb(var(--v-theme-surface));
  overflow: hidden;
}

.priority-editor__tree-search {
  padding: 10px;
  border-bottom: 1px solid var(--config-border, rgba(var(--v-theme-on-surface), 0.1));
}

.priority-editor__tree-list {
  overflow-y: auto;
  padding: 6px;
  flex: 1 1 auto;
}

.priority-editor__tree-empty {
  padding: 20px 12px;
  text-align: center;
  font-size: 0.78rem;
  color: rgba(var(--v-theme-on-surface), 0.52);
}

.priority-tree-group {
  margin-bottom: 2px;
}

.priority-tree-group__header {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 6px 8px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: rgb(var(--v-theme-on-surface));
  font-size: 0.8rem;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.14s ease;
}

.priority-tree-group__header:hover,
.priority-tree-group__header--active {
  background: rgba(var(--v-theme-primary), 0.08);
}

.priority-tree-group__chevron {
  flex: 0 0 auto;
  opacity: 0.65;
}

.priority-tree-group__name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.priority-tree-group__dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: rgb(var(--v-theme-primary));
  flex: 0 0 auto;
}

.priority-tree-group__count {
  font-size: 0.72rem;
  font-weight: 500;
  color: rgba(var(--v-theme-on-surface), 0.5);
  flex: 0 0 auto;
}

.priority-tree-group__children {
  padding-left: 16px;
  margin-top: 2px;
}

.priority-tree-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  width: 100%;
  padding: 4px 8px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.78);
  font-size: 0.76rem;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.priority-tree-item:hover,
.priority-tree-item--active {
  background: rgba(var(--v-theme-primary), 0.1);
  color: rgb(var(--v-theme-primary));
}

.priority-tree-item__name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.priority-tree-item__stage {
  flex: 0 0 auto;
  font-size: 0.68rem;
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(var(--v-theme-on-surface), 0.06);
  color: rgba(var(--v-theme-on-surface), 0.62);
}

.priority-editor__stages {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.priority-stage {
  border: 1px solid var(--config-border, rgba(var(--v-theme-on-surface), 0.12));
  border-radius: var(--astrbot-radius-card, 12px);
  background: rgb(var(--v-theme-surface));
  overflow: hidden;
}

.priority-stage__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 14px;
  cursor: pointer;
  user-select: none;
  border-bottom: 1px solid var(--config-border, rgba(var(--v-theme-on-surface), 0.08));
  background: rgba(var(--v-theme-on-surface), 0.02);
}

.priority-stage__title-wrap {
  display: flex;
  align-items: center;
  gap: 6px;
}

.priority-stage__chevron {
  opacity: 0.68;
}

.priority-stage__title {
  margin: 0;
  font-size: 0.9rem;
  font-weight: 650;
  color: rgb(var(--v-theme-on-surface));
}

.priority-stage__count {
  font-size: 0.74rem;
  padding: 1px 7px;
  border-radius: 999px;
  background: rgba(var(--v-theme-on-surface), 0.08);
  color: rgba(var(--v-theme-on-surface), 0.68);
}

.priority-stage__body {
  padding: 8px;
}

.priority-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.priority-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  transition: background-color 0.14s ease, border-color 0.14s ease, box-shadow 0.2s ease;
}

.priority-row:hover {
  background: rgba(var(--v-theme-on-surface), 0.035);
  border-color: rgba(var(--v-theme-on-surface), 0.08);
}

.priority-row--overridden {
  background: rgba(var(--v-theme-primary), 0.04);
  border-color: rgba(var(--v-theme-primary), 0.18);
}

.priority-list--dragging .priority-row {
  transition: none !important;
}

.priority-list--dragging .priority-row > * {
  pointer-events: none;
}

.priority-row--dragging {
  opacity: 0.45;
}

.priority-row--drag-over {
  box-shadow: inset 0 2px 0 0 rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.08);
}

.priority-row--highlighted {
  border-color: rgb(var(--v-theme-primary));
  box-shadow: 0 0 0 2px rgba(var(--v-theme-primary), 0.2);
}

.priority-row__handle {
  cursor: grab;
  color: rgba(var(--v-theme-on-surface), 0.42);
  display: inline-flex;
  align-items: center;
  flex: 0 0 auto;
}

.priority-row__handle:active {
  cursor: grabbing;
}

.priority-row__rank {
  width: 22px;
  text-align: center;
  font-size: 0.74rem;
  font-weight: 600;
  color: rgba(var(--v-theme-on-surface), 0.45);
  flex: 0 0 auto;
}

.priority-row__info {
  flex: 1 1 0;
  min-width: 0;
  overflow: hidden;
}

.priority-row__main {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  font-size: 0.83rem;
}

.priority-row__plugin {
  font-weight: 600;
  color: rgb(var(--v-theme-on-surface));
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  flex: 0 1 auto;
  max-width: 180px;
}

.priority-row__sep {
  color: rgba(var(--v-theme-on-surface), 0.35);
  flex: 0 0 auto;
}

.priority-row__handler {
  color: rgba(var(--v-theme-on-surface), 0.76);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1 1 auto;
  min-width: 0;
}

.priority-row__trigger {
  font-size: 0.74rem;
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(var(--v-theme-on-surface), 0.06);
  color: rgba(var(--v-theme-on-surface), 0.78);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
  flex: 0 1 auto;
  max-width: 100%;
}

.priority-row__badge-wrap {
  flex: 0 0 auto;
}

.priority-badge {
  display: inline-block;
  font-size: 0.73rem;
  font-weight: 500;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(var(--v-theme-on-surface), 0.06);
  color: rgba(var(--v-theme-on-surface), 0.68);
  white-space: nowrap;
}

.priority-badge--custom {
  background: rgba(var(--v-theme-primary), 0.14);
  color: rgb(var(--v-theme-primary));
  font-weight: 600;
}

.priority-row__actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: 0 0 auto;
  opacity: 0.45;
  transition: opacity 0.14s ease;
}

.priority-row:hover .priority-row__actions,
.priority-row:focus-within .priority-row__actions {
  opacity: 1;
}

.priority-reserved {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed rgba(var(--v-theme-on-surface), 0.1);
}

.priority-reserved__toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: rgba(var(--v-theme-on-surface), 0.56);
  font-size: 0.75rem;
  cursor: pointer;
}

.priority-reserved__toggle:hover {
  background: rgba(var(--v-theme-on-surface), 0.04);
}

.priority-reserved__list {
  margin-top: 4px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 4px 8px;
}

.priority-reserved__row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 0.78rem;
  color: rgba(var(--v-theme-on-surface), 0.6);
  padding: 4px 6px;
}

.priority-reserved__lock {
  opacity: 0.6;
}

.priority-reserved__name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.priority-editor__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  padding: 48px 16px;
  color: rgba(var(--v-theme-on-surface), 0.52);
  font-size: 0.84rem;
}

.priority-detail__meta {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.priority-detail__row {
  display: grid;
  grid-template-columns: 92px minmax(0, 1fr);
  gap: 10px;
  font-size: 0.82rem;
}

.priority-detail__label {
  color: rgba(var(--v-theme-on-surface), 0.56);
}

.priority-detail__value {
  color: rgb(var(--v-theme-on-surface));
  word-break: break-word;
}

.priority-detail__mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.76rem;
}

.priority-stale-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 260px;
  overflow-y: auto;
}

.priority-stale-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border-radius: 8px;
  background: rgba(var(--v-theme-on-surface), 0.04);
}

.priority-stale-item__key {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.76rem;
  word-break: break-all;
}

@media (max-width: 960px) {
  .priority-editor__layout {
    grid-template-columns: 1fr;
  }

  .priority-editor__tree {
    position: static;
    max-height: 240px;
  }
}
</style>
