import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const locale = { value: "en-US" };
const context = vm.createContext({ useI18n: () => ({ locale }) });

function load(path) {
  const source = readFileSync(new URL(path, import.meta.url), "utf8");
  vm.runInContext(
    source
      .replace(/^import .*;$/gm, "")
      .replace(/export function /g, "function "),
    context,
  );
}

load("../src/utils/pluginI18n.js");
load("../src/utils/pluginSidebarItems.js");
const { buildPluginViewItems, buildPluginViewGroups } = context;

const plugins = [
  {
    name: "astrbot_plugin_alpha",
    display_name: "Alpha",
    activated: true,
    pages: ["home", "settings"],
    views: [
      { name: "home", title: "Home" },
      { name: "settings", title: "Settings" },
    ],
    i18n: { "en-US": { views: { home: { title: "Alpha home" } } } },
  },
  {
    name: "astrbot_plugin_beta",
    display_name: "Beta",
    activated: true,
    pages: ["settings"],
    views: [{ name: "settings", title: "Settings" }],
  },
  {
    name: "astrbot_plugin_gamma",
    activated: true,
    pages: ["index"],
  },
  {
    name: "astrbot_plugin_disabled",
    display_name: "Disabled",
    activated: false,
    pages: ["hidden"],
  },
];

test("the flat sidebar lists every view of a plugin, not only its first one", () => {
  const items = buildPluginViewItems(plugins, "en-US");
  assert.deepEqual(
    items.children.map((item) => [item.to, item.title]),
    [
      ["/plugin-view/astrbot_plugin_alpha/home", "Alpha home"],
      ["/plugin-view/astrbot_plugin_alpha/settings", "Settings (Alpha)"],
      ["/plugin-view/astrbot_plugin_beta/settings", "Settings (Beta)"],
      ["/plugin-view/astrbot_plugin_gamma/index", "index"],
    ],
  );
});

test("grouping by plugin keeps one group per plugin with all of its views", () => {
  const groups = buildPluginViewGroups(plugins, "en-US");
  assert.deepEqual(
    groups.map((group) => [group.value, group.title, group.children.length]),
    [
      ["plugin:astrbot_plugin_alpha", "Alpha", 2],
      ["plugin:astrbot_plugin_beta", "Beta", 1],
      ["plugin:astrbot_plugin_gamma", "astrbot_plugin_gamma", 1],
    ],
  );
});

test("views that would share a label stay distinguishable", () => {
  const sameDisplayName = buildPluginViewItems(
    [
      {
        name: "astrbot_plugin_one",
        display_name: "Alpha",
        activated: true,
        pages: ["settings"],
        views: [{ name: "settings", title: "Settings" }],
      },
      {
        name: "astrbot_plugin_two",
        display_name: "Alpha",
        activated: true,
        pages: ["settings"],
        views: [{ name: "settings", title: "Settings" }],
      },
    ],
    "en-US",
  );
  assert.deepEqual(
    sameDisplayName.children.map((item) => item.title),
    ["Settings (Alpha)", "Settings (Alpha / settings)"],
  );

  const suffixCollision = buildPluginViewItems(
    [
      {
        name: "astrbot_plugin_one",
        display_name: "Alpha",
        activated: true,
        pages: ["settings", "legacy"],
        views: [
          { name: "settings", title: "Settings" },
          { name: "legacy", title: "Settings (Alpha)" },
        ],
      },
      {
        name: "astrbot_plugin_two",
        display_name: "Beta",
        activated: true,
        pages: ["settings"],
        views: [{ name: "settings", title: "Settings" }],
      },
    ],
    "en-US",
  );
  assert.deepEqual(
    suffixCollision.children.map((item) => item.title),
    [
      "Settings (Alpha)",
      "Settings (Alpha) [astrbot_plugin_one]",
      "Settings (Beta)",
    ],
  );
});

test("no active plugin with views yields no sidebar entries", () => {
  assert.equal(
    buildPluginViewItems(
      [{ name: "astrbot_plugin_disabled", activated: false, pages: ["x"] }],
      "en-US",
    ),
    null,
  );
  assert.deepEqual(buildPluginViewGroups([], "en-US"), []);
});
