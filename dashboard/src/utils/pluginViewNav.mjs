/**
 * Validation and query-passthrough helpers for sandboxed plugin view navigation.
 */

const RESERVED_QUERY_KEYS = new Set([
  "theme",
  "token",
  "_t",
  "bridge",
  "session",
]);
const BLOCKED_OBJECT_KEYS = new Set(["__proto__", "constructor", "prototype"]);
const SAFE_QUERY_KEY_RE = /^[A-Za-z0-9_.-]{1,64}$/;
const DANGEROUS_SCHEME_RE = /^\s*(?:javascript|vbscript|data):/i;
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f-\u009f]/;
const HTML_META_CHAR_RE = /[<>"'`]/;
const MAX_SEGMENT_LENGTH = 256;
const MAX_QUERY_ENTRIES = 16;
const MAX_QUERY_VALUE_LENGTH = 512;

export function validatePluginViewSegment(value, label = "segment") {
  if (typeof value !== "string") {
    throw new Error(`Plugin navigation ${label} must be a string.`);
  }
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > MAX_SEGMENT_LENGTH) {
    throw new Error(`Plugin navigation ${label} is invalid.`);
  }
  if (
    trimmed === "." ||
    trimmed === ".." ||
    trimmed.includes("..") ||
    trimmed.includes("/") ||
    trimmed.includes("\\") ||
    trimmed.includes(":") ||
    trimmed.includes("?") ||
    trimmed.includes("#") ||
    trimmed.includes("%") ||
    HTML_META_CHAR_RE.test(trimmed) ||
    CONTROL_CHAR_RE.test(trimmed) ||
    DANGEROUS_SCHEME_RE.test(trimmed)
  ) {
    throw new Error(`Plugin navigation ${label} contains disallowed characters.`);
  }
  return trimmed;
}

export function sanitizePluginViewQuery(rawQuery) {
  if (!rawQuery) {
    return {};
  }
  let entries;
  if (typeof rawQuery === "string") {
    const cleaned = rawQuery.trim().replace(/^\?/, "");
    entries = cleaned ? Array.from(new URLSearchParams(cleaned).entries()) : [];
  } else if (rawQuery instanceof URLSearchParams) {
    entries = Array.from(rawQuery.entries());
  } else if (typeof rawQuery === "object" && !Array.isArray(rawQuery)) {
    entries = Object.entries(rawQuery);
  } else {
    return {};
  }

  const sanitized = {};
  let count = 0;
  for (const [rawKey, rawVal] of entries) {
    if (count >= MAX_QUERY_ENTRIES) {
      break;
    }
    if (typeof rawKey !== "string" || !SAFE_QUERY_KEY_RE.test(rawKey)) {
      continue;
    }
    const lowerKey = rawKey.toLowerCase();
    if (BLOCKED_OBJECT_KEYS.has(lowerKey) || RESERVED_QUERY_KEYS.has(lowerKey)) {
      continue;
    }
    const candidate = Array.isArray(rawVal) ? rawVal[0] : rawVal;
    if (
      typeof candidate !== "string" &&
      typeof candidate !== "number" &&
      typeof candidate !== "boolean"
    ) {
      continue;
    }
    const text = String(candidate);
    if (
      text.length > MAX_QUERY_VALUE_LENGTH ||
      CONTROL_CHAR_RE.test(text) ||
      DANGEROUS_SCHEME_RE.test(text)
    ) {
      continue;
    }
    sanitized[rawKey] = text;
    count += 1;
  }
  return sanitized;
}

export function buildPluginViewIframeSrc(
  contentPath,
  themeParam,
  routeQuery,
  origin = "http://localhost",
) {
  const contentUrl = new URL(contentPath, origin);
  const safeQuery = sanitizePluginViewQuery(routeQuery);
  for (const [key, value] of Object.entries(safeQuery)) {
    if (!contentUrl.searchParams.has(key)) {
      contentUrl.searchParams.set(key, value);
    }
  }
  contentUrl.searchParams.set("theme", themeParam);
  return contentUrl.pathname + contentUrl.search + contentUrl.hash;
}
