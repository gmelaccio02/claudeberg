"""Shared pytest fixtures: isolated temp config, fake providers, no real CLIs or home access."""
import copy
import importlib
import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
SCRIPTS_DIR = REPO_ROOT / "scripts"
CONFIG_EXAMPLE = REPO_ROOT / "config.example.json"
FAKE_AGENT = Path(__file__).resolve().parent / "fake_agent.py"


def build_test_config(tmp_path, provider_envs=None, extra_providers=None):
    """Build a valid offline config derived from config.example.json using fake_agent.py."""
    with open(CONFIG_EXAMPLE, encoding="utf-8") as fh:
        cfg = json.load(fh)

    data_dir = tmp_path / "data"
    modelli_dir = data_dir / "modelli"
    modelli_dir.mkdir(parents=True, exist_ok=True)
    ping_sh = modelli_dir / "ping.sh"
    ping_sh.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(ping_sh, 0o700)

    cfg["esecuzione"]["cartella_dati"] = str(data_dir)
    cfg["esecuzione"]["attese_rete_secondi"] = [0]

    inv = cfg["instradamento"]["inventario"]
    inv["file"] = str(modelli_dir / "inventario.json")
    inv["ping_txt"] = str(modelli_dir / "ping.txt")
    inv["ping_sh"] = str(ping_sh)

    provider_envs = provider_envs or {}
    for name, prov in cfg["fornitori"].items():
        is_local = prov.get("quota", {}).get("metodo") == "locale"
        prov["comando"] = [
            sys.executable,
            str(FAKE_AGENT),
            "--model",
            "{modello}",
            "--effort",
            "{effort}",
            "{prompt}",
        ]
        prov["parser"] = "testo"
        prov["env"] = dict(provider_envs.get(name, {}))
        prov["quota"] = {"metodo": "locale" if is_local else "errore"}
        prov["pattern_quota"] = r"RESOURCE_EXHAUSTED|quota (exceeded|exhausted)|rate.?limit|limit reached"
        prov["pattern_login"] = r"unauthenticated|not logged in"
        prov.pop("subagenti", None)

    if extra_providers:
        for name, prov in extra_providers.items():
            cfg["fornitori"][name] = copy.deepcopy(prov)
            cfg["instradamento"]["quota"]["base_lambda"].setdefault(name, 1.0)
            cfg["instradamento"]["quota"]["quota_per_delega_percento"].setdefault(name, 2)

    if "locale" in cfg:
        cfg["locale"]["modello"] = str(tmp_path / "models" / "small.gguf")
        cfg["locale"]["modello_grande"] = str(tmp_path / "models" / "large.gguf")

    return cfg


def write_config(path, cfg):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


@pytest.fixture(autouse=True)
def _clean_regista_env(monkeypatch):
    """Isolate tests from ambient REGISTA_* environment variables."""
    for key in list(os.environ):
        if key.startswith("REGISTA_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Set isolated HOME and REGISTA_CONFIG before importing scripts/regista.py."""
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    # On Windows _piattaforma.home() reads USERPROFILE first: isolate it too.
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    cfg = build_test_config(tmp_path)
    config_path = write_config(tmp_path / "config.json", cfg)
    monkeypatch.setenv("REGISTA_CONFIG", str(config_path))

    scripts_str = str(SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)

    regista = importlib.import_module("regista")
    estensioni = importlib.import_module("estensioni")
    monkeypatch.setattr(regista, "CONFIG", str(config_path))

    return {
        "regista": regista,
        "estensioni": estensioni,
        "cfg": cfg,
        "config_path": config_path,
        "data_dir": tmp_path / "data",
        "fake_home": fake_home,
        "tmp_path": tmp_path,
    }
