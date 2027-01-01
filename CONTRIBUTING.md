# CONTRIBUTING

> Agent-facing rules — commands, code style, testing constraints: see [AGENTS.md](AGENTS.md).
> Where this file and `AGENTS.md` disagree, `AGENTS.md` is authoritative.

## 贡献指南

首先，感谢您花时间做出贡献！❤️

所有类型的贡献都受到鼓励和重视。有关不同的帮助方式和处理方式的详细信息，请参阅[目录](#目录)。在做出贡献之前，请确保阅读相关部分。这将使我们维护人员的工作变得更加容易，并为所有参与者带来顺畅的体验。社区期待您的贡献。🎉

### 目录

- [报告问题](#报告问题)
- [提交代码更改](#提交代码更改)
- [发布流程](#发布流程)

### 报告问题

如果您在使用 AstrBot 时遇到任何问题，请按照以下步骤报告：

1. **检查现有问题**：在提交新问题之前，请先检查 [Issues](https://github.com/AstrBotDevs/AstrBot/issues) 中是否已经存在类似的问题。
2. **创建新问题**：如果没有类似问题，请创建一个新问题。请确保提供以下信息：
   - 问题的简要描述
   - 重现问题的步骤
   - 预期结果和实际结果
   - 相关日志或错误消息

### 提交代码更改

#### 分支命名

我们使用 `fix/` 前缀来修复错误，使用 `feat/` 前缀来添加新功能。对于 `fix/` 分支，请使用简短的描述，或者直接使用 Issue 编号。例如：`fix/1234` 或者 `fix/1234-login-typo`。对于 `feat/` 分支，请使用简短的描述，例如：`feat/add-user-profile`。

#### PR 描述

- AI Agent 创建或更新 PR 时，正文以简体中文为主，并在底部使用 `<details><summary>English Content</summary>...</details>` 提供完整英文译文。中英文中的动机、改动、验证事实和结论须逐项对应；更新一方时同步另一方，避免遗漏或矛盾。
- 标题请使用 `fix: `, `feat: `, `docs: `, `style: `, `refactor: `, `test: `, `chore: ` 等语义化前缀，并简要描述更改内容。如：`fix: correct login page typo`。
- 请不要提交 `*_SUMMARY.md`、`REPORT.md` 之类的报告文件或本地草稿。

#### 代码规范

##### WebUI 与文档同步

- 修改菜单入口、页面结构或界面术语时，在同一个 PR 中更新 `docs/zh` 和 `docs/en` 的相关操作说明、链接与截图。没有对应英文页面时无需为此翻译整篇文档，但应检查已有英文说明。
- 按当前默认侧边栏、实际按钮文案和完整操作流程核对文档。重点检查配置文件、模型提供商、机器人、插件和系统设置；仅通过链接检查不能证明入口说明仍然正确。
- 入口改名、移动或合并时，在对应文档和 `changelogs/` 中写明「旧入口 → 新入口」，并同步维护 [WebUI 入口对照](docs/zh/use/webui.md#菜单与旧入口对照)。截图若仍展示旧结构，应更新或移除，并用可独立完成操作的文字步骤替代。
- 将布局重设计与新增功能尽量拆成独立 PR。新增功能优先沿用现有页面结构；确需调整已有入口时，在 PR 中说明原因和受影响的流程，避免连续、无关的页面重排。
- 提交前运行 `cd docs && pnpm run docs:build`，并按更新后的步骤核对相关 WebUI 页面。在 PR 中写明核对的页面和验证结果。

##### Core

我们使用 Ruff 作为代码格式化和静态分析工具。在提交代码之前，请运行以下命令以确保代码符合规范：

```bash
uv run ruff format .
uv run ruff check .
```

如果您使用 VSCode，可以安装 `Ruff` 插件。仓库已配置 pre-commit 钩子，首次使用请执行 `pip install pre-commit && pre-commit install`。

#### 测试政策

CI 会在 Ubuntu / Windows / macOS 上运行仓库测试，PR 也可能触发针对改动选出的测试。以下授权要求仅适用于 AI Agent 参与编写或修改测试的情形，不增加普通贡献者的测试义务。完整规则见 [AGENTS.md](AGENTS.md#testing-policy)，要点如下：

- **AI 辅助测试改动须先获明确同意**：用户未在当前对话中明确同意时，AI Agent 不得新增、重写或扩展测试文件或用例，后端 pytest 与前端测试均适用。修 bug、实现功能或创建 PR 不等于同意；高风险模块或指出了风险也不构成授权。未经同意，只能调整因本次代码改动必然失效的旧断言；其他测试文件改动须先获用户同意，并在 PR 中说明原因。
- **补测判断只用于提出建议**：只有在能明确指出现有覆盖无法合理捕获的静默破坏风险时，AI Agent 才建议补测。建议应在最终回复或 PR 沟通中说明具体风险、要验证的可观察行为和建议位置，由用户决定是否补测或另行指示；Agent 不得先行添加。
- **验证证据**：提交前可并应按需运行既有测试、lint、类型检查和复现步骤，并在 PR 的 Verification 中提供命令及结果或其他可核验证据（如截图、复现步骤）。没有新增测试不构成 PR 缺项，也不得阻塞评审或合并；评审自动化提出的补测或覆盖率意见仅为建议。
- 不要提交琐碎代码的测试、需要真实 API key 或完整启动应用的测试（确有必要时放在 `tests/integration/` 并加 `@pytest.mark.slow`），或断言实现细节的重 mock 测试。

##### PR 测试与全量触发

- PR CI 通过 `scripts/select_tests.py` 按静态依赖增量选测（涉及核心或共享基建改动时自动回退全量）；如需强制运行完整三端测试，可添加 `run-full-tests` 标签或在 PR 标题中加入 `[full-test]` 后推送或手动重跑 `Tests`。

##### PR 功能完整性验证（推荐）

如果您希望在本地做一套接近 CI 的完整验证，可使用：

```bash
make pr-test-neo
```

该命令会执行：
- `uv sync --group dev`
- `ruff format --check .` 与 `ruff check .`
- Neo 相关关键测试
- `main.py` 启动 smoke test（检测 `http://localhost:6185`）

需要全量验证时可使用：

```bash
make pr-test-full
```

如果只想快速重复执行（跳过依赖同步和 dashboard 构建）：

```bash
make pr-test-full-fast
```

### 发布流程

发布使用短期的 `release/*` 分支，仅用于版本号、changelog 与发布阻塞修复，不要混入无关功能或大规模重构。

在干净的工作区准备发布：

```bash
uv run python scripts/prepare_release.py X.Y.Z
```

必要时附加参数：

```bash
uv run python scripts/prepare_release.py X.Y.Z --generate-api-client
uv run python scripts/prepare_release.py X.Y.Z --dashboard-build
uv run python scripts/prepare_release.py X.Y.Z --commit --push
```

脚本会同步 `pyproject.toml` 与 `astrbot/__init__.py` 的版本号、生成 `changelogs/vX.Y.Z.md`，并执行必要的 Python 检查。

随后从 `release/X.Y.Z` 向 `master` 提交 PR，标题使用语义化前缀，例如 `chore: bump version to X.Y.Z`。合并后打 tag，**先确认 `master` 顶端就是该 PR 的合并提交**——如果期间有其他 PR 合入，请对那个合并提交打 tag，而不是对最新的 `master`：

```bash
git checkout master
git pull --ff-only origin master
git log --oneline -1            # 核对顶端是否就是发布 PR 的合并提交
git tag vX.Y.Z                  # 若 master 已前进：git tag vX.Y.Z <merge-commit>
git push origin vX.Y.Z
```

一次性候选分支在 tag 推送并验证后删除；需要长期维护的发布线使用 `release/X.Y`，保留到该版本 EOL。

```bash
git branch -d release/X.Y.Z
git push origin --delete release/X.Y.Z
```

## Contributing Guide

First off, thanks for taking the time to contribute! ❤️

All types of contributions are encouraged and valued. See the [Table of Contents](#table-of-contents) for different ways to help and details about how this project handles them. Please make sure to read the relevant section before making your contribution. It will make it a lot easier for us maintainers and smooth out the experience for all involved. The community looks forward to your contributions. 🎉

### Table of Contents

- [Reporting Issues](#reporting-issues)
- [Pull Requests](#pull-requests)
- [Release](#release)

### Reporting Issues

If you encounter any issues while using AstrBot, please follow these steps to report them:

1. **Check Existing Issues**: Before submitting a new issue, please check if a similar issue already exists in the [Issues](https://github.com/AstrBotDevs/AstrBot/issues) section of the repository.
2. **Create a New Issue**: If no similar issue exists, please create a new issue. Make sure to provide the following information:
   - A brief description of the issue
   - Steps to reproduce the issue
   - Expected and actual results
   - Relevant logs or error messages

### Pull Requests

#### Branch Naming

We use the `fix/` prefix for bug fixes and the `feat/` prefix for new features. For `fix/` branches, please use a short description or directly use the Issue number, e.g., `fix/1234` or `fix/1234-login-typo`. For `feat/` branches, please use a short description, e.g., `feat/add-user-profile`.

#### PR Description

- When creating or updating a PR, AI agents should write the main description in Simplified Chinese and include a complete English translation in `<details><summary>English Content</summary>...</details>` at the bottom. The motivation, changes, verification facts, and conclusions must match between both languages; whenever either language changes, update the other to avoid omissions or contradictions.
- Use semantic prefixes like `fix: `, `feat: `, `docs: `, `style: `, `refactor: `, `test: `, `chore: ` in the title, followed by a brief description of the changes, e.g., `fix: correct login page typo`.
- Do not commit report or scratch files such as `*_SUMMARY.md`, `REPORT.md`, or local notes.

#### Code Style

##### Keep WebUI and documentation in sync

- When changing navigation, page structure, or UI labels, update the affected instructions, links, and screenshots in `docs/zh` and `docs/en` in the same PR. Check existing English instructions; translating an entire missing English page is not required.
- Verify the default sidebar, actual button labels, and complete workflows. Pay particular attention to profiles, providers, platforms, extensions, and system settings. Passing link checks does not establish that navigation instructions are correct.
- For renamed, moved, or merged entry points, include an **old entry → new entry** mapping in the relevant docs and `changelogs/`, and maintain the [WebUI navigation reference](docs/en/use/webui.md#navigation-and-previous-entry-points). Replace or remove screenshots showing outdated layouts, with text instructions sufficient to complete the task on their own.
- Keep layout redesigns and feature additions in separate PRs where practical. Prefer the existing page structure for new features. Explain necessary navigation changes and affected workflows in the PR to avoid repeated, unrelated rearrangements.
- Before submitting, run `cd docs && pnpm run docs:build` and check the affected WebUI pages against the updated steps. Include the checked pages and validation results in the PR.

##### Core

We use Ruff as our code formatter and static analysis tool. Before submitting your code, please run the following commands to ensure your code adheres to the style guidelines:

```bash
uv run ruff format .
uv run ruff check .
```

If you use VSCode, install the `Ruff` extension. The repository ships pre-commit hooks; run `pip install pre-commit && pre-commit install` once to enable them.

#### Testing policy

CI runs the repository's tests on Ubuntu / Windows / macOS, and PRs may also run tests selected for their changes. The authorization rules below apply only when an AI agent participates in writing or changing tests; they do not add testing requirements for human contributors. See [AGENTS.md](AGENTS.md#testing-policy) for the full rules. In short:

- **AI-assisted test changes require explicit consent first**: without the user's explicit consent in the current conversation, an AI agent must not add, rewrite, or expand test files or cases, for either backend pytest or frontend tests. A bug-fix, feature, or PR request is not consent; a high-risk area or a named risk is not authorization. Without consent, only change an old assertion necessarily invalidated by the code change; other test-file changes require consent first and an explanation in the PR.
- **Risk analysis is for making a recommendation only**: an AI agent should recommend a test only for a specifically named risk of silent breakage that existing coverage cannot reasonably catch. State the concrete risk, observable behavior to test, and proposed location in the final response or PR communication; let the user decide whether to add it or give a separate instruction. Do not implement the proposed test first.
- **Verification evidence**: before submitting, contributors may and should run existing tests, lint, type checks, and reproduction steps as appropriate, and include commands and results or other verifiable evidence (such as screenshots or reproduction steps) in the PR's Verification. The absence of new tests is not a PR omission and must not block review or merge; review automation's test or coverage suggestions are advisory.
- Do not commit tests for trivial code, tests that require real API keys or a full app boot (if truly unavoidable, use `tests/integration/` with `@pytest.mark.slow`), or mock-heavy tests that assert implementation details.

##### PR Selective Testing

- PR CI runs impacted tests via `scripts/select_tests.py` (failing open to the full suite on shared/core changes); add the `run-full-tests` label or `[full-test]` in the PR title and push or re-run `Tests` to force a full 3-OS run.

##### PR completeness checks (recommended)

To run a local validation flow close to CI, use:

```bash
make pr-test-neo
```

This command runs:
- `uv sync --group dev`
- `ruff format --check .` and `ruff check .`
- Neo-related critical tests
- a startup smoke test against `http://localhost:6185`

For full validation, use:

```bash
make pr-test-full
```

For faster repeated runs (skip dependency sync and dashboard build), use:

```bash
make pr-test-full-fast
```

### Release

Releases use short-lived `release/*` branches that contain only the version bump, the changelog, and release-blocking fixes. Do not mix in unrelated features or broad refactors.

Prepare the release from a clean worktree:

```bash
uv run python scripts/prepare_release.py X.Y.Z
```

Use these flags when needed:

```bash
uv run python scripts/prepare_release.py X.Y.Z --generate-api-client
uv run python scripts/prepare_release.py X.Y.Z --dashboard-build
uv run python scripts/prepare_release.py X.Y.Z --commit --push
```

The script updates the version in `pyproject.toml` and `astrbot/__init__.py`, creates `changelogs/vX.Y.Z.md`, and runs the required Python checks.

Open a PR from `release/X.Y.Z` to `master`. The PR title must use the conventional commit format, for example `chore: bump version to X.Y.Z`. After the release PR is merged, **first confirm that `master`'s tip is that PR's merge commit** — if other PRs landed in between, tag the merge commit rather than the latest `master`:

```bash
git checkout master
git pull --ff-only origin master
git log --oneline -1            # confirm this is the release PR's merge commit
git tag vX.Y.Z                  # if master advanced: git tag vX.Y.Z <merge-commit>
git push origin vX.Y.Z
```

For one-off release candidate branches, delete the release branch after the tag is pushed and verified. For maintained release lines, use a branch such as `release/X.Y` and keep it until that line reaches EOL.

```bash
git branch -d release/X.Y.Z
git push origin --delete release/X.Y.Z
```
