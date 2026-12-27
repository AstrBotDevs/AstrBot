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
  <div class="data-workspace w-100">
    <div class="data-tabs-scroll overflow-x-auto">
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
            class="data-tab d-inline-flex align-center rounded-control text-decoration-none"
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
@use "@/styles/workspace-tabs" as tabs;

.data-workspace {
  min-width: 0;
}

.data-tabs-scroll {
  @include tabs.scroller;
}

.data-tabs {
  @include tabs.list;
}

.data-tab {
  @include tabs.tab;
}
</style>
