# Synthetic Demo Dataset (`examples/demo/`)

This folder contains synthetic runtime data used by `regista route --demo` (or `regista instrada --demo`) to preview Steven Claudeberg's expected-cost routing engine without invoking any external AI CLI or reading local user files.

## What It Simulates

- **`quote.json`** — Synthetic remaining quotas and 48-hour quota history (`storia`) across six providers:
  - `agy-gemini`: `5h` window at 62% remaining (resets in ~2h 15m), `weekly` at 48% remaining (resets in ~54h), active burn rate over 48h.
  - `agy-claude`: `5h` at 84% remaining, `weekly` at 74% remaining, moderate burn rate.
  - `codex`: 30-day window (`unica`) at 78% remaining, light burn rate.
  - `claude-principale`: `5h` at 72%, `weekly` at 58% (with 25% weekly reserve configured for the director).
  - `claude2`: `5h` at 91%, `weekly` at 82%.
  - `locale-qwen`: local model with zero remote quota (`lambda = 0`).
- **`registro.jsonl`** — 48 synthetic delegations across 6 categories (`codice`, `documenti`, `dati`, `serie`, `verifica`, `sintesi`) and 9 model+effort arms, with token counts, durations, quota deltas, and explicit quality outcomes on >80% of the last 30 delegations. This activates the Beta-Bernoulli learning gate (P7/P8) and populates empirical token/time medians.

## How `--demo` Works

When you run `regista route --demo`:

1. It loads `config.example.json` (unless `REGISTA_CONFIG` is explicitly set, or `config.json` exists as fallback).
2. It copies `examples/demo/` into a private temporary directory (`0700`) and shifts all ISO-8601 timestamps relative to the current UTC time so the 48-hour burn-rate history and reset windows stay fresh.
3. It treats configured provider binaries as available without probing `PATH` or calling external CLIs.
4. It runs the full expected-cost routing calculation (`q`, shadow price `lambda`, `E[C]` breakdown, cascade/safe choice) and deletes the temporary directory on exit.

## Try It

```bash
# Preview routing for a medium documentation task
regista route --demo --category documenti --rubric 1,0,1

# Preview routing for a coding task with full estimation sources
regista route --demo --category codice --rubric 1,1,1 --all

# Preview a batch classification task (zero-cost local model eligible)
regista route --demo --category serie --rubric 0,0,0

# Machine-readable JSON output
regista route --demo --category dati --rubric 1,1,0 --json
```
