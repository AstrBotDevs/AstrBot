// Marketplace entries whose last release is older than this are hidden by
// default, because abandoned plugins often break on newer AstrBot versions.
export const STALE_PLUGIN_AGE_DAYS = 365;

const MS_PER_DAY = 24 * 60 * 60 * 1000;

/**
 * Decide whether a marketplace entry has gone without a release for too long.
 *
 * Pinned entries are never stale: the market source already vouches for them.
 * Entries without a parseable `updated_at` (legacy or custom sources) are
 * treated as fresh so an incomplete registry never hides plugins silently.
 *
 * @param {object} plugin Marketplace entry normalized by the dashboard store.
 * @param {number} now Current timestamp in milliseconds, injectable for tests.
 * @returns {boolean} True when the entry should be hidden by default.
 */
export const isStaleMarketPlugin = (plugin, now = Date.now()) => {
  if (plugin?.pinned) {
    return false;
  }

  const raw = plugin?.updated_at;
  if (typeof raw !== "string" || !raw.trim()) {
    return false;
  }

  const updatedAt = Date.parse(raw);
  if (Number.isNaN(updatedAt)) {
    return false;
  }

  return now - updatedAt > STALE_PLUGIN_AGE_DAYS * MS_PER_DAY;
};
