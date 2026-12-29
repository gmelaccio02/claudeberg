# Web Panel Guide (`regista panel`)

The Steven Claudeberg web panel is a local, zero-dependency, single-page web UI for monitoring quotas, inspecting delegation history, simulating routing decisions, and editing `config.json` safely.

---

## 1. Launching the Panel

Start the panel from the repository root (or anywhere if `regista` is on your `PATH`):

```bash
regista panel                # default port 8765, opens browser automatically
regista panel --port 9000    # custom port (1024..65535)
regista panel --no-browser   # print URL without opening a browser
regista panel --demo         # isolated demo mode with synthetic data
```

You can also run the server module directly:

```bash
python3 scripts/pannello_server.py 8765 --no-browser
```

- **Demo mode (`--demo`)**: creates a temporary copy of `config.example.json` and synthetic quotas/logs in a temporary directory. Changes made in demo mode are never written to your real `config.json`.
- **Windows**: the panel and local LLM (`qwen_locale` / `llama-server`) are supported on Windows **via WSL**.
- **Language (`EN` / `IT`)**: use the **`EN` / `IT`** toggle in the top-right header to switch the UI language at any time. The default language is controlled by `lingua` (`"en"` or `"it"`) in `config.json`.

---

## 2. Security Model

The panel server (`scripts/pannello_server.py`) is designed for local-only use:

- **Localhost bind only**: listens exclusively on `127.0.0.1:<port>` (never `0.0.0.0`).
- **Session token**: at startup, the server generates a random URL-safe token (`secrets.token_urlsafe(32)`) and opens `http://127.0.0.1:<port>/#t=<token>`. The frontend stores `t` in `sessionStorage`, strips it from the address bar via `history.replaceState`, and sends it in the `X-Regista-Token` header on every `/api/*` request (verified with `hmac.compare_digest`).
- **Request & header hardening**:
  - `Host` and `Origin` must match `127.0.0.1:<port>` or `localhost:<port>`.
  - `Sec-Fetch-Site` must be absent, `same-origin`, or `none`.
  - All `POST` requests require `X-Regista: 1` and a body size `<= 2 MiB`.
  - Responses include `Content-Security-Policy` (no external scripts/styles), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.

---

## 3. Saving, Validation, Backups & Subagent Sync

Whenever you edit any form field (or apply JSON in **Advanced**), a sticky bottom bar appears with **`Cancel`** and **`Save`**:

1. **Validation**: clicking **`Save`** sends `POST /api/config`. The server validates the entire configuration (`valida()`). If any field is invalid, the save is aborted and errors are shown in the top alert banner.
2. **Automatic backup**: before overwriting `config.json`, the server creates `<esecuzione.cartella_dati>/config-backup/config-YYYYMMDD-HHMMSS-mmm-<hex>.json` (permissions `0600`).
3. **Atomic write & subagent realignment**: `config.json` is updated atomically, and `sincronizza-agenti` (`cmd_sincronizza()`) updates `model:` and `effort:` headers in any existing `~/.claude/agents/*.md` files referenced by `fornitori.*.subagenti`.
4. **Restoring a backup**: copy any backup file from `<esecuzione.cartella_dati>/config-backup/` over your active `config.json` (find its path with `regista config`) and run `regista sincronizza-agenti`, or paste the backup JSON into the **Advanced** tab and click **`Apply JSON`** then **`Save`**.

---

## 4. Tabs Overview

### Overview (`#tab-panoramica`)

![Overview tab](img/panel-overview.png)

Read-only operational dashboard for monitoring the active director, provider quotas, token savings, and shared plans.

- **Director card**: shows the saved `regista.host`, `regista.modello`, `regista.effort_predefinito`, `regista.effort_alto`, `regista.modelli_vietati`, and launch reminders (`regista.avvio.medio`, `regista.avvio.alto`).
- **Worker chain & Off-chain providers**: displays each provider's chain position (`#1`, `#2`, ... or `Off-chain`), availability badge, remaining quota bars (`5h`, `weekly`, etc.), and live 1-second reset countdowns.
  - **`Refresh quotas`** (`POST /api/quote`): forces a fresh quota read across providers and runs a minimal Haiku ping on Claude accounts with missing or stale (>30 min) quota data.
  - **`Verify`** (`POST /api/verifica/<id>`): runs `regista verifica <id>` at `basso` level to test live CLI execution and login status.
- **Savings & Outcomes**: shows estimated Claude tokens saved (`misura.costo_avvio_operaio_claude`), per-provider delegation stats, delegations without recorded outcome (score them via CLI with `regista outcome <id> ok|rifatto`), and automatic suggestions. Selectable window: `7`, `14`, `30`, or `90` days.
- **Plans**: lists Markdown plans in `<esecuzione.cartella_dati>/piani/` with progress bars (`done/total`) and status badges (`Done`, `In progress`, `To do`, `Blocked`).

---

### Workers (`#tab-operai`)

![Workers tab](img/panel-workers.png)

Configure CLI providers (`fornitori.*`), the default fallback chain (`catena`), per-task-type chains (`catene.*`), and the local LLM (`locale.*`).

- **Provider cards (`fornitori.<id>`)**:
  - **Chain controls**: **`In chain`** checkbox and **`Up`** / **`Down`** buttons edit `catena`.
  - **`Duplicate`** / **`Delete`**: clone a provider under a new ID or remove it from `fornitori`, `catena`, and `catene.*`. *(Note: if `instradamento.attivo` is `true`, add the new ID to `instradamento.quota.base_lambda` in **Advanced** before saving.)*
  - **Core settings**: `etichetta` (Label), `attivo` (Active switch), `livello_predefinito` (Default level), `parser` (Output parser), `modelli.<level>` (Models per level), `livelli_ammessi` (Allowed levels), `comando` (Command JSON array, must include `"{prompt}"`), `env` (Environment variables JSON), `pattern_quota`, `pattern_login`, and `usa_per` (Notes).
- **Chains by type (`catene.<type>`)**: include/exclude and reorder providers for `serie`, `verifica`, `sintesi`, and any custom chain types.
- **Local model (`locale.*`)**:
  - **Live status** (`GET /api/locale` via **`Refresh status`**): shows whether `llama-server` is running, loaded model, free RAM %, and blocking processes.
  - **Settings**: `locale.modello` (GGUF path), `locale.porta`, `locale.contesto`, `locale.paralleli`, `locale.mtp`, `locale.spegni_dopo_minuti` (`> 0`), `locale.ram_libera_min_percento`, `locale.processi_bloccanti` (regex list), and per-level generation parameters (`locale.livelli.<lv>.{ragionamento, budget_ragionamento, temperatura, max_token}`).

---

### Models (`#tab-modelli`) & Routing Simulator

![Models tab](img/panel-models.png)

Manage coordinator models per platform (`registi.*`), the profile capability matrix (`profili.modelli.*`), classic routing thresholds (`profili.soglie`, `profili.penalita_quota`), and inspect live ping results.

- **Directors by platform**: edits `registi.claude.{modello, effort, effort_alto}`, `registi.agy.modello`, and `registi.codex.{modello, effort, nota}`.
- **Model map (`profili.modelli.<id>`)**:
  - **`active`** (`attivo`): enables/disables the profile in both classic and expected-cost routing.
  - **`cost`** (`costo`), **`eff. easy/medium/hard`** (`effort.{facile, media, difficile}`), **`Thresholds`** (`profili.soglie.*`), and **`Quota penalties`** (`profili.penalita_quota`): used by classic routing (`instradamento.attivo == false`).
  - **Category scores** (`punteggi.<category>`, `1..5`): used by both classic and expected-cost routing.
- **Last live check**: reads `<cartella_dati>/modelli/ping.txt` (`GET /api/ping`) showing provider, model, effort, outcome, and latency.

#### Routing Simulator

![Routing simulator](img/panel-routing-simulator.png)

Inside the **Models** tab, select a **Category**, **Difficulty** (`facile`, `media`, `difficile`), and optional **Exclude** list, then click **`Show order`** (`GET /api/instrada`). The simulator evaluates the **saved** configuration and **cached** quotas without running any CLI or consuming tokens, displaying each candidate's rank, provider, model/effort (`chosen` badge), score, quality probability `q`, expected cost `E[C]` breakdown (`token*lambda + time + rework + verify`), `lambda`, availability, and threshold status.

---

### Routing (`#tab-instradamento`)

![Routing tab](img/panel-routing.png)

Configure the expected-cost router (`instradamento.*`) when `instradamento.attivo` is `true`.

- **General & Quality**: toggle `instradamento.attivo`, set `instradamento.qualita.soglie` and `instradamento.qualita.q_min` per difficulty.
- **Arms & Capacity**: configure candidate effort arms (`instradamento.bracci.<profile>`) and capacity/weight parameters (`instradamento.capacita.<profile>`).
- **Quota & Director Reserve**: configure `instradamento.quota.base_lambda`, `instradamento.quota.quota_per_delega_percento`, and `instradamento.riserva_regista.percento` to protect director quota.

---

### Director & Rules (`#tab-regista`)

![Director & rules tab](img/panel-director.png)

Configure the primary director (`regista.*`), preliminary question policy (`domande.*`), decomposition thresholds (`soglia.*`), execution limits (`esecuzione.*`), and worker preamble (`istruzioni_operaio`).

- **Director**: `regista.modello`, `regista.modelli_vietati`, `regista.effort_predefinito`, `regista.effort_alto`, `regista.avvio.medio`, `regista.avvio.alto`.
- **Preliminary questions**: `domande.sempre`, `domande.con_risposta_consigliata`, `domande.parole_per_saltarle` (and read-only `domande.nota_limite`).
- **Decomposition thresholds (`soglia.*`)**: `passi_min`, `token_lettura_min`, `file_da_modificare_min`, `parti_indipendenti_min`, `elementi_in_serie_min`.
- **Execution (`esecuzione.*`)**: `inattivita_minuti` (`> 0`), `timeout_totale_minuti`, `max_paralleli_per_fornitore`, `cache_quote_secondi`, `riprova_quota_senza_orario_minuti` (`> 0`), `max_caratteri_lavoro_parziale`, `cartella_dati`, and `pattern_rete`.
- **Worker instructions**: multiline preamble (`istruzioni_operaio`) prepended to every worker prompt.

---

### Delegation Log (`#tab-registro`)

![Delegation log tab](img/panel-log.png)

Read-only view of the **last 100 entries** from `<cartella_dati>/registro.jsonl` (newest first).

- **Summary cards**: total delegations, pass/non-ok rate, and per-provider counts.
- **Filters**: filter client-side by **Provider** or **Outcome** (`ok`, `quota`, `fermo`, `errore`, `login`), or click **`Reset filters`**.
- **Table**: shows timestamp, provider, level, outcome, duration, and task summary. Click **`Expand`** on long rows to view the full prompt and error/detail line.

---

### Live agents (`#tab-live`)

![Live agents tab](img/panel-live.png)

Shows what every agent is doing right now and refreshes every 4 seconds while the tab is open. The director's own workers always appear. To add your agents, point `pannello.script_diretta` at a local executable: the panel runs it with `--json` (no shell, 15 s timeout) and expects:

```json
{"gruppi": [{"titolo": "Publishing", "voci": [
  {"nome": "Blog", "stato": "lavora", "adesso": "Uploading the post", "nota": "3 scheduled", "righe": ["last step", "current step"]}
]}]}
```

`stato` is one of `lavora` (working), `attivo` (on, waiting), `fermo` (idle), `errore` (needs attention).

### Inventory (`#tab-inventario`)

![Inventory tab](img/panel-inventory.png)

Optional view for an external tools/CLI Markdown inventory file (`pannello.inventario`) and a local version-check script (`pannello.script_versioni`). Both are `null` (disabled) by default.

- **Search**: **`Search in table`** filters Markdown table rows client-side.
- **`Check versions now`** (`POST /api/inventario/versioni`): runs the configured local script (timeout 300 s) and highlights missing tools in red.

---

### Advanced (`#tab-avanzato`)

![Advanced tab](img/panel-advanced.png)

Raw JSON editor for the entire `config.json` document. Use this tab for any keys without dedicated form controls.

- **`Apply JSON`**: parses the textarea, updates the in-memory draft, and refreshes all other tabs (does not write to disk until you click **`Save`** in the bottom bar).
- **`Reload from current draft`**: discards unapplied edits in the textarea.
