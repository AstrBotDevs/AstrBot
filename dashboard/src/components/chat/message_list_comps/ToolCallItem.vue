<template>
  <div class="tool-call-item">
    <button
      class="tool-call-line d-inline-flex align-center ga-2 pa-0 cursor-pointer"
      type="button"
      :aria-expanded="isExpanded"
      @click="toggleExpanded"
    >
      <slot name="label" :expanded="isExpanded" />
      <ProcessChevron :size="22" :expanded="isExpanded" />
    </button>
    <transition name="tool-call-fade">
      <div
        v-if="isExpanded"
        class="tool-call-inline-details"
        :class="{ 'is-dark': isDark }"
      >
        <slot name="details" />
      </div>
    </transition>
  </div>
</template>

<script setup>
import { ref } from "vue";
import ProcessChevron from "./ProcessChevron.vue";

const props = defineProps({
  isDark: {
    type: Boolean,
    default: false,
  },
});

const isExpanded = ref(false);

const toggleExpanded = () => {
  isExpanded.value = !isExpanded.value;
};
</script>

<style lang="scss" scoped>
.tool-call-line {
  border: 0;
  background: transparent;
  font: inherit;
  line-height: inherit;
  color: rgba(var(--v-theme-on-surface), 0.7);
  user-select: none;
  transition:
    color 0.2s ease,
    opacity 0.2s ease;
}

.tool-call-line:hover {
  color: rgba(var(--v-theme-on-surface), 0.88);
  opacity: 1;
}

.tool-call-inline-details {
  margin-top: var(--astrbot-space-1-5);
  padding: var(--astrbot-space-2) var(--astrbot-space-2-5);
  border-left: 2px solid var(--astrbot-color-border);
  border-radius: var(--astrbot-radius-sm);
  background-color: rgba(0, 0, 0, 0.02);
  font-size: inherit;
  line-height: inherit;
}

.tool-call-inline-details.is-dark {
  background-color: rgba(255, 255, 255, 0.04);
  border-left-color: rgba(255, 255, 255, 0.15);
}

.tool-call-item--compact .tool-call-inline-details {
  padding-left: var(--astrbot-space-6);
  padding-right: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
}

.tool-call-fade-enter-active,
.tool-call-fade-leave-active {
  transition: opacity 0.1s ease;
}

.tool-call-fade-enter-from,
.tool-call-fade-leave-to {
  opacity: 0;
}
</style>
