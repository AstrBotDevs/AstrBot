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

Tests are not free: full-suite runs execute the whole `tests/` tree on Ubuntu / Windows / macOS, and most pull requests additionally run the tests their diff affects. Every new test lands in both paths. The question is not "did you write a test" but "does this test guard something that could break silently".

- **Default: reuse existing coverage.** Do not require or block a permanent regression test for an ordinary bug fix. Use the affected existing tests, a minimal local reproduction script, or other verifiable evidence instead. A throwaway reproduction script may be run and removed; it does not belong in the commit.
- **Add a test only when it has a clear, named guard.** A test is justified when it protects a behavior that existing coverage cannot reasonably catch, including some high-risk changes involving permissions, authorization, concurrency, storage migrations, protocols or parsing, money/time arithmetic, or shared interfaces. The test must fail before the fix and pass after it, and it should fit the existing test file and fixtures.
- **Size tests to risk, not to a quota.** Test line count is a review signal, not a hard limit: avoid disproportionate test diffs, exhaustive enumeration, repeated setup, and mock-heavy assertions of implementation details. Keep each test focused on observable behavior.
- **Skip tests for** copy/label changes, styling, renamed symbols, pure config, and exploratory work. Paste local verification evidence in the PR when appropriate.
- **Never commit** mock-heavy tests asserting implementation details; tests for trivial code; tests needing real API keys or a full app boot (if truly unavoidable: `tests/integration/` with `@pytest.mark.slow`).
- **Never weaken an existing test** to make your change pass — fix the change. Updating tests for an intentional behavior change is fine; say so in the PR.
- **Always run** the existing tests or other verification your change touches and paste the results in the PR.
- **Review automation does not make a missing test blocking.** Suggestions to add or remove tests are advisory, not a reason to request changes or block merge. When instructions conflict, apply the current `master` policy and resolve stale comments that cite deleted or rewritten rules.

## Pull requests

- Title: conventional commit format (`fix:`, `feat:`, `docs:`, `chore:`, …).
- Description: Use Simplified Chinese. Add the complete English translation of the PR description in a `<details><summary>English Content</summary>...</details>` block at the bottom of the PR body.
- Use the repository's `PULL_REQUEST_TEMPLATE.md` and keep its sections; do not delete or reword the template fields.
- Do not commit report or scratch files such as `*_SUMMARY.md`, `REPORT.md`, or local notes.

## Release

Releases use short-lived `release/*` branches that contain only the version bump, changelog, and release-blocking fixes. The full procedure — including `scripts/prepare_release.py`, tagging, and branch cleanup — is documented in CONTRIBUTING.md → Release.

When preparing `changelogs/vX.Y.Z.md`, check the issues linked to each PR merged since the previous release. Credit the authors of issues resolved by those PRs as contributors using their GitHub `@username`. List each contributor only once.
