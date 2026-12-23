import { resolvePluginI18n, resolvePluginViewText } from "@/utils/pluginI18n";

const DEFAULT_ICON = "mdi-puzzle";
const GROUP_I18N_KEY = "core.navigation.pluginView";
const GROUP_ICON = "mdi-puzzle-outline";

/** Plugin label: localized display name, then metadata, then the plugin name. */
function pluginDisplayName(plugin, locale) {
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
 * order.
 * @param {Array<object>} plugins - Plugin entries from the plugin list API.
 * @param {string} locale - Active WebUI locale.
 * @returns {import("@/layouts/full/vertical-sidebar/sidebarItem").menu | null} Extension group whose children are the flat view entries, or null when no active plugin has views.
 */
export function buildPluginViewItems(plugins, locale) {
  const activePlugins = activePluginsWithPages(plugins);
  if (activePlugins.length === 0) return null;

  const rows = activePlugins.flatMap((plugin) =>
    plugin.pages.map((page) => ({
      item: buildPageItem(plugin, page, locale),
      page,
    })),
  );

  const titleCounts = new Map();
  for (const { item } of rows) {
    titleCounts.set(item.title, (titleCounts.get(item.title) || 0) + 1);
  }

  // Views that share a title carry the plugin name. A shared plugin name, or a
  // title that already looks like another label, falls back to the view
  // directory and then the plugin id, so every label stays distinguishable.
  const taken = new Set();
  for (const { item, page } of rows) {
    const { displayName, id } = item.pluginInfo;
    const candidates =
      titleCounts.get(item.title) > 1
        ? [
            `${item.title} (${displayName})`,
            `${item.title} (${displayName} / ${page})`,
            `${item.title} (${id} / ${page})`,
          ]
        : [item.title, `${item.title} [${id}]`];
    item.title =
      candidates.find((title) => !taken.has(title)) ?? candidates.at(-1);
    taken.add(item.title);
  }

  return {
    title: GROUP_I18N_KEY,
    icon: GROUP_ICON,
    children: rows.map(({ item }) => item),
  };
}

/**
 * Sidebar items grouped by plugin, one group per plugin with views.
 * @param {Array<object>} plugins - Plugin entries from the plugin list API.
 * @param {string} locale - Active WebUI locale.
 * @returns {Array<import("@/layouts/full/vertical-sidebar/sidebarItem").menu>} One group per active plugin, in plugin order.
 */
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
