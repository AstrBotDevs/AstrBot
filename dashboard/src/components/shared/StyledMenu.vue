<template>
  <v-menu v-bind="$attrs" :close-on-content-click="closeOnContentClick">
    <template v-slot:activator="{ props: activatorProps }">
      <slot name="activator" :props="activatorProps"></slot>
    </template>

    <StyledMenuContent :no-border="noBorder" elevation="0">
      <slot />
    </StyledMenuContent>
  </v-menu>
</template>

<script setup lang="ts">
import StyledMenuContent from "./StyledMenuContent.vue";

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
