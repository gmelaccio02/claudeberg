"""Validation tests for provider templates (providers/*.json) and presets (presets/*.json)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PROVIDERS_DIR = ROOT / "providers"
PRESETS_DIR = ROOT / "presets"
CONFIG_EXAMPLE = ROOT / "config.example.json"

EXPECTED_PROVIDERS = {
    # Extracted from config.example.json
    "agy-gemini",
    "agy-claude",
    "claude-code",
    "claude-code-second-account",
    "codex",
    "local-llamacpp",
    # New CLI providers
    "copilot",
    "cursor-agent",
    "qwen-code",
    "amp",
    "opencode",
    "kimi",
    "gemini-cli",
    "aider",
    "cline",
    "kiro",
    "goose",
    # OpenAI-compatible providers
    "ollama",
    "lmstudio",
    "llamacpp-server",
    "vllm",
    "openrouter",
    "groq",
}

EXPECTED_PRESETS = {
    "claude-only",
    "claude-codex",
    "gemini-local",
    "local-only",
    "copilot-cursor-local",
    "everything",
}

# Contract-forbidden terms assembled from fragments so this test file itself stays clean.
FORBIDDEN_TERMS_CI = (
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
FORBIDDEN_TERMS_CS = ("/Us" + "ers/",)

VALID_WINDOWS = {"nativo", "wsl", "no"}
VALID_CLI_PARSERS = {"testo", "agy-stream", "claude-stream", "codex-json", "jsonl"}
VALID_HOSTS = {"claude-code", "agy", "codex"}
REQUIRED_LEVELS = ("basso", "medio", "alto", "massimo")


def _provider_files() -> list[Path]:
    return sorted(PROVIDERS_DIR.glob("*.json"))


def _preset_files() -> list[Path]:
    return sorted(PRESETS_DIR.glob("*.json"))


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    assert isinstance(data, dict), f"{path.name} must contain a JSON object"
    return data


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def test_expected_providers_and_readme_exist():
    found = {p.stem for p in _provider_files()}
    assert EXPECTED_PROVIDERS.issubset(found), f"Missing providers: {sorted(EXPECTED_PROVIDERS - found)}"

    readme = PROVIDERS_DIR / "README.md"
    assert readme.is_file(), "providers/README.md must exist"
    text = readme.read_text(encoding="utf-8")
    assert "regista bench" in text
    for pid in sorted(found):
        assert f"`{pid}`" in text, f"providers/README.md is missing entry for {pid}"


def test_expected_presets_exist():
    found = {p.stem for p in _preset_files()}
    assert EXPECTED_PRESETS.issubset(found), f"Missing presets: {sorted(EXPECTED_PRESETS - found)}"


@pytest.mark.parametrize("path", _provider_files(), ids=lambda p: p.stem)
def test_provider_template_schema(path: Path):
    tpl = _load_json(path)
    stem = path.stem

    # Identity matches filename.
    assert tpl.get("_id") == stem, f"{path.name}: _id must equal filename stem {stem!r}"
    config_id = tpl.get("_config_id", stem)
    assert isinstance(config_id, str) and config_id

    # Required contract §1 metadata fields.
    rileva = tpl.get("_rileva")
    assert isinstance(rileva, dict) and isinstance(rileva.get("comandi"), list)
    assert all(isinstance(c, str) and c for c in rileva["comandi"])

    assert isinstance(tpl.get("_descrizione"), str) and tpl["_descrizione"].strip()
    assert isinstance(tpl.get("_piano"), str) and tpl["_piano"].strip()
    assert tpl.get("_windows") in VALID_WINDOWS
    assert _is_number(tpl.get("_base_lambda")) and tpl["_base_lambda"] >= 0

    fonti = tpl.get("_fonti")
    assert isinstance(fonti, list) and fonti
    assert all(isinstance(u, str) and u.startswith("https://") for u in fonti)

    # Common provider fields.
    assert isinstance(tpl.get("etichetta"), str) and tpl["etichetta"].strip()
    assert isinstance(tpl.get("attivo"), bool)
    assert isinstance(tpl.get("nota"), str) and tpl["nota"].strip()

    modelli = tpl.get("modelli")
    assert isinstance(modelli, dict)
    for level in REQUIRED_LEVELS:
        assert level in modelli, f"{stem}: missing level {level!r} in modelli"
        entry = modelli[level]
        if isinstance(entry, dict):
            assert isinstance(entry.get("modello"), str) and entry["modello"].strip()
        else:
            assert isinstance(entry, str) and entry.strip()

    ammessi = tpl.get("livelli_ammessi")
    assert isinstance(ammessi, list) and ammessi and all(lv in REQUIRED_LEVELS for lv in ammessi)

    quota = tpl.get("quota")
    assert isinstance(quota, dict) and isinstance(quota.get("metodo"), str) and quota["metodo"].strip()

    for rx_field in ("pattern_quota", "pattern_login"):
        if rx_field in tpl and tpl[rx_field] is not None:
            re.compile(tpl[rx_field])

    # Transport-specific contract §1 vs §3 validation.
    tipo = tpl.get("tipo")
    assert tipo in {"cli", "openai"}

    if tipo == "cli":
        cmd = tpl.get("comando")
        assert isinstance(cmd, list) and cmd and all(isinstance(arg, str) for arg in cmd)
        assert "{prompt}" in cmd, f"{stem}: comando must contain '{{prompt}}' as an argument"
        assert isinstance(tpl.get("env"), dict)

        parser = tpl.get("parser")
        assert parser in VALID_CLI_PARSERS
        if parser == "jsonl":
            jcfg = tpl.get("jsonl")
            assert isinstance(jcfg, dict), f"{stem}: parser='jsonl' requires 'jsonl' config block"
            assert isinstance(jcfg.get("testo"), list) and jcfg["testo"]
            assert all(isinstance(p, str) and p for p in jcfg["testo"])
            assert isinstance(jcfg.get("json_unico"), bool)
            if "filtro_tipo" in jcfg and jcfg["filtro_tipo"] is not None:
                ft = jcfg["filtro_tipo"]
                assert isinstance(ft, dict) and isinstance(ft.get("campo"), str) and isinstance(ft.get("valori"), list)
            for opt_path in ("uso_input", "uso_output", "errore"):
                if opt_path in jcfg and jcfg[opt_path] is not None:
                    assert isinstance(jcfg[opt_path], str) and jcfg[opt_path]
    else:
        url = tpl.get("url")
        assert isinstance(url, str) and (url.startswith("http://") or url.startswith("https://"))
        assert tpl.get("parser") == "openai"
        assert tpl.get("strumenti") is False
        if "chiave_env" in tpl and tpl["chiave_env"] is not None:
            assert re.fullmatch(r"[A-Z][A-Z0-9_]*", tpl["chiave_env"])
        assert quota["metodo"] in {"locale", "budget"}
        if quota["metodo"] == "budget":
            assert _is_number(quota.get("budget_mensile")) and quota["budget_mensile"] > 0
            assert isinstance(quota.get("valuta"), str) and quota["valuta"].strip()
            prices = quota.get("prezzi_per_mtok")
            assert isinstance(prices, dict) and prices
            for model_name, rate in prices.items():
                assert isinstance(model_name, str) and model_name
                assert isinstance(rate, dict)
                assert _is_number(rate.get("input")) and rate["input"] >= 0
                assert _is_number(rate.get("output")) and rate["output"] >= 0

    # Routing metadata (_profili, _bracci, _capacita) consistency.
    profili = tpl.get("_profili")
    bracci = tpl.get("_bracci")
    capacita = tpl.get("_capacita")
    assert isinstance(profili, list) and profili
    assert isinstance(bracci, list) and bracci
    assert isinstance(capacita, dict) and capacita

    profile_ids = []
    for prof in profili:
        assert isinstance(prof, dict)
        pid = prof.get("id")
        assert isinstance(pid, str) and pid
        profile_ids.append(pid)
        assert prof.get("fornitore") in {stem, config_id}
        assert isinstance(prof.get("modello"), str) and prof["modello"].strip()
        assert _is_number(prof.get("costo")) and prof["costo"] >= 0
        assert isinstance(prof.get("effort"), dict) and prof["effort"]
        assert isinstance(prof.get("attivo"), bool)
        punteggi = prof.get("punteggi")
        assert isinstance(punteggi, dict) and punteggi
        for score in punteggi.values():
            assert _is_number(score) and 1 <= score <= 5

    bracci_ids = []
    for arm in bracci:
        assert isinstance(arm, dict)
        aid = arm.get("id")
        assert isinstance(aid, str) and aid in profile_ids
        bracci_ids.append(aid)
        effs = arm.get("effort")
        assert isinstance(effs, list) and effs and all(isinstance(e, str) and e for e in effs)
    assert set(bracci_ids) == set(profile_ids)

    assert set(capacita.keys()) == set(profile_ids)
    for pid, cap in capacita.items():
        assert isinstance(cap, dict)
        assert isinstance(cap.get("famiglia"), str) and cap["famiglia"]
        assert isinstance(cap.get("strumenti"), bool)
        assert isinstance(cap.get("visione"), bool)
        assert _is_number(cap.get("contesto_k")) and cap["contesto_k"] > 0
        assert _is_number(cap.get("peso")) and cap["peso"] >= 0
        assert _is_number(cap.get("velocita")) and cap["velocita"] > 0
        if tipo == "openai":
            assert cap["strumenti"] is False, f"{stem}/{pid}: OpenAI-compatible providers must have strumenti=false"


def test_extracted_providers_match_config_example():
    example = _load_json(CONFIG_EXAMPLE)
    mapping = {
        "agy-gemini": "agy-gemini",
        "agy-claude": "agy-claude",
        "claude-code": "claude-principale",
        "claude-code-second-account": "claude2",
        "codex": "codex",
        "local-llamacpp": "locale-qwen",
    }
    for tpl_id, cfg_id in mapping.items():
        tpl = _load_json(PROVIDERS_DIR / f"{tpl_id}.json")
        orig = example["fornitori"][cfg_id]
        assert tpl["_config_id"] == cfg_id
        for key in ("tipo", "comando", "env", "parser", "modelli", "livello_predefinito", "quota"):
            assert tpl[key] == orig[key], f"{tpl_id}.{key} diverged from config.example.json ({cfg_id})"
        assert tpl["_base_lambda"] == example["instradamento"]["quota"]["base_lambda"][cfg_id]

        expected_pids = {
            pid for pid, p in example["profili"]["modelli"].items() if p["fornitore"] == cfg_id
        }
        tpl_pids = {p["id"] for p in tpl["_profili"]}
        assert tpl_pids == expected_pids
        for pid in expected_pids:
            assert tpl["_capacita"][pid] == example["instradamento"]["capacita"][pid]


@pytest.mark.parametrize("path", _preset_files(), ids=lambda p: p.stem)
def test_preset_schema_and_references(path: Path):
    preset = _load_json(path)
    available_templates = {p.stem for p in _provider_files()}

    assert isinstance(preset.get("_descrizione"), str) and preset["_descrizione"].strip()
    assert isinstance(preset.get("note"), str) and preset["note"].strip()

    fornitori = preset.get("fornitori")
    catena = preset.get("catena")
    assert isinstance(fornitori, list) and fornitori
    assert isinstance(catena, list) and catena
    assert len(set(fornitori)) == len(fornitori), f"{path.name}: duplicate entries in fornitori"

    for tid in fornitori:
        assert tid in available_templates, f"{path.name}: references unknown template {tid!r}"
    assert set(catena).issubset(set(fornitori)), f"{path.name}: catena must be a subset of fornitori"

    regista = preset.get("regista")
    assert isinstance(regista, dict)
    assert regista.get("host") in VALID_HOSTS

    riserve = preset.get("riserve")
    assert isinstance(riserve, dict)
    pct = riserve.get("percento", {})
    assert isinstance(pct, dict)
    assert set(pct.keys()).issubset(set(fornitori)), f"{path.name}: riserve.percento must reference providers in fornitori"


def test_no_forbidden_terms_in_templates_and_presets():
    files_to_scan = list(_provider_files()) + [PROVIDERS_DIR / "README.md"] + list(_preset_files())
    for path in files_to_scan:
        content = path.read_text(encoding="utf-8")
        lower = content.lower()
        for term in FORBIDDEN_TERMS_CI:
            assert term.lower() not in lower, f"Forbidden term matched in {path.relative_to(ROOT)}"
        for term in FORBIDDEN_TERMS_CS:
            assert term not in content, f"Forbidden path matched in {path.relative_to(ROOT)}"
