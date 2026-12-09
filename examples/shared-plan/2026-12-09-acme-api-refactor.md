# Plan: acme-api Authentication Refactor

- **Created:** 2026-12-09
- **Initial director:** claude-code (Opus medium)
- **Handoff note:** Claude weekly quota hit the 25% director reserve after task `T2`. Next director (Gemini on AGY) resumes from `T3` excluding `claude-principale,claude2`.

| id | stato | operaio | categoria | difficoltà | input | output | verifica | dipende |
|---|---|---|---|---|---|---|---|---|
| T1 | fatto | agy-gemini | codice | facile | src/auth/legacy.py | src/auth/tokens.py | python3 -m pytest tests/test_tokens.py -q | - |
| T2 | fatto | codex | codice | media | src/auth/tokens.py | src/middleware/jwt_guard.py | python3 -m pytest tests/test_guard.py -q | T1 |
| T3 | da-fare | - | documenti | facile | src/auth/tokens.py, src/middleware/jwt_guard.py | docs/auth-migration.md | criteria.md | T1, T2 |
| T4 | da-fare | - | codice | media | tests/ | tests/test_e2e_auth.py | python3 -m pytest -q | T2 |
