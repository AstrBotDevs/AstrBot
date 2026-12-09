import assert from "node:assert/strict";
import test from "node:test";

import {
  getPluginConfigDefaultValue,
  getTemplateDefaults,
  getTemplateEntryDefaults,
  getTemplateItemDefault,
  isPluginConfigValueModified,
} from "../src/utils/pluginConfigDefaults.mjs";

test("detects values that differ from an explicit plugin default", () => {
  const metadata = {
    type: "dict",
    default: { enabled: true, labels: ["alpha", "beta"] },
  };

  assert.equal(
    isPluginConfigValueModified(
      { labels: ["alpha", "beta"], enabled: true },
      metadata,
    ),
    false,
  );
  assert.equal(
    isPluginConfigValueModified(
      { enabled: false, labels: ["alpha", "beta"] },
      metadata,
    ),
    true,
  );
});

test("uses the same implicit defaults as the backend schema parser", () => {
  const defaults = {
    int: 0,
    float: 0,
    bool: false,
    string: "",
    text: "",
    list: [],
    file: [],
    object: {},
    template_list: [],
    dict: {},
  };

  for (const [type, value] of Object.entries(defaults)) {
    assert.equal(isPluginConfigValueModified(value, { type }), false);
  }
  assert.equal(
    isPluginConfigValueModified("changed", { type: "string" }),
    true,
  );
  assert.equal(isPluginConfigValueModified(null, { type: "unknown" }), false);
});

test("returns an independent copy of collection defaults", () => {
  const metadata = {
    type: "list",
    default: [{ name: "alpha", values: [1, 2] }],
  };

  const restored = getPluginConfigDefaultValue(metadata);
  restored[0].values.push(3);

  assert.deepEqual(metadata.default, [{ name: "alpha", values: [1, 2] }]);
});

test("builds a template entry default with its template identity key", () => {
  const template = {
    items: {
      keyword: { type: "string", default: "help" },
      reply: { type: "text" },
      flags: { type: "list", default: ["alpha"] },
      advanced: { type: "object", items: { retries: { type: "int" } } },
    },
  };

  assert.deepEqual(getTemplateEntryDefaults(template, "keyword-rule"), {
    __template_key: "keyword-rule",
    keyword: "help",
    reply: "",
    flags: ["alpha"],
    advanced: { retries: 0 },
  });
  assert.deepEqual(getTemplateDefaults(undefined), {});
});

test("template entry defaults are isolated per entry and from the schema", () => {
  const template = {
    items: {
      tags: { type: "list", default: ["alpha"] },
      nested: { type: "object", items: { values: { type: "list" } } },
      plain: { type: "list" },
    },
  };

  const first = getTemplateEntryDefaults(template, "rule");
  const second = getTemplateEntryDefaults(template, "rule");
  first.tags.push("beta");
  first.nested.values.push("x");
  first.plain.push("y");

  assert.deepEqual(second, {
    __template_key: "rule",
    tags: ["alpha"],
    nested: { values: [] },
    plain: [],
  });
  assert.deepEqual(template.items.tags.default, ["alpha"]);
});

test("template entries that only reorder keys are still at their defaults", () => {
  const template = {
    items: {
      keyword: { type: "string", default: "help" },
      times: { type: "int", default: 3 },
    },
  };
  const defaultEntry = getTemplateEntryDefaults(template, "rule");
  const reordered = {
    times: 3,
    __template_key: "rule",
    keyword: "help",
  };

  assert.equal(
    isPluginConfigValueModified(reordered, { default: defaultEntry }),
    false,
  );
  assert.equal(
    isPluginConfigValueModified(
      { ...reordered, times: 4 },
      { default: defaultEntry },
    ),
    true,
  );
});

test("an object item with an explicit default keeps that default", () => {
  const explicit = { type: "object", default: { a: 1 }, items: { b: { type: "int" } } };
  const derived = { type: "object", items: { b: { type: "int" } } };

  assert.deepEqual(getTemplateItemDefault(explicit), { a: 1 });
  assert.deepEqual(getTemplateItemDefault(derived), { b: 0 });

  const template = { items: { rule: explicit } };
  assert.deepEqual(getTemplateEntryDefaults(template, "t"), {
    __template_key: "t",
    rule: { a: 1 },
  });
});

test("a template file item without a default restores to an empty list", () => {
  assert.deepEqual(getTemplateItemDefault({ type: "file" }), []);
  assert.deepEqual(
    getTemplateEntryDefaults({ items: { attachment: { type: "file" } } }, "t"),
    { __template_key: "t", attachment: [] },
  );
});

test("an empty list still differs from a non-empty field default", () => {
  assert.equal(
    isPluginConfigValueModified([], { type: "template_list", default: [{ a: 1 }] }),
    true,
  );
  assert.equal(
    isPluginConfigValueModified([], { type: "template_list", default: [] }),
    false,
  );
});
