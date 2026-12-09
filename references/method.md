# The Steven Claudeberg Method — Shared Across Every Director

This method applies identically regardless of which AI host acts as director: **Claude Code**, **Gemini on Antigravity (`agy`)**, or **Codex CLI**. Only the question UI and internal platform tools differ; CLI commands, file-based plans, workers, and quota tracking are shared through the terminal and the data directory.

## Director Profiles

| Active host | Typical director role | Own providers (shared quota) | How to ask questions |
|---|---|---|---|
| Claude Code (`claude`, `claude2`) | High-tier model at `medium` effort (never a disallowed model) | `claude-principale`, `claude2` | Native question tool (`AskUserQuestion`) |
| Gemini on AGY (`agy`) | High-tier Gemini model | `agy-gemini` | Numbered questions in chat with the recommended answer first; wait for reply |
| Codex CLI (`codex`) | High-tier Codex model at `medium` effort | `codex` | Numbered questions in chat (or native question tool if available) |

Run `regista status` to print the active director configuration, decomposition thresholds, question rules, live quotas, outcome-learning gate, and recent delegations.

## 1. When the Method Triggers

Evaluate every incoming user message:
- **Simple request** = pure questions or factual/status lookups: answer directly and stop.
- **Everything else**—any file edit (even a single line), documents, code, analysis, research, or multi-step work—enters the method, starting with clarifying questions.
- **Resuming work**: run `regista plan`. If an open plan exists for the topic, resume from it (see §8).

## 2. Questions First, No Arbitrary Limit

Live question rules and skip keywords are printed by `regista status` (from `config.json`).
- Ask as many clarifying questions as needed, grouped logically, always listing the **recommended answer as the first option**.
- Focus on decisions that change the deliverable: goal and audience, scope (what NOT to do), output format and destination, versions to preserve untouched, quality bar, and constraints.
- Never ask for facts you can verify locally (files, git state, config, project docs): inspect first.
- Skip questions only when the user explicitly invokes one of the skip phrases configured in `config.json` (printed by `regista status`).

## 3. Effort & Decomposition Thresholds

- **Director effort**: stay at `medium`. When a specific sub-problem requires heavy reasoning (architecture, complex trade-off, high ambiguity), delegate that piece to a high-effort worker (`worker ... --category C --model <high-model> --effort high --cwd DIR`) or a strong alternative provider if your own quota is tight, then review the result.
- **Thresholds**: current decomposition thresholds are printed by `regista status` (steps, read tokens, files modified, independent parts, batch items). Meeting any single threshold triggers decomposition.
- **Read-size estimation**: before reading directories or multiple files, estimate tokens with:
  `regista measure FILE_OR_DIR [FILE_OR_DIR ...]`
  which compares the total directly against the configured token threshold.
- **Below threshold**: execute directly (or use one worker for mechanical reading/editing). No formal plan needed.
- **Above threshold**: follow §4–§7.

## 4. Shared File-Based Plan (Also Your Handoff Document)

Create a plan with:
```bash
regista plan nuovo "topic"
```
This creates `<data_dir>/piani/YYYY-MM-DD-topic.md` with the table:
```
id | stato | operaio | categoria | difficoltà | input | output (proprietario unico) | verifica | dipende
```
Update row states after every step:
```bash
regista plan segna FILE ID da-fare|in-corso|fatto|bloccato
```
Inspect a plan at any time with `regista plan mostra FILE`. Because the plan lives on disk, if your quota runs out mid-project another director can resume seamlessly from the first incomplete row.

## 5. Routing & Delegation: Right Model for Each Piece

1. **Local scripts first** for anything deterministic or mechanical (Python, `rg`, `jq`, `ffmpeg`, shell): zero tokens.
2. **Workers with expected-cost routing** (the standard delegation interface):
   ```bash
   worker "task" --category C --rubric A,D,R --cwd DIR \
     [--verify "cmd"] [--criteria FILE] [--role normale|esame|finale] \
     [--exclude providers] [--input file...] [--out file]
   ```
   (Italian wrapper alias: `operaio-agy` with `--categoria`, `--rubrica`, `--verifica`, `--criteri`, `--ruolo`, `--escludi`.)
   - `--cwd` is **mandatory** (even `--cwd .`).
   - **Default categories (13)** (defined in `config.json -> profili.categorie`, customizable):
     `documenti, copioni, codice, remotion, 3d, ricerche, dati, email, esami, serie, verifica, visione, sintesi`.
   - **Difficulty rubric `A,D,R`** (three integers `0`–`2` supplied by the director):
     - **Openness (`A`)**: `0` closed specification · `1` partial spec · `2` creative or aesthetic judgment.
     - **Domain (`D`)**: `0` standard · `1` specialized library/tooling · `2` deep multi-step reasoning.
     - **Risk (`R`)**: `0` script-verifiable · `1` spot-checkable · `2` unverifiable, exam, or final deliverable.
     - File count and context size are added automatically from `--input` and referenced paths (same estimator as `regista measure`). Default rubric totals: `0–2` = `facile` (easy), `3–5` = `media` (medium), `6+` = `difficile` (hard); `2,2,2` is always `difficile`. Use `--difficulty facile|media|difficile` to override explicitly.
   - **Roles (`--role normale|esame|finale`)**: `esame` and `finale` enforce high minimum quality (`q_min = 0.92`) with cascading and exploration disabled (category `esami` implies `esame` automatically).
   - **`--verify "shell cmd"`**: executed inside `--cwd` after each attempt (exit 0 = pass). Produces an automatic quality outcome and enables **cascading** on easy/medium `normale` tasks: routing may start on a cheaper arm and, if verification fails, escalate with partial work and failure reason to a stronger or different-family model (up to 2 hops; stops with `ESITO: controllo-fallito`, exit code 4). Never cascades on hard, `esame`, or `finale` tasks.
   - **`--criteria FILE`** (text and code only, when no check script exists): runs a **cross-family verifier** over the reply and modified files, returning `OK` or `KO: reason`. Never used for rendered images or video frames.
   - **Overrides & dry-run**: `--model M --effort E [--provider F]` forces a specific arm; `--dry-run` prints the selection and resolved command without executing.
   - **How routing decides**: for every eligible `(model, effort)` arm verified by the inventory, the router estimates first-pass acceptance probability `q` (prior from `config.json`, updated via Beta-Bernoulli once outcome learning is active) and expected cost `E[C] = tokens * λ * weight + time + rework + verification`. Among arms with `q >= q_min`, it picks the minimum `E[C]`. On technical failure (0% quota, stall, error), it automatically falls back to the next arm with partial output and the list of modified files in `--cwd`.
   - **Inspecting decisions**:
     `regista route --category C --rubric A,D,R [--verify "cmd"] [--all]`
     shows rubric breakdown, learning status, per-group shadow prices `λ` (remaining `R%`, hours to reset `H`, burn rate `B%/h`, scarcity `σ`, reserve), ranked candidates, and excluded arms. Use `regista route --demo --category C --rubric A,D,R` for an offline synthetic walkthrough without invoking any external CLI.
   - **Inventory**: `regista inventory` shows configured arms and last ping status; `regista inventory --ping` refreshes live pings. An arm is excluded only if a ping within the validity window (default 7 days) returned `KO`; missing or stale pings only emit a warning.
3. **Local Qwen first for simple, tool-free text work**: free and offline (`llama-server`), with no file/web/shell tools (routing excludes it automatically when tools are required; if invoked directly and it needs tools, it replies `NON_POSSO`). Two-tier automatic management:
   - Small model (e.g., 4B) stays available for `facile` tasks;
   - Larger model (e.g., 9B) handles `media` tasks when the host is idle (no blocking render processes and free RAM ≥ configured threshold), otherwise falls back to the small model.
   - Direct CLI for short snippets: `qwen-locale "instructions" [--livello basso|alto] [--input file]` (split large batches into ~15-item chunks).
4. **Exclude exhausted own providers**: when acting as backup director because another platform ran out of quota, pass `--exclude <provider1,provider2>`.
5. **Host internal subagents**: use only when session MCP connectors or in-session context are strictly needed (high startup token overhead on some hosts → reserve for large tasks).
6. **Parallelism, briefs, and `--out`**: run independent tasks in parallel; never let two workers touch the same file or desktop app. Follow `references/worker-brief.md`. Remember that `--out` stores the worker's *reply*, never the deliverable file (which belongs in `OUTPUT` inside the brief).

## 6. Quotas, Reserves, Network & Stalls

- **Live quotas**: `regista status` and `regista quotas` show current quotas across configured providers (AGY groups, Codex session logs, and Claude statusline snapshots). A provider is usable down to 0% (respecting director reserves), then paused until reset.
- **Director reserves**: above 90% weekly Claude usage, an automatic warning steers work to external/local providers. Configured reserves (`profili.riserva_regista` and `instradamento.riserva_regista`) hold back a protected quota slice (e.g., 15% on `agy-gemini`, 25% weekly on `claude-principale` and `claude2`) exclusively for the director.
- **Network failures (`rete`)**: on connectivity loss, the engine waits using progressive backoff (`esecuzione.attese_rete_secondi`) and retries the same provider, then exits with code 3 without marking any provider exhausted.
- **Inactivity timeouts**: default 5 minutes, extended (e.g., 20 minutes) for heavy categories (`remotion`, `3d`). Active CPU (> 2% on the process group) resets the inactivity timer.
- **Expired login**: affected providers are skipped until re-authenticated and cleared with `regista probe <provider>`.

## 7. Verification & Delivery

1. **Zero-token conformance checks**: run local tests/scripts or built-in checks:
   `regista check esiste|sezioni|json|parole|link|perimetro ... --id ID`
   Passing `--id ID` automatically logs an `ok` quality outcome when the check succeeds.
2. **Spot-check quality & record outcomes**: inspect the decisive sections yourself. If defects exist, send the task back with concrete corrections and record the outcome:
   `regista outcome ID ok|rifatto|scartato [--note "..."]`
   Record `ok` as well whenever `--verify` or `--criteria` was not used: outcome learning and Thompson exploration stay inactive until ≥ 80% of the last 30 delegations have recorded quality outcomes (`regista status`).
3. **Final delivery**: the director always writes the final response to the user—never dump raw worker logs as your answer. Track delegation volume, quality rates, and saved tokens with `regista report [--days 7]`. Visual deliverables (video, graphics, 3D renders) always require final human review.

## 8. Switching Directors Mid-Task

When continuing a project on a different platform after quota exhaustion:
1. Run `regista plan`, open the active plan (`regista plan mostra FILE`), and inspect task states and existing output files.
2. Pass `--exclude ...` for any exhausted providers from the previous platform.
3. Resume from the first task not marked `fatto`; never redo already verified work.

## Desktop & Hard Rules

- **Desktop & browser**: never steal user focus (`references/desktop.md`).
- **Hard rules**: never publish, send external communications, or delete files without explicit user approval; preserve approved versions; verify every "done" claim before reporting.
