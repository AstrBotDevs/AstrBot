<script setup lang="ts">
import { ref } from 'vue';
import { useAuthStore } from '@/stores/auth';
import { useModuleI18n } from '@/i18n/composables';
import AuthStageAccount from './stages/AuthStageAccount.vue';
import AuthStageTotp from './stages/AuthStageTotp.vue';
import AuthStageRecovery from './stages/AuthStageRecovery.vue';

const { tm: t } = useModuleI18n('features/auth');
const authStore = useAuthStore();

const username = ref('');
const password = ref('');
const totpCode = ref('');
const trustTotpDevice = ref(false);
const recoveryCode = ref('');
const loading = ref(false);
const apiError = ref('');
const stage = ref<'account' | 'totp' | 'recovery'>('account');

function resetTotpStage() {
  totpCode.value = '';
  trustTotpDevice.value = false;
}

function goToAccountStage() {
  stage.value = 'account';
  apiError.value = '';
  resetTotpStage();
}

function goToTotpStage() {
  stage.value = 'totp';
  apiError.value = '';
}

function goToRecoveryStage() {
  stage.value = 'recovery';
  apiError.value = '';
  recoveryCode.value = '';
}

async function submitAccountStage() {
  if (!username.value || !password.value) {
    return;
  }
  loading.value = true;
  apiError.value = '';
  try {
    const res = await authStore.login(username.value, password.value);
    if (res === 'totp_required') {
      goToTotpStage();
    } else if (res === 'upgrade_recovery_required') {
      return;
    }
  } catch (err) {
    apiError.value = String(err || '') || 'Login failed';
  } finally {
    loading.value = false;
  }
}

async function submitTotpStage() {
  if (!totpCode.value) {
    return;
  }
  loading.value = true;
  apiError.value = '';
  try {
    await authStore.login(
      username.value,
      password.value,
      totpCode.value,
      trustTotpDevice.value,
    );
  } catch (err) {
    apiError.value = String(err || '') || 'Verification failed';
  } finally {
    loading.value = false;
  }
}

defineExpose({ stage });

async function submitRecoveryStage() {
  if (!recoveryCode.value) {
    return;
  }
  loading.value = true;
  apiError.value = '';
  try {
    await authStore.login(username.value, password.value, recoveryCode.value);
  } catch (err) {
    apiError.value = String(err || '') || 'Recovery login failed';
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="mt-4 auth-form">
    <AuthStageAccount
      v-if="stage === 'account'"
      :username="username"
      :password="password"
      :loading="loading"
      @update:username="(value) => (username = value)"
      @update:password="(value) => (password = value)"
      @submit="submitAccountStage"
    />

    <AuthStageTotp
      v-else-if="stage === 'totp'"
      :username="username"
      :code="totpCode"
      :trust-device="trustTotpDevice"
      :loading="loading"
      @update:code="(value) => (totpCode = value)"
      @update:trust-device="(value) => (trustTotpDevice = value)"
      @submit="submitTotpStage"
      @back="goToAccountStage"
      @use-recovery="goToRecoveryStage"
    />

    <AuthStageRecovery
      v-else
      :code="recoveryCode"
      :loading="loading"
      @update:code="(value) => (recoveryCode = value)"
      @submit="submitRecoveryStage"
      @back="goToTotpStage"
    />

    <div v-if="apiError" class="mt-4 error-container">
      <v-alert color="error" variant="tonal" icon="mdi-alert-circle" border="start">
        {{ apiError }}
      </v-alert>
    </div>
  </div>
</template>

<style lang="scss" scoped>
@use "./authForm";

.auth-form :deep(.v-text-field .v-field--active input) {
  font-weight: var(--astrbot-weight-medium);
}
</style>
