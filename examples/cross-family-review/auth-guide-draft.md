# acme-api Authentication Guide (Draft)

## Overview
All `acme-api` v2.4 endpoints require a signed Bearer JWT issued by the Northwind Auth service.

## Token Format
Send the token in the `Authorization` header:

```bash
curl -sS https://api.example.com/v2/invoices \
  -H "Authorization: Bearer <token>"
```

## Error Codes
Missing or expired tokens return HTTP `401`:

```json
{"error": "invalid_token", "message": "Token expired or signature mismatch"}
```

## Key Rotation
Signing keys rotate every 30 days. Clients should cache JWKS responses for at most 15 minutes and retry once on `401` if a key ID (`kid`) is not found.
