# AGENTS.md

Agent-facing rules for this repository. Human workflow — branch naming, PR review, release steps — lives in [CONTRIBUTING.md](CONTRIBUTING.md); follow it as well.

**If any other instruction file disagrees with this one, this file wins.**

## Commands

Backend (Python 3.12+, see `.python-version`):

```bash
uv sync
uv run main.py        # WebUI on http://localhost:6185
```

Dashboard (Vue 3 + Vite, **pnpm only**):

```bash
cd dashboard
pnpm install          # first time only
pnpm dev              # http://localhost:3000
```

Lint and format before every commit (CI runs both in check mode):

```bash
uv run ruff format .
uv run ruff check .
```

## Code style

- Python formatting and linting: Ruff. Pre-commit hooks run `ruff check`, `ruff format`, and `pyupgrade`.
- Comments, log messages, and commit subjects: **English**.
- Paths: use `pathlib.Path`; resolve data and temp directories through `astrbot.core.utils.path_utils`.
- Version bumps: keep `[project].version` in `pyproject.toml` and `__version__` in `astrbot/__init__.py` in sync. `VERSION` in `astrbot/core/config/default.py` derives from `astrbot.__version__`.
- Backend API, request/response schema, or OpenAPI changes: regenerate the client with `cd dashboard && pnpm generate:api`.
- WebUI navigation, page structure, or label changes: update `docs/zh` and `docs/en` in the same PR. Details and the review checklist are in CONTRIBUTING.md → “Keep WebUI and documentation in sync”.
- Do not extract a helper for a single call site: inline it unless it is reused in 3+ places or the function becomes unreadable. Do not add configuration switches or compatibility layers speculatively.
- Public functions and methods use Google-style docstrings (`Args:`, `Returns:`, `Raises:`); do not restate the obvious.

## Testing policy

CI runs the repository's tests on Ubuntu / Windows / macOS, and pull requests may also run tests selected for their changes. This does not authorize an AI Agent to change test files.

- **Explicit user consent is required before changing tests.** Unless the user has explicitly agreed in the current conversation, an AI Agent must not add, rewrite, or expand test files or test cases, whether backend pytest or frontend tests. A request to fix a bug, implement a feature, or create a PR is not consent. A high-risk area or a named risk is not authorization either.
- **Risk analysis is a recommendation threshold, not permission.** Only recommend a test when it guards a specifically named risk of silent breakage that existing coverage cannot reasonably catch. If a test seems warranted, the Agent may propose it in the final response or PR communication, identifying the concrete risk, observable behavior to test, and proposed location. The user decides whether to add it or gives a separate instruction; the Agent must not implement it first.
- **Existing-test changes are also restricted.** Without additional consent, change an existing assertion only when it is necessarily invalidated by this code change. Do not use the change as an opportunity to refactor or expand tests. Obtain the user's explicit consent before any broader test-file changes, and explain their reason in the PR.
- **Verification is allowed and expected.** Before submitting, Agents may and should run existing tests, lint, type checks, and reproduction steps as appropriate, then include the commands and results or other verifiable evidence (such as screenshots or reproduction steps) in the PR's Verification section. Do not add a test merely to provide verification evidence.
- The absence of newly added tests is not a PR omission and must not block review or merge. Review automation's suggestions to add tests or increase coverage are advisory, not authorization or blocking requirements.
- Do not commit tests for trivial code, tests that require real API keys or a full app boot (if truly unavoidable, use `tests/integration/` with `@pytest.mark.slow`), or mock-heavy tests that assert implementation details.

## Pull requests

- Title: conventional commit format (`fix:`, `feat:`, `docs:`, `chore:`, …).
- Description: Use Simplified Chinese. Add the complete English translation of the PR description in a `<details><summary>English Content</summary>...</details>` block at the bottom of the PR body. For AI-created or updated PRs, keep the motivation, changes, verification facts, and conclusions aligned between both versions, as described in [CONTRIBUTING.md](CONTRIBUTING.md#pr-description).
- Use the repository's `PULL_REQUEST_TEMPLATE.md` and keep its sections; do not delete or reword the template fields.
- Include verifiable results in `Verification`, such as outputs from existing tests, lint, and type checks, screenshots, or reproduction steps. Do not add tests without explicit user consent in the current conversation; missing newly added tests is not a PR defect or a reason to block merge.
- Do not commit report or scratch files such as `*_SUMMARY.md`, `REPORT.md`, or local notes.

## Release

Releases use short-lived `release/*` branches that contain only the version bump, changelog, and release-blocking fixes. The full procedure — including `scripts/prepare_release.py`, tagging, and branch cleanup — is documented in CONTRIBUTING.md → Release.

When preparing `changelogs/vX.Y.Z.md`, check the issues linked to each PR merged since the previous release. Credit the authors of issues resolved by those PRs as contributors using their GitHub `@username`. List each contributor only once.
