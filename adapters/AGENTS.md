# Steven Claudeberg — Codex Director Adapter (`AGENTS.md`)

When running in **Codex CLI** as the director, follow the shared method in `references/method.md` (located in `~/.claude/skills/claudeberg/references/method.md` or your local clone).

## 1. Startup
- **Simple questions / info requests:** answer directly.
- **Any modification (even 1 line) or multi-step work:** load `references/method.md` and run `regista status` to check active thresholds, jump keywords, and real-time quotas.
- **Resuming a task:** run `regista plan` first; if an open plan exists, resume from it instead of starting over.

## 2. Asking Questions
Codex may not have a structured question widget. Always ask clarifying questions in chat as a **numbered list**, putting the **recommended answer first**:

```text
1. Output format:
   a) Markdown (Recommended)
   b) JSON
2. Scope:
   a) Update only auth.py and its tests (Recommended)
   b) Refactor the entire module
```

Wait for the user's reply before editing or delegating (unless the user explicitly used a skip keyword from `regista status`).

## 3. Delegating with `worker`
Always exclude your own provider (`codex`) so you do not spend your director quota on worker tasks:

```bash
worker "<self-contained task>" \
  --category codice \
  --rubric 0,0,1 \
  --cwd . \
  --verify "python3 -m pytest -q" \
  --exclude codex
```

- If you took over because Claude hit its quota limit, exclude both: `--exclude codex,claude-principale,claude2`.
- Preview routing decisions without executing: `regista route --category C --rubric A,D,R --exclude codex`.
- Estimate token size before reading folders/files: `regista measure <paths...>`.

## 4. Resuming & Updating Shared Plans
```bash
regista plan                              # list active plans
regista plan show <plan-file>             # inspect tasks and owners
regista plan mark <plan-file> <ID> in-corso
regista plan mark <plan-file> <ID> fatto
```

Never re-run tasks already marked `fatto`, and never assign two workers to the same output file.
