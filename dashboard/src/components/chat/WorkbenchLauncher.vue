<script setup lang="ts">
import { ArrowUpRight, PanelsTopLeft } from "@lucide/vue";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { resolvePluginViewText } from "@/utils/pluginI18n";
import type { WorkbenchView } from "@/utils/chatViews";

// The workbench loads the view catalog, since it also decides whether to show +.
defineProps<{ views: WorkbenchView[]; loading: boolean; failed: boolean }>();
defineEmits<{ open: [view: WorkbenchView]; retry: [] }>();
const { locale } = useI18n();
const { tm } = useModuleI18n("features/chat");
</script>

<template>
  <section class="workbench-launcher-page">
    <h1>{{ tm("workbench.newTab") }}</h1>
    <p>{{ tm("workbench.chooseView") }}</p>
    <v-progress-linear v-if="loading" indeterminate color="primary" />
    <div v-else-if="failed" role="status">
      <p>{{ tm("workbench.loadError") }}</p>
      <v-btn variant="text" @click="$emit('retry')">{{ tm("workbench.retry") }}</v-btn>
    </div>
    <p v-else-if="!views.length">{{ tm("workbench.empty") }}</p>
    <button
      v-for="view in views"
      :key="`${view.plugin_name}/${view.name}`"
      type="button"
      class="view-choice d-flex align-start"
      @click="$emit('open', view)"
    >
      <PanelsTopLeft :size="20" :stroke-width="1.5" />
      <span class="view-copy d-flex flex-column">
        <strong>{{ resolvePluginViewText(view.i18n, locale, view, "title") }}</strong>
        <span v-if="resolvePluginViewText(view.i18n, locale, view, 'description')">{{ resolvePluginViewText(view.i18n, locale, view, "description") }}</span>
        <small>{{ view.display_name }}</small>
      </span>
      <ArrowUpRight :size="16" />
    </button>
  </section>
</template>

<style lang="scss" scoped>
.workbench-launcher-page {
  height: 100%;
  overflow: auto;
  padding: 32px 24px;
}
h1 {
  font-size: 22px;
  font-weight: var(--astrbot-weight-semibold);
  letter-spacing: -0.03em;
}
p {
  color: rgba(var(--v-theme-on-surface), 0.55);
  font-size: var(--astrbot-font-size-md);
  margin: 8px 0 28px;
}
.view-choice {
  width: 100%;
  gap: var(--astrbot-space-3-5);
  padding: var(--astrbot-space-4-5) var(--astrbot-space-3);
  text-align: start;
  border-radius: var(--astrbot-radius-control);
  color: inherit;
}
.view-choice:hover {
  background: rgba(var(--v-theme-on-surface), 0.05);
}
.view-choice:focus-visible {
  outline: 2px solid var(--astrbot-color-primary);
}
.view-copy {
  flex: 1;
  min-width: 0;
  gap: var(--astrbot-space-1-5);
}
.view-copy strong {
  font-size: var(--astrbot-font-size-body);
  font-weight: var(--astrbot-weight-medium);
}
.view-copy span,
.view-copy small {
  font-size: var(--astrbot-font-size-sm);
  color: rgba(var(--v-theme-on-surface), 0.55);
}
</style>
