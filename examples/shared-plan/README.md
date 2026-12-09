# Example: Shared Plan Handoff (Claude -> Gemini)

This example shows how a work plan stored on disk allows a second director (e.g., Gemini on Antigravity or Codex) to seamlessly resume work when the first director's quota runs low.

## Scenario

A Claude Code director started `2026-12-09-acme-api-refactor.md`, completed `T1` and `T2`, and then hit the 25% director quota reserve. You open Antigravity (Gemini director) in the same repository to finish `T3` and `T4`.

## 1. Inspect Active Plans

```bash
regista plan
regista plan show examples/shared-plan/2026-12-09-acme-api-refactor.md
```

### Illustrative Output

```text
[plan] 2026-12-09-acme-api-refactor.md: 2 done (T1, T2), 2 pending (T3, T4)
Next ready tasks: T3 (documenti, depends on T1, T2 -> satisfied), T4 (codice, depends on T2 -> satisfied)
```

## 2. Resume From the First Pending Task

Because Claude is exhausted and you are now running as Gemini on AGY, exclude both exhausted Claude providers and your own director provider (`agy-gemini`) when delegating:

```bash
regista plan mark examples/shared-plan/2026-12-09-acme-api-refactor.md T3 in-corso

worker "Write docs/auth-migration.md covering token format and jwt_guard headers." \
  --category documenti \
  --rubric 0,0,1 \
  --cwd . \
  --input src/auth/tokens.py src/middleware/jwt_guard.py \
  --criteria examples/cross-family-review/criteria.md \
  --exclude claude-principale,claude2,agy-gemini
```

Once `T3` passes verification:

```bash
regista plan mark examples/shared-plan/2026-12-09-acme-api-refactor.md T3 fatto
```

## Notes

- Never re-run tasks already marked `fatto` unless their verification failed.
- Each output file has a single owner in the `output` column so parallel workers never collide.
