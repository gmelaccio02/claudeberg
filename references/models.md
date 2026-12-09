# Model Map — Customizable Routing Priors and Effort Guide

> **Customizable example:** The model names, cost tiers, and category scores below mirror the defaults shipped in `config.example.json`. Replace them with the models available on your own subscriptions and refresh live availability at any time with `regista inventory --ping` or via `regista panel`.

All live parameters used by the router live in `config.json` (`profili` and `instradamento`). Always check current provider availability and quotas with `regista status` or `regista quotas`.

## How Expected-Cost Routing Works

Delegations run through `worker "task" --category C --rubric A,D,R --cwd DIR [--verify "cmd"]`. Inspect any routing decision with `regista route --category C --rubric A,D,R` (or test offline with `regista route --demo --category C --rubric A,D,R`). Setting `instradamento.attivo: false` reverts to the simpler score-threshold mode described below.

1. **Difficulty from the rubric**: automatic scores for file count (`<=1 -> 0`, `2-4 -> 1`, `>=5 -> 2`) and context tokens (`<20K -> 0`, `20-100K -> 1`, `>100K -> 2`) combine with the director's `A,D,R` scores (`0–2` each for openness, domain, risk). Default totals: `0–2` = `facile`, `3–5` = `media`, `6+` = `difficile`; `2,2,2` is always `difficile`. `--difficulty` overrides explicitly.
2. **Eligible arms**: every `(profile, effort)` pair listed in `instradamento.bracci`, filtered by:
   - inventory status (excluded only if a ping within `giorni_validita`—default 7 days—returned `KO`),
   - tool capability (local Qwen has no file/web/shell tools),
   - vision capability (for vision categories),
   - context window (`<= 60%` of the arm's window),
   - live quota and director reserves,
   - circuit breaker (default: 3 technical errors within 30 min → 30 min cooldown).
3. **Quality `q`** (estimated probability of first-pass acceptance):
   - **Prior `p0`** from the score table below: `s = score + delta_effort` (`low -0.5`, `medium 0`, `high +0.5`, `xhigh +0.75`); `margin = s - threshold` (`facile 3`, `media 4`, `difficile 4.5`); mapped via `instradamento.qualita.tabella_p0` (`>=1 -> 0.93`, `>=0 -> 0.85`, `>=-0.5 -> 0.75`, `>=-1 -> 0.60`, `>=-2 -> 0.35`, else `0.15`).
   - **Empirical update (P7)**: Beta-Bernoulli posterior per `(arm, macro-category, difficulty)` with decay `0.98`, enabled once at least 80% of the last 30 delegations have recorded quality outcomes (`regista status`).
4. **Expected cost `E[C]`**:
   `E[C] = tokens * λ * weight + w_t * minutes + tech_penalty + verification + (1 - q) * (reliable_arm_cost + verification)`
   - Token and duration estimates use medians from the local log once enough samples exist, falling back to config priors and model speed.
   - **Shadow price `λ`** = provider group base price × scarcity of the tightest active quota window: `(burn_rate_%/h * hours_to_reset + in_flight + 1) / (remaining_% - reserve)`.
   - **Intra-group weight** reflects relative model cost within the same subscription pool (e.g., fast/budget `0.1–0.5`, standard `1.0`, top-tier `1.33–1.67`, reserve `3.0`).
   - **Verification cost**: `0` for `--verify` script, `3` for `--criteria` cross-family verifier, `12` when the director checks manually.
5. **Selection, cascade & exploration**:
   - Picks the minimum `E[C]` arm with `q >= q_min` (`facile 0.70`, `media 0.80`, `difficile 0.88`, `esame/finale 0.92`). On `media` tasks, `medium` effort acts as the default baseline (higher efforts of the same model stay as fallback).
   - With automatic checks (`--verify` or `--criteria`) on easy/medium `normale` tasks, **cascading** may start on a cheaper arm (`q >= q_min - 0.15`) and escalate up to 2 hops on failure.
   - **Thompson exploration (P8)** (10% chance, easy/medium checked tasks, `λ <= 2`) activates alongside P7 to keep empirical estimates fresh.
6. **Protections**: weekly Claude warning at 90%; director reserves protect a quota buffer on director accounts; technical failures, stalls, or 0% quota trigger automatic handoff with partial output; network failures retry with backoff without disabling providers.
7. **Response format cap**: category-specific formatting rules from `instradamento.formato_risposta` are appended automatically (short final reply, code only in files, list of modified files).

### Fallback Mode (`instradamento.attivo = false`)

Filters arms meeting the score threshold (`facile >= 3`, `media >= 4`, `difficile >= 5`), picks the lowest static cost tier (adding quota penalties under 40% and 20% remaining), breaking ties by highest score.

## Example Cost Tiers (Relative Quota Scarcity)

| Tier | Example models | Typical role |
|---|---|---|
| 0 | Local Qwen (4B / 9B) | Free, offline, zero tools (text supplied in prompt only; replies `NON_POSSO` if tools are needed) |
| 1 | Gemini Hydrogen, GPT Luna | Fast, low-cost work on generous/budget pools |
| 2 | Gemini Neon, Sonnet via AGY, GPT Terra | Balanced daily workhorses on secondary pools |
| 3 | Gemini Carbon, Opus via AGY, Claude Haiku, GPT Reserve | Heavy precision models or reserve pools |
| 4–5.5 | Sonnet / Opus on primary Claude accounts (`claude-principale`, `claude2`) | Scarce primary director quota — last resort for workers |

## Example Category Scores (1–5 Priors Across 13 Default Categories)

Edit these priors in `config.json -> profili.modelli` to match your own models and task categories:

| Example model | documenti | copioni | codice | remotion | 3d | ricerche | dati | email | esami | serie | verifica | visione | sintesi |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Local Qwen (4B easy / 9B med) | 2 | 2 | 2 | 1 | 1 | 2 | 2 | 3 | 2 | 4 | 3 | — | 3 |
| Gemini Hydrogen | 4 | 3 | 4 | 4 | 4 | 4 | 5 | 5 | 4 | 4 | 4 | 4 | 4 |
| GPT Luna | 3 | 2 | 3 | 3 | 3 | 3 | 3 | 4 | 2 | 5 | 3 | 3 | 3 |
| Gemini Neon | 5 | 4 | 5 | 5 | 5 | 5 | 5 | 4 | 5 | 2 | 5 | 4 | 5 |
| Claude Sonnet | 4 | 4 | 5 | 5 | 4 | 4 | 4 | 5 | 4 | 4 | 4 | 4 | 4 |
| GPT Terra | 4 | 3 | 4 | 3 | 3 | 3 | 4 | 3 | 3 | 2 | 3 | 4 | 4 |
| Gemini Carbon | 5 | 4 | 5 | 5 | 5 | 5 | 4 | 3 | 5 | 1 | 5 | 5 | 5 |
| Claude Opus | 5 | 5 | 5 | 5 | 4 | 5 | 5 | 5 | 5 | 3 | 5 | 5 | 5 |
| Claude Haiku | 3 | 3 | 3 | 3 | 2 | 3 | 3 | 4 | 3 | 5 | 3 | 4 | 4 |
| GPT Reserve | 2 | 2 | 3 | 2 | 2 | 2 | 3 | 3 | 2 | 4 | 2 | 3 | 2 |
| GPT Astra (paid tier) | 5 | 4 | 5 | 5 | 5 | 4 | 5 | 4 | 5 | 3 | 4 | 5 | 5 |

## Local Qwen (`qwen-locale`)

Managed automatically through a single on-demand `llama-server` process (auto-shutdown after inactivity, default 15 min, 20K context):
- **Small tier** (e.g., 4B quantized GGUF): handles `facile` tasks; stays enabled even under moderate load and stops (`OCCUPATO`, exit 75) only if free RAM falls below the configured minimum (e.g., 10%).
- **Large tier** (e.g., 9B quantized GGUF): handles `media` tasks (`--livello alto`) only when no blocking processes (e.g., heavy renderers) are running and free RAM meets `grande_ram_libera_min_percento` (default 50%); otherwise falls back to the small tier.
- Best suited for short, self-contained text transforms (classification, field extraction, formatting, small checklists in chunks of ~15 items). Avoid for open factual lookup, multi-file debugging, specialized code libraries, or vision (unless an `mmproj` multimodal projector is configured).

## Effort Guidelines

- **Avoid wasteful `max` effort** on mid-tier models: escalating to a stronger model at `medium` or `high` is usually both cheaper and more accurate than pushing a smaller model to `max`.
- **Keep `medium` as baseline** for medium-difficulty work; reserve `high`/`xhigh` for hard reasoning, audits, or fallback when a cheaper arm fails verification.
- **Measure real output tokens, not list prices**: verbose models can cost more per completed task than concise ones—check actual usage in `regista report`.
- **Respect context-tier pricing cliffs**: keep lightweight models (such as Haiku) within their standard prompt tier where applicable.
- **Vision capabilities**: mark `capacita.<profile>.visione = false` for CLIs where image input is not configured or verified so vision tasks automatically route to vision-capable arms.

## Updating & Calibrating Your Map

1. **Refresh live model availability**: run `regista inventory --ping` after CLI upgrades or plan changes (or inspect arms in `regista panel`).
2. **Calibrate with real outcomes**: attach `--verify` scripts whenever possible, use `regista check ... --id ID` for deterministic checks, and record manual reviews with `regista outcome ID ok|rifatto|scartato`. Once the learning gate is met, empirical quality automatically adjusts each arm's `q` for your actual workload.
3. **Edit scores or add models**: update `config.json` directly or through `regista panel`, then verify connectivity with `regista probe <provider>`.
