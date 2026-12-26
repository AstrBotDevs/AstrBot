<script setup lang="ts">
import AstrBotLogo from "@/components/shared/AstrBotLogo.vue";
import { useI18n } from "@/i18n/composables";

const { t } = useI18n();
withDefaults(defineProps<{
  variant?: "block" | "overlay" | "inline";
  label?: string;
}>(), {
  variant: "block",
});
</script>

<template>
  <span
    class="loading-state align-center justify-center"
    :class="'loading-state--' + variant"
    role="status"
  >
    <span class="loading-state__badge" aria-hidden="true">
      <AstrBotLogo v-if="variant !== 'inline'" class="loading-state__logo" />
    </span>
    <span class="d-sr-only">{{ label || t("core.common.loading") }}</span>
  </span>
</template>

<style lang="scss" scoped>
.loading-state {
  display: flex;
  color: var(--astrbot-color-primary);

  /* Avoid flashing a mask when the data is already cached. */
  &--block,
  &--overlay {
    animation: loading-appear 120ms ease-out 150ms both;
  }

  &--block {
    width: 100%;
    min-height: 104px;
    padding-block: var(--astrbot-space-6);
  }

  &--overlay {
    position: absolute;
    inset: 0;
    z-index: 4;
    border-radius: inherit;
    background: rgba(var(--v-theme-surface), 0.64);
  }

  &__badge {
    position: relative;
    display: grid;
    place-items: center;
    width: 52px;
    aspect-ratio: 1;
    border-radius: var(--astrbot-radius-xl);
    background: var(--astrbot-color-surface);
    box-shadow: var(--astrbot-popover-shadow);
    animation: loading-float 2s ease-in-out infinite;

    &::before {
      content: "";
      position: absolute;
      inset: var(--astrbot-space-2);
      border: 2px solid rgba(var(--v-theme-primary), 0.14);
      border-top-color: currentColor;
      border-radius: 50%;
      animation: loading-spin 900ms linear infinite;
    }
  }

  &__logo {
    width: 22px;
    height: 22px;
  }

  &--inline {
    display: inline-flex;
    flex: none;
    vertical-align: middle;

    .loading-state__badge {
      width: 1em;
      background: none;
      box-shadow: none;
      animation: none;

      &::before {
        inset: 0;
      }
    }
  }
}

@keyframes loading-appear {
  from { opacity: 0; }
  to { opacity: 1; }
}

@keyframes loading-spin {
  to { transform: rotate(1turn); }
}

@keyframes loading-float {
  50% { transform: translateY(-3px); }
}

@media (prefers-reduced-motion: reduce) {
  .loading-state,
  .loading-state__badge,
  .loading-state__badge::before {
    animation: none;
  }
}
</style>
