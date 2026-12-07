import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import { createMemoryHistory, createRouter } from 'vue-router';

function stubComponents(route) {
  return {
    ...route,
    ...(route.component && { component: {} }),
    ...(route.children && { children: route.children.map(stubComponents) }),
  };
}

test('leaving a ChatUI workspace restores ordinary chat or the last conversation', async (t) => {
  const vite = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, watch: null },
  });
  t.after(() => vite.close());
  const [main, chatbox, navigation] = await Promise.all([
    vite.ssrLoadModule('/src/router/MainRoutes.ts'),
    vite.ssrLoadModule('/src/router/ChatBoxRoutes.ts'),
    vite.ssrLoadModule('/src/router/chatNavigation.ts'),
  ]);
  const { LAST_BOT_ROUTE_KEY, LAST_CHAT_ROUTE_KEY, resolveModeRoute } = navigation;
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [stubComponents(main.default), stubComponents(chatbox.default)],
  });
  const cached = new Map();
  const previousStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: { getItem: (key) => cached.get(key) ?? null },
  });
  t.after(() => {
    if (previousStorage) Object.defineProperty(globalThis, 'sessionStorage', previousStorage);
    else delete globalThis.sessionStorage;
  });

  for (const base of ['/chat', '/chatbox']) {
    const onboarding = router.resolve(`${base}/onboarding?redirect=%2Fwelcome`);
    const models = router.resolve(`${base}/models?type=speech_to_text`);
    assert.equal(onboarding.meta.chatWorkspace, 'onboarding');
    assert.equal(models.meta.chatWorkspace, 'providers');
    assert.equal(onboarding.params.conversationId, undefined);
    assert.equal(models.params.conversationId, undefined);
    assert.equal(router.resolve(`${base}/saved-session`).params.conversationId, 'saved-session');
  }

  cached.set(LAST_BOT_ROUTE_KEY, '/welcome');
  for (const workspace of ['/chat/onboarding?redirect=%2Fwelcome', '/chat/models?type=speech_to_text']) {
    await router.push(workspace);
    await router.push(resolveModeRoute(router, 'bot'));
    cached.set(LAST_CHAT_ROUTE_KEY, workspace.slice('/chat/'.length));
    await router.push(resolveModeRoute(router, 'chat'));
    assert.equal(router.currentRoute.value.fullPath, '/chat');
    assert.equal(router.currentRoute.value.meta.chatWorkspace, 'chat');
  }

  cached.set(LAST_CHAT_ROUTE_KEY, 'saved-session?source=old-cache');
  await router.push(resolveModeRoute(router, 'chat'));
  assert.equal(router.currentRoute.value.fullPath, '/chat/saved-session');
  assert.equal(router.currentRoute.value.params.conversationId, 'saved-session');
});
