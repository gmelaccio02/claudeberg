# Providers — Adding or Configuring Any CLI AI

Every worker backend is a **provider** entry under `config.json -> fornitori`. Any AI tool that exposes a non-interactive CLI can be integrated without modifying Python code. Routing scores, costs, and effort tiers live under `config.json -> profili.modelli` and `instradamento.bracci`.

## Schema for `fornitori.<name>`

| Field | Purpose |
|---|---|
| `etichetta` | Human-readable display label (shown in CLI output and the web panel). |
| `tipo` | Always `"cli"`. |
| `attivo` | Set to `false` to disable the provider without removing it from `config.json`. |
| `comando` | Argument list (`argv`). Supports `{modello}`, `{effort}`, and `{prompt}` (required). If `{effort}` resolves to an empty string, the immediately preceding flag is omitted automatically. For `claude-stream`, `codex-json`, and `qwen-locale`, prompts are sent over `stdin`; for other CLIs with large prompts, a `0600` temporary file is used to avoid `ARG_MAX` limits. |
| `env` | Extra environment variables for the subprocess (for example, `CLAUDE_CONFIG_DIR` to point to a second Claude account). |
| `parser` | Output parser: `testo` (plain `stdout` — works with any CLI), `agy-stream`, `claude-stream`, or `codex-json`. Stall detection also inspects process-group CPU so active workers are not killed as idle. |
| `modelli` | Map from every level in `config.livelli` (`basso`, `medio`, `alto`, `massimo`) to either a model string (e.g., `"gemini-4-neon-high"`) or an object `{"modello": "...", "effort": "..."}`. |
| `livello_predefinito` | Default level when none is specified. |
| `livelli_ammessi` | Optional list restricting the provider to specific levels. |
| `quota` | Quota reader configuration: `{"metodo": "agy-usage", "gruppo": "<group>"}`, `{"metodo": "codex-sessioni"}`, `{"metodo": "locale"}`, or `{"metodo": "errore"}` (marks exhausted when `pattern_quota` matches; for Claude accounts, `regista status` also reads live quota snapshots written by the Claude Code statusline). |
| `pattern_quota`, `pattern_login` | Diagnostic regexes matched against CLI error output to distinguish quota exhaustion from expired login. Network errors are matched globally via `config.esecuzione.pattern_rete` and never disable a provider. |
| `subagenti` | Claude Code only: map of subagent markdown files inside `~/.claude/agents/` kept in sync by `regista sync-agents`. |
| `usa_per` | Short reminder note for the director. |

After adding a provider:
1. Add its key to `catena` and `instradamento.quota.base_lambda`.
2. Add one or more routing profiles under `profili.modelli` (and arms under `instradamento.bracci` and `instradamento.capacita`).
3. Validate connectivity with `regista probe <name>` and refresh inventory with `regista inventory --ping`.

## Note on Autonomous Permission Flags

The default provider examples in `config.example.json` include non-interactive full-permission flags so headless workers do not hang waiting for terminal approval prompts:
- Claude Code providers: `--dangerously-skip-permissions`
- Codex CLI provider: `--dangerously-bypass-approvals-and-sandbox`

These flags are **fully configurable per provider** in `config.json -> fornitori.<name>.comando`. If you want stricter isolation:
- Remove those flags or replace them with your CLI's scoped approval/sandbox flags (check `<cli> --help` for current options such as `--allowedTools` or sandbox modes).
- Restrict workers to dedicated workspaces, containers, or virtual machines when running untrusted code.
- Keep `worker` scoped to an explicit `--cwd` and verify touched files with `regista check perimetro DIR --dal "YYYY-MM-DD HH:MM" --consentiti ...`.

## Provider Examples

Always check exact flags with `<cli> --help` for your installed version.

### 1. Codex CLI

```json
"codex": {
  "etichetta": "Codex",
  "tipo": "cli",
  "attivo": true,
  "comando": [
    "codex", "exec", "--skip-git-repo-check", "--ephemeral",
    "--dangerously-bypass-approvals-and-sandbox",
    "-m", "{modello}",
    "-c", "model_reasoning_effort=\"{effort}\"",
    "--json", "{prompt}"
  ],
  "env": {},
  "parser": "codex-json",
  "modelli": {
    "basso":   {"modello": "<model-id>", "effort": "low"},
    "medio":   {"modello": "<model-id>", "effort": "medium"},
    "alto":    {"modello": "<model-id>", "effort": "high"},
    "massimo": {"modello": "<model-id>", "effort": "xhigh"}
  },
  "quota": {"metodo": "codex-sessioni"},
  "pattern_quota": "usage limit|rate limit (reached|exceeded)|limit reached|quota (exceeded|exhausted)",
  "pattern_login": "not logged in|401 unauthorized|http 401"
}
```

### 2. Second Claude Code Account (`claude2`)

Use `env.CLAUDE_CONFIG_DIR` to point a second provider entry at an isolated Claude Code profile (for example `~/.claude-2`):

```json
"claude2": {
  "etichetta": "Claude (account 2)",
  "tipo": "cli",
  "attivo": true,
  "comando": [
    "claude", "-p",
    "--model", "{modello}",
    "--effort", "{effort}",
    "--dangerously-skip-permissions",
    "--output-format", "stream-json",
    "--verbose", "{prompt}"
  ],
  "env": {"CLAUDE_CONFIG_DIR": "~/.claude-2"},
  "parser": "claude-stream",
  "modelli": {
    "basso":   {"modello": "haiku",  "effort": "low"},
    "medio":   {"modello": "sonnet", "effort": "medium"},
    "alto":    {"modello": "opus",   "effort": "medium"},
    "massimo": {"modello": "opus",   "effort": "high"}
  },
  "quota": {"metodo": "errore"},
  "pattern_quota": "usage limit|rate limit|quota|resets? (in|at)",
  "pattern_login": "not logged in|please login|401"
}
```

### 3. Generic Plain-Text CLI

Any custom CLI that prints its answer to `stdout` works out of the box with `"parser": "testo"` and `"quota": {"metodo": "errore"}`:

```json
"my-cli": {
  "etichetta": "My Custom CLI",
  "tipo": "cli",
  "attivo": true,
  "comando": ["my-ai-cli", "--model", "{modello}", "--prompt", "{prompt}"],
  "env": {},
  "parser": "testo",
  "modelli": {
    "basso": "fast-model",
    "medio": "balanced-model",
    "alto": "strong-model",
    "massimo": "strong-model"
  },
  "quota": {"metodo": "errore"},
  "pattern_quota": "rate limit|quota exceeded",
  "pattern_login": "unauthorized|invalid api key"
}
```

## Local LLM (`locale-qwen`)

`qwen-locale` manages a local `llama-server` instance on demand (generating a random per-session API key for loopback requests) with automatic two-model switching configured under `config.locale`:
- Small model (`modello`, e.g., 4B GGUF) for `facile` / `basso` tasks.
- Large model (`modello_grande`, e.g., 9B GGUF) for `livelli_grande` when no processes match `processi_bloccanti` and free RAM is at least `grande_ram_libera_min_percento`.

To switch local models, download a new `.gguf` file and update `config.locale.modello` or `config.locale.modello_grande`.

## Changing the Director or Model IDs

- **Change the director**: edit `regista` and `registi` in `config.json` (or use `regista panel`). `regista.modelli_vietati` prevents saving a disallowed model as director.
- **Update model IDs for an existing provider**: update `fornitori.<name>.modelli` and `profili.modelli`, then run `regista inventory --ping` and `regista probe <name>`.
