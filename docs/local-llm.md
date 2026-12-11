# Local LLMs in Steven Claudeberg

Steven Claudeberg treats local models as first-class, **zero-quota** workers (`lambda = 0`). You can run local inference in two complementary ways:

1. **Managed `llama.cpp` wrapper (`qwen-locale`)** — starts `llama-server` on demand, swaps between a small and a large GGUF model automatically, pauses the large model during heavy renders or low RAM, protects the localhost server with a per-session API key, and shuts it down after idle timeout. Despite the legacy command name `qwen-locale`, it works with **any GGUF model** (Qwen, Llama, Gemma, Mistral, DeepSeek, etc.).
2. **OpenAI-compatible HTTP providers (`providers/`)** — connect directly to **Ollama**, **LM Studio**, an external **`llama-server`**, or **vLLM** over HTTP (`tipo: "openai"`). This works natively on macOS, Linux, and Windows.

---

## 1. How the Managed Local Model Works

The managed backend (`scripts/qwen_locale.py`, invoked via `bin/qwen-locale`) is configured under the `"locale"` section of `config.json` and wired into routing via `providers/local-llamacpp.json` (`locale-qwen`).

### Key Properties

- **Zero quota cost (`lambda = 0`)**: Local calls consume no subscription or API budget. In expected-cost routing, the engine balances speed and quality against paid cloud providers automatically.
- **Text-only (`strumenti: false`)**: Local workers have no filesystem, shell, or web tools. The wrapper injects a strict system prompt instructing the model to reply `NON_POSSO: <reason>` whenever a task requires external tools, which triggers automatic failover to a tool-capable cloud worker. Vision is disabled by default (`--no-mmproj`).
- **Two-tier model switching (single server process)**:
  - **Small model (`locale.modello`)**: Always eligible—even during renders—as long as free RAM stays above the emergency brake (`ram_libera_min_percento`, default `10%`).
  - **Large model (`locale.modello_grande`)**: Used automatically for levels listed in `locale.livelli_grande` (default `["alto", "massimo"]`) when no blocking render is running and free RAM is at or above `grande_ram_libera_min_percento` (default `50%`, adding back `ram_piccolo_percento` if the small model is currently loaded and about to be swapped out).
  - If the small model is busy when a high-tier request arrives, `qwen-locale` waits up to `attesa_occupato_minuti` (default `10` minutes) for the small model to finish before switching to the large model.
- **Render blocking (`processi_bloccanti`)**: Before loading the large model, `qwen-locale` inspects active processes and matches them against `locale.processi_bloccanti` (by default headless Blender `-b` and Remotion renders), ignoring shells, editors, and orchestrator processes in `locale.processi_esclusi`. During a detected render, requests stay on the small model instead of swapping to the large model.
- **RAM protection (cross-platform)**: Free RAM is measured via `scripts/_piattaforma.py` using `memory_pressure` on macOS, `/proc/meminfo` (`MemAvailable / MemTotal`) on Linux, and `GlobalMemoryStatusEx` on Windows. If even the small model cannot start (insufficient RAM, missing GGUF file, or busy timeout), `qwen-locale` exits with code `75` (`OCCUPATO`), signaling `regista` to fail over cleanly to the next provider.
- **Automatic idle shutdown (`guardiano`)**: Once `llama-server` becomes healthy, a detached watchdog polls `/slots` every 30 seconds and tracks `id_task` (so interactive browser chats also keep the server alive). After `spegni_dopo_minuti` of inactivity (default `15` minutes), it cleanly terminates `llama-server` and cleans up its PID and key files.
- **Security & token safety**: Each managed launch generates a fresh random `--api-key` stored in `<cartella_dati>/locale/api_key` with `0600` permissions (redacted as `***` in `server.log`). Before each chat completion, `qwen-locale` queries `/tokenize` to clamp `max_tokens` inside `locale.contesto` so long prompts do not overflow the context window.

### Four Reasoning Levels

`locale.livelli` maps each level to thinking budget, temperature, and output token cap:

| Level | Reasoning (`enable_thinking`) | Thinking Budget | Default `max_token` | Typical Use |
|---|---|---|---|---|
| `basso` | Off | — | `4096` | Fast classification, extraction, formatting, short drafts |
| `medio` | On | `1024` | `8192` | Moderate analysis, checklists, structured summaries |
| `alto` | On | `4096` | `16384` | Deeper text review, `--criteria` verification (uses large model if available) |
| `massimo` | On | Unlimited (`-1`) | `32768` | Extended local reasoning (uses large model if available) |

---

## 2. RAM to Model Size Guide

Use this conservative table to choose GGUF quantizations (`Q4_K_M` or `Q4_K_XL`) that leave headroom for the OS, browser, IDE, and KV cache:

| Total System RAM | Recommended Model Size | Suggested Setup |
|---|---|---|
| **<= 8 GB** | **1–4B Q4** | Single small model only (leave `modello_grande` empty `""`). |
| **16 GB** | **4–9B Q4** | Dual-tier pair: 4B Q4 small + 7–9B Q4 large (when free RAM >= 50%). |
| **32 GB** | **Up to 14B Q4** | Dual-tier pair: 4–9B Q4 small + 14B Q4 large. |
| **64+ GB** | **30B Q4** | Dual-tier pair: 9–14B Q4 small + 30B Q4 dense or MoE large. |

### Hardware & Quantization Notes

- **Apple Silicon (Unified Memory / Metal)**: GPU and CPU share system RAM; `llama.cpp` uses Metal automatically. Keeping the large model well below 50% of total RAM avoids swap thrashing.
- **Discrete NVIDIA / AMD GPU**: `llama.cpp` offloads layers to VRAM automatically (CUDA/Vulkan/ROCm). If a model exceeds VRAM, remaining layers spill to system RAM and run slower.
- **CPU-only**: Prefer smaller models (`1–4B` or `7–8B` Q4) and smaller context windows (`-c 8192` or `16384`).
- **Model-agnostic**: Any chat-tuned GGUF model works (for example Qwen, Llama, Gemma, Mistral, or Phi families). Check `qwen-locale recommend` on your machine before downloading.

---

## 3. CLI Commands (`recommend`, `pull`, `chat`, and Server Control)

All commands respect `REGISTA_CONFIG` and read settings from `config.json` -> `"locale"`.

### `qwen-locale recommend [--json]`

Inspects total system RAM (cross-platform via `_piattaforma.py`) and performs best-effort GPU detection (`nvidia-smi`, Apple Silicon Metal, `rocm-smi`), then recommends a conservative model size tier without downloading anything.

```bash
qwen-locale recommend
qwen-locale recommend --json
```

### `qwen-locale pull [<name>] [--url URL] [--sha256 HEX] [--dest DIR]`

Downloads a GGUF model safely using Python's standard library (`urllib`):

- **Disk-space check**: Calls `shutil.disk_usage` before downloading (and again once `Content-Length` / `Content-Range` is received) and aborts cleanly if free space is insufficient.
- **Chunked download & HTTP `Range` resume**: Streams to `<filename>.part` with a progress bar on `stderr`. If an interrupted `.part` file exists, `pull` sends `Range: bytes=<offset>-` to resume where it left off.
- **Mandatory SHA-256 verification**: Computes SHA-256 over the completed `.part` file before renaming.
  - **Match**: Atomically renames `.part` to the final GGUF file (non-executable `0644` permissions on POSIX) and writes a standard `<filename>.sha256` sidecar file next to it.
  - **Mismatch**: Refuses to create the final file, **removes the corrupt `.part` file**, and exits with status `1`.
- **Never executes downloaded files**: Only HTTP/HTTPS URLs (and HTTP/HTTPS redirects) are allowed; downloaded bytes are treated strictly as data.

#### Direct URL download

```bash
qwen-locale pull \
  --url https://example.org/models/model-4b-q4.gguf \
  --sha256 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef \
  --dest ~/models
```

#### Named catalog entries in `config.json`

Define reusable entries under `locale.modelli` and an optional default folder `locale.cartella_modelli` (defaults to `~/models`):

```json
{
  "locale": {
    "host": "127.0.0.1",
    "porta": 8788,
    "cartella_modelli": "~/models",
    "modello": "~/models/small-4b-q4.gguf",
    "modello_grande": "~/models/large-9b-q4.gguf",
    "modelli": {
      "small-4b": {
        "url": "https://example.org/models/small-4b-q4.gguf",
        "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "file": "small-4b-q4.gguf"
      }
    }
  }
}
```

Then pull by name:

```bash
qwen-locale pull small-4b
```

### `qwen-locale chat [--livello basso|medio|alto|massimo] [--forza] [--no-browser] [--copy-key]`

Starts `llama-server` if it is not already running (selecting the small or large model according to `--livello`), prints the web UI URL (`http://<host>:<port>/`) to `stdout`, and opens it in your default browser via `webbrowser`.

```bash
# Start small model and open browser chat
qwen-locale chat

# Start large model (if configured and RAM/render checks allow) and open browser chat
qwen-locale chat --livello alto

# Print URL only (useful in SSH or headless WSL sessions)
qwen-locale chat --no-browser
```

`llama-server` is started with a managed API key (`--api-key`), so the web chat answers **401** until you enter it: open the chat **Settings** (gear icon), paste the key in the **API Key** field and save. `stderr` shows the path to the `api_key` file (the secret itself is never printed). On macOS, `--copy-key` (alias `--copia-chiave`) copies the key to the clipboard with `pbcopy`, without displaying it.

### Server Control & One-Shot Prompts

```bash
# Check server status, active model, free RAM, and render detection
qwen-locale stato

# Pre-start or stop the managed server
qwen-locale avvia --livello basso
qwen-locale ferma

# Run a one-shot text task (answer on stdout, optional thinking on stderr)
qwen-locale "Classify each line as bug, feat, or docs" --livello basso --input notes.txt
cat draft.md | qwen-locale "Summarize in 5 bullet points" -
```

---

## 4. Installing `llama.cpp` (`llama-server`)

### macOS

Install via Homebrew (includes Metal acceleration on Apple Silicon):

```bash
brew install llama.cpp
llama-server --version
```

### Linux

Choose either prebuilt release binaries or a source build:

- **Prebuilt binaries**: Download the Linux release archive matching your hardware (CPU, CUDA, Vulkan, or ROCm) from the official `ggml-org/llama.cpp` GitHub Releases page and place `llama-server` on your `PATH` (for example `~/.local/bin`).
- **Build from source** (example with CMake):

```bash
git clone https://github.com/ggml-org/llama.cpp.git
cd llama.cpp
cmake -B build          # add -DGGML_CUDA=ON for NVIDIA or -DGGML_VULKAN=ON for Vulkan
cmake --build build --config Release --target llama-server -j
```

### Windows (Native)

For native Windows, install `llama.cpp` via WinGet or the official release ZIPs:

```powershell
# Option A: WinGet
winget install ggml.llamacpp

# Option B: Official ZIP from https://github.com/ggml-org/llama.cpp/releases
# Pick the archive for your GPU/CPU (win-cuda-cu12.4-x64, win-vulkan-x64, win-cpu-x64, or arm64),
# extract it, and add the folder containing llama-server.exe to your PATH.
```

> **Windows note**: The core routing engine (`regista`) and OpenAI-compatible HTTP providers (`llamacpp-server`, `ollama`, `lmstudio`) run **natively on Windows**. For the managed `qwen-locale` wrapper (`bin/qwen-locale`), use **WSL 2** (below) or run `llama-server.exe` directly and connect via `providers/llamacpp-server.json`.

### Windows (WSL 2)

To use the full managed `qwen-locale` workflow on Windows:

1. Install WSL 2 (for example Ubuntu: `wsl --install -d Ubuntu`).
2. Inside WSL 2, install `llama.cpp` using the Linux instructions above (NVIDIA CUDA drivers installed on the Windows host are automatically exposed to WSL 2).
3. Run `qwen-locale recommend`, `qwen-locale pull ...`, and `qwen-locale chat --no-browser` inside WSL 2, then open the printed `http://127.0.0.1:8788/` URL from your Windows browser (WSL 2 forwards localhost ports automatically).

---

## 5. Alternative Local Backends (OpenAI-Compatible Providers)

If you prefer managing models with another local runtime—or want native Windows support without WSL—Steven Claudeberg ships ready-to-use OpenAI-compatible provider templates in `providers/`:

| Backend | Template File | Default URL | Windows Support | Auth Env (Optional) | Notes |
|---|---|---|---|---|---|
| **Ollama** | `providers/ollama.json` | `http://localhost:11434/v1` | Native (CUDA/ROCm/Vulkan) | None (ignored locally) | Replace model IDs with names from `ollama list`. Unload manually with `ollama stop <model>`. |
| **LM Studio** | `providers/lmstudio.json` | `http://localhost:1234/v1` | Native | `LM_API_TOKEN` | Start the local server in LM Studio and replace `{modello}` with a loaded key from `lms ls` or `GET /v1/models`. |
| **llama.cpp server** | `providers/llamacpp-server.json` | `http://127.0.0.1:8080/v1` | Native (ZIP/WinGet) | `LLAMA_API_KEY` | Connects to an already-running `llama-server` (single-model or router mode). |
| **vLLM** | `providers/vllm.json` | `http://localhost:8000/v1` | WSL 2 / Docker (Linux native) | `VLLM_API_KEY` | High-throughput GPU serving; replace `{modello}` with the served model ID from `vllm serve`. |

All four templates share the same provider structure in `config.json`:

```json
{
  "fornitori": {
    "ollama": {
      "etichetta": "Ollama (local OpenAI-compatible)",
      "tipo": "openai",
      "attivo": true,
      "url": "http://localhost:11434/v1",
      "parser": "openai",
      "strumenti": false,
      "modelli": {
        "basso": "qwen2.5:7b",
        "medio": "qwen2.5-coder:14b",
        "alto": "qwen2.5-coder:32b",
        "massimo": "qwen2.5-coder:32b"
      },
      "livello_predefinito": "basso",
      "livelli_ammessi": ["basso", "medio", "alto", "massimo"],
      "quota": { "metodo": "locale" }
    }
  }
}
```

After enabling any local backend and setting your installed model IDs:

1. Verify connectivity with `regista probe <provider>`.
2. Calibrate routing quality and latency priors on your hardware with `regista bench`.
3. Keep `strumenti: false` so tool-requiring tasks route to CLI workers automatically while closed text tasks stay free and local.
