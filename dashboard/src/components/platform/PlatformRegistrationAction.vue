<template>
  <div v-if="action" class="platform-registration-panel">
    <div class="registration-scan-title">
      {{ tm(action.scanTitleKey) }}
    </div>

    <div class="registration-scan-content">
      <div class="registration-qr-stage">
        <div
          class="registration-qr-shell"
          :class="{ 'registration-qr-shell-created': flow.status === 'created' }"
        >
          <QrCodeViewer
            v-if="qrValue"
            :value="qrValue"
            :alt="tm(action.titleKey)"
            :size="150"
            :margin="1"
          />
          <div v-else class="registration-qr-loading">
            <v-progress-circular indeterminate color="primary"></v-progress-circular>
          </div>
        </div>

        <div v-if="flow.status === 'created'" class="registration-created-overlay">
          <div class="registration-created-mark">
            <v-icon size="58" color="white">mdi-check</v-icon>
          </div>
        </div>
      </div>

      <div class="registration-action-status mt-2">
        <v-icon size="small" class="me-1" :color="getStatusColor(flow.status)">
          {{ getStatusIcon(flow.status) }}
        </v-icon>
        {{ getStatusText(flow.status) }}
      </div>
    </div>

    <WeixinVerificationForm
      v-if="flow.status === 'verification_required'"
      :rejected="flow.codeRejected"
      @submit="submitCode"
    />
    <v-btn
      v-if="platformConfig.type === 'weixin_oc' && ['expired', 'verification_blocked'].includes(flow.status)"
      variant="tonal"
      @click="startAction"
    >
      {{ tm('registrationAction.weixinOc.newQr') }}
    </v-btn>
    <div v-if="flow.message" class="registration-action-message mt-2">
      {{ flow.message }}
    </div>
  </div>
</template>

<script>
import { botApi } from '@/api/v1';
import { useModuleI18n } from '@/i18n/composables';
import QrCodeViewer from '@/components/shared/QrCodeViewer.vue';
import WeixinVerificationForm from './WeixinVerificationForm.vue';

const FEISHU_DOMAIN = 'https://open.feishu.cn';

const REGISTRATION_ACTIONS = {
  lark: {
    icon: 'mdi-qrcode',
    titleKey: 'registrationAction.lark.title',
    scanTitleKey: 'registrationAction.lark.scanTitle',
    successKey: 'registrationAction.created',
  },
  weixin_oc: {
    icon: 'mdi-qrcode',
    titleKey: 'registrationAction.weixinOc.title',
    scanTitleKey: 'registrationAction.weixinOc.scanTitle',
    successKey: 'registrationAction.weixinOc.created',
    statusKeyPrefix: 'registrationAction.weixinOc.status',
  },
  dingtalk: {
    icon: 'mdi-qrcode',
    titleKey: 'registrationAction.dingtalk.title',
    scanTitleKey: 'registrationAction.dingtalk.scanTitle',
    successKey: 'registrationAction.dingtalk.created',
  },
  qq_official: {
    icon: 'mdi-qrcode',
    titleKey: 'registrationAction.qqOfficial.title',
    scanTitleKey: 'registrationAction.qqOfficial.scanTitle',
    successKey: 'registrationAction.qqOfficial.created',
    statusKeyPrefix: 'registrationAction.qqOfficial.status',
  },
  qq_official_webhook: {
    icon: 'mdi-qrcode',
    titleKey: 'registrationAction.qqOfficial.title',
    scanTitleKey: 'registrationAction.qqOfficial.scanTitle',
    successKey: 'registrationAction.qqOfficial.created',
    statusKeyPrefix: 'registrationAction.qqOfficial.status',
  },
};

export default {
  name: 'PlatformRegistrationAction',
  components: { QrCodeViewer, WeixinVerificationForm },
  emits: ['success', 'error', 'created'],
  props: {
    platformConfig: {
      type: Object,
      default: null,
    },
    active: {
      type: Boolean,
      default: true,
    },
  },
  setup() {
    const { tm } = useModuleI18n('features/platform');
    return { tm };
  },
  data() {
    return {
      flow: {
        status: 'idle',
      },
      loading: false,
      pollTimer: null,
      generation: 0,
      pendingVerifyCode: '',
    };
  },
  computed: {
    action() {
      return REGISTRATION_ACTIONS[this.platformConfig?.type] || null;
    },
    selectedDomain() {
      return this.platformConfig?.domain || FEISHU_DOMAIN;
    },
    qrValue() {
      return this.flow.verification_uri_complete
        || this.flow.qrcode_img_content
        || this.flow.qrcode
        || '';
    },
  },
  watch: {
    active: {
      immediate: true,
      handler(active) {
        if (active) {
          this.ensureStarted();
        } else {
          this.resetFlow();
        }
      },
    },
    'platformConfig.type'() {
      this.resetFlow();
      this.ensureStarted();
    },
  },
  beforeUnmount() {
    this.resetFlow();
  },
  methods: {
    resetFlow() {
      this.generation++;
      this.loading = false;
      this.pendingVerifyCode = '';
      this.stopPolling();
      this.flow = { status: 'idle' };
    },
    ensureStarted() {
      if (!this.active || !this.action || this.flow.status !== 'idle') {
        return;
      }
      this.startAction();
    },
    buildPayload(action, extra = {}) {
      return {
        action,
        platform_config: {
          ...this.platformConfig,
          domain: this.selectedDomain,
        },
        ...extra,
      };
    },
    async startAction() {
      if (!this.action || this.loading) {
        return;
      }
      this.resetFlow();
      const generation = this.generation;
      this.loading = true;
      this.flow = { status: 'starting' };
      try {
        const res = await botApi.registration(
          this.platformConfig.type,
          this.buildPayload('start'),
        );
        if (generation !== this.generation) return;
        if (res.data.status !== 'ok') {
          throw new Error(res.data.message || this.tm('registrationAction.startFailed'));
        }
        this.flow = {
          ...res.data.data,
          status: res.data.data?.status || 'pending',
        };
        if (this.flow.registration_code && this.flow.status === 'pending') {
          this.schedulePoll(this.flow.interval || 5);
        }
      } catch (err) {
        if (generation !== this.generation) return;
        this.flow = {
          status: 'error',
          message: err.response?.data?.message || err.message || this.tm('registrationAction.startFailed'),
        };
        this.$emit('error', this.flow.message);
      } finally {
        if (generation === this.generation) this.loading = false;
      }
    },
    schedulePoll(intervalSeconds) {
      this.stopPolling();
      const seconds = Math.max(Number(intervalSeconds || 3), 1);
      this.pollTimer = setTimeout(() => {
        this.pollAction();
      }, seconds * 1000);
    },
    stopPolling() {
      if (this.pollTimer) {
        clearTimeout(this.pollTimer);
        this.pollTimer = null;
      }
    },
    submitCode(code) {
      if (this.flow.status !== 'verification_required') return;
      this.pendingVerifyCode = code;
      this.flow.message = '';
      this.flow.status = 'verifying';
      this.pollAction();
    },
    async pollAction() {
      if (!this.action || !this.flow.registration_code) {
        return;
      }
      const generation = this.generation;
      const pollPayload = {
        registration_code: this.flow.registration_code,
      };
      if (this.pendingVerifyCode) pollPayload.verify_code = this.pendingVerifyCode;
      if (this.flow.task_id) {
        pollPayload.task_id = this.flow.task_id;
      }
      if (this.flow.bind_key) {
        pollPayload.bind_key = this.flow.bind_key;
      }
      try {
        const res = await botApi.registration(
          this.platformConfig.type,
          this.buildPayload('poll', pollPayload),
        );
        if (generation !== this.generation) return;
        if (res.data.status !== 'ok') {
          throw new Error(res.data.message || this.tm('registrationAction.pollFailed'));
        }
        const data = res.data.data || {};
        if (this.platformConfig.type === 'weixin_oc' && data.status === 'retry') {
          this.retryWeixinPoll();
          return;
        }
        this.flow = {
          ...this.flow,
          message: '',
          ...data,
          status: data.status || 'error',
        };
        if (this.platformConfig.type === 'weixin_oc') {
          this.flow.codeRejected = data.status === 'verification_required' && Boolean(this.pendingVerifyCode);
          if (data.status !== 'pending' || data.qr_status === 'scaned') this.pendingVerifyCode = '';
        }
        if (this.flow.status === 'created') {
          this.applyRegistrationResult(data);
          this.stopPolling();
          this.$emit('created', data);
          this.$emit('success', this.tm(this.action.successKey || 'registrationAction.created'));
          return;
        }
        if (this.flow.status === 'pending' || this.flow.status === 'slow_down') {
          const nextInterval = this.flow.status === 'slow_down'
            ? Number(this.flow.interval || 5) + 5
            : Number(this.flow.interval || 5);
          this.flow.interval = nextInterval;
          this.schedulePoll(nextInterval);
          return;
        }
        this.stopPolling();
      } catch (err) {
        if (generation !== this.generation) return;
        const status = err.response?.status;
        // The dashboard interceptor may turn a 429 response into a string.
        const canRetry = typeof err === 'string' || (err.isAxiosError && !err.response)
          || status === 408 || status === 429 || status >= 500;
        if (this.platformConfig.type === 'weixin_oc' && canRetry) {
          this.retryWeixinPoll();
          return;
        }
        this.pendingVerifyCode = '';
        this.flow = {
          ...this.flow,
          status: 'error',
          message: err.response?.data?.message || err.message || this.tm('registrationAction.pollFailed'),
        };
        this.$emit('error', this.flow.message);
        this.stopPolling();
      }
    },
    retryWeixinPoll() {
      this.flow.message = this.tm('registrationAction.pollFailed');
      if (this.pendingVerifyCode) {
        this.pendingVerifyCode = '';
        this.flow.codeRejected = false;
        this.flow.status = 'verification_required';
        return;
      }
      this.flow.status = 'pending';
      this.schedulePoll(Math.max(this.flow.interval || 1, 5));
    },
    applyRegistrationResult(data) {
      if (!this.platformConfig || !data) {
        return;
      }
      if (data.app_id) {
        this.platformConfig.app_id = data.app_id;
      }
      if (data.app_secret) {
        this.platformConfig.app_secret = data.app_secret;
      }
      if (data.appid) {
        this.platformConfig.appid = data.appid;
      }
      if (data.secret) {
        this.platformConfig.secret = data.secret;
      }
      if (data.domain) {
        this.platformConfig.domain = data.domain;
      }
      if (data.weixin_oc_token) {
        this.platformConfig.weixin_oc_token = data.weixin_oc_token;
      }
      if (data.weixin_oc_account_id) {
        this.platformConfig.weixin_oc_account_id = data.weixin_oc_account_id;
      }
      if (data.weixin_oc_base_url) {
        this.platformConfig.weixin_oc_base_url = data.weixin_oc_base_url;
      }
      if (data.client_id) {
        this.platformConfig.client_id = data.client_id;
      }
      if (data.client_secret) {
        this.platformConfig.client_secret = data.client_secret;
      }
    },
    getStatusText(status) {
      const normalizedStatus = status || 'idle';
      if (this.action?.statusKeyPrefix) {
        const platformStatusKey = `${this.action.statusKeyPrefix}.${normalizedStatus}`;
        const platformStatusText = this.tm(platformStatusKey);
        if (platformStatusText && platformStatusText !== platformStatusKey) {
          return platformStatusText;
        }
      }
      return this.tm(`registrationAction.status.${normalizedStatus}`);
    },
    getStatusColor(status) {
      switch (status) {
        case 'created': return 'success';
        case 'error':
        case 'denied':
        case 'expired': return 'error';
        case 'starting':
        case 'pending':
        case 'slow_down': return 'warning';
        default: return 'grey';
      }
    },
    getStatusIcon(status) {
      switch (status) {
        case 'created': return 'mdi-check-circle';
        case 'error':
        case 'denied':
        case 'expired': return 'mdi-alert-circle';
        case 'starting': return 'mdi-loading';
        case 'pending':
        case 'slow_down': return 'mdi-timer-sand';
        default: return 'mdi-circle-outline';
      }
    },
  },
};
</script>

<style scoped>
.platform-registration-panel {
  width: 320px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
}

.registration-scan-title {
  width: 190px;
  margin-bottom: 4px;
  font-size: 14px;
  font-weight: 600;
  text-align: left;
  color: rgba(var(--v-theme-on-surface), 0.88);
}

.registration-scan-content {
  margin-left: 8px;
}

.registration-qr-stage {
  position: relative;
  width: 190px;
  min-height: 190px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.registration-qr-shell {
  width: 190px;
  min-height: 190px;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: filter 160ms ease, opacity 160ms ease;
}

.registration-qr-shell :deep(.qr-code-image) {
  width: 190px;
}

.registration-qr-shell-created {
  filter: blur(2px);
  opacity: 0.32;
}

.registration-qr-loading {
  width: 160px;
  height: 160px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.12);
  border-radius: 8px;
}

.registration-created-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
}

.registration-created-mark {
  width: 86px;
  height: 86px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: rgb(var(--v-theme-success));
}

.registration-action-status,
.registration-action-message {
  width: 190px;
  text-align: center;
  font-size: 13px;
  color: rgba(var(--v-theme-on-surface), 0.72);
  word-break: break-word;
}
</style>
