import assert from "node:assert/strict";
import { test } from "node:test";

import {
  compareVersions,
  detectReleaseRisk,
  getDowngradeHazards,
  getSwitchDirection,
} from "../src/utils/releaseRisk.mjs";

test("compareVersions follows semver precedence", () => {
  assert.equal(compareVersions("v4.30.0-beta.2", "v4.30.0-beta.10"), -1);
  assert.equal(compareVersions("v4.30.0", "v4.30.0-beta.2"), 1);
  assert.equal(compareVersions("v4.30.0", "4.30.0"), 0);
  assert.equal(compareVersions("v4.29.4", "v4.30.0-beta.1"), -1);
  assert.equal(compareVersions("release-abc", "v4.30.0"), null);
});

test("getSwitchDirection reports upgrade, downgrade and reinstall", () => {
  assert.equal(getSwitchDirection("v4.29.4", "v4.30.0-beta.2"), "upgrade");
  assert.equal(getSwitchDirection("v4.29.4", "v4.29.3"), "downgrade");
  assert.equal(getSwitchDirection("v4.29.4", "v4.29.4"), "reinstall");
  assert.equal(getSwitchDirection("unknown", "v4.29.4"), "unknown");
});

test("detectReleaseRisk flags compatibility sections with migrations", () => {
  const body = [
    "## [4.30.0-beta.2]",
    "",
    "**升级前请备份数据与配置。**",
    "",
    "#### 兼容性与升级说明",
    "",
    "- 旧配置键会在加载时删除。",
    "- 交互视图 API 迁至 `astrbot.api.interactive_ui`。",
    "",
    "#### 新增与优化",
    "",
    "- 普通新功能。",
  ].join("\n");

  const risk = detectReleaseRisk(body, "zh-CN");
  assert.equal(risk.major, true);
  assert.deepEqual(risk.flags, ["compatibility"]);
  assert.deepEqual(risk.notes, [
    "旧配置键会在加载时删除。",
    "交互视图 API 迁至 astrbot.api.interactive_ui。",
  ]);
});

test("detectReleaseRisk reads breaking keywords inside compatibility sections", () => {
  const body = [
    "#### 兼容性与升级说明",
    "",
    "- 破坏性变更：移除 profile 的旧字段。",
    "",
    "#### 修复",
    "",
    "- 修复一个显示问题。",
  ].join("\n");

  const risk = detectReleaseRisk(body, "zh-CN");
  assert.deepEqual(risk.flags, ["breaking"]);
});

test("detectReleaseRisk ignores breaking keywords outside compatibility sections", () => {
  const body = [
    "#### 兼容性与升级说明",
    "",
    "- 调用旧接口时提示迁移。",
    "",
    "#### 修复",
    "",
    "- 修复一个破坏性变更导致的崩溃。",
  ].join("\n");

  const risk = detectReleaseRisk(body, "zh-CN");
  assert.deepEqual(risk.flags, ["migration"]);
});

test("detectReleaseRisk prefers the section matching the dashboard locale", () => {
  const body = [
    "#### 兼容性与升级说明",
    "",
    "- 中文说明：需要迁移。",
    "",
    "#### Compatibility and upgrade notes",
    "",
    "- English note: database migration required.",
  ].join("\n");

  assert.deepEqual(detectReleaseRisk(body, "en-US").notes, [
    "English note: database migration required.",
  ]);
  assert.deepEqual(detectReleaseRisk(body, "zh-CN").notes, ["中文说明：需要迁移。"]);
});

test("detectReleaseRisk leaves routine releases unguarded", () => {
  const body = [
    "## [4.29.4]",
    "",
    "#### 修复",
    "",
    "- 修复一个显示问题。",
  ].join("\n");

  const risk = detectReleaseRisk(body, "zh-CN");
  assert.equal(risk.major, false);
  assert.deepEqual(risk.flags, []);
  assert.deepEqual(risk.notes, []);
});

test("getDowngradeHazards finds breaking releases above the target", () => {
  const feed = [
    {
      tag_name: "v4.30.0-beta.2",
      body: "#### 兼容性与升级说明\n\n- 旧配置键会在加载时删除。\n",
    },
    {
      tag_name: "v4.30.0-beta.1",
      body: "**升级前请备份数据与配置；回退旧版需同时恢复升级前备份。**",
    },
    { tag_name: "v4.29.4", body: "#### 修复\n\n- 修复一个显示问题。\n" },
    { tag_name: "v4.29.3", body: "#### 修复\n\n- 修复另一个问题。\n" },
  ];

  const downgrade = getDowngradeHazards(
    "v4.30.0-beta.2",
    "v4.29.4",
    feed,
    "zh-CN",
  );
  assert.equal(downgrade.complete, true);
  assert.deepEqual(
    downgrade.hazards.map((hazard) => hazard.tag),
    ["v4.30.0-beta.2", "v4.30.0-beta.1"],
  );

  const patchRollback = getDowngradeHazards(
    "v4.29.4",
    "v4.29.3",
    feed,
    "zh-CN",
  );
  assert.equal(patchRollback.complete, true);
  assert.deepEqual(patchRollback.hazards, []);
});

test("getDowngradeHazards reports an incomplete range for unknown targets", () => {
  const result = getDowngradeHazards(
    "v4.30.0-beta.2",
    "v4.19.0",
    [{ tag_name: "v4.30.0-beta.2", body: "#### 兼容性与升级说明\n\n- 迁移。\n" }],
    "zh-CN",
  );
  assert.equal(result.complete, false);
});

