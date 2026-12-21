<template>
  <div class="reasoning-block" :class="{ 'reasoning-block--dark': isDark }">
    <button
      class="reasoning-header process-toggle d-flex align-center ga-2"
      :aria-expanded="isExpanded"
      type="button"
      @click="
        isExpanded = !isExpanded;
        visited = true;
      "
    >
      <span class="reasoning-title text-truncate">
        <ThinkingIndicator v-if="isStreaming && !hasNonReasoningContent">
          {{ reasoningTitle }}
        </ThinkingIndicator>
        <template v-else>{{ reasoningTitle }}</template>
      </span>
      <ProcessChevron
        :size="20"
        :expanded="isExpanded"
        :stroke-width="1.75"
        class="align-self-center"
      />
    </button>

    <div
      class="process-collapse"
      :class="{ 'is-expanded': isExpanded }"
      :aria-hidden="!isExpanded"
      :inert="isExpanded ? undefined : ''"
    >
      <div class="process-collapse-inner">
        <div v-if="visited" class="reasoning-content">
          <ReasoningTimeline
            :parts="renderParts"
            :reasoning="reasoning"
            :is-dark="isDark"
            :is-streaming="isStreaming"
          />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import ProcessChevron from "./ProcessChevron.vue";
import {
  reasoningActivityCounts,
  reasoningActivityTitle,
  type MessagePart,
} from "@/composables/useMessages";
import { useModuleI18n } from "@/i18n/composables";
import ThinkingIndicator from "@/components/chat/ThinkingIndicator.vue";
import ReasoningTimeline from "@/components/chat/message_list_comps/ReasoningTimeline.vue";

const props = defineProps<{
  parts?: MessagePart[];
  reasoning?: string;
  isDark?: boolean;
  initialExpanded?: boolean;
  isStreaming?: boolean;
  hasNonReasoningContent?: boolean;
}>();

const { tm } = useModuleI18n("features/chat");
const isExpanded = ref(Boolean(props.initialExpanded));
const visited = ref(isExpanded.value);

watch(
  () => Boolean(props.isStreaming && !props.hasNonReasoningContent),
  (active, wasActive) => {
    if (active) {
      isExpanded.value = true;
      visited.value = true;
    } else if (wasActive) {
      isExpanded.value = false;
    }
  },
  { immediate: true },
);

const renderParts = computed<MessagePart[]>(() => {
  if (props.parts?.length) return props.parts;
  if (props.reasoning) {
    return [{ type: "think", think: props.reasoning }];
  }
  return [];
});

const activityCounts = computed(() =>
  reasoningActivityCounts(renderParts.value, props.reasoning || ""),
);

const reasoningTitle = computed(() =>
  reasoningActivityTitle(activityCounts.value, tm),
);
</script>

<style lang="scss" scoped>
@use "./processCollapse";

.reasoning-block {
  margin: var(--astrbot-space-1-5) 0;
  max-width: 100%;
  color: rgba(var(--v-theme-on-surface), 0.7);
  font-size: inherit;
  line-height: inherit;
}

.reasoning-header {
  width: fit-content;
  color: inherit;
  user-select: none;
  font-size: 1rem;
  line-height: 1.7;
}

@media (min-width: 761px) {
  .reasoning-header {
    font-size: 0.9375rem;
    line-height: 1.75;
  }
}

.reasoning-title {
  min-width: 0;
}

.reasoning-content {
  margin-top: var(--astrbot-space-1-5);
  padding: 0;
  color: rgba(var(--v-theme-on-surface), 0.72);
  font-style: normal;
}
</style>
