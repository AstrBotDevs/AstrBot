<script setup lang="ts">
import { computed, watch } from "vue";
import { RouterLink, RouterView, useRoute } from "vue-router";
import {
  ChartNoAxesColumnIncreasing,
  Logs,
  MessageSquareText,
  Waypoints,
} from "@lucide/vue";
import { useI18n } from "@/i18n/composables";

const { t } = useI18n();
const route = useRoute();

const tabs = computed(() => [
  {
    value: "statistics",
    label: t("core.navigation.dataTabs.statistics"),
    routeName: "Stats",
    icon: ChartNoAxesColumnIncreasing,
  },
  {
    value: "conversations",
    label: t("core.navigation.dataTabs.conversations"),
    routeName: "Conversation",
    icon: MessageSquareText,
  },
  {
    value: "logs",
    label: t("core.navigation.dataTabs.logs"),
    routeName: "Console",
    icon: Logs,
  },
  {
    value: "trace",
    label: t("core.navigation.dataTabs.trace"),
    routeName: "Trace",
    icon: Waypoints,
  },
]);

const activeTab = computed(() => String(route.meta.dataTab || "statistics"));

// Watch the route metadata directly so leaving this workspace does not save
// the Statistics fallback as the last opened tab.
watch(
  () => route.meta.dataTab,
  (value) => {
    const tab = tabs.value.find((item) => item.value === value);
    if (tab) localStorage.setItem("data_last_tab", tab.routeName);
  },
  { immediate: true },
);
</script>

<template>
  <div class="data-workspace">
    <div class="data-tabs-scroll">
      <nav
        class="data-tabs align-center d-inline-flex"
        role="tablist"
        :aria-label="t('core.navigation.data')"
      >
        <RouterLink
          v-for="tab in tabs"
          :key="tab.value"
          v-slot="{ href, navigate }"
          custom
          :to="{ name: tab.routeName }"
        >
          <a
            :href="href"
            class="data-tab"
            :class="{ 'data-tab--active': activeTab === tab.value }"
            role="tab"
            :aria-selected="activeTab === tab.value"
            @click="navigate"
          >
            <component
              :is="tab.icon"
              :size="16"
              :stroke-width="1.8"
              aria-hidden="true"
            />
            <span>{{ tab.label }}</span>
          </a>
        </RouterLink>
      </nav>
    </div>

    <RouterView />
  </div>
</template>

<style lang="scss" scoped>
.data-workspace {
  min-width: 0;
  width: 100%;
}

.data-tabs-scroll {
  overflow-x: auto;
  padding: var(--astrbot-space-1) var(--astrbot-space-3) var(--astrbot-space-2);
  scrollbar-width: none;
}

.data-tabs-scroll::-webkit-scrollbar {
  display: none;
}

.data-tabs {
  gap: var(--astrbot-space-0-5);
  min-width: max-content;
}

.data-tab {
  align-items: center;
  border-radius: var(--astrbot-radius-control);
  color: var(--astrbot-color-subtle);
  display: inline-flex;
  font-size: 0.8125rem;
  font-weight: var(--astrbot-weight-medium);
  gap: var(--astrbot-space-1-5);
  height: 34px;
  padding: 0 var(--astrbot-space-3);
  text-decoration: none;
}

.data-tab:hover {
  background: rgba(var(--v-theme-on-surface), 0.045);
  color: rgba(var(--v-theme-on-surface), 0.78);
}

.data-tab--active {
  background: rgba(var(--v-theme-on-surface), 0.065);
  color: rgba(var(--v-theme-on-surface), 0.86);
}

.data-tab--active:hover {
  background: rgba(var(--v-theme-on-surface), 0.09);
  color: rgba(var(--v-theme-on-surface), 0.9);
}

@media (max-width: 600px) {
  .data-tabs-scroll {
    padding-inline: var(--astrbot-space-1);
  }

  .data-tab {
    padding-inline: 11px;
  }
}
</style>
