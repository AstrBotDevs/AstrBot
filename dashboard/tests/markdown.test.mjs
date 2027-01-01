import assert from "node:assert/strict";
import test from "node:test";
import { getMarkdown, parseMarkdownToStructure } from "markstream-vue";

import {
  createMarkdownParseOptions,
  prepareMarkdownSource,
} from "../src/utils/markdown.ts";

test("resolve both URLs of a Markdown badge inside an HTML block", () => {
  const options = { baseUrl: "https://github.com/owner/plugin" };
  const source = [
    '<div align="center">',
    "",
    "[![Release](./badge.png)](./CHANGELOG.md)",
    "",
    "</div>",
  ].join("\n");
  const [block] = parseMarkdownToStructure(
    prepareMarkdownSource(source, options),
    getMarkdown(),
    { ...createMarkdownParseOptions(options), final: true },
  );

  const badge = block.children[0].children[0];
  assert.equal(
    badge.href,
    "https://github.com/owner/plugin/blob/HEAD/CHANGELOG.md",
  );
  assert.equal(
    badge.children[0].src,
    "https://raw.githubusercontent.com/owner/plugin/HEAD/badge.png",
  );
});

test("resolve a badge inside an HTML block in a quote or list", () => {
  const options = { baseUrl: "https://github.com/owner/plugin" };
  const lines = [
    "<div>",
    "",
    "[![Release](./badge.png)](./notes.md)",
    "",
    "</div>",
  ];
  const [quote, list] = parseMarkdownToStructure(
    [
      ...lines.map((line) => `> ${line}`),
      "",
      ...lines.map((line, index) => (index ? "  " : "- ") + line),
    ].join("\n"),
    getMarkdown(),
    { ...createMarkdownParseOptions(options), final: true },
  );

  for (const block of [quote.children[0], list.items[0].children[0]]) {
    const badge = block.children[0].children[0];
    assert.equal(
      badge.href,
      "https://github.com/owner/plugin/blob/HEAD/notes.md",
    );
    assert.equal(
      badge.children[0].src,
      "https://raw.githubusercontent.com/owner/plugin/HEAD/badge.png",
    );
  }
});

test("HTTPS-only documents keep link contents but drop rejected targets", () => {
  const options = { httpsOnly: true };
  const line =
    "[**Note**](http://example.org)![bad](http://example.org/x)[OK](#ok)";
  const [plain, block] = parseMarkdownToStructure(
    `${line}\n\n<div>\n\n${line}\n\n</div>`,
    getMarkdown(),
    { ...createMarkdownParseOptions(options), final: true },
  );

  for (const paragraph of [plain, block.children[0]]) {
    const { children } = paragraph;
    assert.deepEqual(
      children.map((node) => node.type),
      ["strong", "link"],
    );
    assert.equal(children[0].children[0].content, "Note");
    assert.equal(children[1].href, "#ok");
  }
});
