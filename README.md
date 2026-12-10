# Steven Claudeberg

**Make your AI subscriptions pay off: route every task to the cheapest model that will get it right, priced by your real quotas.**

[![CI](https://github.com/gmelaccio02/claudeberg/actions/workflows/ci.yml/badge.svg)](https://github.com/gmelaccio02/claudeberg/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

*[Leggi in italiano](README.it.md)*

> Independent open-source research project. Not affiliated with, endorsed or sponsored by Anthropic, Google or OpenAI. Claude, Gemini and Codex are trademarks of their respective owners. See [Responsible use and disclaimer](#responsible-use-and-disclaimer).

Steven Claudeberg is a **director for coding agents**. It is both a skill for your main agent and a small CLI. The director (Claude Code, Gemini on Antigravity or Codex CLI) asks questions, splits the work and hands each piece to a **worker**: a model plus a reasoning effort from one of your subscriptions, or a free local LLM. Each worker is chosen to minimise the **expected cost** of getting that piece right. Expected cost is priced in **what is actually scarce for you right now**: your 5-hour and weekly quota windows, not dollars per token.

![route --demo: the decision table](docs/demo.svg)

---

## The problem

You pay for two or three flat-rate AI plans: say Claude Max, Google AI with Antigravity, and ChatGPT with Codex. You hit one limit on Wednesday. Another plan resets on Sunday with half its quota unused. The 4B model on your laptop sits idle. You pick which agent does what by gut feeling, every time.

Every existing LLM router (LiteLLM, OpenRouter Auto, RouteLLM, Not Diamond…) optimises **pay-per-token API bills**. With flat-rate subscriptions the goal is different: you are not trying to spend less money. You want to **spend the quota that would expire anyway, protect the quota that is about to run out, and never stall halfway through the week.**

## What makes it different

| | |
|---|---|
| **Quota shadow prices** | Each subscription gets a price λ that rises with scarcity and burn rate and **falls when quota would expire unused**. Quotas are read live from the official CLIs. |
| **Expected-cost routing** | For every (model, effort) arm: success probability *q*, tokens, time and technical-failure risk. It picks the minimum `E[C] = attempt + verification + (1 − q) × redo`, so the choice is the cheapest *expected* option, not the cheapest attempt. |
| **Verification built into the choice** | `--verify "pytest -q"` (exit 0 = pass), or `--criteria FILE`, which is judged by **a model from a different family**. If a check fails, the task **cascades** to a stronger arm (at most 2 hops). |
| **Cautious learning** | A Beta–Bernoulli prior per category and Thompson-sampling exploration. Both switch on only when at least 80 % of the last 30 delegations have a quality outcome. |
| **Load-aware local LLM** | Qwen via `llama-server`: the small model is always on; the larger model runs only when the machine is free (no heavy render running, enough RAM). It is free, so it takes every simple task. |
| **Interchangeable directors** | The same method runs with Claude Code, Gemini (Antigravity) or Codex as director, with **shared plan files** that whoever takes over resumes from. |

Every feature, with examples and config keys, is described in **[docs/features.md](docs/features.md)** (27 sections: failover, cascade, verification, learning, plans, local model, panel, security…). The director's method step by step is in **[docs/method.md](docs/method.md)**.

Things that already exist elsewhere and are **not** claimed as new here: calling several models from one CLI, architect/editor roles, parallel agents in worktrees, usage dashboards. Steven Claudeberg uses these ideas; its contribution is the **economics of flat-rate quotas** and the **method** on top of them.

## Works with what you have

You do **not** need three subscriptions. The director routes across whatever you already pay for, plus anything free:

| Your setup | What the router does | Start with |
|---|---|---|
| **Claude Pro / Max only** | Keeps your main session's quota for thinking; sends mechanical work to cheaper models and effort levels, and to a local model if you have one | `regista init --preset claude-only` |
| **Claude + ChatGPT (Codex)** | Spends whichever plan would reset with quota unused; verifies one family's work with the other | `regista init --preset claude-codex` |
| **Google AI (Antigravity / Gemini) + a local model** | Gemini for the hard parts, the free local model for every simple task | `regista init --preset gemini-local` |
| **No subscription at all** | Ollama, LM Studio, llama.cpp or vLLM only: zero cost, routing by size and load | `regista init --preset local-only` |
| **GitHub Copilot / Cursor + a local model** | Ready-made templates for their CLIs | `regista init --preset copilot-cursor-local` |
| **Pay-per-token APIs (OpenRouter, Groq, …)** | A monthly budget becomes a quota with its own shadow price, so spending is paced over the month | template in [`providers/`](providers/) |

`regista init` detects the CLIs installed on your machine, asks which plans you have and writes a config **with only those providers**. Ready-to-use templates cover Claude Code, Antigravity, Codex, Gemini CLI, GitHub Copilot CLI, Cursor, Qwen Code, Amp, OpenCode, Kimi, Aider, Cline, Kiro, Goose and any OpenAI-compatible server ([providers/README.md](providers/README.md)). Then `regista bench` runs a small suite of neutral, locally checked tasks on **your** models and proposes success scores calibrated on your own results, so the router does not have to trust our defaults. Everything is explained in **[docs/customization.md](docs/customization.md)**.

## The panel

`regista panel` opens a local web panel (127.0.0.1 only, per-session token) to see quotas and reset countdowns, edit providers, models, efforts, routing reserves and shadow prices without touching JSON, simulate a routing decision on an unsaved draft, record outcomes, restore config backups and follow shared plans. English and Italian. Try it with synthetic data: `regista panel --demo`.

![The panel in demo mode](docs/img/panel-overview.png)

A tour of every tab is in **[docs/panel.md](docs/panel.md)**.

## How it decides

```mermaid
flowchart TB
  subgraph choose["1 · Choose"]
    direction LR
    T["Task + rubric<br/>openness · domain · risk"] --> F["Hard filters<br/>tools · vision · context<br/>quota · circuit breaker"]
    F --> Q["q per arm<br/>Beta prior + outcomes"]
    F --> L["λ per subscription<br/>scarcity × burn × reserves"]
    Q --> E["E[C] = C1 + verify<br/>+ (1−q)·redo"]
    L --> E
    E --> S["min E[C]<br/>with q ≥ q_min"]
  end
  subgraph run["2 · Run and verify"]
    direction LR
    W["Worker runs"] --> V{"--verify /<br/>--criteria"}
    V -- pass --> D["Done + outcome logged"]
    V -- fail --> C["Cascade to a stronger arm"] --> W
  end
  choose --> run
```

All formulas, defaults and a step-by-step numeric example are in **[docs/routing.md](docs/routing.md)**.

## Quick start

Requirements: **macOS, Linux or Windows**, Python ≥ 3.10 (standard library only), plus whichever agent CLIs you use and, optionally, a local model server (llama.cpp, Ollama, LM Studio). On Windows the engine and delegation run natively; the panel and the managed local model are best run under WSL ([docs/windows.md](docs/windows.md)).

**macOS / Linux**

```bash
git clone https://github.com/gmelaccio02/claudeberg ~/.claude/skills/claudeberg
cd ~/.claude/skills/claudeberg
./install.sh            # installs the commands and offers `regista init` and `regista setup`
```

**Windows (PowerShell)**

```powershell
git clone https://github.com/gmelaccio02/claudeberg "$env:USERPROFILE\.claude\skills\claudeberg"
cd "$env:USERPROFILE\.claude\skills\claudeberg"
.\install.ps1          # -Yes for non-interactive, -SkillLink to link the skill folder
```

**Then, on any system**

```bash
regista route --demo --category codice --difficulty media --explain   # no accounts needed: synthetic data
regista panel --demo                                                  # the panel with synthetic data
regista init                                                          # build your config from the CLIs you have
regista doctor                                                        # zero-token health check
regista setup                                                         # statusline, hook, sub-agents, Antigravity/Codex adapters
worker "Fix slugify() so the tests pass" --category codice --rubric 0,0,0 \
       --cwd examples/code-with-tests --verify "python3 -m pytest -q"
```

For Codex or Gemini as director, see [adapters/](adapters/). Full documentation: **[docs/index.md](docs/index.md)**.

## Commands

Every command has an Italian name and an English alias, so `regista instrada` and `regista route` are the same command.

| Command | What it does |
|---|---|
| `worker "task" --category C --rubric A,D,R --cwd DIR` | Delegates a task. Optional: `--verify CMD`, `--criteria FILE`, `--input FILES`, `--exclude PROVIDERS`, `--model M --effort E` to force a choice, `--dry-run` |
| `regista route` | Shows the decision table (q, E[C] and its parts, λ) without running anything; `--demo` uses synthetic data |
| `regista status` / `quotas` | Startup dashboard / live quotas and reset times per subscription |
| `regista inventory [--ping]` | Which models are verified as working |
| `regista outcome ID ok\|rifatto\|scartato` | Records a quality outcome (feeds the learning) |
| `regista report [--days N]` | Delegations, tokens, estimated main-model tokens saved, quality per provider |
| `regista plan new\|mark …` | Shared Markdown plans between directors |
| `regista measure PATH…` | Estimates tokens before reading files or folders |
| `regista check …` | Six deterministic, zero-token checks (exists, sections, json, words, links, scope) |
| `regista panel` | Local web panel for models, efforts, providers, thresholds and reserves |
| `regista probe [PROVIDER]` | Live probe of a provider; clears an expired-login flag |
| `regista sync-agents` | Aligns Claude Code sub-agent files with the config |
| `regista init [--preset NAME]` | Builds a config from the CLIs found on your machine or from a preset |
| `regista doctor` | Zero-token diagnostics: CLIs, logins, quotas, config, statusline, hook, local model |
| `regista setup [--hosts claude,agy,codex]` | Installs the statusline, the reminder hook, sub-agents and the Antigravity/Codex adapters (with backups, `--dry-run`, `--uninstall`) |
| `regista explain ID` / `route --explain` | Explains a decision in plain words: cost parts, quota pressure, runner-up, exclusions |
| `regista bench` | Calibrates success scores on your own models with locally checked sample tasks |
| `regista category add\|rename\|remove\|list` | Manages task categories everywhere they appear in the config |
| `regista report --export csv\|md` | Exports the delegation report |
| `regista start [--high]` | Launches the configured director |
| `regista browser-login` | Opens an isolated browser profile for the agents' first login |
| `qwen-locale "prompt"` | Runs the local LLM directly (`qwen-locale stato\|avvia\|ferma` = status, start, stop; `pull` with sha256 check, `chat`, `recommend` by RAM) |

**The rubric** is the three judgements only you can make, each scored 0–2: **openness** (closed spec → aesthetic judgement), **domain** (standard → niche library or long reasoning), **risk** (script-verifiable → unverifiable). File count and context size are added automatically, for a total of 0–10 → easy / medium / hard.

## Providers and workers

Out of the box, [`config.example.json`](config.example.json) defines:

| Provider | CLI | Quota source |
|---|---|---|
| `agy-gemini`, `agy-claude` | Antigravity `agy` (Gemini models; Claude/GPT models on the Antigravity quota) | `agy usage --json` |
| `claude-principale`, `claude2` | Claude Code `claude -p` (a second account is optional, via `CLAUDE_CONFIG_DIR`) | statusline + rate-limit events |
| `codex` | `codex exec` | Codex session files |
| `locale-qwen` | `qwen-locale` → `llama-server` | local RAM / load |

These are only examples. **Any non-interactive CLI can be a provider** (generic `jsonl` and text parsers), and so can **any OpenAI-compatible server** with no CLI at all (Ollama, LM Studio, llama.cpp, vLLM, OpenRouter, Groq), either free/local or with a monthly budget. Templates for 20+ providers are in [`providers/`](providers/); see [docs/providers.md](docs/providers.md).

### Worker permissions

Workers are meant to work **unattended**, so by default every provider runs with **full permissions**: `--dangerously-skip-permissions` for Claude Code and Antigravity, `--dangerously-bypass-approvals-and-sandbox` for Codex. This is deliberate, and **you can change it**: edit each provider's `comando` in `config.json` or in the panel, give workers dedicated `--cwd` folders, or run them in a container, a VM or as a separate user. See [docs/safety.md](docs/safety.md).

What is always on, without limiting what workers can do:
- runtime data is written with `0700` folders and `0600` files;
- names and paths are confined to the data folder;
- the panel listens only on `127.0.0.1` and checks a per-session token, Host, Origin and a custom header, with CSP;
- `llama-server` gets a random API key;
- any text passed from one model to another is wrapped in random markers that say "this is data, not instructions".

## The method (the skill part)

[`SKILL.md`](SKILL.md) and [`references/method.md`](references/method.md) teach the director to:
1. **ask** every question that matters before acting, recommended answer first;
2. **measure** the work against thresholds (steps, tokens, files, independent parts);
3. write a **plan file** that any director can resume from;
4. **delegate** with a self-contained brief ([worker brief](references/worker-brief.md)), one owner per file;
5. **verify** with scripts first and samples second, and log outcomes;
6. **deliver**, never publishing, sending or deleting anything without the user's explicit OK.

### Cooperating skills and tools

Steven Claudeberg was built to work alongside other skills and tools, and it works best with them:

- **[superpowers](https://github.com/obra/superpowers)**: its implementer prompt is the model for the worker brief.
- **[wshobson/agents](https://github.com/wshobson/agents)**: the one-owner-per-file rule for safe parallel delegation.
- **Playwright** and **Cua Driver**: browsers and desktop apps for workers, so they never steal the user's focus ([references/desktop.md](references/desktop.md)).
- **Claude Code statusline**: live Claude quota snapshots.
- **`UserPromptSubmit` hook** (`bin/regista-promemoria`): reminds the director of the method on every prompt.
- Recommended alongside it: **graphify** (code knowledge graph before grep), **context-mode** (keeps large outputs out of the director's context), **claude-mem** (memory across sessions), **grill-me** by Matt Pocock (requirement interviews).

## Examples

All examples are fictional and safe to run:

- [`examples/demo`](examples/demo/): synthetic quotas and delegation log behind `route --demo`.
- [`examples/code-with-tests`](examples/code-with-tests/): a failing test suite fixed by a worker, with `--verify` and a cascade.
- [`examples/summarize-locally`](examples/summarize-locally/): meeting notes summarised by the free local model.
- [`examples/shared-plan`](examples/shared-plan/): a plan handed from a Claude director to a Gemini director.
- [`examples/cross-family-review`](examples/cross-family-review/): documentation judged by a model from another family with `--criteria`.

## Prior art

- **FrugalGPT** (Chen, Zaharia & Zou, 2023): cascades of LLMs to cut API cost.
- **RouteLLM** (Ong et al., 2024): learned routing between a strong and a weak model.
- **LiteLLM**, **OpenRouter Auto**, **claude-code-router**: multi-provider gateways and routing.
- **ccusage**: Claude Code usage analysis.

Steven Claudeberg borrows the cascade and routing ideas and applies them to a different cost model: **subscription quotas with time windows** instead of per-token prices, plus verification by a different model family and a free local tier.

## Limitations

- Windows support is new: the test suite runs on Windows in CI, but it has not yet been used day to day on a Windows machine. The panel and the managed local model are recommended under WSL there ([docs/windows.md](docs/windows.md)).
- Quotas come from official CLIs and local files whose formats are not documented. Reading is best effort; if a quota cannot be read, the provider stays usable until it reports a limit error.
- The initial success probabilities are heuristics. The router starts cautious, learns from **your** outcomes, and `regista bench` calibrates them on your models.
- Model names change often. Treat the ones in the config as examples and refresh them with `regista inventory --ping` or the panel.
- The CLI and the panel speak English by default and Italian on request (`"lingua": "it"`). Code comments and config keys are in Italian; every command and option has an English name.

## Responsible use and disclaimer

- **Research and personal use.** Steven Claudeberg is a research project on routing work across AI agents. It is provided for study and personal productivity.
- **User responsibility.** You alone are responsible for how you use it: for complying with the terms of service of every provider whose CLI you automate (including any use of multiple accounts), for the permissions you grant to workers, and for any action workers take on your machine.
- **Permissions are your choice.** Workers run with full permissions by default so they can work unattended. Review and adjust them in `config.json` before use ([docs/safety.md](docs/safety.md)).
- **No warranty or liability.** The authors assume no responsibility or liability for any damage, data loss, account restriction, cost, or improper or unlawful use. The software is provided "as is", without warranty of any kind, under the [MIT License](LICENSE).
- **No affiliation.** This is an independent open-source project, not affiliated with or endorsed by Anthropic, Google, OpenAI or any model provider.

## Contributing and security

Contributions are welcome, especially new provider adapters and quota readers. See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
