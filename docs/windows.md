# Windows Support Guide

Steven Claudeberg runs **natively on Windows** for the core routing engine and worker delegations, while **WSL 2** is recommended for the local web panel and the managed `qwen-locale` (`llama-server` auto-swap) workflow.

> **Testing status:** Windows support is validated continuously on GitHub Actions CI (`windows-latest`, Python `3.10` and `3.13`, running `pytest`, `ruff`, and an `install.ps1` smoke test). It has **not yet been tested on a real physical Windows PC** beyond CI—please report any host-specific quirks you encounter.

---

## 1. Support Matrix

| Component | Native Windows (PowerShell / CMD) | WSL 2 (Ubuntu / Debian) | Notes |
|---|---|---|---|
| Core routing engine & CLI (`regista`, `worker`, `run`, `route`, `status`, `quotas`, `plan`, `check`, `measure`, `report`, `outcome`, `clean-log`, `inventory`, `probe`, `explain`, `category`, `start`, `init`, `doctor`, `setup`, `bench`, `browser-login`, `sync-agents`, `config`) | **Supported natively** | **Supported** | Uses `scripts/_piattaforma.py` (`msvcrt` locks, Win32 process checks, UTF-8 console, `.cmd`/`.bat` quoting & prompt offload). |
| OpenAI-compatible HTTP providers (`ollama`, `lmstudio`, `llamacpp-server`, `openrouter`, `groq`) | **Supported natively** | **Supported** | Pure Python stdlib HTTP (`scripts/openai_compat.py`). |
| Web panel (`regista panel`) | Not recommended | **Recommended** | Supported via WSL 2; localhost ports forward automatically to your Windows browser. |
| Managed local LLM (`qwen-locale` / `llama-server` 4B/9B swap) | Not recommended (safe to import; does not break engine) | **Recommended** | Use WSL 2 for managed `qwen-locale`, or run native `llama-server.exe` directly and connect via `providers/llamacpp-server.json`. |

---

## 2. Installation on Windows

Requires **Python 3.10+** (`py -3` or `python` on `PATH`).

### Option A — PowerShell Installer (`install.ps1`, Recommended)

From the repository root in PowerShell (`5.1+` or PowerShell `7+`):

```powershell
# Interactive install (editable pip install, config creation, User PATH setup)
.\install.ps1

# Non-interactive install + Claude Code skill NTFS junction (no admin required)
.\install.ps1 -Yes -SkillLink
```

Available switches in `install.ps1`:
- `-Yes`: Accept defaults non-interactively (adds scripts folder to User `PATH`, copies `config.example.json` if `config.json` is missing).
- `-SkillLink`: Creates an NTFS directory junction at `%USERPROFILE%\.claude\skills\claudeberg` (works without administrator privileges).
- `-Venv`: Installs into a local `.venv` inside the repository.
- `-NoPip`: Skips `pip install -e .` and copies the `.cmd` shims (`regista.cmd`, `worker.cmd`, `operaio-agy.cmd`, `qwen-locale.cmd`, `regista-promemoria.cmd`) into `%LOCALAPPDATA%\claudeberg\bin`.
- `-Help`: Prints usage and exits.

### Option B — Manual `pip` Install

```powershell
py -3 -m pip install -e ".[windows]"
```
The optional `[windows]` extra installs `tzdata` so `zoneinfo` timezone names resolve reliably on Windows hosts without system tzdata.

### Verify Installation (Zero Tokens)

```powershell
regista doctor
regista route --demo --category codice --difficulty media
regista init
```

---

## 3. Claude Code Statusline and Hooks: Git Bash vs PowerShell

When running **Claude Code natively on Windows** (Windows 10 `1809+` / Windows 11):

- **Git for Windows is optional, but recommended:**
  - With Git for Windows installed, Claude Code uses **Git Bash** for its `Bash` tool and `statusLine` command. If `bash.exe` is not on `PATH`, set `CLAUDE_CODE_GIT_BASH_PATH` to its full path.
  - Without Git for Windows, Claude Code automatically uses **PowerShell** (`pwsh.exe` with fallback to `powershell.exe` 5.1) for both tool execution and `statusLine`.
- **Path-separator pitfall in `statusLine` and hooks:**
  - Git Bash treats unquoted backslashes (`C:\Users\alice\script.py`) as escape characters, which silently breaks paths. Always use **forward slashes** (`/`) or `~` in `~/.claude/settings.json`.
  - `regista setup --hosts claude` automatically writes POSIX-style forward-slash paths (`python C:/path/to/claudeberg/scripts/statusline.py` and `scripts/hook_promemoria.py`) so both Git Bash and PowerShell handle them cleanly.
- **Hook shell & matchers:**
  - Command hooks in Claude Code accept `"shell": "bash"` or `"shell": "powershell"` (or an exec-style `"command"` + `"args"` array for `.exe` binaries).
  - If you write custom `PreToolUse` matchers, use `Bash|PowerShell` so they still trigger on Windows machines without Git Bash.
- **Secondary Claude accounts (`CLAUDE_CONFIG_DIR`):**
  - Default Claude config lives in `%USERPROFILE%\.claude`. Setting `CLAUDE_CONFIG_DIR` in the shell environment before launching `claude` isolates a second profile on Windows too (note: `CLAUDE_CONFIG_DIR` is read once at startup from the shell environment, not from `settings.json`'s `env` block).

---

## 4. Native CLI & Local Runtime Compatibility on Windows

Verified against primary upstream documentation (December 2026):

| Tool / Runtime | Windows support | Headless / API notes | Quota visibility |
|---|---|---|---|
| **Claude Code (`claude`)** | **Native** & WSL 2 | `claude -p --output-format stream-json` works natively. Keep `stdout` open until exit when using `--input-format stream-json`. | Official `statusLine` `rate_limits` JSON (wired by `regista setup`). |
| **OpenAI Codex CLI (`codex`)** | **Native** & WSL 2 | `codex exec --json`. Native Windows sandboxes: `mxc` (recommended, no admin), legacy `elevated`, `unelevated`. Default is `read-only`; use `--sandbox workspace-write` (or `--dangerously-bypass-approvals-and-sandbox` where configured). | Official `codex app-server` (`account/rateLimits/read`) + `~/.codex/sessions` rollout files. |
| **Google Antigravity (`agy`)** | **Native** (Win 10/11 x64 & ARM64) | `agy -p --output-format stream-json`. Note upstream Windows 11 issue `#548` where `agy -p` ignored `permissions.allow`, requiring `--dangerously-skip-permissions` in headless runs. | Official `agy usage --json` (not available with API-key auth). |
| **Gemini CLI (`gemini`)** | **Native** (Node.js/npm) | `gemini -p --output-format stream-json`. | TUI `/stats` only; no headless JSON quota command (`metodo: "errori"`). |
| **GitHub Copilot CLI (`copilot`)** | **Native** (WinGet / npm) | `copilot -p --output-format json`. | TUI `/usage` only (`metodo: "errori"`). |
| **Cursor CLI (`agent`)** | **Native** & WSL 2 | `agent -p --output-format stream-json --force`. | TUI `/usage` only (`metodo: "errori"`). |
| **Aider (`aider`)**, **OpenCode (`opencode`)**, **Qwen Code (`qwen`)**, **Cline (`cline`)**, **Goose (`goose`)** | **Native** | Supported via templates in `providers/`. | Reactive (`metodo: "errori"`). |
| **Amp (`amp`)**, **Kimi (`kimi`)**, **Kiro (`kiro-cli`)** | **WSL 2 recommended** | Native Windows installers unverified upstream. | See [providers/README.md](../providers/README.md). |
| **Ollama**, **LM Studio**, **`llama.cpp` (`llama-server.exe`)** | **Native** (CUDA / Vulkan / ROCm / CPU) | Connect natively via `providers/ollama.json`, `providers/lmstudio.json`, or `providers/llamacpp-server.json`. | Local (`metodo: "locale"`, $\lambda = 0$). |
| **vLLM** | **WSL 2 / Docker only** | Linux-only natively; connect from native Windows to WSL 2 localhost `http://localhost:8000/v1`. | Local (`metodo: "locale"`, $\lambda = 0$). |

---

## 5. Known Limitations on Native Windows

1. **CI-tested only (no physical PC testing yet):** All automated tests and `install.ps1` smoke checks pass on GitHub Actions `windows-latest`, but real-world interactive sessions on a physical Windows workstation have not yet been verified.
2. **Web panel & managed `qwen-locale`:** Recommended inside **WSL 2**. On native Windows, `regista doctor` prints an informational `WARN` reminder pointing to WSL 2 for those two components.
3. **File permissions (`0600` / `0700`):** POSIX mode bits do not map 1:1 to Windows NTFS ACLs; `scripts/_piattaforma.py` applies best-effort private permissions on Windows.
4. **Long prompts to `.cmd`/`.bat` CLIs:** Windows `cmd.exe` caps command lines around `8,191` characters and mishandles embedded newlines. `scripts/_piattaforma.py` automatically offloads prompts longer than `8,000` characters (or containing newlines when invoking `.cmd`/`.bat` wrappers) to a temporary file that is deleted on exit.
5. **Process-group CPU idle checks:** On POSIX, `_cpu_gruppo` sums `%cpu` across the process group via `ps`. On native Windows, `scripts/_piattaforma.py` uses Win32 Job Objects / `GetProcessTimes` on a best-effort basis; if unavailable, idle timeout falls back cleanly to wall-clock silence.
