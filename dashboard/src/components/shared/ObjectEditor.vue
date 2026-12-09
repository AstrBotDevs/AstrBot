<template>
  <div v-if="!inline" v-bind="$attrs" class="d-flex align-center justify-space-between">
    <div>
      <span v-if="!modelValue || Object.keys(modelValue).length === 0" style="color: rgb(var(--v-theme-primaryText));">
        {{ t('core.common.objectEditor.noItems') }}
      </span>
      <div v-else class="d-flex flex-wrap ga-2">
        <v-chip v-for="key in displayKeys" :key="key" size="x-small" label color="primary">
          {{ key.length > 20 ? key.slice(0, 20) + '...' : key }}
        </v-chip>
        <v-chip v-if="Object.keys(modelValue).length > maxDisplayItems" size="x-small" label color="grey-lighten-1">
          +{{ Object.keys(modelValue).length - maxDisplayItems }}
        </v-chip>
      </div>
    </div>
    <v-btn size="small" color="primary" variant="tonal" @click="openDialog">
      {{ resolveButtonText }}
    </v-btn>
  </div>

  <!-- Inline template fields with unified advanced section -->
  <div v-else v-bind="$attrs" class="object-editor-inline">
    <div v-if="Object.keys(primaryTemplates).length">
      <div v-for="(template, templateKey) in primaryTemplates" :key="templateKey" class="template-field">
        <ConfigFieldRow :label-columns="6">
          <template #title>{{ getTemplateTitle(template, templateKey) }}</template>
          <template v-if="template.hint" #hint>{{ resolveTemplateText(templateKey, 'hint', template.hint) }}</template>
          <div class="object-editor-value-group">
            <div class="object-editor-value">
              <ReasoningEffortInput
                v-if="template.render_type === 'reasoning_effort'"
                :model-value="getInlineTemplateValue(templateKey)"
                :aria-label="getTemplateTitle(template, templateKey)"
                :options="template.options"
                @update:model-value="updateInlineTemplateValue(templateKey, $event)"
              />
              <v-select
                v-else-if="template.options"
                :model-value="isInlineTemplateSet(templateKey) ? getInlineTemplateValue(templateKey) : template.default ?? null"
                :items="template.options"
                :aria-label="getTemplateTitle(template, templateKey)"
                @update:model-value="updateInlineTemplateValue(templateKey, $event)"
                density="compact"
                variant="outlined"
                hide-details
                clearable
              ></v-select>
              <v-text-field
                v-else-if="template.type === 'string'"
                :model-value="getInlineTemplateValue(templateKey)"
                @update:model-value="updateInlineTemplateValue(templateKey, $event)"
                density="compact"
                variant="outlined"
                hide-details
                :aria-label="getTemplateTitle(template, templateKey)"
                clearable
                :placeholder="t('core.common.objectEditor.omitWhenEmpty')"
              ></v-text-field>
              <ConfigNumberInput
                v-else-if="['number', 'float', 'int'].includes(template.type)"
                :model-value="getInlineTemplateValue(templateKey)"
                @update:model-value="updateInlineTemplateValue(templateKey, $event)"
                :slider="template.slider"
                :slider-preview="template.default"
                :min="template.min"
                :max="template.max"
                :integer="template.integer"
                :aria-label="getTemplateTitle(template, templateKey)"
                :placeholder="String(template.default ?? t('core.common.objectEditor.omitWhenEmpty'))"
              />
              <v-switch
                v-else-if="template.type === 'boolean' || template.type === 'bool'"
                :model-value="getInlineTemplateValue(templateKey)"
                @update:model-value="updateInlineTemplateValue(templateKey, $event)"
                density="compact"
                hide-details
                inset
                color="primary"
              ></v-switch>
            </div>
          </div>
        </ConfigFieldRow>
        <ConfigFieldDivider />
        <slot name="after-template" :template-key="templateKey" />
      </div>
    </div>

    <component
      :is="itemMeta?.inline_advanced_title ? 'details' : 'div'"
      :class="{ 'object-editor-advanced': Boolean(itemMeta?.inline_advanced_title) }"
    >
      <summary v-if="itemMeta?.inline_advanced_title" class="object-editor-advanced__summary">
        <span>{{ t(itemMeta.inline_advanced_title) }}</span>
        <v-icon class="object-editor-advanced__chevron" size="20">mdi-chevron-right</v-icon>
      </summary>

      <div class="object-editor-advanced__content">
        <div v-for="(template, templateKey) in advancedTemplates" :key="templateKey" class="template-field">
          <ConfigFieldRow :label-columns="6">
            <template #title>{{ getTemplateTitle(template, templateKey) }}</template>
            <template v-if="template.hint" #hint>{{ resolveTemplateText(templateKey, 'hint', template.hint) }}</template>
            <div class="object-editor-value-group">
              <div class="object-editor-value">
                <v-select
                  v-if="template.options"
                  :model-value="isInlineTemplateSet(templateKey) ? getInlineTemplateValue(templateKey) : template.default ?? null"
                  :items="template.options"
                  :aria-label="getTemplateTitle(template, templateKey)"
                  @update:model-value="updateInlineTemplateValue(templateKey, $event)"
                  density="compact"
                  variant="outlined"
                  hide-details
                  clearable
                ></v-select>
                <v-text-field
                  v-else-if="template.type === 'string'"
                  :model-value="getInlineTemplateValue(templateKey)"
                  @update:model-value="updateInlineTemplateValue(templateKey, $event)"
                  density="compact"
                  variant="outlined"
                  hide-details
                  :aria-label="getTemplateTitle(template, templateKey)"
                  clearable
                  :placeholder="t('core.common.objectEditor.omitWhenEmpty')"
                ></v-text-field>
                <ConfigNumberInput
                  v-else-if="['number', 'float', 'int'].includes(template.type)"
                  :model-value="getInlineTemplateValue(templateKey)"
                  @update:model-value="updateInlineTemplateValue(templateKey, $event)"
                  :slider="template.slider"
                  :slider-preview="template.default"
                  :min="template.min"
                  :max="template.max"
                  :integer="template.integer"
                  :aria-label="getTemplateTitle(template, templateKey)"
                  :placeholder="String(template.default ?? t('core.common.objectEditor.omitWhenEmpty'))"
                />
                <v-switch
                  v-else-if="template.type === 'boolean' || template.type === 'bool'"
                  :model-value="getInlineTemplateValue(templateKey)"
                  @update:model-value="updateInlineTemplateValue(templateKey, $event)"
                  density="compact"
                  hide-details
                  inset
                  color="primary"
                ></v-switch>
              </div>
            </div>
          </ConfigFieldRow>
          <ConfigFieldDivider />
        </div>

        <ConfigFieldRow>
          <template #title>{{ fieldTitle }}</template>
          <template v-if="fieldHint" #hint>{{ fieldHint }}</template>
          <div class="d-flex align-center justify-space-between">
            <div>
              <span v-if="customKeys.length === 0" style="color: rgb(var(--v-theme-primaryText));">
                {{ t('core.common.objectEditor.noItems') }}
              </span>
              <div v-else class="d-flex flex-wrap ga-2">
                <v-chip v-for="key in customDisplayKeys" :key="key" size="x-small" label color="primary">
                  {{ key.length > 20 ? key.slice(0, 20) + '...' : key }}
                </v-chip>
                <v-chip v-if="customKeys.length > maxDisplayItems" size="x-small" label color="grey-lighten-1">
                  +{{ customKeys.length - maxDisplayItems }}
                </v-chip>
              </div>
            </div>
            <v-btn size="small" color="primary" variant="tonal" @click="openDialog">
              {{ resolveButtonText }}
            </v-btn>
          </div>
        </ConfigFieldRow>
      </div>
    </component>
  </div>

  <!-- Key-Value Management Dialog -->
  <v-dialog v-model="dialog" max-width="600px">
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">
        {{ resolveDialogTitle }}
      </v-card-title>

      <v-form ref="dialogForm" @submit.prevent="confirmDialog">
        <v-card-text class="pa-4" style="max-height: 400px; overflow-y: auto;">
          <!-- Template schema fields -->
          <div v-if="Object.keys(dialogTemplates).length" class="mt-4">
            <v-divider class="mb-3"></v-divider>
            <div class="text-caption text-grey mb-2">{{ t('core.common.objectEditor.presets') }}</div>
            <div v-for="(template, templateKey) in dialogTemplates" :key="templateKey" class="template-field" :class="{ 'template-field-inactive': !isTemplateKeyAdded(templateKey) }">
              <ConfigFieldRow compact :label-columns="4">
                <template #title>{{ getTemplateTitle(template, templateKey) }}</template>
                <template v-if="template.hint" #hint>{{ resolveTemplateText(templateKey, 'hint', template.hint) }}</template>
                <div class="object-editor-value-group">
                  <div class="object-editor-value">
                    <ReasoningEffortInput
                      v-if="template.render_type === 'reasoning_effort'"
                      :model-value="getTemplateValue(templateKey)"
                      :aria-label="getTemplateTitle(template, templateKey)"
                      :options="template.options"
                      @update:model-value="updateTemplateValue(templateKey, $event)"
                    />
                    <v-select
                      v-else-if="template.options"
                      :model-value="isTemplateKeyAdded(templateKey) ? getTemplateValue(templateKey) : template.default ?? null"
                      :items="template.options"
                      :aria-label="getTemplateTitle(template, templateKey)"
                      @update:model-value="updateTemplateValue(templateKey, $event)"
                      density="compact"
                      variant="outlined"
                      hide-details
                      clearable
                    ></v-select>
                    <v-text-field
                      v-else-if="template.type === 'string'"
                      :model-value="getTemplateValue(templateKey)"
                      @update:model-value="updateTemplateValue(templateKey, $event)"
                      density="compact"
                      variant="outlined"
                      hide-details
                      :aria-label="getTemplateTitle(template, templateKey)"
                      :placeholder="t('core.common.objectEditor.placeholders.stringValue')"
                    ></v-text-field>
                    <ConfigNumberInput
                      v-else-if="['number', 'float', 'int'].includes(template.type)"
                      :model-value="getTemplateValue(templateKey)"
                      @update:model-value="updateTemplateValue(templateKey, $event)"
                      :slider="template.slider"
                      :min="template.min"
                      :max="template.max"
                      :integer="template.integer"
                      :aria-label="getTemplateTitle(template, templateKey)"
                      :placeholder="t('core.common.objectEditor.placeholders.numberValue')"
                    />
                    <v-switch
                      v-else-if="template.type === 'boolean' || template.type === 'bool'"
                      :model-value="getTemplateValue(templateKey)"
                      @update:model-value="updateTemplateValue(templateKey, $event)"
                      density="compact"
                      hide-details
                      inset
                      color="primary"
                    ></v-switch>
                  </div>
                  <v-btn
                    v-if="isTemplateKeyAdded(templateKey)"
                    icon
                    variant="text"
                    size="small"
                    color="error"
                    @click="removeKeyValuePairByKey(templateKey)"
                  >
                    <v-icon>mdi-close</v-icon>
                  </v-btn>
                </div>
              </ConfigFieldRow>
            </div>
          </div>

          <!-- Regular key-value pairs (non-template) -->
          <div v-if="nonTemplatePairs.length > 0">
            <div v-for="pair in nonTemplatePairs" :key="pair._id" class="key-value-pair">
              <ConfigFieldRow compact :label-columns="4">
                <template #label>
                  <v-text-field
                    v-model="pair.key"
                    density="compact"
                    variant="outlined"
                    hide-details="auto"
                    :rules="[
                      value => !localKeyValuePairs.some(other => other !== pair && other.key === value) || t('core.common.objectEditor.keyExists'),
                      value => !(inline && inlineTemplateKeys.has(value)) || t('core.common.objectEditor.keyExists')
                    ]"
                    :placeholder="t('core.common.objectEditor.placeholders.keyName')"
                    @focus="pair._originalKey = pair.key"
                    @blur="onKeyBlur(pair)"
                  ></v-text-field>
                </template>
                <template #default>
                  <div class="object-editor-value-group">
                    <div class="object-editor-value">
                      <v-text-field
                        v-if="pair.type === 'string'"
                        v-model="pair.value"
                        density="compact"
                        variant="outlined"
                        hide-details
                        :placeholder="t('core.common.objectEditor.placeholders.stringValue')"
                      ></v-text-field>
                      <ConfigNumberInput
                        v-else-if="['number', 'float', 'int'].includes(pair.type)"
                        v-model="pair.value"
                        :slider="pair.slider"
                        :placeholder="t('core.common.objectEditor.placeholders.numberValue')"
                        required
                      />
                      <v-switch
                        v-else-if="pair.type === 'boolean'"
                        v-model="pair.value"
                        density="compact"
                        hide-details
                        inset
                        color="primary"
                      ></v-switch>
                      <v-text-field
                        v-if="pair.type === 'json'"
                        v-model="pair.value"
                        density="compact"
                        variant="outlined"
                        hide-details="auto"
                        :placeholder="t('core.common.objectEditor.placeholders.jsonValue')"
                        @blur="validateJSON(pair)"
                        :rules="[() => { validateJSON(pair); return pair.jsonError || true }]"
                        :error-messages="pair.jsonError"
                      ></v-text-field>
                    </div>
                    <v-btn
                      icon
                      variant="text"
                      size="small"
                      color="error"
                      :aria-label="t('core.common.delete')"
                      @click="removeKeyValuePairByKey(pair.key)"
                    >
                      <v-icon>mdi-delete</v-icon>
                    </v-btn>
                  </div>
                </template>
              </ConfigFieldRow>
            </div>
          </div>

          <div v-if="localKeyValuePairs.length === 0 && Object.keys(dialogTemplates).length === 0" class="text-center py-8">
            <v-icon size="64" color="grey-lighten-1">mdi-code-json</v-icon>
            <p class="text-grey mt-4">{{ t('core.common.objectEditor.noParams') }}</p>
          </div>
        </v-card-text>

        <!-- Add new key-value pair section -->
        <v-card-text class="pa-4">
          <ConfigFieldRow compact :label-columns="4">
            <template #label>
              <v-text-field
                v-model="newKey"
                :label="t('core.common.objectEditor.newKeyLabel')"
                :aria-label="t('core.common.objectEditor.newKeyLabel')"
                density="compact"
                variant="outlined"
                hide-details
                @keyup.enter="addKeyValuePair"
              />
            </template>
            <template #default>
              <div class="object-editor-value-group">
                <div class="object-editor-value">
                  <v-select
                    v-model="newValueType"
                    :items="valueTypes"
                    :label="t('core.common.objectEditor.valueTypeLabel')"
                    density="compact"
                    variant="outlined"
                    hide-details
                  />
                </div>
                <v-btn @click="addKeyValuePair" variant="tonal" color="primary" :aria-label="t('core.common.add')">
                  <v-icon>mdi-plus</v-icon>
                  <span>{{ t('core.common.add') }}</span>
                </v-btn>
              </div>
            </template>
          </ConfigFieldRow>
        </v-card-text>

        <v-card-actions class="pa-4">
          <v-spacer></v-spacer>
          <v-btn variant="text" @click="cancelDialog">{{ t('core.common.cancel') }}</v-btn>
          <v-btn color="primary" variant="tonal" @click="confirmDialog">{{ t('core.common.confirm') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>
</template>

<script setup>
import { ref, computed } from 'vue'
import ConfigNumberInput from './ConfigNumberInput.vue'
import ConfigFieldRow from './ConfigFieldRow.vue'
import ConfigFieldDivider from './ConfigFieldDivider.vue'
import { useI18n } from '@/i18n/composables'
import { useToast } from '@/utils/toast'
import { useConfigTextResolver } from '@/composables/useConfigTextResolver'
import ReasoningEffortInput from '../provider/ReasoningEffortInput.vue'

const { t } = useI18n()
const { warning: toastWarning } = useToast()

defineOptions({ inheritAttrs: false })

const props = defineProps({
  inline: {
    type: Boolean,
    default: false
  },
  modelValue: {
    type: Object,
    required: true
  },
  itemMeta: {
    type: Object,
    default: null
  },
  pluginName: {
    type: String,
    default: ''
  },
  pluginI18n: {
    type: Object,
    default: () => ({})
  },
  configKey: {
    type: String,
    default: ''
  },
  buttonText: {
    type: String,
    default: ''
  },
  dialogTitle: {
    type: String,
    default: ''
  },
  maxDisplayItems: {
    type: Number,
    default: 1
  }
})

const { translateIfKey, resolveConfigText } = useConfigTextResolver(props)

const emit = defineEmits(['update:modelValue'])

const resolveButtonText = computed(() => props.buttonText || t('core.common.list.modifyButton'))
const resolveDialogTitle = computed(() => props.dialogTitle || t('core.common.objectEditor.dialogTitle'))

const fieldTitle = computed(() => {
  const fallback = props.itemMeta?.description || props.configKey
  if (!props.configKey) return translateIfKey(fallback) || ''
  return resolveConfigText(props.configKey, 'description', fallback) || props.configKey
})

const fieldHint = computed(() => {
  if (!props.itemMeta?.hint) return ''
  if (!props.configKey) return translateIfKey(props.itemMeta.hint) || ''
  return resolveConfigText(props.configKey, 'hint', props.itemMeta.hint)
})

const dialog = ref(false)
const dialogForm = ref(null)
const localKeyValuePairs = ref([])
const originalKeyValuePairs = ref([])
const newKey = ref('')
const newValueType = ref('string')
const nextPairId = ref(0)
const valueTypes = computed(() => [
  { title: t('core.common.objectEditor.valueTypes.string'), value: 'string' },
  { title: t('core.common.objectEditor.valueTypes.number'), value: 'number' },
  { title: t('core.common.objectEditor.valueTypes.boolean'), value: 'boolean' },
  { title: t('core.common.objectEditor.valueTypes.json'), value: 'json' }
])

const templateSchema = computed(() => {
  return props.itemMeta?.template_schema || {}
})

const primaryTemplates = computed(() => {
  if (!props.inline) return {}
  if (!props.itemMeta?.inline_advanced_title) return templateSchema.value
  const primaryKeys = new Set(props.itemMeta.inline_primary_fields || [])
  const result = {}
  for (const [key, template] of Object.entries(templateSchema.value)) {
    if (primaryKeys.has(key)) result[key] = template
  }
  return result
})

const advancedTemplates = computed(() => {
  if (!props.inline || !props.itemMeta?.inline_advanced_title) return {}
  const primaryKeys = new Set(props.itemMeta.inline_primary_fields || [])
  const result = {}
  for (const [key, template] of Object.entries(templateSchema.value)) {
    if (!primaryKeys.has(key)) result[key] = template
  }
  return result
})

// Keys rendered directly inline are excluded from the custom key-value modal.
const inlineTemplateKeys = computed(() => {
  if (!props.inline) return new Set()
  return new Set(Object.keys(templateSchema.value))
})

const dialogTemplates = computed(() => {
  return props.inline ? {} : templateSchema.value
})

const displayKeys = computed(() => {
  return Object.keys(props.modelValue || {}).slice(0, props.maxDisplayItems)
})

const customKeys = computed(() => {
  return Object.keys(props.modelValue || {}).filter(key => !inlineTemplateKeys.value.has(key))
})

const customDisplayKeys = computed(() => {
  return customKeys.value.slice(0, props.maxDisplayItems)
})

// Keep custom rows visible until a key rename has been validated on blur.
const nonTemplatePairs = computed(() => {
  return localKeyValuePairs.value.filter(pair => !pair.template)
})

function createPair({ key, value, type, slider, template, jsonError = '', _originalKey }) {
  return {
    _id: nextPairId.value++,
    key,
    value,
    type,
    slider,
    template,
    jsonError,
    _originalKey
  }
}

function isInlineTemplateSet(templateKey) {
  return Boolean(props.modelValue && Object.hasOwn(props.modelValue, templateKey))
}

function getInlineTemplateValue(templateKey) {
  const val = props.modelValue?.[templateKey]
  return val === undefined || val === null ? '' : val
}

function updateInlineTemplateValue(templateKey, newValue) {
  const updated = { ...(props.modelValue || {}) }
  if (newValue === '' || newValue === null || newValue === undefined) {
    delete updated[templateKey]
  } else {
    updated[templateKey] = newValue
  }
  emit('update:modelValue', updated)
}

function initializeLocalKeyValuePairs() {
  localKeyValuePairs.value = []
  nextPairId.value = 0
  for (const [key, value] of Object.entries(props.modelValue || {})) {
    if (props.inline && inlineTemplateKeys.value.has(key)) continue
    let _type = (typeof value) === 'object' ? 'json' : (typeof value)
    let _value = _type === 'json' ? JSON.stringify(value) : value

    const template = dialogTemplates.value[key]
    if (template) {
      _type = template.type || _type
      if (_value === undefined || _value === null) {
        _value = template.default !== undefined ? template.default : _value
      }
    }

    localKeyValuePairs.value.push(createPair({
      key,
      value: _value,
      type: _type,
      slider: template?.slider,
      template
    }))
  }
}

function openDialog() {
  initializeLocalKeyValuePairs()
  originalKeyValuePairs.value = localKeyValuePairs.value.map(pair => ({ ...pair }))
  newKey.value = ''
  newValueType.value = 'string'
  dialog.value = true
}

function addKeyValuePair() {
  const key = newKey.value.trim()
  if (key !== '') {
    const isKeyExists = localKeyValuePairs.value.some(pair => pair.key === key)
      || (props.inline && inlineTemplateKeys.value.has(key))
    if (isKeyExists) {
      toastWarning(t('core.common.objectEditor.keyExists'))
      return
    }

    let defaultValue
    switch (newValueType.value) {
      case 'number':
        defaultValue = 1
        break
      case 'boolean':
        defaultValue = false
        break
      case 'json':
        defaultValue = '{}'
        break
      default:
        defaultValue = ''
        break
    }

    const template = dialogTemplates.value[key]
    if (template) {
      updateTemplateValue(key, template.default ?? defaultValue)
    } else {
      localKeyValuePairs.value.push(createPair({
        key,
        value: defaultValue,
        type: newValueType.value
      }))
    }
    newKey.value = ''
  }
}

function validateJSON(pair) {
  try {
    JSON.parse(pair.value)
    pair.jsonError = ''
  } catch (e) {
    pair.jsonError = t('core.common.objectEditor.invalidJson')
  }
}

function removeKeyValuePairByKey(key) {
  const index = localKeyValuePairs.value.findIndex(pair => pair.key === key)
  if (index >= 0) {
    localKeyValuePairs.value.splice(index, 1)
  }
}

function onKeyBlur(pair) {
  const originalKey = pair._originalKey
  const nextKey = pair.key
  if (originalKey === undefined || originalKey === nextKey) return

  const isKeyExists = localKeyValuePairs.value.some(p => p !== pair && p.key === nextKey)
    || (props.inline && inlineTemplateKeys.value.has(nextKey))
  if (isKeyExists) {
    toastWarning(t('core.common.objectEditor.keyExists'))
    pair.key = originalKey
    return
  }

  const template = dialogTemplates.value[nextKey]
  if (template) {
    pair.type = template.type || pair.type
    if (pair.value === undefined || pair.value === null || pair.value === '') {
      if (template.default === undefined) {
        removeKeyValuePairByKey(nextKey)
        return
      }
      pair.value = template.default
    }
    pair.slider = template.slider
    pair.template = template
  } else {
    pair.slider = undefined
    pair.template = undefined
  }
}

function isTemplateKeyAdded(templateKey) {
  return localKeyValuePairs.value.some(pair => pair.key === templateKey)
}

function getTemplateValue(templateKey) {
  const pair = localKeyValuePairs.value.find(pair => pair.key === templateKey)
  if (pair) {
    return pair.value
  }
  const template = dialogTemplates.value[templateKey]
  return template?.default ?? ''
}

function updateTemplateValue(templateKey, newValue) {
  if (newValue === '' || newValue === null || newValue === undefined) {
    removeKeyValuePairByKey(templateKey)
    return
  }
  const existingIndex = localKeyValuePairs.value.findIndex(pair => pair.key === templateKey)
  const template = dialogTemplates.value[templateKey]

  if (existingIndex >= 0) {
    localKeyValuePairs.value[existingIndex].value = newValue
  } else {
    const valueType = template?.type || 'string'
    localKeyValuePairs.value.push(createPair({
      key: templateKey,
      value: newValue,
      type: valueType,
      slider: template?.slider,
      template
    }))
  }
}

async function confirmDialog() {
  if (dialogForm.value && !(await dialogForm.value.validate()).valid) return

  const updatedValue = {}
  if (props.inline) {
    // Preserve inline-rendered template keys when saving modal edits.
    for (const key of inlineTemplateKeys.value) {
      if (props.modelValue && Object.hasOwn(props.modelValue, key)) {
        updatedValue[key] = props.modelValue[key]
      }
    }
  }

  for (const pair of localKeyValuePairs.value) {
    if (Object.hasOwn(updatedValue, pair.key)) return
    if (['int', 'float', 'number'].includes(pair.type) && (pair.value === '' || pair.value == null || !Number.isFinite(Number(pair.value)))) return
    if (pair.type === 'json') {
      validateJSON(pair)
      if (pair.jsonError) return
    }
    let convertedValue = pair.value
    switch (pair.type) {
      case 'int':
        convertedValue = parseInt(pair.value, 10) || 0
        break
      case 'float':
      case 'number':
        convertedValue = Number(pair.value)
        break
      case 'bool':
      case 'boolean':
        break
      case 'json':
        convertedValue = JSON.parse(pair.value)
        break
      case 'string':
      default:
        convertedValue = String(pair.value)
        break
    }
    updatedValue[pair.key] = convertedValue
  }
  emit('update:modelValue', updatedValue)
  dialog.value = false
}

function cancelDialog() {
  localKeyValuePairs.value = originalKeyValuePairs.value.map(pair => ({ ...pair }))
  dialog.value = false
}

function getTemplateTitle(template, templateKey) {
  return resolveTemplateText(templateKey, 'name', template?.name || template?.description || templateKey)
}

function resolveTemplateText(templateKey, attr, fallback) {
  if (!props.configKey) {
    return translateIfKey(fallback) || ''
  }
  return resolveConfigText(`${props.configKey}.template_schema.${templateKey}`, attr, fallback)
}
</script>

<style scoped>
.key-value-pair {
  width: 100%;
}

.template-field {
  transition: opacity 0.2s;
}

.template-field-inactive {
  opacity: 0.8;
}

.object-editor-value-group {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}

.object-editor-value {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  align-items: center;
}

.object-editor-value-group > .v-btn {
  flex: 0 0 auto;
}

.object-editor-advanced > .object-editor-advanced__summary {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 12px 16px;
  border-radius: var(--astrbot-radius-control, 8px);
  cursor: pointer;
  list-style: none;
  font-size: 0.88rem;
  font-weight: 700;
  line-height: 1.4;
  color: rgb(var(--v-theme-on-surface));
  transition: background-color 0.2s ease;
}

.object-editor-advanced > .object-editor-advanced__summary::-webkit-details-marker {
  display: none;
}

.object-editor-advanced > .object-editor-advanced__summary:hover {
  background-color: rgba(var(--v-theme-on-surface), 0.045);
}

.object-editor-advanced > .object-editor-advanced__summary:focus-visible {
  outline: 2px solid rgb(var(--v-theme-primary));
  outline-offset: 2px;
}

.object-editor-advanced__chevron {
  transition: transform 0.2s ease;
}

.object-editor-advanced[open] > .object-editor-advanced__summary .object-editor-advanced__chevron {
  transform: rotate(90deg);
}

.object-editor-advanced__content {
  /* Restore Vuetify's inherited box sizing across the native details content boundary. */
  box-sizing: border-box;
}
</style>
