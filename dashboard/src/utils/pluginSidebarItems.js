import { resolvePluginI18n, resolvePluginViewText } from "@/utils/pluginI18n";

const DEFAULT_ICON = "mdi-puzzle";
const GROUP_I18N_KEY = "core.navigation.pluginView";
const GROUP_ICON = "mdi-puzzle-outline";

/** Plugin label: localized display name, then metadata, then the plugin name. */
export function pluginDisplayName(plugin, locale) {
  const displayName = [
    resolvePluginI18n(plugin.i18n, locale, "metadata.display_name"),
    plugin.display_name,
    plugin.name,
  ].find((value) => typeof value === "string" && value.trim());
  return displayName ? displayName.trim() : "Unknown Plugin";
}

function activePluginsWithPages(plugins) {
  return plugins.filter(
    (plugin) =>
      plugin.activated && Array.isArray(plugin.pages) && plugin.pages.length > 0,
  );
}

function buildPageItem(plugin, page, locale) {
  const view = plugin.views?.find((entry) => entry.name === page);
  return {
    title: resolvePluginViewText(
      plugin.i18n,
      locale,
      view ?? { name: page },
      "title",
    ),
    icon: DEFAULT_ICON,
    iconUrl: view?.icon_url,
    logoUrl: plugin.logo,
    to: `/plugin-view/${encodeURIComponent(plugin.name)}/${encodeURIComponent(page)}`,
    isRawTitle: true,
    pluginInfo: {
      id: plugin.name,
      displayName: pluginDisplayName(plugin, locale),
      author: plugin.author,
      version: plugin.version,
    },
  };
}

/**
 * Sidebar items without plugin grouping: every view of every plugin, in plugin
 * order. View titles repeat across plugins ("settings", "config"), so ambiguous
 * titles carry the plugin name.
 */
export function buildPluginViewItems(plugins, locale) {
  const activePlugins = activePluginsWithPages(plugins);
  if (activePlugins.length === 0) return null;

  const children = activePlugins.flatMap((plugin) =>
    plugin.pages.map((page) => buildPageItem(plugin, page, locale)),
  );

  const titleCounts = new Map();
  for (const item of children) {
    titleCounts.set(item.title, (titleCounts.get(item.title) || 0) + 1);
  }
  for (const item of children) {
    if (titleCounts.get(item.title) > 1) {
      item.title = `${item.title} (${item.pluginInfo.displayName})`;
    }
  }

  return { title: GROUP_I18N_KEY, icon: GROUP_ICON, children };
}

/** Sidebar items grouped by plugin, one group per plugin with views. */
export function buildPluginViewGroups(plugins, locale) {
  return activePluginsWithPages(plugins).map((plugin) => ({
    value: `plugin:${plugin.name}`,
    title: pluginDisplayName(plugin, locale),
    icon: GROUP_ICON,
    logoUrl: plugin.logo,
    isRawTitle: true,
    children: plugin.pages.map((page) => buildPageItem(plugin, page, locale)),
  }));
}
