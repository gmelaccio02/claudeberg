# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-29

### Added
- **"Live agents" panel tab**: shows what every agent is doing right now, refreshed every 4 seconds while the tab is open. The director's running workers always appear; any other agent can be added with a local script set in `pannello.script_diretta` (disabled by default, JSON contract in `docs/panel.md`). New read-only route `GET /api/live`.
- **Exact response cache & explicit JSONL batching (`--batch`)**: tool-free delegations in `instradamento.cache.categorie_ammesse` (`serie`, `sintesi`, `verifica`, `documenti`, `dati`, `email`, excluding `pattern_sensibili` and `--no-cache`) cache responses in `<data_dir>/cache/` (`0700`/`0600`) keyed by SHA-256 of normalized prompt + system instructions, byte-for-byte `--input` file hashes, arm, category, and criteria, with configurable `ttl_ore` (`168`), `max_mb` (`50`), `regista cache stats|clear`, and automatic invalidation on `regista outcome ID redone|discarded`; cache hits log `cache_hit: true` with `0` usage/duration and are excluded from P7 learning and quota costs. Explicit `operaio-agy --batch FILE.jsonl` / `regista run --batch FILE.jsonl` (`{id, compito, input?, out?}`) checks cache per item, packs remaining `serie` tasks within `max_elementi` (`8`), `max_token_elemento` (`1500`), and `contesto_frazione_max` (`0.35`) using random-nonce `<<<RISPOSTA-NONCE-ID>>>` markers, writes per-item `--out` files, and falls back to single execution only for missing/malformed items.
- **Richer FrugalGPT-style scorer & observational sample judge**: `controllo_e_banale()` downweights trivial `exit 0` `--verify` checks (`peso_controllo_banale: 0.35`, excluding known test runners) in both fractional Beta-Bernoulli updates and P7 gate coverage; `verifica_criteri()` supports continuous `0.0–1.0` scoring (`voto_continuo: true`, `parsa_voto_giudice()`) against criteria or the original task; `_esegui_instradato()` deterministically samples `campione_probabilita` (`0.2`, capped by `budget_campione_giorno: 10`) of passing `--verify` runs for a different-family observational judge (warns below `0.5`, never cascades when `cascata_su_campione: false`, records `"non giudicato"` if unresponsive) and logs `voto_qualita`, `peso_qualita`, `controllo_banale`, and `giudizio_campione` in `registro.jsonl`.
- **Active preference calibration & `bench --pairwise`**: `pianifica()` now reads calibrated `instradamento.capacita.<pid>.q_braccio.<effort>.<cat>` (with log-odds fallback to `capacita.<pid>.q.<cat>` and `p0_da_margine()`), `bench --apply` writes per-arm `q_braccio`, `bench --pairwise` runs blind A/B comparisons against `instradamento.preferenze.braccio_riferimento` using a cross-family judge and appends to `preferenze.jsonl` (integrated as Beta pseudo-observations in `statistiche()`), `esplorazione` supports `probabilita_per_difficolta` (`facile: 0.30`), `n_max_facile`, `p0_min_facile`, and `regista stato` reminds after 7 days without `--pairwise`.
- **Offline router evaluation in `regista report` (`bilancio`)**: compares observed quota cost (both effective $\lambda$ and `base_lambda`) and success rate of routed delegations against a configurable strong baseline (`misura.baseline_forte`, default `gemini-neon:high`, overridable with `--baseline`) and the cheapest eligible arm, reporting savings, PGR, a 10-point offline APGR-Q curve (`misura.apgr_fascia_costo`, default `[0.2, 0.8]`), exclusion counts, and a methodology transparency note across terminal, `--json`, `--export md`, and `--export csv` (disable with `--no-compare` / `--senza-confronto`).
- **Direct `qwen-locale` logging**: direct prompt runs log an entry in `registro.jsonl` (`fornitore: "locale-qwen"`, `diretta: true`, `--categoria`/`--category` defaulting to `"diretta"`), excluded from P7/window-30 but included in `regista bilancio`.
- **Exam category coherence guard**: tasks or `--input` filenames matching `instradamento.requisiti.pattern_esami` automatically override non-`esami` categories to `esami` (`ruolo="esame"`) with a warning and `categoria_dichiarata` recorded; `--categoria-fissa`/`--fixed-category` disables the override.
- **`REGISTA_RISPOSTA` for `--verify` on text tasks**: text-macro tasks with `--input` and `--verify` (and no tool-requiring task pattern) no longer require tools (allowing `qwen-locale`), passing the response file path via `REGISTA_RISPOSTA`.

### Fixed
- **Broken `--verify` pre-check & suspect cascade guard**: runs `--verify` once before delegating; shell syntax errors or exit `126`/`127` abort without launching any worker (`controllo-rotto`, exit code `5`), while an already-passing check prints a warning and continues. During cascades, identical normalized verification failures (ignoring numbers, durations, hex addresses, and temp paths) across different arms stop the cascade with `esito_qualita = "controllo-sospetto"` (exit code `5`). Both `controllo-rotto` and `controllo-sospetto` (plus earlier `ko` attempts of the same suspect delegation) are excluded from P7 Beta learning and implicit acceptance.
- **Parallel quota bursts**: before every worker launch (initial attempt, handovers, cascades, retries, and criteria verifiers), `quote.json` is re-read from disk under `quote.lock` (no network calls) so exhaustion written by parallel processes immediately triggers re-routing (or exits without launching on forced runs). Extended default quota pattern with `quota reached`, `third-party usage limit`, and `individual quota`.
- **Outcome classification & error detail extraction**: invalid model selection errors (e.g., AGY `invalid model selection`) now classify as `config` (checked before `rete`/`errore`), never retry on the same arm, exclude that arm for the delegation, and suggest `regista inventory --ping`. Error details saved to `registro.jsonl` prefer lines matching `error|ERROR|usage limit|turn.failed` instead of initial stderr warnings (e.g., Codex `WARN codex_mcp_startup`).
- **`ping_quote_claude()` closure bug**: renamed the thread loop variable (`t` $\to$ `thread`) so `uno()` no longer fails with `TypeError: 'Thread' object is not callable` when calling i18n `t(...)`.

## [0.1.1] - 2026-12-11

### Fixed
- `regista panel` with a panel already running on the port now reuses it: the session token is kept in a private (0600) runtime file and the existing tokenized URL is reopened; a port busy with something else gives a clear error instead of a traceback.
- Requesting a disabled provider explicitly (`--provider X`) no longer prints an empty table: it explains why and how to enable it.
- `regista stato` / `route` no longer print empty fragments ("(ripr. )", blank quota, empty shadow-price line).
- `regista.py` and `qwen_locale.py` resolve the skill root the same way, so symlinked installs read the same config.
- `claudeberg.egg-info/` is no longer tracked.
- On Windows the panel binds its port exclusively (`SO_EXCLUSIVEADDRUSE` instead of `SO_REUSEADDR`), so a second panel on a busy port is detected instead of silently sharing it.

### Added
- Local preference: among arms meeting `q_min`, a zero-cost local arm within `instradamento.preferenza_locale.margine` (default 10%) of the best expected cost is chosen.
- Scarcity floor for shadow prices (`instradamento.quota.soglia_scarsita`, `sigma_scarsita_min`): a provider window below 20% remaining is never treated as nearly free; the shadow-price line shows where the burn rate comes from (`history` / `delegations` / `neutral`).
- `--allow-disabled` (`--consenti-disattivati`) and `REGISTA_ENABLE=prov1,prov2` to use a disabled provider for one call or one session without changing the config.
- `qwen-locale chat --copy-key` (macOS) and clearer guidance for the chat's API key.
- Docs: rule to route mechanical text sub-tasks through `worker` (local model first) instead of internal subagents; browser notes on Playwright browser versions and anti-bot challenges; side effect of quota pings on AGY history.

## [0.1.0] - 2026-12-09

Initial public release.

### Added

- **Expected-cost routing engine** (`scripts/estensioni.py`, `scripts/regista.py`):
  - 0–10 difficulty rubric (`--rubric A,D,R` plus automatic file-count and context-token scoring) with role elevation (`exam` / `final`).
  - Hard capability filters (tools, vision, 60% context cap, 7-day model inventory ping check, provider availability, and director reserves).
  - Beta-Bernoulli quality probability estimation ($q$) with prior table, P7 learning gate ($\ge 80\%$ explicit outcomes over the last 30 delegations), geometric decay ($\gamma = 0.98$), implicit 24-hour acceptance, and P10 base-effort cap.
  - Expected-cost scoring $E[C]$ combining quota token cost, wall-clock duration, technical failure penalty, verification cost, and rework cost against the highest-$q$ reference arm.
  - Thompson-sampling exploration (P8) on eligible easy/medium auto-verified tasks.
  - Deterministic score-based routing fallback (`instradamento.attivo = false`).
- **Multi-provider quota tracking and shadow pricing**:
  - Live quota readers for `agy usage --json`, Claude statusline / `rate_limit_event` / optional Haiku ping (`--refresh-claude`), Codex session JSONL (`~/.codex/sessions/**/*.jsonl`), and passive error-based fallback.
  - Dynamic shadow price $\lambda_g$ derived from 48-hour burn-rate history, reset windows, parallel in-flight reservations (P9), and director weekly reserves (P12).
- **Quality cascade, cross-family verifier, and resilient handovers**:
  - Automatic cascade (P6) with cheap start when $E_{\text{cascata}} < E_{\text{sicuro}}$ and up to 2 escalation jumps (higher $q$ or different model family) on failed checks.
  - Shell verification (`--verify`) and cross-family LLM criteria verifier (`--criteria`, P11).
  - Circuit breaker (3 technical errors in 30 min $\to$ 30 min pause), global network outage detection (`rete_giu`), CPU-aware idle stall detection (`> 2%` process-group CPU resets idle timer), and partial-work technical handovers.
- **Local LLM integration (`scripts/qwen_locale.py`, `bin/qwen-locale`)**:
  - On-demand `llama-server` management with automatic 4B/9B hot swap based on reasoning level, blocking render processes, and free RAM (macOS `memory_pressure` and Linux `/proc/meminfo`), plus idle auto-shutdown guardian.
- **Local web configuration panel (`scripts/pannello_server.py`, `pannello/pannello.html`)**:
  - Zero-dependency single-file UI on `127.0.0.1` for viewing quotas, routing previews, logs, shared plans, savings reports, and editing validated `config.json` with automatic backups.
- **Multi-director workflow utilities**:
  - Shared Markdown task plans (`regista plan`), 6 zero-token deterministic checks (`regista check`), token estimator (`regista measure`), savings report (`regista report`), and log maintenance (`regista clean-log`).
- **English CLI aliases and offline demo**:
  - Full English aliases alongside Italian commands (`run`, `route`, `status`, `quotas`, `inventory`, `probe`, `check`, `outcome`, `report`, `plan`, `measure`, `panel`, `sync-agents`, `clean-log`, plus `bin/worker`).
  - Zero-external-CLI synthetic demo mode (`regista route --demo`) backed by `examples/demo/`.
- **Documentation and installation**:
  - Technical guides (`docs/routing.md`, `docs/safety.md`, `docs/providers.md`), `SECURITY.md`, `CONTRIBUTING.md`, `config.example.json`, skill references, platform adapters (`adapters/AGENTS.md`, `adapters/GEMINI.md`), and `install.sh`.

- **Works with what you have**:
  - `regista init` wizard (detects installed CLIs and API keys) and 6 presets (`claude-only`, `claude-codex`, `gemini-local`, `local-only`, `copilot-cursor-local`, `everything`).
  - 23 provider templates in `providers/`: Claude Code, Antigravity, Codex, Gemini CLI, GitHub Copilot CLI, Cursor, Qwen Code, Amp, OpenCode, Kimi, Aider, Cline, Kiro, Goose, llama.cpp, and OpenAI-compatible servers (Ollama, LM Studio, llama.cpp server, vLLM, OpenRouter, Groq).
  - Generic `jsonl` parser for CLIs with JSON output; OpenAI-compatible provider type with no CLI (`scripts/openai_compat.py`); pay-per-token providers with a monthly budget turned into a shadow price.
  - `regista bench`: neutral, locally checked sample tasks (8 categories) that propose success scores calibrated on the user's own models.
  - `regista category add|rename|remove|list`.
- **Diagnostics and explanations**: `regista doctor` (zero-token health check), `regista explain ID` and `route --explain` (plain-language decision breakdown), `regista report --export csv|md`, `regista start [--high]`.
- **Host integration**: `regista setup` (statusline quota feeder, `UserPromptSubmit` reminder hook in Python, Claude sub-agent templates, Antigravity/Codex adapters; with backups, `--dry-run` and `--uninstall`), `regista browser-login` (isolated Playwright profile).
- **Local model**: `qwen-locale pull` (resumable download with mandatory SHA-256 check), `chat`, `recommend` (model size by RAM/GPU).
- **Panel**: demo mode (`regista panel --demo`), English/Italian UI with contextual help, Routing tab (reserves, shadow prices, thresholds, cascade, learning, circuit breaker), full simulator on unsaved drafts, actions (outcomes, backup restore, probes, local model, plans) and SVG charts.
- **Cross-platform**: Windows support for the engine and delegation (`scripts/_piattaforma.py` layer: file locks, process trees, RAM, `.cmd` shims, UTF-8), `install.ps1`, pip entry points, `.cmd` wrappers; panel and managed local model recommended under WSL. CI on Ubuntu, macOS and Windows with Python 3.10 and 3.13.
- **Language**: English CLI and panel by default, Italian with `"lingua": "it"`; Italian command names remain valid aliases.
- **Documentation**: `docs/features.md` (27 features), `docs/method.md`, `docs/customization.md`, `docs/panel.md` (with screenshots), `docs/windows.md`, `docs/local-llm.md`, `docs/cli-reference.md`, `docs/index.md`.

### Fixed

- Codex quota reader now reads both the 5-hour and weekly windows and never clears an exhaustion recorded from a real limit error with stale session data.
- Panel: duplicating or deleting a provider no longer blocks saving; nested per-category idle timeouts are edited correctly; `codex-json` parser selectable; local-model auto-stop minimum aligned with validation.
- Quota refresh never pings disabled Claude accounts.

### Security

- Enforced `0700` directory and `0600` file permissions (with process `umask 0077`) for all runtime data, logs, backups, plans, and temporary prompt files.
- Added strict identifier validation (`[A-Za-z0-9._-]`, no `..`) and `realpath`/`commonpath` path confinement across runtime directories, plans, quota files, and `~/.claude/agents/`.
- Hardened the local web panel with per-session random `X-Regista-Token` authentication (URL fragment delivery, constant-time verification), `Host`/`Origin`/`Sec-Fetch-Site`/`X-Regista` checks, strict security headers (CSP, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `no-store`), `2 MiB` body limit, socket timeouts, concurrency semaphore, and read-only `GET` endpoints.
- Protected local `llama-server` with a per-session random `--api-key` (`0600` key file, redacted in logs) and `Authorization: Bearer` requests.
- Wrapped inter-model and external data payloads (`--input`, `--stdin`, partial work, cascade feedback, verifier materials, and `RIASSUNTO`) with random-nonce data-not-instructions markers (`incapsula_dati`).
