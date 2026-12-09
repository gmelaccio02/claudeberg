#!/usr/bin/env python3
"""Cross-platform Claude Code status line for Steven Claudeberg (stdlib only).

Reads the official Claude Code status line JSON payload from stdin, writes
<data_dir>/quota-claude-<provider>.json in the exact schema consumed by
regista._leggi_claude_quota(), and prints a concise UTF-8 status line.
Supports --chain "<command>" to preserve and concatenate an existing status line.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import _i18n as I18N  # noqa: E402

t = I18N.t
_RE_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_DEFAULT_PROVIDER = "claude-principale"
_CHAIN_GUARD_ENV = "CLAUDEBERG_STATUSLINE_CHAINED"


def _configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _user_home() -> str:
    if os.name == "nt":
        return os.environ.get("USERPROFILE") or os.environ.get("HOME") or os.path.expanduser("~")
    return os.environ.get("HOME") or os.environ.get("USERPROFILE") or os.path.expanduser("~")


def _expand_path(path_str: str) -> str:
    if not path_str:
        return ""
    s = os.path.expandvars(path_str)
    if s == "~":
        return _user_home()
    if s.startswith("~/") or s.startswith("~\\"):
        return os.path.join(_user_home(), s[2:])
    return os.path.expanduser(s)


def _norm_path(path_str: str) -> str:
    if not path_str:
        return ""
    expanded = _expand_path(path_str)
    return os.path.normcase(os.path.normpath(os.path.abspath(expanded)))


def _safe_provider_name(name: str | None) -> str | None:
    if not isinstance(name, str):
        return None
    cleaned = name.strip()
    if not cleaned or cleaned in (".", "..") or ".." in cleaned or not _RE_SAFE_NAME.match(cleaned):
        return None
    return cleaned


def _load_config() -> dict:
    cfg_path = os.environ.get("REGISTA_CONFIG") or str(REPO_ROOT / "config.json")
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _resolve_data_dir(cfg: dict) -> str:
    esec = cfg.get("esecuzione") if isinstance(cfg, dict) else None
    raw_dir = esec.get("cartella_dati") if isinstance(esec, dict) else None
    if isinstance(raw_dir, str) and raw_dir.strip():
        return _expand_path(raw_dir.strip())
    return _expand_path("~/.local/share/regista")


def _is_claude_provider(name: str, prov: dict) -> bool:
    if not isinstance(prov, dict):
        return False
    if prov.get("parser") == "claude-stream":
        return True
    cmd = prov.get("comando")
    if isinstance(cmd, list) and cmd and isinstance(cmd[0], str):
        exe = os.path.basename(cmd[0]).lower()
        if exe in ("claude", "claude.exe", "claude.cmd", "claude.bat"):
            return True
    return name.startswith("claude")


def _resolve_provider(cfg: dict) -> str:
    env_override = _safe_provider_name(os.environ.get("REGISTA_FORNITORE_CLAUDE"))
    if env_override:
        return env_override

    fornitori = cfg.get("fornitori") if isinstance(cfg, dict) else None
    if not isinstance(fornitori, dict):
        fornitori = {}

    claude_providers: list[tuple[str, dict]] = []
    for name, prov in fornitori.items():
        safe = _safe_provider_name(name)
        if safe and _is_claude_provider(safe, prov):
            claude_providers.append((safe, prov))

    cfg_dir_env = _norm_path(os.environ.get("CLAUDE_CONFIG_DIR", ""))
    default_claude_dir = _norm_path("~/.claude")

    if cfg_dir_env:
        for name, prov in claude_providers:
            prov_env = prov.get("env") if isinstance(prov.get("env"), dict) else {}
            prov_dir = _norm_path(str(prov_env.get("CLAUDE_CONFIG_DIR", "")))
            if prov_dir and prov_dir == cfg_dir_env:
                return name
        if cfg_dir_env == default_claude_dir:
            for name, prov in claude_providers:
                prov_env = prov.get("env") if isinstance(prov.get("env"), dict) else {}
                if not prov_env.get("CLAUDE_CONFIG_DIR"):
                    return name
    else:
        for name, prov in claude_providers:
            prov_env = prov.get("env") if isinstance(prov.get("env"), dict) else {}
            prov_dir = _norm_path(str(prov_env.get("CLAUDE_CONFIG_DIR", "")))
            if not prov_dir or prov_dir == default_claude_dir:
                return name

    if _DEFAULT_PROVIDER in fornitori:
        return _DEFAULT_PROVIDER
    if claude_providers:
        return claude_providers[0][0]
    return _DEFAULT_PROVIDER


def _fmt_tokens(n: object) -> str:
    try:
        val = float(n)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        return "0"
    if val >= 1e6:
        return f"{val / 1e6:.1f}M"
    if val >= 1e3:
        return f"{val / 1e3:.0f}k"
    return str(int(val))


def _fmt_reset(ts: object) -> str:
    if ts is None or ts == "":
        return "?"
    target_ts: float | None = None
    try:
        target_ts = float(ts)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        if isinstance(ts, str):
            try:
                parsed = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                target_ts = parsed.timestamp()
            except ValueError:
                return "?"
    if target_ts is None:
        return "?"
    secs = max(0, int(target_ts - time.time()))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days:
        return f"{days}d{hours}h"
    if hours:
        return f"{hours}h{mins:02d}m"
    return f"{mins}m"


def _bar(pct: float, width: int = 5) -> str:
    filled = int(round(min(max(pct, 0.0), 100.0) / 100.0 * width))
    return "#" * filled + "-" * (width - filled) if os.name == "nt" else "█" * filled + "░" * (width - filled)


def _to_iso_utc(val: object) -> str | None:
    if val is None or val == "":
        return None
    try:
        return dt.datetime.fromtimestamp(float(val), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # type: ignore[arg-type]
    except (ValueError, TypeError, OSError, OverflowError):
        if isinstance(val, str):
            try:
                parsed = dt.datetime.fromisoformat(val.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt.timezone.utc)
                return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                return None
        return None


def _quota_entry(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    used = raw.get("used_percentage")
    if isinstance(used, bool):
        return None
    try:
        used_pct = round(float(used), 1) if used is not None else None
    except (ValueError, TypeError):
        used_pct = None
    if used_pct is None:
        return None
    return {
        "usato_percento": used_pct,
        "ripristino": _to_iso_utc(raw.get("resets_at")),
    }


def _save_quota(rate_limits: object, cfg: dict, min_interval: float = 60.0) -> str | None:
    try:
        if not isinstance(rate_limits, dict):
            return None
        five_h = _quota_entry(rate_limits.get("five_hour"))
        weekly = _quota_entry(rate_limits.get("seven_day"))
        if five_h is None and weekly is None:
            return None

        provider = _resolve_provider(cfg)
        data_dir = _resolve_data_dir(cfg)
        os.makedirs(data_dir, exist_ok=True)
        try:
            if os.name != "nt":
                os.chmod(data_dir, 0o700)
        except OSError:
            pass

        quota_path = os.path.join(data_dir, f"quota-claude-{provider}.json")
        existing: dict | None = None
        try:
            with open(quota_path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = None

        if existing is not None:
            if five_h is None and isinstance(existing.get("cinque_ore"), dict):
                five_h = existing["cinque_ore"]
            if weekly is None and isinstance(existing.get("settimana"), dict):
                weekly = existing["settimana"]
            try:
                age = time.time() - os.path.getmtime(quota_path)
            except OSError:
                age = min_interval + 1.0
            same_data = existing.get("cinque_ore") == five_h and existing.get("settimana") == weekly
            if min_interval > 0 and age < min_interval and same_data:
                return quota_path

        payload = {
            "cinque_ore": five_h,
            "settimana": weekly,
            "aggiornato": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fonte": "claude-statusline",
        }
        tmp_path = f"{quota_path}.{os.getpid()}.{time.time_ns()}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
            try:
                if os.name != "nt":
                    os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, quota_path)
            return quota_path
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return None
    except Exception:
        return None


def _run_chained(chain_cmd: str, raw_stdin: str) -> str:
    if not chain_cmd or os.environ.get(_CHAIN_GUARD_ENV) == "1":
        return ""
    env = dict(os.environ)
    env[_CHAIN_GUARD_ENV] = "1"
    try:
        proc = subprocess.run(
            chain_cmd,
            input=raw_stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=True,
            timeout=5,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    return " ".join(lines)


def format_status_line(data: dict) -> str:
    model = data.get("model") or {}
    if isinstance(model, dict):
        name = str(model.get("display_name") or model.get("id") or "Claude")
    else:
        name = str(model)

    parts: list[str] = []
    cw = data.get("context_window")
    if isinstance(cw, dict) and cw:
        try:
            pct = float(cw.get("used_percentage") or 0.0)
        except (ValueError, TypeError):
            pct = 0.0
        size = cw.get("context_window_size") or 0
        used = cw.get("total_input_tokens") or 0
        out = cw.get("total_output_tokens") or 0
        if size or used or out:
            parts.append(f"Ctx {pct:.1f}% [{_bar(pct)}] ({_fmt_tokens(used)}/{_fmt_tokens(size)} out {_fmt_tokens(out)})")
        else:
            parts.append(f"Ctx {pct:.1f}% [{_bar(pct)}]")

    rl = data.get("rate_limits")
    has_rl = False
    if isinstance(rl, dict):
        for key, label in (("five_hour", "5h"), ("seven_day", "Wk")):
            entry = rl.get(key)
            if isinstance(entry, dict) and entry.get("used_percentage") is not None:
                has_rl = True
                try:
                    pct = float(entry.get("used_percentage") or 0.0)
                except (ValueError, TypeError):
                    pct = 0.0
                reset_str = _fmt_reset(entry.get("resets_at"))
                suffix = f" ({reset_str})" if reset_str != "?" else ""
                parts.append(f"{label} {pct:.0f}% [{_bar(pct)}]{suffix}")

    if not has_rl:
        parts.append("5h/Wk n/a")

    sep = " | "
    return f"[{name}] " + sep.join(parts)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    I18N.carica_lingua_config()
    parser = argparse.ArgumentParser(
        prog="statusline",
        description=t("statusline.desc"),
    )
    parser.add_argument(
        "--chain",
        default=None,
        help=t("statusline.help_chain"),
    )
    parser.add_argument(
        "--min-interval",
        type=float,
        default=60.0,
        help=t("statusline.help_min_interval"),
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0

    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            data = {}
        cfg = _load_config()
        if data.get("rate_limits"):
            _save_quota(data["rate_limits"], cfg, min_interval=args.min_interval)
        line = format_status_line(data)
        if args.chain:
            chained = _run_chained(args.chain, raw)
            if chained:
                line = f"{chained} | {line}"
        sys.stdout.write(line + "\n")
        return 0
    except Exception:
        sys.stdout.write("[Claude] Ctx -- | 5h -- | Wk --\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
