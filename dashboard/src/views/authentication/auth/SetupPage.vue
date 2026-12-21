<script setup lang="ts">
import AuthSetup from '../authForms/AuthSetup.vue';
import AuthAppearanceControls from './AuthAppearanceControls.vue';
import { onBeforeUnmount, onMounted, ref } from 'vue';
import { useAuthStore } from '@/stores/auth';
import { useRouter } from 'vue-router';
import { useModuleI18n } from '@/i18n/composables';
import { authApi } from '@/api/v1';
import { getPluginInstallReturnUrl } from '@/utils/pluginInstallLink.mjs';

const router = useRouter();
const ready = ref(false);
const authStore = useAuthStore();
const { tm: t } = useModuleI18n('features/auth');
let active = true;

onBeforeUnmount(() => {
  active = false;
});

onMounted(async () => {
  const hasToken = authStore.has_token();
  const redirect = getPluginInstallReturnUrl(router, router.currentRoute.value.query.redirect);

  try {
    const setupStatus = await authApi.setupStatus();
    if (!active) return;
    if (setupStatus.data.status !== 'ok') throw new Error('Unable to check setup status');
    const setupRequired = !!setupStatus.data?.data?.setup_required;
    const canSkipDefaultPassword = !!setupStatus.data?.data?.skip_default_password_auth;
    if (!setupRequired || (!hasToken && !canSkipDefaultPassword)) {
      router.replace({ path: '/auth/login', query: { redirect } });
    } else {
      ready.value = true;
    }
  } catch {
    if (active) router.replace({ path: '/auth/login', query: { redirect } });
  }
});
</script>

<template>
  <div class="setup-page-container">
    <v-progress-circular v-if="!ready" indeterminate color="primary" />
    <v-card v-else class="setup-card" elevation="1">
      <v-card-title>
        <div class="setup-header">
          <div class="setup-brand">
            <img width="80" src="/favicon.svg" alt="AstrBot Logo">
          </div>
          <AuthAppearanceControls class="flex-shrink-0" />
        </div>
        <h1 class="setup-title">{{ t('setup.title') }}</h1>
        <div class="setup-subtitle">{{ t('setup.subtitle') }}</div>
      </v-card-title>
      <v-card-text>
        <AuthSetup />
      </v-card-text>
    </v-card>
  </div>
</template>

<style lang="scss" scoped>
.setup-page-container {
  background-color: rgb(var(--v-theme-containerBg));
  position: relative;
  width: 100%;
  min-height: 100dvh;
  padding: var(--astrbot-space-6) var(--astrbot-space-4);
  display: flex;
  justify-content: center;
  align-items: center;
}

.setup-card {
  width: 420px;
  max-width: 100%;
  padding: var(--astrbot-space-2);
}

.setup-card .v-card-title {
  white-space: normal;
}

.setup-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--astrbot-space-4);
  width: 100%;
}

.setup-brand {
  display: flex;
  align-items: center;
  min-width: 0;
}

.setup-brand img {
  flex: 0 0 auto;
}

.setup-title {
  margin-top: var(--astrbot-space-2);
  color: rgba(var(--v-theme-on-surface), 0.92);
  font-size: 26px;
  font-weight: var(--astrbot-weight-semibold);
  line-height: 1.2;
}

.setup-subtitle {
  margin-top: var(--astrbot-space-1-5);
  color: var(--astrbot-color-muted);
  font-size: var(--astrbot-font-size-body);
  line-height: 1.35;
}
</style>
