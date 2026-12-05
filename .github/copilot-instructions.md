# AstrBot — Copilot instructions

Full project rules live in [AGENTS.md](../AGENTS.md). Read it first. The rules below are repeated here so they still apply in environments that load only this file.

**If anything below conflicts with `AGENTS.md`, `AGENTS.md` is authoritative.**

## Testing policy

Tests are not free: full-suite runs execute the whole `tests/` tree on Ubuntu / Windows / macOS, and most pull requests additionally run the tests their diff affects. Every new test lands in both paths. The question is not "did you write a test" but "does this test guard something that could break silently".

- **Default: reuse existing coverage.** Add a test only when you can name the risk it guards — and when you can, adding it is encouraged, not merely tolerated.
- **Size tests to risk, not to a quota.** Routine changes have a small default budget: bug fix — one regression test; feature — up to three behavioral tests; refactor — at most one characterization test. High-risk surfaces are **exempt** from that budget: permissions and authorization, concurrency, storage schema or migrations, protocol and parsing, money/time arithmetic, and shared interfaces with many callers. Add as many focused tests as the named failure modes require there, and list those failure modes in the PR description — reviewers check the list, not the count.
- **Write one when** a later change by someone else could silently alter behavior that no existing test guards, or when it fixes a bug that no existing test caught. The test should fail before the change and pass after it.
- **Skip tests for** copy/label changes, styling, renamed symbols, pure config, and exploratory work. Prove those locally instead: write a throwaway test, run it, delete it, paste the output in the PR.
- **Never commit**: exhaustive enumeration; mock-heavy tests asserting implementation details; tests for trivial code; tests needing real API keys or a full app boot (if truly unavoidable: `tests/integration/` with `@pytest.mark.slow`).
- **Never weaken an existing test** to make your change pass — fix the change. Updating tests for an intentional behavior change is fine; say so in the PR.
- **Always run** the existing tests your change touches and paste the results in the PR.

## Other non-negotiables

- Lint and format with `uv run ruff format .` and `uv run ruff check .` — never bare `ruff`, so the environment is the project one.
- The dashboard uses **pnpm**, never npm. `dashboard/pnpm-lock.yaml` is the lockfile; CI pins Node 24.13.0 and pnpm 10.28.2.
- Do not add report, summary, or scratch markdown files (`*_SUMMARY.md`, `REPORT.md`, local notes) to the repository.

## Quick start

```bash
uv sync && uv run main.py     # WebUI: http://localhost:6185
cd dashboard && pnpm install && pnpm run build
```

- Python 3.12+ (see `.python-version`).
- Dashboard login: username `astrbot`; the initial password is generated on first start and printed once in the startup log (`Initial password: …`). Set `ASTRBOT_DASHBOARD_INITIAL_PASSWORD` to choose one.
- Public docs live in `docs/zh` and `docs/en`. READMEs exist per locale (`README.md`, `README_zh.md`, `README_ja.md`, …).

## Where things are

- Core: `astrbot/` · WebUI: `dashboard/` · Tests: `tests/` · Docs: `docs/`
- Built-in plugins: `astrbot/builtin_stars/` · User plugins: `data/plugins/`
- CI: `.github/workflows/` (`tests.yml`, `dashboard-ci.yml`, …)
