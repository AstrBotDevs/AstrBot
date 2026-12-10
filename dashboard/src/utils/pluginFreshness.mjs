// Preset windows for the marketplace "updated within" filter, in days.
// 0 means "all time" and disables the filter.
export const MARKET_UPDATED_WITHIN_PRESETS = [30, 90, 182, 365, 730, 1825, 0];

// The market hides entries without a recent release by default, because
// abandoned plugins often break on newer AstrBot versions.
export const DEFAULT_MARKET_UPDATED_WITHIN_DAYS = 365;

const MS_PER_DAY = 24 * 60 * 60 * 1000;

/**
 * Decide whether a marketplace entry is older than the selected window.
 *
 * Pinned entries are never filtered out: the market source already vouches for
 * them. Entries without a parseable `updated_at` (legacy or custom sources) are
 * treated as fresh so an incomplete registry never hides plugins silently.
 *
 * @param {object} plugin Marketplace entry normalized by the dashboard store.
 * @param {number} maxAgeDays Window size in days; 0 or negative disables it.
 * @param {number} now Current timestamp in milliseconds, injectable for tests.
 * @returns {boolean} True when the entry falls outside the window.
 */
export const isMarketPluginOlderThan = (
  plugin,
  maxAgeDays,
  now = Date.now(),
) => {
  if (plugin?.pinned) {
    return false;
  }
  if (!(maxAgeDays > 0)) {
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

  return now - updatedAt > maxAgeDays * MS_PER_DAY;
};
