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
