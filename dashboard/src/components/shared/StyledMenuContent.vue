<template>
  <v-card
    class="styled-menu-card"
    :class="{ 'styled-menu-card-borderless': noBorder }"
    rounded="lg"
  >
    <v-list density="compact" class="styled-menu-list pa-1">
      <slot />
    </v-list>
  </v-card>
</template>

<script setup lang="ts">
defineProps<{ noBorder?: boolean }>();
</script>

<style lang="scss" scoped>
.styled-menu-card {
  --astrbot-menu-shadow: var(--astrbot-menu-shadow-compact);
  min-width: 100px;
  width: fit-content;
  background: rgba(var(--v-theme-surface), 0.98) !important;
  backdrop-filter: blur(10px);
}

/* The shared overlay reset removes card borders, including nested submenus. */
.v-overlay.v-menu .v-overlay__content > .styled-menu-card:not(.styled-menu-card-borderless) {
  border: 1px solid var(--astrbot-color-divider) !important;
}

.styled-menu-list {
  background: transparent !important;

  /* Items can be supplied by slots or by a child component in the slot. */
  :deep(.styled-menu-item) {
    --v-hover-opacity: 0;
    --v-activated-opacity: 0;
    color: var(--astrbot-color-on-surface);
    margin: var(--astrbot-space-0-5) 0;
    transition: all 0.2s ease;
    border-radius: var(--astrbot-radius-sm);

    .v-list-item-title {
      font-size: var(--astrbot-font-size-body);
      line-height: 20px;
    }

    .v-list-item__prepend > .v-icon {
      font-size: var(--astrbot-font-size-xl);
      width: 18px;
      height: 18px;
      opacity: 1;

      ~ .v-list-item__spacer {
        width: 14px;
      }
    }

    &:hover,
    &[aria-haspopup="menu"][aria-expanded="true"] {
      background: rgba(var(--v-theme-on-surface), 0.05) !important;
    }

    &.styled-menu-item-active,
    &.v-list-item--active {
      background: var(--astrbot-color-hover) !important;
      font-weight: var(--astrbot-weight-medium);

      &:hover {
        background: rgba(var(--v-theme-on-surface), 0.09) !important;
      }
    }
  }
}
</style>
