# Northwind Payments — Weekly Platform Sync (2026-12-08)

**Attendees:** Alice (Tech Lead), Bob (Backend), Clara (SRE), Dan (Product)  
**Project:** `acme-api` v2.4 release readiness

## 1. API Gateway Latency
Bob reported that p99 latency on `/v2/invoices` spiked from 140 ms to 410 ms after enabling request-body schema validation on Monday. Profiling showed the JSON schema compiler was being instantiated per request instead of cached at startup.
- **Decision:** Bob will move schema compilation to module initialization (`schemas.py`) and add a benchmark check in CI.
- **Target:** PR open by Wednesday 17:00.

## 2. Database Connection Pool Exhaustion
Clara shared incident notes from staging load tests: Postgres hit `max_connections=100` when 12 worker pods scaled simultaneously. Each pod currently opens a pool of 15 connections.
- **Decision:** Reduce per-pod pool size to 6 and route background jobs through PgBouncer in transaction pooling mode.
- **Owner:** Clara will update the Helm chart values and re-run the 20-minute soak test.

## 3. Webhook Retry Policy
Dan asked whether failed merchant webhooks should still retry for 72 hours. Support tickets show that 95% of permanent 4xx endpoints never recover, creating noise in the dead-letter queue.
- **Decision:** Keep 72-hour exponential backoff for `5xx` and network timeouts; stop retries immediately on `400`, `404`, and `410` after logging an alert to the merchant dashboard.
- **Target:** Ship behind feature flag `webhook_fast_fail_4xx` in v2.4.

## 4. Secret Rotation Window
Security requested moving HMAC signing key rotation from quarterly to every 30 days. Dual-key verification (`X-Signature-Current` and `X-Signature-Next`) is already supported in `acme-api`, so zero downtime is expected.
- **Action:** Alice will draft the customer migration notice and coordinate with Support before enabling the 30-day schedule in January.

## 5. Next Steps & Risks
- **Blocker:** Load test environment shares a Redis cluster with QA; Clara needs a dedicated namespace before Friday's sign-off.
- **Next sync:** Monday 10:00 UTC.
