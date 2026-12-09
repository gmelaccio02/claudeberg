# The Director Method

Steven Claudeberg separates **directing** (clarifying requirements, planning, reviewing, and delivering) from **executing** (reading large codebases, editing files, running scripts, and producing drafts). The same method applies whether your interactive director is **Claude Code**, **Google Antigravity (`agy`)**, or **OpenAI Codex CLI**.

---

## 1. When the Method Triggers

Every user request falls into one of two buckets:

| Request type | Examples | What the director does |
|---|---|---|
| **Simple** | Pure questions, factual lookups, explaining a concept, checking status | Answer directly and stop. |
| **Non-trivial** | **Any file edit (even one line)**, code changes, documents, data analysis, research, multi-step tasks | Enter the method below—starting with clarifying questions. |

If you are resuming ongoing work, run `regista plan` first to check for an active plan on disk.

---

## 2. The Method Step by Step

### Step 1 — Inspect locally, then ask all needed questions
Before asking the user anything, inspect what you can verify locally (files, `git status`, `config.json`, existing docs). Then ask every clarifying question that could change the deliverable:
- Goal and audience
- Scope and explicit non-goals ("what NOT to touch")
- Output format, destination paths, and versions to preserve
- Quality bar and acceptance criteria

Group related questions logically and **always put the recommended answer first**. Only skip questions when the user explicitly uses a configured skip phrase (`domande.parole_per_saltarle`, default: `go`, `no questions`, `proceed`).

### Step 2 — Measure context size and check split thresholds
Before reading directories or multiple files in the director session, estimate tokens with:
```bash
regista measure src/ docs/
```
Check the 5 split thresholds printed by `regista status` (`soglia` in `config.json`):
- `passi_min >= 5` (5 or more steps)
- `token_lettura_min >= 30000` (30K+ tokens to read)
- `file_da_modificare_min >= 4` (4 or more files to edit)
- `parti_indipendenti_min >= 3` (3 or more independent parts)
- `elementi_in_serie_min >= 5` (5 or more batch items)

Meeting **any single threshold** triggers decomposition into worker tasks. Below every threshold, execute directly (or delegate one small mechanical task) without creating a formal plan.

### Step 3 — Create a shared plan on disk
For work above threshold, create a resumable plan:
```bash
regista plan new "billing-v2-migration"
```
Fill in the objective, agreed answers, and the 9-column task table (`id | stato | operaio | categoria | difficoltà | input | output (proprietario unico) | verifica | dipende`). Enforce **single-owner file ownership**: two parallel workers must never write to the same file or drive the same GUI app.

### Step 4 — Delegate with a self-contained brief and rubric
Prefer zero-token local scripts (Python, `rg`, `jq`, `ffmpeg`) for deterministic work. For AI tasks, dispatch workers with `worker` (or `regista run`):
- Always pass `--cwd DIR` (even `--cwd .`).
- Always pass `--category` and `--rubric A,D,R` (or explicit `--difficulty`).
- Write a self-contained brief (workers have zero conversation history): `OBJECTIVE`, `CONTEXT`, `INPUT`, `OUTPUT` (sole owner), `DO NOT TOUCH`, `VERIFICATION CRITERIA`, and `RESPONSE FORMAT` (asking for a concise `RIASSUNTO:` block).
- Launch independent tasks in parallel.

### Step 5 — Verify outputs
1. Prefer automatic checks attached to the delegation (`--verify "<cmd>"` or `--criteria FILE`).
2. Run deterministic zero-token checks (`regista check exists|sections|json|words|links|scope ... --id ID`).
3. Spot-check the decisive parts yourself. If defects exist, send the task back with a `CORRECTION:` block citing exact files/lines.

### Step 6 — Record outcomes and update the plan
Mark each row in the plan (`regista plan mark FILE ID done`) and record explicit quality outcomes whenever `--verify`, `--criteria`, or `regista check --id` did not already record one:
```bash
regista outcome <id> ok
regista outcome <id> redone --note "missed null-check in parser"
```
Recording outcomes is what unlocks the P7/P8 learning gate (`>= 80%` of the last 30 delegations).

### Step 7 — Deliver as the director
Write a concise, unified final answer to the user summarizing what changed, verification results, and any open decisions. Never dump raw worker transcripts as your reply. Respect hard rules at all times: never publish, send external messages, or delete files without explicit user approval, and never claim "done" without verifying.

---

## 3. Worked Example Session (Fictional Project)

Suppose a developer asks the director (running on Claude Code at `medium` effort):

> "Migrate our `acme-billing` service from CSV invoice export to JSONL, add schema validation tests, and update `docs/export.md`."

### 1) Questions (director inspects repo layout, then asks)
```text
Before editing acme-billing, three quick decisions:
1. Backwards compatibility: (Recommended) Keep CSV export behind `--format csv` and make JSONL the new default, or remove CSV completely?
2. Schema fields: (Recommended) Include `invoice_id`, `issued_at` (ISO-8601 UTC), `currency`, `total_cents` (int), or use decimal strings for totals?
3. Existing sample fixtures: (Recommended) Preserve `tests/fixtures/invoices_v1.csv` untouched and add `invoices_v2.jsonl`, or replace the v1 fixture?
```
User replies: *"1, 2, 3 all recommended."*

### 2) Measure
```bash
regista measure src/billing/ tests/ docs/export.md
```
```text
      6420 tok  (    22470 byte)  src/billing/exporter.py
      3180 tok  (    11130 byte)  docs/export.md
Total: 7 text files, 48200 bytes, ~13771 tokens (threshold: 30000)
```
Token volume is below 30K, but the change touches 4+ files across independent code and docs deliverables (`file_da_modificare_min >= 4`) -> create a plan and split cleanly.

### 3) Plan
```bash
regista plan new "acme-billing-jsonl"
```
The director fills in two independent tasks (non-overlapping file ownership) plus a final integration check:
```markdown
| id | stato | operaio | categoria | difficoltà | input | output (proprietario unico) | verifica | dipende |
|---|---|---|---|---|---|---|---|---|
| A | in-corso | worker | codice | media | src/billing/exporter.py | src/billing/exporter.py, tests/test_exporter.py | pytest -q tests/test_exporter.py | - |
| B | in-corso | worker | documenti | facile | src/billing/exporter.py, docs/export.md | docs/export.md | regista check sections + links | - |
```

### 4) Parallel delegation with rubrics
Task A (code + tests, script-verifiable -> `--verify` enables cascade if a cheaper arm fails):
```bash
worker "OBJECTIVE: Add JSONL invoice export as default in src/billing/exporter.py while preserving --format csv, and add unit tests in tests/test_exporter.py.
CONTEXT: Schema fields: invoice_id (str), issued_at (ISO-8601 UTC), currency (str), total_cents (int).
INPUT: /path/to/acme-billing/src/billing/exporter.py
OUTPUT (sole owner): /path/to/acme-billing/src/billing/exporter.py, /path/to/acme-billing/tests/test_exporter.py
DO NOT TOUCH: docs/export.md, tests/fixtures/invoices_v1.csv
VERIFICATION CRITERIA: pytest -q tests/test_exporter.py exits 0.
RESPONSE FORMAT: Edit files only; reply with RIASSUNTO: (max 10 lines)." \
  --category codice --rubric 1,1,0 --cwd /path/to/acme-billing \
  --verify "pytest -q tests/test_exporter.py"
```

Task B (documentation, checked with zero-token checks + spot-check):
```bash
worker "OBJECTIVE: Update docs/export.md to document the new default JSONL schema and the --format csv legacy flag.
INPUT: /path/to/acme-billing/docs/export.md
OUTPUT (sole owner): /path/to/acme-billing/docs/export.md
DO NOT TOUCH: src/, tests/
VERIFICATION CRITERIA: At least 4 headings, valid relative links, concrete JSONL example.
RESPONSE FORMAT: Edit file only; reply with RIASSUNTO: (max 10 lines)." \
  --category documenti --rubric 0,0,1 --cwd /path/to/acme-billing
```

### 5) Verify & record outcomes
Task A already passed `--verify` (logged automatically as `ok`). For Task B (delegation ID `20261209-144512-a3f9`):
```bash
regista check sections /path/to/acme-billing/docs/export.md --min 4 --id 20261209-144512-a3f9
regista check links /path/to/acme-billing/docs/export.md
regista check scope /path/to/acme-billing --since "2026-12-09 14:40" \
  --allowed src/billing/exporter.py,tests/test_exporter.py,docs/export.md
```
Both tasks pass. The director spot-checks `git diff`, marks both plan rows done:
```bash
regista plan mark acme-billing-jsonl A done
regista plan mark acme-billing-jsonl B done
```

### 6) Final delivery
The director writes a 5-line summary to the user listing the modified files, the `pytest` result, and the preserved `invoices_v1.csv` fixture.

---

## 4. Scoring the Difficulty Rubric (`A,D,R`)

You supply three integers (`0`, `1`, or `2`) via `--rubric A,D,R`. The router adds two automatic `0–2` scores (`files` from `--input` + referenced paths, `context` from text bytes / 3.5):

- **Total `0–2`** -> `facile` (`easy`, $q_{\min} = 0.70$)
- **Total `3–5`** -> `media` (`medium`, $q_{\min} = 0.80$)
- **Total `6–10`** (or `A,D,R = 2,2,2`) -> `difficile` (`hard`, $q_{\min} = 0.88$)

### Concrete `0 / 1 / 2` Criteria

| Dimension | `0` | `1` | `2` |
|---|---|---|---|
| **Openness (`A`)** | Closed spec: exact schema, formula, or template given (e.g., "convert CSV columns X,Y to JSON", "fix failing unit test") | Partial spec: clear goal, some implementation choices left to worker (e.g., "add retry backoff to HTTP client") | Open / creative / architectural judgment (e.g., "design a plugin system", "write a compelling launch narrative") |
| **Domain (`D`)** | Standard language/tools and everyday prose (e.g., plain Python stdlib, Markdown docs, routine emails) | Specialized framework, protocol, or domain rules (e.g., SQL window functions, Remotion animations, OAuth flows) | Deep multi-step reasoning, subtle concurrency, formal proofs, or cross-module invariants |
| **Risk (`R`)** | Machine-verifiable: tests, linter, JSON schema, or compiler catch errors reliably | Spot-checkable: a human can scan key sections or diffs in 1–2 minutes to catch mistakes | High stakes or hard to verify: exams, compliance/legal text, security-critical logic, final user-facing deliverables |

### Quick Lookup Examples

| Task | `--rubric A,D,R` | Automatic `f+c` | Total -> Difficulty | Notes |
|---|---|---|---|---|
| Classify 30 support tickets into 4 labels | `0,0,0` | `0+0` | `0` -> `facile` | Ideal for free local model (`qwen-locale` / Ollama) |
| Write a short delay notice email from bullet facts | `0,0,1` | `0+0` | `1` -> `facile` | Spot-checkable prose |
| Fix a bug in one Python module with existing `pytest` suite | `1,1,0` | `0+0` | `2` -> `facile` | Add `--verify "pytest -q"` to enable cascade |
| Refactor authentication middleware across 5 files (~45K tok) | `1,1,1` | `2+1` | `6` -> `difficile` | Automatic file/context scores promote it to `difficile` |
| Design a new storage engine with trade-off analysis | `2,2,2` | `0+0` | `6` -> `difficile` | Full judgment (`2,2,2`) always promotes to `difficile` |
| Audit a final exam answer sheet | `1,2,2` + `--role exam` | `1+0` | `6` -> `difficile` | `--role exam` forces `R=2`, $q_{\min}=0.92$, no cascade |

---

## 5. Choosing `--verify`, `--criteria`, or `regista check`

| Mechanism | Best for | Cost | Enables cascade? | Auto-logs outcome? |
|---|---|---|---:|---:|
| **`--verify "<cmd>"`** | Code, data pipelines, builds, JSON schemas—anything with an executable test or script | `0` judge tokens | Yes (`facile`/`media` `normale`) | Yes |
| **`--criteria FILE`** | Docs, emails, reports, scripts, code reviews where no deterministic test exists (10 text/code categories; never images/video) | Low (`c_ver = 3`, cross-family judge) | Yes (`facile`/`media` `normale`) | Yes |
| **`regista check ... --id ID`** | Structural guarantees after a run: file existence, heading counts, JSON keys, line word caps, relative links, touched-file scope | `0` tokens | No (post-hoc) | Yes (when `--id` is passed and check passes) |
| **Manual director review** | Creative tone, visual outputs (video/3D/UI screenshots), high-stakes final sign-off | High (`c_ver = 12`) | No | Via `regista outcome ID ok\|redone\|discarded` |

### Example `--criteria` File
Save a concise, binary checklist (avoid vague adjectives like "good" or "nice"):

```markdown
# Verification Criteria — Release Changelog
1. File `CHANGELOG_2_4.md` exists and contains headings: Summary, Added, Changed, Fixed, Upgrade Notes.
2. Mentions the new default JSONL format and the `--format csv` backwards-compatibility flag.
3. Every code block is syntactically valid JSON or Bash.
4. No files outside `CHANGELOG_2_4.md` were modified.
5. Total length is between 150 and 450 words.
```

Then run:
```bash
worker "Write CHANGELOG_2_4.md ..." --category documenti --rubric 0,0,1 --cwd . --criteria criteria.md
```

---

## 6. When NOT to Delegate

Delegation adds brief-writing overhead and loses live conversation state. **Do it directly in the director session** (or with a local script) when:
- **It is a pure question or lookup** (no files edited, no heavy reading).
- **It is a small edit below every threshold** (for example changing 3 lines in a file you already have open—writing a self-contained worker brief would cost more tokens than making the edit).
- **Deterministic local tools solve it faster** (`rg`, `jq`, `sed`, a 15-line Python script): zero tokens, zero model variance.
- **The decision is subjective or interactive**: design choices, architecture sign-off, or wording that depends on back-and-forth with the user.
- **Session-only MCP tools are required**: external CLI workers do not inherit your interactive session's MCP connectors. Use a host internal subagent only when the task is large enough to justify its startup overhead (~45K tokens on Claude Code).

---

## 7. Switching Directors Mid-Project & Activating the Reminder Hook

If your active director runs low on quota mid-project:
1. Open your backup director (for example Antigravity `agy` or Codex CLI).
2. Run `regista plan` and `regista plan show <plan>` to inspect completed and remaining rows.
3. Pass `--exclude <exhausted-provider>` on subsequent `worker` calls if needed, and resume from the first row not marked `fatto`.

To keep the director method top-of-mind automatically in Claude Code (with zero overhead on `/slash` commands), install the `UserPromptSubmit` hook and host adapters with one command:
```bash
regista setup --dry-run
regista setup
```
See [features.md](features.md#21-host-integration-setup-regista-setup-and-sync-agents) for details on what `regista setup` installs and how `--uninstall` reverses it cleanly.
