# Features Tour

Steven Claudeberg is a local, standard-library Python orchestrator that routes AI tasks across whatever subscriptions, APIs, and local models you have. Every feature below is verified against the current CLI and configuration schema.

> **Offline preview:** You can try routing, explanations, and the web panel without touching your real config or invoking external CLIs using `--demo` (`regista route --demo ...`, `regista explain --demo ...`, `regista panel --demo`).

---

## 1. Expected-Cost Routing and Shadow Prices

**What it is for:** Minimizing total expected cost $E[C]$ across heterogeneous providers (flat-rate subscriptions with expiring windows, pay-per-token APIs, and free local models) while enforcing a minimum quality floor $q_{\min}$.

Instead of picking the cheapest model naively, the router computes a dynamic **shadow price** $\lambda_g$ for each provider from its remaining quota ($R\%$), hours until reset ($H$), recent burn rate ($B\%/\text{h}$), in-flight parallel reservations (P9), and director reserves (P12). Expiring quota gets cheaper as reset approaches; scarce quota gets expensive.

**How to use it:**
```bash
regista route --category codice --rubric 1,1,1
regista route --demo --category codice --rubric 1,1,1 --all
```

**Example (`--demo`):**
```text
[DEMO] synthetic data from examples/demo/ (no external CLIs invoked)
Category codice (macro codice), difficulty medium [rubric; rubric files 0 + context 0 + openness 1 + domain 1 + risk 1 = 3], role normal, check director, q_min 0.80
Learning P7/P8: ACTIVE (quality outcomes 27/30 = 90.0%; requires >= 80% of last 30)
Lambda (shadow price) by group: agy-claude 0.67 [5h R84 H3 B4.667 s0.19, weekly R74 H86 B0.375 s0.45] | agy-gemini 0.96 [5h R62 H2 B11.333 s0.43, weekly R48 H54 B0.834 s0.96] | claude-principale 5.58 [weekly R58 H90 B0.5 s1.39 res25, 5h R72 H3 B7.333 s0.29] | codex 0.21 [unica R78 H320 B0.166 s0.69]
 #  arm                      provider              q   E[C] =  tok*L +  time + rewrk + verif      L  notes
 1  sonnet-agy:low           agy-claude         0.85   20.0 =    3.2 +   1.3 +   3.4 +   12   0.67  <- CHOSEN (safe)
 2  sonnet-agy:medium        agy-claude         0.95   20.5 =    5.4 +   1.9 +   1.2 +   12   0.67
 3  gemini-hydrogen:high     agy-gemini         0.85   20.9 =    3.6 +   1.8 +   3.4 +   12   0.96
```

**Config keys:** `instradamento.attivo`, `instradamento.costo.*` (`w_t_per_minuto`, `penalita_tecnica_minuti`, `verifica`, `campioni_min`, `token_predefiniti_k`, `moltiplicatore_effort`), `instradamento.quota.*` (`base_lambda`, `sigma_min`, `sigma_max`, `storia_ore`, `storia_ore_min`, `ore_finestra`, `quota_per_delega_percento`). See [routing.md](routing.md) for the complete mathematical model.

---

## 2. Difficulty Rubric (`A,D,R`) and Roles

**What it is for:** Translating task complexity into `easy` (`facile`), `medium` (`media`), or `hard` (`difficile`) consistently—combining human judgment with automatic file and context-size measurement.

You pass three `0–2` integers via `--rubric A,D,R` (**Openness**, **Domain**, **Risk**). The engine automatically adds two `0–2` scores from `--input` files and any file paths referenced in the task prompt (`f` for file count, `c` for context size in K tokens), giving a `0–10` total. Full judgment (`2,2,2`) promotes the task to `difficile` even with zero files. Passing `--role exam` (`esame`) or `--role final` (`finale`) forces `R = 2`, raises $q_{\min}$ to `0.92`, and disables cascades and exploration.

**How to use it:**
```bash
worker "Refactor date parser" --category codice --rubric 1,1,1 --cwd .
regista route --demo --category documenti --rubric 2,2,2 --role final
```

**Example:**
```text
Category codice (macro codice), difficulty easy [rubric; rubric files 0 + context 0 + openness 1 + domain 0 + risk 0 = 1], role normal, check director, q_min 0.70
```

**Config keys:** `instradamento.rubrica.*` (`file_soglie`, `contesto_soglie_k`, `facile_max`, `media_max`, `difficile_se_giudizio_pieno`), `instradamento.qualita.q_min`. See [method.md](method.md) for concrete `0/1/2` scoring examples.

---

## 3. Categories (13 Built-In) and Custom Categories

**What it is for:** Matching each task type to models with the right capabilities (tools, vision, domain strength), grouping learning statistics into 4 macro-categories (`codice`, `testi`, `dati`, `controllo`), and injecting per-category response conciseness rules (`formato_risposta`).

The default configuration ships 13 example categories (`documenti`, `copioni`, `codice`, `remotion`, `3d`, `ricerche`, `dati`, `email`, `esami`, `serie`, `verifica`, `visione`, `sintesi`). They are completely customizable: add, rename, or remove categories without hand-editing multiple JSON blocks.

**How to use it:**
```bash
regista category list
regista category add frontend --like codice --macro codice --description "React and CSS components"
regista category rename copioni copywriting
regista category remove 3d
```

**Example (`regista category list`):**
```text
documenti        testi      documents and functional manuals
copioni          testi      short scripts and creative copy
codice           codice     code and automation [tools]
remotion         codice     videos with Remotion (React/TS) [tools]
3d               codice     3D: Blender Python, three.js [tools]
ricerche         dati       web research and source synthesis [tools]
dati             dati       data analysis and statistics
email            testi      email and communications
esami            testi      rigorous exam and study materials
serie            dati       batch extraction and classification
verifica         controllo  verification and compliance checks
visione          controllo  images, screenshots, scanned PDFs [vision]
sintesi          testi      structured notes and summaries of long documents
```

**Config keys:** `profili.categorie`, `instradamento.macro_categorie`, `instradamento.requisiti.categorie_con_strumenti`, `instradamento.requisiti.categorie_con_visione`, `instradamento.formato_risposta`, `esecuzione.inattivita_per_categoria`.

---

## 4. Profiles, Arms, Levels, and Effort

**What it is for:** Separating **providers** (CLIs/APIs), **model profiles** (model ID + capability scores), and **arms** (`profile:effort` pairs evaluated by the expected-cost router).

- **Levels** (`basso`, `medio`, `alto`, `massimo`) are used by fixed fallback chains (`--level`) and subagent sync.
- **Efforts** (`low`, `medium`, `high`, `xhigh`, or `basso`/`alto` for `qwen-locale`) are used by expected-cost routing arms. If a model template embeds `{effort}` (such as `model-name-{effort}`), the separate CLI effort flag is dropped automatically.
- **Base-effort cap (P10):** On `media` tasks, if a profile's `medium` arm already meets $q_{\min}$, higher efforts of the same profile are demoted to reserve so medium tasks do not over-spend.
- **Manual forcing:** `--model M [--effort E] [--provider F]` pins a specific profile ID or model name and disables cascades and automatic failover.

**How to use it:**
```bash
regista run "Review API schema" --category codice --model sonnet-agy --effort medium --cwd . --dry-run
```

**Example:**
```text
ROUTING: difficulty media (predefinita), forzato: agy-claude/claude-sonnet-5-5-medium
DRY RUN (not executing): agy-claude/claude-sonnet-5-5-medium [sonnet-agy:medium]
  command: agy --model claude-sonnet-5-5-medium --output-format stream-json --dangerously-skip-permissions -p '<TASK>'
```

**Config keys:** `livelli`, `fornitori.<name>.modelli`, `fornitori.<name>.livelli_ammessi`, `profili.modelli.<pid>`, `instradamento.bracci.<pid>`, `instradamento.capacita.<pid>` (including `effort_cambia_modello`), `instradamento.qualita.delta_effort`, `instradamento.qualita.effort_base`.

---

## 5. Task-Specific Fallback Chains

**What it is for:** Dispatching tasks without expected-cost routing when you want a deterministic provider order—for example putting a free local model first for batch work (`serie`), checks (`verifica`), or summaries (`sintesi`).

`regista run` supports three modes:
1. **Expected-cost routing** (`--category C` with `instradamento.attivo = true`).
2. **Score-based fallback** (`--category C` with `instradamento.attivo = false`).
3. **Fixed chain** (without `--category`, using `catena` or `catene.<tipo>` via `--tipo`, `--level`, `--da`, or `--provider`).

**How to use it:**
```bash
regista run "Classify 20 support tickets" --tipo serie --level basso --cwd . --dry-run
regista run "Draft release notes" --da agy-claude --level medio --cwd . --dry-run
```

**Example:**
```text
DRY RUN (not executing): chain locale-qwen/basso > agy-gemini/basso > agy-claude/basso > claude-principale/basso > claude2/basso
DRY RUN (not executing): chain agy-claude/medio > claude-principale/medio > claude2/medio
```

**Config keys:** `catena`, `catene` (`serie`, `verifica`, `sintesi`), `fornitori.<name>.livello_predefinito`.

---

## 6. Director Quota Reserves

**What it is for:** Preventing background workers from draining the subscription that runs your interactive director session.

Two complementary mechanisms protect your primary account:
- **Static weekly reserve (P12):** Workers skip any provider whose weekly remaining quota drops at or below `instradamento.riserva_regista.percento.<provider>` (default `25%` on `claude-principale` and `claude2`). Even before hitting the floor, approaching the reserve drives scarcity $\sigma_w$ sharply upward so routing shifts traffic away naturally.
- **Conditional backup reserve:** When primary Claude weekly usage exceeds `se_claude_oltre` (`90%`), an alert fires and `profili.riserva_regista` holds back `15%` on `agy-gemini` so your backup director stays ready.

**How to use it:** Configured declaratively; visible in `regista route` (`res25`) and `regista status`.

**Example:**
```text
Lambda (shadow price) by group: ... | claude-principale 5.58 [weekly R58 H90 B0.5 s1.39 res25, 5h R72 H3 B7.333 s0.29]
```

**Config keys:** `instradamento.riserva_regista` (`finestra`, `percento`), `profili.riserva_regista` (`fornitore`, `lascia_percento`, `se_claude_oltre`), `registi.<host>.fornitori_propri`.

---

## 7. Automatic Failover, Network Resilience, and Circuit Breaker

**What it is for:** Keeping delegations running reliably when a provider hits 0% quota, stalls, loses network connectivity, or has an expired login—without losing partial work.

| Event | Engine behavior | Exit code |
|---|---|---:|
| **Quota exhausted (`0%` or `pattern_quota`)** | Parses reset timestamp from 4 formats (`\|epoch`, ISO-8601, `resets in 2h 30m`, `resets at 8:30pm (TZ)`) or applies exponential backoff (`60 -> 120 -> 240` min). Hands off partial work to the next arm. | `0` if fallback succeeds, else `1` |
| **Idle worker stall** | Waits `inattivita_minuti` (`5` min default; `20` min for `remotion` and `3d`). Before killing, checks process-group CPU (`> 2%` resets the timer so quiet builds/renders survive). On true stall, terminates the process group and hands off partial work (up to `20,000` chars + modified files in `--cwd`). | `0` if fallback succeeds, else `1` |
| **`NON_POSSO` or `occupato` (exit `75`)** | Local or busy worker declines cleanly; engine fails over immediately to the next eligible arm. | `0` if fallback succeeds, else `1` |
| **Network outage (`pattern_rete`)** | Retries the **same** provider with backoff (`[60, 120, 240]` s) without marking it exhausted. If `rete_giu` triggers ($\ge 3$ network failures across $\ge 2$ providers within `10` min), stops immediately. | `3` |
| **Expired login (`pattern_login`)** | Marks provider `login_scaduto` and skips it on subsequent runs until re-authenticated and cleared with `regista probe <provider>`. | `0` if fallback succeeds, else `1` |
| **Circuit breaker (`interruttore`)** | `3` technical errors (`errore`, `fermo`, `login`—never `rete`, `quota`, or `occupato`) on the same arm within `30` min pause **that arm** for `30` min, then auto-recover. | — |

**How to use it:** Automatic on every `regista run` / `worker` call. Recover an expired login with:
```bash
regista probe codex
```

**Config keys:** `esecuzione.inattivita_minuti`, `esecuzione.inattivita_per_categoria`, `esecuzione.attese_rete_secondi`, `esecuzione.riprova_quota_senza_orario_minuti`, `esecuzione.max_caratteri_lavoro_parziale`, `instradamento.interruttore`, `instradamento.rete_giu`, `fornitori.<name>.pattern_quota`, `fornitori.<name>.pattern_login`.

---

## 8. Quality Cascade (P6)

**What it is for:** Trying a cheaper arm first when an automatic check (`--verify` or `--criteria`) can catch mistakes, and escalating only if the check fails.

On `facile` and `media` `normale` tasks with an automatic check:
- If an arm with $q \ge q_{\min} - 0.15$ yields lower expected cascade cost than the `safe` arm, execution starts there (`mode: cascata`).
- If verification returns `KO`, the engine jumps (up to `2` hops) to an untried arm that either increases $q$ by at least `+0.05` or belongs to a different model family, prepending a `[CASCATA]` block with the failure reason, modified files, and previous output tail.
- Never cascades on `difficile`, `esame`, `finale`, or `--model`-forced tasks. If all hops fail verification, the engine saves the output and exits with code `4` (`ESITO: controllo-fallito`).

**How to use it:**
```bash
worker "Fix date parser edge cases" --category codice --rubric 1,0,0 --cwd . --verify "pytest -q"
```

**Example (`regista route --demo --category codice --rubric 1,0,0 --verify "pytest -q"`):**
```text
Category codice (macro codice), difficulty easy [rubric; rubric files 0 + context 0 + openness 1 + domain 0 + risk 0 = 1], role normal, check script, q_min 0.70
 #  arm                      provider              q   E[C] =  tok*L +  time + rewrk + verif      L  notes
 1  gpt-6-luna:low           codex              0.79    2.1 =    0.1 +   1.1 +   1.0 +    0   0.21  <- CHOSEN (safe)
 2  gpt-6-luna:medium        codex              0.85    2.5 =    0.1 +   1.7 +   0.7 +    0   0.21
 3  gemini-hydrogen:low      agy-gemini         0.89    3.0 =    1.5 +   0.9 +   0.5 +    0   0.96
```

**Config keys:** `instradamento.cascata.*` (`salti_max`, `tolleranza_q`, `salto_q_min`, `timeout_verifica_secondi`).

---

## 9. Verification (`--verify`, `--criteria`, and `regista check`)

**What it is for:** Catching defects automatically at zero or minimal token cost instead of spending director tokens reviewing every line.

Three verification layers:
1. **`--verify "<cmd>"`:** Runs a shell command inside `--cwd` after each attempt (exit `0` = pass, timeout `300s`). Zero judge tokens; enables cascading.
2. **`--criteria FILE` (P11 cross-family judge):** For text and code tasks without a test script (10 allowed categories; excludes `remotion`, `3d`, `visione`). Picks the first available arm in `verificatore.ordine` from a **different model family** than the worker, inspects up to `40,000` chars (split 50/50 between reply and modified non-binary files), returns `OK` or `KO: reason`, and logs the judge run with `ruolo: "verificatore"` so it does not skew worker stats.
3. **`regista check` (`controlla`) — 6 deterministic zero-token checks:**
   - `exists` (`esiste`): verify files exist.
   - `sections` (`sezioni`): verify minimum heading count (`--min`, `--pattern`).
   - `json`: validate JSON syntax and required keys (`--keys`).
   - `words` (`parole`): enforce maximum word count per matching line (`--max`, `--pattern`).
   - `links` (`link`): verify local Markdown/HTML relative links exist on disk.
   - `scope` (`perimetro`): verify only allowed files changed since `--since "YYYY-MM-DD HH:MM"` (`--allowed`).
   - Passing `--id <delegation_id>` to any passing check automatically records `outcome ok` in `registro.jsonl`.

**How to use it:**
```bash
regista check exists docs/routing.md docs/local-llm.md
regista check sections docs/routing.md --min 5
regista check scope . --since "2026-12-09 10:00" --allowed docs/features.md --id del-042
```

**Example:**
```text
OK (2 files checked)
OK (15 sections)
```

**Config keys:** `instradamento.verificatore.*` (`categorie`, `ordine`, `max_caratteri`), `instradamento.cascata.timeout_verifica_secondi`.

---

## 10. Outcomes, Learning (P7 Gate & P8 Thompson), and Log Cleanup

**What it is for:** Replacing static capability priors with empirical pass rates from your own tasks, without poisoning the router on sparse or unrated data.

- **Recording outcomes:** `--verify`, `--criteria`, `regista check ... --id ID`, or manual `regista outcome ID ok|redone|discarded [--note "..."]`.
- **P7 learning gate:** Inspects the last `30` completed non-verifier, non-test delegations. Posterior Beta-Bernoulli updates (decay $\gamma = 0.98$, prior strength $n_0 = 6$) activate **only** when $\ge 80\%$ (`24/30`) have an explicit quality outcome. Unrated runs older than `24h` receive implicit credit (`+0.5` weight) once P7 is active, but never count toward opening the gate.
- **P8 Thompson sampling:** When P7 is active on `facile`/`media` `normale` tasks with an automatic check, `10%` of delegations sample $q_t \sim \text{Beta}(\alpha, \beta)$ over under-sampled arms ($n < 10$, $p_0 \ge 0.6$, $\lambda_g \le 2$) to discover faster or cheaper models safely.
- **Log maintenance:** `regista clean-log` previews (and with `--apply`, writes with backup) log normalization and `--mark-tests ID1,ID2` exclusions so test runs never distort routing stats.

**How to use it:**
```bash
regista outcome demo-023 ok --note "tests pass"
regista clean-log
regista clean-log --mark-tests test-01,test-02 --apply
```

**Example (`regista clean-log`):**
```text
Log cleanup (93 lines): relabeled 'rete' 0, model filled 0, arm 0, category 0, macro 0, marked tests 0
Dry run: no changes written (add --apply to write; automatic backup)
```

**Config keys:** `instradamento.apprendimento.*` (`finestra_deleghe`, `soglia_esiti_percento`), `instradamento.qualita.*` (`priore_n0`, `decadimento`, `accettazione_implicita_ore`, `accettazione_implicita_peso`), `instradamento.esplorazione.*`.

---

## 11. Report, Token Savings, and Export

**What it is for:** Measuring how much work ran off your primary director quota, spotting underperforming providers/levels, and exporting data for spreadsheets or reviews.

Savings equal tokens (`input + output`) processed by successful, non-redone delegations outside the director's own providers **plus** `misura.costo_avvio_operaio_claude` (`45,000` startup tokens) per avoided internal Claude subagent. `regista report` also emits automatic suggestions whenever a `(category, provider, level)` group has $\ge 30\%$ redone runs (on $\ge 5$ rated) or a provider exceeds `40%` failovers.

**How to use it:**
```bash
regista report --days 30
regista report --days 30 --json
regista report --days 30 --export csv --output report.csv
regista report --days 30 --export md --output report.md
```

**Example:**
```text
Report for last 30 days: 48 delegations
  agy-claude           7 delegations,   7 ok,  0 failovers, avg   70.3s, tokens in/out 250000/46800
  agy-gemini          28 delegations,  28 ok,  0 failovers, avg   52.2s, tokens in/out 796000/138600
  codex                6 delegations,   6 ok,  0 failovers, avg   30.7s, tokens in/out 85000/14000
  locale-qwen          7 delegations,   7 ok,  0 failovers, avg   34.9s, tokens in/out 33800/7510
Successful tasks outside Claude accounts: 45, tokens processed: 1297610
ESTIMATE Claude tokens saved: 3322610 (processed tokens + 45000 startup overhead per avoided Claude worker)
```

**Config keys:** `misura.costo_avvio_operaio_claude`, `misura.soglia_rifatti_percento`, `registi.<host>.fornitori_propri`.

---

## 12. Context Size Estimator (`regista measure`)

**What it is for:** Measuring text files and directories before reading them in the director session, using the same `round(bytes / 3.5)` heuristic as the automatic rubric.

Automatically skips binary files, dotfiles/hidden folders, `.git`, and `node_modules`, deduplicates symlinks via `realpath`, lists files exceeding `2,000` tokens, and flags when the total crosses `soglia.token_lettura_min` (`30,000` tokens).

**How to use it:**
```bash
regista measure docs/routing.md docs/local-llm.md
```

**Example:**
```text
      9189 tok  (    32160 byte)  docs/routing.md
      4000 tok  (    14000 byte)  docs/local-llm.md
Total: 2 text files, 46160 bytes, ~13189 tokens (threshold: 30000)
```

**Config keys:** `soglia.token_lettura_min`.

---

## 13. Shared Plans and Mid-Project Resume (`regista plan`)

**What it is for:** Storing multi-step project state in a Markdown table on disk (`<cartella_dati>/piani/YYYY-MM-DD-<slug>.md`) so any director—or a new session after quota exhaustion—can resume from the first incomplete row without repeating verified work.

**How to use it:**
```bash
regista plan new "api-v2-migration"
regista plan list
regista plan show api-v2-migration
regista plan mark api-v2-migration A in-progress
```

**Example:**
```text
2026-12-09 14:40  2026-12-09-api-v2-migration.md  1 tasks: 0 done, 0 in-progress, 1 todo, 0 blocked
Task A -> in-corso
```

**Config keys:** `esecuzione.cartella_dati` (plans live under `<cartella_dati>/piani/`).

---

## 14. Interchangeable Directors (`regista start` and Adapters)

**What it is for:** Running the exact same director method, CLI commands, worker pool, and shared plans from **Claude Code**, **Google Antigravity (`agy`)**, or **OpenAI Codex CLI**.

`regista start` launches your configured director host at default (`medium`) effort, or `--high` when needed. Each host declares its `fornitori_propri` (for savings accounting and reserves) and optional `vietati` (models never used as director for that host; the global list is `regista.modelli_vietati`). Adapter instruction files (`adapters/GEMINI.md`, `adapters/AGENTS.md`) are installed automatically by `regista setup`.

**How to use it:**
```bash
regista start --dry-run
regista start --high --dry-run
```

**Example:**
```text
claude --model opus --effort medium
```

**Config keys:** `regista` (`host`, `modello`, `effort_predefinito`, `effort_alto`, `modelli_vietati`, `avvio`), `registi.claude`, `registi.agy`, `registi.codex`.

---

## 15. Managed Local LLM (`qwen-locale`)

**What it is for:** Running any local GGUF model through `llama-server` at zero quota cost ($\lambda = 0$) with automatic hardware safeguards.

Highlights:
- **Two model sizes:** Small model (`locale.modello`, always ready above `10%` free RAM) + large model (`locale.modello_grande`, auto-loaded for `alto`/`massimo` when free RAM $\ge 50\%$ and no blocking render runs, waiting up to `10` min if the small model is busy).
- **Render lock:** Detects active processes matching `locale.processi_bloccanti` (e.g., headless Blender, Remotion) and keeps requests on the small model.
- **Auto-stop (`guardiano`):** Polls `/slots` every `30s` and stops `llama-server` after `15` min idle (`spegni_dopo_minuti`).
- **Model management & chat:** `qwen-locale recommend` inspects RAM/GPU; `qwen-locale pull` downloads GGUF files with HTTP `Range` resume, disk checks, and mandatory SHA-256 verification; `qwen-locale chat` opens the local web UI.

**How to use it:**
```bash
qwen-locale recommend
qwen-locale pull small-4b   # name of an entry you defined in locale.modelli (see local-llm.md)
qwen-locale pull --url https://example.org/model-q4.gguf --sha256 <HEX>   # or a direct URL + checksum
qwen-locale chat --no-browser
qwen-locale status
```

**Example (`qwen-locale recommend`):**
```text
Detected total RAM: 16.0 GB (tier 16 GB)
GPU: Apple M4 (unified memory / Metal)
Recommended size: 4-9B Q4 (Q4_K_M / Q4_K_XL)
Strategy: Recommended pair: 4B Q4 always ready + 7-9B Q4 for high/max levels when free RAM >= 50%.
Note: Compatible with any GGUF model (e.g. Qwen, Llama, Gemma, Mistral families). No download performed.
```

**Config keys:** `locale.*` (`host`, `porta`, `modello`, `modello_grande`, `livelli_grande`, `contesto`, `spegni_dopo_minuti`, `ram_libera_min_percento`, `grande_ram_libera_min_percento`, `attesa_occupato_minuti`, `processi_bloccanti`, `processi_esclusi`, `livelli`, `modelli`, `cartella_modelli`). Full guide in [local-llm.md](local-llm.md).

---

## 16. OpenAI-Compatible and Pay-Per-Token Budget Providers

**What it is for:** Connecting any OpenAI-compatible HTTP endpoint—local (**Ollama**, **LM Studio**, **llama.cpp server**, **vLLM**) or cloud pay-per-token (**OpenRouter**, **Groq**, custom gateways)—using only Python's standard library (`scripts/openai_compat.py`).

- API keys are read strictly from environment variables (`chiave_env`) and masked from logs and error messages.
- For pay-per-token providers, `"quota": {"metodo": "budget", "budget_mensile": 20, "valuta": "USD", "prezzi_per_mtok": {...}}` computes current-month spend from `registro.jsonl` and converts remaining monthly budget into a remaining percentage and reset date (`1st of next month UTC`)—feeding directly into the same shadow-price formula $\lambda_g$ used for flat-rate subscriptions.

**How to use it:** Enable `providers/ollama.json`, `providers/lmstudio.json`, `providers/llamacpp-server.json`, `providers/vllm.json`, `providers/openrouter.json`, or `providers/groq.json` (via `regista init` or `config.json`), export the key if remote, and test:
```bash
export OPENROUTER_API_KEY="sk-or-..."
regista probe openrouter
```

**Example (`providers/openrouter.json`, abbreviated — prices are placeholders to update):**
```json
"openrouter": {
  "tipo": "openai",
  "url": "https://openrouter.ai/api/v1",
  "chiave_env": "OPENROUTER_API_KEY",
  "parser": "openai",
  "strumenti": false,
  "modelli": {"basso": "deepseek/deepseek-chat", "medio": "openai/o3-mini", "alto": "anthropic/claude-sonnet-4"},
  "quota": {
    "metodo": "budget", "budget_mensile": 20, "valuta": "USD",
    "prezzi_per_mtok": {"deepseek/deepseek-chat": {"input": 0.3, "output": 1.1}}
  }
}
```
With a $20 budget and $5 already spent this month, the provider reports 75% remaining until the 1st of next month, and its shadow price rises as the remaining share shrinks.

**Config keys:** `fornitori.<name>.tipo: "openai"`, `url`, `chiave_env`, `headers`, `parser: "openai"`, `strumenti: false`, `quota.metodo` (`"locale"` or `"budget"`), `quota.budget_mensile`, `quota.valuta`, `quota.prezzi_per_mtok`.

---

## 17. Ready-to-Use Templates for 10+ CLIs (and Generic `jsonl` Parser)

**What it is for:** Connecting external AI CLIs without writing custom Python parsers.

The `providers/` directory ships **23 templates** (17 CLI tools + 6 OpenAI-compatible HTTP backends): `agy-gemini`, `agy-claude`, `claude-code`, `claude-code-second-account`, `codex`, `local-llamacpp`, `copilot`, `cursor-agent`, `qwen-code`, `amp`, `opencode`, `kimi`, `gemini-cli`, `aider`, `cline`, `kiro`, `goose`, `ollama`, `lmstudio`, `llamacpp-server`, `vllm`, `openrouter`, and `groq`.

The built-in generic `"parser": "jsonl"` extracts text, token usage, and errors from any NDJSON or single-JSON CLI using declarative dotted field paths (`testo`, `filtro_tipo`, `uso_input`, `uso_output`, `errore`, `json_unico`).

**How to use it:** Pick templates during `regista init`, or copy a template from `providers/` into `config.json`. See [providers/README.md](../providers/README.md) and [providers.md](providers.md).

**Example (the `jsonl` block of `providers/copilot.json`):**
```json
"parser": "jsonl",
"jsonl": {
  "testo": ["result.text", "result", "message.content", "content", "text"],
  "filtro_tipo": {"campo": "type", "valori": ["result", "assistant.message", "message"]},
  "uso_input": "result.usage.inputTokens",
  "uso_output": "result.usage.outputTokens",
  "errore": "error.message",
  "json_unico": false
}
```
The first path in `testo` that exists wins; only lines whose `type` is in `valori` are read.

**Config keys:** `fornitori.<name>.parser: "jsonl"`, `fornitori.<name>.jsonl.*`.

---

## 18. Configuration Wizard (`regista init`) and Presets

**What it is for:** Generating a minimal, valid `config.json` in under two minutes containing **only** the providers you actually use—instead of editing a 1,300-line example file.

`regista init` scans `PATH` and environment variables (zero tokens), measures RAM to suggest a local model tier, and builds a validated config from `presets/*.json`: `claude-only`, `claude-codex`, `gemini-local`, `local-only`, `copilot-cursor-local`, and `everything`.

**How to use it:**
```bash
regista init
regista init --preset claude-codex --yes --lang en
```

**Example:**
```text
Steven Claudeberg - Configuration Wizard
Using preset 'claude-codex': Two-subscription setup combining Claude Code as director/reviewer with OpenAI Codex CLI as primary worker.
Detected RAM: 16.0 GB -> recommended local model size: 4-9B Q4
Configuration written to: /path/to/config.json
Enabled providers (2): claude-principale, codex
Fallback chain: codex -> claude-principale
```

**Config keys:** Generates top-level `lingua`, `lingua_operai`, `fornitori`, `catena`, `catene`, `regista`, `registi`, `profili`, `instradamento`.

---

## 19. Environment Diagnostics (`regista doctor`)

**What it is for:** Checking Python version, platform, `config.json` validation, writable `data_dir`, CLI binaries / OpenAI endpoints, quota caches, and Claude Code host hooks—at **zero token cost**, returning `OK`, `WARN`, or `FAIL` with actionable hints (exit code `1` if any `FAIL`).

**How to use it:**
```bash
regista doctor
regista doctor --json
```

**Example:**
```text
[OK]   python                   Python 3.13.9
[OK]   config                   /path/to/config.example.json
[OK]   data_dir                 /path/to/.local/share/claudeberg
[OK]   provider:agy-gemini      CLI 'agy' -> /path/to/bin/agy
[WARN] quota:agy-gemini         no cached AGY quota yet
       hint: No cached AGY quota yet; run 'regista quotas' once signed in to agy.
[OK]   provider:locale-qwen     CLI 'qwen-locale' -> /path/to/bin/qwen-locale
[OK]   quota:locale-qwen        local (zero quota cost)
```

**Config keys:** Reads active config (`REGISTA_CONFIG` or `--config`).

---

## 20. Plain-Language Explanations (`regista explain` and `route --explain`)

**What it is for:** Inspecting *why* a past delegation or a planned route chose a specific arm, including the cost breakdown, quota pressure, runner-up margin, and excluded arms.

**How to use it:**
```bash
regista explain --demo demo-001
regista route --demo --category codice --rubric 1,1,1 --explain
```

**Example (`regista explain --demo demo-001`):**
```text
Delegation demo-001 (2026-12-07T16:34:58Z) — category: codice, difficulty: facile, control: script
Task: Add unit tests for date parser in acme-api
Executed on: gemini-hydrogen:low (provider 'agy-gemini'), outcome: ok (director outcome: ok), duration: 24.0s, tokens in/out: 14000/1800.
Recorded routing values: E[C] = 18.0, estimated q = 88%, lambda = 1.0 (quota before: {'weekly': 70.0}, after: {'weekly': 69.5}).
Explanation:
Winner: gpt-6-luna:low on provider 'codex' (mode: sicuro, estimated success q = 79% vs minimum q_min = 70%).
Expected cost E[C] = 2.1 = first attempt 1.1 (tokens*lambda 0.1 for 3.1K tok + time/tech 1.1 for 0.4 min) + verification 0.0 (script) + expected rework 1.0 (21% chance of retry).
Runner-up: gpt-6-luna:medium on 'codex' with E[C] = 2.5 (q = 85%), behind by +0.4.
```

**Config keys:** Reads `registro.jsonl`, `quote.json`, and active `instradamento`.

---

## 21. Host Integration Setup (`regista setup` and `sync-agents`)

**What it is for:** Wiring Steven Claudeberg into **Claude Code**, **Antigravity (`agy`)**, and **Codex CLI** non-destructively, with idempotent updates, timestamped `settings.json` backups, and clean `--uninstall`.

What `regista setup` manages:
- **Claude Code (`claude`):** Links/copies the skill into `~/.claude/skills/claudeberg`, copies starter subagent templates (`worker.md`, `worker-opus.md`) into `~/.claude/agents/` (preserving user edits), installs `scripts/statusline.py` (automatically chaining any existing `statusLine` via `--chain`), and registers the `UserPromptSubmit` reminder hook (`scripts/hook_promemoria.py`).
- **Antigravity (`agy`):** Copies the skill into `~/.gemini/antigravity-cli/skills/claudeberg` and merges a marked `<!-- BEGIN claudeberg -->` block from `adapters/GEMINI.md` into `~/.gemini/GEMINI.md`.
- **Codex CLI (`codex`):** Merges a marked block from `adapters/AGENTS.md` into `~/.codex/AGENTS.md`.
- **`regista sync-agents`:** Keeps frontmatter `model:` / `effort:` in `~/.claude/agents/*.md` synchronized with `fornitori.<name>.subagenti`.

**How to use it:**
```bash
regista setup --dry-run
regista setup --hosts claude,codex --yes
regista setup --uninstall
regista sync-agents
```

**Example (`regista setup --dry-run`):**
```text
Dry-run (no files modified):
  [symlink] ~/.claude/skills/claudeberg -> /path/to/claudeberg
  [copy] ~/.claude/agents/worker-opus.md <- /path/to/claudeberg/templates/agents/worker-opus.md
  [copy] ~/.claude/agents/worker.md <- /path/to/claudeberg/templates/agents/worker.md
  [update] ~/.claude/settings.json (statusLine, hooks.UserPromptSubmit)
  [copy] ~/.gemini/antigravity-cli/skills/claudeberg <- /path/to/claudeberg
  [create] ~/.gemini/GEMINI.md (claudeberg block)
  [create] ~/.codex/AGENTS.md (claudeberg block)
```

**Config keys:** `fornitori.<name>.subagenti`, `regista.host`.

---

## 22. Local Model Calibration (`regista bench`)

**What it is for:** Calibrating quality estimates (`q`) against your actual configured models using 14 small, neutral, locally verified tasks across 8 categories (`codice`, `documenti`, `dati`, `sintesi`, `email`, `verifica`, `ricerche`, `copioni`)—consuming **zero judge tokens**.

Each task runs in an isolated temporary directory and is graded deterministically by a stdlib `check.py`. Proposed Bayesian updates (`(successes + q_current * n0) / (total + n0)`) are applied to `instradamento.capacita.<profile>.q.<category>` only when you pass `--apply` (with confirmation and a timestamped backup).

**How to use it:**
```bash
regista bench --list
regista bench --dry-run --category codice --tasks 1
regista bench --category codice dati --parallel 2 --report bench.md --apply
```

**Example (`regista bench --list`):**
```text
Benchmark tasks in /path/to/claudeberg/bench/tasks (14 total):
  codice       bugfix_csv_stats         [tools    ] 120s  Fix CSV numeric summary helper
  codice       cli_slugify              [tools    ] 120s  Implement URL slugify library and CLI
  dati         sales_aggregation        [tools    ] 120s  Aggregate completed sales metrics from CSV to JSON
  ...
```

**Config keys:** `instradamento.bracci`, `instradamento.capacita.<profile>.q`, `instradamento.apprendimento.priore_n0` (fallback `instradamento.qualita.priore_n0`). See [bench/README.md](../bench/README.md).

---

## 23. Isolated Agent Browser Login (`regista browser-login`)

**What it is for:** Signing into web apps once inside an isolated Playwright **Chrome for Testing** profile (`~/.cache/playwright-claudeberg[-agy|-codex]`) so Playwright-based automation can reuse the session—without ever opening or touching your personal Chrome browser.

**How to use it:**
```bash
regista browser-login --profile claude https://example.com
regista browser-login --profile codex --dry-run
```

**Example (`--dry-run` when Playwright Chromium is installed):**
```text
Profile: ~/.cache/playwright-claudeberg-codex
Browser: ~/.cache/ms-playwright/chromium-XXXX/chrome-linux64/chrome
Command: ... --user-data-dir=... --no-first-run about:blank
```

**Config keys:** None (respects `PLAYWRIGHT_BROWSERS_PATH`).

---

## 24. Status, Quotas, Inventory, and Live Probes

**What it is for:** Everyday visibility into active providers, remaining quotas, model health, and recent runs.

- `regista status`: Prints director config, split thresholds, question rules, per-provider availability/quotas, P7/P8 learning gate state, inventory summary, and last 5 delegations.
- `regista quotas [--json] [--force] [--refresh-claude]`: Queries cached or live quotas (`agy usage --json`, Codex session logs, Claude statusline/stream snapshots, monthly API budgets).
- `regista inventory [--ping]`: Lists all configured arms and ping states (`ok`, `ko`, `incerto`, `assente`, `presunto`). Only a `ko` ping within `7` days excludes an arm.
- `regista probe [provider]`: Sends a minimal readiness prompt (`"Rispondi solo con la parola PRONTO."`)—or `GET /models` for OpenAI-compatible providers—to verify auth and clear `login_scaduto`.

**How to use it:**
```bash
regista status
regista quotas --json
regista inventory --ping
regista probe agy-gemini
```

**Example (`regista status` on the demo data in `examples/demo/`, abbreviated):**
```text
Director: opus, effort medium (high: high). Chain: agy-gemini -> agy-claude -> claude-principale -> claude2
Split threshold: steps>=5, read>=30K tokens, files>=4, independent parts>=3, batch>=5
agy-gemini         OK   5h 62.0% (resets 12-09 14:15) | weekly 48.0% (resets 12-11 18:00)
agy-claude         OK   5h 84.0% (resets 12-09 15:10) | weekly 74.0% (resets 12-13 02:00)
locale-qwen        OK   local (zero cost)
codex              OK   78.0% (resets 12-22 20:00)
Expected-cost routing: active. Quality outcomes 27/30 of recent delegations (90.0%): P7/P8 ACTIVE (requires >= 80% of 30)
Recent delegations:
  12-09T08:10 locale-qwen/basso ok 22.0s - Summarize demo sprint retrospective notes
```

**Config keys:** `esecuzione.cache_quote_secondi`, `instradamento.inventario.*`, `fornitori.<name>.quota`.

---

## 25. Local Web Panel (`regista panel`)

**What it is for:** Monitoring quotas, inspecting delegation history, running "Test routing" simulations, probing providers, and editing `config.json` through a local browser UI (`127.0.0.1:8765`) with dirty tracking, validation, and automatic backups.

**How to use it:**
```bash
regista panel
regista panel --demo --port 8765
```

See the full 7-tab guide and API reference in [panel.md](panel.md).

---

## 26. Security Model

**What it is for:** Hardening localhost servers, inter-model boundaries, file permissions, and user-controlled worker permissions.

Key protections include `0700`/`0600` private data permissions, random-nonce anti-prompt-injection framing (`<<<DATI-<nonce>>>>`) on every inter-model handoff, localhost-only session-token authentication on the web panel and `llama-server`, identifier/path confinement, and zero undocumented vendor OAuth/cookie scraping. See [safety.md](safety.md) for the complete threat model and how to restrict worker CLI permission flags.

---

## 27. Files Written to Disk

**What it is for:** Keeping all runtime state self-contained, private (`umask 0077`), and easy to back up or isolate via `REGISTA_CONFIG`.

Everything is written under `esecuzione.cartella_dati` (default `~/.local/share/claudeberg` in `config.example.json`, code fallback `~/.local/share/regista`):

| Path under `<cartella_dati>` | Contents |
|---|---|
| `registro.jsonl` (+ `.lock`, `.bak-*`) | Delegation log, token usage, quality outcomes, and verifier records |
| `quote.json` (+ `.lock`), `quota-claude-<name>.json` | Quota cache, 48h burn-rate history, and Claude statusline snapshots |
| `risultati/<id>.md`, `<id>.log`, `<id>.risposta.md` | Saved worker replies and raw logs (see `--out` safety guard below) |
| `piani/YYYY-MM-DD-<slug>.md` | Shared Markdown plans across directors |
| `in-corso/`, `slot/<provider>/` | Live concurrency and in-flight reservation markers (auto-cleaned) |
| `config-backup/config-*.json` | Pre-save config backups from the web panel |
| `locale/` | Managed `llama-server` `api_key` (`0600`), PID, active model, and log |

> **`--out` anti-overwrite guard:** `--out FILE` stores the worker's *reply*, never the deliverable. If a worker edits the same file you passed to `--out`, `regista` refuses to overwrite it and saves the reply to `<cartella_dati>/risultati/<id>.risposta.md` instead.
