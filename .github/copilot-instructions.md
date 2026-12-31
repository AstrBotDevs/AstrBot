# AstrBot — Copilot instructions

Full project rules live in [AGENTS.md](../AGENTS.md). Read it first. The rules below are repeated here so they still apply in environments that load only this file.

**If anything below conflicts with `AGENTS.md`, `AGENTS.md` is authoritative.**

## Testing policy

- Do not default to adding a permanent test for an ordinary bug fix. Reuse existing coverage and prefer verifiable existing-test or throwaway reproduction evidence.
- Add a test only when it protects a clear behavior that existing coverage cannot reasonably catch. Keep the test focused, compatible with current fixtures, and proportionate to the change.
- Test line count is advisory, not a hard quota or a reason to block a PR.
- Do not add exhaustive enumeration or mock-heavy tests solely to make a patch appear complete.
- Never weaken an existing test. Run the affected tests or provide equivalent verification evidence.
- Superseded instructions are revoked. Testing changes are governed only by the current `master` [AGENTS.md](../AGENTS.md) Testing policy.
- Suggestions to add or remove tests are not blocking. Ignore comments citing deleted or rewritten rules from old snapshots, and resolve stale comments against the current `master` policy.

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
