<template>
  <button
    v-if="inWorkbench"
    type="button"
    class="workbench-link d-inline-flex align-center ga-2"
    @click="workbench?.open(part, action)"
  >
    <PanelsTopLeft :size="17" :stroke-width="1.6" />
    <span class="workbench-link-copy">
      <strong>{{ title }}</strong>
      <span>{{ tm("workbench.openView") }}</span>
    </span>
    <ArrowUpRight :size="14" :stroke-width="1.6" />
  </button>
  <PluginViewCard v-else :part="part" :is-dark="isDark" />
</template>

<script setup lang="ts">
import { computed, inject, onMounted } from "vue";
import { ArrowUpRight, PanelsTopLeft } from "@lucide/vue";
import type { MessagePart } from "@/composables/useMessages";
import { viewActionKey, workbenchKey } from "@/utils/chatViews";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { resolvePluginViewText } from "@/utils/pluginI18n";
import PluginViewCard from "./PluginViewCard.vue";

const props = defineProps<{ part: MessagePart; isDark?: boolean }>();
const workbench = inject(workbenchKey, undefined);
const action = inject(viewActionKey, undefined);
const { tm } = useModuleI18n("features/chat");
const { locale } = useI18n();
const title = computed(() => props.part.title || resolvePluginViewText(
  props.part.view_metadata?.i18n, locale.value, props.part.view_metadata || { name: props.part.name }, "title",
));
const inWorkbench = computed(
  () => ["chat_workbench", "chat_workbench_with_launcher"].includes(String(props.part.target)) && workbench,
);
onMounted(() => {
  if (inWorkbench.value)
    workbench?.open(
      props.part,
      action,
      props.part.workbenchLive === true ? "live" : "history",
    );
});
</script>

<style lang="scss" scoped>
.workbench-link {
  max-width: calc(100% - 8px);
  margin: var(--astrbot-space-2) 0;
  margin-inline-end: var(--astrbot-space-2);
  padding: var(--astrbot-space-2) var(--astrbot-space-2-5);
  border: 1px solid rgba(var(--v-theme-on-surface), 0.14);
  border-radius: var(--astrbot-radius-control);
  background: transparent;
  color: inherit;
  text-align: start;
  cursor: pointer;
}
.workbench-link:hover {
  background: rgba(var(--v-theme-on-surface), 0.04);
}
.workbench-link:focus-visible {
  outline: 2px solid var(--astrbot-color-primary);
  outline-offset: 3px;
}
.workbench-link-copy {
  display: grid;
  gap: 1px;
  min-width: 0;
}
.workbench-link-copy strong {
  font-size: var(--astrbot-font-size-md);
  font-weight: var(--astrbot-weight-medium);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.workbench-link-copy span {
  font-size: var(--astrbot-font-size-xs);
  opacity: 0.6;
}
</style>
