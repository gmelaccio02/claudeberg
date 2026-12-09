#!/usr/bin/env python3
"""Interactive and non-interactive configuration wizard for Steven Claudeberg (stdlib only).

Command interface:
    regista init [--preset NAME] [--yes] [--output FILE] [--lang en|it]

Detects installed worker CLIs and API keys from providers/*.json, reads system RAM
for local model sizing, composes a valid config.json from config.example.json plus
only the chosen provider templates (or a preset from presets/*.json), backs up any
existing config, validates with regista.valida(), and prints next steps.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import sys
import uuid

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
PROVIDERS_DIR = REPO_ROOT / "providers"
PRESETS_DIR = REPO_ROOT / "presets"
CONFIG_EXAMPLE = REPO_ROOT / "config.example.json"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _i18n as I18N  # noqa: E402
import _piattaforma as PLAT  # noqa: E402
import regista as R  # noqa: E402

t = I18N.t


def load_templates(providers_dir: Path = PROVIDERS_DIR) -> dict[str, dict]:
    """Load all provider templates from providers/*.json keyed by template stem (_id)."""
    templates: dict[str, dict] = {}
    if not providers_dir.is_dir():
        return templates
    for path in sorted(providers_dir.glob("*.json")):
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            tid = data.get("_id") or path.stem
            templates[tid] = data
    return templates


def load_presets(presets_dir: Path = PRESETS_DIR) -> dict[str, dict]:
    """Load all presets from presets/*.json keyed by preset stem."""
    presets: dict[str, dict] = {}
    if not presets_dir.is_dir():
        return presets
    for path in sorted(presets_dir.glob("*.json")):
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            presets[path.stem] = data
    return presets


def detect_provider(tpl: dict) -> tuple[bool, str]:
    """Check whether a provider template is installed/configured on the host."""
    rileva = tpl.get("_rileva") or {}
    comandi = rileva.get("comandi") or []
    env_vars = rileva.get("env") or []
    env_dir = rileva.get("env_dir")

    if comandi:
        found_cmds = [cmd for cmd in comandi if PLAT.trova_comando(cmd)]
        if not found_cmds:
            return False, ""
        if env_dir and not os.path.isdir(PLAT.espandi(env_dir)):
            return False, ""
        reason = "CLI: " + ", ".join(found_cmds)
        if env_dir:
            reason += " + " + env_dir
        return True, reason

    if env_vars:
        found_envs = [var for var in env_vars if os.environ.get(var)]
        if not found_envs:
            return False, ""
        return True, "env: " + ", ".join(found_envs)

    return False, ""


def detect_installed_providers(templates: dict[str, dict]) -> list[tuple[str, dict, str]]:
    """Return [(template_id, template_dict, reason), ...] for all detected templates."""
    detected: list[tuple[str, dict, str]] = []
    for tid in sorted(templates):
        tpl = templates[tid]
        ok, reason = detect_provider(tpl)
        if ok:
            detected.append((tid, tpl, reason))
    return detected


def _read_ram_recommendation(ram_override: float | None = None) -> tuple[float | None, dict]:
    """Read host RAM (GiB) and local model sizing recommendation using qwen_locale helpers."""
    try:
        import qwen_locale  # noqa: E402

        ram_gb = ram_override if ram_override is not None else qwen_locale.ram_totale_gb()
        rec = qwen_locale.raccomanda_modello(ram_gb=ram_gb)
        return ram_gb, rec
    except Exception:  # noqa: BLE001
        ram_gb = ram_override
        size = "1-4B Q4" if (ram_gb is None or ram_gb < 12.0) else "4-9B Q4"
        return ram_gb, {
            "ram_totale_gb": round(ram_gb, 1) if ram_gb is not None else None,
            "taglia": size,
            "strategia": "conservative default",
        }


def _strip_meta(tpl: dict) -> dict:
    """Return a deep copy of a provider template without underscore-prefixed metadata keys."""
    return {k: copy.deepcopy(v) for k, v in tpl.items() if not str(k).startswith("_")}


def _default_host(chosen_cfg_ids: list[str]) -> str:
    if "claude-principale" in chosen_cfg_ids or "claude2" in chosen_cfg_ids:
        return "claude-code"
    if "agy-gemini" in chosen_cfg_ids or "agy-claude" in chosen_cfg_ids:
        return "agy"
    if "codex" in chosen_cfg_ids:
        return "codex"
    return "claude-code"


def _select_verifiers(
    base_order: list,
    profili_modelli: dict[str, dict],
    bracci: dict[str, list[str]],
    capacita: dict[str, dict],
) -> list[list[str]]:
    """Keep valid base verifier entries; if none remain, pick up to 3 cheapest/fastest arms."""
    kept: list[list[str]] = []
    for item in base_order or []:
        if isinstance(item, list) and len(item) == 2 and item[0] in profili_modelli and isinstance(item[1], str):
            kept.append([item[0], item[1]])
    if kept:
        return kept

    ranked = []
    for pid, prof in profili_modelli.items():
        effs = bracci.get(pid) or list((prof.get("effort") or {}).values()) or ["low"]
        cap = capacita.get(pid) or {}
        cost = prof.get("costo", 3)
        speed = cap.get("velocita", 60)
        ranked.append((cost, -speed, pid, effs[0]))
    ranked.sort()
    return [[pid, eff] for _, _, pid, eff in ranked[:3]]


def build_config(
    chosen_ids: list[str],
    templates: dict[str, dict],
    *,
    preset: dict | None = None,
    lang: str = "en",
    ram_gb: float | None = None,
    example_path: Path = CONFIG_EXAMPLE,
) -> dict:
    """Compose a complete config dict from config.example.json and ONLY the chosen provider templates."""
    with example_path.open(encoding="utf-8") as fh:
        base = json.load(fh)

    cfg = copy.deepcopy(base)
    cfg.pop("_leggimi", None)
    cfg["lingua"] = lang if lang in ("en", "it") else "en"
    cfg["lingua_operai"] = cfg["lingua"]

    # Preserve reference lookup maps from base before replacing sections.
    base_q_per_del = copy.deepcopy((base.get("instradamento") or {}).get("quota", {}).get("quota_per_delega_percento") or {})
    base_tok_init = copy.deepcopy((base.get("instradamento") or {}).get("costo", {}).get("token_iniziali_k") or {})
    base_cap_nota = ((base.get("instradamento") or {}).get("capacita") or {}).get("nota")
    base_ver_order = ((base.get("instradamento") or {}).get("verificatore") or {}).get("ordine") or []

    fornitori: dict[str, dict] = {}
    profili_modelli: dict[str, dict] = {}
    bracci: dict[str, list[str]] = {}
    capacita: dict[str, dict] = {}
    if isinstance(base_cap_nota, str):
        capacita["nota"] = base_cap_nota
    base_lambda: dict[str, float | int] = {}
    quota_per_delega: dict[str, float | int] = {}

    tpl_to_cfg: dict[str, str] = {}
    ordered_cfg_ids: list[str] = []

    for tid in chosen_ids:
        tpl = templates[tid]
        cfg_id = tpl.get("_config_id") or tpl.get("_id") or tid
        tpl_to_cfg[tid] = cfg_id
        if cfg_id in fornitori:
            continue
        ordered_cfg_ids.append(cfg_id)

        prov_clean = _strip_meta(tpl)
        fornitori[cfg_id] = prov_clean

        bl_val = tpl.get("_base_lambda", 1)
        base_lambda[cfg_id] = bl_val
        is_local = (prov_clean.get("quota") or {}).get("metodo") == "locale"
        if cfg_id in base_q_per_del:
            quota_per_delega[cfg_id] = base_q_per_del[cfg_id]
        else:
            quota_per_delega[cfg_id] = 0 if is_local else 2

        for prof_item in tpl.get("_profili") or []:
            prof_copy = copy.deepcopy(prof_item)
            pid = prof_copy.pop("id", None)
            if not pid:
                continue
            prof_copy["fornitore"] = cfg_id
            profili_modelli[pid] = prof_copy

        for arm_item in tpl.get("_bracci") or []:
            aid = arm_item.get("id")
            effs = arm_item.get("effort")
            if aid and isinstance(effs, list) and effs:
                bracci[aid] = list(effs)

        for pid, cap_item in (tpl.get("_capacita") or {}).items():
            if pid in profili_modelli and isinstance(cap_item, dict):
                capacita[pid] = copy.deepcopy(cap_item)

    # Fallback chain
    if preset and isinstance(preset.get("catena"), list):
        catena = [tpl_to_cfg[t] for t in preset["catena"] if t in tpl_to_cfg]
        if not catena:
            catena = list(ordered_cfg_ids)
    else:
        catena = sorted(ordered_cfg_ids, key=lambda cid: (base_lambda.get(cid, 1), cid))

    # Specialized chains (serie, verifica, sintesi): local providers first, then catena
    local_first = [cid for cid in ordered_cfg_ids if (fornitori[cid].get("quota") or {}).get("metodo") == "locale"]
    rest_chain = [cid for cid in catena if cid not in local_first]
    local_pref_chain = local_first + rest_chain

    cfg["fornitori"] = fornitori
    cfg["catena"] = catena
    cfg["catene"] = {
        "nota": "Task-specific fallback chains (regista run --tipo X). 'predefinita' matches 'catena'.",
        "serie": list(local_pref_chain),
        "verifica": list(local_pref_chain),
        "sintesi": list(local_pref_chain),
    }

    # Director host & launch hints
    host = (preset.get("regista") or {}).get("host") if preset else None
    if not host:
        host = _default_host(ordered_cfg_ids)
    cfg.setdefault("regista", {})["host"] = host
    cfg["regista"]["avvio"] = {
        "medio": "regista start",
        "alto": "regista start --high",
    }

    # Filter registi.<host>.fornitori_propri to active providers
    for reg_cfg in (cfg.get("registi") or {}).values():
        if isinstance(reg_cfg, dict) and isinstance(reg_cfg.get("fornitori_propri"), list):
            reg_cfg["fornitori_propri"] = [n for n in reg_cfg["fornitori_propri"] if n in fornitori]

    # Profiles section
    prof_sec = cfg.setdefault("profili", {})
    prof_sec["modelli"] = profili_modelli
    old_ris = prof_sec.get("riserva_regista")
    has_claude = any(f.get("parser") == "claude-stream" for f in fornitori.values())
    if not (isinstance(old_ris, dict) and old_ris.get("fornitore") in fornitori and has_claude):
        prof_sec["riserva_regista"] = None

    # Routing section
    instr = cfg.setdefault("instradamento", {})
    instr["bracci"] = bracci
    instr["capacita"] = capacita
    instr.setdefault("quota", {})["base_lambda"] = base_lambda
    instr["quota"]["quota_per_delega_percento"] = quota_per_delega

    # Filter token_iniziali_k to existing profile arms
    instr.setdefault("costo", {})["token_iniziali_k"] = {
        k: v for k, v in base_tok_init.items() if k.split(":", 1)[0] in profili_modelli
    }

    # Director quota reserve (P12)
    ris_out: dict[str, float | int] = {}
    ris_window = "weekly"
    if preset and isinstance(preset.get("riserve"), dict):
        ris_window = preset["riserve"].get("finestra") or "weekly"
        for tid, pct in (preset["riserve"].get("percento") or {}).items():
            cid = tpl_to_cfg.get(tid, tid)
            if cid in fornitori:
                ris_out[cid] = pct
    else:
        for cid in ("claude-principale", "claude2"):
            if cid in fornitori:
                ris_out[cid] = 25
    instr.setdefault("riserva_regista", {})["finestra"] = ris_window
    instr["riserva_regista"]["percento"] = ris_out

    # Verifier order (must only reference existing profiles)
    instr.setdefault("verificatore", {})["ordine"] = _select_verifiers(
        base_ver_order, profili_modelli, bracci, capacita
    )

    # Adjust local model config according to system RAM
    if "locale" in cfg and isinstance(cfg["locale"], dict) and ram_gb is not None:
        if ram_gb < 12.0:
            cfg["locale"]["modello_grande"] = ""

    return cfg


def _parse_selection(raw: str, detected: list[tuple[str, dict, str]], templates: dict[str, dict]) -> list[str]:
    """Parse user selection (comma-separated 1-based indices or template IDs)."""
    s = raw.strip()
    if not s:
        return [tid for tid, _, _ in detected]
    chosen: list[str] = []
    for part in s.split(","):
        tok = part.strip()
        if not tok:
            continue
        if tok.isdigit():
            idx = int(tok) - 1
            if 0 <= idx < len(detected):
                tid = detected[idx][0]
                if tid not in chosen:
                    chosen.append(tid)
        elif tok in templates and tok not in chosen:
            chosen.append(tok)
    return chosen


def _backup_existing(path: Path) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    cand = path.with_name(f"{path.name}.bak-{stamp}")
    if cand.exists():
        cand = path.with_name(f"{path.name}.bak-{stamp}-{uuid.uuid4().hex[:4]}")
    shutil.copy2(path, cand)
    PLAT.chmod_privato(str(cand), is_dir=False, mode=0o600)
    return cand


def _resolve_output_path(explicit: str | None) -> Path:
    if explicit:
        return Path(PLAT.espandi(explicit)).resolve()
    env_cfg = os.environ.get("REGISTA_CONFIG")
    if env_cfg:
        return Path(PLAT.espandi(env_cfg)).resolve()
    return Path(PLAT.espandi(R.CONFIG)).resolve()


def main(argv: list[str] | None = None) -> int:
    PLAT.console_utf8()
    I18N.carica_lingua_config()
    parser = argparse.ArgumentParser(
        prog="regista init",
        description=t("init.desc"),
    )
    parser.add_argument(
        "--preset",
        help=t("init.help_preset"),
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help=t("init.help_yes"),
    )
    parser.add_argument(
        "--output",
        "-o",
        help=t("init.help_output"),
    )
    parser.add_argument(
        "--lang",
        "--lingua",
        dest="lang",
        choices=("en", "it"),
        default=None,
        help=t("init.help_lang"),
    )
    args = parser.parse_args(argv)

    cfg_lang = args.lang or "en"
    ui_lang = args.lang or I18N.lingua()
    templates = load_templates()
    presets = load_presets()

    print(t("init.title", _lang=ui_lang))

    preset_obj: dict | None = None
    chosen_ids: list[str] = []

    if args.preset:
        if args.preset not in presets:
            avail = ", ".join(sorted(presets))
            print(t("init.preset_missing", _lang=ui_lang, name=args.preset, avail=avail), file=sys.stderr)
            return 2
        preset_obj = presets[args.preset]
        chosen_ids = [tid for tid in (preset_obj.get("fornitori") or []) if tid in templates]
        print(t("init.preset_used", _lang=ui_lang, name=args.preset, desc=preset_obj.get("_descrizione", "")))
    else:
        detected = detect_installed_providers(templates)
        if detected:
            print(t("init.detected_hdr", _lang=ui_lang))
            for idx, (tid, tpl, reason) in enumerate(detected, 1):
                piano = tpl.get("_piano") or tpl.get("_descrizione") or ""
                print(f"  [{idx}] {tid:<26} ({reason}) - {piano}")
            if args.yes:
                chosen_ids = [tid for tid, _, _ in detected]
            else:
                try:
                    raw = input(t("init.prompt_select", _lang=ui_lang))
                except EOFError:
                    raw = ""
                chosen_ids = _parse_selection(raw, detected, templates)
                if not chosen_ids:
                    print(t("init.invalid_sel", _lang=ui_lang))
                    chosen_ids = [tid for tid, _, _ in detected]
        else:
            print(t("init.none_detected", _lang=ui_lang))
            if args.yes:
                print(t("init.fallback_local", _lang=ui_lang))
                preset_obj = presets.get("local-only")
                chosen_ids = list((preset_obj or {}).get("fornitori") or ["ollama"])
            else:
                try:
                    raw = input(t("init.prompt_manual", _lang=ui_lang)).strip()
                except EOFError:
                    raw = ""
                if raw:
                    chosen_ids = [tid.strip() for tid in raw.split(",") if tid.strip() in templates]
                if not chosen_ids:
                    print(t("init.fallback_local", _lang=ui_lang))
                    preset_obj = presets.get("local-only")
                    chosen_ids = list((preset_obj or {}).get("fornitori") or ["ollama"])

    # Read system RAM for local model sizing
    ram_gb, rec = _read_ram_recommendation()
    if ram_gb is not None:
        print(
            t(
                "init.ram_detected",
                _lang=ui_lang,
                ram=f"{ram_gb:.1f} GB",
                size=rec.get("taglia", "1-4B Q4"),
                strategy=rec.get("strategia", ""),
            )
        )
    else:
        print(t("init.ram_unknown", _lang=ui_lang, size=rec.get("taglia", "1-4B Q4")))

    if not args.yes and not args.preset:
        default_ram = f"{ram_gb:.0f}" if ram_gb is not None else "16"
        try:
            ram_in = input(t("init.prompt_ram", _lang=ui_lang, default=default_ram)).strip()
        except EOFError:
            ram_in = ""
        if ram_in:
            try:
                parsed_ram = float(ram_in)
                if parsed_ram > 0:
                    ram_gb, _ = _read_ram_recommendation(ram_override=parsed_ram)
            except ValueError:
                pass

    cfg = build_config(
        chosen_ids,
        templates,
        preset=preset_obj,
        lang=cfg_lang,
        ram_gb=ram_gb,
    )

    errors = R.valida(cfg)
    if errors:
        print(t("init.validation_err", _lang=ui_lang), file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    output_path = _resolve_output_path(args.output)
    if output_path.exists():
        bak = _backup_existing(output_path)
        print(t("init.backup_saved", _lang=ui_lang, path=str(bak)))

    serialized = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    PLAT.scrivi_atomico(str(output_path), serialized, mode=0o600)

    print(t("init.written", _lang=ui_lang, path=str(output_path)))
    print(t("init.providers_summary", _lang=ui_lang, n=len(cfg["fornitori"]), items=", ".join(cfg["fornitori"].keys())))
    print(t("init.chain_summary", _lang=ui_lang, chain=" -> ".join(cfg["catena"])))
    print()
    print(t("init.next_steps_hdr", _lang=ui_lang))
    print(t("init.step_doctor", _lang=ui_lang))
    print(t("init.step_demo", _lang=ui_lang))
    print(t("init.step_setup", _lang=ui_lang))
    print(t("init.step_bench", _lang=ui_lang))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
