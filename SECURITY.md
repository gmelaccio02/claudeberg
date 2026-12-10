# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `0.1.x` | Yes |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately through **GitHub Private Vulnerability Reporting** on this repository:

1. Open the [private vulnerability report form](https://github.com/gmelaccio02/claudeberg/security/advisories/new) (or go to the **Security** tab and click **Report a vulnerability**).
2. Include a clear description, reproduction steps or proof of concept, affected files/versions, and suggested mitigation if available.

We aim to acknowledge reports within 5 business days and coordinate a fix before public disclosure.

## Scope

### In Scope

- **Local web panel (`scripts/pannello_server.py`, `pannello/pannello.html`)**: authentication bypass (`X-Regista-Token`), CSRF, DNS rebinding, XSS/CSP bypass, path traversal, or unintended side effects on `GET` endpoints.
- **Core CLI and routing scripts (`scripts/regista.py`, `scripts/estensioni.py`, `scripts/qwen_locale.py`, `bin/*`)**: path traversal outside `esecuzione.cartella_dati` or `~/.claude/agents/`, unsafe file permissions (runtime data should stay `0700`/`0600`), argument/flag injection when invoking provider CLIs, `llama-server` loopback authentication bypass, or config validation (`valida()`) bypasses.
- **Inter-model framing**: failures in random-nonce data encapsulation (`incapsula_dati`) or unintended leakage of sensitive runtime files.

### Out of Scope

- Vulnerabilities in third-party provider CLIs (`claude`, `agy`, `codex`, `llama-server`) — please report those to the respective upstream vendors.
- Risks arising from user-configured full-permission flags (`--dangerously-skip-permissions`, `--dangerously-bypass-approvals-and-sandbox`), user-supplied shell commands in `--verify`, or running untrusted repositories without OS/container isolation.
- Compliance with third-party AI provider Terms of Service.

For the full execution model, default permission flags, hardening controls, and instructions on restricting worker permissions, see [docs/safety.md](docs/safety.md).
