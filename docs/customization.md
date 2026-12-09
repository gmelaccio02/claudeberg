# Works With What You Have — Customization Guide

You do **not** need three paid subscriptions to use Steven Claudeberg. The reference `config.example.json` demonstrates a full multi-provider setup, while `regista init`, `presets/`, and `providers/` let you run with a single subscription, a free local model, pay-per-token APIs, or any combination in between.

---

## 1. Six Ready-Made Setups

Run `regista init` interactively to detect installed CLIs, API keys, and system RAM automatically, or pick the setup closest to yours below.

### Setup 1 — Claude Pro / Max Only
Route across Haiku (`low`/`medium` for simple/batch work), Sonnet (`low`/`medium` for daily tasks), and Opus (reserved for hard/final work), while holding back 20% weekly quota for the interactive director.

```bash
regista init --preset claude-only --yes
regista setup --hosts claude
regista doctor
```
- **Included providers:** `claude-principale`
- **Director host:** `claude-code`
- **Tip:** Install the statusline via `regista setup --hosts claude` so `regista` sees live 5h/weekly Claude usage automatically.

### Setup 2 — Claude Code + OpenAI Codex (ChatGPT Plus / Pro)
Keep Claude as your interactive director and cross-family reviewer while Codex absorbs coding, data, and batch tasks at a lower shadow price (`base_lambda = 0.3` vs `4.0`).

```bash
regista init --preset claude-codex --yes
regista setup --hosts claude,codex
regista doctor
```
- **Included providers:** `claude-principale`, `codex`
- **Fallback chain:** `codex -> claude-principale`
- **Director reserve:** `25%` weekly on `claude-principale`

### Setup 3 — Google Antigravity (`agy`) + Local Model
Use Google Antigravity (`agy-gemini`) as your director and tool-capable worker, paired with local **Ollama** (`base_lambda = 0`) for free text-only work (summaries, extraction, drafts, `--criteria` verification).

```bash
regista init --preset gemini-local --yes
regista setup --hosts agy
regista doctor
```
- **Included providers:** `agy-gemini`, `ollama`
- **Director host:** `agy` (`15%` weekly reserve on `agy-gemini`)
- **Note:** If you use Google's standalone `gemini` CLI instead of `agy`, add `providers/gemini-cli.json` (error-based quota tracking, since `gemini` CLI has no headless JSON quota command). If you prefer managed `llama-server` 4B/9B switching over Ollama, swap `ollama` for `providers/local-llamacpp.json` (see [local-llm.md](local-llm.md)).

### Setup 4 — 100% Local, Zero Subscriptions
Offline, privacy-first setup combining **Ollama** and a **`llama.cpp` HTTP server** (or managed `qwen-locale`). Because every provider has `base_lambda = 0`, the expected-cost engine automatically optimizes **latency + calibrated quality $q$ + rework risk**—sending easy text tasks to your small fast model and harder ones to your larger model.

```bash
regista init --preset local-only --yes
qwen-locale recommend
regista doctor
```
- **Included providers:** `ollama`, `llamacpp-server`
- **Important:** Replace placeholder model IDs in `config.json` with the exact models installed (`ollama list`), verify with `regista probe ollama`, and calibrate scores with `regista bench`.
- **Tool-assisted edits locally:** Pure HTTP OpenAI endpoints have `strumenti: false` (text-only). To let local models edit files or run shell commands, wire them through a tool-capable CLI such as `providers/aider.json` or `providers/opencode.json`.

### Setup 5 — GitHub Copilot CLI / Cursor CLI + Local Model
Combine GitHub Copilot CLI (`copilot`) and Cursor CLI (`agent`) for repository edits with local Ollama for zero-cost text tasks.

```bash
regista init --preset copilot-cursor-local --yes
regista doctor
```
- **Included providers:** `copilot`, `cursor-agent`, `ollama`
- **Next steps:** Replace `{modello}` placeholders with models available on your Copilot/Cursor plans, verify exact CLI flags with `copilot --help` and `agent --help`, run `regista probe`, and calibrate with `regista bench`.

### Setup 6 — Pay-Per-Token API With a Monthly Budget (OpenRouter / Groq)
Use `providers/openrouter.json` or `providers/groq.json` (alone or alongside a subscription). Export your API key in the environment—never put raw keys in `config.json`:

```bash
export OPENROUTER_API_KEY="sk-or-..."
regista init   # select 'openrouter' (detected automatically when OPENROUTER_API_KEY is set)
regista probe openrouter
```

In `config.json`, set your monthly cap and current per-million-token prices:

```json
"quota": {
  "metodo": "budget",
  "budget_mensile": 20,
  "valuta": "USD",
  "prezzi_per_mtok": {
    "deepseek/deepseek-chat": { "input": 0.3, "output": 1.1 },
    "anthropic/claude-sonnet-4": { "input": 3.0, "output": 15.0 }
  }
}
```
How it works: `regista` sums current-month token spend for that provider from `registro.jsonl`, computes remaining budget percentage (`R%`) with reset on the 1st of next month (UTC), and feeds `R%` and `H` into the exact same shadow-price formula $\lambda_g$ used for flat-rate plans. As your monthly spend approaches the cap, $\sigma_w$ climbs and routing shifts traffic away automatically.

---

## 2. Adding a Provider From `providers/`

`providers/` includes 23 ready-to-use templates (`agy-gemini`, `agy-claude`, `claude-code`, `claude-code-second-account`, `codex`, `local-llamacpp`, `copilot`, `cursor-agent`, `qwen-code`, `amp`, `opencode`, `kimi`, `gemini-cli`, `aider`, `cline`, `kiro`, `goose`, `ollama`, `lmstudio`, `llamacpp-server`, `vllm`, `openrouter`, `groq`).

To add one to an existing `config.json`:
1. Open `providers/<id>.json`. Copy its non-underscore fields into `fornitori.<name>`.
2. Add `<name>` to `catena` (and optional `catene.<tipo>`).
3. Copy `_profili` entries into `profili.modelli`, `_bracci` into `instradamento.bracci`, `_capacita` into `instradamento.capacita`, and `_base_lambda` into `instradamento.quota.base_lambda.<name>`.
4. Validate and test (zero tokens first):
   ```bash
   regista doctor
   regista route --category codice --rubric 1,1,1 --all
   regista probe <name>
   ```

For the full provider schema, custom `jsonl` extraction paths, and a step-by-step custom CLI example, see [providers.md](providers.md) and [providers/README.md](../providers/README.md).

---

## 3. Understanding `base_lambda` and Director Reserves

Two settings control how aggressively the router protects each subscription:

### `instradamento.quota.base_lambda` (Relative Scarcity Weight)
Think of `base_lambda` as **how reluctant you are to spend a unit of quota on that provider** when everything is equally full:

| Typical value | Meaning | Examples |
|---:|---|---|
| `0` | Free / unlimited local compute; cost is wall-clock time only | `locale-qwen`, `ollama`, `lmstudio`, `llamacpp-server`, `vllm` |
| `0.3 – 0.8` | Abundant secondary worker pool you want to use first | `codex` (secondary), `groq` |
| `1.0 – 1.5` | Balanced cloud worker pool | `agy-gemini`, `agy-claude`, `copilot`, `openrouter` |
| `4.0` | Precious primary account reserved mostly for the interactive director | `claude-principale` when Claude Code is your director |

At runtime, the router multiplies `base_lambda` by a live scarcity factor $\sigma_w \in [0.1, 5.0]$. If a `base_lambda = 1.0` provider is almost empty with 4 days left before reset, its live $\lambda$ jumps to `5.0`, automatically making another provider cheaper.

### `instradamento.riserva_regista` (Hard Quota Floor for the Director)
Reserves guarantee that background workers never exhaust your interactive director:

```json
"instradamento": {
  "riserva_regista": {
    "finestra": "weekly",
    "percento": {
      "claude-principale": 25
    }
  }
}
```
Match the reserved provider to whichever host you use as director:
- **Claude Code director:** `"claude-principale": 20` (single plan) or `25` (multi-plan).
- **Antigravity (`agy`) director:** `"agy-gemini": 15`.
- **Codex director:** `"codex": 20` with `"finestra": "unica"` (or `"weekly"` depending on your Codex quota window).
- **Local-only:** leave `"percento": {}` (no remote quota to reserve).

If you use a backup director (for example `agy-gemini` when Claude exceeds 90% weekly), you can also configure the conditional reserve in `profili.riserva_regista`:
```json
"profili": {
  "riserva_regista": {
    "fornitore": "agy-gemini",
    "lascia_percento": 15,
    "se_claude_oltre": 90
  }
}
```

---

## 4. Customizing Categories

The 13 built-in categories are a starting point. Use `regista category` to tailor them to your domain (for example `frontend`, `sql`, `devops`, `legal`)—the command updates all linked sections in `config.json`, validates the result, and saves a timestamped backup automatically:

```bash
# Inspect current categories, macro-categories, and [tools]/[vision] flags
regista category list

# Add a new category inheriting scores, requirements, and macro from 'codice'
regista category add frontend --like codice --macro codice --description "React, CSS, and TypeScript UI"

# Rename a niche category across every profile, macro, and requirement list
regista category rename copioni copywriting

# Remove a category you never use
regista category remove 3d
```

- **Macro-categories (`instradamento.macro_categorie`):** Group fine-grained categories into broader buckets (`codice`, `testi`, `dati`, `controllo`) so P7 quality learning and token-cost medians converge faster.
- **Response conciseness (`instradamento.formato_risposta`):** Optional per-category instruction appended to worker briefs (for example keeping code in files and limiting replies to 300 words).

---

## 5. Calibrating Model Scores With `regista bench`

All newly added provider templates ship with **conservative default scores (`2` or `3` out of `5`)** so unverified models never displace calibrated ones by accident. After configuring your providers and real model IDs:

```bash
# 1. Inspect planned runs and quota impact without spending tokens
regista bench --dry-run --category codice dati --tasks 1

# 2. Run calibration and save a Markdown report
regista bench --category codice dati sintesi --parallel 2 --report bench-report.md

# 3. Apply Bayesian q updates to instradamento.capacita (asks confirmation + creates backup)
regista bench --category codice dati sintesi --apply
```

Grading runs locally with standard-library `check.py` scripts (**zero judge tokens**). After calibration, normal daily usage (`--verify`, `regista check --id`, `regista outcome`) continues refining `q` once the P7 gate opens. See [bench/README.md](../bench/README.md) for adding custom benchmark tasks.

---

## 6. Changing Language (`en` / `it`)

Steven Claudeberg defaults to **English** (`"lingua": "en"`). Two independent config keys control language:

```json
{
  "lingua": "en",
  "lingua_operai": "en"
}
```
- **`lingua`** (`"en"` or `"it"`): CLI messages, help summaries, `doctor`/`status`/`explain`/`report` output, and the web panel's default language (also toggleable live via the `EN / IT` button in the panel header).
- **`lingua_operai`** (`"en"` or `"it"`): Language of system instructions injected into worker briefs (such as `istruzioni_operaio` and `formato_risposta`).
- You can also set the language at setup time with `regista init --lang it` (or `--lang en`).
- **CLI aliases:** All English and Italian subcommands and flags remain valid regardless of `lingua` (for example `regista route` and `regista instrada` are always interchangeable).

---

## 7. Worker Permissions (Default Flags and How to Tighten Them)

Headless CLI workers have no interactive terminal to answer confirmation prompts. By default, CLI provider definitions in `config.example.json` and `providers/*.json` include non-interactive approval flags (such as `--dangerously-skip-permissions` for Claude Code / Antigravity, `--dangerously-bypass-approvals-and-sandbox` for Codex, `--allow-all-tools` for Copilot, `--force` for Cursor, `--yolo` for Gemini/Qwen Code, `--yes-always` for Aider).

These flags are **strictly user configuration** inside `config.json -> fornitori.<name>.comando`—never hardcoded in Python. You can restrict any worker at any time without editing code:

- **Claude Code:** Replace `--dangerously-skip-permissions` with `"--permission-mode", "acceptEdits", "--allowedTools", "Read,Edit,Write,Glob,Grep"` (or `"Read,Glob,Grep"` for read-only analysis).
- **Codex CLI:** Replace `--dangerously-bypass-approvals-and-sandbox` with `"--sandbox", "workspace-write"` (or `"read-only"`).
- **Antigravity (`agy`) / Copilot / Cursor / others:** Remove or swap the auto-approval flag to match your CLI's `--help` policy options.

Always point `--cwd` to a dedicated project folder (never `$HOME`), audit edits with `regista check scope`, and see [safety.md](safety.md) for container/VM isolation guidance.
