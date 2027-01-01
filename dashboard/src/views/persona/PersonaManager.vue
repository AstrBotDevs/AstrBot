<template>
  <div class="persona-manager">
    <div class="persona-page-header">
      <div>
        <h1 class="text-h2 mb-1">
          {{ t("core.navigation.persona") }}
        </h1>
        <p class="text-body-2 text-medium-emphasis mb-0">
          {{ tm("page.description") }}
        </p>
      </div>

      <div class="toolbar-actions d-flex ga-1">
        <v-btn-group
          class="create-persona-button-group"
          color="primary"
          variant="tonal"
          divided
        >
          <v-btn prepend-icon="mdi-plus" @click="openCreatePersonaDialog">
            {{ tm("buttons.create") }}
          </v-btn>
          <v-menu location="bottom end">
            <template #activator="{ props }">
              <v-btn
                v-bind="props"
                icon="mdi-chevron-down"
                size="small"
                :title="tm('buttons.more')"
              />
            </template>
            <v-list density="compact">
              <v-list-item prepend-icon="mdi-upload" @click="openImportDialog">
                <v-list-item-title>
                  {{ tm("buttons.import") }}
                </v-list-item-title>
              </v-list-item>
              <v-list-item
                v-if="!hasFolders || $vuetify.display.smAndDown"
                prepend-icon="mdi-folder-plus"
                @click="showCreateFolderDialog = true"
              >
                <v-list-item-title>
                  {{ tm("folder.createButton") }}
                </v-list-item-title>
              </v-list-item>
            </v-list>
          </v-menu>
        </v-btn-group>
        <input
          ref="importFileInput"
          type="file"
          accept=".json"
          style="display: none"
          @change="handleImportFile"
        />
      </div>
    </div>

    <!-- 移动端顶部导航 -->
    <div v-if="hasFolders" class="mobile-nav d-md-none mb-4">
      <FolderBreadcrumb />
    </div>

    <div class="manager-layout">
      <!-- 左侧边栏 - 仅桌面端显示 -->
      <div v-if="hasFolders" class="sidebar d-none d-md-flex">
        <div class="sidebar-header d-flex justify-space-between align-center">
          <span>{{ tm("folder.sidebarTitle") }}</span>
          <v-btn
            icon="mdi-folder-plus"
            variant="text"
            size="small"
            @click="showCreateFolderDialog = true"
            :title="tm('folder.createButton')"
          />
        </div>
        <FolderTree
          @move-folder="openMoveFolderDialog"
          @success="showSuccess"
          @error="showError"
          @persona-dropped="handlePersonaDropped"
        />
      </div>

      <!-- 主内容区 -->
      <div class="main-content">
        <div v-if="hasFolders" class="d-none d-md-block mb-5">
          <FolderBreadcrumb />
        </div>

        <!-- 加载状态 - 只有加载超过阈值才显示骨架屏 -->
        <v-fade-transition>
          <div
            v-if="loading"
            class="loading-container"
            :class="{ 'loading-container--pending': !showSkeleton }"
          >
            <div class="card-grid" aria-hidden="true">
              <PersonaCardSkeleton v-for="n in 4" :key="n" />
            </div>
            <span v-if="showSkeleton" class="d-sr-only" role="status">
              {{ sharedTm("loading") }}
            </span>
          </div>
        </v-fade-transition>

        <!-- 内容区域 -->
        <div v-if="!loading">
          <!-- 子文件夹区域 -->
          <div v-if="currentFolders.length > 0" class="folders-section mb-7">
            <div class="section-heading mb-2">
              <span>{{ tm("folder.foldersTitle") }}</span>
              <span class="section-count">{{ currentFolders.length }}</span>
            </div>
            <div class="card-grid folder-grid">
              <FolderCard
                v-for="folder in currentFolders"
                :key="folder.folder_id"
                :folder="folder"
                @click="navigateToFolder(folder.folder_id)"
                @open="navigateToFolder(folder.folder_id)"
                @rename="openRenameFolderDialog(folder)"
                @move="openMoveFolderDialog(folder)"
                @delete="confirmDeleteFolder(folder)"
                @persona-dropped="handlePersonaDropped"
              />
            </div>
          </div>

          <!-- Persona 区域 -->
          <div v-if="currentPersonas.length > 0" class="personas-section">
            <div v-if="currentFolders.length > 0" class="section-heading mb-2">
              <span>{{ tm("persona.personasTitle") }}</span>
              <span class="section-count">{{ currentPersonas.length }}</span>
            </div>
            <div class="card-grid">
              <PersonaCard
                v-for="persona in currentPersonas"
                :key="persona.persona_id"
                :persona="persona"
                @view="viewPersona(persona)"
                @edit="editPersona(persona)"
                @move="openMovePersonaDialog(persona)"
                @delete="confirmDeletePersona(persona)"
                @export="handlePersonaExport"
              />
            </div>
          </div>

          <!-- 空状态 -->
          <div
            v-if="hasLoaded && currentFolders.length === 0 && currentPersonas.length === 0"
            class="empty-state"
          >
            <v-card class="text-center pa-8" elevation="0">
              <v-icon size="64" color="grey-lighten-1" class="mb-4"
                >mdi-folder-open-outline</v-icon
              >
              <h3 class="text-h5 mb-2">{{ tm("empty.folderEmpty") }}</h3>
              <p class="text-body-1 text-medium-emphasis mb-4">
                {{ tm("empty.folderEmptyDescription") }}
              </p>
              <div class="d-flex justify-center ga-2">
                <v-btn
                  color="primary"
                  variant="tonal"
                  prepend-icon="mdi-plus"
                  @click="openCreatePersonaDialog"
                >
                  {{ tm("buttons.create") }}
                </v-btn>
                <v-btn
                  variant="outlined"
                  prepend-icon="mdi-folder-plus"
                  @click="showCreateFolderDialog = true"
                >
                  {{ tm("folder.createButton") }}
                </v-btn>
              </div>
            </v-card>
          </div>
        </div>
      </div>
    </div>

    <!-- 创建/编辑 Persona 对话框 -->
    <PersonaForm
      v-model="showPersonaDialog"
      :editing-persona="editingPersona ?? undefined"
      :current-folder-id="currentFolderId ?? undefined"
      :current-folder-name="currentFolderName ?? undefined"
      @saved="handlePersonaSaved"
      @deleted="handlePersonaDeleted"
      @error="showError"
    />

    <!-- 查看 Persona 详情对话框 -->
    <v-dialog v-model="showViewDialog" max-width="700px">
      <v-card v-if="viewingPersona">
        <v-card-title
          class="text-h3 pa-4 pb-0 pl-6 d-flex justify-space-between align-center"
        >
          <span>{{ personaDisplayName(viewingPersona) }}</span>
          <div class="d-flex align-center ga-1">
            <v-btn
              color="primary"
              variant="tonal"
              size="small"
              prepend-icon="mdi-pencil"
              @click="openEditFromViewDialog"
            >
              {{ tm("buttons.edit") }}
            </v-btn>
            <v-btn
              icon="mdi-close"
              variant="text"
              @click="showViewDialog = false"
            />
          </div>
        </v-card-title>

        <v-card-text>
          <div class="mb-4">
            <h4 class="text-h6 mb-2">{{ tm("form.systemPrompt") }}</h4>
            <pre class="system-prompt-content">{{
              viewingPersona.system_prompt
            }}</pre>
          </div>

          <div v-if="viewingPersona.custom_error_message" class="mb-4">
            <h4 class="text-h6 mb-2">{{ tm("form.customErrorMessage") }}</h4>
            <pre class="system-prompt-content">{{
              viewingPersona.custom_error_message
            }}</pre>
          </div>

          <div
            v-if="
              viewingPersona.begin_dialogs &&
              viewingPersona.begin_dialogs.length > 0
            "
            class="mb-4"
          >
            <h4 class="text-h6 mb-2">{{ tm("form.presetDialogs") }}</h4>
            <div
              v-for="(dialog, index) in viewingPersona.begin_dialogs"
              :key="index"
              class="mb-2"
            >
              <v-chip
                :color="index % 2 === 0 ? 'primary' : 'secondary'"
                variant="tonal"
                size="small"
                class="mb-1"
              >
                {{
                  index % 2 === 0
                    ? tm("form.userMessage")
                    : tm("form.assistantMessage")
                }}
              </v-chip>
              <div class="dialog-content ml-2">{{ dialog }}</div>
            </div>
          </div>

          <div class="mb-4">
            <h4 class="text-h6 mb-2">{{ tm("form.tools") }}</h4>
            <div
              v-if="viewingPersona.tools === null"
              class="text-body-2 text-medium-emphasis"
            >
              <v-chip
                size="small"
                color="success"
                variant="tonal"
                prepend-icon="mdi-check-all"
              >
                {{ tm("form.allToolsAvailable") }}
              </v-chip>
            </div>
            <div
              v-else-if="
                viewingPersona.tools && viewingPersona.tools.length > 0
              "
              class="d-flex flex-wrap ga-1"
            >
              <v-chip
                v-for="toolName in viewingPersona.tools"
                :key="toolName"
                size="small"
                color="primary"
                variant="tonal"
              >
                {{ toolName }}
              </v-chip>
            </div>
            <div v-else class="text-body-2 text-medium-emphasis">
              {{ tm("form.noToolsSelected") }}
            </div>
          </div>

          <div class="mb-4">
            <h4 class="text-h6 mb-2">{{ tm("form.skills") }}</h4>
            <div
              v-if="viewingPersona.skills === null"
              class="text-body-2 text-medium-emphasis"
            >
              <v-chip
                size="small"
                color="success"
                variant="tonal"
                prepend-icon="mdi-check-all"
              >
                {{ tm("form.allSkillsAvailable") }}
              </v-chip>
            </div>
            <div
              v-else-if="
                viewingPersona.skills && viewingPersona.skills.length > 0
              "
              class="d-flex flex-wrap ga-1"
            >
              <v-chip
                v-for="skillName in viewingPersona.skills"
                :key="skillName"
                size="small"
                color="primary"
                variant="tonal"
              >
                {{ skillName }}
              </v-chip>
            </div>
            <div v-else class="text-body-2 text-medium-emphasis">
              {{ tm("form.noSkillsSelected") }}
            </div>
          </div>

          <div class="text-caption text-medium-emphasis">
            <div>
              {{ tm("labels.createdAt") }}:
              {{ formatDate(viewingPersona.created_at) }}
            </div>
            <div v-if="viewingPersona.updated_at">
              {{ tm("labels.updatedAt") }}:
              {{ formatDate(viewingPersona.updated_at) }}
            </div>
          </div>
        </v-card-text>
      </v-card>
    </v-dialog>

    <!-- Import persona format description dialog -->
    <v-dialog v-model="showImportDialog" max-width="640px">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">
          {{ tm("importDialog.title") }}
        </v-card-title>
        <v-card-text>
          <p class="text-body-2 mb-3">
            {{ tm("importDialog.description") }}
          </p>

          <v-table density="compact" class="import-fields-table mb-2">
            <thead>
              <tr>
                <th>{{ tm("importDialog.fieldColumn") }}</th>
                <th>{{ tm("importDialog.requiredColumn") }}</th>
                <th>{{ tm("importDialog.notesColumn") }}</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><code>system_prompt</code></td>
                <td>{{ tm("importDialog.required") }}</td>
                <td>{{ tm("importDialog.systemPromptNote") }}</td>
              </tr>
              <tr>
                <td><code>persona_id</code></td>
                <td>{{ tm("importDialog.optional") }}</td>
                <td>{{ tm("importDialog.personaIdNote") }}</td>
              </tr>
              <tr>
                <td><code>begin_dialogs</code></td>
                <td>{{ tm("importDialog.optional") }}</td>
                <td>{{ tm("importDialog.beginDialogsNote") }}</td>
              </tr>
            </tbody>
          </v-table>

          <p class="text-body-2 mb-2">{{ tm("importDialog.exampleTitle") }}</p>
          <pre class="system-prompt-content import-example">{{
            importExampleJson
          }}</pre>

          <v-alert
            class="mt-4"
            type="warning"
            variant="tonal"
            density="compact"
            :text="tm('importDialog.toolsSkillsWarning')"
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="showImportDialog = false">
            {{ tm("buttons.cancel") }}
          </v-btn>
          <v-btn color="primary" variant="tonal" @click="confirmImport">
            {{ tm("importDialog.chooseFile") }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 创建文件夹对话框 -->
    <CreateFolderDialog
      v-model="showCreateFolderDialog"
      :parent-folder-id="currentFolderId"
      @created="showSuccess"
      @error="showError"
    />

    <!-- 重命名文件夹对话框 -->
    <v-dialog v-model="showRenameFolderDialog" max-width="400px">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{
          tm("folder.renameDialog.title")
        }}</v-card-title>
        <v-card-text>
          <v-text-field
            v-model="renameFolderData.name"
            :label="tm('folder.form.name')"
            :rules="[(v) => !!v || tm('folder.validation.nameRequired')]"
            variant="outlined"
            density="comfortable"
            autofocus
            @keyup.enter="submitRenameFolder"
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="showRenameFolderDialog = false">
            {{ tm("buttons.cancel") }}
          </v-btn>
          <v-btn
            color="primary"
            variant="tonal"
            @click="submitRenameFolder"
            :loading="renameLoading"
            :disabled="!renameFolderData.name"
          >
            {{ tm("buttons.save") }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 移动对话框 -->
    <MoveToFolderDialog
      v-model="showMoveDialog"
      :item-type="moveDialogType"
      :item="moveDialogItem"
      @moved="showSuccess"
      @error="showError"
    />

    <!-- 删除文件夹确认对话框 -->
    <v-dialog v-model="showDeleteFolderDialog" max-width="450px">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">
          <v-icon class="mr-2" color="error">mdi-alert</v-icon>
          {{ tm("folder.deleteDialog.title") }}
        </v-card-title>
        <v-card-text>
          <p>
            {{
              tm("folder.deleteDialog.message", {
                name: deleteFolderData?.name ?? "",
              })
            }}
          </p>
          <p class="text-warning mt-2">
            <v-icon size="small" class="mr-1">mdi-information</v-icon>
            {{ tm("folder.deleteDialog.warning") }}
          </p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="showDeleteFolderDialog = false">
            {{ tm("buttons.cancel") }}
          </v-btn>
          <v-btn
            color="error"
            variant="tonal"
            @click="submitDeleteFolder"
            :loading="deleteLoading"
          >
            {{ tm("buttons.delete") }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 消息提示 -->
    <v-snackbar
      :timeout="3000"
      elevation="6"
      :color="messageType"
      v-model="showMessage"
      location="top"
    >
      {{ message }}
    </v-snackbar>
  </div>
</template>

<script lang="ts">
import { defineComponent } from "vue";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { usePersonaStore } from "@/stores/personaStore";
import { personaApi } from "@/api/v1";
import { mapState, mapActions } from "pinia";

import FolderTree from "./FolderTree.vue";
import FolderBreadcrumb from "./FolderBreadcrumb.vue";
import FolderCard from "./FolderCard.vue";
import PersonaCard from "./PersonaCard.vue";
import PersonaCardSkeleton from "./PersonaCardSkeleton.vue";
import PersonaForm from "@/components/shared/PersonaForm.vue";
import CreateFolderDialog from "./CreateFolderDialog.vue";
import MoveToFolderDialog from "./MoveToFolderDialog.vue";
import {
  askForConfirmation as askForConfirmationDialog,
  useConfirmDialog,
} from "@/utils/confirmDialog";

import type { Folder, FolderTreeNode } from "@/components/folder/types";

interface Persona {
  persona_id: string;
  system_prompt: string;
  custom_error_message?: string | null;
  begin_dialogs?: string[] | null;
  tools?: string[] | null;
  skills?: string[] | null;
  created_at?: string;
  updated_at?: string;
  folder_id?: string | null;
  [key: string]: any;
}

interface RenameFolderData {
  folder: Folder | null;
  name: string;
}

export default defineComponent({
  name: "PersonaManager",
  components: {
    FolderTree,
    FolderBreadcrumb,
    FolderCard,
    PersonaCard,
    PersonaCardSkeleton,
    PersonaForm,
    CreateFolderDialog,
    MoveToFolderDialog,
  },
  setup() {
    const { t } = useI18n();
    const { tm } = useModuleI18n("features/persona");
    const { tm: sharedTm } = useModuleI18n("core.shared");
    const confirmDialog = useConfirmDialog();
    return { t, tm, sharedTm, confirmDialog };
  },
  data() {
    return {
      // Persona 相关
      showPersonaDialog: false,
      showViewDialog: false,
      showImportDialog: false,
      editingPersona: null as Persona | null,
      viewingPersona: null as Persona | null,

      // 文件夹相关
      showCreateFolderDialog: false,
      showRenameFolderDialog: false,
      showDeleteFolderDialog: false,
      renameFolderData: { folder: null, name: "" } as RenameFolderData,
      deleteFolderData: null as Folder | null,
      renameLoading: false,
      deleteLoading: false,

      // 移动对话框
      showMoveDialog: false,
      moveDialogType: "persona" as "persona" | "folder",
      moveDialogItem: null as Persona | Folder | null,

      // 消息提示
      showMessage: false,
      message: "",
      messageType: "success" as "success" | "error",

      // 骨架屏延迟显示控制
      showSkeleton: false,
      skeletonTimer: null as ReturnType<typeof setTimeout> | null,
      // 首次加载完成前不渲染空状态，否则会先闪一下“文件夹为空”
      hasLoaded: false,
    };
  },
  computed: {
    ...mapState(usePersonaStore, [
      "folderTree",
      "currentFolderId",
      "currentFolders",
      "currentPersonas",
      "loading",
    ]),
    hasFolders(): boolean {
      return this.folderTree.length > 0;
    },
    currentFolderName(): string | null {
      if (!this.currentFolderId) {
        return null; // 根目录，PersonaForm 会使用 tm('form.rootFolder')
      }
      // 递归查找文件夹名称
      const findName = (nodes: FolderTreeNode[], id: string): string | null => {
        for (const node of nodes) {
          if (node.folder_id === id) {
            return node.name;
          }
          if (node.children && node.children.length > 0) {
            const found = findName(node.children, id);
            if (found) return found;
          }
        }
        return null;
      };
      return findName(this.folderTree, this.currentFolderId);
    },
    importExampleJson(): string {
      return JSON.stringify(
        {
          persona_id: "my_persona",
          system_prompt: "You are a helpful assistant.",
          begin_dialogs: ["Hello", "Hi! How can I help you?"],
        },
        null,
        2,
      );
    },
  },
  watch: {
    // 监听 loading 状态变化，实现延迟显示骨架屏
    loading: {
      handler(newVal: boolean) {
        if (newVal) {
          // 加载开始时，延迟 150ms 后才显示骨架屏
          // 如果加载在 150ms 内完成，则不显示骨架屏，避免闪烁
          this.skeletonTimer = setTimeout(() => {
            if (this.loading) {
              this.showSkeleton = true;
            }
          }, 150);
        } else {
          // 加载结束，立即隐藏骨架屏并清除定时器
          if (this.skeletonTimer) {
            clearTimeout(this.skeletonTimer);
            this.skeletonTimer = null;
          }
          this.showSkeleton = false;
        }
      },
      immediate: true,
    },
  },
  beforeUnmount() {
    // 组件卸载时清除定时器
    if (this.skeletonTimer) {
      clearTimeout(this.skeletonTimer);
    }
  },
  async mounted() {
    try {
      await this.initialize();
    } finally {
      // 首次加载尝试结束后才允许渲染空状态
      this.hasLoaded = true;
    }
  },
  methods: {
    ...mapActions(usePersonaStore, [
      "loadFolderTree",
      "navigateToFolder",
      "updateFolder",
      "deleteFolder",
      "deletePersona",
      "refreshCurrentFolder",
      "movePersonaToFolder",
    ]),

    async initialize() {
      await Promise.all([this.loadFolderTree(), this.navigateToFolder(null)]);
    },

    // Persona 操作
    personaDisplayName(persona: Persona): string {
      return persona.persona_id === "default"
        ? this.sharedTm("personaSelector.defaultPersona")
        : persona.persona_id;
    },

    openCreatePersonaDialog() {
      this.editingPersona = null;
      this.showPersonaDialog = true;
    },

    editPersona(persona: Persona) {
      this.editingPersona = persona;
      this.showPersonaDialog = true;
    },

    viewPersona(persona: Persona) {
      this.viewingPersona = persona;
      this.showViewDialog = true;
    },

    openEditFromViewDialog() {
      if (!this.viewingPersona) return;
      this.editingPersona = this.viewingPersona;
      this.showViewDialog = false;
      this.showPersonaDialog = true;
    },

    handlePersonaSaved(message: string) {
      this.showSuccess(message);
      this.refreshCurrentFolder();
    },

    handlePersonaDeleted(message: string) {
      this.showSuccess(message);
      this.refreshCurrentFolder();
    },

    async confirmDeletePersona(persona: Persona) {
      if (
        !(await askForConfirmationDialog(
          this.tm("messages.deleteConfirm", { id: persona.persona_id }),
          this.confirmDialog,
        ))
      ) {
        return;
      }

      try {
        await this.deletePersona(persona.persona_id);
        this.showSuccess(this.tm("messages.deleteSuccess"));
      } catch (error: any) {
        this.showError(error.message || this.tm("messages.deleteError"));
      }
    },

    openMovePersonaDialog(persona: Persona) {
      this.moveDialogType = "persona";
      this.moveDialogItem = persona;
      this.showMoveDialog = true;
    },

    async handlePersonaDropped({
      persona_id,
      target_folder_id,
    }: {
      persona_id: string;
      target_folder_id: string | null;
    }) {
      try {
        await this.movePersonaToFolder(persona_id, target_folder_id);
        this.showSuccess(this.tm("persona.messages.moveSuccess"));
        // Navigate to the target folder
        await this.navigateToFolder(target_folder_id);
      } catch (error: any) {
        this.showError(error.message || this.tm("persona.messages.moveError"));
      }
    },

    // 文件夹操作
    openRenameFolderDialog(folder: Folder) {
      this.renameFolderData = { folder, name: folder.name };
      this.showRenameFolderDialog = true;
    },

    async submitRenameFolder() {
      if (!this.renameFolderData.name || !this.renameFolderData.folder) return;

      this.renameLoading = true;
      try {
        await this.updateFolder({
          folder_id: this.renameFolderData.folder.folder_id,
          name: this.renameFolderData.name,
        });
        this.showSuccess(this.tm("folder.messages.renameSuccess"));
        this.showRenameFolderDialog = false;
      } catch (error: any) {
        this.showError(error.message || this.tm("folder.messages.renameError"));
      } finally {
        this.renameLoading = false;
      }
    },

    openMoveFolderDialog(folder: Folder) {
      this.moveDialogType = "folder";
      this.moveDialogItem = folder;
      this.showMoveDialog = true;
    },

    confirmDeleteFolder(folder: Folder) {
      this.deleteFolderData = folder;
      this.showDeleteFolderDialog = true;
    },

    async submitDeleteFolder() {
      if (!this.deleteFolderData) return;

      this.deleteLoading = true;
      try {
        await this.deleteFolder(this.deleteFolderData.folder_id);
        this.showSuccess(this.tm("folder.messages.deleteSuccess"));
        this.showDeleteFolderDialog = false;
      } catch (error: any) {
        this.showError(error.message || this.tm("folder.messages.deleteError"));
      } finally {
        this.deleteLoading = false;
      }
    },

    // 导出/导入操作
    handlePersonaExport(message: string) {
      // 根据消息内容判断成功还是失败
      if (message.includes(this.tm("messages.exportSuccess"))) {
        this.showSuccess(message);
      } else {
        this.showError(message);
      }
    },

    openImportDialog() {
      this.showImportDialog = true;
    },

    confirmImport() {
      this.showImportDialog = false;
      this.triggerImport();
    },

    triggerImport() {
      const input = this.$refs.importFileInput as HTMLInputElement;
      if (input) {
        input.value = ""; // 清空之前的选择，允许重复导入同一文件
        input.click();
      }
    },

    async handleImportFile(event: Event) {
      const input = event.target as HTMLInputElement;
      const file = input.files?.[0];
      if (!file) return;

      try {
        const text = await file.text();
        let data: any;
        try {
          data = JSON.parse(text);
        } catch (e) {
          this.showError(this.tm("messages.importFormatError"));
          return;
        }

        if (!data || typeof data !== "object" || Array.isArray(data)) {
          this.showError(this.tm("messages.importFormatError"));
          return;
        }

        // 校验字段
        if (!data.system_prompt) {
          this.showError(this.tm("messages.importMissingPrompt"));
          return;
        }

        // 检查 persona_id 是否已存在
        let personaId = data.persona_id || "imported_persona";
        const basePersonaId = personaId;
        const listRes = await personaApi.list();
        const existingIds =
          listRes.data.status === "ok"
            ? (listRes.data.data || []).map((p: any) => p.persona_id)
            : [];

        let renamed = false;
        if (existingIds.includes(personaId)) {
          personaId = `${basePersonaId}_imported`;
          // 如果 _imported 也存在，加数字后缀
          let counter = 1;
          while (existingIds.includes(personaId)) {
            personaId = `${basePersonaId}_imported_${counter}`;
            counter++;
          }
          renamed = true;
        }

        // 构造新的人格数据
        const newPersona = {
          persona_id: personaId,
          system_prompt: data.system_prompt,
          begin_dialogs: data.begin_dialogs || [],
          tools: null, // 默认使用所有工具
          skills: null, // 默认使用所有 Skills
          folder_id: this.currentFolderId,
        };

        await personaApi.create(newPersona);

        // 刷新列表
        await this.refreshCurrentFolder();

        if (renamed) {
          this.showSuccess(
            this.tm("messages.importIdExists", { id: personaId }),
          );
        } else {
          this.showSuccess(this.tm("messages.importSuccess"));
        }
      } catch (error: any) {
        console.error("导入人格失败:", error);
        this.showError(
          this.tm("messages.importError", {
            error:
              error.response?.data?.message || error.message || String(error),
          }),
        );
      }
    },

    // 辅助方法
    formatDate(dateString: string | undefined | null): string {
      if (!dateString) return "";
      return new Date(dateString).toLocaleString();
    },

    showSuccess(message: string) {
      this.message = message;
      this.messageType = "success";
      this.showMessage = true;
    },

    showError(message: string) {
      this.message = message;
      this.messageType = "error";
      this.showMessage = true;
    },
  },
});
</script>

<style scoped>
.persona-manager {
  height: 100%;
}

.persona-page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 0 24px;
}

.manager-layout {
  display: flex;
  gap: 28px;
  height: 100%;
}

.sidebar {
  width: 232px;
  flex-shrink: 0;
  padding: 0;
  height: fit-content;
  max-height: calc(100vh - 200px);
  overflow: hidden;
  flex-direction: column;
}

.sidebar-header {
  min-height: 36px;
  padding: 0 0 8px;
  color: rgba(var(--v-theme-on-surface), 0.52);
  font-size: 0.75rem;
  font-weight: 500;
}

.main-content {
  flex: 1;
  min-width: 0;
}

.create-persona-button-group,
.create-persona-button-group :deep(.v-btn) {
  height: 36px !important;
}

.section-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 32px;
  font-size: 0.95rem;
  font-weight: 600;
}

.section-count {
  color: rgba(var(--v-theme-on-surface), 0.46);
  font-size: 0.75rem;
  font-weight: 500;
}

.card-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.system-prompt-content {
  max-height: 400px;
  overflow: auto;
  padding: 12px;
  border-radius: 8px;
  font-size: 14px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  background: rgba(var(--v-theme-on-surface), 0.035);
}

.import-example {
  max-height: 220px;
  font-family: monospace;
}

.import-fields-table {
  font-size: 0.875rem;
}

.dialog-content {
  background-color: rgba(var(--v-theme-on-surface), 0.035);
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 14px;
  line-height: 1.4;
  margin-bottom: 8px;
  white-space: pre-wrap;
  word-break: break-word;
}

@media (max-width: 960px) {
  .manager-layout {
    flex-direction: column;
    gap: 16px;
  }

  .sidebar {
    display: none;
  }

  .toolbar {
    align-items: flex-start !important;
  }

  .toolbar-actions {
    width: 100%;
    overflow-x: auto;
  }
}

@media (max-width: 600px) {
  .persona-page-header {
    align-items: flex-start;
    flex-wrap: wrap;
  }
}

@media (max-width: 700px) {
  .card-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.loading-container--pending {
  visibility: hidden;
}
</style>
