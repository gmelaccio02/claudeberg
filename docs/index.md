# Documentation Index

- [features.md](features.md) — End-to-end tour of every Steven Claudeberg feature with usage, realistic examples, and config keys.
- [method.md](method.md) — Step-by-step director workflow, worked example session, `A,D,R` rubric guide, and verification choices.
- [customization.md](customization.md) — "Works with what you have": 6 ready-made setups, `base_lambda`, reserves, custom categories, language, and worker permissions.
- [cli-reference.md](cli-reference.md) — Complete reference of all 23 `regista` subcommands (English + Italian aliases), `regista check`, `qwen-locale`, exit codes, and environment variables.
- [routing.md](routing.md) — Mathematical formulation of expected-cost routing ($E[C]$, $\lambda$, Beta-Bernoulli $q$, P6 cascades, P7/P8 learning, P9–P12).
- [providers.md](providers.md) — Provider JSON schema, parsers (`testo`, `jsonl`, `claude-stream`, `agy-stream`, `codex-json`, `openai`), quota methods, and wiring custom CLIs.
- [local-llm.md](local-llm.md) — Local LLM guide: managed `qwen-locale` (`llama-server` 4B/9B swap, RAM/render locks, `pull`/`chat`/`recommend`) and Ollama / LM Studio / vLLM.
- [panel.md](panel.md) — Local web configuration and monitoring panel (`regista panel`): 7 tabs, live routing simulator, backups, and security headers.
- [windows.md](windows.md) — Native Windows vs WSL 2 support matrix, `install.ps1`, Git Bash / PowerShell hook notes, CLI compatibility, and known limits.
- [safety.md](safety.md) — Execution model, how to tighten worker permissions, disk permissions (`0700`/`0600`), localhost hardening, and anti-prompt-injection markers.

### Related Repository Guides
- [providers/README.md](../providers/README.md) — Catalog of all 23 built-in CLI and OpenAI-compatible provider templates.
- [bench/README.md](../bench/README.md) — Local zero-judge-token calibration suite (`regista bench`) and how to add custom tasks.
