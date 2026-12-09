#!/usr/bin/env python3
"""Cross-platform host setup and uninstaller for Steven Claudeberg (stdlib only).

Command interface:
    regista setup [--hosts claude,agy,codex] [--claude-dir DIR] [--yes] [--dry-run] [--uninstall]

Configures Claude Code, Antigravity (agy), and Codex CLI non-destructively,
with idempotent runs, timestamped backups of settings.json, statusLine chaining,
and clean marker-based uninstall.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import _i18n as I18N  # noqa: E402

t = I18N.t
VALID_HOSTS = ("claude", "agy", "codex")
MARKER_BEGIN = "<!-- BEGIN claudeberg -->"
MARKER_END = "<!-- END claudeberg -->"
MANAGED_MARKER_FILE = ".claudeberg-managed"
_COPY_IGNORE_NAMES = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", "config.json"}
_COPY_IGNORE_SUFFIXES = (".pyc", ".pyo")


def _user_home() -> Path:
    if os.name == "nt":
        raw = os.environ.get("USERPROFILE") or os.environ.get("HOME") or os.path.expanduser("~")
    else:
        raw = os.environ.get("HOME") or os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return Path(raw)


def _expand_path(path_str: str) -> Path:
    s = os.path.expandvars(path_str)
    if s == "~":
        return _user_home()
    if s.startswith("~/") or s.startswith("~\\"):
        return _user_home() / s[2:]
    return Path(os.path.expanduser(s))


def _python_cmd() -> str:
    return "python" if os.name == "nt" else "python3"


def _format_cmd_arg(value: str) -> str:
    if not value:
        return '""'
    if any(ch.isspace() or ch in ('"', "'") for ch in value):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def _statusline_script_posix() -> str:
    return (REPO_ROOT / "scripts" / "statusline.py").resolve().as_posix()


def _hook_script_posix() -> str:
    return (REPO_ROOT / "scripts" / "hook_promemoria.py").resolve().as_posix()


def _build_statusline_command(chain_cmd: str | None = None) -> str:
    base = f"{_python_cmd()} {_format_cmd_arg(_statusline_script_posix())}"
    if chain_cmd:
        return f"{base} --chain {_format_cmd_arg(chain_cmd)}"
    return base


def _build_hook_command() -> str:
    return f"{_python_cmd()} {_format_cmd_arg(_hook_script_posix())}"


def _is_our_statusline(command: str) -> bool:
    if not isinstance(command, str):
        return False
    norm = command.replace("\\", "/")
    return "scripts/statusline.py" in norm


def _extract_chained_command(command: str) -> str | None:
    if not _is_our_statusline(command):
        return None
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return None
    for idx, tok in enumerate(tokens):
        if tok == "--chain" and idx + 1 < len(tokens):
            return tokens[idx + 1]
        if tok.startswith("--chain="):
            return tok[len("--chain=") :]
    return None


def _is_our_hook(command: str) -> bool:
    if not isinstance(command, str):
        return False
    norm = command.replace("\\", "/")
    return "scripts/hook_promemoria.py" in norm or norm.endswith("/regista-promemoria") or "regista-promemoria " in norm


def _is_junction(path: Path) -> bool:
    if os.name != "nt":
        return False
    is_j = getattr(os.path, "isjunction", None)
    if callable(is_j):
        try:
            return bool(is_j(path))
        except OSError:
            return False
    return False


def _same_realpath(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except OSError:
        return False


def _iter_skill_files(root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _COPY_IGNORE_NAMES)
        for fname in sorted(filenames):
            if fname in _COPY_IGNORE_NAMES or fname.endswith(_COPY_IGNORE_SUFFIXES):
                continue
            full = Path(dirpath) / fname
            if full.is_symlink():
                continue
            rel = full.relative_to(root).as_posix()
            files[rel] = full
    return files


def _skill_copy_matches(src: Path, dest: Path) -> bool:
    if not dest.is_dir() or dest.is_symlink():
        return False
    src_files = _iter_skill_files(src)
    dst_files = {k: v for k, v in _iter_skill_files(dest).items() if k != MANAGED_MARKER_FILE}
    if set(src_files.keys()) != set(dst_files.keys()):
        return False
    for rel, s_path in src_files.items():
        d_path = dst_files[rel]
        try:
            if s_path.read_bytes() != d_path.read_bytes():
                return False
        except OSError:
            return False
    return (dest / MANAGED_MARKER_FILE).is_file()


def _write_skill_copy(src: Path, dest: Path) -> None:
    if dest.exists() or dest.is_symlink():
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        else:
            shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src_files = _iter_skill_files(src)
    for rel, s_path in src_files.items():
        target = dest / Path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s_path, target)
    (dest / MANAGED_MARKER_FILE).write_text("managed by claudeberg setup\n", encoding="utf-8")


def _install_skill_link_or_copy(src: Path, dest: Path, dry_run: bool, actions: list[str]) -> bool:
    """Link (or on Windows junction/copy) repository skill into dest. Returns True if changed."""
    if dest.is_symlink() or _is_junction(dest):
        if _same_realpath(dest, src):
            return False
    elif dest.is_dir():
        if _same_realpath(dest, src):
            return False
        if _skill_copy_matches(src, dest):
            return False

    action_label = "link/copy" if os.name == "nt" else "symlink"
    actions.append(f"[{action_label}] {dest} -> {src}")
    if dry_run:
        return True

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink() or _is_junction(dest):
        if _is_junction(dest):
            os.rmdir(dest)
        else:
            dest.unlink()
    elif dest.exists():
        if dest.is_dir():
            shutil.rmtree(dest)
        else:
            dest.unlink()

    if os.name == "nt":
        try:
            os.symlink(str(src), str(dest), target_is_directory=True)
            return True
        except OSError:
            pass
        try:
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(dest), str(src)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0 and dest.exists():
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
        _write_skill_copy(src, dest)
        return True

    os.symlink(str(src), str(dest))
    return True


def _uninstall_skill_link_or_copy(src: Path, dest: Path, dry_run: bool, actions: list[str]) -> bool:
    if not dest.exists() and not dest.is_symlink():
        return False
    if dest.is_symlink() or _is_junction(dest):
        if not _same_realpath(dest, src):
            return False
        actions.append(f"[remove] {dest}")
        if not dry_run:
            if _is_junction(dest):
                os.rmdir(dest)
            else:
                dest.unlink()
        return True
    if dest.is_dir() and (dest / MANAGED_MARKER_FILE).is_file():
        actions.append(f"[remove] {dest}")
        if not dry_run:
            shutil.rmtree(dest)
        return True
    return False


def _install_skill_copy(src: Path, dest: Path, dry_run: bool, actions: list[str]) -> bool:
    if _skill_copy_matches(src, dest):
        return False
    actions.append(f"[copy] {dest} <- {src}")
    if not dry_run:
        _write_skill_copy(src, dest)
    return True


def _backup_settings(path: Path) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.name}.bak-{stamp}")
    idx = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.bak-{stamp}-{idx}")
        idx += 1
    shutil.copy2(path, candidate)
    return candidate


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _merge_claude_settings(settings: dict) -> tuple[dict, list[str]]:
    """Return (new_settings, descriptions) without mutating the input dict."""
    updated = copy.deepcopy(settings)
    changes: list[str] = []

    # 1. statusLine (preserve any pre-existing user statusLine via --chain)
    existing_sl = updated.get("statusLine")
    if isinstance(existing_sl, dict) and isinstance(existing_sl.get("command"), str) and existing_sl["command"].strip():
        cur_cmd = existing_sl["command"].strip()
        if not _is_our_statusline(cur_cmd):
            new_sl = dict(existing_sl)
            new_sl["type"] = new_sl.get("type") or "command"
            new_sl["command"] = _build_statusline_command(chain_cmd=cur_cmd)
            updated["statusLine"] = new_sl
            changes.append("statusLine (chained existing command)")
    else:
        desired = {"type": "command", "command": _build_statusline_command()}
        if updated.get("statusLine") != desired:
            updated["statusLine"] = desired
            changes.append("statusLine")

    # 2. hooks.UserPromptSubmit (non-destructive merge)
    hooks_obj = updated.get("hooks")
    if not isinstance(hooks_obj, dict):
        hooks_obj = {}
        updated["hooks"] = hooks_obj
    ups = hooks_obj.get("UserPromptSubmit")
    if not isinstance(ups, list):
        ups = []
        hooks_obj["UserPromptSubmit"] = ups

    already_installed = False
    for entry in ups:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("hooks")
        if isinstance(inner, list):
            for h in inner:
                if isinstance(h, dict) and _is_our_hook(str(h.get("command", ""))):
                    already_installed = True
                    break
        elif _is_our_hook(str(entry.get("command", ""))):
            already_installed = True
        if already_installed:
            break

    if not already_installed:
        ups.append(
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": _build_hook_command(),
                        "timeout": 5,
                    }
                ]
            }
        )
        changes.append("hooks.UserPromptSubmit")

    return updated, changes


def _unmerge_claude_settings(settings: dict) -> tuple[dict, list[str]]:
    """Remove only claudeberg-managed statusLine and UserPromptSubmit hook."""
    updated = copy.deepcopy(settings)
    changes: list[str] = []

    # 1. statusLine
    existing_sl = updated.get("statusLine")
    if isinstance(existing_sl, dict) and _is_our_statusline(str(existing_sl.get("command", ""))):
        chained = _extract_chained_command(str(existing_sl.get("command", "")))
        if chained:
            restored = dict(existing_sl)
            restored["command"] = chained
            updated["statusLine"] = restored
            changes.append("statusLine (restored chained command)")
        else:
            updated.pop("statusLine", None)
            changes.append("statusLine (removed)")

    # 2. hooks.UserPromptSubmit
    hooks_obj = updated.get("hooks")
    if isinstance(hooks_obj, dict) and isinstance(hooks_obj.get("UserPromptSubmit"), list):
        new_ups = []
        removed_hook = False
        for entry in hooks_obj["UserPromptSubmit"]:
            if not isinstance(entry, dict):
                new_ups.append(entry)
                continue
            inner = entry.get("hooks")
            if isinstance(inner, list):
                kept_inner = [
                    h for h in inner if not (isinstance(h, dict) and _is_our_hook(str(h.get("command", ""))))
                ]
                if len(kept_inner) != len(inner):
                    removed_hook = True
                if kept_inner:
                    new_entry = dict(entry)
                    new_entry["hooks"] = kept_inner
                    new_ups.append(new_entry)
            elif _is_our_hook(str(entry.get("command", ""))):
                removed_hook = True
            else:
                new_ups.append(entry)

        if removed_hook:
            changes.append("hooks.UserPromptSubmit (removed)")
            if new_ups:
                hooks_obj["UserPromptSubmit"] = new_ups
            else:
                hooks_obj.pop("UserPromptSubmit", None)
            if not hooks_obj:
                updated.pop("hooks", None)

    return updated, changes


def _sync_agent_templates(claude_dir: Path, uninstall: bool, dry_run: bool, actions: list[str]) -> bool:
    templates_dir = REPO_ROOT / "templates" / "agents"
    if not templates_dir.is_dir():
        return False
    agents_dir = claude_dir / "agents"
    changed = False

    for tpl in sorted(templates_dir.glob("*.md")):
        dst = agents_dir / tpl.name
        tpl_text = tpl.read_text(encoding="utf-8")
        if uninstall:
            if dst.is_file():
                try:
                    if dst.read_text(encoding="utf-8") == tpl_text:
                        actions.append(f"[remove] {dst}")
                        changed = True
                        if not dry_run:
                            dst.unlink()
                except OSError:
                    pass
        else:
            if dst.is_file():
                try:
                    if dst.read_text(encoding="utf-8") == tpl_text:
                        continue
                except OSError:
                    pass
                # Preserve user-modified agent definitions.
                continue
            actions.append(f"[copy] {dst} <- {tpl}")
            changed = True
            if not dry_run:
                agents_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(tpl, dst)
    return changed


def _merge_marked_block(existing: str, body: str) -> str:
    block = f"{MARKER_BEGIN}\n{body.strip()}\n{MARKER_END}\n"
    if MARKER_BEGIN in existing and MARKER_END in existing:
        start = existing.index(MARKER_BEGIN)
        end = existing.index(MARKER_END, start) + len(MARKER_END)
        if end < len(existing) and existing[end] == "\n":
            end += 1
        return existing[:start] + block + existing[end:]

    if not existing:
        return block
    sep = "" if existing.endswith("\n\n") else ("\n" if existing.endswith("\n") else "\n\n")
    return existing + sep + block


def _remove_marked_block(existing: str) -> str:
    if MARKER_BEGIN not in existing or MARKER_END not in existing:
        return existing
    start = existing.index(MARKER_BEGIN)
    end = existing.index(MARKER_END, start) + len(MARKER_END)
    if end < len(existing) and existing[end] == "\n":
        end += 1

    before = existing[:start]
    after = existing[end:]
    if before.endswith("\n\n") and after.startswith("\n"):
        after = after[1:]
    elif before.endswith("\n\n") and not after:
        before = before[:-1]
    elif not before and after.startswith("\n"):
        after = after.lstrip("\n")

    combined = before + after
    return combined if combined.strip() else ""


def _apply_adapter_file(
    adapter_src: Path,
    target: Path,
    uninstall: bool,
    dry_run: bool,
    actions: list[str],
) -> bool:
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""
    if uninstall:
        if not target.is_file():
            return False
        updated = _remove_marked_block(existing)
        if updated == existing:
            return False
        if not updated:
            actions.append(f"[remove] {target}")
            if not dry_run:
                target.unlink()
        else:
            actions.append(f"[update] {target} (remove claudeberg block)")
            if not dry_run:
                _write_text_atomic(target, updated)
        return True

    body = adapter_src.read_text(encoding="utf-8")
    updated = _merge_marked_block(existing, body)
    if updated == existing:
        return False
    verb = "update" if target.is_file() else "create"
    actions.append(f"[{verb}] {target} (claudeberg block)")
    if not dry_run:
        _write_text_atomic(target, updated)
    return True


def _setup_claude(claude_dir: Path, uninstall: bool, dry_run: bool, actions: list[str]) -> bool:
    changed = False
    skill_dest = claude_dir / "skills" / "claudeberg"
    if uninstall:
        changed |= _uninstall_skill_link_or_copy(REPO_ROOT, skill_dest, dry_run, actions)
    else:
        changed |= _install_skill_link_or_copy(REPO_ROOT, skill_dest, dry_run, actions)

    changed |= _sync_agent_templates(claude_dir, uninstall=uninstall, dry_run=dry_run, actions=actions)

    settings_path = claude_dir / "settings.json"
    if settings_path.is_file():
        raw_text = settings_path.read_text(encoding="utf-8")
        try:
            current = json.loads(raw_text) if raw_text.strip() else {}
        except ValueError as exc:
            raise RuntimeError(t("setup.err_invalid_json", path=settings_path, err=exc)) from exc
        if not isinstance(current, dict):
            raise RuntimeError(t("setup.err_expected_obj", path=settings_path))
    else:
        if uninstall:
            return changed
        current = {}

    if uninstall:
        updated, desc = _unmerge_claude_settings(current)
    else:
        updated, desc = _merge_claude_settings(current)

    if desc and updated != current:
        changed = True
        if settings_path.is_file():
            actions.append(f"[backup] {settings_path}.bak-YYYYMMDD-HHMMSS")
        actions.append(f"[update] {settings_path} ({', '.join(desc)})")
        if not dry_run:
            if settings_path.is_file():
                _backup_settings(settings_path)
            _write_text_atomic(settings_path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n")

    return changed


def _setup_agy(uninstall: bool, dry_run: bool, actions: list[str]) -> bool:
    home = _user_home()
    changed = False
    skill_dest = home / ".gemini" / "antigravity-cli" / "skills" / "claudeberg"
    if uninstall:
        changed |= _uninstall_skill_link_or_copy(REPO_ROOT, skill_dest, dry_run, actions)
    else:
        changed |= _install_skill_copy(REPO_ROOT, skill_dest, dry_run, actions)

    adapter_src = REPO_ROOT / "adapters" / "GEMINI.md"
    gemini_md = home / ".gemini" / "GEMINI.md"
    if adapter_src.is_file() or uninstall:
        changed |= _apply_adapter_file(adapter_src, gemini_md, uninstall=uninstall, dry_run=dry_run, actions=actions)
    return changed


def _setup_codex(uninstall: bool, dry_run: bool, actions: list[str]) -> bool:
    home = _user_home()
    adapter_src = REPO_ROOT / "adapters" / "AGENTS.md"
    codex_agents = home / ".codex" / "AGENTS.md"
    if adapter_src.is_file() or uninstall:
        return _apply_adapter_file(adapter_src, codex_agents, uninstall=uninstall, dry_run=dry_run, actions=actions)
    return False


def _parse_hosts(raw: str) -> list[str]:
    items = [h.strip().lower() for h in raw.split(",") if h.strip()]
    if not items:
        raise ValueError(t("setup.err_no_hosts"))
    invalid = [h for h in items if h not in VALID_HOSTS]
    if invalid:
        raise ValueError(t("setup.err_unknown_hosts", invalid=", ".join(invalid), allowed=", ".join(VALID_HOSTS)))
    ordered: list[str] = []
    for h in items:
        if h not in ordered:
            ordered.append(h)
    return ordered


def _run_hosts(hosts: list[str], claude_dir: Path, uninstall: bool, dry_run: bool) -> list[str]:
    actions: list[str] = []
    for host in hosts:
        if host == "claude":
            _setup_claude(claude_dir, uninstall=uninstall, dry_run=dry_run, actions=actions)
        elif host == "agy":
            _setup_agy(uninstall=uninstall, dry_run=dry_run, actions=actions)
        elif host == "codex":
            _setup_codex(uninstall=uninstall, dry_run=dry_run, actions=actions)
    return actions


def main(argv: list[str] | None = None) -> int:
    I18N.carica_lingua_config()
    parser = argparse.ArgumentParser(
        prog="regista setup",
        description=t("setup.desc"),
    )
    parser.add_argument(
        "--hosts",
        default=",".join(VALID_HOSTS),
        help=t("setup.help_hosts"),
    )
    parser.add_argument(
        "--claude-dir",
        default="~/.claude",
        help=t("setup.help_claude_dir"),
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help=t("setup.help_yes"),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=t("setup.help_dry_run"),
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help=t("setup.help_uninstall"),
    )
    args = parser.parse_args(argv)

    try:
        hosts = _parse_hosts(args.hosts)
    except ValueError as exc:
        sys.stderr.write(t("common.error_prefix", msg=exc) + "\n")
        return 2

    claude_dir = _expand_path(args.claude_dir)

    try:
        planned = _run_hosts(hosts, claude_dir, uninstall=args.uninstall, dry_run=True)
    except RuntimeError as exc:
        sys.stderr.write(t("common.error_prefix", msg=exc) + "\n")
        return 1

    if not planned:
        print(t("setup.no_changes"))
        return 0

    if args.dry_run:
        print(t("setup.dry_run_hdr"))
        for line in planned:
            print(f"  {line}")
        return 0

    if not args.yes and sys.stdin.isatty():
        print(t("setup.planned_hdr"))
        for line in planned:
            print(f"  {line}")
        try:
            reply = input(t("setup.confirm_prompt")).strip().lower()
        except EOFError:
            reply = ""
        if reply not in ("y", "yes", "s", "si"):
            print(t("setup.aborted"))
            return 0

    try:
        applied = _run_hosts(hosts, claude_dir, uninstall=args.uninstall, dry_run=False)
    except RuntimeError as exc:
        sys.stderr.write(t("common.error_prefix", msg=exc) + "\n")
        return 1

    mode = t("setup.mode_uninstall") if args.uninstall else t("setup.mode_setup")
    print(t("setup.complete", mode=mode, n=len(applied)))
    for line in applied:
        print(f"  {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
