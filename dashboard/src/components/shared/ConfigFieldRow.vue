<template>
  <v-row :no-gutters="compact" align="center" :class="compact ? 'mb-2' : 'config-row'">
    <v-col
      :cols="compact || inline ? labelColumns : 12"
      :sm="labelColumns"
      :class="compact ? undefined : $slots.label ? 'config-input' : 'property-info'"
    >
      <slot name="label">
        <v-list-item density="compact" :class="{ 'pa-0': compact }">
          <v-list-item-title :class="compact ? 'text-caption font-weight-medium' : 'property-name'">
            <slot name="title" />
          </v-list-item-title>
          <v-list-item-subtitle v-if="$slots.hint" :class="compact ? 'text-caption text-medium-emphasis' : 'property-hint'">
            <slot name="hint" />
          </v-list-item-subtitle>
        </v-list-item>
      </slot>
    </v-col>
    <v-col :cols="compact || inline ? 12 - labelColumns : 12" :sm="12 - labelColumns" :class="compact ? 'pl-2' : 'config-input'">
      <slot />
    </v-col>
  </v-row>
</template>

<script setup>
defineProps({
  compact: { type: Boolean, default: false },
  inline: { type: Boolean, default: false },
  labelColumns: { type: Number, default: 6 }
})
</script>

<style lang="scss" scoped>
@use "@/styles/config-fields" as config;

@include config.field-row;

@media (max-width: 600px) {
  .config-row {
    padding: var(--astrbot-space-2) 0;
  }

  .property-info, .config-input {
    padding: var(--astrbot-space-1);
  }

  .property-info :deep(.v-list-item) {
    padding-inline: 0;
  }
}
</style>
