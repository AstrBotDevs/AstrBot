// Preset windows for the marketplace "updated within" filter, in days.
// 0 means "all time" and disables the filter.
export const MARKET_UPDATED_WITHIN_PRESETS = [30, 90, 182, 365, 730, 0];

// Custom options: pick a start date either from a calendar popover (temporary
// experiment) or by typing it into a native date field.
export const MARKET_WINDOW_CUSTOM_CALENDAR = "custom-calendar";
export const MARKET_WINDOW_CUSTOM_INPUT = "custom-input";

// The market hides entries without a recent release by default, because
// abandoned plugins often break on newer AstrBot versions.
export const DEFAULT_MARKET_UPDATED_WITHIN_DAYS = 365;

export const MS_PER_DAY = 24 * 60 * 60 * 1000;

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

/**
 * Read a `YYYY-MM-DD` value as midnight in the browser's time zone.
 *
 * @param {string} value Date string typed into or picked by the date control.
 * @returns {number | null} Epoch milliseconds, or null when unparseable.
 */
export const parseMarketDate = (value) => {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value || "").trim());
  if (!match) {
    return null;
  }

  const timestamp = new Date(
    Number(match[1]),
    Number(match[2]) - 1,
    Number(match[3]),
  ).getTime();
  return Number.isNaN(timestamp) ? null : timestamp;
};

/**
 * Convert a custom start date into the same window size the presets use.
 *
 * The result is fractional on purpose: `isMarketPluginOlderThan` multiplies by
 * a day, so the cutoff lands exactly on the picked date instead of drifting to
 * a rounded-down day. A missing or future date disables the filter.
 *
 * @param {string} value Date string picked by the user.
 * @param {number} now Current timestamp in milliseconds, injectable for tests.
 * @returns {number} Window size in days; 0 disables the filter.
 */
export const marketWindowDaysSince = (value, now = Date.now()) => {
  const pickedAt = parseMarketDate(value);
  if (pickedAt === null) {
    return 0;
  }

  return Math.max(0, (now - pickedAt) / MS_PER_DAY);
};

/** Report whether a filter value selects one of the custom date controls. */
export const isCustomMarketWindow = (value) =>
  value === MARKET_WINDOW_CUSTOM_CALENDAR || value === MARKET_WINDOW_CUSTOM_INPUT;

/**
 * Format a timestamp as the `YYYY-MM-DD` value a date control expects, using
 * the browser's time zone so the picked day matches the displayed one.
 *
 * @param {number} timestamp Epoch milliseconds.
 * @returns {string} Local date string.
 */
export const toMarketDateInput = (timestamp) => {
  const date = new Date(timestamp);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
};
