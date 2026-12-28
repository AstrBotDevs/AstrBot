import { computed, nextTick, ref, type Ref } from 'vue'
import { providerApi } from '@/api/v1'
import { formatContextLimit, type ProviderModelMetadata } from '@/utils/providerMetadata'

interface UseProviderModelConfigDialogOptions {
  selectedProviderSource: Ref<any | null>
  configSchema: Ref<Record<string, any>>
  getModelMetadata: (modelId: string) => ProviderModelMetadata | null | undefined
  buildModelProviderConfig?: (modelId: string) => any
  modelAlreadyConfigured?: (modelId: string) => boolean
  loadConfig: () => Promise<void> | void
  tm: (key: string, params?: Record<string, string | number>) => string
  showMessage: (message: string, color?: string) => void
}

// Adapters that send assistant history through the OpenAI Chat Completions format.
const REASONING_HISTORY_ADAPTERS = new Set([
  'openai_chat_completion',
  'openrouter_chat_completion',
  'aihubmix_chat_completion',
  'ssycloud_chat_completion',
  'mirarouter_chat_completion',
  'opencode_go_chat_completion',
  'zhipu_chat_completion',
  'xai_chat_completion',
  'longcat_chat_completion',
  'xiaomi_chat_completion'
])

const GEMINI_3_DEFAULT_REASONING_LEVELS = ['auto', 'minimal', 'low', 'medium', 'high']
const GEMINI_3_REASONING_LEVELS = {
  'gemini-3.1-pro-preview': ['auto', 'low', 'medium', 'high'],
  'gemini-3.5-flash-lite': ['auto', 'minimal', 'low', 'medium', 'high'],
  'gemini-3.8-flash': ['auto', 'low', 'medium', 'high']
}

const GEMINI_4_DEFAULT_REASONING_LEVELS = ['auto', 'low', 'medium', 'high', 'xhigh']
const GEMINI_HELIUM_REASONING_LEVELS = ['auto', 'minimal', 'low', 'medium', 'high', 'xhigh']
const GEMINI_4_REASONING_LEVELS = {
  'gemini-4-carbon': ['auto', 'low', 'medium', 'high'],
  'gemini-4-argon': ['auto', 'low', 'medium', 'high'],
  'gemini-4-neon': ['auto', 'low', 'medium', 'high', 'xhigh'],
  'gemini-4-hydrogen': ['auto', 'low', 'medium', 'high', 'xhigh'],
  'gemini-helium': GEMINI_HELIUM_REASONING_LEVELS,
  'gemini-4-helium': GEMINI_HELIUM_REASONING_LEVELS
}

function geminiReasoningLevels(modelName: string) {
  const isGemini4 = modelName.startsWith('gemini-4') || modelName === 'gemini-helium'
  if (!isGemini4 && !/^gemini-3(?:[.-]|$)/.test(modelName)) return

  const modelLevels = isGemini4 ? GEMINI_4_REASONING_LEVELS : GEMINI_3_REASONING_LEVELS
  return Object.entries(modelLevels).find(([modelId]) =>
    modelName === modelId || modelName.startsWith(`${modelId}-`)
  )?.[1] ?? (isGemini4 ? GEMINI_4_DEFAULT_REASONING_LEVELS : GEMINI_3_DEFAULT_REASONING_LEVELS)
}

export function useProviderModelConfigDialog(options: UseProviderModelConfigDialogOptions) {
  const {
    selectedProviderSource,
    configSchema,
    getModelMetadata,
    buildModelProviderConfig,
    modelAlreadyConfigured,
    loadConfig,
    tm,
    showMessage
  } = options
  const providerEditForm = ref<{
    $el: HTMLFormElement
    validate: () => Promise<{ valid: boolean }>
  } | null>(null)
  const showProviderEditDialog = ref(false)
  const providerEditData = ref<any | null>(null)
  const providerEditOriginalId = ref('')
  const providerEditMode = ref<'add' | 'edit'>('edit')
  const savingProviders = ref<string[]>([])

  const providerModelConfigSchema = computed(() => {
    if (!configSchema.value?.provider?.items) {
      return configSchema.value
    }

    const schema = JSON.parse(JSON.stringify(configSchema.value))
    const hiddenKeys = ['id', 'model']
    const modelId = providerEditData.value?.model || ''
    const modelName = modelId.toLowerCase().split('/').pop() || ''

    if (schema.provider.items.max_context_tokens) {
      schema.provider.items.max_context_tokens._special = 'model_context_window'
      schema.provider.items.max_context_tokens.default_context_limit = formatContextLimit(undefined, getModelMetadata(modelId))
    }

    const extraBody = schema.provider.items.custom_extra_body
    const adapterType = selectedProviderSource.value?.type || providerEditData.value?.type
    if (extraBody?.template_schema) {
      extraBody.render_type = 'inline'
      extraBody.inline_advanced_title = 'features.provider.providerSources.advancedConfig'
      extraBody.inline_primary_fields = ['reasoning_effort']
      const { reasoning_effort } = extraBody.template_schema
      // Older backends may still include sampling and output presets in the schema.
      extraBody.template_schema = {}
      if (reasoning_effort) {
        // Discard the generic reasoning suggestion from older schemas.
        delete reasoning_effort.default
        if (adapterType === 'googlegenai_chat_completion') {
          const options = geminiReasoningLevels(modelName)
          if (options) {
            extraBody.template_schema.reasoning_effort = {
              ...reasoning_effort,
              options: options.map(value => ({ title: tm(`models.reasoningEffort.${value}`), value }))
            }
          }
        } else {
          extraBody.template_schema.reasoning_effort = { ...reasoning_effort, render_type: 'reasoning_effort' }
        }
      }
      if (extraBody.template_schema.reasoning_effort) {
        extraBody.inline_fields_after = { reasoning_effort: 'max_context_tokens' }
      }
    }

    // Other adapters ignore the setting, so do not offer it there.
    if (!REASONING_HISTORY_ADAPTERS.has(adapterType)) {
      hiddenKeys.push('reasoning_history')
    }

    for (const key of hiddenKeys) {
      if (schema.provider.items[key]) {
        schema.provider.items[key].invisible = true
      }
    }
    return schema
  })

  const providerEditDialogTitle = computed(() => {
    const actionTitle = providerEditMode.value === 'add'
      ? tm('dialogs.config.addTitle')
      : tm('dialogs.config.editTitle')
    const providerId = providerEditData.value?.id
    return providerId ? `${actionTitle} ${providerId}` : actionTitle
  })

  function openProviderEdit(provider: any) {
    const editableProvider = JSON.parse(JSON.stringify(provider))
    const providerType = editableProvider.provider_type
      || selectedProviderSource.value?.provider_type
      || (editableProvider.provider_source_id ? 'chat_completion' : undefined)
    if (providerType === 'chat_completion' || 'max_context_tokens' in editableProvider) {
      // Older configurations use 0 for the default context window.
      const maxContextTokens = Number(editableProvider.max_context_tokens)
      editableProvider.max_context_tokens = maxContextTokens > 0 ? maxContextTokens : undefined
    }
    if (providerType === 'chat_completion') {
      editableProvider.custom_extra_body ??= {}
    }
    if (REASONING_HISTORY_ADAPTERS.has(selectedProviderSource.value?.type || editableProvider.type)) {
      editableProvider.reasoning_history ??= 'auto'
    }
    // Keep model fields together without introducing fields on other provider types.
    for (const key of ['modalities', 'max_context_tokens', 'custom_extra_body']) {
      if (key in editableProvider) {
        const value = editableProvider[key]
        delete editableProvider[key]
        editableProvider[key] = value
      }
    }
    if (editableProvider.provider_source_id) {
      delete editableProvider.reasoning
    }
    providerEditData.value = editableProvider
    providerEditOriginalId.value = provider.id
    providerEditMode.value = 'edit'
    showProviderEditDialog.value = true
  }

  function openModelAddDialog(modelId: string) {
    if (!selectedProviderSource.value) {
      showMessage(tm('providerSources.selectHint'), 'error')
      return
    }
    if (!modelId) return
    if (modelAlreadyConfigured?.(modelId)) {
      showMessage(tm('models.manualModelExists'), 'error')
      return
    }

    const newProviderConfig = buildModelProviderConfig?.(modelId)
    if (!newProviderConfig) return
    if (REASONING_HISTORY_ADAPTERS.has(selectedProviderSource.value.type)) {
      newProviderConfig.reasoning_history = 'auto'
    }

    for (const key of ['modalities', 'max_context_tokens', 'custom_extra_body']) {
      if (key in newProviderConfig) {
        const value = newProviderConfig[key]
        delete newProviderConfig[key]
        newProviderConfig[key] = value
      }
    }
    providerEditData.value = newProviderConfig
    providerEditOriginalId.value = ''
    providerEditMode.value = 'add'
    showProviderEditDialog.value = true
  }

  async function saveEditedProvider() {
    if (!providerEditData.value) return
    const form = providerEditForm.value
    if (form && !(await form.validate()).valid) {
      // Reveal validation errors in the collapsed request parameters.
      await nextTick()
      form.$el.querySelector('details:not([open]) .v-input--error')?.closest('details')?.setAttribute('open', '')
      return
    }

    savingProviders.value.push(providerEditData.value.id)
    try {
      const isAdding = providerEditMode.value === 'add'
      const sourceId = providerEditData.value.provider_source_id || selectedProviderSource.value?.id
      if (isAdding && !sourceId) {
        throw new Error(tm('providerSources.selectHint'))
      }
      const providerConfig = { ...providerEditData.value }
      if (providerConfig.max_context_tokens === '' || providerConfig.max_context_tokens == null) {
        delete providerConfig.max_context_tokens
      }
      if (providerConfig.reasoning_history === 'auto') {
        delete providerConfig.reasoning_history
      }
      const res = isAdding
        ? await providerApi.createInSource(sourceId, providerConfig)
        : await providerApi.update(
          providerEditOriginalId.value || providerEditData.value.id,
          providerConfig
      )

      if (res.data.status === 'error') {
        throw new Error(res.data.message || tm('providerSources.saveError'))
      }

      showMessage(
        res.data.message || (
          isAdding
            ? tm('models.addSuccess', { model: providerEditData.value.model })
            : tm('providerSources.saveSuccess')
        )
      )
      showProviderEditDialog.value = false
      await loadConfig()
    } catch (err: any) {
      showMessage(err.response?.data?.message || err.message || tm('providerSources.saveError'), 'error')
    } finally {
      savingProviders.value = savingProviders.value.filter(id => id !== providerEditData.value?.id)
    }
  }

  return {
    providerEditForm,
    showProviderEditDialog,
    providerEditData,
    savingProviders,
    providerModelConfigSchema,
    providerEditDialogTitle,
    openProviderEdit,
    openModelAddDialog,
    saveEditedProvider
  }
}
