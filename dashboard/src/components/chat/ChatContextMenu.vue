<template>
  <v-menu
    :model-value="modelValue"
    :target="position"
    location="bottom start"
    @update:model-value="emit('update:modelValue', $event)"
    @after-enter="focusFirstItem"
    @after-leave="restoreFocus"
  >
    <v-list ref="list" density="compact" class="chat-context-menu">
      <v-list-item
        v-for="item in items"
        :key="item.key"
        :title="item.title"
        :class="{ 'text-error': item.danger }"
        @click="emit('select', item.key)"
      >
        <template #prepend>
          <component :is="item.icon" :size="16" class="chat-context-icon" />
        </template>
      </v-list-item>
    </v-list>
  </v-menu>
</template>

<script setup lang="ts">
import { ref, watch, type Component, type ComponentPublicInstance } from "vue";

export interface ChatContextMenuItem {
  key: string;
  title: string;
  icon: Component;
  danger?: boolean;
}

// Menu opened at the pointer by a right-click in the chat sidebar, or at a
// focused row by the context menu key.
const props = defineProps<{
  modelValue: boolean;
  // Viewport coordinates of the right-click.
  position: [number, number];
  items: ChatContextMenuItem[];
}>();

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
  select: [key: string];
}>();

const list = ref<ComponentPublicInstance | null>(null);
let returnFocus: HTMLElement | null = null;

// Focus moves into the menu so the arrow keys pick an item, and goes back to
// the row when the menu closes without anything else taking it.
watch(
  () => props.modelValue,
  (open) => {
    if (open) returnFocus = document.activeElement as HTMLElement | null;
  },
);

function focusFirstItem() {
  (list.value?.$el as HTMLElement | undefined)
    ?.querySelector<HTMLElement>(".v-list-item")
    ?.focus();
}

function restoreFocus() {
  const active = document.activeElement;
  const menu = list.value?.$el as HTMLElement | undefined;
  if (!active || active === document.body || menu?.contains(active)) {
    returnFocus?.focus();
  }
  returnFocus = null;
}
</script>

<style scoped>
.chat-context-menu {
  min-width: 168px;
}

.chat-context-icon {
  margin-right: 10px;
}
</style>
