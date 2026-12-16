import { reactive, shallowRef, onMounted, watch } from "vue";
import { pluginApi } from "@/api/v1";
import { useI18n } from "@/i18n/composables";
import {
  buildPluginViewGroups,
  buildPluginViewItems,
} from "@/utils/pluginSidebarItems";
import type { menu } from "@/layouts/full/vertical-sidebar/sidebarItem";

interface PluginEntry {
  name: string;
  display_name?: string | null;
  author?: string | null;
  version?: string;
  logo?: string | null;
  activated: boolean;
  pages: string[];
  views?: { name: string; title?: string; description?: string; icon_url?: string }[];
  i18n?: Record<
    string,
    {
      metadata?: { display_name?: unknown };
      views?: Record<string, { title?: unknown }>;
      pages?: Record<string, { title?: unknown }>;
    }
  > | null;
}

/** 模块级共享状态，由 useExtensionPage.getExtensions() 更新 */
export const pluginSidebarState = reactive<{
  plugins: PluginEntry[];
}>({
  plugins: [],
});

let initialFetched = false;
let pendingFetch: Promise<void> | undefined;

async function fetchPluginState() {
  const previous = pluginSidebarState.plugins;
  try {
    const res = await pluginApi.list();
    if (res.data?.status === "ok" && pluginSidebarState.plugins === previous) {
      pluginSidebarState.plugins = res.data.data ?? [];
    }
  } catch {
    // Keep the current menu and its fallback icons on a failed refresh.
  } finally {
    pendingFetch = undefined;
  }
}

export function refreshSidebarLogos(failedUrl: string) {
  if (pluginSidebarState.plugins.some((plugin) => plugin.logo === failedUrl)) {
    pendingFetch ??= fetchPluginState();
  }
}

export function usePluginSidebarItems() {
  const { locale } = useI18n();
  const pluginItems = shallowRef<menu | null>(null);
  const pluginGroups = shallowRef<menu[]>([]);

  function refreshItems() {
    pluginItems.value = buildPluginViewItems(
      pluginSidebarState.plugins,
      locale.value,
    );
    pluginGroups.value = buildPluginViewGroups(
      pluginSidebarState.plugins,
      locale.value,
    );
  }

  onMounted(async () => {
    if (!initialFetched) {
      initialFetched = true;
      pendingFetch ??= fetchPluginState();
    }
    await pendingFetch;
    refreshItems();
  });

  watch(
    [() => pluginSidebarState.plugins, locale],
    () => {
      refreshItems();
    },
  );

  return { pluginItems, pluginGroups };
}
