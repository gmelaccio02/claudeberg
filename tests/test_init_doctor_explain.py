"""Tests for init wizard, doctor, route --explain, explain ID, start, category, report --export, and subcommands."""
from __future__ import annotations

import csv
import importlib
import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO_ROOT, SCRIPTS_DIR, build_test_config, write_config

REGISTA_PY = SCRIPTS_DIR / "regista.py"
ALL_PRESETS = (
    "claude-only",
    "claude-codex",
    "gemini-local",
    "local-only",
    "copilot-cursor-local",
    "everything",
)


def _make_fake_bin(bin_dir: Path, names: tuple[str, ...]) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        if os.name == "nt":
            # Windows only resolves executables with a PATHEXT extension (real CLIs are .exe/.cmd).
            (bin_dir / (name + ".cmd")).write_text("@echo ok\r\n", encoding="utf-8")
            continue
        script = bin_dir / name
        script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        os.chmod(script, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
    return bin_dir


def _run_regista(args: list[str], env: dict[str, str], stdin_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(REGISTA_PY), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        input=stdin_text,
        timeout=30,
    )


def _base_env(fake_home: Path, fake_bin: Path, cfg_path: Path | None = None) -> dict[str, str]:
    env = {
        "HOME": str(fake_home),
        "USERPROFILE": str(fake_home),
        "PATH": str(fake_bin),
        "LANG": "C.UTF-8",
    }
    if os.name == "nt":
        # Minimal Windows runtime variables (no PATH entries, so detection stays limited to fake_bin).
        for var in ("SYSTEMROOT", "PATHEXT", "TEMP", "TMP"):
            if os.environ.get(var):
                env[var] = os.environ[var]
    if cfg_path is not None:
        env["REGISTA_CONFIG"] = str(cfg_path)
    return env


def test_init_yes_detects_only_installed_providers_and_backs_up(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = _make_fake_bin(tmp_path / "bin", ("claude", "agy", "ollama"))
    out_cfg = tmp_path / "config.json"
    env = _base_env(fake_home, fake_bin, out_cfg)

    res = _run_regista(["init", "--yes", "--output", str(out_cfg)], env=env)
    assert res.returncode == 0, res.stderr + res.stdout
    assert out_cfg.is_file()
    assert "regista doctor" in res.stdout
    assert "regista route --demo" in res.stdout
    assert "regista setup" in res.stdout
    assert "regista bench" in res.stdout

    cfg = json.loads(out_cfg.read_text(encoding="utf-8"))
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    regista = importlib.import_module("regista")
    assert regista.valida(cfg) == []

    # Only detected providers (claude -> claude-principale, agy -> agy-gemini + agy-claude, ollama -> ollama)
    assert set(cfg["fornitori"].keys()) == {"claude-principale", "agy-gemini", "agy-claude", "ollama"}
    # No template metadata keys ("_...") leaked into provider definitions
    for f_cfg in cfg["fornitori"].values():
        assert not any(k.startswith("_") for k in f_cfg)
    assert set(cfg["catena"]).issubset(set(cfg["fornitori"].keys()))
    assert set(cfg["instradamento"]["quota"]["base_lambda"].keys()) == set(cfg["fornitori"].keys())
    assert cfg["lingua"] == "en"

    # Re-running init creates a backup of the existing file
    res2 = _run_regista(["init", "--yes", "--output", str(out_cfg), "--lang", "it"], env=env)
    assert res2.returncode == 0, res2.stderr + res2.stdout
    backups = list(tmp_path.glob("config.json.bak-*"))
    assert len(backups) >= 1
    cfg2 = json.loads(out_cfg.read_text(encoding="utf-8"))
    assert cfg2["lingua"] == "it"
    assert regista.valida(cfg2) == []


@pytest.mark.parametrize("preset_name", ALL_PRESETS)
def test_init_all_presets_produce_valid_config(tmp_path, preset_name):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = _make_fake_bin(tmp_path / "bin", ())
    out_cfg = tmp_path / f"{preset_name}.json"
    env = _base_env(fake_home, fake_bin, out_cfg)

    res = _run_regista(["init", "--preset", preset_name, "--yes", "--output", str(out_cfg)], env=env)
    assert res.returncode == 0, f"{preset_name}: {res.stderr}\n{res.stdout}"
    cfg = json.loads(out_cfg.read_text(encoding="utf-8"))

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    regista = importlib.import_module("regista")
    assert regista.valida(cfg) == []

    if preset_name == "local-only":
        assert set(cfg["fornitori"].keys()) == {"ollama", "llamacpp-server"}


def test_init_interactive_prompt_selection(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = _make_fake_bin(tmp_path / "bin", ("claude", "ollama"))
    out_cfg = tmp_path / "interactive.json"
    env = _base_env(fake_home, fake_bin, out_cfg)

    # First prompt picks provider #1 (claude-code); enter empty for any follow-up
    res = _run_regista(["init", "--output", str(out_cfg)], env=env, stdin_text="claude-code\n\n")
    assert res.returncode == 0, res.stderr + res.stdout
    cfg = json.loads(out_cfg.read_text(encoding="utf-8"))
    assert set(cfg["fornitori"].keys()) == {"claude-principale"}


def test_doctor_valid_config_exit_0_and_json(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = _make_fake_bin(tmp_path / "bin", ("claude", "agy", "ollama"))
    out_cfg = tmp_path / "config.json"
    env = _base_env(fake_home, fake_bin, out_cfg)

    # Generate valid config from detected CLIs
    r_init = _run_regista(["init", "--yes", "--output", str(out_cfg)], env=env)
    assert r_init.returncode == 0, r_init.stderr

    # Redirect data dir into tmp_path
    cfg = json.loads(out_cfg.read_text(encoding="utf-8"))
    cfg["esecuzione"]["cartella_dati"] = str(tmp_path / "data")
    out_cfg.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    res = _run_regista(["doctor", "--json"], env=env)
    assert res.returncode == 0, res.stderr + res.stdout
    data = json.loads(res.stdout)
    assert data["ok"] is True
    assert data["summary"]["fail"] == 0
    names = {c["name"] for c in data["checks"]}
    expected_checks = {
        "python",
        "platform",
        "config",
        "data_dir",
        "provider:claude-principale",
        "claude:statusline",
        "claude:hook",
        "subagents",
    }
    assert expected_checks.issubset(names)

    # Italian alias "diagnosi" works identically
    res_it = _run_regista(["diagnosi", "--json"], env=env)
    assert res_it.returncode == 0
    assert json.loads(res_it.stdout)["ok"] is True


def test_doctor_missing_cli_returns_fail(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    # Create config with claude-code, then run doctor with empty PATH so 'claude' is missing
    fake_bin_init = _make_fake_bin(tmp_path / "bin_init", ("claude",))
    out_cfg = tmp_path / "config.json"
    r_init = _run_regista(["init", "--preset", "claude-only", "--yes", "--output", str(out_cfg)],
                          env=_base_env(fake_home, fake_bin_init, out_cfg))
    assert r_init.returncode == 0, r_init.stderr

    cfg = json.loads(out_cfg.read_text(encoding="utf-8"))
    cfg["esecuzione"]["cartella_dati"] = str(tmp_path / "data")
    out_cfg.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    empty_bin = tmp_path / "empty_bin"
    empty_bin.mkdir()
    res = _run_regista(["doctor", "--json"], env=_base_env(fake_home, empty_bin, out_cfg))
    assert res.returncode == 1
    data = json.loads(res.stdout)
    assert data["ok"] is False
    prov_check = next(c for c in data["checks"] if c["name"] == "provider:claude-principale")
    assert prov_check["status"] == "FAIL"
    assert prov_check.get("hint") or prov_check.get("suggestion")


def test_doctor_windows_platform_warns_wsl(monkeypatch, tmp_path):
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    doctor = importlib.import_module("doctor")
    plat = importlib.import_module("_piattaforma")
    monkeypatch.setattr(plat, "IS_WINDOWS", True)
    chk = doctor._check_platform("en")
    assert chk["status"] == "WARN"
    assert "WSL" in (chk.get("hint") or chk.get("detail") or "")


def test_route_demo_explain_and_explain_id(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = _make_fake_bin(tmp_path / "bin", ())
    env = _base_env(fake_home, fake_bin)

    res = _run_regista(["route", "--demo", "--category", "codice", "--difficulty", "media", "--explain"], env=env)
    assert res.returncode == 0, res.stderr + res.stdout
    out = res.stdout
    assert "Explanation:" in out
    assert "Expected cost E[C]" in out
    assert "Quota pressure:" in out
    assert "Runner-up:" in out
    assert "Excluded arms:" in out

    # explain ID on demo registry entry
    res_ex = _run_regista(["explain", "demo-001", "--demo"], env=env)
    assert res_ex.returncode == 0, res_ex.stderr + res_ex.stdout
    assert "demo-001" in res_ex.stdout
    assert "E[C]" in res_ex.stdout
    assert "Runner-up:" in res_ex.stdout

    # explain ID with embedded snapshot in Italian config
    cfg = build_test_config(tmp_path)
    cfg["lingua"] = "it"
    cfg_path = write_config(tmp_path / "cfg_it.json", cfg)
    data_dir = Path(cfg["esecuzione"]["cartella_dati"])
    data_dir.mkdir(parents=True, exist_ok=True)
    log_entry = {
        "quando": "2026-12-09T10:00:00Z",
        "id": "task-42",
        "fornitore": "agy-gemini",
        "braccio": "gemini-hydrogen:medium",
        "modello": "gemini-4-hydrogen-medium",
        "effort": "medium",
        "categoria": "codice",
        "difficolta": "media",
        "controllo": "script",
        "esito": "ok",
        "durata_s": 12.5,
        "uso": {"input": 5000, "output": 1000},
        "q_stimata": 0.9,
        "costo_atteso": 14.2,
        "lambda": 0.85,
        "spiegazione": {
            "modo": "sicuro",
            "q_min": 0.8,
            "C1": 10.0,
            "c_tok": 7.0,
            "c_tempo": 3.0,
            "c_ver": 0,
            "rifacimento": 4.2,
            "lambda_dettaglio": {
                "lambda": 0.85,
                "base": 1.0,
                "finestre": {"weekly": {"R": 65.0, "H": 48.0, "B": 0.5, "fonte_B": "storia 24h", "sigma": 0.85, "riserva": 0}},
            },
            "secondo": {"braccio": "gemini-neon:medium", "fornitore": "agy-gemini", "E": 18.0, "q": 0.95, "ammesso": True},
            "esclusi": {"servono strumenti": ["qwen-locale:basso"]},
        },
    }
    (data_dir / "registro.jsonl").write_text(json.dumps(log_entry) + "\n", encoding="utf-8")

    res_it = _run_regista(["spiega", "task-42"], env=_base_env(fake_home, fake_bin, cfg_path))
    assert res_it.returncode == 0, res_it.stderr + res_it.stdout
    assert "Costo atteso E[C]" in res_it.stdout
    assert "Secondo classificato:" in res_it.stdout
    assert "Bracci esclusi:" in res_it.stdout
    assert "scarsita'" in res_it.stdout

    # Unknown ID returns non-zero
    res_miss = _run_regista(["explain", "nonexistent-999"], env=_base_env(fake_home, fake_bin, cfg_path))
    assert res_miss.returncode == 1


def test_category_add_rename_remove_list_preserves_valida(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = _make_fake_bin(tmp_path / "bin", ())
    cfg = build_test_config(tmp_path)
    # Seed extra category references (inattivita_per_categoria and capacita.*.q)
    cfg["esecuzione"]["inattivita_per_categoria"]["codice"] = 15
    cfg["instradamento"]["capacita"]["gemini-neon"]["q"] = {"codice": 0.91}
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = _base_env(fake_home, fake_bin, cfg_path)

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    regista = importlib.import_module("regista")

    # list
    r_list = _run_regista(["category", "list"], env=env)
    assert r_list.returncode == 0
    assert "codice" in r_list.stdout

    # add --like codice
    r_add = _run_regista(["category", "add", "backend", "--like", "codice"], env=env)
    assert r_add.returncode == 0, r_add.stderr + r_add.stdout
    c1 = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert regista.valida(c1) == []
    assert "backend" in c1["profili"]["categorie"]
    assert "backend" in c1["instradamento"]["macro_categorie"]["codice"]
    assert "backend" in c1["instradamento"]["requisiti"]["categorie_con_strumenti"]
    assert "backend" in c1["instradamento"]["verificatore"]["categorie"]
    assert c1["esecuzione"]["inattivita_per_categoria"]["backend"] == 15
    assert c1["instradamento"]["capacita"]["gemini-neon"]["q"]["backend"] == 0.91
    p_neon = c1["profili"]["modelli"]["gemini-neon"]["punteggi"]
    assert p_neon["backend"] == p_neon["codice"]
    assert list(tmp_path.glob("config.json.bak-*"))

    # rename backend -> api_backend
    r_ren = _run_regista(["categoria", "rename", "backend", "api_backend"], env=env)
    assert r_ren.returncode == 0, r_ren.stderr + r_ren.stdout
    c2 = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert regista.valida(c2) == []
    assert "backend" not in c2["profili"]["categorie"]
    assert "api_backend" in c2["profili"]["categorie"]
    assert "api_backend" in c2["instradamento"]["macro_categorie"]["codice"]
    assert "backend" not in c2["instradamento"]["macro_categorie"]["codice"]
    assert c2["esecuzione"]["inattivita_per_categoria"]["api_backend"] == 15
    assert c2["instradamento"]["capacita"]["gemini-neon"]["q"]["api_backend"] == 0.91

    # remove api_backend
    r_rem = _run_regista(["category", "remove", "api_backend"], env=env)
    assert r_rem.returncode == 0, r_rem.stderr + r_rem.stdout
    c3 = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert regista.valida(c3) == []
    assert "api_backend" not in c3["profili"]["categorie"]
    assert "api_backend" not in c3["instradamento"]["macro_categorie"]["codice"]
    assert "api_backend" not in c3["instradamento"]["requisiti"]["categorie_con_strumenti"]
    assert "api_backend" not in c3["instradamento"]["verificatore"]["categorie"]
    assert "api_backend" not in c3["esecuzione"]["inattivita_per_categoria"]
    assert "api_backend" not in c3["instradamento"]["capacita"]["gemini-neon"]["q"]


def test_report_export_csv_and_md(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = _make_fake_bin(tmp_path / "bin", ())
    cfg = build_test_config(tmp_path)
    cfg_path = write_config(tmp_path / "config.json", cfg)
    data_dir = Path(cfg["esecuzione"]["cartella_dati"])
    data_dir.mkdir(parents=True, exist_ok=True)

    # Populate synthetic recent delegations in registro.jsonl
    import datetime as dt
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries = [
        {
            "quando": now_iso, "id": "d1", "fornitore": "agy-gemini",
            "esito": "ok", "durata_s": 20.0, "uso": {"input": 10000, "output": 2000},
        },
        {"quando": now_iso, "evento": "esito", "id": "d1", "esito_regista": "ok"},
        {
            "quando": now_iso, "id": "d2", "fornitore": "codex",
            "esito": "ok", "durata_s": 15.0, "uso": {"input": 5000, "output": 1000},
        },
        {
            "quando": now_iso, "id": "d3", "fornitore": "claude-principale",
            "esito": "ok", "durata_s": 30.0, "uso": {"input": 8000, "output": 1500},
        },
    ]
    (data_dir / "registro.jsonl").write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

    env = _base_env(fake_home, fake_bin, cfg_path)
    res_csv = _run_regista(["report", "--export", "csv", "--days", "7"], env=env)
    assert res_csv.returncode == 0, res_csv.stderr + res_csv.stdout
    rows = list(csv.DictReader(io.StringIO(res_csv.stdout)))
    assert len(rows) >= 4  # 3 providers + TOTAL
    by_prov = {r["provider"]: r for r in rows}
    assert by_prov["agy-gemini"]["delegations"] == "1"
    assert by_prov["agy-gemini"]["unused_quota_tokens"] == "12000"
    assert by_prov["codex"]["unused_quota_tokens"] == "6000"
    assert by_prov["TOTAL"]["unused_quota_tokens"] == "18000"

    md_file = tmp_path / "report.md"
    res_md = _run_regista(["report", "--export", "md", "--days", "7", "--output", str(md_file)], env=env)
    assert res_md.returncode == 0, res_md.stderr + res_md.stdout
    md_text = md_file.read_text(encoding="utf-8")
    assert "| Provider |" in md_text
    assert "otherwise unused quotas" in md_text
    assert "18000" in md_text


def test_start_dry_run_high_and_missing_cli(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    empty_bin = tmp_path / "empty_bin"
    empty_bin.mkdir()
    cfg = build_test_config(tmp_path)
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = _base_env(fake_home, empty_bin, cfg_path)

    r_med = _run_regista(["start", "--dry-run"], env=env)
    assert r_med.returncode == 0
    assert "claude" in r_med.stdout and "--effort medium" in r_med.stdout

    r_hi = _run_regista(["avvia", "--high", "--dry-run"], env=env)
    assert r_hi.returncode == 0
    assert "--effort high" in r_hi.stdout

    r_miss = _run_regista(["start"], env=env)
    assert r_miss.returncode == 1
    assert "not found in PATH" in r_miss.stderr or "non trovata nel PATH" in r_miss.stderr
    assert "claude" in r_miss.stderr.lower()


def test_panel_demo_flag_forwarded_and_subcommands_registered(monkeypatch, tmp_path):
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    regista = importlib.import_module("regista")
    pannello_server = importlib.import_module("pannello_server")

    called = {}

    def fake_avvia(porta=8765, apri_browser=True, demo=False):
        called.update(porta=porta, apri_browser=apri_browser, demo=demo)

    monkeypatch.setattr(pannello_server, "avvia", fake_avvia)
    rc = regista.main(["panel", "--demo", "--no-browser", "--port", "9876"])
    assert rc == 0
    assert called == {"porta": 9876, "apri_browser": False, "demo": True}

    # Verify delegated subcommands respond to --help via regista.py
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_bin = _make_fake_bin(tmp_path / "bin", ())
    env = _base_env(fake_home, fake_bin)
    for sub in ("setup", "impostazione", "bench", "banco", "browser-login", "init", "doctor", "diagnosi"):
        r = _run_regista([sub, "--help"], env=env)
        assert r.returncode == 0, f"{sub} --help failed: {r.stderr}"


def test_no_forbidden_terms_in_new_modules():
    forbidden_ci = (
        "giu" + "seppe",
        "mel" + "accio",
        "fin" + "omnia",
        "qin" + "etic",
        "re" + "el",
        "tik" + "tok",
        "tom" + "my",
        "fran" + "kie",
        "Sincronizzazione" + "Conversazioni",
    )
    forbidden_cs = ("/Us" + "ers/",)
    files = (
        SCRIPTS_DIR / "init_wizard.py",
        SCRIPTS_DIR / "doctor.py",
        SCRIPTS_DIR / "regista.py",
        REPO_ROOT / "tests" / "test_init_doctor_explain.py",
    )
    for path in files:
        text = path.read_text(encoding="utf-8")
        low = text.lower()
        for term in forbidden_ci:
            assert term.lower() not in low, f"Forbidden term matched in {path.name}"
        for term in forbidden_cs:
            assert term not in text, f"Forbidden path matched in {path.name}"
