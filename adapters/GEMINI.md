# Steven Claudeberg — Gemini / Antigravity Director Adapter (`GEMINI.md`)

When running in **Gemini on Antigravity (`agy`)** as the director, follow the shared method in `references/method.md` (located in `~/.claude/skills/claudeberg/references/method.md` or your local clone).

## 1. Startup
- **Simple questions / info requests:** answer directly.
- **Any modification (even 1 line) or multi-step work:** read `references/method.md` and run `regista status` to inspect thresholds, skip keywords, and current quotas.
- **Resuming a task:** run `regista plan` first; if an open plan matches, resume from the first pending task.

## 2. Asking Questions
Ask all necessary clarifying questions in chat as a **numbered list**, with the **recommended option first**, and wait for the user's reply before proceeding:

```text
1. Target directory:
   a) Keep changes inside src/api/ (Recommended)
   b) Include client SDK files
2. Verification:
   a) Run pytest after each change (Recommended)
   b) Manual review only
```

Skip questions only if the user includes a skip keyword printed by `regista status`.

## 3. Delegating with `worker`
Always exclude your own provider (`agy-gemini`) so worker calls do not drain your director quota:

```bash
worker "<self-contained task>" \
  --category codice \
  --rubric 0,0,1 \
  --cwd . \
  --verify "python3 -m pytest -q" \
  --exclude agy-gemini
```

- If you took over after Claude hit its quota reserve, exclude exhausted providers too: `--exclude agy-gemini,claude-principale,claude2`.
- Preview the expected-cost choice before running: `regista route --category C --rubric A,D,R --exclude agy-gemini`.
- Measure token size before reading multiple files: `regista measure <paths...>`.

## 4. Resuming & Updating Shared Plans
```bash
regista plan                              # list active plans
regista plan show <plan-file>             # inspect task table and owners
regista plan mark <plan-file> <ID> in-corso
regista plan mark <plan-file> <ID> fatto
```

Do not re-run tasks marked `fatto`, and ensure every output file has a single owner.
