# Contributing to Steven Claudeberg

Contributions are welcome — bug fixes, routing improvements, documentation, tests, and new provider guides.

## Requirements and Local Setup

- **Runtime**: Python `>= 3.10` with **zero external runtime dependencies** (standard library only). Keep the core (`scripts/*.py`) and web panel (`pannello/pannello.html`) dependency-free.
- **Development tools** (optional, for testing and linting): `pytest` and `ruff`.

```bash
git clone <repo-url>
cd claudeberg
python3 --version   # >= 3.10
```

For local development with linting and tests:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install pytest ruff
```

## Running Tests, Linting, and the Offline Demo

1. **Synthetic routing demo** (invokes no external AI CLIs and touches no real user data):
   ```bash
   python3 scripts/regista.py route --demo --category codice --rubric 1,1,1
   python3 scripts/regista.py route --demo --category codice --rubric 1,1,1 --all
   python3 scripts/regista.py route --demo --category serie --rubric 0,0,0 --json
   ```
2. **Isolated testing with a temporary config**:
   Point `REGISTA_CONFIG` to a temporary copy of `config.example.json` whose `esecuzione.cartella_dati` points to a temporary directory so your real runtime state is never touched:
   ```bash
   REGISTA_CONFIG=/tmp/claudeberg-test-config.json python3 scripts/regista.py config
   REGISTA_CONFIG=/tmp/claudeberg-test-config.json python3 scripts/regista.py report --days 7
   ```
3. **Test suite and linter**:
   ```bash
   pytest
   ruff check scripts tests
   ```

## Coding Conventions

- **Zero runtime dependencies**: Do not add third-party PyPI packages to `scripts/` or external CDN/framework dependencies to `pannello/pannello.html`.
- **CLI parity**: Keep Italian primary subcommands/flags and their English aliases (`run`, `route`, `status`, `quotas`, `inventory`, `probe`, `check`, `outcome`, `report`, `plan`, `measure`, `panel`, `sync-agents`, `clean-log`, and matching `--category`, `--rubric`, `--verify`, etc.) in sync.
- **Config validation**: Any new key in `config.example.json` should be validated in `valida()` / `_valida_instradamento()` in `scripts/regista.py` and documented.
- **Security invariants**: Preserve `0700` directory / `0600` file permissions for runtime data, `nome_sicuro()` / `percorso_confinato()` path confinement, web panel session-token and security-header checks, and `incapsula_dati()` framing on inter-model data. See [docs/safety.md](docs/safety.md).
- **Comments and internal schema**: Existing Italian comments and internal JSON keys in the codebase are intentional and allowed — you do not need to translate them when making unrelated changes. New code may use concise English or Italian comments; public documentation under `docs/` and top-level Markdown files should be written in English.

## Adding New CLIs and Providers

Most AI CLIs require no Python changes at all — they can be configured directly via `fornitori.<name>` with `"parser": "testo"`. See [docs/providers.md](docs/providers.md) for the complete schema, parser options, and an end-to-end example. If a widely used CLI emits structured NDJSON with token/quota telemetry that benefits from a dedicated parser in `estrai()`, include unit tests with anonymized sample payloads.

## Platforms and CI

CI runs the full test suite on Ubuntu, macOS and Windows with Python 3.10 and 3.13, plus ShellCheck and Gitleaks. Platform-specific code goes through `scripts/_piattaforma.py`; tests that need POSIX features must be skipped on Windows with a reason, never deleted.

## Privacy and Pull Request Checklist

Before opening a pull request:

- **No personal or private data**: Never commit real personal names, client or company names, private project paths, local home paths (e.g., `/home/<user>/...`), `config.json`, runtime logs, or API keys. Use neutral fictional placeholders (such as `Alice`, `acme-api`, or `demo-project`) in tests and examples.
- Scan for your own private words before pushing: `CLAUDEBERG_PRIVACY_WORDS="name,company,project" python3 -m pytest -q` (the list stays in your shell, never in the repo).
- Keep diffs focused and verify `pytest`, `ruff check`, and `regista route --demo` pass cleanly.
