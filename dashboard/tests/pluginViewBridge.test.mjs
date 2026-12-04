import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(
  new URL("../../astrbot/dashboard/plugin_page_bridge.js", import.meta.url),
  "utf8",
);

function setupBridge(target = "chat_message") {
  const sent = [];
  const styles = new Map();
  const attributes = new Map();
  let receive;
  let clickHandler;
  let resize;
  let bodyHeight = 410;
  let uuid = 0;
  let baseTarget = "";
  const parent = { postMessage: (message) => sent.push(message) };
  const body = { getBoundingClientRect: () => ({ height: bodyHeight }) };
  const document = {
    readyState: "complete",
    body,
    addEventListener: (name, handler) => {
      if (name === "click") clickHandler = handler;
    },
    querySelector: (selector) =>
      selector === "base[target]" && baseTarget
        ? { getAttribute: (attr) => (attr === "target" ? baseTarget : null) }
        : null,
    documentElement: {
      setAttribute: (key, value) => attributes.set(key, value),
      style: { setProperty: (key, value) => styles.set(key, value) },
    },
  };
  const window = {
    location: { origin: "null" },
    parent,
    document,
    getComputedStyle: () => ({ marginTop: "0px", marginBottom: "8px" }),
    addEventListener: (_name, handler) => {
      receive = handler;
    },
    ResizeObserver: class {
      constructor(callback) {
        resize = callback;
      }
      observe(element) {
        assert.equal(element, body);
      }
    },
  };
  vm.runInNewContext(source, {
    window,
    document,
    URL,
    structuredClone,
    console,
    crypto: { randomUUID: () => `click-${++uuid}` },
  });
  const context = {
    target,
    locale: "en-US",
    isDark: false,
    themeColors: {
      primary: "#336699",
      primaryText: "#111111",
      border: "#dddddd",
    },
    ...(target !== "plugin_page"
      ? { view: { id: "reading", revision: 1, data: { count: 0 } } }
      : {}),
  };
  return {
    bridge: window.AstrBotPluginView,
    window,
    parent,
    context,
    styles,
    attributes,
    sent,
    deliver(message, origin = "https://dashboard.test", sender = parent) {
      receive({
        source: sender,
        origin,
        data: {
          channel: "astrbot-plugin-page",
          ...(target !== "plugin_page" ? { session: "host-session" } : {}),
          ...message,
        },
      });
    },
    resize(height) {
      bodyHeight = height;
      resize();
    },
    setBaseTarget(value) {
      baseTarget = value;
    },
    clickLink(attrs, eventOverrides = {}) {
      let prevented = false;
      const anchor = {
        nodeType: 1,
        tagName: "A",
        getAttribute: (name) => (name in attrs ? attrs[name] : null),
        hasAttribute: (name) => name in attrs && attrs[name] !== null,
        closest: (selector) => (selector === "a[href]" && attrs.href ? anchor : null),
      };
      const event = {
        isTrusted: true,
        button: 0,
        altKey: false,
        ctrlKey: false,
        metaKey: false,
        shiftKey: false,
        target: anchor,
        composedPath: () => [anchor],
        get defaultPrevented() {
          return prevented;
        },
        preventDefault() {
          prevented = true;
        },
        ...eventOverrides,
      };
      clickHandler(event);
      return { prevented };
    },
  };
}

for (const target of ["chat_message", "chat_workbench", "chat_workbench_with_launcher", "plugin_page"]) {
  test(`${target} shares context, automatic CSS tokens, and live theme updates`, async () => {
    const env = setupBridge(target);
    assert.equal(env.sent[0].kind, "ready");
    assert.equal(env.window.AstrBotPluginPage, env.bridge);
    assert.equal(env.window.astrbot, undefined);
    const ready = env.bridge.ready();
    env.deliver({ kind: "context", context: env.context });
    assert.equal((await ready).target, target);
    const revisions = [];
    if (target !== "plugin_page") {
      env.bridge.view.subscribe((view) => revisions.push(view.revision));
    }
    assert.equal(env.attributes.get("data-theme"), "light");
    assert.equal(env.styles.get("color-scheme"), "light");
    assert.equal(env.styles.get("--astrbot-color-primary"), "#336699");
    assert.equal(env.styles.get("--astrbot-color-text"), "#111111");
    assert.equal(env.styles.get("background"), undefined);
    const changes = [];
    const off = env.bridge.onContext((context) => changes.push(context.isDark));
    env.deliver({
      kind: "context",
      context: {
        isDark: true,
        themeColors: {
          primary: "#99bbdd",
          primaryText: "#eeeeee",
          border: "#333333",
          background: "#161616",
          surface: "#242424",
          "on-primary": "#000000",
        },
      },
    });
    assert.deepEqual(changes, [false, true]);
    assert.equal(env.attributes.get("data-theme"), "dark");
    assert.equal(env.styles.get("color-scheme"), "dark");
    assert.equal(env.styles.get("--astrbot-color-primary"), "#99bbdd");
    assert.equal(env.styles.get("--astrbot-color-text"), "#eeeeee");
    assert.equal(env.styles.get("--astrbot-color-background"), "#161616");
    assert.equal(env.styles.get("--astrbot-color-border"), "#333333");
    // A custom palette can change without changing light/dark mode.
    env.deliver({
      kind: "context",
      context: { themeColors: { primary: "#aabbcc" } },
    });
    assert.equal(env.styles.get("--astrbot-color-primary"), "#aabbcc");
    assert.equal(env.styles.get("--astrbot-color-text"), "#e8eaed");
    off();
    env.deliver({ kind: "context", context: { isDark: false } });
    assert.equal(env.styles.get("color-scheme"), "light");
    assert.deepEqual(changes, [false, true, true]);
    assert.deepEqual(revisions, target !== "plugin_page" ? [1] : []);
  });
}

test("chat actions use the shared request protocol and apply snapshots before settling", async () => {
  const env = setupBridge();
  env.deliver({ kind: "context", context: env.context });
  await env.bridge.ready();
  const revisions = [];
  env.bridge.view.subscribe((view) => {
    revisions.push(view.revision);
    view.data.count = 999;
  });
  assert.equal(env.bridge.getContext().view.data.count, 0);
  const pending = env.bridge.view.action("demo:increment", { amount: 1 });
  await Promise.resolve();
  const request = env.sent.at(-1);
  assert.equal(request.action, "view:action");
  assert.equal(request.input.expected_revision, 1);
  assert.equal(request.session, "host-session");
  await assert.rejects(env.bridge.view.action("demo:increment"), {
    code: "ACTION_IN_PROGRESS",
  });
  for (const delivery of [
    () =>
      env.deliver(
        {
          kind: "response",
          requestId: request.requestId,
          ok: true,
          snapshot: { revision: 99, data: {} },
        },
        "https://evil.test",
      ),
    () =>
      env.deliver(
        { kind: "response", requestId: request.requestId, ok: true },
        "https://dashboard.test",
        {},
      ),
    () =>
      env.deliver({
        kind: "response",
        session: "wrong",
        requestId: request.requestId,
        ok: true,
      }),
  ])
    delivery();
  assert.deepEqual(revisions, [1]);
  env.deliver({
    kind: "response",
    requestId: request.requestId,
    ok: true,
    snapshot: { id: "reading", revision: 2, data: { count: 1 } },
  });
  await pending;
  assert.deepEqual(revisions, [1, 2]);
  env.deliver({
    kind: "context",
    context: { view: env.context.view, isDark: true },
  });
  assert.deepEqual(revisions, [1, 2]);
  assert.equal(env.attributes.get("data-theme"), "dark");
  const conflict = env.bridge.view.action("demo:increment");
  await Promise.resolve();
  env.deliver({
    kind: "response",
    requestId: env.sent.at(-1).requestId,
    ok: false,
    snapshot: { id: "reading", revision: 3, data: { count: 2 } },
    error: { code: "REVISION_CONFLICT", message: "Reloaded" },
  });
  await assert.rejects(conflict, { code: "REVISION_CONFLICT" });
  assert.deepEqual(revisions, [1, 2, 3]);
  await assert.rejects(env.bridge.apiGet("private"), {
    code: "UNSUPPORTED_CAPABILITY",
  });
});

test("existing plugin APIs, SSE, alias, and bootstrap context remain supported", async () => {
  const env = setupBridge("plugin_page");
  env.bridge.__setInitialContext(env.context);
  assert.equal((await env.bridge.ready()).target, "plugin_page");
  env.deliver({ kind: "context", context: env.context });
  const result = env.bridge.apiPost("settings/save", { enabled: true });
  assert.equal(env.sent.at(-1).action, "api:post");
  env.deliver({
    kind: "response",
    requestId: env.sent.at(-1).requestId,
    ok: true,
    data: { saved: true },
  });
  assert.equal((await result).saved, true);
  const failed = env.bridge.apiGet("fail");
  env.deliver({
    kind: "response",
    requestId: env.sent.at(-1).requestId,
    ok: false,
    error: "Old host error",
  });
  await assert.rejects(failed, { message: "Old host error" });
  const events = [];
  const subscription = env.bridge.subscribeSSE("events", {
    onMessage: (event) => events.push(event.parsed),
  });
  const request = env.sent.at(-1);
  env.deliver({ kind: "response", requestId: request.requestId, ok: true });
  const subscriptionId = await subscription;
  env.deliver({ kind: "sse_message", subscriptionId, data: '{"count":1}' });
  assert.deepEqual(JSON.parse(JSON.stringify(events)), [{ count: 1 }]);
  await assert.rejects(env.bridge.view.action("demo:increment"), {
    code: "UNSUPPORTED_CAPABILITY",
  });
});

test("chat views report growth and shrinkage without duplicate resize messages", async () => {
  const env = setupBridge();
  env.deliver({ kind: "context", context: env.context });
  await env.bridge.ready();
  env.resize(410);
  env.resize(410);
  env.resize(560);
  env.resize(200);
  assert.deepEqual(
    env.sent
      .filter((message) => message.kind === "resize")
      .map((message) => message.height),
    [418, 568, 208],
  );
});


test("launcher views receive session changes and use plugin APIs without a message snapshot", async () => {
  const harness = setupBridge("plugin_page");
  harness.context.target = "chat_workbench_with_launcher";
  harness.context.sessionId = "session-one";
  harness.deliver({kind: "context", context: harness.context});
  await harness.bridge.ready();
  assert.equal(harness.bridge.getContext().sessionId, "session-one");
  const result = harness.bridge.apiGet("usage", {session_id: "session-one"});
  const request = harness.sent.at(-1);
  assert.equal(request.action, "api:get");
  harness.deliver({kind: "response", requestId: request.requestId, ok: true, data: {count: 1}});
  assert.equal((await result).count, 1);
  await assert.rejects(harness.bridge.view.action("run"), {code: "UNSUPPORTED_CAPABILITY"});
  harness.deliver({kind: "context", context: {sessionId: "session-two"}});
  assert.equal(harness.bridge.getContext().sessionId, "session-two");
});


test("with-launcher views use actions only when opened with a message snapshot", async () => {
  const message = setupBridge("chat_workbench_with_launcher");
  message.deliver({ kind: "context", context: message.context });
  await message.bridge.ready();
  const action = message.bridge.view.action("demo:increment", { amount: 1 });
  await Promise.resolve();
  const request = message.sent.at(-1);
  assert.equal(request.action, "view:action");
  message.deliver({ kind: "response", requestId: request.requestId, ok: true });
  await action;
  await assert.rejects(message.bridge.apiGet("usage"), { code: "UNSUPPORTED_CAPABILITY" });
  await assert.rejects(message.bridge.chat.send("hello"), { code: "UNSUPPORTED_CAPABILITY" });

  const resident = setupBridge("plugin_page");
  resident.context.target = "chat_workbench_with_launcher";
  resident.context.sessionId = "session-one";
  resident.deliver({ kind: "context", context: resident.context });
  await resident.bridge.ready();
  for (const method of ["fill", "send"]) {
    const result = resident.bridge.chat[method]("hello");
    await Promise.resolve();
    const request = resident.sent.at(-1);
    assert.equal(request.action, `chat:${method}`);
    assert.equal(request.sessionId, "session-one");
    resident.deliver({ kind: "response", requestId: request.requestId, ok: true, data: {sessionId: "session-one"} });
    assert.equal((await result).sessionId, "session-one");
  }
});

test("openExternal works across all plugin view targets and delegates trusted external anchor clicks", async () => {
  for (const target of [
    "plugin_page",
    "chat_message",
    "chat_workbench",
    "chat_workbench_with_launcher",
  ]) {
    const env = setupBridge(target);
    env.deliver({ kind: "context", context: env.context });
    await env.bridge.ready();

    await assert.rejects(env.bridge.openExternal(""), {
      code: "INVALID_EXTERNAL_URL",
    });
    await assert.rejects(env.bridge.openExternal(null), {
      code: "INVALID_EXTERNAL_URL",
    });

    const pending = env.bridge.openExternal("https://docs.astrbot.app/");
    const request = env.sent.at(-1);
    assert.equal(request.action, "external:open");
    assert.equal(request.url, "https://docs.astrbot.app/");
    env.deliver({
      kind: "response",
      requestId: request.requestId,
      ok: true,
      data: { url: "https://docs.astrbot.app/" },
    });
    assert.deepEqual(await pending, { url: "https://docs.astrbot.app/" });

    const countBefore = env.sent.length;
    const wiki = env.clickLink({
      href: "https://en.wikipedia.org/wiki/Tokyo",
      target: "_blank",
    });
    assert.equal(wiki.prevented, true);
    assert.equal(env.sent.length, countBefore + 1);
    assert.equal(env.sent.at(-1).action, "external:open");
    assert.equal(env.sent.at(-1).url, "https://en.wikipedia.org/wiki/Tokyo");
    env.deliver({
      kind: "response",
      requestId: env.sent.at(-1).requestId,
      ok: true,
      data: { url: "https://en.wikipedia.org/wiki/Tokyo" },
    });

    // Cross-origin standalone plugin server (different port) is also allowed.
    const standalone = env.clickLink({
      href: "http://127.0.0.1:18765/",
      target: "_blank",
    });
    assert.equal(standalone.prevented, true);
    assert.equal(env.sent.at(-1).url, "http://127.0.0.1:18765/");
    env.deliver({
      kind: "response",
      requestId: env.sent.at(-1).requestId,
      ok: true,
      data: { url: "http://127.0.0.1:18765/" },
    });

    // Ctrl+Click on an external link without target="_blank" opens externally.
    const ctrlOpen = env.clickLink(
      { href: "https://www.openstreetmap.org/copyright" },
      { ctrlKey: true },
    );
    assert.equal(ctrlOpen.prevented, true);
    assert.equal(
      env.sent.at(-1).url,
      "https://www.openstreetmap.org/copyright",
    );
    env.deliver({
      kind: "response",
      requestId: env.sent.at(-1).requestId,
      ok: true,
      data: { url: "https://www.openstreetmap.org/copyright" },
    });

    // <base target="_blank"> inheritance works unless overridden by target="_self".
    env.setBaseTarget("_blank");
    const baseOpen = env.clickLink({ href: "https://example.org/guide" });
    assert.equal(baseOpen.prevented, true);
    assert.equal(env.sent.at(-1).url, "https://example.org/guide");
    env.deliver({
      kind: "response",
      requestId: env.sent.at(-1).requestId,
      ok: true,
      data: { url: "https://example.org/guide" },
    });
    const sentAfterAllowed = env.sent.length;
    assert.equal(
      env.clickLink({ href: "https://example.org/self", target: "_self" })
        .prevented,
      false,
    );
    env.setBaseTarget("");

    // Unsafe, same-origin, relative, untrusted, download, or defaultPrevented clicks are never intercepted.
    for (const [attrs, overrides] of [
      [{ href: "https://dashboard.test/api/v1/plugins/p/views/v/_t/t/", target: "_blank" }, {}],
      [{ href: "./evil.html", target: "_blank" }, {}],
      [{ href: "/api/v1/auth/login", target: "_blank" }, {}],
      [{ href: "javascript:alert(1)", target: "_blank" }, {}],
      [{ href: "data:text/html,<script>alert(1)</script>", target: "_blank" }, {}],
      [{ href: "https://user:pass@example.com/", target: "_blank" }, {}],
      [{ href: "https://example.com/file.zip", target: "_blank", download: "" }, {}],
      [{ href: "https://example.com/in-frame" }, {}],
      [{ href: "https://example.com/spoofed", target: "_blank" }, { isTrusted: false }],
      [{ href: "https://example.com/handled", target: "_blank" }, { defaultPrevented: true }],
    ]) {
      const result = env.clickLink(attrs, overrides);
      assert.equal(
        result.prevented,
        false,
        `expected click not to be intercepted for ${JSON.stringify(attrs)}`,
      );
    }
    assert.equal(env.sent.length, sentAfterAllowed);
  }
});
