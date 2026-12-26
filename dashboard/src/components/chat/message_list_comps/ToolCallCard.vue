<template>
  <div class="tool-call-card" :class="{ expanded: isExpanded }">
    <button class="tool-call-header d-inline-flex align-center ga-2 pa-0 text-left cursor-pointer" type="button" @click="toggleExpanded">
      <component
        :is="toolCallIcon"
        :size="16"
        class="tool-call-icon"
        aria-hidden="true"
      />
      <span class="tool-call-title text-truncate">
        {{ tm("actions.toolCallUsed", { name: displayToolName }) }}
      </span>
      <span class="tool-call-duration flex-shrink-0">{{ toolCallDuration }}</span>
      <!-- An interrupted call has no duration; it shows this instead. -->
      <span v-if="interrupted" class="tool-call-interrupted d-inline-flex align-center flex-shrink-0">
        <TriangleAlert :size="14" aria-hidden="true" />
        {{ tm("toolStatus.interrupted") }}
      </span>
      <ChevronRight
        :size="22"
        class="tool-call-expand-icon flex-shrink-0"
        :class="{ expanded: isExpanded }"
        aria-hidden="true"
      />
    </button>

    <div v-if="isExpanded" class="tool-call-details">
      <div v-if="toolCall.id" class="tool-call-detail-row d-flex flex-column">
        <span class="detail-label text-uppercase">ID:</span>
        <code class="detail-value pa-0 rounded-sm">
          {{ toolCall.id }}
        </code>
      </div>

      <div class="tool-call-detail-row d-flex flex-column">
        <span class="detail-label text-uppercase">Args:</span>
        <pre class="detail-value detail-json ma-0 pa-0 rounded-sm text-pre-wrap">{{
          JSON.stringify(toolCall.args, null, 2)
        }}</pre>
      </div>

      <div v-if="toolCall.result" class="tool-call-detail-row d-flex flex-column">
        <span class="detail-label text-uppercase">Result:</span>
        <pre class="detail-value detail-json detail-result ma-0 pa-0 rounded-sm text-pre-wrap">{{
          formattedResult
        }}</pre>
      </div>
      <div v-if="interrupted" class="tool-call-interrupted-detail">
        {{ tm("toolStatus.interruptedDetail") }}
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from "vue";
import {
  ChevronRight,
  CodeXml,
  Globe,
  Terminal,
  TriangleAlert,
  Wrench,
} from "@lucide/vue";
import { useModuleI18n } from "@/i18n/composables";

const props = defineProps({
  toolCall: {
    type: Object,
    required: true,
  },
  isDark: {
    type: Boolean,
    default: false,
  },
  initialExpanded: {
    type: Boolean,
    default: false,
  },
});

const { tm } = useModuleI18n("features/chat");
const isExpanded = ref(props.initialExpanded);
const currentTime = ref(Date.now() / 1000);
let timer = null;

// The turn ended before this call returned (see useMessages / chat_service).
const interrupted = computed(
  () => !props.toolCall.finished_ts && props.toolCall.phase === "unknown",
);

const elapsedTime = computed(() => {
  if (props.toolCall.finished_ts || interrupted.value) return "";
  const startTime = Number(props.toolCall.ts);
  if (!Number.isFinite(startTime) || startTime <= 0) return "";
  return formatDuration(currentTime.value - startTime);
});

const displayToolName = computed(() => props.toolCall.name || "tool");

const toolCallIcon = computed(() => {
  const name = String(props.toolCall.name || "");
  if (name === "astrbot_execute_ipython" || name === "astrbot_execute_python") {
    return CodeXml;
  }
  if (name.includes("web_search") || name.includes("tavily")) {
    return Globe;
  }
  if (name === "astrbot_execute_shell") {
    return Terminal;
  }
  return Wrench;
});

const toolCallDuration = computed(() => {
  const startTime = Number(props.toolCall.ts);
  if (!Number.isFinite(startTime) || startTime <= 0) return "";
  if (props.toolCall.finished_ts) {
    return formatDuration(Number(props.toolCall.finished_ts) - startTime);
  }
  return elapsedTime.value;
});

const formattedResult = computed(() => {
  if (!props.toolCall.result) return "";
  try {
    const parsed = JSON.parse(props.toolCall.result);
    return JSON.stringify(parsed, null, 2);
  } catch {
    return props.toolCall.result;
  }
});

const formatDuration = (seconds) => {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  if (seconds < 1) {
    return `${Math.round(seconds * 1000)}ms`;
  } else if (seconds < 60) {
    return `${seconds.toFixed(1)}s`;
  } else {
    const minutes = Math.floor(seconds / 60);
    const secs = Math.round(seconds % 60);
    return `${minutes}m ${secs}s`;
  }
};

const toggleExpanded = () => {
  isExpanded.value = !isExpanded.value;
};

const updateTime = () => {
  currentTime.value = Date.now() / 1000;
};

// Tick only while the call runs; it can finish or be interrupted after mount.
watch(
  () => !props.toolCall.finished_ts && !interrupted.value,
  (running) => {
    if (timer !== null) clearInterval(timer);
    timer = null;
    if (running) {
      updateTime();
      timer = setInterval(updateTime, 100);
    }
  },
  { immediate: true },
);

onUnmounted(() => {
  if (timer) {
    clearInterval(timer);
  }
});
</script>

<style lang="scss" scoped>
.tool-call-card {
  margin: var(--astrbot-space-1-5) 0;
  max-width: 100%;
  color: rgba(var(--v-theme-on-surface), 0.7);
  font-size: inherit;
  line-height: inherit;
}

.tool-call-card.expanded {
  width: 100%;
}

.tool-call-header {
  max-width: 100%;
  border: 0;
  background: transparent;
  color: inherit;
  user-select: none;
  font: inherit;
}

.tool-call-header:hover {
  color: rgba(var(--v-theme-on-surface), 0.88);
}

.tool-call-expand-icon {
  color: inherit;
  opacity: 1;
  transition: transform 0.2s ease;
}

.tool-call-expand-icon.expanded {
  transform: rotate(90deg);
}

.tool-call-icon {
  color: currentcolor;
  flex-shrink: 0;
}

.tool-call-title {
  min-width: 0;
}

.tool-call-interrupted {
  gap: 3px;
  font-size: var(--astrbot-font-size-sm);
  color: rgb(var(--v-theme-warning));
}

.tool-call-interrupted-detail {
  margin-bottom: var(--astrbot-space-2);
  font-size: var(--astrbot-font-size-sm);
  color: rgb(var(--v-theme-warning));
}

.tool-call-duration {
  color: rgba(var(--v-theme-on-surface), 0.48);
}

.tool-call-details {
  margin-top: var(--astrbot-space-2);
  padding-left: 26px;
  animation: fadeIn 0.2s ease-in-out;
}

.tool-call-detail-row {
  margin-bottom: var(--astrbot-space-2);
}

.tool-call-detail-row:last-child {
  margin-bottom: 0;
}

.detail-label {
  font-size: var(--astrbot-font-size-xs);
  font-weight: var(--astrbot-weight-semibold);
  color: rgba(var(--v-theme-on-surface), 0.55);
  margin-bottom: var(--astrbot-space-1);
}

.detail-value {
  font-size: var(--tool-detail-font-size, var(--astrbot-font-size-sm));
  color: rgba(var(--v-theme-on-surface), 0.8);
  background-color: transparent;
  word-break: break-all;
}

.detail-json {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  max-height: var(--tool-detail-max-height, 200px);
  overflow-y: var(--tool-detail-overflow, auto);
}

.detail-result {
  max-height: var(--tool-detail-max-height, 300px);
  background-color: transparent;
}

.tool-call-card--compact {
  margin: var(--astrbot-space-0-5) 0;

  .tool-call-details {
    padding-left: var(--astrbot-space-6);
  }

  .detail-label {
    font-size: 11.5px;
  }
}

@keyframes fadeIn {
  from {
    opacity: 0;
  }

  to {
    opacity: 1;
  }
}
</style>
