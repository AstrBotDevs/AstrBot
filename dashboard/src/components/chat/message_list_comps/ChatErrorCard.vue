<template>
  <div
    class="chat-error-card"
    :class="{ 'is-warning': configurationError }"
    role="status"
  >
    <component
      :is="configurationError ? TriangleAlert : CircleAlert"
      :size="19"
      class="error-icon"
      aria-hidden="true"
    />
    <div class="error-content">
      <div class="error-title">
        {{ tm(`executionError.${category}.title`) }}
      </div>
      <p class="error-description">
        {{ tm(`executionError.${category}.description`) }}
      </p>
      <v-btn
        v-if="configurationError"
        class="configure-button"
        size="small"
        variant="tonal"
        @click="emit('configureModels')"
      >
        {{ tm("executionError.configureModels") }}
      </v-btn>
      <details v-if="message" class="error-details">
        <summary>{{ tm("executionError.details") }}</summary>
        <pre>{{ message }}</pre>
      </details>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { CircleAlert, TriangleAlert } from "@lucide/vue";
import { useModuleI18n } from "@/i18n/composables";

const props = defineProps<{ code?: string; message?: string }>();
const emit = defineEmits<{ configureModels: [] }>();
const { tm } = useModuleI18n("features/chat");

const category = computed(() => {
  if (props.code === "noProvider") return "noModel";
  if (
    [
      "providerNotFound",
      "invalidProviderType",
      "invalidSessionProviderType",
      "blockedProvider",
    ].includes(props.code || "")
  ) {
    return "modelConfiguration";
  }
  if (props.code === "connection_error") return "connection";
  if (props.code === "ffmpegNotFound") return "ffmpegNotFound";
  return "generic";
});
const configurationError = computed(() =>
  ["noModel", "modelConfiguration"].includes(category.value),
);
</script>

<style lang="scss" scoped>
.chat-error-card {
  --error-accent: var(--v-theme-error);
  display: flex;
  gap: var(--astrbot-space-3);
  width: 100%;
  max-width: 520px;
  margin: var(--astrbot-space-2) 0;
  padding: var(--astrbot-space-4);
  border: 1px solid rgba(var(--error-accent), 0.18);
  border-radius: var(--astrbot-radius-lg);
  background: rgba(var(--error-accent), 0.045);
  color: var(--astrbot-color-on-surface);
}
.is-warning {
  --error-accent: var(--v-theme-warning);
}
.error-icon {
  flex-shrink: 0;
  margin-top: var(--astrbot-space-0-5);
  color: rgb(var(--error-accent));
}
.error-content {
  flex: 1;
  min-width: 0;
}
.error-title {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-semibold);
  line-height: 1.5;
}
.error-description {
  margin: var(--astrbot-space-1) 0 0;
  font-size: var(--astrbot-font-size-md);
  line-height: 1.6;
  color: rgba(var(--v-theme-on-surface), 0.7);
}
.configure-button {
  margin-top: var(--astrbot-space-3);
  text-transform: none;
}
.error-details {
  margin-top: var(--astrbot-space-3);
  font-size: var(--astrbot-font-size-sm);
  color: rgba(var(--v-theme-on-surface), 0.65);
}
.error-details summary {
  cursor: pointer;
  width: fit-content;
}
.error-details pre {
  margin: var(--astrbot-space-2) 0 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: monospace;
  font-size: var(--astrbot-font-size-sm);
  line-height: 1.6;
}
</style>
