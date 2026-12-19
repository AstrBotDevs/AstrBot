<template>
  <div v-if="processBlocks.length" class="message-work">
    <button
      type="button"
      class="process-toggle"
      :class="{ 'is-open': detailsOpen }"
      :aria-expanded="detailsOpen"
      @click="toggleDetails"
    >
      <ThinkingIndicator v-if="isStreaming">{{ title }}</ThinkingIndicator>
      <span v-else>{{ title }}</span>
      <ChevronRight
        :size="18"
        :stroke-width="1.75"
        class="process-chevron"
        :class="{ 'is-expanded': detailsOpen }"
        aria-hidden="true"
      />
    </button>
    <div
      v-if="layout === 'inline'"
      class="process-collapse"
      :class="{ 'is-expanded': expanded }"
      :aria-hidden="!expanded"
      :inert="expanded ? undefined : ''"
    >
      <div class="process-collapse-inner">
        <div v-if="visited" class="message-work-content">
          <slot :blocks="processBlocks" :offset="0" :details-layout="layout" />
        </div>
      </div>
    </div>
    <Teleport
      v-if="layout === 'sidebar' && isDetailsOpen && detailsTarget"
      :to="detailsTarget"
    >
      <div class="work-details-panel-content">
        <header class="work-details-panel-header">
          <span class="work-details-panel-title">{{ title }}</span>
          <button
            type="button"
            class="work-details-panel-close"
            :aria-label="t('core.common.close')"
            @click="emit('closeDetails')"
          >
            <X :size="18" :stroke-width="1.75" aria-hidden="true" />
          </button>
        </header>
        <div class="work-details-panel-body">
          <div class="message-work-content">
            <slot
              :blocks="processBlocks"
              :offset="0"
              :details-layout="layout"
            />
          </div>
        </div>
      </div>
    </Teleport>
  </div>
  <slot
    :blocks="finalBlocks"
    :offset="processBlocks.length"
    :details-layout="layout"
  />
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { ChevronRight, X } from "@lucide/vue";
import ThinkingIndicator from "@/components/chat/ThinkingIndicator.vue";
import type { MessageDisplayBlock } from "@/composables/useMessages";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import "@/components/chat/message_list_comps/processCollapse.css";

const props = defineProps<{
  blocks: MessageDisplayBlock[];
  isUser: boolean;
  isStreaming: boolean;
  layout?: "inline" | "sidebar";
  isDetailsOpen?: boolean;
  detailsTarget?: string;
  stats?: Record<string, unknown>;
  createdAt?: string;
}>();
const emit = defineEmits<{
  toggleDetails: [event: MouseEvent];
  selectDetails: [];
  closeDetails: [];
}>();
const { t } = useI18n();
const { tm } = useModuleI18n("features/chat");
const expanded = ref(false);
const visited = ref(false);
const streamDetailsOpened = ref(false);
const now = ref(Date.now());
const liveStart = ref<number | null>(null);
const liveEnd = ref<number | null>(null);
let timer: ReturnType<typeof setInterval> | undefined;

const workBlocks = computed(() => {
  if (props.isUser) return { process: [], response: props.blocks };
  const boundary =
    props.blocks.length -
    (props.blocks[props.blocks.length - 1]?.kind === "content" ? 1 : 0);
  const process: MessageDisplayBlock[] = [];
  const response: MessageDisplayBlock = { kind: "content", parts: [] };
  for (const [index, block] of props.blocks.entries()) {
    if (index >= boundary) {
      response.parts.push(...block.parts);
      continue;
    }
    // Keep interactive views and images visible across tool calls.
    const parts = block.parts.filter((part) => {
      if (part.type !== "view" && part.type !== "image") return true;
      response.parts.push(part);
      return false;
    });
    if (!parts.length) continue;
    const previous = process[process.length - 1];
    if (previous?.kind === block.kind) previous.parts.push(...parts);
    else process.push({ kind: block.kind, parts });
  }
  return { process, response: response.parts.length ? [response] : [] };
});
const processBlocks = computed(() => workBlocks.value.process);
const finalBlocks = computed(() => workBlocks.value.response);
const layout = computed(() => props.layout ?? "inline");
const detailsOpen = computed(() =>
  layout.value === "sidebar" ? props.isDetailsOpen === true : expanded.value,
);

function toggleDetails(event: MouseEvent) {
  visited.value = true;
  if (layout.value === "sidebar") emit("toggleDetails", event);
  else expanded.value = !expanded.value;
}

watch(
  () => props.isStreaming,
  (streaming) => {
    clearInterval(timer);
    if (streaming) {
      visited.value = true;
      streamDetailsOpened.value = false;
      if (layout.value === "sidebar" && processBlocks.value.length) {
        streamDetailsOpened.value = true;
        emit("selectDetails");
      } else expanded.value = true;
      now.value = Date.now();
      const created = Date.parse(props.createdAt || "");
      liveStart.value = Number.isFinite(created) ? created : now.value;
      liveEnd.value = null;
      timer = setInterval(() => {
        now.value = Date.now();
      }, 1000);
    } else if (liveStart.value !== null) {
      streamDetailsOpened.value = false;
      expanded.value = false;
      liveEnd.value = Date.now();
    }
  },
  { immediate: true },
);
watch(
  () => layout.value,
  (value) => {
    if (value !== "sidebar") {
      streamDetailsOpened.value = false;
      if (props.isStreaming) {
        expanded.value = true;
        visited.value = true;
      }
    } else if (
      props.isStreaming &&
      processBlocks.value.length &&
      !streamDetailsOpened.value
    ) {
      streamDetailsOpened.value = true;
      emit("selectDetails");
    }
  },
);
watch(
  () => processBlocks.value.length,
  (count) => {
    if (!count && props.isDetailsOpen) emit("closeDetails");
    if (
      count &&
      layout.value === "sidebar" &&
      props.isStreaming &&
      !streamDetailsOpened.value
    ) {
      streamDetailsOpened.value = true;
      emit("selectDetails");
    }
  },
);
onBeforeUnmount(() => clearInterval(timer));

const title = computed(() => {
  const stats = props.isStreaming ? undefined : props.stats;
  let duration: number | null = null;
  for (const key of ["duration", "total_duration"]) {
    const value = stats?.[key];
    if (value != null && Number.isFinite(Number(value)) && Number(value) >= 0) {
      duration = Number(value);
      break;
    }
  }
  if (
    duration === null &&
    stats?.start_time != null &&
    stats?.end_time != null
  ) {
    const elapsed = Number(stats.end_time) - Number(stats.start_time);
    if (Number.isFinite(elapsed) && elapsed >= 0) duration = elapsed;
  }
  if (duration === null && liveStart.value !== null) {
    duration = ((liveEnd.value ?? now.value) - liveStart.value) / 1000;
  }
  // Older history may have no timing metadata; do not invent a duration for it.
  if (duration === null) return tm("reasoning.workCompleted");
  const total = Math.max(0, Math.floor(duration));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const time =
    hours > 0
      ? tm("reasoning.durationHours", { hours, minutes, seconds })
      : minutes > 0
      ? tm("reasoning.durationMinutes", { minutes, seconds })
      : tm("reasoning.durationSeconds", { seconds });
  return tm(props.isStreaming ? "reasoning.working" : "reasoning.worked", {
    duration: time,
  });
});
</script>

<style scoped>
.message-work {
  margin: 6px 0 12px;
}
.process-toggle.is-open {
  color: rgb(var(--v-theme-primary));
}
.message-work-content {
  padding: 0 0 4px;
  margin-top: 2px;
}
.message-work-content > :deep(*) + :deep(*) {
  margin-top: 12px;
}
.work-details-panel-content {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  max-height: 100%;
  overflow: hidden;
}
.work-details-panel-header {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.1);
}
.work-details-panel-title {
  min-width: 0;
  font-size: 0.9rem;
  font-weight: 650;
}
.work-details-panel-close {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 8px;
  color: inherit;
}
.work-details-panel-close:hover {
  background: rgba(var(--v-theme-on-surface), 0.07);
}
.work-details-panel-body {
  flex: 1 1 auto;
  min-height: 0;
  padding: 12px 14px;
  overscroll-behavior: contain;
  overflow: auto;
}
</style>
