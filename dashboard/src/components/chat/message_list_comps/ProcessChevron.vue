<template>
  <ChevronRight
    :size="size"
    class="process-chevron flex-shrink-0"
    :class="{ 'is-expanded': expanded }"
    aria-hidden="true"
  />
</template>

<script setup lang="ts">
import { ChevronRight } from "@lucide/vue";

defineProps<{ size: number; expanded?: boolean }>();
</script>

<style lang="scss" scoped>
.process-chevron {
  color: inherit;
  transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1);

  &.is-expanded {
    transform: rotate(90deg);
  }

  @media (prefers-reduced-motion: reduce) {
    transition: none;
  }
}
</style>
