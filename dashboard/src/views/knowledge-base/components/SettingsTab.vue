<template>
  <div class="settings-tab">
    <v-card variant="outlined">
      <v-card-title class="pa-4 text-wrap">{{ t('settings.title') }}</v-card-title>

      <v-card-text class="pa-4 pa-sm-6">
        <v-form ref="formRef">
          <!-- 基本设置 -->
          <h3 class="text-h6 mb-4">{{ t('settings.basic') }}</h3>

          <v-row>
            <v-col cols="12" md="6">
              <v-text-field
                v-model.number="formData.chunk_size"
                :label="t('settings.chunkSize')"
                type="number"
                variant="outlined"
                density="comfortable"
              />
            </v-col>
            <v-col cols="12" md="6">
              <v-text-field
                v-model.number="formData.chunk_overlap"
                :label="t('settings.chunkOverlap')"
                type="number"
                variant="outlined"
                density="comfortable"
              />
            </v-col>
          </v-row>

          <!-- 检索设置 -->
          <h3 class="text-h6 mb-4 mt-6">{{ t('settings.retrieval') }}</h3>

          <v-row>
            <v-col cols="12" md="6">
              <v-text-field
                v-model.number="formData.top_k_dense"
                :label="t('settings.topKDense')"
                :rules="[validRetrievalCount]"
                min="1"
                type="number"
                variant="outlined"
                density="comfortable"
              />
            </v-col>
            <v-col cols="12" md="6">
              <v-text-field
                v-model.number="formData.top_k_sparse"
                :label="t('settings.topKSparse')"
                :rules="[validRetrievalCount]"
                min="1"
                type="number"
                variant="outlined"
                density="comfortable"
              />
            </v-col>
            <!-- <v-col cols="12" md="4">
              <v-text-field
                v-model.number="formData.top_m_final"
                :label="t('settings.topMFinal')"
                type="number"
                variant="outlined"
                density="comfortable"
              />
            </v-col> -->
          </v-row>

          <v-divider class="mb-5" />
          <div class="d-flex align-center justify-space-between flex-wrap ga-3 mb-4">
            <h4 class="text-subtitle-1 font-weight-medium">{{ t('settings.fusionWeight') }}</h4>
            <v-btn-toggle
              v-model="weightMode"
              class="weight-mode"
              role="group"
              :aria-label="t('settings.fusionWeight')"
              color="var(--weight-active)"
              variant="outlined"
              density="comfortable"
              :disabled="saving"
              mandatory
              divided
            >
              <v-btn value="global" :aria-pressed="weightMode === 'global'" class="text-none">
                <v-icon v-if="weightMode === 'global'" start>mdi-check</v-icon>
                {{ t('settings.followGlobal') }}
              </v-btn>
              <v-btn value="custom" :aria-pressed="weightMode === 'custom'" class="text-none">
                <v-icon v-if="weightMode === 'custom'" start>mdi-check</v-icon>
                {{ t('settings.customWeight') }}
              </v-btn>
            </v-btn-toggle>
          </div>

          <div class="weight-panel rounded-lg pa-3 pa-sm-4">
            <div v-if="weightMode === 'global'" class="d-flex align-center ga-2 text-body-2">
              <v-icon color="primary" size="20">mdi-information-outline</v-icon>
              {{ t('settings.followGlobalHint') }}
            </div>
            <template v-else>
              <div class="d-flex justify-space-between ga-2" aria-live="polite">
                <div class="weight-dense">
                  <div class="text-body-2">
                    <v-icon color="var(--weight-color)" size="10">mdi-circle</v-icon>
                    {{ t('settings.semantic') }}
                  </div>
                  <div class="weight-value">{{ percent.format(denseWeight) }}</div>
                </div>
                <div class="weight-sparse text-end">
                  <div class="text-body-2">
                    <v-icon color="var(--weight-color)" size="10">mdi-circle</v-icon>
                    {{ t('settings.keyword') }}
                  </div>
                  <div class="weight-value">{{ percent.format(1 - denseWeight) }}</div>
                </div>
              </div>
              <v-slider
                :model-value="densePercent"
                :name="t('settings.denseWeight')"
                :min="0"
                :max="100"
                :step="densePercent % 5 === 0 ? 5 : 0"
                :disabled="saving"
                color="primary"
                track-color="var(--sparse-color)"
                track-fill-color="primary"
                track-size="8"
                hide-details
                @update:model-value="setDensePercent"
              />
              <div class="text-body-2 text-medium-emphasis">
                {{ denseWeight === 0 ? t('settings.keywordOnly') :
                  denseWeight === 1 ? t('settings.semanticOnly') : t('settings.fusionHint') }}
              </div>
            </template>
          </div>

          <!-- 模型设置 -->
          <h3 class="text-h6 mb-4 mt-6">{{ t('settings.embeddingProvider') }}</h3>

          <v-row>
            <v-col cols="12" md="6">
              <v-select
                v-model="formData.embedding_provider_id"
                :items="embeddingProviders"
                :item-title="item => item.embedding_model || item.id"
                :item-value="'id'"
                :label="t('settings.embeddingProvider')"
                variant="outlined"
                density="comfortable"
                @update:model-value="handleEmbeddingProviderChange"
                :disabled="true"
              />
            </v-col>
            <v-col cols="12" md="6">
              <v-select
                v-model="formData.rerank_provider_id"
                :items="rerankProviders"
                :item-title="item => item.rerank_model || item.id"
                :item-value="'id'"
                :label="t('settings.rerankProvider')"
                variant="outlined"
                density="comfortable"
                clearable
              />
            </v-col>
          </v-row>

          <v-alert type="info" variant="tonal" class="mt-4">
            {{ t('settings.tips') }}
          </v-alert>

          <v-alert type="warning" variant="tonal" class="mt-4" v-if="showEmbeddingWarning">
            <strong>注意:</strong> 修改嵌入模型会导致现有的向量数据失效,建议重新上传文档。不同的嵌入模型生成的向量不兼容,可能导致检索结果不准确。
          </v-alert>
        </v-form>
      </v-card-text>

      <v-card-actions class="pa-4 flex-wrap">
        <span v-if="'dense_weight' in changes" class="text-caption text-medium-emphasis" role="status">
          {{ t('settings.unsavedWeight') }}
        </span>
        <v-spacer />
        <v-btn
          color="primary"
          variant="elevated"
          prepend-icon="mdi-content-save"
          @click="saveSettings"
          :loading="saving"
          :disabled="!hasChanges"
        >
          {{ t('settings.save') }}
        </v-btn>
      </v-card-actions>
    </v-card>

    <!-- 消息提示 -->
    <v-snackbar v-model="snackbar.show" :color="snackbar.color">
      {{ snackbar.text }}
    </v-snackbar>

    <!-- Embedding Provider修改确认对话框 -->
    <v-dialog v-model="embeddingChangeDialog" max-width="500px" persistent>
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">
          <v-icon class="mr-2">mdi-alert</v-icon>
          确认修改嵌入模型
        </v-card-title>
        <v-card-text class="pa-6">
          <v-alert type="warning" variant="tonal" class="mb-4">
            <strong>警告:</strong> 修改嵌入模型将导致以下影响:
          </v-alert>
          <ul class="text-body-2">
            <li>现有的向量数据将失效</li>
            <li>检索功能可能无法正常工作</li>
            <li>建议删除现有文档后重新上传</li>
            <li>不同嵌入模型生成的向量不兼容</li>
          </ul>
          <div class="mt-4 text-body-2">
            您确定要将嵌入模型从 <strong>{{ originalEmbeddingProvider }}</strong> 修改为 <strong>{{ pendingEmbeddingProvider }}</strong> 吗?
          </div>
        </v-card-text>
        <v-card-actions class="pa-4">
          <v-spacer />
          <v-btn variant="text" @click="cancelEmbeddingChange">
            取消
          </v-btn>
          <v-btn color="warning" variant="tonal" @click="confirmEmbeddingChange">
            确认修改
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted } from 'vue'
import { knowledgeApi, providerApi } from '@/api/v1'
import { useI18n, useModuleI18n } from '@/i18n/composables'

const { tm: t } = useModuleI18n('features/knowledge-base/detail')
const { locale } = useI18n()

const props = defineProps<{
  kb: any
}>()

const emit = defineEmits(['updated'])

const validRetrievalCount = (value: number | string) =>
  (Number.isInteger(Number(value)) && Number(value) > 0) || t('settings.positiveCount')

// Keep the draft separate from inheritance so switching modes preserves zero.
const initialCustomWeight = 0.8
const weightMode = ref<'global' | 'custom'>('global')
const denseWeight = ref(initialCustomWeight)
const densePercent = computed(() => Number((denseWeight.value * 100).toFixed(4)))
const selectedWeight = computed(() => weightMode.value === 'custom' ? denseWeight.value : null)
const percent = computed(() => new Intl.NumberFormat(locale.value, {
  style: 'percent', maximumFractionDigits: 4
}))

// Vuetify rounds the input as well as the output when a step is set.
// Keep off-grid API values exact until the user moves to a 5% step.
const setDensePercent = (value: number) => {
  const current = densePercent.value
  if (value === current) return
  const next = Math.round(value / 5) * 5
  if (value > current && next < current) denseWeight.value = (next + 5) / 100
  else if (value < current && next > current) denseWeight.value = (next - 5) / 100
  else denseWeight.value = next / 100
}

// 状态
const saving = ref(false)
const formRef = ref()
const embeddingProviders = ref<any[]>([])
const rerankProviders = ref<any[]>([])
const originalEmbeddingProvider = ref('')
const showEmbeddingWarning = ref(false)
const embeddingChangeDialog = ref(false)
const pendingEmbeddingProvider = ref('')

const snackbar = ref({
  show: false,
  text: '',
  color: 'success'
})

const showSnackbar = (text: string, color: string = 'success') => {
  snackbar.value.text = text
  snackbar.value.color = color
  snackbar.value.show = true
}

// 表单数据
const formData = ref({
  chunk_size: 512,
  chunk_overlap: 50,
  top_k_dense: 50,
  top_k_sparse: 50,
  embedding_provider_id: '',
  rerank_provider_id: ''
})

// Compare the same normalized values on load and save, including explicit clears.
const editableSettings = computed(() => ({
  chunk_size: formData.value.chunk_size,
  chunk_overlap: formData.value.chunk_overlap,
  top_k_dense: formData.value.top_k_dense,
  top_k_sparse: formData.value.top_k_sparse,
  dense_weight: selectedWeight.value,
  rerank_provider_id: formData.value.rerank_provider_id || null
}))
const initialSettings = ref<Record<string, number | string | null>>({})
const changes = computed(() => Object.fromEntries(
  Object.entries(editableSettings.value).filter(([key, value]) => value !== initialSettings.value[key])
))
const hasChanges = computed(() => Object.keys(changes.value).length > 0)

// 监听 kb 变化,更新表单
watch(() => props.kb, (kb) => {
  if (kb) {
    weightMode.value = kb.dense_weight == null ? 'global' : 'custom'
    denseWeight.value = kb.dense_weight ?? initialCustomWeight
    formData.value = {
      chunk_size: kb.chunk_size ?? 512,
      chunk_overlap: kb.chunk_overlap ?? 50,
      top_k_dense: kb.top_k_dense ?? 50,
      top_k_sparse: kb.top_k_sparse ?? 50,
      embedding_provider_id: kb.embedding_provider_id || '',
      rerank_provider_id: kb.rerank_provider_id || ''
    }
    initialSettings.value = editableSettings.value
    // 保存原始的embedding provider
    originalEmbeddingProvider.value = kb.embedding_provider_id || ''
  }
}, { immediate: true })

// 加载提供商列表
const loadProviders = async () => {
  try {
    const response = await providerApi.listByProviderType('embedding,rerank')
    if (response.data.status === 'ok') {
      embeddingProviders.value = response.data.data.filter(
        (p: any) => p.provider_type === 'embedding'
      )
      rerankProviders.value = response.data.data.filter(
        (p: any) => p.provider_type === 'rerank'
      )
    }
  } catch (error) {
    console.error('Failed to load providers:', error)
  }
}

// 处理embedding provider变更
const handleEmbeddingProviderChange = (newValue: string) => {
  if (newValue && newValue !== originalEmbeddingProvider.value) {
    // 显示警告并需要确认
    showEmbeddingWarning.value = true
    pendingEmbeddingProvider.value = newValue
    embeddingChangeDialog.value = true
  } else {
    showEmbeddingWarning.value = false
  }
}

// 确认修改embedding provider
const confirmEmbeddingChange = () => {
  formData.value.embedding_provider_id = pendingEmbeddingProvider.value
  embeddingChangeDialog.value = false
  showEmbeddingWarning.value = true
}

// 取消修改embedding provider
const cancelEmbeddingChange = () => {
  formData.value.embedding_provider_id = originalEmbeddingProvider.value
  embeddingChangeDialog.value = false
  showEmbeddingWarning.value = false
  pendingEmbeddingProvider.value = ''
}

// 保存设置
const saveSettings = async () => {
  if (saving.value || !hasChanges.value) return
  const { valid } = await formRef.value.validate()
  if (!valid || saving.value || !hasChanges.value) return

  saving.value = true
  try {
    const response = await knowledgeApi.update(props.kb.kb_id, changes.value)

    if (response.data.status === 'ok') {
      emit('updated')
    } else {
      showSnackbar(response.data.message || t('settings.saveFailed'), 'error')
    }
  } catch (error) {
    console.error('Failed to save settings:', error)
    showSnackbar(t('settings.saveFailed'), 'error')
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  loadProviders()
})
</script>

<style scoped>
.settings-tab {
  animation: fadeIn 0.3s ease;
}

.weight-panel {
  --sparse-color: #149b89;
  background: rgba(var(--v-theme-primary), 0.06);
  font-variant-numeric: tabular-nums;
}

.weight-panel :deep(.v-slider-track__background) {
  opacity: 0.85;
}

.weight-dense, .weight-sparse {
  display: flex;
  flex-direction: column;
  text-wrap: balance;
}

.weight-dense {
  --weight-color: rgb(var(--v-theme-primary));
}

.weight-sparse {
  --weight-color: var(--sparse-color);
}

.weight-value {
  color: color-mix(in srgb, var(--weight-color) 73%, rgb(var(--v-theme-on-surface)));
  font-size: 1.6rem;
  font-weight: 600;
  line-height: 1.4;
  margin-top: auto;
  padding-top: 4px;
}

.weight-panel :deep(.v-slider-thumb__surface) {
  background: rgb(var(--v-theme-surface));
  border: 3px solid currentColor;
}

.weight-mode {
  --weight-active: color-mix(in srgb, rgb(var(--v-theme-primary)) 62%, rgb(var(--v-theme-on-surface)));
  max-width: 100%;
  height: auto;
}

.weight-mode .v-btn {
  min-width: 0;
  min-height: 40px;
  height: auto;
  flex: 1 1 auto;
  padding: 8px 12px;
}

.weight-mode :deep(.v-btn__content) {
  min-width: 0;
  white-space: normal;
  text-wrap: balance;
  line-height: 1.35;
  overflow-wrap: anywhere;
}

@media (max-width: 600px) {
  .weight-mode {
    width: 100%;
  }

  .weight-mode .v-btn {
    min-height: 44px;
    padding-inline: 8px;
  }
}

@keyframes fadeIn {
  from { opacity: 0; }
  to { opacity: 1; }
}
</style>
