# Example: Local Summarization with Zero Cloud Quota (`qwen-locale`)

This example demonstrates delegating a short, self-contained summarization task to the local Qwen model so no cloud subscription quota is spent.

## Scenario

`meeting-notes.md` is a ~1-page fictional engineering sync note for `acme-api`. Because the task is closed, standard, and easy to spot-check (`--rubric 0,0,0`), the router prefers the local model (`locale-qwen`).

## Option A: Via the Expected-Cost Router (`worker`)

Preview the routing decision:

```bash
regista route --category sintesi --rubric 0,0,0 --input examples/summarize-locally/meeting-notes.md
```

Run the summarization task:

```bash
worker "Summarize meeting-notes.md into 5 bullet points: decisions, owners, and blockers." \
  --category sintesi \
  --rubric 0,0,0 \
  --cwd examples/summarize-locally \
  --input examples/summarize-locally/meeting-notes.md
```

### Illustrative Output

```text
[regista] Task ID: 20261209-121000-sintesi
[regista] Difficulty: easy (rubric 0,0,0) | Selected: locale-qwen (local, 0 cloud tokens)
- API latency fix: Bob will cache JSON schema compilation at startup in schemas.py (PR by Wednesday 17:00).
- DB pooling: Clara will lower per-pod Postgres pool size to 6, route jobs via PgBouncer, and re-run soak tests.
- Webhooks: Dan/backend will stop retries on 400/404/410 while keeping 72h backoff for 5xx behind webhook_fast_fail_4xx.
- Key rotation: Alice will prepare the customer notice for 30-day HMAC rotation using existing dual-key support.
- Blocker: Clara needs an isolated Redis namespace for load testing before Friday sign-off.
```

## Option B: Direct Local Helper (`qwen-locale`)

For quick one-off summaries of short text without creating a task record:

```bash
qwen-locale "Summarize into 5 concise bullets (decisions, owners, blockers):" --livello basso --input examples/summarize-locally/meeting-notes.md
```

If the local server is busy (e.g., during heavy rendering), `qwen-locale` returns `OCCUPATO` and `worker` automatically falls back to the next cheapest available provider.
