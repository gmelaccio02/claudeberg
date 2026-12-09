#!/usr/bin/env python3
"""Zero-token environment and configuration diagnostics for Steven Claudeberg (stdlib only).

Command interface:
    regista doctor [--json] [--config FILE]

Runs local checks with OK / WARN / FAIL status and actionable hints without
invoking any paid AI CLI or consuming tokens. Exits with code 1 if at least one
check has status FAIL.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _i18n as I18N  # noqa: E402
import _piattaforma as PLAT  # noqa: E402
import openai_compat  # noqa: E402
import regista as R  # noqa: E402

t = I18N.t


def _check(name: str, status: str, detail: str, hint: str = "") -> dict:
    return {
        "name": name,
        "status": status,
        "detail": detail,
        "hint": hint,
    }


def _resolve_config_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(PLAT.espandi(explicit)).resolve()
    env_cfg = os.environ.get("REGISTA_CONFIG")
    if env_cfg:
        return Path(PLAT.espandi(env_cfg)).resolve()
    return Path(PLAT.espandi(R.CONFIG)).resolve()


def _is_loopback_url(url_str: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url_str).hostname or "").lower()
    except ValueError:
        return False
    return host in ("localhost", "127.0.0.1", "::1")


def _check_python(lang: str) -> dict:
    ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 10):
        return _check("python", "OK", f"Python {ver}")
    return _check("python", "FAIL", f"Python {ver} (< 3.10)", t("doctor.python_hint", _lang=lang))


def _check_platform(lang: str) -> dict:
    if PLAT.IS_WINDOWS or sys.platform == "win32":
        detail = f"Windows ({platform.release()})"
        return _check("platform", "WARN", detail, t("doctor.win_hint", _lang=lang))
    return _check("platform", "OK", f"{platform.system()} ({platform.machine()})")


def _check_config(cfg_path: Path, lang: str) -> tuple[dict, dict | None]:
    if not cfg_path.is_file():
        return _check(
            "config",
            "FAIL",
            t("doctor.cfg_missing", _lang=lang, path=cfg_path),
            t("doctor.cfg_missing_hint", _lang=lang),
        ), None
    try:
        with cfg_path.open(encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as exc:
        return _check(
            "config",
            "FAIL",
            t("doctor.cfg_json_err", _lang=lang, err=exc),
            t("doctor.cfg_json_hint", _lang=lang),
        ), None

    lang = I18N.lingua(cfg) if isinstance(cfg, dict) else lang
    I18N.imposta_lingua(cfg.get("lingua") if isinstance(cfg, dict) else None)
    errors = R.valida(cfg)
    if errors:
        preview = "; ".join(errors[:3])
        if len(errors) > 3:
            preview += f" (+{len(errors) - 3})"
        return _check("config", "FAIL", preview, t("doctor.cfg_val_hint", _lang=lang)), cfg

    return _check("config", "OK", str(cfg_path)), cfg


def _check_data_dir(cfg: dict, lang: str) -> dict:
    raw = (cfg.get("esecuzione") or {}).get("cartella_dati", "~/.local/share/regista")
    data_dir = PLAT.espandi(raw)
    try:
        PLAT.assicura_dir_privata(data_dir)
        with tempfile.NamedTemporaryFile(dir=data_dir, prefix=".doctor-", delete=True) as fh:
            fh.write(b"ok")
            fh.flush()
        return _check("data_dir", "OK", data_dir)
    except OSError as exc:
        return _check("data_dir", "FAIL", f"{data_dir}: {exc}", t("doctor.datadir_hint", _lang=lang))


def _check_provider_availability(nome: str, f: dict, lang: str, timeout: float = 2.0) -> dict:
    check_name = f"provider:{nome}"
    if f.get("tipo") == "openai":
        url_str = (f.get("url") or "").strip()
        if not (url_str.startswith("http://") or url_str.startswith("https://")):
            return _check(
                check_name,
                "FAIL",
                t("doctor.openai_url_invalid", _lang=lang, url=url_str or "<empty>"),
                t("doctor.openai_url_hint", _lang=lang),
            )

        key_var = f.get("chiave_env")
        if isinstance(key_var, str) and key_var.strip() and not os.environ.get(key_var.strip()):
            return _check(
                check_name,
                "WARN",
                t("doctor.openai_env_missing", _lang=lang, var=key_var.strip(), url=url_str),
                t("doctor.openai_env_hint", _lang=lang, var=key_var.strip(), name=nome),
            )

        esito, modelli, dett = openai_compat.sonda_modelli(f, timeout=timeout)
        if esito == "ok":
            return _check(check_name, "OK", t("doctor.openai_ok", _lang=lang, url=url_str, n=len(modelli)))
        if esito == "login":
            return _check(
                check_name,
                "WARN",
                f"{url_str}: {dett}",
                t("doctor.openai_login_hint", _lang=lang, var=key_var or "Authorization", name=nome),
            )
        if _is_loopback_url(url_str):
            return _check(
                check_name,
                "WARN",
                t("doctor.openai_local_unreach", _lang=lang, url=url_str, det=dett),
                t("doctor.openai_local_hint", _lang=lang, url=url_str),
            )
        return _check(
            check_name,
            "WARN",
            t("doctor.openai_remote_unreach", _lang=lang, url=url_str, det=dett),
            t("doctor.openai_remote_hint", _lang=lang, url=url_str, name=nome),
        )

    cmd = f.get("comando") or []
    exe = cmd[0] if cmd else ""
    found = PLAT.trova_comando(exe) if exe else None
    if found:
        return _check(check_name, "OK", f"CLI '{exe}' -> {found}")
    return _check(
        check_name,
        "FAIL",
        t("doctor.cli_missing", _lang=lang, exe=exe),
        t("doctor.cli_missing_hint", _lang=lang, exe=exe, name=nome),
    )


def _check_provider_quota(cfg: dict, nome: str, f: dict, stato_cache: dict, claude_provs: set[str], lang: str) -> dict:
    check_name = f"quota:{nome}"
    q_cfg = f.get("quota") or {}
    metodo = q_cfg.get("metodo") or "errore"

    if metodo == "locale":
        return _check(check_name, "OK", t("doctor.quota_local", _lang=lang))

    if metodo == "budget":
        try:
            bq = R.calcola_quota_budget(cfg, nome)
            detail = (
                f"budget {bq['rimanente_budget']:.2f}/{bq['budget_mensile']:.2f} {bq['valuta']} ({bq['rimanente']}%)"
            )
            if bq.get("avviso"):
                return _check(check_name, "WARN", detail, bq["avviso"])
            return _check(check_name, "OK", detail)
        except Exception as exc:  # noqa: BLE001
            return _check(
                check_name,
                "WARN",
                t("doctor.quota_budget_err", _lang=lang, err=exc),
                t("doctor.quota_budget_hint", _lang=lang, name=nome),
            )

    if nome in claude_provs:
        cq = R._leggi_claude_quota(cfg, nome, max_eta_secondi=1800)
        if cq is not None:
            return _check(
                check_name,
                "OK",
                t("doctor.quota_claude_ok", _lang=lang, rem=cq["rimanente"], upd=cq.get("aggiornato", "")),
            )
        cq_old = R._leggi_claude_quota(cfg, nome, max_eta_secondi=86400 * 365)
        if cq_old is not None:
            return _check(
                check_name,
                "WARN",
                t("doctor.quota_claude_stale", _lang=lang, upd=cq_old.get("aggiornato", "")),
                t("doctor.quota_claude_stale_hint", _lang=lang),
            )
        return _check(
            check_name,
            "WARN",
            t("doctor.quota_claude_missing", _lang=lang),
            t("doctor.quota_claude_missing_hint", _lang=lang),
        )

    if metodo == "agy-usage":
        cached = stato_cache.get(nome) if isinstance(stato_cache, dict) else None
        if isinstance(cached, dict) and cached.get("rimanente") is not None:
            return _check(
                check_name,
                "OK",
                t("doctor.quota_agy_ok", _lang=lang, rem=cached["rimanente"], upd=cached.get("aggiornato", "")),
            )
        return _check(
            check_name,
            "WARN",
            t("doctor.quota_agy_missing", _lang=lang),
            t("doctor.quota_agy_hint", _lang=lang),
        )

    if metodo == "codex-sessioni":
        rl = R._leggi_codex_quota()
        if isinstance(rl, dict) and rl.get("rimanente") is not None:
            return _check(check_name, "OK", t("doctor.quota_codex_ok", _lang=lang, rem=rl["rimanente"]))
        return _check(
            check_name,
            "WARN",
            t("doctor.quota_codex_missing", _lang=lang),
            t("doctor.quota_codex_hint", _lang=lang),
        )

    return _check(check_name, "OK", t("doctor.quota_error_tracked", _lang=lang))


def _check_claude_settings(lang: str) -> list[dict]:
    """Check statusLine and UserPromptSubmit hook in ~/.claude/settings.json."""
    settings_path = Path(PLAT.espandi("~/.claude/settings.json"))
    if not settings_path.is_file():
        hint = t("doctor.claude_setup_hint", _lang=lang)
        detail = t("doctor.claude_settings_missing", _lang=lang, path=settings_path)
        return [
            _check("claude:statusline", "WARN", detail, hint),
            _check("claude:hook", "WARN", detail, hint),
        ]

    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        hint = t("doctor.claude_settings_json_hint", _lang=lang, path=settings_path)
        detail = t("doctor.claude_settings_unread", _lang=lang, err=exc)
        return [
            _check("claude:statusline", "WARN", detail, hint),
            _check("claude:hook", "WARN", detail, hint),
        ]

    if not isinstance(settings, dict):
        settings = {}

    # 1) statusLine
    sl = settings.get("statusLine")
    sl_cmd = str(sl.get("command", "")).replace("\\", "/") if isinstance(sl, dict) else ""
    if "scripts/statusline.py" in sl_cmd or "statusline.py" in sl_cmd:
        c_sl = _check("claude:statusline", "OK", t("doctor.claude_sl_ok", _lang=lang))
    else:
        c_sl = _check(
            "claude:statusline",
            "WARN",
            t("doctor.claude_sl_missing", _lang=lang),
            t("doctor.claude_sl_hint", _lang=lang),
        )

    # 2) UserPromptSubmit hook
    hooks = settings.get("hooks") if isinstance(settings.get("hooks"), dict) else {}
    ups = hooks.get("UserPromptSubmit") if isinstance(hooks.get("UserPromptSubmit"), list) else []
    hook_found = False
    for entry in ups:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("hooks")
        candidates = inner if isinstance(inner, list) else [entry]
        for h in candidates:
            if isinstance(h, dict):
                cmd_s = str(h.get("command", "")).replace("\\", "/")
                if "hook_promemoria.py" in cmd_s or "regista-promemoria" in cmd_s:
                    hook_found = True
                    break
        if hook_found:
            break

    if hook_found:
        c_hook = _check("claude:hook", "OK", t("doctor.claude_hook_ok", _lang=lang))
    else:
        c_hook = _check(
            "claude:hook",
            "WARN",
            t("doctor.claude_hook_missing", _lang=lang),
            t("doctor.claude_hook_hint", _lang=lang),
        )

    return [c_sl, c_hook]


def _check_subagents(cfg: dict, lang: str) -> dict | None:
    expected: list[tuple[str, str]] = []
    for f in (cfg.get("fornitori") or {}).values():
        if not isinstance(f, dict) or not f.get("attivo", True):
            continue
        for sname, sinfo in (f.get("subagenti") or {}).items():
            if isinstance(sinfo, dict) and isinstance(sinfo.get("file"), str):
                expected.append((sname, PLAT.espandi(sinfo["file"])))
    if not expected:
        return None
    missing = [f"{name} ({path})" for name, path in expected if not os.path.isfile(path)]
    if not missing:
        return _check("subagents", "OK", t("doctor.subagents_ok", _lang=lang, n=len(expected)))
    return _check(
        "subagents",
        "WARN",
        t("doctor.subagents_missing", _lang=lang, items=", ".join(missing)),
        t("doctor.subagents_hint", _lang=lang),
    )


def _check_local_model(cfg: dict, lang: str, timeout: float = 1.0) -> list[dict]:
    loc = cfg.get("locale")
    if not isinstance(loc, dict):
        return []
    fornitori = cfg.get("fornitori") or {}
    has_managed_local = any(
        isinstance(f, dict)
        and f.get("attivo", True)
        and f.get("tipo", "cli") == "cli"
        and (f.get("quota") or {}).get("metodo") == "locale"
        for f in fornitori.values()
    )
    if not has_managed_local and not loc.get("modello"):
        return []

    checks: list[dict] = []
    mod_path = PLAT.espandi(loc.get("modello") or "")
    if mod_path and os.path.isfile(mod_path):
        checks.append(_check("local_model:file", "OK", mod_path))
    else:
        checks.append(_check(
            "local_model:file",
            "WARN",
            t("doctor.local_file_missing", _lang=lang, path=mod_path or "<unset>"),
            t("doctor.local_file_hint", _lang=lang),
        ))

    host = str(loc.get("host") or "127.0.0.1").strip() or "127.0.0.1"
    porta = int(loc.get("porta", 8788))
    health_url = f"http://{host}:{porta}/health"
    try:
        req = urllib.request.Request(health_url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", 200)
        if 200 <= status_code < 400:
            checks.append(_check("local_model:server", "OK", t("doctor.local_srv_ok", _lang=lang, url=health_url)))
        else:
            checks.append(_check(
                "local_model:server",
                "WARN",
                f"HTTP {status_code} at {health_url}",
                t("doctor.local_srv_logs_hint", _lang=lang),
            ))
    except (urllib.error.URLError, TimeoutError, OSError):
        checks.append(_check(
            "local_model:server",
            "WARN",
            t("doctor.local_srv_stopped", _lang=lang, url=health_url),
            t("doctor.local_srv_stopped_hint", _lang=lang),
        ))

    return checks


def run_diagnostics(config_path: Path | None = None, timeout: float = 2.0) -> dict:
    """Run all zero-token doctor checks and return a structured report dict."""
    cfg_path = config_path or _resolve_config_path()
    lang = I18N.lingua()
    checks: list[dict] = []

    checks.append(_check_python(lang))
    cfg_chk, cfg = _check_config(cfg_path, lang)
    if isinstance(cfg, dict):
        lang = I18N.lingua(cfg)
        checks[0] = _check_python(lang)
    checks.append(cfg_chk)

    if isinstance(cfg, dict) and cfg_chk["status"] == "OK":
        checks.append(_check_data_dir(cfg, lang))
        stato_cache = R._stato_quote(cfg) if isinstance(cfg.get("esecuzione"), dict) else {}
        claude_provs = set(R._fornitori_claude(cfg))

        for nome, f in (cfg.get("fornitori") or {}).items():
            if not isinstance(f, dict) or not f.get("attivo", True):
                continue
            checks.append(_check_provider_availability(nome, f, lang, timeout=timeout))
            checks.append(_check_provider_quota(cfg, nome, f, stato_cache, claude_provs, lang))

        if claude_provs:
            checks.extend(_check_claude_settings(lang))

        sub_chk = _check_subagents(cfg, lang)
        if sub_chk is not None:
            checks.append(sub_chk)

        checks.extend(_check_local_model(cfg, lang, timeout=min(timeout, 1.0)))

    checks.append(_check_platform(lang))

    summary = {
        "ok": sum(1 for c in checks if c["status"] == "OK"),
        "warn": sum(1 for c in checks if c["status"] == "WARN"),
        "fail": sum(1 for c in checks if c["status"] == "FAIL"),
    }
    return {
        "ok": summary["fail"] == 0,
        "lang": lang,
        "config": str(cfg_path),
        "summary": summary,
        "checks": checks,
    }


def format_report(report: dict) -> str:
    lang = report.get("lang") or I18N.lingua()
    lines = []
    for c in report["checks"]:
        tag = f"[{c['status']}]"
        lines.append(f"{tag:<6} {c['name']:<24} {c['detail']}")
        if c["status"] != "OK" and c.get("hint"):
            prefix = t("doctor.hint_prefix", _lang=lang)
            lines.append(f"       {prefix}: {c['hint']}")
    s = report["summary"]
    lines.append(t("doctor.summary", _lang=lang, ok=s["ok"], warn=s["warn"], fail=s["fail"]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    PLAT.console_utf8()
    I18N.carica_lingua_config()
    parser = argparse.ArgumentParser(
        prog="regista doctor",
        description=t("doctor.desc"),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help=t("doctor.help_json"),
    )
    parser.add_argument(
        "--config",
        help=t("doctor.help_config"),
    )
    args = parser.parse_args(argv)

    cfg_path = _resolve_config_path(args.config)
    report = run_diagnostics(config_path=cfg_path)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
