<script setup lang="ts">
import LoadingState from '@/components/shared/LoadingState.vue'

defineProps<{
  src: string
  monochrome?: boolean
}>()
</script>

<template>
  <v-img v-if="src" :src="src" :class="{ 'provider-icon--monochrome': monochrome }" alt="">
    <template #placeholder>
      <LoadingState variant="inline" class="w-100 h-100" />
    </template>
    <template #error>
      <v-icon size="16" class="w-100 h-100">mdi-creation</v-icon>
    </template>
  </v-img>
  <v-icon v-else size="16">mdi-creation</v-icon>
</template>

<style lang="scss" scoped>
.v-theme--PurpleThemeDark .provider-icon--monochrome :deep(.v-img__img) {
  filter: brightness(0) invert(1);
}
</style>
