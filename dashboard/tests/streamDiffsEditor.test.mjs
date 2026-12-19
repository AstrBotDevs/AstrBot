import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("StreamDiffsEditor uses an unlimited line length for syntax highlighting", () => {
  const source = readFileSync(
    new URL("../src/components/shared/StreamDiffsEditor.vue", import.meta.url),
    "utf8",
  );
  const limit = source.match(/^\s*tokenizeMaxLineLength:\s*([^,\n]+),/m)?.[1];
  assert.equal(limit, "Number.POSITIVE_INFINITY");
});
