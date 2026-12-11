# CLI Reference

Complete reference for `regista`, its 23 subcommands (with English names and Italian aliases), the `bin/` wrappers, `qwen-locale`, exit codes, and environment variables. Every subcommand and option below is verified against `python3 scripts/regista.py <cmd> --help`.

---

## 1. Entry Points and Wrappers (`bin/`)

Installing via `install.sh`, `install.ps1`, or `pip install -e .` exposes five commands (on Windows `.cmd` shims or Python console scripts):

| Command | Equivalent | Purpose |
|---|---|---|
| `regista <subcmd> [...]` | `python3 scripts/regista.py <subcmd> [...]` | Main CLI for routing, diagnostics, plans, checks, and panel |
| `worker "task" [-] [opts]` | `regista run "task" [--stdin] [opts]` | Shorthand worker dispatcher (passing `-` as 2nd arg appends `stdin`) |
| `operaio-agy "task" [-] [opts]` | `regista esegui "task" [--stdin] [opts]` | Italian alias of `worker` |
| `qwen-locale [...]` | `python3 scripts/qwen_locale.py [...]` | Managed local `llama-server` helper (`pull`, `chat`, `recommend`, one-shot prompts) |
| `regista-promemoria` | `python3 scripts/hook_promemoria.py` | `UserPromptSubmit` hook for Claude Code (zero tokens on `/commands`) |

---

## 2. The Three Modes of `regista run`

`regista run` (alias `esegui`) operates in one of three modes depending on flags and `config.json`:

| Mode | Trigger | How arm/provider is chosen |
|---|---|---|
| **1. Expected-cost routing** | `--category C` with `instradamento.attivo = true` | Evaluates all eligible `(profile, effort)` arms by minimum $E[C]$ subject to $q \ge q_{\min}$ (supports `--rubric`, `--role`, `--verify`, `--criteria`, cascades, P7/P8 learning). |
| **2. Score-based fallback** | `--category C` with `instradamento.attivo = false` | Filters profiles meeting difficulty score threshold, adjusts for low quota, sorts by `(costo, -punteggio, pid)`. |
| **3. Fixed fallback chain** | No `--category` | Walks `config.catena` or `config.catene.<tipo>` (`--tipo`, `--da`, `--level`, `--provider`). |

**Manual forcing:** Passing `--model M [--effort E] [--provider F]` (with `--category`) pins a specific profile ID or model name and disables cascades and automatic failover.
**Flag compatibility:** Do not combine `--category` with `--tipo`, `--da`, or `--level`. Do not pass `--effort` without `--model`.

---

## 3. Subcommand Summary

| English command | Italian alias | Purpose |
|---|---|---|
| `regista run` | `esegui` | Dispatch a task to a worker |
| `regista route` | `instrada` | Preview arm selection and expected cost (no execution) |
| `regista explain` | `spiega` | Explain a logged delegation decision in plain language |
| `regista status` | `stato` | Dashboard of director rules, providers, quotas, learning gate, and recent runs |
| `regista quotas` | `quote` | Display or refresh remaining quotas for all providers |
| `regista probe` | `verifica` | Run a live readiness probe on one or all providers |
| `regista inventory` | `inventario` | Show model ping inventory (`--ping` refreshes live pings) |
| `regista outcome` | `esito` | Record quality outcome (`ok`, `redone`, `discarded`) for a delegation |
| `regista report` | `bilancio` | Aggregated usage report, estimated token savings, and CSV/Markdown export |
| `regista clean-log` | `pulisci-registro` | Normalize `registro.jsonl` and mark test runs to exclude from stats |
| `regista plan` | `piano` | Manage shared resumable Markdown plans (`list`, `new`, `show`, `mark`) |
| `regista check` | `controlla` | Run 6 zero-token deterministic checks (`exists`, `sections`, `json`, `words`, `links`, `scope`) |
| `regista measure` | `misura` | Estimate text tokens for files/directories against `soglia.token_lettura_min` |
| `regista category` | `categoria` | List, add, rename, or remove categories in `config.json` |
| `regista init` | — | Interactive or preset-based configuration wizard |
| `regista doctor` | `diagnosi` | Zero-token environment and configuration diagnostics |
| `regista setup` | `impostazione` | Install or uninstall Claude Code, Antigravity, and Codex host integrations |
| `regista bench` | `banco` | Run local deterministic benchmarks to calibrate `q` scores |
| `regista start` | `avvia` | Launch the configured director CLI at default or high effort |
| `regista panel` | `pannello` | Start the local web configuration and monitoring panel |
| `regista sync-agents` | `sincronizza-agenti` | Sync Claude subagent frontmatter (`~/.claude/agents/*.md`) from `config.json` |
| `regista browser-login` | — | Open isolated Playwright Chrome for Testing profile for one-time sign-in |
| `regista config` | — | Print the resolved active `config.json` path |

---

## 4. Detailed Subcommand Reference

### `regista run` (alias: `esegui`)
```text
regista run [options] compito
```

| Option | Italian alias | Values / Default | Description |
|---|---|---|---|
| `--category C` | `--categoria` | key in `profili.categorie` | Route using the model capability map / expected-cost router |
| `--rubric A,D,R` | `--rubrica` | three `0–2` ints (e.g. `1,0,1`) | Openness, domain, risk; files and context are measured automatically |
| `--difficulty D` | `--difficolta` | `easy\|medium\|hard` (`facile\|media\|difficile`) | Explicit difficulty override (takes precedence over `--rubric`) |
| `--role R` | `--ruolo` | `normal\|exam\|final` (`normale\|esame\|finale`), default `normal` | `exam`/`final` force `R=2`, `q_min=0.92`, no cascade/exploration |
| `--verify CMD` | `--verifica` | shell command | Executed in `--cwd` after each attempt (`exit 0` = pass); enables cascade |
| `--criteria FILE` | `--criteri` | path to criteria file | Cross-family verifier (text and code categories only; no `--verify`) |
| `--model M` | `--modello` | profile ID or model name | Force a specific model (disables cascade and failover) |
| `--effort E` | — | `low\|medium\|high\|xhigh` (`basso\|alto` local) | Force effort (use with `--model`) |
| `--provider P` | `--fornitore` | provider key | Restrict routing or fixed chain to provider `P` |
| `--exclude LIST` | `--escludi` | comma-separated provider keys | Skip listed providers |
| `--allow-disabled` | `--consenti-disattivati` | flag | Use a provider with `attivo: false` for this call only (config unchanged). Without it, `--provider X` on a disabled provider exits 2 with an explanation |
| `--level L` | `--livello` | `basso\|medio\|alto\|massimo` | Fixed-chain tier (without `--category`) |
| `--tipo T` | — | `predefinita\|serie\|verifica\|sintesi` | Task-type fallback chain in `config.catene` (without `--category`) |
| `--da P` | — | provider key | Start fixed chain from provider `P` |
| `--cwd DIR` | — | directory path | Working directory for the worker subprocess |
| `--input [FILE ...]` | — | 0+ file paths | Attach file contents wrapped in anti-injection markers |
| `--stdin` | — | flag | Append `stdin` to the task prompt |
| `--out FILE` | — | file path | Save the worker's reply text (protected against overwriting deliverables) |
| `--name ID` | `--nome` | `[A-Za-z0-9._-]` | Custom delegation ID prefix |
| `--lines N` | `--righe` | int, default `10` | Max lines printed from `RIASSUNTO:` to `stdout` |
| `--dry-run` | `--secco` | flag | Print chosen arm and resolved command without executing |

---

### `regista route` (alias: `instrada`)
```text
regista route --category C [options]
```

| Option | Italian alias | Values / Default | Description |
|---|---|---|---|
| `--category C` | `--categoria` | **required** | Target category |
| `--rubric A,D,R` | `--rubrica` | `0–2` triple | Openness, domain, risk |
| `--difficulty D` | `--difficolta` | `easy\|medium\|hard` (`facile\|media\|difficile`) | Explicit difficulty override |
| `--role R` | `--ruolo` | `normal\|exam\|final` (`normale\|esame\|finale`) | Task role |
| `--task TEXT` | `--compito` | string | Task text (used to detect referenced files and context size) |
| `--input [FILE ...]` | — | file paths | Included in file/context estimation |
| `--cwd DIR` | — | directory path | Base directory for relative paths |
| `--verify CMD` | `--verifica` | string | Simulate with `check = script` (`c_ver = 0`) and cascade enabled |
| `--criteria FILE` | `--criteri` | file path | Simulate with `check = criteri` (`c_ver = 3`) and cascade enabled |
| `--model M` | `--modello` | profile ID or model name | Simulate forced model |
| `--effort E` | — | effort string | Simulate forced effort (with `--model`) |
| `--provider P` | `--fornitore` | provider key | Restrict to one provider |
| `--allow-disabled` | `--consenti-disattivati` | flag | Include a provider with `attivo: false` for this call only |
| `--exclude LIST` | `--escludi` | comma-separated keys | Exclude providers |
| `--all` | `--tutti` | flag | Show estimation sources and every excluded arm with reason |
| `--explain` | `--spiega` | flag | Print plain-language explanation of why the winner won |
| `--demo` | — | flag | Run offline against `examples/demo/` synthetic data |
| `--json` | — | flag | Output machine-readable JSON |

---

### `regista explain` (alias: `spiega`)
```text
regista explain [--demo] ID
```
- `ID`: Delegation ID recorded in `registro.jsonl` (e.g., `demo-001`).
- `--demo`: Read delegation from synthetic `examples/demo/` log without touching live data.

---

### `regista status` (alias: `stato`)
```text
regista status
```
Prints active director config, split thresholds, question rules, per-provider status and cached quotas, P7/P8 learning gate coverage, inventory summary, and the 5 most recent delegations.

---

### `regista quotas` (alias: `quote`)
```text
regista quotas [--json] [--force] [--refresh-claude]
```

| Option | Italian alias | Description |
|---|---|---|
| `--json` | — | Emit raw JSON quota snapshot |
| `--force` | `--forza` | Bypass `cache_quote_secondi` (`120s`) cache |
| `--refresh-claude` | `--aggiorna-claude` | Send a minimal Haiku ping to Claude accounts with missing or >30 min old quota |

---

### `regista probe` (alias: `verifica`)
```text
regista probe [provider]
```
- Without `provider`: probes all active providers.
- With `provider`: probes only that provider (`GET /models` for `tipo: "openai"`, or minimal readiness prompt for CLI providers). Clears `login_scaduto` on success; updates exhaustion if quota is hit. Note: the CLI readiness prompt (`Reply only with the word READY.`) is a real request; `agy` has no flag to skip saving it, so each probe appears in the AGY conversation history (remove with `agy conversations clean`).

---

### `regista inventory` (alias: `inventario`)
```text
regista inventory [--ping]
```
- Without `--ping`: prints cached arm statuses (`ok`, `ko`, `incerto`, `assente`, `presunto`).
- `--ping`: runs `ping_modelli` across `agy`/`codex` models (takes a few minutes).

---

### `regista outcome` (alias: `esito`)
```text
regista outcome ID {ok,redone,discarded,rifatto,scartato} [--note TEXT]
```
- `valore`: `ok`, `redone` (`rifatto`), or `discarded` (`scartato`).
- `--note` (alias `--nota`): optional reason saved in `registro.jsonl`.

---

### `regista report` (alias: `bilancio`)
```text
regista report [--days N] [--json] [--export {csv,md}] [--output FILE]
```

| Option | Italian alias | Default | Description |
|---|---|---|---|
| `--days N` | `--giorni` | `7` | Lookback window in days |
| `--json` | — | `false` | Emit JSON summary |
| `--export FMT` | — | `None` | Export table as `csv` or `md` (prints to `stdout` unless `--output` is given) |
| `--output FILE` | `-o` | `None` | Write `--export` output to `FILE` |

---

### `regista clean-log` (alias: `pulisci-registro`)
```text
regista clean-log [--apply] [--mark-tests ID1,ID2]
```

| Option | Italian alias | Description |
|---|---|---|
| `--apply` | `--applica` | Persist normalized `registro.jsonl` with automatic backup (dry-run without this flag) |
| `--mark-tests IDS` | `--segna-prove` | Comma-separated delegation IDs to flag `prova: true` (excluded from routing stats) |

---

### `regista plan` (alias: `piano`)
```text
regista plan [list | new "topic" | show FILE | mark FILE ID STATUS]
```

| Action | Italian alias | Arguments | Description |
|---|---|---|---|
| *(none)* / `list` | `elenco` | — | List all plans under `<cartella_dati>/piani/` with status counts |
| `new` | `nuovo` | `"topic"` | Create `YYYY-MM-DD-<slug>.md` with the 9-column task table |
| `show` | `mostra` | `FILE` (full name or unique partial slug) | Print plan contents |
| `mark` | `segna` | `FILE ID STATUS` | Update row `ID` status atomically |

**Valid `STATUS` values (English -> stored canonical Italian):** `todo` (`da-fare`), `in-progress` (`in-corso`), `done` (`fatto`), `blocked` (`bloccato`).

---

### `regista check` (alias: `controlla`)
Zero-token deterministic conformance checks. Exit codes: `0` = OK, `1` = check failed (problems listed), `2` = usage/input error. Every subcommand accepts `--id <delegation_id>` to automatically record `outcome ok` when the check passes.

```text
regista check <subcommand> [args...] [--id ID]
```

| Subcommand | Italian alias | Syntax & Options | What it verifies |
|---|---|---|---|
| `exists` | `esiste` | `regista check exists FILE [FILE ...] [--id ID]` | Every listed path exists on disk |
| `sections` | `sezioni` | `regista check sections FILE [--min N] [--pattern REGEX] [--id ID]` | Count of lines matching `REGEX` (default `^#{1,3} `) is `>= N` (default `1`) |
| `json` | `json` | `regista check json FILE [--keys k1,k2,...] [--id ID]` | Valid JSON; if `--keys` (`--chiavi`) is set, every object (or list element) contains all keys |
| `words` | `parole` | `regista check words FILE [--max N] [--pattern REGEX] [--id ID]` | Every line matching `REGEX` (default `.+`, prefix stripped when `--pattern`/`--modello` given) has `<= N` words (default `9`) |
| `links` | `link` | `regista check links FILE [--id ID]` | Every relative Markdown `](...)` and HTML `href=`/`src=` link resolves to an existing file |
| `scope` | `perimetro` | `regista check scope DIR --since "YYYY-MM-DD HH:MM" [--allowed p1,p2] [--id ID]` | Every file under `DIR` modified since `--since` (`--dal`) is inside `--allowed` (`--consentiti`); ignores hidden dirs and `node_modules` |

---

### `regista measure` (alias: `misura`)
```text
regista measure FILE_OR_DIR [FILE_OR_DIR ...]
```
Estimates text tokens (`round(bytes / 3.5)`), skips binaries/dotfiles/`.git`/`node_modules`, lists files `> 2000` tokens, and compares the total against `soglia.token_lettura_min`.

---

### `regista category` (alias: `categoria`)
```text
regista category {list,add,rename,remove} [nome] [nuovo] [--like CAT] [--description TEXT] [--macro MACRO]
```

| Action | Aliases | Options / Args | Description |
|---|---|---|---|
| `list` | `lista`, `elenco` | — | Print categories, macro-categories, descriptions, and `[tools]`/`[vision]` tags |
| `add` | `aggiungi` | `nome [--like CAT] [--description TEXT] [--macro MACRO]` | Add category (copies scores/requirements from `--like`/`--come` if given; else score `3`). `--description` also accepts `--descrizione` |
| `rename` | `rinomina` | `nome nuovo` | Rename category across all profiles, macros, requirements, timeouts, and response formats |
| `remove` | `rimuovi`, `rm`, `delete` | `nome` | Remove category safely across all config sections |

All write actions validate with `valida()` and create a timestamped `config.json.bak-*` backup.

---

### `regista init`
```text
regista init [--preset PRESET] [--yes] [--output FILE] [--lang {en,it}]
```

| Option | Alias | Description |
|---|---|---|
| `--preset NAME` | — | Build from `presets/<NAME>.json` (`claude-only`, `claude-codex`, `gemini-local`, `local-only`, `copilot-cursor-local`, `everything`) |
| `--yes` | `-y` | Accept defaults non-interactively |
| `--output FILE` | `-o` | Destination path (default: `REGISTA_CONFIG` or `<repo>/config.json`) |
| `--lang L` | `--lingua` | Config language: `en` (default) or `it` |

---

### `regista doctor` (alias: `diagnosi`)
```text
regista doctor [--json] [--config FILE]
```
Runs zero-token checks on Python version, OS, config validation, writable `data_dir`, CLI binaries / OpenAI endpoints, quota caches, and Claude settings. Exits `1` if any check returns `FAIL`.

---

### `regista setup` (alias: `impostazione`)
```text
regista setup [--hosts claude,agy,codex] [--claude-dir DIR] [--yes] [--dry-run] [--uninstall]
```

| Option | Alias | Default | Description |
|---|---|---|---|
| `--hosts LIST` | — | `claude,agy,codex` | Comma-separated hosts to configure |
| `--claude-dir DIR` | — | `~/.claude` | Target Claude Code configuration directory |
| `--yes` | `-y` | `false` | Apply without interactive confirmation |
| `--dry-run` | — | `false` | Print planned changes without modifying files |
| `--uninstall` | — | `false` | Remove only claudeberg-managed entries, symlinks, and marker blocks |

---

### `regista bench` (alias: `banco`)
```text
regista bench [options]
```

| Option | Italian alias | Description |
|---|---|---|
| `--category C [...]` | `--categoria` | Filter benchmark categories |
| `--profile P [...]` | `--profilo` | Filter profile IDs or `profile:effort` arms |
| `--tasks N` | `--compiti` | Max tasks per category |
| `--parallel K` | `--paralleli` | Concurrent delegations (default `1`) |
| `--dry-run` | `--secco` | Preview planned runs, quota impact, and runtime estimate |
| `--apply` | `--applica` | Write proposed Bayesian `q` updates to `instradamento.capacita` (with backup) |
| `--yes` / `-y` | — | Skip confirmation prompt when `--apply` is set |
| `--report FILE.md` | — | Write Markdown benchmark summary |
| `--list` | — | List available tasks in `--tasks-dir` and exit |
| `--tasks-dir DIR` | — | Custom tasks directory (default `bench/tasks`) |
| `--config FILE` | — | Explicit `config.json` path |

---

### `regista start` (alias: `avvia`)
```text
regista start [--high] [--dry-run]
```
- `--high` (alias `--alto`): Launch configured director host with `effort_alto` instead of `effort_predefinito`.
- `--dry-run` (alias `--secco`): Print resolved command without launching.

---

### `regista panel` (alias: `pannello`)
```text
regista panel [--port N] [--no-browser] [--demo]
```
- `--port N` (alias `--porta`, default `8765`, range `1024–65535`): Localhost HTTP port.
- `--no-browser`: Print URL without launching a browser.
- `--demo`: Launch with synthetic demo data in an isolated temporary directory.

---

### `regista sync-agents` (alias: `sincronizza-agenti`)
```text
regista sync-agents
```
Updates `model:` and `effort:` frontmatter in `~/.claude/agents/*.md` files declared under `fornitori.<name>.subagenti`.

---

### `regista browser-login`
```text
regista browser-login [--profile {claude,agy,codex}] [--dry-run] [url]
```
- `--profile`: Isolated Playwright user-data profile (`claude`, `agy`, or `codex`; default `claude`).
- `url`: Optional URL to open (default `about:blank`).
- `--dry-run`: Print resolved browser path and launch command without opening a window.

---

### `regista config`
```text
regista config
```
Prints the resolved active `config.json` path (`REGISTA_CONFIG` if set, otherwise `<repo>/config.json`).

---

## 5. `qwen-locale` CLI Reference

```text
qwen-locale "instructions" [--level/--livello basso|medio|alto|massimo] [--input FILE ...] [--system/--sistema TEXT] [--force/--forza]
cat file | qwen-locale "instructions" -
qwen-locale status|stato | start|avvia | stop|ferma
qwen-locale pull [<name>] [--url URL] [--sha256 HEX] [--dest DIR]
qwen-locale chat [--level/--livello basso|medio|alto|massimo] [--force/--forza] [--no-browser] [--copy-key]
qwen-locale recommend [--json]
```
The web chat needs the API key (Settings > API Key, else 401); `--copy-key` copies it to the macOS clipboard without printing it. See [local-llm.md](local-llm.md) for full usage, RAM tiers, and configuration.

---

## 6. Exit Codes

| Exit code | Meaning |
|---:|---|
| `0` | Success |
| `1` | General runtime failure (all fallback providers failed, missing CLI, `doctor` found `FAIL`, `check` found defects) |
| `2` | Invalid CLI arguments, invalid `config.json` (`valida()` failed), or unsafe path/identifier |
| `3` | Network outage (`rete` retries exhausted or global `rete_giu` triggered — no provider marked exhausted) |
| `4` | Quality check failed (`ESITO: controllo-fallito` after `--verify` or `--criteria` and any cascade hops) |
| `75` | Local model busy / unavailable (`qwen-locale` `OCCUPATO`, triggering failover in `regista`) |

---

## 7. Environment Variables

| Variable | Used by | Purpose |
|---|---|---|
| `REGISTA_CONFIG` | All `regista`, `qwen-locale`, `statusline.py`, `bench.py`, `doctor.py` commands | Override path to `config.json` (ideal for multiple setups or isolated testing) |
| `CLAUDE_CONFIG_DIR` | Claude Code & `scripts/statusline.py` | Isolate a secondary Claude account (e.g., `~/.claude-2`) and match it to the right provider |
| `REGISTA_FORNITORE_CLAUDE` | `scripts/statusline.py` | Explicitly override which Claude provider key receives statusline quota snapshots |
| `REGISTA_ENABLE` | `regista run` / `route` (and `operaio-agy`) | Comma-separated providers enabled for the current process only, e.g. `export REGISTA_ENABLE=claude2` in one session; the config is not changed |
| `PLAYWRIGHT_BROWSERS_PATH` | `regista browser-login` | Custom Playwright `ms-playwright` browser cache location |
| Provider `chiave_env` (e.g. `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `LM_API_TOKEN`, `LLAMA_API_KEY`, `VLLM_API_KEY`) | `scripts/openai_compat.py` | Bearer token for OpenAI-compatible HTTP endpoints (never stored in `config.json`) |
