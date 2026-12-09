# Example: Code Fix with Automatic Verification (`--verify`) and Cascade

This example shows how Steven Claudeberg delegates a small coding task with an automated test gate (`--verify "python3 -m pytest -q"`).

## Scenario

`slugify.py` contains a minimal `slugify(text)` implementation that fails all three tests in `test_slugify.py`.

Run the tests first to confirm they fail:

```bash
cd examples/code-with-tests
python3 -m pytest -q
```

Expected initial result: `3 failed` (exit code 1).

## Routing Preview (Dry Run)

Before running any worker, inspect which arm the expected-cost router selects:

```bash
regista route --category codice --rubric 0,0,0 --verify "python3 -m pytest -q"
```

Because `rubric` is `0,0,0` (easy, closed spec, script-verifiable) and `--verify` is provided, the router starts from the cheapest qualified arm and enables automatic **cascade** (up to 2 escalations on failure).

## Run the Worker

```bash
worker "Fix slugify() in slugify.py so all tests in test_slugify.py pass. Do not modify test_slugify.py." \
  --category codice \
  --rubric 0,0,0 \
  --cwd . \
  --verify "python3 -m pytest -q"
```

### Illustrative Output (Cascade on Failure)

```text
[regista] Task ID: 20261209-120500-codice
[regista] Difficulty: easy (rubric 0,0,0) | Role: normal | Gate: --verify
[regista] Attempt 1/3 -> agy-gemini (gemini-4-neon-low)
[verify]  Running: python3 -m pytest -q
[verify]  FAILED (exit 1): 1 failed, 2 passed in 0.04s
[regista] Cascading to next arm with partial work and failure log...
[regista] Attempt 2/3 -> codex (gpt-6.2-astra-low)
[verify]  Running: python3 -m pytest -q
[verify]  PASSED (exit 0): 3 passed in 0.03s
[regista] Outcome recorded automatically: ok
```

## Notes

- `--verify` runs inside `--cwd` after each attempt; exit code `0` marks the task `ok` automatically.
- If all cascade attempts fail, the command exits with code `4` (`OUTCOME: check-failed`) without overwriting your repo history.
