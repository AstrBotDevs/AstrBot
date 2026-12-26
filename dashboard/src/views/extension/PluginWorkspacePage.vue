<script setup lang="ts">
import { computed } from "vue";
import { RouterLink, RouterView, useRoute } from "vue-router";
import { useI18n } from "@/i18n/composables";

const { t } = useI18n();
const route = useRoute();

const tabs = computed(() => [
  {
    value: "installed",
    label: t("core.navigation.extensionTabs.installed"),
    icon: "mdi-puzzle-outline",
    routeName: "Extensions",
  },
  {
    value: "skills",
    label: t("core.navigation.extensionTabs.skills"),
    icon: "mdi-lightning-bolt-outline",
    routeName: "ExtensionSkills",
  },
  {
    value: "mcp",
    label: t("core.navigation.extensionTabs.mcp"),
    icon: "mdi-server-network",
    routeName: "ExtensionMcp",
  },
  {
    value: "components",
    label: t("core.navigation.extensionTabs.components"),
    icon: "mdi-wrench-outline",
    routeName: "ExtensionComponents",
  },
]);

const activeTab = computed(() =>
  String(route.meta.extensionTab || "installed"),
);
</script>

<template>
  <div class="plugin-workspace w-100">
    <div class="plugin-tabs-scroll overflow-x-auto">
      <nav
        class="plugin-tabs align-center d-inline-flex"
        role="tablist"
        :aria-label="t('core.navigation.extension')"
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
            class="plugin-tab d-inline-flex align-center rounded-control text-decoration-none"
            :class="{ 'plugin-tab--active': activeTab === tab.value }"
            role="tab"
            :aria-selected="activeTab === tab.value"
            @click="navigate"
          >
            <v-icon :icon="tab.icon" size="16" />
            <span>{{ tab.label }}</span>
          </a>
        </RouterLink>
      </nav>
    </div>

    <RouterView v-slot="{ Component, route: childRoute }">
      <component
        :is="Component"
        :key="String(
          childRoute.meta.pluginView ||
            childRoute.meta.extensionTab ||
            childRoute.name,
        )"
      />
    </RouterView>
  </div>
</template>

<style lang="scss" scoped>
@use "@/styles/workspace-tabs" as tabs;

.plugin-workspace {
  min-width: 0;
}

.plugin-tabs-scroll {
  @include tabs.scroller;
}

.plugin-tabs {
  @include tabs.list;
}

.plugin-tab {
  @include tabs.tab;
}
</style>
