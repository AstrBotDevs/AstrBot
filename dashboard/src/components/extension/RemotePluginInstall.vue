<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { pluginApi } from "@/api/v1";
import type {
  PluginPermissionReview,
  RemotePluginRegistration,
  RemotePluginRequest,
} from "@/api/generated/openapi-v1";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { copyToClipboard } from "@/utils/clipboard";
import { resolveErrorMessage } from "@/utils/errorUtils";

const props = defineProps<{ submitting: boolean }>();
const emit = defineEmits<{
  "update:submitting": [value: boolean];
  review: [value: PluginPermissionReview];
}>();
const { tm } = useModuleI18n("features/extension");
const { t } = useI18n();
const mode = ref<RemotePluginRequest["mode"]>("forward");
const url = ref("");
const token = ref("");
const showToken = ref(false);
const copied = ref<boolean | null>(null);
const error = ref("");
const pending = ref<RemotePluginRegistration>();
let timer: ReturnType<typeof setTimeout> | undefined;
let disposed = false;

const validUrl = computed(() => {
  try {
    const endpoint = new URL(url.value);
    return (
      /^wss?:\/\/[^/\s]/i.test(url.value) &&
      !/[\s#\\]/.test(url.value) &&
      !endpoint.username &&
      !endpoint.password
    );
  } catch {
    return false;
  }
});
const canConnect = computed(
  () => mode.value === "reverse" || validUrl.value,
);
defineExpose({ canConnect, mode, pending });

watch(mode, () => {
  showToken.value = false;
  error.value = "";
});

function discard() {
  clearTimeout(timer);
  if (!pending.value) return;
  // The Host also revokes the ticket if the browser goes offline.
  void pluginApi.decideRemote(pending.value.ticket, false).catch(() => {});
  pending.value = undefined;
}

onBeforeUnmount(() => {
  disposed = true;
  discard();
});

async function checkStatus() {
  if (!pending.value) return;
  try {
    const { data } = await pluginApi.remoteStatus(pending.value.ticket);
    if (disposed) return;
    if (data.status !== "ok") {
      throw new Error(data.message || tm("dialogs.remote.failed"));
    }
    const review = data.data?.permission_review;
    if (review) {
      // The review now owns the ticket, including cancellation on dialog close.
      pending.value = undefined;
      emit("review", review);
    } else {
      timer = setTimeout(checkStatus, 1200);
    }
  } catch (err) {
    error.value = resolveErrorMessage(err, tm("dialogs.remote.failed"));
    discard();
  }
}

async function connect() {
  if (!canConnect.value || pending.value || props.submitting) return;
  emit("update:submitting", true);
  copied.value = null;
  showToken.value = false;
  error.value = "";
  try {
    const { data } = await pluginApi.beginRemote(
      mode.value === "reverse"
        ? { mode: "reverse" }
        : { mode: "forward", url: url.value, token: token.value },
    );
    if (data.status !== "ok" || !data.data?.ticket) {
      throw new Error(data.message || tm("dialogs.remote.failed"));
    }
    pending.value = data.data;
    if (disposed) discard();
    else void checkStatus();
  } catch (err) {
    error.value = resolveErrorMessage(err, tm("dialogs.remote.failed"));
  } finally {
    emit("update:submitting", false);
  }
}

async function copyToken(event: MouseEvent) {
  if (!pending.value?.token) return;
  copied.value = await copyToClipboard(pending.value.token, {
    container: (event.currentTarget as HTMLElement).closest<HTMLElement>(
      ".v-overlay__content",
    ),
  });
}
</script>

<template>
  <form id="connect-remote-plugin" class="remote-plugin" @submit.prevent="connect">
    <template v-if="!pending">
      <v-radio-group
        v-model="mode"
        inline
        hide-details
        color="primary"
        :disabled="submitting"
      >
        <v-radio value="forward" :label="tm('dialogs.remote.forward')" />
        <v-radio value="reverse" :label="tm('dialogs.remote.reverse')" />
      </v-radio-group>
      <template v-if="mode === 'forward'">
        <p class="mt-2 mb-5">{{ tm("dialogs.remote.forwardHint") }}</p>
        <v-text-field
          v-model.trim="url"
          label="WebSocket URL"
          placeholder="wss://example.com/plugin"
          prepend-inner-icon="mdi-link-variant"
          variant="outlined"
          density="comfortable"
          autocomplete="off"
          autocapitalize="none"
          :spellcheck="false"
          :readonly="submitting"
          :error-messages="url && !validUrl ? tm('dialogs.remote.invalidUrl') : ''"
        />
        <v-text-field
          v-model="token"
          :label="tm('dialogs.remote.token')"
          :type="showToken ? 'text' : 'password'"
          prepend-inner-icon="mdi-key-outline"
          :append-inner-icon="showToken ? 'mdi-eye-off' : 'mdi-eye'"
          variant="outlined"
          density="comfortable"
          autocomplete="off"
          :readonly="submitting"
          hide-details
          @click:append-inner="showToken = !showToken"
        />
      </template>
      <p v-else class="mt-2">{{ tm("dialogs.remote.reverseHint") }}</p>
      <v-alert v-if="error" type="error" variant="tonal" density="compact" class="mt-4">
        {{ error }}
      </v-alert>
    </template>
    <template v-else>
      <p class="d-flex align-center ga-3 mb-4" role="status">
        <v-progress-circular color="primary" indeterminate size="18" width="2" />
        {{ tm(mode === "forward" ? "dialogs.remote.connecting" : "dialogs.remote.waiting") }}
      </p>
      <template v-if="pending.listen">
        <p>{{ tm("dialogs.remote.tokenHint") }}</p>
        <div class="token-row d-flex flex-wrap align-center ga-2 my-4">
          <v-text-field
            :model-value="pending.token"
            label="ASTRBOT_RUNNER_TOKEN"
            :type="showToken ? 'text' : 'password'"
            :append-inner-icon="showToken ? 'mdi-eye-off' : 'mdi-eye'"
            variant="outlined"
            density="comfortable"
            readonly
            hide-details
            autocomplete="off"
            @click:append-inner="showToken = !showToken"
          />
          <v-btn
            class="ms-auto"
            variant="tonal"
            color="primary"
            :prepend-icon="copied ? 'mdi-check' : 'mdi-content-copy'"
            @click="copyToken"
          >
            {{ t(copied ? "core.common.copied" : "core.common.copy") }}
          </v-btn>
        </div>
        <p v-if="copied === false" role="alert" class="text-error mb-2">
          {{ t("core.common.copyFailed") }}
        </p>
        <p>{{ tm("dialogs.remote.start", { listen: pending.listen }) }}</p>
        <code
          v-if="/^127\.0\.0\.1:\d+$/.test(pending.listen)"
          class="d-block pa-2 mt-2 rounded bg-surface-variant"
          >python -m astrbot_plugin.runtime --ws ws://{{ pending.listen }} --plugin-root .</code
        >
      </template>
    </template>
  </form>
</template>

<style scoped>
.remote-plugin {
  overflow-wrap: anywhere;
  font-size: 0.875rem;
  line-height: 1.5;
  padding: 4px;
}
.token-row .v-text-field {
  flex: 1 1 215px;
  min-width: 0;
}
</style>
