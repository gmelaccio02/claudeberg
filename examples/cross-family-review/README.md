# Example: Cross-Family Review (`--criteria`)

When a task produces prose or documentation that cannot be checked by a unit-test script, use `--criteria FILE`. Steven Claudeberg sends the worker's output to a **verifier from a different model family** (e.g., local Qwen 9B, GPT Luna, or Gemini Hydrogen), which replies `OK` or `KO: <reason>`.

## Scenario

You want a worker to produce or update `auth-guide-draft.md` for `acme-api` and automatically verify it against `criteria.md` without spending your own director tokens reading the full draft first.

## Run with Cross-Family Verification

```bash
worker "Update auth-guide-draft.md to meet all requirements in criteria.md." \
  --category documenti \
  --rubric 1,0,1 \
  --cwd examples/cross-family-review \
  --input examples/cross-family-review/auth-guide-draft.md \
  --criteria examples/cross-family-review/criteria.md
```

### Illustrative Output (Pass)

```text
[regista] Task ID: 20261209-121500-documenti
[regista] Difficulty: easy (rubric 1,0,1) | Gate: --criteria criteria.md
[regista] Worker: agy-gemini (gemini-4-neon-low)
[criteria] Verifying with cross-family reviewer: locale-qwen (qwen3.5-9b)
[criteria] Result: OK
[regista] Outcome recorded automatically: ok
```

### Illustrative Output (Rejection)

```text
[criteria] Result: KO: Missing 'Error Codes' JSON 401 example and exceeds 400 words.
[regista] Outcome: check-failed (exit 4)
```

## Notes

- `--criteria` is designed for text and code; do not use it for video frames or binary assets.
- Passing `--criteria` also records the quality outcome automatically, feeding the router's learning loop.
