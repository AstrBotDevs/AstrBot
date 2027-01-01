// Keep the default registry first, then use the order in Source Management.
export function selectMarketSources(customSources, requested) {
  const available = [null, ...customSources.map((source) => source.url)];
  const selected = available.filter((url) => requested.includes(url));
  return selected.length ? selected : [null];
}

export function readMarketSources(customSources, storage) {
  try {
    const stored = JSON.parse(storage.getItem("selectedPluginSources"));
    const requested = Array.isArray(stored)
      ? stored
      : [storage.getItem("selectedPluginSource")];
    return selectMarketSources(customSources, requested);
  } catch {
    return [null];
  }
}

export const getMarketPluginKey = (plugin) =>
  String(plugin?.market_plugin_id || "").trim() ||
  String(plugin?.repo || "").trim() ||
  String(plugin?.name || "").trim();

export async function loadMarketSources(urls, fetchPlugins) {
  const results = await Promise.allSettled(urls.map(fetchPlugins));
  const entries = new Map();
  const failed = [];
  // Resolve collisions in selection order, independent of network timing.
  results.forEach((result, index) => {
    const url = urls[index];
    if (result.status === "rejected") {
      failed.push(url);
      return;
    }
    for (const plugin of result.value) {
      const key = getMarketPluginKey(plugin);
      const entry = entries.get(key);
      if (!entry) {
        // Never mutate the store's per-registry cache with merged metadata.
        entries.set(key, { ...plugin, registryUrls: [url] });
      } else if (!entry.registryUrls.includes(url)) {
        entry.registryUrls.push(url);
      }
    }
  });
  return { plugins: [...entries.values()], failed };
}
