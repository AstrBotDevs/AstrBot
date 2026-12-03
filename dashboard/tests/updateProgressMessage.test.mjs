import assert from "node:assert/strict";
import test from "node:test";
import en from "../src/i18n/locales/en-US/core/header.json" with { type: "json" };
import ja from "../src/i18n/locales/ja-JP/core/header.json" with { type: "json" };
import ru from "../src/i18n/locales/ru-RU/core/header.json" with { type: "json" };
import zh from "../src/i18n/locales/zh-CN/core/header.json" with { type: "json" };
import { getUpdateProgressMessage } from "../src/utils/updateProgressMessage.ts";

const failure = { status: "error", stage: "preparing", message: "Server fallback" };

for (const [locale, header] of Object.entries({ en, ja, ru, zh })) {
  test(`renders localized package-manager instructions for ${locale}`, () => {
    const t = (key) => key.split(".").reduce((value, part) => value[part], { core: { header } });
    const message = getUpdateProgressMessage({ ...failure, error_code: "cli_update_required" }, t);
    assert.ok(message.includes("uv tool upgrade astrbot"));
    assert.ok(message.includes("python -m pip install --upgrade astrbot"));
    assert.ok(t("core.header.updateDialog.progress.cliUpdateGuide"));
  });
}

test("does not mislabel ordinary update errors or require an error code from older servers", () => {
  const t = (key) => key;
  assert.equal(getUpdateProgressMessage(failure, t), failure.message);
  assert.equal(
    getUpdateProgressMessage({ ...failure, error_code: "other", message: "" }, t),
    "core.header.updateDialog.progress.failed",
  );
});
