import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { computed, markRaw, ref, toRaw } from "vue";

for (const authorized of [true, false]) {
  test(`card loads the shared SDK through host authentication: ${authorized}`, async () => {
    let mount;
    const requests = [];
    const elements = [];
    const sdk = readFileSync(
      new URL("../../astrbot/dashboard/plugin_page_bridge.js", import.meta.url),
      "utf8",
    );
    const context = vm.createContext({
      exports: {},
      axios: { create: () => ({}) },
      localStorage: {
        getItem: (key) => (key === "token" ? "test-dashboard-token" : null),
      },
      window: {
        location: new URL("https://dashboard.test/"),
        addEventListener() {},
        async fetch(url, init) {
          requests.push({ url, headers: init?.headers });
          if (
            !authorized ||
            init?.headers?.get("Authorization") !==
              "Bearer test-dashboard-token"
          ) {
            return new Response("Unauthorized", { status: 401 });
          }
          return url.endsWith("bridge-sdk.js")
            ? new Response(sdk)
            : Response.json({
                data: {
                  html: "<html><head></head><body>Reading list</body></html>",
                  base_url: "/scoped-view-assets/",
                  data: { books: [{ title: "Example" }] },
                  revision: 1,
                },
              });
        },
      },
      DOMParser: class {
        parseFromString() {
          return {
            querySelectorAll: () => [],
            createElement: (tag) => ({ tag }),
            head: { prepend: (...nodes) => elements.push(...nodes) },
            documentElement: {
              get outerHTML() {
                return JSON.stringify(elements);
              },
            },
          };
        }
      },
      URL,
      Request,
      Headers,
      crypto: { randomUUID: () => "test-session" },
      ref,
      defineProps: () => ({ part: { id: "test-view", name: "reading" } }),
      inject() {},
      watch() {},
      onMounted: (callback) => (mount = callback),
      onBeforeUnmount() {},
      useI18n: () => ({ locale: ref("zh-CN") }),
      useModuleI18n: () => ({ tm: (key) => key }),
      useTheme: () => ({
        global: { current: ref({ dark: false, colors: {} }) },
      }),
      viewActionKey: Symbol(),
    });
    for (const path of [
      "../src/api/http.ts",
      "../src/utils/pluginI18n.js",
      "../src/utils/pluginExternalUrl.ts",
      "../src/components/chat/message_list_comps/PluginViewCard.vue",
    ]) {
      let source = readFileSync(new URL(path, import.meta.url), "utf8");
      if (path.endsWith(".vue")) {
        source = source.match(
          /<script setup lang="ts">([\s\S]*?)<\/script>/,
        )[1];
      }
      const ast = ts.createSourceFile(
        "source.ts",
        source,
        ts.ScriptTarget.Latest,
        true,
      );
      const code = ast.statements
        .filter((node) => !ts.isImportDeclaration(node))
        .map((node) => node.getText(ast))
        .join("\n");
      vm.runInContext(
        ts.transpile(code, {
          module: ts.ModuleKind.CommonJS,
          target: ts.ScriptTarget.ES2022,
        }),
        context,
      );
    }
    await mount();
    assert.deepEqual(
      requests.map(({ url }) => url),
      ["/api/v1/chat/views/test-view", "/api/plugin/page/bridge-sdk.js"],
    );
    for (const request of requests) {
      assert.equal(
        request.headers.get("Authorization"),
        "Bearer test-dashboard-token",
      );
    }
    assert.equal(vm.runInContext("error.value", context), !authorized);
    if (authorized) {
      assert.equal(
        elements[0].href,
        "https://dashboard.test/scoped-view-assets/",
      );
      assert.equal(elements[1].tag, "script");
      assert.equal(elements[1].textContent, sdk);
      assert.equal(elements[1].src, undefined);
      assert.ok(
        !vm
          .runInContext("srcdoc.value", context)
          .includes("test-dashboard-token"),
      );
    } else {
      assert.equal(vm.runInContext("srcdoc.value", context), "");
      assert.equal(elements.length, 0);
    }
  });
}

test("plugin view iframes keep strict sandboxes and validate external:open requests on the host", async () => {
  const frameSource = readFileSync(
    new URL("../src/components/plugins/PluginViewFrame.vue", import.meta.url),
    "utf8",
  );
  const cardSource = readFileSync(
    new URL(
      "../src/components/chat/message_list_comps/PluginViewCard.vue",
      import.meta.url,
    ),
    "utf8",
  );
  assert.ok(
    frameSource.includes('sandbox="allow-scripts allow-forms allow-downloads"'),
  );
  assert.ok(!frameSource.includes("allow-popups"));
  assert.ok(!frameSource.includes("allow-popups-to-escape-sandbox"));
  assert.ok(cardSource.includes('sandbox="allow-scripts"'));
  assert.ok(!cardSource.includes("allow-popups"));
  assert.ok(!cardSource.includes("allow-popups-to-escape-sandbox"));

  let messageHandler;
  const openedCalls = [];
  const postedToIframe = [];
  const userActivation = { isActive: true };
  const iframeWindow = {
    postMessage: (msg, origin) => postedToIframe.push({ msg, origin }),
  };

  const context = vm.createContext({
    exports: {},
    axios: { create: () => ({}) },
    localStorage: { getItem: () => null },
    navigator: { userActivation },
    window: {
      location: new URL("https://dashboard.test/"),
      addEventListener: (name, handler) => {
        if (name === "message") messageHandler = handler;
      },
      open: (url, target, features) => {
        const handle = { opener: "parent" };
        openedCalls.push({ url, target, features, handle });
        return handle;
      },
      fetch: async () => new Response("{}", { status: 200 }),
    },
    DOMParser: class {},
    URL,
    Request,
    Headers,
    crypto: { randomUUID: () => "card-session" },
    ref,
    defineProps: () => ({ part: { id: "card-1", name: "map" } }),
    inject() {},
    watch() {},
    onMounted: (callback) => callback(),
    onBeforeUnmount() {},
    useI18n: () => ({ locale: ref("zh-CN") }),
    useModuleI18n: () => ({ tm: (key) => key }),
    useTheme: () => ({
      global: { current: ref({ dark: false, colors: {} }) },
    }),
    viewActionKey: Symbol(),
  });

  for (const path of [
    "../src/api/http.ts",
    "../src/utils/pluginI18n.js",
    "../src/utils/pluginExternalUrl.ts",
    "../src/components/chat/message_list_comps/PluginViewCard.vue",
  ]) {
    let source = readFileSync(new URL(path, import.meta.url), "utf8");
    if (path.endsWith(".vue")) {
      source = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
    }
    const ast = ts.createSourceFile(
      "source.ts",
      source,
      ts.ScriptTarget.Latest,
      true,
    );
    const code = ast.statements
      .filter((node) => !ts.isImportDeclaration(node))
      .map((node) => node.getText(ast))
      .join("\n");
    vm.runInContext(
      ts.transpile(code, {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
      }),
      context,
    );
  }

  vm.runInContext(
    "frame.value = iframeElement;",
    Object.assign(context, {
      iframeElement: markRaw({ contentWindow: iframeWindow }),
    }),
  );

  const sendRequest = (requestId, url, overrides = {}) =>
    messageHandler({
      source: iframeWindow,
      origin: "null",
      data: {
        channel: "astrbot-plugin-page",
        session: "card-session",
        kind: "request",
        requestId,
        action: "external:open",
        url,
      },
      ...overrides,
    });

  // Valid cross-origin https and different-port http URLs succeed with noopener,noreferrer.
  await sendRequest("req-1", "https://www.openstreetmap.org/copyright");
  assert.equal(openedCalls.length, 1);
  assert.equal(openedCalls[0].url, "https://www.openstreetmap.org/copyright");
  assert.equal(openedCalls[0].target, "_blank");
  assert.equal(openedCalls[0].features, "noopener,noreferrer");
  assert.equal(openedCalls[0].handle.opener, null);
  assert.deepEqual(JSON.parse(JSON.stringify(postedToIframe.at(-1).msg)), {
    channel: "astrbot-plugin-page",
    session: "card-session",
    kind: "response",
    requestId: "req-1",
    ok: true,
    data: { url: "https://www.openstreetmap.org/copyright" },
  });

  await sendRequest("req-2", "http://127.0.0.1:18765/");
  assert.equal(openedCalls.length, 2);
  assert.equal(openedCalls[1].url, "http://127.0.0.1:18765/");
  assert.equal(postedToIframe.at(-1).msg.ok, true);

  // Same-origin (including default port), relative, non-http(s), credentials, and control chars are rejected.
  const rejectedUrls = [
    "https://dashboard.test/api/v1/plugins/evil/views/v/_t/tok/index.html",
    "https://dashboard.test:443/#/settings",
    "/api/v1/plugins/evil/views/v/_t/tok/",
    "./index.html",
    "//example.com/path",
    "javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "blob:https://dashboard.test/1234",
    "file:///etc/passwd",
    "about:blank",
    "https://dashboard.test@evil.example/",
    "https://example.com/\nheader",
    "",
  ];
  for (const [index, badUrl] of rejectedUrls.entries()) {
    await sendRequest(`bad-${index}`, badUrl);
    const response = postedToIframe.at(-1).msg;
    assert.equal(response.ok, false, `expected rejection for ${badUrl}`);
    assert.equal(response.error.code, "INVALID_EXTERNAL_URL");
  }
  assert.equal(openedCalls.length, 2);

  // Missing user activation rejects even valid cross-origin URLs.
  userActivation.isActive = false;
  await sendRequest("no-gesture", "https://en.wikipedia.org/wiki/Tokyo");
  assert.equal(openedCalls.length, 2);
  assert.equal(postedToIframe.at(-1).msg.ok, false);
  assert.equal(postedToIframe.at(-1).msg.error.code, "USER_ACTIVATION_REQUIRED");

  // Wrong session or wrong message source is ignored completely.
  userActivation.isActive = true;
  const responsesBeforeSpoof = postedToIframe.length;
  await sendRequest("wrong-session", "https://example.org/", {
    data: {
      channel: "astrbot-plugin-page",
      session: "forged",
      kind: "request",
      requestId: "wrong-session",
      action: "external:open",
      url: "https://example.org/",
    },
  });
  await sendRequest("wrong-source", "https://example.org/", { source: {} });
  assert.equal(openedCalls.length, 2);
  assert.equal(postedToIframe.length, responsesBeforeSpoof);
});

test("PluginViewFrame handles external:open securely without relaxing iframe sandbox", async () => {
  let messageHandler;
  const openedCalls = [];
  const postedToIframe = [];
  const userActivation = { isActive: true };
  const iframeWindow = {
    postMessage: (msg, origin) => postedToIframe.push({ msg, origin }),
  };

  const context = vm.createContext({
    exports: {},
    axios: {
      create: () => ({}),
      get: async () => ({ data: {} }),
      post: async () => ({ data: {} }),
    },
    localStorage: { getItem: () => null },
    navigator: { userActivation },
    window: {
      location: new URL("http://127.0.0.1:6185/"),
      addEventListener: (name, handler) => {
        if (name === "message") messageHandler = handler;
      },
      removeEventListener() {},
      open: (url, target, features) => {
        openedCalls.push({ url, target, features });
        return null;
      },
      fetch: async () => new Response("{}", { status: 200 }),
    },
    URL,
    Request,
    Headers,
    computed,
    inject: () => undefined,
    onBeforeUnmount() {},
    onMounted: (callback) => callback(),
    ref,
    toRaw,
    watch() {},
    useTheme: () => ({
      global: { current: ref({ dark: false, colors: {} }) },
    }),
    pluginApi: {
      get: async () => ({ data: { data: null } }),
      page: async () => ({ data: { data: null } }),
    },
    useModuleI18n: () => ({ tm: (key) => key }),
    usePluginI18n: () => ({
      locale: ref("zh-CN"),
      pluginName: () => "map_companion",
      pluginViewTitle: () => "Map",
    }),
    workbenchChatKey: Symbol(),
    defineProps: () => ({
      pluginId: "map_companion",
      viewName: "map",
      target: "plugin_page",
      sessionId: "",
    }),
    defineEmits: () => () => {},
  });

  for (const path of [
    "../src/api/http.ts",
    "../src/utils/pluginExternalUrl.ts",
    "../src/components/plugins/PluginViewFrame.vue",
  ]) {
    let source = readFileSync(new URL(path, import.meta.url), "utf8");
    if (path.endsWith(".vue")) {
      source = source.match(/<script setup>([\s\S]*?)<\/script>/)[1];
    }
    const ast = ts.createSourceFile(
      "source.ts",
      source,
      ts.ScriptTarget.Latest,
      true,
    );
    const code = ast.statements
      .filter((node) => !ts.isImportDeclaration(node))
      .map((node) => node.getText(ast))
      .join("\n");
    vm.runInContext(
      ts.transpile(code, {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
      }),
      context,
    );
  }

  vm.runInContext(
    "iframeRef.value = iframeElement;",
    Object.assign(context, {
      iframeElement: markRaw({ contentWindow: iframeWindow }),
    }),
  );

  const sendRequest = (requestId, url) =>
    messageHandler({
      source: iframeWindow,
      origin: "null",
      data: {
        channel: "astrbot-plugin-page",
        kind: "request",
        requestId,
        action: "external:open",
        url,
      },
    });

  // Cross-origin standalone port succeeds.
  sendRequest("f-1", "http://127.0.0.1:18765/");
  assert.equal(openedCalls.length, 1);
  assert.deepEqual(openedCalls[0], {
    url: "http://127.0.0.1:18765/",
    target: "_blank",
    features: "noopener,noreferrer",
  });
  assert.deepEqual(JSON.parse(JSON.stringify(postedToIframe.at(-1).msg)), {
    channel: "astrbot-plugin-page",
    kind: "response",
    requestId: "f-1",
    ok: true,
    data: { url: "http://127.0.0.1:18765/" },
  });

  // Same-origin Dashboard URL is rejected with structured error code.
  sendRequest("f-2", "http://127.0.0.1:6185/api/v1/plugins/p/views/v/_t/t/");
  assert.equal(openedCalls.length, 1);
  assert.equal(postedToIframe.at(-1).msg.ok, false);
  assert.equal(postedToIframe.at(-1).msg.error.code, "INVALID_EXTERNAL_URL");

  // Inactive user gesture is rejected with USER_ACTIVATION_REQUIRED.
  userActivation.isActive = false;
  sendRequest("f-3", "https://en.wikipedia.org/wiki/Kyoto");
  assert.equal(openedCalls.length, 1);
  assert.equal(postedToIframe.at(-1).msg.ok, false);
  assert.equal(
    postedToIframe.at(-1).msg.error.code,
    "USER_ACTIVATION_REQUIRED",
  );
});
