# `regista bench` — Local Model Calibration Suite

`regista bench` calibrates your configured `(profile, effort)` arms against neutral, small, locally verified tasks so routing quality estimates (`q`) reflect **your** actual models instead of static example scores.

All grading is deterministic and local (`check.py` executed with Python standard library only): **zero judge tokens** are consumed.

## Quick Start

```bash
# 1. List available benchmark tasks
python3 scripts/bench.py --list

# 2. Preview planned runs, quota impact, and time estimate (executes nothing)
regista bench --dry-run

# 3. Run a focused calibration on selected categories and profiles
regista bench --category codice dati --profile gemini-hydrogen gpt-6-luna --tasks 1 --parallel 2

# 4. Save a Markdown report and apply proposed q updates (asks confirmation + creates backup)
regista bench --category sintesi email --report bench-report.md --apply
```

## CLI Options

| Option | Description |
|---|---|
| `--category C [...]` | Filter benchmark categories (repeatable or comma-separated). |
| `--profile P [...]` | Filter configured profile IDs or `profile:effort` arms from `instradamento.bracci`. |
| `--tasks N` | Run at most `N` tasks per selected category. |
| `--parallel K` | Run up to `K` delegations concurrently (default: `1`). |
| `--dry-run` | Print planned delegations, skipped tool-less pairs, quota warning, and runtime estimate without executing. |
| `--apply` | Write proposed `q` values to `instradamento.capacita.<profile>.q.<category>` after confirmation. |
| `--yes` / `-y` | Skip interactive confirmation prompt when `--apply` is set. |
| `--report FILE.md` | Write a Markdown summary and per-run breakdown to `FILE.md`. |
| `--list` | List discovered tasks in the benchmark directory and exit. |
| `--tasks-dir DIR` | Use a custom tasks directory instead of `bench/tasks`. |
| `--config PATH` | Explicit `config.json` path (otherwise respects `REGISTA_CONFIG`). |

## How Execution & Calibration Work

1. **Arm selection**: reads active profiles and efforts from `instradamento.bracci`. Profiles with `instradamento.capacita.<profile>.strumenti = false` are automatically excluded from tasks with `"strumenti": true` (and categories listed in `instradamento.requisiti.categorie_con_strumenti`).
2. **Quota notice**: before starting, prints how many delegations will be sent to each provider (marking local/free providers) plus an estimated runtime range.
3. **Isolated delegation**: each `(arm, task)` runs in a fresh temporary directory with starter files copied in, invoking `scripts/regista.py run` with forced `--provider`, `--model`, `--effort`, `--category`, `--cwd`, and `--out` so results also enter `registro.jsonl`.
4. **Objective verification**:
   - For `"strumenti": true` tasks, `check.py` runs via `--verify` on the modified workspace files.
   - For `"strumenti": false` tasks, the model response is saved to `answer.txt`, verified locally with `check.py`, and recorded with `regista.py outcome ... --note bench`.
5. **Bayesian proposal**: for each `(profile, category)` pair:

   ```text
   q_proposed = (successes + q_current * n0) / (total + n0)
   ```

   where `n0` comes from `instradamento.apprendimento.priore_n0` (falling back to `instradamento.qualita.priore_n0`, or `6`), and `q_current` comes from existing `instradamento.capacita.<profile>.q.<category>` or the model's prior `p0`.
6. **Safe apply**: `--apply` asks for confirmation, validates the updated config through `regista.valida()`, saves a timestamped backup `config.json.bak-bench-YYYYMMDD-HHMMSS`, and updates **only** `instradamento.capacita`.

## Built-in Task Suite (`bench/tasks/`)

| Category | Task | Mode | Objective Check |
|---|---|---|---|
| `codice` | `bugfix_csv_stats` | `tools` | Unit tests on `stats.py` (`sample.csv`, whitespace, blanks, even/odd median, errors) |
| `codice` | `cli_slugify` | `tools` | Function + subprocess CLI tests (`--max-length`, `--stdin`, Unicode NFKD) |
| `documenti` | `api_changelog` | `tools` | `CHANGELOG_2_4.md` title, 5 required headings, key facts, bullet & word bounds |
| `documenti` | `incident_postmortem` | `text-only` | 4 required headings, exact date/duration/impact/cause, >=3 action items, word bounds |
| `dati` | `sales_aggregation` | `tools` | `metrics.json` schema and exact revenue/region/AOV numbers |
| `dati` | `ab_test_summary` | `text-only` | JSON rates, absolute/relative lift, winner, and two-proportion z-score |
| `sintesi` | `policy_brief` | `text-only` | 3 Markdown headings, >=4 bullets, 5 exact figures, word bounds |
| `sintesi` | `meeting_minutes` | `text-only` | JSON decisions + action items with exact owners and ISO due dates |
| `email` | `delay_notice` | `text-only` | Subject, greeting, sign-off, order ID, dates, promo code, contact, word bounds |
| `email` | `meeting_reschedule` | `text-only` | Subject, recipient, meeting title, proposed slots, deadline, word bounds |
| `verifica` | `config_audit` | `text-only` | Exact violation field set with zero false positives |
| `verifica` | `code_review_bugs` | `tools` | Read-only check on `inventory.py` + `audit.json` covering all 3 defective functions |
| `ricerche` | `fact_extraction` | `text-only` | Offline structured JSON extraction of 3 satellites + heaviest/earliest facts |
| `copioni` | `product_teaser` | `text-only` | 4 timed scenes, `VISUAL:`/`VO:` lines, product/CTA presence, VO word budget |

## Adding Custom Tasks

Create a directory `bench/tasks/<category>/<task_name>/` containing:

- `task.json`:
  ```json
  {
    "categoria": "codice",
    "titolo": "Short neutral title",
    "prompt": "Self-contained instructions for the worker.",
    "strumenti": true,
    "timeout_s": 120,
    "check": "check.py"
  }
  ```
- Optional starter files copied into the temporary working directory.
- `check.py`: pure standard-library Python script executed via `sys.executable` inside the working directory (exit `0` = pass, non-zero = fail). For `"strumenti": false` tasks, read the worker's response from `answer.txt`.
- `example_answer/`: known-good solution files (or `answer.txt`) used by `tests/test_bench.py` to verify that `check.py` passes on a valid solution and fails on a wrong one.
