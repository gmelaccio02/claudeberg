# Provider Templates

Each JSON file in `providers/<id>.json` defines a ready-to-use provider template consumed by `regista init` and composable via `presets/*.json`.

Templates follow the exact `config.fornitori.<id>` schema (CLI or OpenAI-compatible) plus underscore-prefixed metadata (`_id`, `_config_id`, `_descrizione`, `_piano`, `_rileva`, `_profili`, `_bracci`, `_base_lambda`, `_capacita`, `_windows`, `_fonti`).

## Available Templates

| id | type | plan / cost | Windows | readable quota | notes |
|---|---|---|---|---|---|
| `agy-gemini` | `cli` | Google AI / Antigravity subscription | `nativo` | Yes (`agy usage --json`) | Extracted from `config.example.json`; `Gemini Models` quota bucket; unavailable with API key auth. |
| `agy-claude` | `cli` | Google AI / Antigravity subscription | `nativo` | Yes (`agy usage --json`) | Extracted from `config.example.json`; separate `Claude and GPT models` quota bucket. |
| `claude-code` | `cli` | Claude Pro / Max / Ultra or API | `nativo` | Statusline `rate_limits` + error fallback | Extracted from `config.example.json` (`_config_id`: `claude-principale`); includes subagent entries. |
| `claude-code-second-account` | `cli` | Optional 2nd Claude Pro / Max | `nativo` | Statusline `rate_limits` + error fallback | Optional second account isolated via `CLAUDE_CONFIG_DIR` (`_config_id`: `claude2`). |
| `codex` | `cli` | ChatGPT Free / Plus / Pro or API | `nativo` | Yes (`codex-sessioni` / `codex app-server`) | Extracted from `config.example.json`; Plus-only `gpt-6.2-astra` disabled by default. |
| `local-llamacpp` | `cli` | Free (local hardware) | `wsl` | Local (`locale`, `lambda=0`) | Managed `qwen-locale` wrapper (`_config_id`: `locale-qwen`), 4B/9B auto-swap, text-only. |
| `copilot` | `cli` | GitHub Copilot Free / Pro / Enterprise | `nativo` | No (`errori`; TUI `/usage` only) | Uses `jsonl` parser; verify model/approval flags with `copilot --help`; calibrate with `regista bench`. |
| `cursor-agent` | `cli` | Cursor Pro / Ultra / Teams | `nativo` | No (`errori`; TUI `/usage` only) | Binary `agent` (formerly `cursor-agent`), `--force`, `jsonl` parser; calibrate with `regista bench`. |
| `qwen-code` | `cli` | Qwen OAuth free tier or API | `nativo` | No (`errori`) | Binary `qwen`, `stream-json` via `jsonl` parser; verify `--yolo`/`--model`; calibrate with `regista bench`. |
| `amp` | `cli` | Amp free / pay-as-you-go credits | `wsl` | CLI text (`amp usage --details`) + `errori` | `--stream-json` (Claude-compatible `jsonl`); Windows installer & `--json` usage unverified; calibrate with `regista bench`. |
| `opencode` | `cli` | BYOK or OpenCode Zen / Go | `nativo` | No (`errori`; `stats` is local-only) | `opencode run --format json` via `jsonl` parser; set `provider/model-id`; calibrate with `regista bench`. |
| `kimi` | `cli` | Kimi Code or Moonshot API | `wsl` | No (`errori`; REPL `/usage` only) | `kimi --print` (enables `--afk`) with `jsonl` parser; Windows installer unverified; calibrate with `regista bench`. |
| `gemini-cli` | `cli` | Google free / Pro / Gemini API | `nativo` | No (`errori`; TUI `/stats` only) | Binary `gemini`, `stream-json` via `jsonl` parser; verify `--yolo`/`-m`; calibrate with `regista bench`. |
| `aider` | `cli` | BYOK (100+ providers via LiteLLM) | `nativo` | No (`errori`) | Plain text (`testo` parser), `--yes-always --no-auto-commits`; set BYOK model IDs; calibrate with `regista bench`. |
| `cline` | `cli` | BYOK or Cline account | `nativo` | No (`errori`) | `cline -y --json` via `jsonl` parser; model configured in Cline profile; calibrate with `regista bench`. |
| `kiro` | `cli` | Kiro Free / Pro / Power or API key | `wsl` | No (`errori`; quota CLI unverified) | `kiro-cli chat --v3 --no-interactive --trust-all-tools --output-format stream-json`; native Windows unverified; calibrate with `regista bench`. |
| `goose` | `cli` | BYOK (multi-provider / local) | `nativo` | No (`errori`) | Plain text (`testo` parser), `goose run -t`; configure provider/permissions in Goose; calibrate with `regista bench`. |
| `ollama` | `openai` | Free (local hardware) | `nativo` | Local (`locale`, `lambda=0`) | `http://localhost:11434/v1`, text-only (`strumenti: false`); replace with models from `ollama list`. |
| `lmstudio` | `openai` | Free (local hardware) | `nativo` | Local (`locale`, `lambda=0`) | `http://localhost:1234/v1`, text-only (`strumenti: false`); optional `LM_API_TOKEN`. |
| `llamacpp-server` | `openai` | Free (local hardware) | `nativo` | Local (`locale`, `lambda=0`) | `http://127.0.0.1:8080/v1` (upstream default port), text-only (`strumenti: false`); optional `LLAMA_API_KEY`. |
| `vllm` | `openai` | Free (self-hosted GPU) | `wsl` | Local (`locale`, `lambda=0`) | `http://localhost:8000/v1`, text-only (`strumenti: false`); Linux native or WSL 2 / Docker on Windows. |
| `openrouter` | `openai` | Pay-per-token (USD budget) | `nativo` | Budget (`budget` -> shadow price) | `https://openrouter.ai/api/v1`, `OPENROUTER_API_KEY`, text-only (`strumenti: false`); update `prezzi_per_mtok`. |
| `groq` | `openai` | Free tier / pay-per-token (USD budget) | `nativo` | Budget (`budget` -> shadow price) | `https://api.groq.com/openai/v1`, `GROQ_API_KEY`, text-only (`strumenti: false`); update `prezzi_per_mtok`. |

## Calibrating Routing Scores with `regista bench`

All newly added CLI and OpenAI-compatible templates ship with **conservative initial scores** (typically `2` or `3` out of `5` in `_profili[*].punteggi`) so unverified providers do not displace calibrated models prematurely.

After enabling a template and configuring its real model IDs:
1. Run `regista probe <provider>` to verify authentication and output parsing.
2. Run `regista bench` to measure actual quality and latency on your hardware/plan and calibrate your routing scores.
3. Let normal usage (`--verify`, `regista check --id`, `regista outcome`) refine posterior quality estimates automatically.

## Permission Flags

CLI templates include non-interactive auto-approval flags by default (for example `--dangerously-skip-permissions`, `--dangerously-bypass-approvals-and-sandbox`, `--force`, `--yolo`, `--yes-always`, `-y`, `--trust-all-tools`) so headless workers do not stall waiting for TTY prompts. These flags are **fully user-configurable**: remove or replace them with scoped tool/sandbox flags in your `config.json` at any time.

## How to Add a New Provider Template

1. Create `providers/<id>.json` with `"_id": "<id>"` matching the filename (without `.json`) and `"_config_id"` set to the desired key in `config.fornitori` (usually the same as `_id`).
2. Choose the transport type:
   - **CLI (`"tipo": "cli"`)**: set `comando` (array containing `"{prompt}"`, plus `"{modello}"` / `"{effort}"` if supported), `env`, `modelli` (`basso`, `medio`, `alto`, `massimo`), `livelli_ammessi`, `quota`, `nota`, `attivo`, and `parser` (`"jsonl"` with a `"jsonl"` extraction block for JSON/JSONL CLIs, or `"testo"` for plain text).
   - **OpenAI-compatible (`"tipo": "openai"`)**: set `url`, optional `chiave_env` (never store raw API keys), `modelli`, `"parser": "openai"`, `"strumenti": false`, and `quota` (`{"metodo": "locale"}` or `{"metodo": "budget", "budget_mensile": ..., "valuta": "USD", "prezzi_per_mtok": {...}}`).
3. Add template metadata: `_rileva`, `_descrizione`, `_piano`, `_profili`, `_bracci`, `_base_lambda`, `_capacita`, `_windows` (`"nativo"` | `"wsl"` | `"no"`), and `_fonti` (primary documentation URLs).
4. Keep `_profili` scores conservative and document them as uncalibrated until tested with `regista bench`.
5. Validate with:
   ```bash
   python3 -m json.tool providers/<id>.json > /dev/null
   python3 -m pytest -q tests/test_templates.py
   ```
