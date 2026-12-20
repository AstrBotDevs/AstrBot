import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const dashboard = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);
const localesDir = path.join(dashboard, "src", "i18n", "locales");

test("locale directories, loaders, and switcher options stay aligned", () => {
  const directoryLocales = fs
    .readdirSync(localesDir, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => entry.name)
    .sort();

  const translationsSource = fs.readFileSync(
    path.join(dashboard, "src", "i18n", "translations.ts"),
    "utf8",
  );
  const loaderBlock =
    translationsSource.match(
      /export const localeLoaders\s*=\s*\{([\s\S]*?)\}\s*as const;/,
    )?.[1] ?? "";
  const loaderLocales = [
    ...loaderBlock.matchAll(/['"]([^'"]+)['"]\s*:/g),
  ]
    .map((match) => match[1])
    .sort();

  const composablesSource = fs.readFileSync(
    path.join(dashboard, "src", "i18n", "composables.ts"),
    "utf8",
  );
  const languageInfoBlock =
    composablesSource.match(
      /const LOCALE_LANGUAGE_INFO[^=]*=\s*\{([\s\S]*?)\};/,
    )?.[1] ?? "";
  const optionLocales = [
    ...languageInfoBlock.matchAll(/['"]([^'"]+)['"]\s*:/g),
  ]
    .map((match) => match[1])
    .sort();

  assert.deepEqual(directoryLocales, loaderLocales);
  assert.deepEqual(loaderLocales, optionLocales);
  assert.match(composablesSource, /SUPPORTED_LOCALES\.map/);
  assert.match(composablesSource, /SUPPORTED_LOCALES as readonly string\[\]\)\.includes/);
});
