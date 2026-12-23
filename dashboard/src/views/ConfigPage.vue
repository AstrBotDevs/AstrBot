<template>
  <div class="config-workspace-shell d-flex flex-column h-100">
    <div class="config-toolbar-header config-toolbar-header--profiles">
      <div class="config-toolbar d-flex align-center justify-start ga-4 w-100">
        <div class="config-toolbar-controls d-flex align-center">
          <ConfigProfileMenu
            v-if="!isSystemConfig"
            :model-value="selectedConfigID || ''"
            :items="configInfoList"
            :disabled="initialConfigId !== null"
            @select="onConfigSelect"
            @manage="configManageDialog = true"
          />
        </div>
        <v-text-field
          v-if="configSearchExpanded"
          ref="configSearchInput"
          class="config-search-input"
          :model-value="configSearchKeyword"
          @update:model-value="onConfigSearchInput"
          @keydown.esc.prevent="configSearchKeyword = ''; configSearchExpanded = false; $nextTick(() => $refs.configSearchToggle?.$el.focus())"
          @blur="!configSearchKeyword && (configSearchExpanded = false)"
          prepend-inner-icon="mdi-magnify"
          :placeholder="tm('search.placeholder')"
          :aria-label="tm('search.placeholder')"
          hide-details clearable density="compact" variant="outlined"
        />
        <v-btn
          v-else
          ref="configSearchToggle"
          icon="mdi-magnify"
          variant="text"
          size="small"
          :aria-label="tm('search.placeholder')"
          @click="configSearchExpanded = true; $nextTick(() => $refs.configSearchInput?.focus())"
        />
        <v-btn
          v-if="!initialConfigId && !isSystemConfig"
          class="config-mappings-trigger flex-0-0"
          variant="text"
          prepend-icon="mdi-sitemap-outline"
          @click="mappingsDialog = true"
        >{{ tm('mappings.title') }}</v-btn>
      </div>
      <div class="config-toolbar-separator w-100 ml-0"></div>
    </div>

    <SessionMappingsDialog ref="mappingsDialogRef" :model-value="mappingsDialog" @update:model-value="onMappingsChange" />

    <div class="config-page-shell d-flex flex-column align-center w-100 position-relative">
    <v-alert v-if="!fetched && configLoadFailed" type="error" variant="tonal" class="flex-grow-0">
      {{ messages.loadError }}
      <v-btn variant="text" size="small" @click="getConfigInfoList(initialConfigId || selectedConfigID || 'default')">
        {{ t('core.common.reload') }}
      </v-btn>
    </v-alert>
    <LoadingState v-else-if="!fetched" variant="overlay" />
    <div
      v-if="selectedConfigID || isSystemConfig"
      class="config-panel d-flex flex-column align-stretch h-100"
    >

      <v-slide-y-transition mode="out-in">
        <v-form v-if="(selectedConfigID || isSystemConfig) && fetched" ref="configForm" :key="configLoadId" class="config-content w-100" @submit.prevent>
          <!-- 可视化编辑 -->
          <AstrBotCoreConfigWrapper
            :metadata="metadata"
            :config_data="config_data"
            :search-keyword="configSearchKeyword"
          />
        </v-form>
      </v-slide-y-transition>

      <!-- 浮动按钮放在 transition 外部 -->
      <template v-if="(selectedConfigID || isSystemConfig) && fetched">
        <v-tooltip :text="tm('actions.save')" location="left">
          <template v-slot:activator="{ props }">
            <v-btn v-bind="props" icon="mdi-content-save" size="x-large" class="config-save-fab"
              color="darkprimary" @click="updateConfig">
            </v-btn>
          </template>
        </v-tooltip>

        <v-tooltip :text="tm('codeEditor.title')" location="left">
          <template v-slot:activator="{ props }">
            <v-btn v-bind="props" icon="mdi-code-json" size="x-large" class="config-editor-fab" color="primary"
              @click="configToString(); codeEditorDialog = true">
            </v-btn>
          </template>
        </v-tooltip>

        <v-tooltip text="测试当前配置" location="left" v-if="!isSystemConfig">
          <template v-slot:activator="{ props }">
            <v-btn v-bind="props" icon="mdi-chat-processing" size="x-large"
              class="config-test-fab" color="primary"
              @click="openTestChat">
            </v-btn>
          </template>
        </v-tooltip>
      </template>

    </div>
  </div>

  <v-slide-y-reverse-transition>
    <div
      v-if="fetched && hasUnsavedChanges"
      class="unsaved-changes-pill d-flex align-center ga-2 rounded-pill"
      role="status"
      aria-live="polite"
    >
      <v-icon size="18">mdi-alert-circle-outline</v-icon>
      <span>{{ tm('messages.unsavedChangesNotice') }}</span>
    </div>
  </v-slide-y-reverse-transition>


  <!-- Full Screen Editor Dialog -->
  <v-dialog v-model="codeEditorDialog" fullscreen transition="dialog-bottom-transition" scrollable>
    <v-card>
      <v-toolbar color="primary" dark>
        <v-btn icon variant="text" @click="codeEditorDialog = false">
          <v-icon>mdi-close</v-icon>
        </v-btn>
        <v-toolbar-title>{{ tm('codeEditor.title') }}</v-toolbar-title>
        <v-spacer></v-spacer>
        <v-toolbar-items class="d-flex align-center">
          <v-btn class="ml-4" size="small" variant="text" @click="configToString()">{{
            tm('editor.revertCode') }}</v-btn>
          <v-btn v-if="config_data_has_changed" class="ml-4" size="small" variant="tonal" @click="applyStrConfig()">{{
            tm('editor.applyConfig') }}</v-btn>
          <small class="ml-4"><span aria-hidden="true">💡</span> {{ tm('editor.applyTip') }}</small>
        </v-toolbar-items>
      </v-toolbar>
      <v-card-text class="pa-0">
        <VueMonacoEditor language="json" theme="vs-dark" style="height: calc(100vh - 64px);"
          v-model:value="config_data_str">
        </VueMonacoEditor>
      </v-card-text>
    </v-card>
  </v-dialog>

  <!-- Config Management Dialog -->
  <v-dialog v-model="configManageDialog" max-width="800px">
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center justify-space-between">
        <span>{{ tm('configManagement.title') }}</span>
        <v-btn icon="mdi-close" variant="text" @click="configManageDialog = false"></v-btn>
      </v-card-title>

      <v-card-text>
        <small>{{ tm('configManagement.description') }}</small>
        <div class="mt-6 mb-4">
          <v-btn prepend-icon="mdi-plus" @click="startCreateConfig" variant="tonal" color="primary">
            {{ tm('configManagement.newConfig') }}
          </v-btn>
        </div>

        <!-- Config List -->
        <v-list lines="two">
          <v-list-item
            v-for="config in configInfoList"
            :key="config.id"
            :title="configDisplayName(config)"
            :subtitle="config.id"
          >
            <template v-slot:append>
              <div class="d-flex align-center ga-2">
                <v-btn icon="mdi-content-copy" size="small" variant="text" color="primary"
                  @click="startCopyConfig(config)"></v-btn>
                <v-btn icon="mdi-pencil" size="small" variant="text" color="warning"
                  v-if="config.id !== 'default'"
                  @click="startEditConfig(config)"></v-btn>
                <v-btn icon="mdi-delete" size="small" variant="text" color="error"
                  v-if="config.id !== 'default'"
                  @click="confirmDeleteConfig(config)"></v-btn>
              </div>
            </template>
          </v-list-item>
        </v-list>

        <!-- Create/Edit Form -->
        <v-divider v-if="showConfigForm" class="my-6"></v-divider>

        <div v-if="showConfigForm">
          <h3 class="mb-4">{{ configFormTitle }}</h3>

          <h4>{{ tm('configManagement.configName') }}</h4>

          <v-text-field v-model="configFormData.name" :label="tm('configManagement.fillConfigName')" variant="outlined" class="mt-4 mb-4"
            hide-details></v-text-field>

          <div class="d-flex justify-end mt-4 ga-2">
            <v-btn variant="text" @click="cancelConfigForm">{{ tm('buttons.cancel') }}</v-btn>
            <v-btn color="primary" variant="tonal" @click="saveConfigForm"
              :disabled="isConfigFormSaveDisabled">
              {{ isEditingConfig ? tm('buttons.update') : tm('buttons.create') }}
            </v-btn>
          </div>
        </div>
      </v-card-text>
    </v-card>
  </v-dialog>

  <v-snackbar :timeout="3000" elevation="6" :color="save_message_success" v-model="save_message_snack">
    {{ save_message }}
  </v-snackbar>

  <DashboardTwoFactorDialog
    v-if="configSavePendingPostData"
    v-model="configSave2faDialogVisible"
    :error-message="configSave2faError"
    :saving="configSave2faSaving"
    :rotation-hint="configSave2faRotationHint"
    @confirm="handleConfigSave2faConfirm"
    @cancel="handleConfigSave2faCancel"
  />

  <!-- 测试聊天抽屉 -->
  <v-overlay
    v-model="testChatDrawer"
    class="test-chat-overlay"
    location="right"
    transition="slide-x-reverse-transition"
    :scrim="true"
    @click:outside="closeTestChat"
  >
    <v-card class="test-chat-card" elevation="12">
      <div class="test-chat-header d-flex align-center justify-space-between">
        <div>
          <span class="text-h6">测试配置</span>
          <div v-if="selectedConfigInfo.name" class="text-caption text-medium-emphasis">
            {{ configDisplayName(selectedConfigInfo) }} ({{ testConfigId }})
          </div>
        </div>
        <v-btn icon variant="text" @click="closeTestChat">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </div>
      <v-divider></v-divider>
      <div class="test-chat-content overflow-hidden pa-0">
        <StandaloneChat v-if="testChatDrawer" :configId="testConfigId" />
      </div>
    </v-card>
  </v-overlay>

  <!-- 未保存更改确认弹窗 -->
  <UnsavedChangesConfirmDialog ref="unsavedChangesDialog" />

  </div>
</template>


<script>
import LoadingState from '@/components/shared/LoadingState.vue';
import { configProfileApi, systemConfigApi } from '@/api/v1';
import AstrBotCoreConfigWrapper from '@/components/config/AstrBotCoreConfigWrapper.vue';
import SessionMappingsDialog from '@/components/config/SessionMappingsDialog.vue';
import ConfigProfileMenu from '@/components/config/ConfigProfileMenu.vue';
import StandaloneChat from '@/components/chat/StandaloneChat.vue';
import { LazyMonacoEditor as VueMonacoEditor } from '@/components/shared/LazyMonacoEditor';
import { useI18n, useModuleI18n } from '@/i18n/composables';
import {
  askForConfirmation as askForConfirmationDialog,
  useConfirmDialog
} from '@/utils/confirmDialog';
import UnsavedChangesConfirmDialog from '@/components/config/UnsavedChangesConfirmDialog.vue';
import DashboardTwoFactorDialog from '@/components/shared/DashboardTwoFactorDialog.vue';
import { normalizeTextInput } from '@/utils/inputValue';

export default {
  name: 'ConfigPage',
  components: {
    LoadingState,
    SessionMappingsDialog,
    AstrBotCoreConfigWrapper,
    ConfigProfileMenu,
    VueMonacoEditor,
    StandaloneChat,
    UnsavedChangesConfirmDialog,
    DashboardTwoFactorDialog
  },
  props: {
    initialConfigId: {
      type: String,
      default: null
    }
  },
  setup() {
    const { t } = useI18n();
    const { tm } = useModuleI18n('features/config');
    const { tm: tmMeta } = useModuleI18n('features/config-metadata');
    const confirmDialog = useConfirmDialog();

    return {
      t,
      tm,
      tmMeta,
      confirmDialog
    };
  },

// 检查未保存的更改
  async beforeRouteLeave(to, from, next) {
    if (this.mappingsDialog && !await this.$refs.mappingsDialogRef?.canLeave()) {
      next(false);
      return;
    }
    if (this.hasUnsavedChanges) {
      const confirmed = await this.$refs.unsavedChangesDialog?.open({
        title: this.tm('unsavedChangesWarning.dialogTitle'),
        message: this.tm('unsavedChangesWarning.leavePage'),
        confirmHint: `${this.tm('unsavedChangesWarning.options.saveAndSwitch')}:${this.tm('unsavedChangesWarning.options.confirm')}`,
        cancelHint: `${this.tm('unsavedChangesWarning.options.discardAndSwitch')}:${this.tm('unsavedChangesWarning.options.cancel')}`,
        closeHint: `${this.tm('unsavedChangesWarning.options.closeCard')}:"x"`
      });
      // 关闭弹窗不跳转
      if (confirmed === 'close') {
        next(false);
      } else if (confirmed) {
        const result = await this.updateConfig();
        if (this.isSystemConfig) {
          next(false);
        } else {
          if (result?.success) {
            await new Promise(resolve => setTimeout(resolve, 800));
            next();
          } else {
            next(false);
          }
        }
      } else {
        this.hasUnsavedChanges = false;
        next();
      }
    } else {
      next();
    }
  },

  computed: {
    messages() {
      return {
        loadError: this.tm('messages.loadError'),
        saveSuccess: this.tm('messages.saveSuccess'),
        saveError: this.tm('messages.saveError'),
        configApplied: this.tm('messages.configApplied'),
        configApplyError: this.tm('messages.configApplyError')
      };
    },
    // 检查配置是否变化
    configHasChanges() {
      if (!this.originalConfigData || !this.config_data) return false;
      return JSON.stringify(this.originalConfigData) !== JSON.stringify(this.config_data);
    },
    configInfoNameList() {
      return this.configInfoList.map(info => info.name);
    },
    selectedConfigInfo() {
      return this.configInfoList.find(info => info.id === this.selectedConfigID) || {};
    },
    configFormTitle() {
      if (this.isEditingConfig) {
        return this.tm('configManagement.editConfig');
      }
      if (this.isCopyingConfig) {
        return this.tm('configManagement.copyConfig');
      }
      return this.tm('configManagement.newConfig');
    },
    isConfigFormSaveDisabled() {
      const isNameEmpty = !this.normalizeConfigName(this.configFormData.name);
      return isNameEmpty || (this.isCopyingConfig && !this.copySourceConfigId);
    },
    hasUnsavedChanges() {
      if (!this.fetched) {
        return false;
      }
      return this.getConfigSnapshot(this.config_data) !== this.lastSavedConfigSnapshot;
    }
  },
  watch: {
    config_data_str(val) {
      this.config_data_has_changed = true;
    },
    config_data: {
      deep: true,
      handler() {
        if (this.fetched) {
          this.hasUnsavedChanges = this.configHasChanges;
        }
      }
    },
    '$route.query.scope'(scope) {
      if (scope === 'sessions' && !this.initialConfigId) this.mappingsDialog = true;
    },
    async '$route.fullPath'(newVal) {
      if (this.extractConfigTypeFromHash(newVal) === 'system') {
        this.$router.replace('/settings#system-config');
        return;
      }
      await this.syncConfigTypeFromHash(newVal);
    },
    initialConfigId(newVal) {
      if (newVal) {
        this.getConfigInfoList(newVal);
      }
    }
  },
  data() {
    return {
      mappingsDialog: false,
      codeEditorDialog: false,
      configManageDialog: false,
      showConfigForm: false,
      isEditingConfig: false,
      isCopyingConfig: false,
      config_data_has_changed: false,
      config_data_str: "",
      config_data: {
        config: {}
      },
      fetched: false,
      configLoadFailed: false,
      metadata: {},
      save_message_snack: false,
      save_message: "",
      save_message_success: "",
      configLoadId: 0,
      configListId: 0,
      codeEditorLoadId: null,
      lastSavedConfigSnapshot: '',
      configSave2faDialogVisible: false,
      configSave2faError: '',
      configSave2faSaving: false,
      configSave2faRotationHint: '',
      configSavePendingPostData: null,

      // 配置类型切换
      configType: 'normal', // 'normal' 或 'system'
      configSearchKeyword: '',
      configSearchExpanded: false,

      // 系统配置开关
      isSystemConfig: false,

      // 多配置文件管理
      selectedConfigID: null, // 用于存储当前选中的配置项信息
      configInfoList: [],
      configFormData: {
        name: '',
      },
      editingConfigId: null,
      copySourceConfigId: '',

      // 测试聊天
      testChatDrawer: false,
      testConfigId: null,

      // 未保存的更改状态
      hasUnsavedChanges: false,
      // 存储原始配置
      originalConfigData: null,
    }
  },
  mounted() {
    const hashConfigType = this.extractConfigTypeFromHash(
      this.$route?.fullPath || ''
    );
    if (hashConfigType === 'system') {
      this.$router.replace('/settings#system-config');
      return;
    }
    this.configType = hashConfigType || 'normal';
    this.isSystemConfig = this.configType === 'system';

    if (this.$route?.query?.scope === 'sessions' && !this.initialConfigId) this.mappingsDialog = true;
    const targetConfigId = this.initialConfigId || 'default';
    this.getConfigInfoList(targetConfigId);
    // 初始化配置类型状态
    this.configType = this.isSystemConfig ? 'system' : 'normal';
    // 监听语言切换事件，重新加载配置以获取插件的 i18n 数据
    window.addEventListener('astrbot-locale-changed', this.handleLocaleChange);

    // 保存初始配置
    this.$watch('config_data', (newVal) => {
      if (!this.originalConfigData && newVal) {
        this.originalConfigData = JSON.parse(JSON.stringify(newVal));
      }
    }, { immediate: false, deep: true });
  },

  beforeUnmount() {
    // 移除语言切换事件监听器
    window.removeEventListener('astrbot-locale-changed', this.handleLocaleChange);
  },
  methods: {
    onMappingsChange(open) {
      this.mappingsDialog = open;
      if (!open && this.$route?.query?.scope === 'sessions') {
        const query = {...this.$route.query};
        delete query.scope;
        this.$router.replace({path: '/config', query});
      }
    },
    // 处理语言切换事件，重新加载配置以获取插件的 i18n 数据
    handleLocaleChange() {
      // 重新加载当前配置
      if (this.isSystemConfig) {
        this.getConfig();
      } else if (this.selectedConfigID) {
        this.getConfig(this.selectedConfigID);
      }
    },
    onConfigSearchInput(value) {
      this.configSearchKeyword = normalizeTextInput(value);
    },

    extractConfigTypeFromHash(hash) {
      const rawHash = String(hash || '');
      const lastHashIndex = rawHash.lastIndexOf('#');
      if (lastHashIndex === -1) {
        return null;
      }
      const cleanHash = rawHash.slice(lastHashIndex + 1);
      return cleanHash === 'system' || cleanHash === 'normal' ? cleanHash : null;
    },
    async syncConfigTypeFromHash(hash) {
      const configType = this.extractConfigTypeFromHash(hash);
      if (!configType || configType === this.configType) {
        return false;
      }

      this.configType = configType;
      await this.onConfigTypeToggle();
      return true;
    },
    getConfigInfoList(abconf_id) {
      const loadId = this.configLoadId;
      const listId = ++this.configListId;
      if (abconf_id) this.configLoadFailed = false;
      configProfileApi.list().then((res) => {
        // A later selection can supersede the target without invalidating a menu refresh.
        if (listId !== this.configListId) return;
        this.configInfoList = res.data.data.info_list;
        if (loadId !== this.configLoadId || !abconf_id) return;

        const target = this.configInfoList.find((item) => item.id === abconf_id) ?? this.configInfoList[0];
        if (!target) {
          this.configLoadFailed = true;
          return;
        }

        if (
          this.fetched &&
          this.hasUnsavedChanges &&
          this.configInfoList.some((item) => item.id === this.selectedConfigID)
        ) {
          if (target.id !== this.selectedConfigID) this.onConfigSelect(target.id);
          return;
        }

        this.selectedConfigID = target.id;
        this.getConfig(target.id);
      }).catch((err) => {
        if (listId !== this.configListId || loadId !== this.configLoadId) return;
        if (abconf_id && !this.fetched) {
          this.configLoadFailed = true;
          return;
        }
        this.save_message = this.messages.loadError;
        this.save_message_snack = true;
        this.save_message_success = "error";
      });
    },
    getConfig(abconf_id) {
      // Switching away and back can leave two requests for the same profile in flight.
      const loadId = ++this.configLoadId;
      this.resetConfigSave2fa();
      this.codeEditorDialog = false;
      this.codeEditorLoadId = null;
      this.fetched = false;
      this.configLoadFailed = false;
      const request = this.isSystemConfig
        ? systemConfigApi.get()
        : configProfileApi.get(abconf_id || this.selectedConfigID);

      request.then((res) => {
        if (loadId !== this.configLoadId) return;
        this.config_data = res.data.data.config;
        this.lastSavedConfigSnapshot = this.getConfigSnapshot(this.config_data);
        this.fetched = true;
        this.metadata = res.data.data.metadata;
        this.$nextTick(() => {
          if (loadId !== this.configLoadId) return;
          this.originalConfigData = JSON.parse(JSON.stringify(this.config_data));
          this.hasUnsavedChanges = false;
        });
      }).catch(() => {
        if (loadId === this.configLoadId) this.configLoadFailed = true;
      });
    },
    async updateConfig() {
      if (!this.fetched) return;
      const loadId = this.configLoadId;
      if (this.$refs.configForm && !(await this.$refs.configForm.validate()).valid) {
        return { success: false };
      }
      if (loadId !== this.configLoadId) return { success: false };

      const postData = {
        config: JSON.parse(JSON.stringify(this.config_data)),
      };

      if (this.isSystemConfig) {
        postData.conf_id = 'default';
      } else {
        postData.conf_id = this.selectedConfigID;
      }

      return this.saveAstrbotConfig(postData);
    },
    async saveAstrbotConfig(postData, headers = {}, allow2faPrompt = true) {
      const loadId = this.configLoadId;
      try {
        const confId = postData.conf_id || 'default';
        const requestConfig = {
          headers,
          validateStatus: (status) => (status >= 200 && status < 300) || status === 401,
        };
        const res = this.isSystemConfig
          ? await systemConfigApi.update(postData.config, requestConfig)
          : await configProfileApi.update(confId, postData.config, requestConfig);
        if (loadId !== this.configLoadId) return { success: false };

        if (res.status === 401 && res.data?.data?.totp_required) {
          if (allow2faPrompt && !headers['X-2FA-Code']) {
            this.configSavePendingPostData = JSON.parse(JSON.stringify(postData));
            this.configSave2faError = '';
            this.configSave2faRotationHint = this._getConfigSaveRotationHint(postData);
            this.configSave2faDialogVisible = true;
            return { success: false, requires2fa: true };
          }
          this.configSave2faError = this.tmMeta('system_group.system.dashboard.totp.configSaveError');
          this.configSave2faDialogVisible = true;
          return { success: false, requires2fa: true };
        }

        if (res.data.status === "ok") {
          this.resetConfigSave2fa();
          const savedSnapshot = this.getConfigSnapshot(postData.config);
          this.lastSavedConfigSnapshot = savedSnapshot;
          this.save_message = res.data.message || this.messages.saveSuccess;
          this.save_message_snack = true;
          this.save_message_success = "success";
          this.onConfigSaved(postData.config, savedSnapshot);

          return { success: true };
        }

        this.save_message = res.data.message || this.messages.saveError;
        this.save_message_snack = true;
        this.save_message_success = "error";
        return { success: false };
      } catch (err) {
        if (loadId !== this.configLoadId) return { success: false };
        this.save_message = this.messages.saveError;
        this.save_message_snack = true;
        this.save_message_success = "error";
        return { success: false };
      }
    },
    async handleConfigSave2faConfirm(payload) {
      if (!this.configSavePendingPostData || this.configSave2faSaving) {
        return;
      }
      const loadId = this.configLoadId;
      this.configSave2faSaving = true;
      this.configSave2faError = '';
      const headers = {
        'X-2FA-Code': payload,
      };
      try {
        await this.saveAstrbotConfig(
          JSON.parse(JSON.stringify(this.configSavePendingPostData)),
          headers,
          false,
        );
      } finally {
        if (loadId === this.configLoadId) this.configSave2faSaving = false;
      }
    },
    handleConfigSave2faCancel() {
      if (this.lastSavedConfigSnapshot && this.config_data?.dashboard?.totp) {
        try {
          const savedConfig = JSON.parse(this.lastSavedConfigSnapshot);
          const savedTotp = savedConfig?.dashboard?.totp;
          if (savedTotp) {
            this.config_data.dashboard.totp.enable = savedTotp.enable;
            this.config_data.dashboard.totp.secret = savedTotp.secret;
            this.config_data.dashboard.totp.recovery_code_hash = savedTotp.recovery_code_hash;
          }
        } catch (_) {
          // ignore parse errors
        }
      }
      this.resetConfigSave2fa();
    },
    resetConfigSave2fa() {
      this.configSavePendingPostData = null;
      this.configSave2faDialogVisible = false;
      this.configSave2faSaving = false;
      this.configSave2faError = '';
      this.configSave2faRotationHint = '';
    },
    _getConfigSaveRotationHint(postData) {
      const postedSecret = postData?.config?.dashboard?.totp?.secret;
      if (postedSecret && typeof postedSecret === 'string' && postedSecret.trim()) {
        return this.tmMeta('system_group.system.dashboard.totp.configSaveRotationHint');
      }
      return '';
    },
    // 重置未保存状态
    onConfigSaved(savedConfig = this.config_data, savedSnapshot = this.getConfigSnapshot(savedConfig)) {
      this.originalConfigData = JSON.parse(JSON.stringify(savedConfig));
      this.hasUnsavedChanges = this.getConfigSnapshot(this.config_data) !== savedSnapshot;
    },

    configToString() {
      this.codeEditorLoadId = this.configLoadId;
      this.config_data_str = JSON.stringify(this.config_data, null, 2);
      this.config_data_has_changed = false;
    },
    applyStrConfig() {
      if (this.codeEditorLoadId !== this.configLoadId) return;
      try {
        this.config_data = JSON.parse(this.config_data_str);
        this.config_data_has_changed = false;
        this.save_message_success = "success";
        this.save_message = this.messages.configApplied;
        this.save_message_snack = true;
      } catch (e) {
        this.save_message_success = "error";
        this.save_message = this.messages.configApplyError;
        this.save_message_snack = true;
      }
    },
    createNewConfig(configName) {
      configProfileApi.create({
        name: configName
      }).then((res) => {
        if (res.data.status === "ok") {
          this.save_message = res.data.message;
          this.save_message_snack = true;
          this.save_message_success = "success";
          this.getConfigInfoList(res.data.data.conf_id);
          this.cancelConfigForm();
        } else {
          this.save_message = res.data.message;
          this.save_message_snack = true;
          this.save_message_success = "error";
        }
      }).catch((err) => {
        console.error(err);
        this.save_message = this.tm('configManagement.createFailed');
        this.save_message_snack = true;
        this.save_message_success = "error";
      });
    },
    normalizeConfigName(name) {
      return typeof name === 'string' ? name.trim() : '';
    },
    configDisplayName(config) {
      if (config?.id === 'default') {
        return this.tm('configSelection.defaultConfig');
      }
      return config?.name || config?.id || '';
    },
    hasDuplicateConfigName(name, excludeId = null) {
      const normalizedName = this.normalizeConfigName(name);
      if (!normalizedName) {
        return false;
      }
      return this.configInfoList.some((config) => {
        if (!config || !config.name) {
          return false;
        }
        if (excludeId && config.id === excludeId) {
          return false;
        }
        return this.normalizeConfigName(config.name) === normalizedName;
      });
    },
    async onConfigSelect(value) {
      if (value === '_%manage%_') {
        this.configManageDialog = true;
        return;
      } else {
        // 检查是否有未保存的更改
        if (this.fetched && this.hasUnsavedChanges) {
          const loadId = this.configLoadId;
          const message = this.tm('unsavedChangesWarning.switchConfig');
          const saveAndSwitch = await this.$refs.unsavedChangesDialog?.open({
            title: this.tm('unsavedChangesWarning.dialogTitle'),
            message: message,
            confirmHint: `${this.tm('unsavedChangesWarning.options.saveAndSwitch')}:${this.tm('unsavedChangesWarning.options.confirm')}`,
            cancelHint: `${this.tm('unsavedChangesWarning.options.discardAndSwitch')}:${this.tm('unsavedChangesWarning.options.cancel')}`,
            closeHint: `${this.tm('unsavedChangesWarning.options.closeCard')}:"x"`
          });
          // 关闭弹窗不切换
          if (loadId !== this.configLoadId || saveAndSwitch === 'close') {
            return;
          }
          if (saveAndSwitch) {
            const result = await this.updateConfig();
            if (loadId !== this.configLoadId || !result?.success || this.hasUnsavedChanges) return;
          }
        }
        this.selectedConfigID = value;
        this.getConfig(value);
      }
    },
    setConfigFormState({ mode = 'create', config = null, visible = true } = {}) {
      this.showConfigForm = visible;
      this.isEditingConfig = mode === 'edit';
      this.isCopyingConfig = mode === 'copy';
      this.editingConfigId = this.isEditingConfig && config ? config.id : null;
      this.copySourceConfigId = this.isCopyingConfig && config ? config.id : '';

      let name = '';
      if (this.isEditingConfig && config) {
        name = config.name || '';
      } else if (this.isCopyingConfig && config) {
        name = `${config.name || ''}-copy`;
      }
      this.configFormData = { name };
    },
    startCreateConfig() {
      this.setConfigFormState({ mode: 'create' });
    },
    startEditConfig(config) {
      this.setConfigFormState({ mode: 'edit', config });
    },
    startCopyConfig(config) {
      this.setConfigFormState({ mode: 'copy', config });
    },
    cancelConfigForm() {
      this.setConfigFormState({ visible: false });
    },
    saveConfigForm() {
      const normalizedName = this.normalizeConfigName(this.configFormData.name);
      if (!normalizedName) {
        this.save_message = this.tm('configManagement.pleaseEnterName');
        this.save_message_snack = true;
        this.save_message_success = "error";
        return;
      }
      const excludeId = this.isEditingConfig ? this.editingConfigId : null;
      if (this.hasDuplicateConfigName(normalizedName, excludeId)) {
        this.save_message = this.tm('configManagement.nameExists');
        this.save_message_snack = true;
        this.save_message_success = "error";
        return;
      }
      this.configFormData.name = normalizedName;
      if (this.isEditingConfig) {
        this.updateConfigInfo(normalizedName);
      } else if (this.isCopyingConfig) {
        this.copyConfig(normalizedName);
      } else {
        this.createNewConfig(normalizedName);
      }
    },
    copyConfig(configName) {
      configProfileApi.get(this.copySourceConfigId).then((res) => {
        const sourceConfig = res.data?.data?.config;
        if (!sourceConfig) {
          this.save_message = this.tm('configManagement.copyFailed');
          this.save_message_snack = true;
          this.save_message_success = "error";
          return;
        }
        return configProfileApi.create({
          name: configName,
          config: sourceConfig
        });
      }).then((res) => {
        if (!res) return;
        if (res.data.status === "ok") {
          this.save_message = res.data.message;
          this.save_message_snack = true;
          this.save_message_success = "success";
          this.getConfigInfoList(res.data.data.conf_id);
          this.cancelConfigForm();
        } else {
          this.save_message = res.data.message;
          this.save_message_snack = true;
          this.save_message_success = "error";
        }
      }).catch((err) => {
        console.error(err);
        this.save_message = err?.response?.data?.message || this.tm('configManagement.copyFailed');
        this.save_message_snack = true;
        this.save_message_success = "error";
      });
    },
    async confirmDeleteConfig(config) {
      const message = this.tm('configManagement.confirmDelete').replace('{name}', config.name);
      if (await askForConfirmationDialog(message, this.confirmDialog)) {
        this.deleteConfig(config.id);
      }
    },
    deleteConfig(configId) {
      configProfileApi.delete(configId).then((res) => {
        if (res.data.status === "ok") {
          this.save_message = res.data.message;
          this.save_message_snack = true;
          this.save_message_success = "success";
          this.cancelConfigForm();
          // 删除成功后，更新配置列表
          this.getConfigInfoList(configId === this.selectedConfigID ? "default" : null);
        } else {
          this.save_message = res.data.message;
          this.save_message_snack = true;
          this.save_message_success = "error";
        }
      }).catch((err) => {
        console.error(err);
        this.save_message = this.tm('configManagement.deleteFailed');
        this.save_message_snack = true;
        this.save_message_success = "error";
      });
    },
    updateConfigInfo(configName) {
      configProfileApi.rename(this.editingConfigId, configName).then((res) => {
        if (res.data.status === "ok") {
          this.save_message = res.data.message;
          this.save_message_snack = true;
          this.save_message_success = "success";
          this.getConfigInfoList();
          this.cancelConfigForm();
        } else {
          this.save_message = res.data.message;
          this.save_message_snack = true;
          this.save_message_success = "error";
        }
      }).catch((err) => {
        console.error(err);
        this.save_message = this.tm('configManagement.updateFailed');
        this.save_message_snack = true;
        this.save_message_success = "error";
      });
    },
    async onConfigTypeToggle() {
      // 检查是否有未保存的更改
      if (this.hasUnsavedChanges) {
        const message = this.tm('unsavedChangesWarning.leavePage');
        const saveAndSwitch = await this.$refs.unsavedChangesDialog?.open({
          title: this.tm('unsavedChangesWarning.dialogTitle'),
          message: message,
          confirmHint: `${this.tm('unsavedChangesWarning.options.saveAndSwitch')}:${this.tm('unsavedChangesWarning.options.confirm')}`,
          cancelHint: `${this.tm('unsavedChangesWarning.options.discardAndSwitch')}:${this.tm('unsavedChangesWarning.options.cancel')}`,
          closeHint: `${this.tm('unsavedChangesWarning.options.closeCard')}:"x"`
        });
        // 关闭弹窗
        if (saveAndSwitch === 'close') {
          // 恢复路由
          const originalHash = this.isSystemConfig ? '#system' : '#normal';
          this.$router.replace('/config' + originalHash);
          this.configType = this.isSystemConfig ? 'system' : 'normal';
          return;
        }
        if (saveAndSwitch) {
          await this.updateConfig();
          // 系统配置保存后不跳转
          if (this.isSystemConfig) {
            this.$router.replace('/settings#system-config');
            return;
          }
        }
      }
      this.isSystemConfig = this.configType === 'system';
      this.fetched = false; // 重置加载状态

      if (this.isSystemConfig) {
        // 切换到系统配置
        this.getConfig();
      } else {
        // 切换回普通配置，如果有选中的配置文件则加载，否则加载default
        if (this.selectedConfigID) {
          this.getConfig(this.selectedConfigID);
        } else {
          this.getConfigInfoList("default");
        }
      }
    },
    onSystemConfigToggle() {
      // 保持向后兼容性，更新 configType
      this.configType = this.isSystemConfig ? 'system' : 'normal';

      this.onConfigTypeToggle();
    },
    openTestChat() {
      if (!this.selectedConfigID) {
        this.save_message = "请先选择一个配置文件";
        this.save_message_snack = true;
        this.save_message_success = "warning";
        return;
      }
      this.testConfigId = this.selectedConfigID;
      this.testChatDrawer = true;
    },
    closeTestChat() {
      this.testChatDrawer = false;
      this.testConfigId = null;
    },
    getConfigSnapshot(config) {
      return JSON.stringify(config ?? {});
    }
  },
}

</script>

<style lang="scss" scoped>
@use "@/styles/action-buttons" as actions;

.config-page-shell {
  flex: 1;
  min-height: 0;
}

.config-panel {
  width: min(100%, 940px);
  min-height: 0;
  padding: 0 var(--astrbot-space-4-5) var(--astrbot-space-2);
}

.config-save-fab {
  @include actions.fab-position($z-index: null);
}

.config-editor-fab {
  @include actions.fab-position($row: 1, $z-index: null);
}

.config-test-fab {
  @include actions.fab-position($row: 2, $z-index: null);
}

.config-workspace-shell {
  min-height: 0;
}

.config-workspace-shell > .config-toolbar-header {
  flex: 0 0 auto;
  width: min(100%, 940px);
  margin: var(--astrbot-space-2) auto var(--astrbot-space-6);
  padding: 0 var(--astrbot-space-4-5);
}

.config-workspace-shell > .config-toolbar-header :deep(.config-profile-trigger) {
  padding: var(--astrbot-space-2) 0;
  max-width: 220px;
  font-size: var(--astrbot-font-size-lg);
  font-weight: var(--astrbot-weight-semibold);
}
.config-workspace-shell > .config-toolbar-header :deep(.config-profile-trigger__title) {
  font-size: var(--astrbot-font-size-lg);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.config-toolbar-header--profiles :is(.config-toolbar, .config-toolbar-separator) {
  max-width: 840px;
}
.config-toolbar-separator { background: rgba(var(--v-theme-on-surface), .1); margin-top: var(--astrbot-space-3); }
.config-mappings-trigger { margin-left: auto; font-size: var(--astrbot-font-size-md); color: rgba(var(--v-theme-on-surface), .7); }
@media (max-width: 720px) {
  .config-workspace-shell > .config-toolbar-header { padding: 0; margin-bottom: var(--astrbot-space-4); }
  .config-toolbar { flex-wrap: wrap; }
  .config-mappings-trigger { margin-left: auto; }
}

/* Pin the toolbar and navigation while the right configuration form scrolls. */
.config-content {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.config-content :deep(.config-workspace) {
  height: 100%;
  grid-template-rows: minmax(0, 1fr);
  align-items: stretch;
}

.config-content :deep(.config-workspace__nav) {
  position: static;
  top: auto;
  height: 100%;
  overflow-y: auto;
}

.config-content :deep(.config-workspace__main) {
  height: 100%;
  overflow-y: auto;
}

@media (max-width: 720px) {
  .config-content :deep(.config-workspace) {
    grid-template-rows: auto minmax(0, 1fr);
  }

  .config-content :deep(.config-workspace__nav) {
    height: auto;
    overflow-y: hidden;
  }
}

.config-toolbar {
  padding: 0;
}

.config-toolbar-controls {
  min-width: 0;
}

.config-search-input {
  flex: 1 1 200px;
  max-width: 320px;
  min-width: 140px;
}

.config-toolbar :deep(.v-field) {
  border-radius: var(--astrbot-radius-control);
}

.config-toolbar-separator {
  height: 1px;
}

.config-toolbar-separator :deep(.v-divider) {
  border-color: rgba(var(--v-theme-on-surface), 0.1);
  opacity: 1;
}

.unsaved-changes-pill {
  position: fixed;
  left: calc(var(--v-layout-left, 0px) + 32px);
  bottom: 52px;
  z-index: 1005;
  max-width: min(440px, calc(100vw - var(--v-layout-left, 0px) - 160px));
  padding: 9px 14px 9px 12px;
  background: rgba(var(--v-theme-surface), 0.94);
  color: rgba(var(--v-theme-on-surface), 0.82);
  box-shadow: var(--astrbot-drawer-shadow);
  backdrop-filter: blur(16px);
  font-size: 0.8125rem;
  line-height: 1.25rem;
  white-space: nowrap;
  pointer-events: none;
}

@media (max-width: 767px) {
  .config-panel {
    width: 100%;
    padding: 0 var(--astrbot-space-3-5) var(--astrbot-space-2);
  }

  .config-toolbar {
    flex-wrap: wrap;
    padding: var(--astrbot-space-1) 0;
    padding-right: 0 !important;
  }

  .config-toolbar-controls {
    flex: 0 1 auto;
    width: auto;
  }

  .config-search-input {
    min-width: 0 !important;
  }

  .unsaved-changes-pill {
    right: 16px;
    bottom: 16px;
    left: 16px;
    max-width: none;
    white-space: normal;
  }
}

/* 测试聊天抽屉样式 */
.test-chat-overlay {
  align-items: stretch;
  justify-content: flex-end;
}

.test-chat-card {
  width: clamp(320px, 50vw, 720px);
  height: calc(100vh - 32px);
  display: flex;
  flex-direction: column;
  margin: var(--astrbot-space-4);
}

.test-chat-header {
  padding: var(--astrbot-space-4) var(--astrbot-space-5) var(--astrbot-space-3) var(--astrbot-space-5);
}

.test-chat-content {
  flex: 1;
  border-radius: 0 0 16px 16px;
}
</style>
