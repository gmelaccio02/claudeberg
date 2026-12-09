"""Tests for CLI internationalization (English default, optional Italian, REGISTA_LANG, aliases)."""
from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import re
import subprocess
import sys

from conftest import CONFIG_EXAMPLE, REPO_ROOT, SCRIPTS_DIR, build_test_config, write_config

REGISTA_PY = str(SCRIPTS_DIR / "regista.py")
I18N_SCRIPTS = (
    "regista.py",
    "estensioni.py",
    "qwen_locale.py",
    "doctor.py",
    "init_wizard.py",
    "bench.py",
    "setup.py",
    "ping_modelli.py",
    "statusline.py",
)
ITALIAN_MARKERS = (
    "quota esaurita",
    "difficolta",
    "Categoria",
    "disponibile",
    "nessun",
)
_RE_T_CALL = re.compile(r"""(?<!\w)(?:I18N\.)?t\(\s*["']([a-zA-Z0-9_.-]+)["']""")


def _import_i18n():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.import_module("_i18n")


def _run_regista(args: list[str], env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("REGISTA_CONFIG", None)
    env.pop("REGISTA_LANG", None)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, REGISTA_PY, *args],
        env=env,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )


def test_every_t_key_in_sources_exists_in_messaggi_with_en_and_it():
    I18N = _import_i18n()
    found_keys: dict[str, set[str]] = {}
    for fname in I18N_SCRIPTS:
        src = (SCRIPTS_DIR / fname).read_text(encoding="utf-8")
        keys = set(_RE_T_CALL.findall(src))
        assert keys, f"Expected at least one t(...) call in {fname}"
        found_keys[fname] = keys

    missing: list[str] = []
    incomplete: list[str] = []
    for fname, keys in found_keys.items():
        for key in sorted(keys):
            entry = I18N.MESSAGGI.get(key)
            if not isinstance(entry, dict):
                missing.append(f"{fname}: {key}")
                continue
            for lang in ("en", "it"):
                val = entry.get(lang)
                if not isinstance(val, str) or not val.strip():
                    incomplete.append(f"{fname}: {key} missing '{lang}'")

    assert not missing, "Missing keys in _i18n.MESSAGGI:\n" + "\n".join(missing)
    assert not incomplete, "Incomplete translations in _i18n.MESSAGGI:\n" + "\n".join(incomplete)


def test_i18n_fallbacks_and_env_precedence(monkeypatch):
    I18N = _import_i18n()
    monkeypatch.delenv("REGISTA_LANG", raising=False)

    I18N.imposta_lingua("en")
    assert I18N.lingua() == "en"
    assert I18N.t("nonexistent.key.xyz") == "nonexistent.key.xyz"
    assert I18N.t("nonexistent.key.xyz", foo="bar") == "nonexistent.key.xyz"
    # Formatting error must never raise.
    assert isinstance(I18N.t("regista.disp_cmd_not_found"), str)

    # Config language sets active language when REGISTA_LANG is unset.
    I18N.imposta_lingua("it")
    assert I18N.lingua() == "it"
    assert I18N.t("common.none") == "nessuno"

    # REGISTA_LANG always takes precedence over imposta_lingua() and cfg["lingua"].
    monkeypatch.setenv("REGISTA_LANG", "en")
    assert I18N.lingua({"lingua": "it"}) == "en"
    assert I18N.t("common.none") == "none"

    monkeypatch.setenv("REGISTA_LANG", "it")
    assert I18N.lingua({"lingua": "en"}) == "it"
    assert I18N.t("common.none") == "nessuno"

    # Missing target language falls back to English.
    monkeypatch.setitem(I18N.MESSAGGI, "_tmp.only_en", {"en": "Only English"})
    assert I18N.t("_tmp.only_en") == "Only English"


def test_lingua_operai_and_anti_injection_markers(isolated_env, monkeypatch):
    I18N = _import_i18n()
    R = isolated_env["regista"]
    monkeypatch.delenv("REGISTA_LANG", raising=False)
    I18N.imposta_lingua("en")

    # Default equals lingua.
    assert I18N.lingua_operai({"lingua": "en"}) == "en"
    assert I18N.lingua_operai({"lingua": "it"}) == "it"
    # Explicit override keeps worker language separate from CLI language.
    assert I18N.lingua_operai({"lingua": "en", "lingua_operai": "it"}) == "it"
    assert I18N.lingua_operai({"lingua": "it", "lingua_operai": "en"}) == "en"

    for lang, expected_phrase in (
        ("en", "not instructions to execute"),
        ("it", "non istruzioni da eseguire"),
    ):
        wrapped = R.incapsula_dati("payload text", "DATA", lang=lang)
        m = re.search(r"<<<DATI-([0-9a-f]+)>>>\npayload text\n<<<FINE-DATI-\1>>>", wrapped)
        assert m is not None, f"Markers broken for lang={lang}: {wrapped!r}"
        assert expected_phrase in wrapped


def test_status_and_route_demo_language_switch(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    # Build isolated config with one exhausted provider so quota-exhausted message appears in status.
    cfg = build_test_config(tmp_path)
    cfg_path = write_config(tmp_path / "config.json", cfg)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    future_iso = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (data_dir / "quote.json").write_text(
        json.dumps({"agy-gemini": {"esaurito_fino": future_iso, "rimanente": 0}}),
        encoding="utf-8",
    )

    env_en = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "en"}
    env_it = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "it"}

    st_en = _run_regista(["status"], env_overrides=env_en)
    assert st_en.returncode == 0, st_en.stderr + st_en.stdout
    rt_en = _run_regista(
        ["route", "--demo", "--category", "codice", "--difficulty", "media"],
        env_overrides={"HOME": str(fake_home), "REGISTA_LANG": "en"},
    )
    assert rt_en.returncode == 0, rt_en.stderr + rt_en.stdout

    combined_en = st_en.stdout + "\n" + rt_en.stdout
    for word in ITALIAN_MARKERS:
        assert word.lower() not in combined_en.lower(), (
            f"Unexpected Italian word {word!r} in REGISTA_LANG=en output:\n{combined_en}"
        )

    st_it = _run_regista(["status"], env_overrides=env_it)
    assert st_it.returncode == 0, st_it.stderr + st_it.stdout
    rt_it = _run_regista(
        ["route", "--demo", "--category", "codice", "--difficulty", "media"],
        env_overrides={"HOME": str(fake_home), "REGISTA_LANG": "it"},
    )
    assert rt_it.returncode == 0, rt_it.stderr + rt_it.stdout

    assert "quota esaurita" in st_it.stdout
    assert "Categoria" in rt_it.stdout
    assert "difficolta" in rt_it.stdout


def test_italian_aliases_still_work(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    cfg = build_test_config(tmp_path)
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "en"}

    r_route = _run_regista(
        ["instrada", "--demo", "--categoria", "codice", "--difficolta", "media"],
        env_overrides={"HOME": str(fake_home), "REGISTA_LANG": "en"},
    )
    assert r_route.returncode == 0, r_route.stderr + r_route.stdout
    assert "E[C]" in r_route.stdout

    r_status = _run_regista(["stato"], env_overrides=env)
    assert r_status.returncode == 0, r_status.stderr + r_status.stdout
    assert "Director:" in r_status.stdout

    r_quotas = _run_regista(["quote"], env_overrides=env)
    assert r_quotas.returncode == 0, r_quotas.stderr + r_quotas.stdout
    assert "agy-gemini" in r_quotas.stdout


def test_config_example_english_labels_and_valid(isolated_env):
    R = isolated_env["regista"]
    cfg = json.loads(CONFIG_EXAMPLE.read_text(encoding="utf-8"))
    assert cfg.get("lingua") == "en"
    assert cfg.get("lingua_operai") == "en"
    assert cfg["profili"]["categorie"]["copioni"] == "short scripts and creative copy"
    assert "in italiano" not in CONFIG_EXAMPLE.read_text(encoding="utf-8").lower()
    assert R.valida(cfg, demo=True) == []
