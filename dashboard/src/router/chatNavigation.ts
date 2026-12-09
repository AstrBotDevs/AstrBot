import type { Router } from 'vue-router';

declare module 'vue-router' {
  interface RouteMeta {
    chatWorkspace?: 'chat' | 'providers' | 'onboarding';
  }
}

export const chatWorkspaceRoutes = [
  { name: 'Models', path: 'models', meta: { chatWorkspace: 'providers' } },
  { name: 'Onboarding', path: 'onboarding', meta: { chatWorkspace: 'onboarding' } },
] as const;

export const LAST_BOT_ROUTE_KEY = 'astrbot:last_bot_route';
export const LAST_CHAT_ROUTE_KEY = 'astrbot:last_chat_route';

export function resolveModeRoute(router: Router, mode: 'chat' | 'bot'): string {
  const fallback = mode === 'chat' ? '/chat' : '/';
  try {
    const cached = sessionStorage.getItem(
      mode === 'chat' ? LAST_CHAT_ROUTE_KEY : LAST_BOT_ROUTE_KEY,
    );
    if (!cached) return fallback;

    const route = router.resolve(mode === 'chat' ? `/chat/${cached}` : cached);
    if (mode === 'chat') {
      // Older tabs may have cached a workspace path or included a query string.
      return route.meta.chatWorkspace === 'chat' && route.params.conversationId
        ? route.path
        : fallback;
    }
    return route.matched.length && !route.meta.chatWorkspace ? route.fullPath : fallback;
  } catch (error) {
    console.warn('Failed to restore the last navigation route:', error);
    return fallback;
  }
}
