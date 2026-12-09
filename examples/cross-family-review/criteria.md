# Review Criteria: acme-api Authentication Guide

A submission passes (`OK`) only if ALL items below hold:

1. **Scope:** Covers only Bearer JWT authentication and key rotation for `acme-api` v2.4 (no unrelated endpoints).
2. **Required sections:** Contains `Overview`, `Token Format`, `Error Codes`, and `Key Rotation`.
3. **Concrete examples:** Includes at least one `curl` request example using `Authorization: Bearer <token>` and one JSON error response (`401`).
4. **No placeholders:** No `TODO`, `TBD`, or `lorem ipsum` left in the text.
5. **Conciseness:** Total length under 400 words.
