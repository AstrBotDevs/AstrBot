import assert from "node:assert/strict";
import test from "node:test";

import {
  loadMarketSources,
  readMarketSources,
  selectMarketSources,
} from "../src/views/extension/marketSources.mjs";

test("restore legacy selections and drop removed registries before fetching", () => {
  const sources = [{ url: "a" }, { url: "b" }];
  const storage = new Map([["selectedPluginSource", "b"]]);
  const read = () =>
    readMarketSources(sources, { getItem: (key) => storage.get(key) ?? null });
  assert.deepEqual(read(), ["b"]);
  storage.set(
    "selectedPluginSources",
    JSON.stringify(["b", "removed", null, "a"]),
  );
  assert.deepEqual(read(), [null, "a", "b"]);
  assert.deepEqual(selectMarketSources(sources, ["removed"]), [null]);
  assert.deepEqual(selectMarketSources(sources, []), [null]);
});

test("the first registry owns a duplicate even when it finishes last", async () => {
  const original = Object.freeze({
    market_plugin_id: "alice/news",
    name: "news",
    repo: "original",
  });
  const mirror = { ...original, repo: "mirror" };
  const other = { name: "news", market_plugin_id: "bob/news" };
  let finish;
  const first = new Promise((resolve) => {
    finish = resolve;
  });
  const requests = [];
  const loading = loadMarketSources([null, "custom"], async (url) => {
    requests.push(url);
    return url === null ? first : [mirror, other];
  });
  assert.deepEqual(requests, [null, "custom"]);
  finish([original]);
  const { plugins } = await loading;
  assert.deepEqual(plugins, [
    { ...original, registryUrls: [null, "custom"] },
    { ...other, registryUrls: ["custom"] },
  ]);
});

test("a failed registry leaves successful plugins tied to their own source", async () => {
  const { plugins, failed } = await loadMarketSources(
    [null, "a", "b"],
    async (url) => {
      if (!url) throw new Error("unavailable");
      return [{ repo: "shared" }, { repo: url }];
    },
  );
  assert.deepEqual(failed, [null]);
  assert.deepEqual(
    plugins.map((plugin) => plugin.registryUrls),
    [["a", "b"], ["a"], ["b"]],
  );
});
