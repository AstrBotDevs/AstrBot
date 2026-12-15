// Preset windows for the marketplace "updated within" filter, in days.
// 0 means "all time" and disables the filter.
export const MARKET_UPDATED_WITHIN_PRESETS = [30, 90, 182, 365, 730, 0];

// Custom option: the user enters a start date in a native date field.
export const MARKET_WINDOW_CUSTOM_INPUT = "custom-input";

// The market hides entries without a recent release by default, because
// abandoned plugins often break on newer AstrBot versions.
export const DEFAULT_MARKET_UPDATED_WITHIN_DAYS = 365;

export const MS_PER_DAY = 24 * 60 * 60 * 1000;

/**
 * Decide whether a marketplace entry was released before an absolute cutoff.
 *
 * The cutoff is a timestamp rather than a duration on purpose: a duration would
 * have to be compared against a second reading of the clock, so a custom date
 * would drift forward and a preset window would freeze at the moment it was
 * first computed.
 *
 * Pinned entries are never filtered out: the market source already vouches for
 * them. Entries without a parseable `updated_at` (legacy or custom sources) are
 * kept so an incomplete registry never hides plugins silently.
 *
 * @param {object} plugin Marketplace entry normalized by the dashboard store.
 * @param {number | null} cutoffAt Cutoff timestamp; null disables the filter.
 * @returns {boolean} True when the entry was released before the cutoff.
 */
export const isMarketPluginReleasedBefore = (plugin, cutoffAt) => {
  // A real cutoff can be any timestamp, including one at or before the epoch, so
  // only an explicit null disables the filter.
  if (cutoffAt == null || plugin?.pinned) {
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

  return updatedAt < cutoffAt;
};
