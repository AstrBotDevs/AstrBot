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
  <div class="plugin-workspace">
    <div class="plugin-tabs-scroll">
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
            class="plugin-tab"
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
.plugin-workspace {
  min-width: 0;
  width: 100%;
}

.plugin-tabs-scroll {
  overflow-x: auto;
  padding: var(--astrbot-space-1) var(--astrbot-space-3) var(--astrbot-space-2);
  scrollbar-width: none;
}

.plugin-tabs-scroll::-webkit-scrollbar {
  display: none;
}

.plugin-tabs {
  gap: var(--astrbot-space-0-5);
  min-width: max-content;
}

.plugin-tab {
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

.plugin-tab:hover {
  background: rgba(var(--v-theme-on-surface), 0.045);
  color: rgba(var(--v-theme-on-surface), 0.78);
}

.plugin-tab--active {
  background: rgba(var(--v-theme-on-surface), 0.065);
  color: rgba(var(--v-theme-on-surface), 0.86);
}

.plugin-tab--active:hover {
  background: rgba(var(--v-theme-on-surface), 0.09);
  color: rgba(var(--v-theme-on-surface), 0.9);
}

@media (max-width: 600px) {
  .plugin-tabs-scroll {
    padding-inline: var(--astrbot-space-1);
  }

  .plugin-tab {
    padding-inline: 11px;
  }
}
</style>
