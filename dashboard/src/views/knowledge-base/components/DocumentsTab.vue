<template>
  <div class="documents-tab">
    <!-- 操作栏 -->
    <div class="action-bar mb-4">
      <div class="document-actions">
        <v-btn prepend-icon="mdi-upload" color="primary" variant="outlined" @click="showUploadDialog = true">
          {{ t('documents.upload') }}
        </v-btn>
        <v-btn v-if="selectedDocumentIds.length > 0" prepend-icon="mdi-delete" color="error"
          variant="tonal" :disabled="loading || deleting || batchDeleting"
          @click="confirmBatchDelete">
          {{ t('documents.batchDelete') }} ({{ selectedDocumentIds.length }})
        </v-btn>
      </div>
      <v-text-field v-model="searchQuery" prepend-inner-icon="mdi-magnify" :placeholder="t('documents.searchPlaceholder')" variant="outlined"
        density="compact" hide-details clearable style="max-width: 300px" />
    </div>

    <v-card v-if="activeUploads.size" variant="outlined" class="mb-4">
      <template v-for="[id, task] in activeUploads" :key="id">
        <div v-for="file in getVisibleTaskFiles(task)" :key="`${id}-${file.key}`" class="pa-3">
          <div class="d-flex align-center">
            <v-icon :color="getFileColor(getUploadFileType(file.name))" size="18" class="mr-2">
              {{ getFileIcon(getUploadFileType(file.name)) }}
            </v-icon>
            <span class="font-weight-medium text-truncate">{{ file.name || t('documents.uploading') }}</span>
          </div>
          <div class="text-caption text-medium-emphasis mb-1">
            {{ getStageText(file.progress?.stage || 'waiting') }}
            <span v-if="file.progress?.current != null && file.progress?.total">
              ({{ file.progress.current }} / {{ file.progress.total }})
            </span>
          </div>
          <v-progress-linear
            :model-value="getUploadPercentage(file.progress)"
            :indeterminate="isIndeterminateProgress(file.progress)"
            :aria-label="file.name || t('documents.uploading')"
            color="primary"
            height="4"
            rounded
            striped
          />
        </div>
      </template>
    </v-card>

    <!-- 文档列表 -->
    <v-card variant="outlined">
      <v-data-table-server v-model="selectedDocumentIds" item-value="doc_id" item-selectable="selectable"
        show-select select-strategy="page" :headers="headers" :items="selectableDocuments" :loading="loading"
        :items-per-page-options="[10, 25, 50, 100]"
        :items-per-page="pageSize" :page="page" :items-length="total"
        @update:page="onPageChange" @update:items-per-page="onItemsPerPageChange">
        <template #item.doc_name="{ item }">
          <div class="d-flex align-center gap-2">
            <v-icon :color="getFileColor(item.file_type)" class="mr-2">
              {{ getFileIcon(item.file_type) }}
            </v-icon>
            <div class="flex-grow-1" style="padding: 4px 0px;">
              <span class="font-weight-medium">{{ item.doc_name }}</span>
            </div>
          </div>
        </template>

        <template #item.file_size="{ item }">
          {{ formatFileSize(item.file_size) }}
        </template>

        <template #item.created_at="{ item }">
          {{ formatDate(item.created_at) }}
        </template>

        <template #item.actions="{ item }">
          <v-btn icon="mdi-eye" variant="text" size="small" color="info" @click="viewDocument(item)" />
          <v-btn icon="mdi-delete" variant="text" size="small" color="error"
            :disabled="item.uploading || loading || deleting || batchDeleting" @click="confirmDelete(item)" />
        </template>

        <template #no-data>
          <div v-if="!activeUploads.size" class="text-center py-8">
            <v-icon size="64" color="grey-lighten-2">mdi-file-document-outline</v-icon>
            <p class="mt-4 text-medium-emphasis">{{ t('documents.empty') }}</p>
          </div>
        </template>
      </v-data-table-server>
    </v-card>

    <!-- 上传对话框 -->
    <v-dialog v-model="showUploadDialog" max-width="650px" persistent @after-enter="initUploadSettings">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center">
          <span>{{ t('upload.title') }}</span>
          <v-spacer />
          <v-btn icon="mdi-close" variant="text" @click="closeUploadDialog" />
        </v-card-title>

        <v-tabs v-model="uploadMode" grow class="mb-4">
          <v-tab value="file">{{ t('upload.fileUpload') }}</v-tab>
          <v-tab value="url">
            {{ t('upload.fromUrl') }}
            <v-badge color="warning" :content="t('upload.beta')" inline class="ml-2" />
          </v-tab>
        </v-tabs>

        <v-card-text class="pa-6 pt-2">
          <v-window v-model="uploadMode">
            <!-- 文件上传 -->
            <v-window-item value="file">
              <!-- 文件选择 -->
              <div class="upload-dropzone" :class="{ 'dragover': isDragging }" @drop.prevent="handleDrop"
                @dragover.prevent="isDragging = true" @dragleave="isDragging = false" @click="fileInput?.click()">
                <v-icon size="64" color="primary">mdi-cloud-upload</v-icon>
                <p class="mt-4 text-h6">{{ t('upload.dropzone') }}</p>
                <p class="text-caption text-medium-emphasis mt-2">{{ t('upload.supportedFormats') }}</p>
                <p class="text-caption text-medium-emphasis">{{ t('upload.maxSize') }}</p>
                <input ref="fileInput" type="file" multiple hidden accept=".txt,.md,.markdown,.rst,.adoc,.pdf,.docx,.epub,.xls,.xlsx"
                  @change="handleFileSelect" />
              </div>

              <div v-if="selectedFiles.length > 0" class="mt-4">
                <div class="d-flex align-center justify-space-between mb-2">
                  <span class="text-subtitle-2">已选择 {{ selectedFiles.length }} 个文件</span>
                  <v-btn variant="text" size="small" @click="selectedFiles = []">清空</v-btn>
                </div>
                <div class="files-list">
                  <div v-for="(file, index) in selectedFiles" :key="index"
                    class="file-item pa-3 mb-2 rounded bg-surface-variant">
                    <div class="d-flex align-center justify-space-between">
                      <div class="d-flex align-center gap-2">
                        <v-icon>{{ getFileIcon(file.name) }}</v-icon>
                        <div>
                          <div class="font-weight-medium">{{ file.name }}</div>
                          <div class="text-caption">{{ formatFileSize(file.size) }}</div>
                        </div>
                      </div>
                      <v-btn icon="mdi-close" variant="text" size="small" @click="removeFile(index)" />
                    </div>
                  </div>
                </div>
              </div>
            </v-window-item>

            <!-- URL上传 -->
            <v-window-item value="url" class="pt-2">
              <!-- Tavily Key 快速配置 -->
              <div v-if="tavilyConfigStatus === 'not_configured' || tavilyConfigStatus === 'error'" class="mb-4">
                <v-alert :type="tavilyConfigStatus === 'error' ? 'error' : 'info'" variant="tonal" density="compact">
                  <div class="d-flex align-center justify-space-between">
                    <span>
                      {{ tavilyConfigStatus === 'error' ? '检查网页搜索配置失败' : '使用此功能需要配置 Tavily Key' }}
                    </span>
                    <v-btn size="small" variant="tonal" @click="showTavilyDialog = true">
                      配置
                    </v-btn>
                  </div>
                </v-alert>
              </div>

              <v-text-field v-model="uploadUrl" :label="t('upload.urlPlaceholder')" variant="outlined" clearable :disabled="tavilyConfigStatus === 'not_configured'"
                autofocus :hint="t('upload.urlHint', { supported: 'HTML' })" persistent-hint />
            </v-window-item>
          </v-window>

          <!-- 清洗设置 (仅在URL模式下显示) -->
          <div v-if="uploadMode === 'url'" class="mt-6">
            <div class="d-flex align-center mb-4">
              <h3 class="text-h6">{{ t('upload.cleaningSettings') }}</h3>
            </div>
            <v-row>
              <v-col cols="12" sm="4">
                <v-switch v-model="uploadSettings.enable_cleaning" :label="t('upload.enableCleaning')" color="primary" />
              </v-col>
              <v-col cols="12" sm="8">
                <v-select v-model="uploadSettings.cleaning_provider_id" :items="llmProviders" item-title="id"
                  item-value="id" :label="t('upload.cleaningProvider')" :hint="t('upload.cleaningProviderHint')"
                  persistent-hint variant="outlined" density="compact" :disabled="!uploadSettings.enable_cleaning" />
              </v-col>
            </v-row>
          </div>

          <!-- 分块设置 -->
          <div class="mt-6">
            <div class="d-flex align-center mb-4">
              <h3 class="text-h6">{{ t('upload.chunkSettings') }}</h3>
            </div>
            <v-row>
              <v-col cols="12" sm="6">
                <v-text-field v-model.number="uploadSettings.chunk_size" :label="t('upload.chunkSize')"
                  :hint="t('upload.chunkSizeHint')" persistent-hint type="number" variant="outlined" density="compact"
                  :placeholder="props.kb?.chunk_size?.toString() || '512'" />
              </v-col>
              <v-col cols="12" sm="6">
                <v-text-field v-model.number="uploadSettings.chunk_overlap" :label="t('upload.chunkOverlap')"
                  :hint="t('upload.chunkOverlapHint')" persistent-hint type="number" variant="outlined"
                  density="compact" :placeholder="props.kb?.chunk_overlap?.toString() || '50'" />
              </v-col>
            </v-row>
          </div>

          <div class="mt-2">
            <h3 class="text-h6 mb-4">{{ t('upload.batchSettings') }}</h3>
            <v-row>
              <v-col cols="12" sm="4">
                <v-text-field v-model.number="uploadSettings.batch_size" :label="t('upload.batchSize')" hint="每批处理的文本数量"
                  persistent-hint type="number" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" sm="4">
                <v-text-field v-model.number="uploadSettings.tasks_limit" :label="t('upload.tasksLimit')"
                  hint="并发任务数量限制" persistent-hint type="number" variant="outlined" density="compact" />
              </v-col>
              <v-col cols="12" sm="4">
                <v-text-field v-model.number="uploadSettings.max_retries" :label="t('upload.maxRetries')"
                  hint="失败时的最大重试次数" persistent-hint type="number" variant="outlined" density="compact" />
              </v-col>
            </v-row>
          </div>



        </v-card-text>

        <v-card-actions class="pa-4">
          <v-spacer />
          <v-btn variant="text" @click="closeUploadDialog" :disabled="uploading">
            {{ t('upload.cancel') }}
          </v-btn>
          <v-btn color="primary" variant="tonal" @click="startUpload" :loading="uploading"
            :disabled="isUploadDisabled">
            {{ t('upload.submit') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 删除确认对话框 -->
    <v-dialog v-model="showDeleteDialog" max-width="450px">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ t('documents.delete') }}</v-card-title>
        <v-card-text class="pa-6">
          <p>{{ t('documents.deleteConfirm', { name: deleteTarget?.doc_name || '' }) }}</p>
          <v-alert type="error" variant="tonal" density="compact" class="mt-4">
            {{ t('documents.deleteWarning') }}
          </v-alert>
        </v-card-text>
        <v-card-actions class="pa-4">
          <v-spacer />
          <v-btn variant="text" @click="showDeleteDialog = false">取消</v-btn>
          <v-btn color="error" variant="tonal" @click="deleteDocument" :loading="deleting">
            删除
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="showBatchDeleteDialog" max-width="520px" :persistent="batchDeleting">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ t('documents.batchDeleteTitle') }}</v-card-title>
        <v-card-text class="pa-6">
          <p>{{ t('documents.batchDeleteConfirm', { count: batchDeleteTargets.length }) }}</p>
          <v-list density="compact">
            <v-list-item v-for="doc in batchDeleteTargets" :key="doc.doc_id"
              :title="doc.doc_name" />
          </v-list>
          <v-alert type="error" variant="tonal" density="compact">
            {{ t('documents.deleteWarning') }}
          </v-alert>
        </v-card-text>
        <v-card-actions class="pa-4">
          <v-spacer />
          <v-btn variant="text" :disabled="batchDeleting" @click="showBatchDeleteDialog = false">
            {{ t('upload.cancel') }}
          </v-btn>
          <v-btn color="error" variant="tonal" :loading="batchDeleting"
            :disabled="batchDeleteTargets.length === 0" @click="deleteSelectedDocuments">
            {{ t('documents.delete') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 消息提示 -->
    <v-snackbar v-model="snackbar.show" :color="snackbar.color">
      {{ snackbar.text }}
    </v-snackbar>

    <!-- Tavily Key 配置对话框 -->
    <TavilyKeyDialog v-model="showTavilyDialog" @success="onTavilyKeySet" />
  </div>
</template>

<script setup lang="ts">
import TavilyKeyDialog from './TavilyKeyDialog.vue'
import { ref, watch, onMounted, onUnmounted, computed } from 'vue'
import { useRouter } from 'vue-router'
import { configProfileApi, knowledgeApi, providerApi } from '@/api/v1'
import { useI18n, useModuleI18n } from '@/i18n/composables'
import { useToast } from '@/utils/toast'

interface UploadProgress {
  file_index?: number
  file_name?: string
  stage?: string
  current?: number
  total?: number
}

interface UploadTaskState {
  files: string[]
  progress?: UploadProgress
  consecutiveErrors: number
  timer?: number
}

const POLL_INTERVAL_MS = 500
const POLL_RETRY_DELAY_MS = 1500
const MAX_POLL_ERRORS = 5
const MAX_LOAD_UPLOADS_RETRIES = 2

const { tm: t } = useModuleI18n('features/knowledge-base/detail')
const { locale } = useI18n()
const router = useRouter()
const toast = useToast()

const props = defineProps<{
  kbId: string
  kb: any
}>()

const emit = defineEmits(['refresh'])

// 状态
const loading = ref(false)
const uploading = ref(false)
const deleting = ref(false)
const documents = ref<any[]>([])
const activeUploads = ref<Map<string, UploadTaskState>>(new Map())
const selectedDocumentIds = ref<string[]>([])
const batchDeleting = ref(false)
const showBatchDeleteDialog = ref(false)
const batchDeleteTargets = ref<{ doc_id: string; doc_name: string }[]>([])
const selectableDocuments = computed(() => documents.value.map(doc => ({
  ...doc,
  selectable: !doc.uploading && !loading.value && !deleting.value && !batchDeleting.value,
})))
const page = ref(1)
const pageSize = ref(10)
const total = ref(0)
const searchQuery = ref<string | null>('')
const showUploadDialog = ref(false)
const showDeleteDialog = ref(false)
const selectedFiles = ref<File[]>([])
const deleteTarget = ref<any>(null)
const isDragging = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const uploadMode = ref('file') // 'file' or 'url'
const uploadUrl = ref('')
const llmProviders = ref<any[]>([])
const tavilyConfigStatus = ref('loading') // 'loading', 'configured', 'not_configured', 'error'
const showTavilyDialog = ref(false)
let documentsRequestId = 0
let loadUploadsTimer: number | undefined
let unmounted = false

const snackbar = ref({
  show: false,
  text: '',
  color: 'success'
})

const showSnackbar = (text: string, color: string = 'success') => {
  const activePriority = snackbar.value.show && (snackbar.value.color === 'error' || snackbar.value.color === 'warning')
  const incomingPriority = color === 'error' || color === 'warning'
  if (activePriority && !incomingPriority) return
  snackbar.value.text = text
  snackbar.value.color = color
  snackbar.value.show = true
}

// 上传设置
const uploadSettings = ref({
  chunk_size: null as number | null,
  chunk_overlap: null as number | null,
  batch_size: 32,
  tasks_limit: 3,
  max_retries: 3,
  enable_cleaning: false,
  cleaning_provider_id: null as string | null
})

// 初始化上传设置
const initUploadSettings = () => {
  uploadSettings.value = {
    chunk_size: props.kb?.chunk_size || null,
    chunk_overlap: props.kb?.chunk_overlap || null,
    batch_size: 32,
    tasks_limit: 3,
    max_retries: 3,
    enable_cleaning: false,
    cleaning_provider_id: null
  }
}

const isUploadDisabled = computed(() => {
  if (uploading.value) {
    return true
  }
  if (uploadMode.value === 'file') {
    return selectedFiles.value.length === 0
  }
  if (uploadMode.value === 'url') {
    if (!uploadUrl.value) {
      return true
    }
    if (uploadSettings.value.enable_cleaning && !uploadSettings.value.cleaning_provider_id) {
      return true
    }
    return false
  }
  return true
})

// 表格列
const headers = [
  { title: t('documents.name'), key: 'doc_name', sortable: false },
  { title: t('documents.type'), key: 'file_type', sortable: false },
  { title: t('documents.size'), key: 'file_size', sortable: false },
  { title: t('documents.chunks'), key: 'chunk_count', sortable: false },
  { title: t('documents.createdAt'), key: 'created_at', sortable: false },
  { title: t('documents.actions'), key: 'actions', sortable: false, align: 'end' as const }
]

// 加载文档列表
const loadDocuments = async () => {
  const requestId = ++documentsRequestId
  loading.value = true
  try {
    const response = await knowledgeApi.documents(props.kbId, {
      page: page.value,
      page_size: pageSize.value,
      search: searchQuery.value?.trim() || undefined,
    })
    if (requestId !== documentsRequestId) return
    if (response.data.status === 'ok') {
      const data = response.data.data
      documents.value = data.items || []
      total.value = data.total || 0
      selectedDocumentIds.value = selectedDocumentIds.value.filter(id =>
        documents.value.some(doc => doc.doc_id === id && !doc.uploading))
    }
  } catch (error) {
    if (requestId !== documentsRequestId) return
    console.error('Failed to load documents:', error)
    showSnackbar(t('documents.loadFailed'), 'error')
  } finally {
    if (requestId === documentsRequestId) {
      loading.value = false
    }
  }
}

// Handle pagination
const onPageChange = (newPage: number) => {
  if (batchDeleting.value) return
  selectedDocumentIds.value = []
  documents.value = []
  page.value = newPage
  loadDocuments()
}

const onItemsPerPageChange = (newSize: number) => {
  if (batchDeleting.value) return
  selectedDocumentIds.value = []
  documents.value = []
  pageSize.value = newSize
  page.value = 1
  loadDocuments()
}

// 文件选择
const handleFileSelect = (event: Event) => {
  const target = event.target as HTMLInputElement
  if (target.files && target.files.length > 0) {
    const newFiles = Array.from(target.files)
    addFiles(newFiles)
  }
  target.value = ''
}

// Add files
const addFiles = (files: File[]) => {
  selectedFiles.value.push(...files)
}

// 移除文件
const removeFile = (index: number) => {
  selectedFiles.value.splice(index, 1)
}

// 拖放上传
const handleDrop = (event: DragEvent) => {
  isDragging.value = false
  if (event.dataTransfer?.files && event.dataTransfer.files.length > 0) {
    const newFiles = Array.from(event.dataTransfer.files)
    addFiles(newFiles)
  }
}

// 上传调度器
const startUpload = async () => {
  if (uploadMode.value === 'file') {
    await uploadFiles()
  } else if (uploadMode.value === 'url') {
    await uploadFromUrl()
  }
}

// 上传文件
const uploadFiles = async () => {
  const files = [...selectedFiles.value]
  if (files.length === 0) {
    showSnackbar(t('upload.fileRequired'), 'warning')
    return
  }

  uploading.value = true

  try {
    const formData = new FormData()

    // 添加所有文件
    files.forEach((file, index) => {
      formData.append(`file${index}`, file)
    })

    formData.append('kb_id', props.kbId)
    if (uploadSettings.value.chunk_size) {
      formData.append('chunk_size', uploadSettings.value.chunk_size.toString())
    }
    if (uploadSettings.value.chunk_overlap) {
      formData.append('chunk_overlap', uploadSettings.value.chunk_overlap.toString())
    }
    formData.append('batch_size', uploadSettings.value.batch_size.toString())
    formData.append('tasks_limit', uploadSettings.value.tasks_limit.toString())
    formData.append('max_retries', uploadSettings.value.max_retries.toString())

    const response = await knowledgeApi.uploadDocument(props.kbId, formData)
    if (unmounted) return

    if (response.data.status === 'ok') {
      const result = response.data.data
      const taskId = result.task_id

      showSnackbar(t('documents.uploadStarted', { count: result.file_count }), 'info')

      if (taskId) {
        trackUploadTask(taskId, files.map(file => file.name))
      }
      closeUploadDialog()
    } else {
      showSnackbar(response.data.message || t('documents.uploadFailed'), 'error')
    }
  } catch (error) {
    if (unmounted) return
    console.error('Failed to upload document:', error)
    showSnackbar(t('documents.uploadFailed'), 'error')
  } finally {
    if (!unmounted) uploading.value = false
  }
}

// 从 URL 上传
const uploadFromUrl = async () => {
  if (!uploadUrl.value) {
    showSnackbar(t('upload.urlRequired'), 'warning')
    return
  }

  uploading.value = true

  try {
    const payload: any = {
      kb_id: props.kbId,
      url: uploadUrl.value,
      batch_size: uploadSettings.value.batch_size,
      tasks_limit: uploadSettings.value.tasks_limit,
      max_retries: uploadSettings.value.max_retries
    }
    if (uploadSettings.value.chunk_size) {
      payload.chunk_size = uploadSettings.value.chunk_size
    }
    if (uploadSettings.value.chunk_overlap) {
      payload.chunk_overlap = uploadSettings.value.chunk_overlap
    }
    if (uploadSettings.value.enable_cleaning) {
      payload.enable_cleaning = true
      if (uploadSettings.value.cleaning_provider_id) {
        payload.cleaning_provider_id = uploadSettings.value.cleaning_provider_id
      }
    }


    const response = await knowledgeApi.importDocumentFromUrl(props.kbId, payload)
    if (unmounted) return

    if (response.data.status === 'ok') {
      const result = response.data.data
      const taskId = result.task_id

      showSnackbar(t('documents.urlUploadStarted'), 'info')

      if (taskId) {
        trackUploadTask(taskId, [result.url])
      }
      closeUploadDialog()
    } else {
      showSnackbar(response.data.message || t('documents.uploadFailed'), 'error')
    }
  } catch (error: any) {
    if (unmounted) return
    console.error('Failed to upload from URL:', error)
    const message = error.response?.data?.message || t('documents.uploadFailed')
    showSnackbar(message, 'error')
  } finally {
    if (!unmounted) uploading.value = false
  }
}

const getCurrentFileIndex = (task: UploadTaskState) => {
  const index = task.progress?.file_index
  return typeof index === 'number' && index >= 0 ? index : 0
}

const getVisibleTaskFiles = (task: UploadTaskState) => {
  const currentIndex = getCurrentFileIndex(task)
  const totalFiles = Math.max(task.files.length, currentIndex + 1)
  const items: Array<{ key: number; name: string; progress?: UploadProgress }> = []
  for (let i = currentIndex; i < totalFiles; i++) {
    items.push({
      key: i,
      name: task.files[i] || (i === currentIndex ? task.progress?.file_name || '' : ''),
      progress: i === currentIndex ? task.progress : undefined,
    })
  }
  return items
}

const schedulePoll = (taskId: string, delayMs: number) => {
  const task = activeUploads.value.get(taskId)
  if (unmounted || !task || task.timer !== undefined) return
  task.timer = window.setTimeout(() => void pollTask(taskId), delayMs)
}

const trackUploadTask = (
  taskId: string,
  fileNames: string[],
  initialProgress?: UploadProgress,
) => {
  activeUploads.value.set(taskId, {
    files: fileNames.length > 0 ? [...fileNames] : [''],
    progress: initialProgress,
    consecutiveErrors: 0,
  })
  schedulePoll(taskId, POLL_INTERVAL_MS)
}

const loadActiveUploads = async (attempt = 0) => {
  loadUploadsTimer = undefined
  try {
    const response = await knowledgeApi.tasks(props.kbId)
    if (unmounted) return
    if (response.data.status !== 'ok') {
      throw new Error(response.data.message || 'Failed to load active upload tasks')
    }
    const items = response.data.data?.items
    if (!Array.isArray(items)) return
    for (const item of items) {
      if (!item?.task_id || activeUploads.value.has(item.task_id)) continue
      const names = Array.isArray(item.files) && item.files.length > 0
        ? item.files.filter((name: unknown): name is string => typeof name === 'string')
        : item.progress?.file_name
          ? [String(item.progress.file_name)]
          : []
      trackUploadTask(item.task_id, names, item.progress)
    }
  } catch (error) {
    if (unmounted) return
    console.error('Failed to load active upload tasks:', error)
    if (attempt < MAX_LOAD_UPLOADS_RETRIES) {
      loadUploadsTimer = window.setTimeout(() => void loadActiveUploads(attempt + 1), POLL_RETRY_DELAY_MS)
    }
  }
}

const pollTask = async (taskId: string) => {
  if (unmounted) return
  const task = activeUploads.value.get(taskId)
  if (!task) return
  task.timer = undefined

  let retryDelay = POLL_INTERVAL_MS
  try {
    const response = await knowledgeApi.task(taskId)
    if (unmounted) return
    if (response.data.status !== 'ok') {
      throw new Error(response.data.message || 'Failed to fetch upload task status')
    }
    task.consecutiveErrors = 0
    const data = response.data.data
    if (data.status === 'processing' && data.progress) {
      const previousIndex = getCurrentFileIndex(task)
      task.progress = data.progress
      if (getCurrentFileIndex(task) > previousIndex) {
        void loadDocuments()
        emit('refresh')
      }
    } else if (data.status === 'completed') {
      const successCount = data.result?.success_count || 0
      const failedCount = data.result?.failed_count || 0
      activeUploads.value.delete(taskId)
      await loadDocuments()
      if (unmounted) return
      emit('refresh')
      if (failedCount === 0) {
        showSnackbar(t('documents.uploadBatchSuccess', { count: successCount }))
      } else {
        const summary = t('documents.uploadBatchPartial', {
          success: successCount,
          failed: failedCount,
        })
        const firstError = data.result?.failed?.[0]?.error
        showSnackbar(firstError ? `${summary}: ${firstError}` : summary, 'warning')
      }
      return
    } else if (data.status === 'failed') {
      activeUploads.value.delete(taskId)
      showSnackbar(
        t('documents.uploadFailedWithReason', {
          error: data.error || t('documents.unknownError'),
        }),
        'error',
      )
      return
    }
  } catch (error) {
    if (unmounted) return
    console.error('Failed to fetch progress:', error)
    task.consecutiveErrors += 1
    if (task.consecutiveErrors >= MAX_POLL_ERRORS) {
      activeUploads.value.delete(taskId)
      return
    }
    retryDelay = POLL_RETRY_DELAY_MS
  }

  schedulePoll(taskId, retryDelay)
}

const isIndeterminateProgress = (progress?: UploadProgress) => {
  return !progress || progress.stage === 'waiting' || !progress.total
}

// 获取上传百分比
const getUploadPercentage = (progress?: UploadProgress) => {
  if (!progress?.total || progress.current == null) return 0
  return (progress.current / progress.total) * 100
}

// 获取阶段文本
const getStageText = (stage: string) => {
  switch (stage) {
    case 'waiting':
      return t('documents.stages.waiting')
    case 'extracting':
      return t('documents.stages.extracting')
    case 'cleaning':
      return t('documents.stages.cleaning')
    case 'parsing':
      return t('documents.stages.parsing')
    case 'importing':
      return t('documents.stages.importing')
    case 'chunking':
      return t('documents.stages.chunking')
    case 'embedding':
      return t('documents.stages.embedding')
    default:
      return stage
  }
}

const getUploadFileType = (name: string) => {
  if (name.startsWith('URL:') || /^https?:\/\//i.test(name)) return 'url'
  const dotIndex = name.lastIndexOf('.')
  return dotIndex >= 0 ? name.slice(dotIndex + 1) : ''
}

// 关闭上传对话框
const closeUploadDialog = () => {
  showUploadDialog.value = false
  selectedFiles.value = []
  uploadUrl.value = ''
  uploadMode.value = 'file'
  initUploadSettings()
}

// 查看文档
const viewDocument = (doc: any) => {
  router.push({
    name: 'NativeDocumentDetail',
    params: { kbId: props.kbId, docId: doc.doc_id }
  })
}

const confirmBatchDelete = () => {
  if (loading.value || deleting.value || batchDeleting.value) return
  batchDeleteTargets.value = documents.value
    .filter(doc => !doc.uploading && selectedDocumentIds.value.includes(doc.doc_id))
    .map(doc => ({ doc_id: doc.doc_id, doc_name: doc.doc_name }))
  if (batchDeleteTargets.value.length === 0) return
  showBatchDeleteDialog.value = true
}

const deleteSelectedDocuments = async () => {
  if (batchDeleting.value || batchDeleteTargets.value.length === 0) return
  const kbId = props.kbId
  const targets = [...batchDeleteTargets.value]
  batchDeleting.value = true
  try {
    const response = await knowledgeApi.deleteDocuments(kbId, targets.map(doc => doc.doc_id))
    if (props.kbId !== kbId) return
    if (response.data.status !== 'ok') {
      toast.error(response.data.message || t('documents.batchDeleteFailed'))
    } else {
      selectedDocumentIds.value = []
      batchDeleteTargets.value = []
      showBatchDeleteDialog.value = false
      if (response.data.data?.stats_refreshed === false) {
        toast.warning(t('documents.deleteStatsWarning'))
      } else {
        const deletedCount = response.data.data?.deleted_count
        toast.success(t('documents.batchDeleteSuccess', {
          count: typeof deletedCount === 'number' ? deletedCount : targets.length
        }))
      }
    }
  } catch (error) {
    console.error('Failed to delete documents:', error)
    if (props.kbId === kbId) {
      toast.error(t('documents.batchDeleteFailed'))
    }
  } finally {
    if (props.kbId === kbId) {
      // A failed response can follow a partial cleanup or a lost response.
      // Refresh the list and statistics to reflect any completed cleanup.
      await loadDocuments()
      const lastPage = Math.max(1, Math.ceil(total.value / pageSize.value))
      if (page.value > lastPage) {
        page.value = lastPage
        await loadDocuments()
      }
      emit('refresh')
    }
    batchDeleting.value = false
  }
}

// 确认删除
const confirmDelete = (doc: any) => {
  deleteTarget.value = doc
  showDeleteDialog.value = true
}

// 删除文档
const deleteDocument = async () => {
  if (!deleteTarget.value) return

  deleting.value = true
  try {
    const response = await knowledgeApi.deleteDocument(props.kbId, deleteTarget.value.doc_id)

    if (response.data.status === 'ok') {
      if (response.data.data?.stats_refreshed === false) {
        toast.warning(t('documents.deleteStatsWarning'))
      } else {
        toast.success(t('documents.deleteSuccess'))
      }
      showDeleteDialog.value = false
      // If current page becomes empty after delete and is not the first page, go back one page
      if (documents.value.length === 1 && page.value > 1) {
        page.value -= 1
      }
      await loadDocuments()
      emit('refresh')
    } else {
      toast.error(response.data.message || t('documents.deleteFailed'))
    }
  } catch (error) {
    console.error('Failed to delete document:', error)
    toast.error(t('documents.deleteFailed'))
  } finally {
    if (showDeleteDialog.value) {
      await loadDocuments()
      emit('refresh')
    }
    deleting.value = false
  }
}

// 工具函数
const getFileIcon = (fileType: string) => {
  const type = fileType?.toLowerCase() || ''
  if (type.includes('pdf')) return 'mdi-file-pdf-box'
  if (type.includes('epub')) return 'mdi-book-open-page-variant'
  if (type.includes('rst') || type.includes('adoc')) return 'mdi-file-document-outline'
  if (type.includes('md') || type.includes('markdown')) return 'mdi-language-markdown'
  if (type.includes('txt')) return 'mdi-file-document-outline'
  if (type.includes('url')) return 'mdi-link-variant'
  return 'mdi-file'
}

const getFileColor = (fileType: string) => {
  const type = fileType?.toLowerCase() || ''
  if (type.includes('pdf')) return 'error'
  if (type.includes('epub')) return 'warning'
  if (type.includes('rst') || type.includes('adoc')) return 'success'
  if (type.includes('md')) return 'info'
  if (type.includes('txt')) return 'success'
  if (type.includes('url')) return 'primary'
  return 'grey'
}

const formatFileSize = (bytes: number) => {
  if (!bytes) return '-'
  const units = ['B', 'KB', 'MB', 'GB']
  let size = bytes
  let unitIndex = 0
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024
    unitIndex++
  }
  return `${size.toFixed(2)} ${units[unitIndex]}`
}

const formatDate = (dateStr: string) => {
  if (!dateStr) return '-'
  return new Date(dateStr).toLocaleString(locale.value, {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit'
  })
}

// 加载LLM providers
const loadLlmProviders = async () => {
  try {
    const response = await providerApi.listByProviderType('chat_completion')
    if (response.data.status === 'ok') {
      llmProviders.value = response.data.data
    }
  } catch (error) {
    console.error('Failed to load LLM providers:', error)
  }
}

// 检查Tavily Key配置
const checkTavilyConfig = async () => {
  tavilyConfigStatus.value = 'loading'
  try {
    const response = await configProfileApi.get('default')
    if (response.data.status === 'ok') {
      const config = ((response.data.data as any).config || {}) as any
      const tavilyKeys = config?.provider_settings?.websearch_tavily_key
      if (Array.isArray(tavilyKeys) && tavilyKeys.length > 0 && tavilyKeys.some(key => key.trim() !== '')) {
        tavilyConfigStatus.value = 'configured'
      } else {
        tavilyConfigStatus.value = 'not_configured'
      }
    } else {
      tavilyConfigStatus.value = 'error'
    }
  } catch (error) {
    console.warn('Failed to check Tavily key config:', error)
    tavilyConfigStatus.value = 'error'
  }
}

const onTavilyKeySet = () => {
  showSnackbar('Tavily API Key 配置成功', 'success')
  checkTavilyConfig()
}

// Reset to page 1 and reload when search text changes
watch(searchQuery, (_value, _oldValue, onCleanup) => {
  selectedDocumentIds.value = []
  documents.value = []
  page.value = 1
  loading.value = true
  documentsRequestId += 1
  const timeoutId = window.setTimeout(loadDocuments, 300)
  onCleanup(() => window.clearTimeout(timeoutId))
})

watch(() => props.kbId, () => {
  selectedDocumentIds.value = []
  documents.value = []
  batchDeleteTargets.value = []
  showBatchDeleteDialog.value = false
  showDeleteDialog.value = false
  page.value = 1
  loadDocuments()
})

onMounted(() => {
  void loadActiveUploads()
  loadDocuments()
  loadLlmProviders()
  checkTavilyConfig()
})

onUnmounted(() => {
  unmounted = true
  documentsRequestId += 1
  if (loadUploadsTimer !== undefined) {
    clearTimeout(loadUploadsTimer)
    loadUploadsTimer = undefined
  }
  for (const task of activeUploads.value.values()) {
    if (task.timer !== undefined) clearTimeout(task.timer)
  }
  activeUploads.value.clear()
})
</script>

<style scoped>
.documents-tab {
  animation: fadeIn 0.3s ease;
}

@keyframes fadeIn {
  from {
    opacity: 0;
  }

  to {
    opacity: 1;
  }
}

.action-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}

.document-actions {
  display: flex;
  align-items: center;
  gap: 16px;
}

.upload-dropzone {
  border: 2px dashed rgba(var(--v-theme-primary), 0.3);
  border-radius: 12px;
  padding: 48px 24px;
  text-align: center;
  cursor: pointer;
  transition: all 0.3s ease;
  background: rgba(var(--v-theme-surface-variant), 0.3);
}

.upload-dropzone:hover,
.upload-dropzone.dragover {
  border-color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.05);
  transform: scale(1.02);
}

.files-list {
  max-height: 300px;
  overflow-y: auto;
}

.file-item {
  transition: all 0.2s ease;
}

.file-item:hover {
  background: rgba(var(--v-theme-surface-variant), 0.8) !important;
}

@media (max-width: 768px) {
  .action-bar {
    flex-direction: column;
    align-items: stretch;
  }

  .action-bar>* {
    width: 100%;
  }
}
</style>
