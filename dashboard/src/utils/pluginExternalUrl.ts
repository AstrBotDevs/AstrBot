const CONTROL_CHAR_RE = /[\u0000-\u001F\u007F]/;

export type PluginExternalUrlErrorCode =
  | "INVALID_EXTERNAL_URL"
  | "USER_ACTIVATION_REQUIRED";

export interface PluginExternalUrlError extends Error {
  code: PluginExternalUrlErrorCode;
}

export interface OpenExternalResult {
  url: string;
}

export interface OpenExternalOptions {
  hostOrigin?: string;
  userActivation?: { isActive?: boolean } | null;
  openWindow?: (
    url?: string | URL,
    target?: string,
    features?: string,
  ) => Window | null;
}

function createExternalUrlError(
  code: PluginExternalUrlErrorCode,
  message: string,
): PluginExternalUrlError {
  return Object.assign(new Error(message), { code });
}

function normalizeHostOrigin(rawOrigin: string): string {
  if (!rawOrigin || rawOrigin === "null") {
    return "";
  }
  try {
    const parsed = new URL(rawOrigin);
    return parsed.origin !== "null" ? parsed.origin : "";
  } catch {
    return "";
  }
}

export function validateExternalPluginUrl(
  rawUrl: unknown,
  hostOrigin: string = typeof window !== "undefined"
    ? window.location.origin
    : "",
): string {
  if (typeof rawUrl !== "string") {
    throw createExternalUrlError(
      "INVALID_EXTERNAL_URL",
      "External URL must be a string.",
    );
  }

  const trimmed = rawUrl.trim();
  if (!trimmed || CONTROL_CHAR_RE.test(trimmed)) {
    throw createExternalUrlError(
      "INVALID_EXTERNAL_URL",
      "External URL is invalid.",
    );
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw createExternalUrlError(
      "INVALID_EXTERNAL_URL",
      "External URL must be an absolute http(s) URL.",
    );
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw createExternalUrlError(
      "INVALID_EXTERNAL_URL",
      "Only http(s) external URLs are allowed.",
    );
  }

  if (parsed.username || parsed.password) {
    throw createExternalUrlError(
      "INVALID_EXTERNAL_URL",
      "External URL must not contain embedded credentials.",
    );
  }

  const normalizedHostOrigin = normalizeHostOrigin(hostOrigin);
  if (!normalizedHostOrigin || parsed.origin === "null") {
    throw createExternalUrlError(
      "INVALID_EXTERNAL_URL",
      "Cannot verify external URL origin.",
    );
  }

  if (parsed.origin === normalizedHostOrigin) {
    throw createExternalUrlError(
      "INVALID_EXTERNAL_URL",
      "Opening same-origin URLs from plugin views is not allowed.",
    );
  }

  return parsed.href;
}

export function openExternalPluginUrl(
  rawUrl: unknown,
  options?: OpenExternalOptions,
): OpenExternalResult {
  const safeUrl = validateExternalPluginUrl(rawUrl, options?.hostOrigin);
  const activation =
    options && "userActivation" in options
      ? options.userActivation
      : typeof navigator !== "undefined"
        ? navigator.userActivation
        : undefined;

  if (activation && activation.isActive === false) {
    throw createExternalUrlError(
      "USER_ACTIVATION_REQUIRED",
      "Opening external URLs requires a user gesture.",
    );
  }

  const openWindow =
    options?.openWindow ??
    (typeof window !== "undefined" && typeof window.open === "function"
      ? window.open.bind(window)
      : null);

  if (!openWindow) {
    throw createExternalUrlError(
      "INVALID_EXTERNAL_URL",
      "Unable to open external URL in this environment.",
    );
  }

  const opened = openWindow(safeUrl, "_blank", "noopener,noreferrer");
  if (opened) {
    try {
      opened.opener = null;
    } catch {
      // Cross-origin opener assignment may throw in some environments.
    }
  }

  return { url: safeUrl };
}
