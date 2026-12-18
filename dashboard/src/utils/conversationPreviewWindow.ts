export const PREVIEW_INITIAL_MESSAGES = 30;
export const PREVIEW_MESSAGE_PAGE_SIZE = 30;

export interface PreviewWindow {
  start: number;
  count: number;
  hasEarlier: boolean;
}

export function previewWindow(total: number, limit: number): PreviewWindow {
  const safeTotal = Number.isFinite(total) ? Math.max(0, Math.floor(total)) : 0;
  const safeLimit = Number.isFinite(limit) ? Math.max(0, Math.floor(limit)) : 0;
  const start = Math.max(0, safeTotal - safeLimit);
  return {
    start,
    count: safeTotal - start,
    hasEarlier: start > 0,
  };
}
