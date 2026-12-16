<template>
  <div class="provider-page" :class="{ 'provider-page--embedded': embedded }">
    <v-container fluid class="pa-0">
      <div v-if="!embedded" class="provider-tabs-scroll">
        <div
          class="provider-tabs"
          role="tablist"
          :aria-label="tm('providerTypes.title')"
        >
          <button
            v-for="type in providerTypes"
            :key="type.value"
            type="button"
            class="provider-tab"
            :class="{ 'provider-tab--active': selectedProviderType === type.value }"
            role="tab"
            :aria-selected="selectedProviderType === type.value"
            @click="selectedProviderType = type.value"
          >
            <v-icon :icon="type.icon" size="16" />
            <span>{{ type.label }}</span>
          </button>
        </div>
      </div>

      <div class="provider-content">
        <div class="provider-workbench">
          <div class="provider-workbench__sidebar">
            <ProviderSourcesPanel
              :displayed-provider-sources="selectedProviderType === 'chat_completion'
                ? displayedProviderSources
                : displayedLegacyProviders"
              :selected-provider-source="selectedProviderType === 'chat_completion'
                ? selectedProviderSource
                : selectedLegacyProvider"
              :available-source-types="availableSourceTypes"
              :title="selectedProviderType === 'chat_completion' ? '' : tm('providers.title')"
              :empty-text="selectedProviderType === 'chat_completion' ? '' : getEmptyText()"
              :select-hint="selectedProviderType === 'chat_completion'
                ? ''
                : tm('providers.selectHint')"
              :delete-label="selectedProviderType === 'chat_completion'
                ? ''
                : tm('providers.deleteProvider')"
              :loading="loadingSources"
              :tm="tm"
              :resolve-source-icon="resolveSourceIcon"
              :is-monochrome-source-icon="isMonochromeSourceIcon"
              :get-source-display-name="getSourceDisplayName"
              @add-provider-source="selectedProviderType === 'chat_completion'
                ? addProviderSource($event)
                : addLegacyProvider($event)"
              @select-provider-source="selectedProviderType === 'chat_completion'
                ? selectProviderSource($event)
                : selectLegacyProvider($event)"
              @delete-provider-source="selectedProviderType === 'chat_completion'
                ? deleteProviderSource($event)
                : deleteLegacyProvider($event)"
            />
          </div>

          <div class="provider-workbench__divider"></div>

          <div class="provider-workbench__main">
            <template v-if="selectedProviderType === 'chat_completion'">
            <div v-if="selectedProviderSource" class="provider-config-shell">
              <div class="provider-config-header">
                <div class="provider-config-headline">
                  <div class="provider-config-title">{{ selectedProviderSource.id }}</div>
                  <ProviderSourceSubtitle
                    class="provider-config-subtitle"
                    :api-base="selectedProviderSource.api_base"
                    :sponsor="selectedSponsor"
                    :tm="tm"
                  />
                </div>

                <div class="provider-config-actions">
                  <v-btn
                    color="primary"
                    prepend-icon="mdi-content-save-outline"
                    :loading="savingSource"
                    :disabled="!isSourceModified"
                    variant="tonal"
                    rounded="xl"
                    @click="saveProviderSource"
                  >
                    {{ tm('providerSources.save') }}
                  </v-btn>
                </div>
              </div>

              <v-divider></v-divider>

              <v-form ref="providerSourceForm" class="provider-config-body" @submit.prevent>
                <section class="provider-section config-form">
                  <div class="provider-section-head">
                    <div class="provider-section-title">{{ tm('providers.settings') }}</div>
                  </div>
                  <AstrBotConfig
                    v-if="basicSourceConfig"
                    :iterable="basicSourceConfig"
                    :metadata="providerSourceSchema"
                    metadataKey="provider"
                    :is-editing="true"
                  />
                </section>

                <v-divider v-if="isOpenAIOAuthSupportedSource || advancedSourceConfig"></v-divider>

                <section v-if="isOpenAIOAuthSupportedSource" class="provider-section">
                  <v-card class="mb-4" variant="tonal" color="primary">
                    <v-card-title class="text-h6">{{ tm('providerSources.oauth.title') }}</v-card-title>
                    <v-card-text class="pt-2">
                      <div class="text-body-2 text-medium-emphasis mb-4">
                        {{ tm('providerSources.oauth.description') }}
                      </div>

                      <div class="d-flex flex-wrap ga-2 mb-4">
                        <v-chip :color="isOpenAIOAuthBound ? 'success' : 'default'" variant="flat">
                          {{
                            isOpenAIOAuthBound
                              ? tm('providerSources.oauth.modeOAuth')
                              : tm('providerSources.oauth.modeManual')
                          }}
                        </v-chip>
                        <v-chip v-if="openaiOauthAccountEmail" variant="outlined">
                          {{ tm('providerSources.oauth.boundAs', { email: openaiOauthAccountEmail }) }}
                        </v-chip>
                        <v-chip v-if="openaiOauthExpiresAt" variant="outlined">
                          {{
                            tm('providerSources.oauth.expiresAtShort', {
                              time: formatOpenAIOAuthTime(openaiOauthExpiresAt)
                            })
                          }}
                        </v-chip>
                      </div>

                      <v-alert v-if="isOpenAIOAuthBound" type="success" variant="tonal" class="mb-4">
                        {{ tm('providerSources.oauth.connectedHint') }}
                      </v-alert>
                      <v-alert v-else type="info" variant="tonal" class="mb-4">
                        {{ tm('providerSources.oauth.manualHint') }}
                      </v-alert>

                      <div class="d-flex flex-wrap ga-2 mb-4">
                        <v-btn
                          color="primary"
                          prepend-icon="mdi-login-variant"
                          :loading="openaiOauthLoading.start"
                          @click="startOpenAIOAuth"
                        >
                          {{ tm('providerSources.oauth.start') }}
                        </v-btn>
                        <v-btn
                          variant="tonal"
                          prepend-icon="mdi-open-in-new"
                          :disabled="!openaiAuthorizeUrl"
                          @click="openOpenAIAuthorizeUrl"
                        >
                          {{ tm('providerSources.oauth.openAuthorize') }}
                        </v-btn>
                        <v-btn
                          variant="text"
                          prepend-icon="mdi-content-copy"
                          :disabled="!openaiAuthorizeUrl"
                          @click="copyOpenAIAuthorizeUrl"
                        >
                          {{ tm('providerSources.oauth.copyAuthorize') }}
                        </v-btn>
                      </div>

                      <v-text-field
                        :model-value="openaiAuthorizeUrl"
                        :label="tm('providerSources.oauth.authorizeUrl')"
                        readonly
                        variant="solo-filled"
                        flat
                        class="mb-3"
                      ></v-text-field>

                      <v-textarea
                        v-model="openaiOauthInput"
                        :label="tm('providerSources.oauth.callbackInput')"
                        :hint="tm('providerSources.oauth.callbackHint')"
                        persistent-hint
                        rows="3"
                        auto-grow
                        variant="solo-filled"
                        flat
                        class="mb-3"
                      ></v-textarea>

                      <div class="d-flex flex-wrap ga-2">
                        <v-btn color="primary" :loading="openaiOauthLoading.complete" @click="completeOpenAIOAuth">
                          {{ tm('providerSources.oauth.complete') }}
                        </v-btn>
                        <v-btn
                          variant="tonal"
                          :disabled="!isOpenAIOAuthBound"
                          :loading="openaiOauthLoading.refresh"
                          @click="refreshOpenAIOAuth"
                        >
                          {{ tm('providerSources.oauth.refresh') }}
                        </v-btn>
                        <v-btn
                          color="error"
                          variant="tonal"
                          :disabled="!isOpenAIOAuthBound"
                          :loading="openaiOauthLoading.disconnect"
                          @click="disconnectOpenAIOAuth"
                        >
                          {{ tm('providerSources.oauth.disconnect') }}
                        </v-btn>
                      </div>
                    </v-card-text>
                  </v-card>
                </section>

                <v-divider v-if="advancedSourceConfig"></v-divider>

                <details
                  v-if="advancedSourceConfig"
                  :key="selectedProviderSource.id"
                  class="provider-section provider-section--advanced config-form"
                >
                  <summary class="provider-section-head provider-section-title">
                    {{ tm('providerSources.advancedConfig') }}
                    <v-icon class="provider-section-chevron" size="20">mdi-chevron-right</v-icon>
                  </summary>
                  <div class="provider-section-content">
                    <AstrBotConfig
                      :iterable="advancedSourceConfig"
                      :metadata="providerSourceSchema"
                      metadataKey="provider"
                      :is-editing="true"
                    />
                  </div>
                </details>

                <v-divider></v-divider>

                <section class="provider-section provider-section--models">
                  <ProviderModelsPanel
                    :entries="filteredMergedModelEntries"
                    :available-count="availableModels.length"
                    v-model:model-search="modelSearch"
                    :loading-models="loadingModels"
                    :is-source-modified="isSourceModified"
                    :supports-image-input="supportsImageInput"
                    :supports-audio-input="supportsAudioInput"
                    :supports-tool-call="supportsToolCall"
                    :supports-reasoning="supportsReasoning"
                    :format-context-limit="formatContextLimit"
                    :testing-providers="testingProviders"
                    :tm="tm"
                    @fetch-models="fetchAvailableModels"
                    @open-manual-model="openManualModelDialog"
                    @open-provider-edit="openProviderEdit"
                    @toggle-provider-enable="toggleProviderEnable"
                    @test-provider="testProvider"
                    @delete-provider="deleteProvider"
                    @add-model-provider="openModelAddDialog"
                  />
                </section>
              </v-form>
            </div>

            <div v-else class="provider-empty-state">
              <v-icon size="48" color="grey-lighten-1">mdi-cursor-default-click</v-icon>
              <p class="mt-2">{{ tm('providerSources.selectHint') }}</p>
            </div>
            </template>

            <template v-else>
            <div v-if="selectedLegacyProvider" class="provider-config-shell">
              <div class="provider-config-header">
                <div class="provider-config-headline">
                  <div class="provider-config-title">
                    {{ newSelectedProviderConfig.id || selectedLegacyProvider.id }}
                  </div>
                  <div class="provider-config-subtitle">
                    {{
                      newSelectedProviderConfig.api_base ||
                      newSelectedProviderConfig.embedding_api_base ||
                      newSelectedProviderConfig.rerank_api_base ||
                      newSelectedProviderConfig.type ||
                      'N/A'
                    }}
                  </div>
                </div>

                <div class="provider-config-actions d-flex align-center ga-2">
                  <v-btn
                    v-if="updatingMode"
                    color="primary"
                    prepend-icon="mdi-connection"
                    :loading="isProviderTesting(selectedLegacyProvider.id)"
                    :disabled="selectedLegacyProvider.enable === false"
                    variant="text"
                    rounded="xl"
                    @click="testSingleProvider(selectedLegacyProvider)"
                  >
                    {{ tm('availability.test') }}
                  </v-btn>
                  <v-btn
                    color="primary"
                    prepend-icon="mdi-content-save-outline"
                    :loading="loading"
                    :disabled="!isLegacyProviderModified"
                    variant="tonal"
                    rounded="xl"
                    @click="saveLegacyProvider"
                  >
                    {{ tm('dialogs.config.save') }}
                  </v-btn>
                </div>
              </div>

              <v-divider></v-divider>

              <v-form ref="legacyProviderForm" class="provider-config-body" @submit.prevent>
                <section class="provider-section config-form">
                  <div class="provider-section-head">
                    <div class="provider-section-title">{{ tm('providers.settings') }}</div>
                  </div>
                  <AstrBotConfig
                    :iterable="legacyConfigSections.basic"
                    :metadata="legacyConfigSchema"
                    metadataKey="provider"
                    :is-editing="updatingMode"
                  />
                </section>

                <v-divider v-if="legacyConfigSections.advanced"></v-divider>

                <details
                  v-if="legacyConfigSections.advanced"
                  :key="selectedLegacyProvider.id"
                  class="provider-section provider-section--advanced config-form"
                >
                  <summary class="provider-section-head provider-section-title">
                    {{ tm('providerSources.advancedConfig') }}
                    <v-icon class="provider-section-chevron" size="20">mdi-chevron-right</v-icon>
                  </summary>
                  <div class="provider-section-content">
                    <AstrBotConfig
                      :iterable="legacyConfigSections.advanced"
                      :metadata="legacyConfigSchema"
                      metadataKey="provider"
                      :is-editing="updatingMode"
                    />
                  </div>
                </details>
              </v-form>
            </div>

            <div v-else class="provider-empty-state">
              <v-icon size="48" color="grey-lighten-1">mdi-cursor-default-click</v-icon>
              <p class="mt-2">{{ tm('providers.selectHint') }}</p>
            </div>
            </template>
          </div>
        </div>
      </div>
    </v-container>

    <v-dialog v-model="showManualModelDialog" max-width="400">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">
          {{ tm('models.manualDialogTitle') }}
        </v-card-title>
        <v-card-text class="py-4">
          <v-text-field
            v-model="manualModelId"
            :label="tm('models.manualDialogModelLabel')"
            flat
            variant="solo-filled"
            autofocus
            clearable
          ></v-text-field>
          <v-text-field
            :model-value="manualProviderId"
            flat
            variant="solo-filled"
            :label="tm('models.manualDialogPreviewLabel')"
            persistent-hint
            :hint="tm('models.manualDialogPreviewHint')"
          ></v-text-field>
        </v-card-text>
        <v-card-actions class="pa-4">
          <v-spacer></v-spacer>
          <v-btn variant="text" @click="showManualModelDialog = false">取消</v-btn>
          <v-btn color="primary" variant="tonal" @click="confirmManualModel">添加</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="showProviderEditDialog" width="700">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">
          {{ providerEditDialogTitle }}
        </v-card-title>
        <v-card-text class="py-4 config-form">
          <v-form ref="providerEditForm" @submit.prevent="saveEditedProvider">
            <AstrBotConfig
              v-if="providerEditData"
              :iterable="providerEditData"
              :metadata="providerModelConfigSchema"
              metadataKey="provider"
              :is-editing="true"
            />
          </v-form>
        </v-card-text>
        <v-card-actions class="pa-4">
          <v-spacer></v-spacer>
          <v-btn
            variant="text"
            :disabled="savingProviders.includes(providerEditData?.id)"
            @click="showProviderEditDialog = false"
          >
            {{ tm('dialogs.config.cancel') }}
          </v-btn>
          <v-btn
            color="primary"
            variant="tonal"
            :loading="savingProviders.includes(providerEditData?.id)"
            @click="saveEditedProvider"
          >
            {{ tm('dialogs.config.save') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-snackbar v-model="snackbar.show" :color="snackbar.color" :timeout="3000" location="top">
      {{ snackbar.message }}
    </v-snackbar>

  </div>
</template>

<script setup>
import axios from 'axios'
import { computed, nextTick, ref, watch } from 'vue'
import { providerApi } from '@/api/v1'
import { useModuleI18n } from '@/i18n/composables'
import AstrBotConfig from '@/components/shared/AstrBotConfig.vue'
import ProviderModelsPanel from '@/components/provider/ProviderModelsPanel.vue'
import ProviderSourceSubtitle from '@/components/provider/ProviderSourceSubtitle.vue'
import ProviderSourcesPanel from '@/components/provider/ProviderSourcesPanel.vue'
import { useProviderModelConfigDialog } from '@/composables/useProviderModelConfigDialog'
import { useProviderSources } from '@/composables/useProviderSources'

const props = defineProps({
  embedded: { type: Boolean, default: false },
  defaultTab: {
    type: String,
    default: 'chat_completion'
  }
})

const { tm } = useModuleI18n('features/provider')

const snackbar = ref({
  show: false,
  message: '',
  color: 'success'
})

function showMessage(message, color = 'success') {
  snackbar.value = { show: true, message, color }
}

const {
  providers,
  providerSources,
  selectedProviderType,
  selectedProviderSource,
  editableProviderSource,
  selectedSponsor,
  availableModels,
  loadingSources,
  loadingModels,
  savingSource,
  testingProviders,
  isSourceModified,
  configSchema,
  providerSourceSchema,
  manualModelId,
  modelSearch,
  providerTypes,
  availableSourceTypes,
  displayedProviderSources,
  filteredMergedModelEntries,
  filteredProviders,
  basicSourceConfig,
  advancedSourceConfig,
  manualProviderId,
  resolveSourceIcon,
  isMonochromeSourceIcon,
  getSourceDisplayName,
  supportsImageInput,
  supportsAudioInput,
  supportsToolCall,
  supportsReasoning,
  getModelMetadata,
  formatContextLimit,
  updateDefaultTab,
  selectProviderSource,
  addProviderSource,
  deleteProviderSource,
  providerSourceForm,
  saveProviderSource,
  fetchAvailableModels,
  buildModelProviderConfig,
  deleteProvider,
  modelAlreadyConfigured,
  toggleProviderEnable,
  testProvider,
  loadConfig
} = useProviderSources({
  defaultTab: props.defaultTab,
  tm,
  showMessage
})

const decisionHintKeys = {
  system_one_decision: 'decisionHints',
  openai_decision: 'openaiDecisionHints'
}

const speechHintKeys = {
  deepseek_tts_api: 'deepseekTtsHints',
  deepseek_stt_api: 'deepseekSttHints',
  stepfun_tts_api: 'stepfunTtsHints'
}

const legacyConfigSchema = computed(() => {
  const schema = JSON.parse(JSON.stringify(configSchema.value || {}))
  const providerType = selectedLegacyProvider.value?.type
  if (providerType === 'volcengine_tts') {
    for (const key of ['timeout', 'volcengine_speed_ratio']) {
      const item = schema.provider?.items?.[key]
      if (item) item.required = false
    }
    return schema
  }
  const hintKey = decisionHintKeys[providerType]
  const speechHintKey = speechHintKeys[providerType]
  if (!hintKey && !speechHintKey) return schema

  const items = schema.provider?.items
  if (!items) return schema
  if (hintKey) {
    if (items.key) {
      items.key.type = 'string'
      delete items.key.items
    }
    // The schema only shows these fields for System One; every decision type uses them.
    for (const field of ['total_timeout', 'max_concurrency']) {
      if (items[field]) delete items[field].condition
    }
    if (items.api_base) items.api_base.hint = tm(`providers.${hintKey}.apiBase`)
    if (items.model && providerType === 'openai_decision') {
      items.model.hint = tm('providers.openaiDecisionHints.model')
    } else if (items.model) {
      items.model.hint = tm('providers.decisionHints.model')
    }
    if (items.custom_headers) {
      items.custom_headers.hint = tm('providers.decisionHints.customHeaders')
    }
  }
  if (speechHintKey && items.api_base) {
    items.api_base.hint = tm(`providers.${speechHintKey}.apiBase`)
  }
  if (providerType === 'stepfun_tts_api' && items.model) {
    items.model.hint = tm('providers.stepfunTtsHints.model')
  }
  return schema
})

const unsavedLegacyProviderMarker = Symbol('unsavedLegacyProvider')
const legacyProviderDrafts = ref([])
const legacyProviderForm = ref(null)
const selectedLegacyProvider = ref(null)
const newSelectedProviderConfig = ref({})
const newProviderOriginalId = ref('')
const updatingMode = ref(false)
const loading = ref(false)
const isLegacyProviderModified = ref(false)
const legacyConfigSections = computed(() => {
  const config = newSelectedProviderConfig.value
  if (!decisionHintKeys[config.type]) return { basic: config, advanced: null }

  const advancedFields = new Set([
    'timeout', 'total_timeout', 'max_concurrency',
    'proxy', 'custom_headers'
  ])
  const basic = {}
  const advanced = {}
  for (const key of Object.keys(config)) {
    const property = {
      get() {
        return config[key]
      },
      set(value) {
        config[key] = value
      }
    }
    // Keep hidden fields accessible to schema conditions in both sections.
    Object.defineProperty(basic, key, { ...property, enumerable: !advancedFields.has(key) })
    Object.defineProperty(advanced, key, { ...property, enumerable: advancedFields.has(key) })
  }
  return { basic, advanced }
})
const showManualModelDialog = ref(false)
let suppressLegacyProviderWatch = false

const displayedLegacyProviders = computed(() => [
  ...filteredProviders.value,
  ...legacyProviderDrafts.value.filter(
    (provider) => provider.provider_type === selectedProviderType.value
  )
])

const {
  providerEditForm,
  showProviderEditDialog,
  providerEditData,
  savingProviders,
  providerModelConfigSchema,
  providerEditDialogTitle,
  openProviderEdit,
  openModelAddDialog,
  saveEditedProvider
} = useProviderModelConfigDialog({
  selectedProviderSource,
  configSchema,
  getModelMetadata,
  buildModelProviderConfig,
  modelAlreadyConfigured,
  loadConfig,
  tm,
  showMessage
})

const openaiAuthorizeUrl = ref('')
const openaiOauthInput = ref('')
const openaiOauthLoading = ref({
  start: false,
  complete: false,
  refresh: false,
  disconnect: false
})

const isOpenAIOAuthSupportedSource = computed(() => {
  const source = selectedProviderSource.value
  return source?.provider === 'openai' && source?.type === 'openai_oauth_chat_completion'
})

const isOpenAIOAuthBound = computed(() => {
  return Boolean(editableProviderSource.value?.oauth_access_token) && editableProviderSource.value?.auth_mode === 'openai_oauth'
})

const openaiOauthAccountEmail = computed(() => editableProviderSource.value?.oauth_account_email || '')
const openaiOauthExpiresAt = computed(() => editableProviderSource.value?.oauth_expires_at || '')

function formatOpenAIOAuthTime(value) {
  if (!value) return ''
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString()
}

async function copyTextToClipboard(text) {
  if (!text || typeof navigator === 'undefined' || !navigator.clipboard?.writeText) {
    return false
  }
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

async function refreshSelectedProviderSource(sourceId) {
  await loadConfig()
  if (!sourceId) return
  const matchedSource = providerSources.value.find((source) => source.id === sourceId)
  if (matchedSource) {
    selectProviderSource(matchedSource)
  }
}

async function ensureSelectedProviderSourceSaved() {
  const sourceId = editableProviderSource.value?.id || selectedProviderSource.value?.id
  if (!sourceId) return ''
  if (isSourceModified.value) {
    const saved = await saveProviderSource()
    if (!saved) return ''
    await refreshSelectedProviderSource(sourceId)
  }
  return editableProviderSource.value?.id || selectedProviderSource.value?.id || sourceId
}

async function startOpenAIOAuth() {
  const sourceId = await ensureSelectedProviderSourceSaved()
  if (!sourceId) return

  openaiOauthLoading.value.start = true
  try {
    const res = await axios.post('/api/config/provider_sources/openai_oauth/start', {
      source_id: sourceId,
      config: editableProviderSource.value
    })
    if (res.data?.status !== 'ok') {
      throw new Error(res.data?.message || tm('providerSources.oauth.startError'))
    }
    openaiAuthorizeUrl.value = res.data.data?.authorize_url || ''
    openaiOauthInput.value = ''
    if (openaiAuthorizeUrl.value && typeof window !== 'undefined') {
      window.open(openaiAuthorizeUrl.value, '_blank', 'noopener,noreferrer')
    }
    showMessage(res.data?.message || tm('providerSources.oauth.startSuccess'))
  } catch (err) {
    showMessage(err.response?.data?.message || err.message || tm('providerSources.oauth.startError'), 'error')
  } finally {
    openaiOauthLoading.value.start = false
  }
}

async function copyOpenAIAuthorizeUrl() {
  const ok = await copyTextToClipboard(openaiAuthorizeUrl.value)
  if (ok) {
    showMessage(tm('providerSources.oauth.copySuccess'))
    return
  }
  showMessage(tm('providerSources.oauth.copyError'), 'error')
}

function openOpenAIAuthorizeUrl() {
  if (!openaiAuthorizeUrl.value || typeof window === 'undefined') return
  window.open(openaiAuthorizeUrl.value, '_blank', 'noopener,noreferrer')
}

async function completeOpenAIOAuth() {
  const sourceId = editableProviderSource.value?.id || selectedProviderSource.value?.id
  if (!sourceId) return
  if (!openaiOauthInput.value.trim()) {
    showMessage(tm('providerSources.oauth.authInputRequired'), 'error')
    return
  }

  openaiOauthLoading.value.complete = true
  try {
    const res = await axios.post('/api/config/provider_sources/openai_oauth/complete', {
      source_id: sourceId,
      input: openaiOauthInput.value.trim()
    })
    if (res.data?.status !== 'ok') {
      throw new Error(res.data?.message || tm('providerSources.oauth.completeError'))
    }
    openaiAuthorizeUrl.value = ''
    openaiOauthInput.value = ''
    await refreshSelectedProviderSource(sourceId)
    showMessage(res.data?.message || tm('providerSources.oauth.completeSuccess'))
  } catch (err) {
    showMessage(err.response?.data?.message || err.message || tm('providerSources.oauth.completeError'), 'error')
  } finally {
    openaiOauthLoading.value.complete = false
  }
}

async function refreshOpenAIOAuth() {
  const sourceId = editableProviderSource.value?.id || selectedProviderSource.value?.id
  if (!sourceId) return

  openaiOauthLoading.value.refresh = true
  try {
    const res = await axios.post('/api/config/provider_sources/openai_oauth/refresh', { source_id: sourceId })
    if (res.data?.status !== 'ok') {
      throw new Error(res.data?.message || tm('providerSources.oauth.refreshError'))
    }
    await refreshSelectedProviderSource(sourceId)
    showMessage(res.data?.message || tm('providerSources.oauth.refreshSuccess'))
  } catch (err) {
    showMessage(err.response?.data?.message || err.message || tm('providerSources.oauth.refreshError'), 'error')
  } finally {
    openaiOauthLoading.value.refresh = false
  }
}

async function disconnectOpenAIOAuth() {
  const sourceId = editableProviderSource.value?.id || selectedProviderSource.value?.id
  if (!sourceId) return

  openaiOauthLoading.value.disconnect = true
  try {
    const res = await axios.post('/api/config/provider_sources/openai_oauth/disconnect', { source_id: sourceId })
    if (res.data?.status !== 'ok') {
      throw new Error(res.data?.message || tm('providerSources.oauth.disconnectError'))
    }
    openaiAuthorizeUrl.value = ''
    openaiOauthInput.value = ''
    await refreshSelectedProviderSource(sourceId)
    showMessage(res.data?.message || tm('providerSources.oauth.disconnectSuccess'))
  } catch (err) {
    showMessage(err.response?.data?.message || err.message || tm('providerSources.oauth.disconnectError'), 'error')
  } finally {
    openaiOauthLoading.value.disconnect = false
  }
}

function openManualModelDialog() {
  if (!selectedProviderSource.value) {
    showMessage(tm('providerSources.selectHint'), 'error')
    return
  }
  manualModelId.value = ''
  showManualModelDialog.value = true
}

async function confirmManualModel() {
  const modelId = manualModelId.value.trim()
  if (!selectedProviderSource.value) {
    showMessage(tm('providerSources.selectHint'), 'error')
    return
  }
  if (!modelId) {
    showMessage(tm('models.manualModelRequired'), 'error')
    return
  }
  if (modelAlreadyConfigured(modelId)) {
    showMessage(tm('models.manualModelExists'), 'error')
    return
  }
  showManualModelDialog.value = false
  openModelAddDialog(modelId)
}

watch(() => props.defaultTab, (val) => {
  updateDefaultTab(val)
})

watch(() => selectedProviderSource.value?.id, () => {
  openaiAuthorizeUrl.value = ''
  openaiOauthInput.value = ''
})

watch(selectedProviderType, () => {
  selectedLegacyProvider.value = null
  newProviderOriginalId.value = ''
  updatingMode.value = false
  isLegacyProviderModified.value = false
  suppressLegacyProviderWatch = true
  newSelectedProviderConfig.value = {}
  nextTick(() => {
    suppressLegacyProviderWatch = false
  })
})

watch(newSelectedProviderConfig, (config) => {
  if (suppressLegacyProviderWatch || !selectedLegacyProvider.value) return

  isLegacyProviderModified.value = true
  if (selectedLegacyProvider.value[unsavedLegacyProviderMarker]) {
    Object.assign(
      selectedLegacyProvider.value,
      JSON.parse(JSON.stringify(config))
    )
  }
}, { deep: true })

function getEmptyText() {
  const selectedType = providerTypes.value.find(
    (type) => type.value === selectedProviderType.value
  )
  return tm('providers.empty.typed', {
    type: selectedType?.label || selectedProviderType.value
  })
}

function addLegacyProvider(name) {
  const template = configSchema.value.provider?.config_template?.[name]
  if (!template) {
    showMessage(tm('dialogs.addProvider.noTemplates'), 'error')
    return
  }

  const draft = JSON.parse(JSON.stringify(template))
  const existingIds = new Set([
    ...providers.value.map((provider) => provider.id),
    ...legacyProviderDrafts.value.map((provider) => provider.id)
  ])
  const baseId = String(draft.id || name)
  let nextId = baseId
  let counter = 1
  while (existingIds.has(nextId)) {
    nextId = `${baseId}_${counter}`
    counter += 1
  }
  draft.id = nextId
  draft[unsavedLegacyProviderMarker] = true
  legacyProviderDrafts.value.push(draft)
  selectLegacyProvider(draft)
}

function selectLegacyProvider(provider) {
  selectedLegacyProvider.value = provider
  newProviderOriginalId.value = provider[unsavedLegacyProviderMarker]
    ? ''
    : provider.id
  suppressLegacyProviderWatch = true
  newSelectedProviderConfig.value = {}

  const templates = configSchema.value.provider?.config_template || {}
  let defaultConfig = {}
  for (const key in templates) {
    if (templates[key]?.type === provider.type) {
      defaultConfig = templates[key]
      break
    }
  }

  const mergeConfigWithOrder = (target, source, reference) => {
    if (source && typeof source === 'object' && !Array.isArray(source)) {
      for (const key in source) {
        if (Object.prototype.hasOwnProperty.call(source, key)) {
          if (typeof source[key] === 'object' && source[key] !== null) {
            target[key] = Array.isArray(source[key]) ? [...source[key]] : { ...source[key] }
          } else {
            target[key] = source[key]
          }
        }
      }
    }

    for (const key in reference) {
      if (typeof reference[key] === 'object' && reference[key] !== null) {
        if (!(key in target)) {
          if (Array.isArray(reference[key])) {
            target[key] = [...reference[key]]
          } else {
            target[key] = {}
          }
        }
        if (!Array.isArray(reference[key])) {
          mergeConfigWithOrder(
            target[key],
            source && source[key] ? source[key] : {},
            reference[key]
          )
        }
      } else if (!(key in target)) {
        target[key] = reference[key]
      }
    }
  }

  if (defaultConfig) {
    mergeConfigWithOrder(newSelectedProviderConfig.value, provider, defaultConfig)
  }
  if (provider.type === 'system_one_decision') {
    delete newSelectedProviderConfig.value.probability_tolerance
  }

  updatingMode.value = !provider[unsavedLegacyProviderMarker]
  isLegacyProviderModified.value = Boolean(provider[unsavedLegacyProviderMarker])
  nextTick(() => {
    suppressLegacyProviderWatch = false
  })
}

async function saveLegacyProvider() {
  if (!selectedLegacyProvider.value) return
  if (selectedLegacyProvider.value.type !== 'volcengine_tts'
    && legacyProviderForm.value && !(await legacyProviderForm.value.validate()).valid) return

  loading.value = true
  const wasUpdating = updatingMode.value
  const selectedDraft = selectedLegacyProvider.value
  const savedId = newSelectedProviderConfig.value.id
  try {
    if (wasUpdating) {
      const res = await providerApi.update(
        newProviderOriginalId.value,
        newSelectedProviderConfig.value
      )
      if (res.data.status === 'error') {
        throw new Error(res.data.message || '更新失败!')
      }
      showMessage(res.data.message || '更新成功!')
    } else {
      const res = await providerApi.create(newSelectedProviderConfig.value)
      if (res.data.status === 'error') {
        throw new Error(res.data.message || '添加失败!')
      }
      showMessage(res.data.message || '添加成功!')
      legacyProviderDrafts.value = legacyProviderDrafts.value.filter(
        (provider) => provider !== selectedDraft
      )
    }

    await loadConfig()
    const savedProvider = providers.value.find((provider) => provider.id === savedId)
    if (savedProvider) {
      selectLegacyProvider(savedProvider)
      isLegacyProviderModified.value = false
    }
  } catch (err) {
    showMessage(err.response?.data?.message || err.message, 'error')
  } finally {
    loading.value = false
  }
}

async function deleteLegacyProvider(provider) {
  if (provider[unsavedLegacyProviderMarker]) {
    legacyProviderDrafts.value = legacyProviderDrafts.value.filter(
      (draft) => draft !== provider
    )
    if (selectedLegacyProvider.value === provider) {
      selectedLegacyProvider.value = null
      newSelectedProviderConfig.value = {}
      newProviderOriginalId.value = ''
      updatingMode.value = false
      isLegacyProviderModified.value = false
    }
    return
  }

  const deleted = await deleteProvider(provider)
  if (deleted && selectedLegacyProvider.value?.id === provider.id) {
    selectedLegacyProvider.value = null
    newSelectedProviderConfig.value = {}
    newProviderOriginalId.value = ''
    updatingMode.value = false
    isLegacyProviderModified.value = false
  }
}

function isProviderTesting(providerId) {
  return testingProviders.value.includes(providerId)
}

async function testSingleProvider(provider) {
  if (isProviderTesting(provider.id)) return
  if (provider.enable === false) {
    showMessage('该提供商未被用户启用', 'error')
    return
  }
  await testProvider(provider)
}
</script>

<style scoped>
.provider-page {
  --provider-surface: rgb(var(--v-theme-surface));
  --provider-border: rgba(var(--v-theme-on-surface), 0.08);
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  overflow: hidden;
  width: 100%;
}

.provider-page > .v-container {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}

.provider-page--embedded .provider-content {
  max-width: none;
  padding: 0;
}

.provider-page--embedded .provider-workbench {
  border: 0;
  border-radius: 0;
}

.provider-tabs-scroll {
  flex: 0 0 auto;
  overflow-x: auto;
  padding: 4px 12px 8px;
  scrollbar-width: none;
}

.provider-tabs-scroll::-webkit-scrollbar {
  display: none;
}

.provider-tabs {
  align-items: center;
  display: inline-flex;
  gap: 2px;
  min-width: max-content;
}

.provider-tab {
  align-items: center;
  background: transparent;
  border: 0;
  border-radius: var(--astrbot-radius-control);
  color: rgba(var(--v-theme-on-surface), 0.58);
  cursor: pointer;
  display: inline-flex;
  font: inherit;
  font-size: 0.8125rem;
  font-weight: 500;
  gap: 6px;
  height: 34px;
  padding: 0 12px;
  white-space: nowrap;
}

.provider-tab:hover {
  background: rgba(var(--v-theme-on-surface), 0.045);
  color: rgba(var(--v-theme-on-surface), 0.78);
}

.provider-tab--active {
  background: rgba(var(--v-theme-on-surface), 0.065);
  color: rgba(var(--v-theme-on-surface), 0.86);
}

.provider-tab--active:hover {
  background: rgba(var(--v-theme-on-surface), 0.09);
  color: rgba(var(--v-theme-on-surface), 0.9);
}

.provider-content {
  container: provider-workbench / inline-size;
  display: flex;
  flex: 1;
  margin: 0 auto;
  max-width: 1200px;
  min-height: 0;
  padding: 16px 12px 12px;
  width: 100%;
}

.provider-workbench {
  border: 1px solid var(--provider-border);
  border-radius: var(--astrbot-radius-card);
  background: var(--provider-surface);
  display: grid;
  flex: 1;
  grid-template-columns: minmax(280px, 320px) 1px minmax(0, 1fr);
  min-height: 0;
  overflow: hidden;
  width: 100%;
}

.provider-workbench__sidebar,
.provider-workbench__main {
  min-height: 0;
  min-width: 0;
  overflow: hidden;
}

.provider-workbench__divider {
  background: var(--provider-border);
}

.provider-workbench__main {
  display: flex;
  overflow: auto;
}

.provider-config-shell {
  container: provider-config / inline-size;
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.provider-config-header {
  background: var(--provider-surface);
  display: flex;
  flex-wrap: wrap;
  flex: 0 0 auto;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  padding: 18px 22px 14px;
  position: relative;
  z-index: 1;
}

.provider-config-shell > :deep(.v-divider) {
  flex: 0 0 auto;
}

.provider-config-headline {
  min-width: 0;
}

.provider-config-title {
  font-size: 21px;
  line-height: 1.1;
  font-weight: 680;
  letter-spacing: -0.03em;
  overflow-wrap: anywhere;
}

.provider-config-subtitle {
  margin-top: 6px;
  color: rgba(var(--v-theme-on-surface), 0.62);
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.provider-config-actions {
  flex-shrink: 0;
}

.provider-config-body {
  flex: 1;
  min-height: 0;
  overscroll-behavior: contain;
  overflow: auto;
  scrollbar-gutter: stable;
}

.provider-section {
  padding: 18px 22px;
}

.provider-section--models {
  padding-top: 16px;
}

.provider-section--models :deep(.provider-models-list--available) {
  max-height: none;
  overflow: visible;
}

.provider-section-head {
  margin-bottom: 10px;
}

.provider-section-title {
  font-size: 16px;
  font-weight: 650;
  line-height: 1.4;
}

.provider-section--advanced > summary {
  display: flex;
  align-items: center;
  gap: 4px;
  cursor: pointer;
  list-style: none;
}

.provider-section--advanced > summary::-webkit-details-marker {
  display: none;
}

.provider-section--advanced:not([open]) > summary {
  margin-bottom: 0;
}

.provider-section--advanced[open] .provider-section-chevron {
  transform: rotate(90deg);
}

.provider-section-content {
  /* Restore Vuetify's inherited box sizing across the native details content boundary. */
  box-sizing: border-box;
}

.provider-empty-state {
  flex: 1;
  min-height: 420px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  color: rgba(var(--v-theme-on-surface), 0.56);
}

@container provider-workbench (max-width: 960px) {
  .provider-workbench {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto 1px minmax(0, 1fr);
  }

  .provider-workbench__divider {
    height: 1px;
  }

  .provider-config-header {
    flex-direction: column;
    align-items: stretch;
    padding: 16px;
  }

  .provider-config-actions :deep(.v-btn) {
    width: 100%;
  }

  .provider-config-actions {
    align-items: stretch !important;
    flex-direction: column;
    width: 100%;
  }

  .provider-section {
    padding: 16px;
  }
}

@media (max-width: 600px) {
  .provider-tabs-scroll {
    padding-inline: 4px;
  }

  .provider-tab {
    padding-inline: 11px;
  }

  .provider-config-title {
    font-size: 18px;
  }

  .provider-empty-state {
    min-height: 260px;
    padding: 24px;
  }
}
</style>

<style scoped src="@/styles/config-form.css"></style>
