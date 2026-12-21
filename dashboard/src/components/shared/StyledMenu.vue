<template>
  <v-menu v-bind="$attrs" :close-on-content-click="closeOnContentClick">
    <template v-slot:activator="{ props: activatorProps }">
      <slot name="activator" :props="activatorProps"></slot>
    </template>
    
    <v-card
      class="styled-menu-card"
      :class="{ 'styled-menu-card-borderless': noBorder }"
      elevation="0"
      rounded="lg"
    >
      <v-list density="compact" class="styled-menu-list pa-1">
        <slot></slot>
      </v-list>
    </v-card>
  </v-menu>
</template>

<script setup lang="ts">
defineOptions({
  inheritAttrs: false
})

withDefaults(defineProps<{
  closeOnContentClick?: boolean
  noBorder?: boolean
}>(), {
  closeOnContentClick: true,
  noBorder: false
})
</script>

<style>
.styled-menu-card {
  --astrbot-menu-shadow: var(--astrbot-menu-shadow-compact);
  min-width: 100px;
  width: fit-content;
  border: 1px solid var(--astrbot-color-divider) !important;
  background: rgba(var(--v-theme-surface), 0.98) !important;
  backdrop-filter: blur(10px);
  box-shadow: var(--astrbot-menu-shadow) !important;
}

.v-overlay.v-menu .v-overlay__content > .styled-menu-card:not(.styled-menu-card-borderless) {
  border: 1px solid var(--astrbot-color-divider) !important;
  box-shadow: var(--astrbot-menu-shadow) !important;
}

.styled-menu-card-borderless {
  border: 0 !important;
}

.styled-menu-list {
  background: transparent !important;
}

.styled-menu-list .styled-menu-item {
  /* Avoid stacking Vuetify state overlays on the explicit backgrounds. */
  --v-hover-opacity: 0;
  --v-activated-opacity: 0;
  color: var(--astrbot-color-on-surface);
  margin: var(--astrbot-space-0-5) 0;
  transition: all 0.2s ease;
  border-radius: var(--astrbot-radius-sm);
}

.styled-menu-item .v-list-item-title {
  font-size: var(--astrbot-font-size-body);
  line-height: 20px;
}

.styled-menu-item .v-list-item__prepend > .v-icon {
  font-size: 18px;
  width: 18px;
  height: 18px;
  opacity: 1;
}

.styled-menu-item .v-list-item__prepend > .v-icon ~ .v-list-item__spacer {
  width: 14px;
}

.styled-menu-item:hover,
.styled-menu-item[aria-haspopup="menu"][aria-expanded="true"] {
  background: rgba(var(--v-theme-on-surface), 0.05) !important;
}

.styled-menu-item-active,
.styled-menu-item.v-list-item--active {
  background: var(--astrbot-color-hover) !important;
  font-weight: var(--astrbot-weight-medium);
}

.styled-menu-item-active:hover,
.styled-menu-item.v-list-item--active:hover {
  background: rgba(var(--v-theme-on-surface), 0.09) !important;
}

/* 深色模式下的下拉框样式 - 需要全局样式才能检测主题 */
.v-theme--PurpleThemeDark .styled-menu-card {
  background: rgba(var(--v-theme-surface), 0.98) !important;
  border: 1px solid var(--astrbot-color-divider) !important;
}

.v-theme--PurpleThemeDark .styled-menu-card-borderless {
  border: 0 !important;
}
</style>
