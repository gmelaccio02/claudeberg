# Configuring and Adding Providers

Any AI tool that exposes a non-interactive CLI can be connected to Steven Claudeberg purely through `config.json` — no Python code changes are required.

A provider integration has two layers:
1. **`fornitori.<name>`** — how to invoke the CLI, pass prompts, parse output, and track quotas.
2. **Routing metadata** (`catena`, `profili.modelli`, `instradamento.*`) — how the expected-cost router scores, prices, and selects the provider's models and effort levels.

---

## 1. Provider Schema (`fornitori.<name>`)

Provider keys must match `^[A-Za-z0-9._-]{1,128}$` (and `<= 64` chars if probed via the web panel) with no `..` or path separators.

| Field | Required | Type | Description |
|---|---|---|---|
| `etichetta` | No | `string` | Human-readable label shown in CLI and web panel. |
| `tipo` | No | `string` | `"cli"` (informational). |
| `attivo` | No | `bool` | Default `true`. Set `false` to disable without deleting. |
| `comando` | **Yes** | `list[str]` | Exact `argv` list (executed with `shell=False`). Must contain `"{prompt}"`. Supports `"{modello}"` and `"{effort}"`. |
| `env` | No | `dict[str, str]` | Extra environment variables merged into `os.environ`. Values expand `~` and `$VAR`. |
| `parser` | No | `string` | Output parser: `"testo"` (default), `"agy-stream"`, `"claude-stream"`, or `"codex-json"`. |
| `modelli` | **Yes** | `dict` | Map containing an entry for **every** level in top-level `config.livelli` (`basso`, `medio`, `alto`, `massimo`). Each value is either a model string (`"model-fast"`) or `{"modello": "model-id", "effort": "low"}`. |
| `livello_predefinito` | No | `string` | Default level when invoking via fixed chain (`--level` omitted). |
| `livelli_ammessi` | No | `list[str]` | Optional allowlist of levels permitted for this provider. |
| `quota` | No | `dict` | Quota tracking method (`{"metodo": "..."}`); see Section 3. |
| `pattern_quota` | No | `regex` | Case-insensitive regex matched against error output to detect quota exhaustion. Use `"a^"` to never match. |
| `pattern_login` | No | `regex` | Case-insensitive regex matched against error output to detect expired authentication. |
| `subagenti` | No | `dict` | Claude Code only: maps subagent names to `{"file": "~/.claude/agents/<name>.md", "livello": "<level>"}` kept in sync by `regista sync-agents`. Paths must resolve strictly inside `~/.claude/agents/`. |
| `istruzioni_operaio` | No | `string` | Optional per-provider override for worker system instructions (used for `metodo: "locale"`). |
| `usa_per` | No | `string` | Short usage note displayed in the panel and status views. |

### Placeholder Substitution and Prompt Delivery

`costruisci_comando()` (`scripts/regista.py`) builds `argv` without a shell:

- `{modello}` and `{effort}` are replaced inside every token of `comando`.
- If a token contains `{effort}` and the resolved effort is empty (`""`), that token **and** the immediately preceding flag token (if it starts with `-`) are automatically dropped.
- Prompt delivery depends on the parser/executable:
  - `claude-stream`: `{prompt}` is removed from `argv`; the prompt is written to `stdin`.
  - `codex-json`: `{prompt}` is replaced with `"-"`; the prompt is written to `stdin`.
  - `qwen-locale`: `{prompt}` is replaced with `""`, `"-"` is appended if absent, and the prompt is written to `stdin`.
  - All other CLIs (`testo`, `agy-stream`): `{prompt}` is passed via `argv`. If the UTF-8 prompt exceeds `120000` bytes, `regista` writes it to a temporary `0600` file (`<cartella_dati>/risultati/.prompt-*.txt`), passes a short instruction to read that file, and deletes the file when the subprocess finishes. If the prompt begins with `-` and is not preceded by `-p`, `--print`, or `--prompt`, `--` is inserted to prevent flag injection.

---

## 2. Output Parsers

`estrai()` (`scripts/regista.py`) supports four built-in parsers:

| Parser | Expected stdout format | Extracted fields |
|---|---|---|
| `testo` | Plain UTF-8 text (works with **any** CLI). | Full `stdout` is kept as the response. Token usage is optionally parsed from `stderr` if the CLI emits `[uso] input=N output=M`. Exit code `75` or `OCCUPATO` on `stderr` signals `occupato` (busy) and triggers failover. |
| `claude-stream` | NDJSON from `claude -p --output-format stream-json --verbose`. | Reads `assistant` text blocks, final `result` (or `is_error`), `usage` (`input_tokens + cache_creation_input_tokens + cache_read_input_tokens`, `output_tokens`), and `rate_limit_event` (persisted to `quota-claude-<name>.json`). |
| `agy-stream` | NDJSON from `agy --output-format stream-json`. | Reads `step_update` (`agent_response` `text_delta`), final `result.response` / `status`, `usage` (`input_tokens`, `output_tokens + thinking_tokens`), and `error` events. |
| `codex-json` | NDJSON from `codex exec --json`. | Reads `item.completed` (`agent_message` `text`), `turn.completed.usage` (`input_tokens`, `output_tokens + reasoning_output_tokens`), and `turn.failed` / `error`. |

Any CLI that outputs plain text works immediately with `"parser": "testo"`. If your custom CLI can emit token counts to `stderr` as `[uso] input=1200 output=450`, the routing engine automatically records empirical token medians and savings reports for it.

---

## 3. Quota Methods (`quota.metodo`)

| `quota.metodo` | Extra fields | Behavior |
|---|---|---|
| `"errore"` | none | No polling. Provider stays available until an error matches `pattern_quota`, at which point `segna_esaurito()` parses a reset timestamp or backs off exponentially (`60m` $\to$ `120m` $\to$ `240m`). |
| `"agy-usage"` | `"gruppo"` (e.g., `"Gemini Models"`, `"Claude and GPT models"`) | Runs `agy usage --json` (cached for `cache_quote_secondi = 120` s) and records every window bucket in `quote.json`. |
| `"codex-sessioni"` | none | Scans the 5 most recently modified `~/.codex/sessions/**/*.jsonl` files for the latest `"rate_limits"` entry. |
| `"locale"` | none | Local model with no remote quota ($\lambda = 0$). Runtime RAM/render availability is managed by `qwen-locale`. |

**Probe side effect**: `regista probe` sends `Reply only with the word READY.` through the provider CLI. The AGY CLI has no option to skip saving sessions, so each probe creates a short conversation in the AGY history (`agy conversations list` / `clean`). Quota reading itself (`agy usage --json`) creates none.

**Claude accounts**: Even though `claude-principale` and `claude2` declare `"quota": {"metodo": "errore"}`, any provider listed in `registi.claude.fornitori_propri` (or using `parser: "claude-stream"` if `fornitori_propri` is empty) also reads `<cartella_dati>/quota-claude-<name>.json` whenever it is fresher than 30 minutes (written by an external statusline script, live `rate_limit_event` stream events, or `regista quotas --refresh-claude`).

---

## 4. Wiring a Provider into Routing

Adding `fornitori.<name>` alone makes a provider usable via `regista run --provider <name>`. To include it in expected-cost routing (`regista route` / `regista run --category ...`), update these sections of `config.json`:

1. **`catena`** (and optional **`catene.<tipo>`**): add `"<name>"` to the fallback chain.
2. **`profili.modelli.<profile_id>`**: define one or more model profiles pointing to `"fornitore": "<name>"`, with:
   - `modello`: model ID (optionally containing `{effort}`, e.g., `"my-model-{effort}"`, in which case `{effort}` is embedded in `{modello}` and the separate `{effort}` CLI flag is omitted);
   - `costo`: relative cost (`0–5+`, used only by score-based fallback when `instradamento.attivo` is `false`);
   - `effort`: map of `facile`/`media`/`difficile` $\to$ effort string (used by score-based fallback and as default when forcing `--model` without `--effort`);
   - `attivo`: `true`;
   - `punteggi`: `1–5` capability scores per category in `profili.categorie`.
3. **`instradamento.bracci.<profile_id>`**: list of effort tiers the expected-cost router may choose (e.g., `["low", "medium", "high"]`).
4. **`instradamento.capacita.<profile_id>`**:
   - `famiglia`: model family tag (e.g., `"myfamily"`), used for cross-family cascade jumps and verification;
   - `strumenti`: `true` if the CLI can read/write files, run commands, or search the web; `false` for text-only backends;
   - `visione`: `true` if the model supports image/screenshot inputs;
   - `contesto_k`: context window size in thousands of tokens (tasks exceeding `60%` of this are filtered out);
   - `peso`: relative quota consumption weight among models sharing the same provider (`1.0` baseline);
   - `velocita`: approximate generation speed in tokens/sec for cold-start time priors;
   - `effort_cambia_modello` (optional): set `true` if different effort names swap to a different underlying model (disables cross-effort median rescaling).
5. **`instradamento.quota.base_lambda.<name>`** (**required** by `valida()` when `instradamento` is present): base shadow price ($\ge 0$; `0` for free local, `0.3–1.5` for secondary pools, `4` for primary interactive quota).
6. **`instradamento.quota.quota_per_delega_percento.<name>`** (recommended): prior percentage of quota consumed per parallel in-flight worker (P9).
7. Optional:
   - `instradamento.costo.token_iniziali_k["<profile_id>:<effort>"]`: cold-start token-equivalent prior (in K) before 3 runs are logged.
   - `instradamento.verificatore.ordine`: append `["<profile_id>", "<effort>"]` to enable the arm as a cross-family verifier for `--criteria`.
   - `instradamento.riserva_regista.percento.<name>`: reserve a percentage of a quota window for interactive use.

---

## 5. Complete Example: Adding a Fictional CLI (`my-agent`)

Suppose you have a CLI called `my-agent` invoked as:

```bash
my-agent --model <id> --reasoning <effort> --prompt "<text>"
```

which prints its final answer to `stdout` (plain text) and optionally writes `[uso] input=... output=...` to `stderr`.

Add the following entries to your `config.json`:

```json
{
  "catena": [
    "agy-gemini",
    "my-agent",
    "agy-claude",
    "claude-principale"
  ],
  "fornitori": {
    "my-agent": {
      "etichetta": "My Agent CLI",
      "tipo": "cli",
      "attivo": true,
      "comando": [
        "my-agent",
        "--model", "{modello}",
        "--reasoning", "{effort}",
        "--prompt", "{prompt}"
      ],
      "env": {
        "MY_AGENT_PROFILE": "worker"
      },
      "parser": "testo",
      "modelli": {
        "basso":   { "modello": "my-fast-1", "effort": "low" },
        "medio":   { "modello": "my-fast-1", "effort": "medium" },
        "alto":    { "modello": "my-pro-1",  "effort": "high" },
        "massimo": { "modello": "my-pro-1",  "effort": "xhigh" }
      },
      "livello_predefinito": "medio",
      "livelli_ammessi": ["basso", "medio", "alto", "massimo"],
      "quota": {
        "metodo": "errore"
      },
      "pattern_quota": "rate limit|quota exceeded|too many requests|429",
      "pattern_login": "unauthorized|invalid api key|please log in|401",
      "usa_per": "General-purpose CLI worker for code and documentation."
    }
  },
  "profili": {
    "modelli": {
      "my-pro": {
        "fornitore": "my-agent",
        "modello": "my-pro-1",
        "costo": 1.5,
        "effort": {
          "facile": "low",
          "media": "medium",
          "difficile": "high"
        },
        "attivo": true,
        "punteggi": {
          "documenti": 4,
          "copioni": 3,
          "codice": 5,
          "remotion": 4,
          "3d": 3,
          "ricerche": 4,
          "dati": 4,
          "email": 4,
          "esami": 4,
          "serie": 4,
          "verifica": 4,
          "visione": 3,
          "sintesi": 4
        },
        "nota": "Example custom CLI profile."
      }
    }
  },
  "instradamento": {
    "bracci": {
      "my-pro": ["low", "medium", "high"]
    },
    "capacita": {
      "my-pro": {
        "famiglia": "my-family",
        "strumenti": true,
        "visione": false,
        "contesto_k": 200,
        "peso": 1.0,
        "velocita": 90
      }
    },
    "costo": {
      "token_iniziali_k": {
        "my-pro:medium": 20
      }
    },
    "quota": {
      "base_lambda": {
        "my-agent": 0.8
      },
      "quota_per_delega_percento": {
        "my-agent": 2
      }
    }
  }
}
```

### Validate and Test Your New Provider

1. **Validate `config.json` and preview routing** (does not invoke `my-agent`):
   ```bash
   regista route --category codice --rubric 1,1,1 --all
   ```
   Any missing keys, bad regexes, or broken references are reported immediately with exit code `2`.
2. **Dry-run the exact command line**:
   ```bash
   regista run "Add unit tests for acme-api" --category codice --rubric 1,0,0 --provider my-agent --cwd /tmp/demo --dry-run
   ```
3. **Run a live connectivity probe**:
   ```bash
   regista probe my-agent
   ```
4. **Inspect status and quotas**:
   ```bash
   regista status
   ```
