#!/usr/bin/env python3
"""regista bench: empirical benchmark suite to calibrate model quality scores (q).

Runs small, neutral, locally verified tasks across configured (profile, effort) arms
using the director's own `regista.py run` delegation mechanism, aggregates pass rate,
average time, and average tokens per (profile, category), and proposes Bayesian updates:

    q_new = (successes + q_current * n0) / (total + n0)

Updates are written to `instradamento.capacita` only with `--apply` + confirmation,
after creating a timestamped backup and passing `regista.valida()`.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import copy
import datetime as dt
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
REGISTA_PY = SCRIPTS_DIR / "regista.py"
DEFAULT_TASKS_DIR = REPO_ROOT / "bench" / "tasks"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import _i18n as I18N  # noqa: E402

t = I18N.t

_RUN_SUPPORTS_NOTE: bool | None = None


def _import_engine():
    scripts_str = str(SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    import estensioni  # noqa: E402
    import regista  # noqa: E402

    return regista, estensioni


def _is_num(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _chmod_private(path: Path | str) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _quote_cmd(parts: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(parts)
    return shlex.join(parts)


def _split_multi(values: list[str] | None) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    for item in values:
        for part in str(item).split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _resolve_config_path(regista_mod, explicit: str | None = None) -> Path:
    if explicit:
        return Path(regista_mod.espandi(explicit)).resolve()
    env_cfg = os.environ.get("REGISTA_CONFIG")
    if env_cfg:
        return Path(regista_mod.espandi(env_cfg)).resolve()
    return Path(regista_mod.espandi(regista_mod.CONFIG)).resolve()


def _regista_run_supports_note(env: dict[str, str]) -> bool:
    global _RUN_SUPPORTS_NOTE
    if _RUN_SUPPORTS_NOTE is not None:
        return _RUN_SUPPORTS_NOTE
    try:
        proc = subprocess.run(
            [sys.executable, str(REGISTA_PY), "run", "--help"],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        _RUN_SUPPORTS_NOTE = "--note" in (proc.stdout or "")
    except (OSError, subprocess.SubprocessError):
        _RUN_SUPPORTS_NOTE = False
    return _RUN_SUPPORTS_NOTE


def discover_tasks(
    tasks_dir: Path,
    categories: list[str] | None = None,
    max_per_category: int | None = None,
) -> list[dict]:
    """Load and validate all tasks under tasks_dir/<category>/<name>/task.json."""
    if not tasks_dir.is_dir():
        raise FileNotFoundError(t("bench.tasks_dir_missing", path=tasks_dir))

    tasks: list[dict] = []
    found_categories: set[str] = set()

    for cat_dir in sorted(p for p in tasks_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
        cat_tasks: list[dict] = []
        for task_dir in sorted(p for p in cat_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
            meta_path = task_dir / "task.json"
            if not meta_path.is_file():
                continue
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
            for req_key in ("categoria", "titolo", "prompt", "strumenti", "timeout_s", "check"):
                if req_key not in meta:
                    raise ValueError(f"{meta_path}: missing required key '{req_key}'")
            if not isinstance(meta["strumenti"], bool):
                raise ValueError(f"{meta_path}: 'strumenti' must be boolean")
            if not _is_num(meta["timeout_s"]) or meta["timeout_s"] <= 0:
                raise ValueError(f"{meta_path}: 'timeout_s' must be a positive number")
            check_path = task_dir / meta["check"]
            if not check_path.is_file():
                raise ValueError(f"{meta_path}: check script not found: {check_path}")

            found_categories.add(meta["categoria"])
            cat_tasks.append(
                {
                    "categoria": str(meta["categoria"]),
                    "nome": task_dir.name,
                    "titolo": str(meta["titolo"]),
                    "prompt": str(meta["prompt"]),
                    "strumenti": bool(meta["strumenti"]),
                    "timeout_s": int(meta["timeout_s"]),
                    "check": str(meta["check"]),
                    "dir": task_dir,
                }
            )
        if categories and cat_dir.name not in categories and not any(t["categoria"] in categories for t in cat_tasks):
            continue
        if categories:
            cat_tasks = [t for t in cat_tasks if t["categoria"] in categories]
        if max_per_category is not None:
            cat_tasks = cat_tasks[:max_per_category]
        tasks.extend(cat_tasks)

    if categories:
        unknown = [c for c in categories if c not in found_categories]
        if unknown:
            avail = ", ".join(sorted(found_categories))
            raise ValueError(t("bench.unknown_cat", cats=", ".join(unknown), avail=avail))

    return tasks


def discover_arms(cfg: dict, profiles_filter: list[str] | None = None) -> list[dict]:
    """Return active (profile, effort, provider) arms allowed by instradamento.bracci."""
    prof_models = (cfg.get("profili") or {}).get("modelli") or {}
    bracci = (cfg.get("instradamento") or {}).get("bracci") or {}
    capacita = (cfg.get("instradamento") or {}).get("capacita") or {}
    fornitori = cfg.get("fornitori") or {}

    selected_profiles = set(profiles_filter or [])
    if selected_profiles:
        known_ids = set(bracci.keys()) | set(prof_models.keys())
        unknown = [p for p in selected_profiles if p.split(":", 1)[0] not in known_ids]
        if unknown:
            raise ValueError(t("bench.unknown_profile", profs=", ".join(sorted(unknown)), avail=", ".join(sorted(bracci))))

    arms: list[dict] = []
    for pid, efforts in bracci.items():
        if pid not in prof_models:
            continue
        prof = prof_models[pid]
        if not prof.get("attivo", True):
            continue
        provider = prof.get("fornitore")
        if provider not in fornitori or not fornitori[provider].get("attivo", True):
            continue
        cap = capacita.get(pid) if isinstance(capacita.get(pid), dict) else {}
        has_tools = cap.get("strumenti", True) is not False
        speed = cap.get("velocita") if _is_num(cap.get("velocita")) else 60
        for eff in efforts:
            arm_key = f"{pid}:{eff}"
            if selected_profiles and pid not in selected_profiles and arm_key not in selected_profiles:
                continue
            arms.append(
                {
                    "profile": pid,
                    "effort": eff,
                    "arm": arm_key,
                    "provider": provider,
                    "has_tools": has_tools,
                    "speed": float(speed),
                }
            )
    return arms


def plan_runs(cfg: dict, arms: list[dict], tasks: list[dict]) -> tuple[list[dict], list[dict]]:
    """Build (planned, skipped) run lists, excluding tool-less profiles where tools are required."""
    req_tool_cats = set(
        ((cfg.get("instradamento") or {}).get("requisiti") or {}).get("categorie_con_strumenti") or []
    )
    planned: list[dict] = []
    skipped: list[dict] = []

    for arm in arms:
        for task in tasks:
            if not arm["has_tools"] and task["strumenti"]:
                skipped.append({"arm": arm, "task": task, "reason": t("bench.skip_no_tools")})
                continue
            if not arm["has_tools"] and task["categoria"] in req_tool_cats:
                skipped.append(
                    {
                        "arm": arm,
                        "task": task,
                        "reason": t("bench.skip_cat_tools", cat=task["categoria"]),
                    }
                )
                continue
            planned.append({"arm": arm, "task": task})
    return planned, skipped


def _estimate_seconds(planned: list[dict], parallel: int) -> tuple[int, int]:
    """Return (optimistic_s, conservative_s) runtime estimate for planned runs."""
    if not planned:
        return 0, 0
    low_total = 0.0
    high_total = 0.0
    for item in planned:
        speed = max(item["arm"].get("speed", 60.0), 10.0)
        base = min(float(item["task"]["timeout_s"]), max(12.0, 900.0 / speed))
        low_total += base * 0.7
        high_total += min(float(item["task"]["timeout_s"]), base * 2.2)
    workers = max(1, parallel)
    return max(1, int(round(low_total / workers))), max(1, int(round(high_total / workers)))


def _fmt_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    mins, secs = divmod(int(round(seconds)), 60)
    return f"{mins}m {secs:02d}s"


def _provider_quota_summary(cfg: dict, planned: list[dict]) -> str:
    counts: dict[str, int] = {}
    for item in planned:
        prov = item["arm"]["provider"]
        counts[prov] = counts.get(prov, 0) + 1
    fornitori = cfg.get("fornitori") or {}
    base_lam = ((cfg.get("instradamento") or {}).get("quota") or {}).get("base_lambda") or {}
    parts: list[str] = []
    for prov, cnt in sorted(counts.items()):
        is_local = (fornitori.get(prov) or {}).get("quota", {}).get("metodo") == "locale" or base_lam.get(prov) == 0
        tag = t("bench.local_free_tag") if is_local else ""
        parts.append(f"{prov}: {cnt}{tag}")
    return ", ".join(parts) if parts else t("common.none")


def _copy_task_files(task_dir: Path, workdir: Path) -> None:
    skip_names = {"task.json", "example_answer", "__pycache__"}
    for entry in task_dir.iterdir():
        if entry.name in skip_names or entry.name.startswith("."):
            continue
        dest = workdir / entry.name
        if entry.is_dir():
            shutil.copytree(entry, dest)
        else:
            shutil.copy2(entry, dest)


def _read_registry_entry(regista_mod, cfg: dict, run_id: str) -> dict | None:
    reg_path = Path(regista_mod.cartella_dati(cfg)) / "registro.jsonl"
    if not reg_path.is_file():
        return None
    found = None
    try:
        with open(reg_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and not rec.get("evento") and rec.get("id") == run_id:
                    found = rec
    except OSError:
        return None
    return found


def execute_one(
    regista_mod,
    cfg: dict,
    config_path: Path,
    item: dict,
    idx: int,
    supports_note: bool,
) -> dict:
    """Execute a single (arm, task) benchmark trial in an isolated temp directory."""
    arm = item["arm"]
    task = item["task"]
    run_id = f"bench-{idx:03d}-{uuid.uuid4().hex[:6]}"

    env = dict(os.environ)
    env["REGISTA_CONFIG"] = str(config_path)

    with tempfile.TemporaryDirectory(prefix="regista-bench-") as tmp_str:
        workdir = Path(tmp_str)
        _copy_task_files(task["dir"], workdir)
        answer_path = workdir / "answer.txt"
        check_script = task["check"]

        cmd = [
            sys.executable,
            str(REGISTA_PY),
            "run",
            task["prompt"],
            "--provider",
            arm["provider"],
            "--model",
            arm["profile"],
            "--effort",
            arm["effort"],
            "--category",
            task["categoria"],
            "--cwd",
            str(workdir),
            "--out",
            str(answer_path),
            "--name",
            run_id,
        ]
        if supports_note:
            cmd.extend(["--note", "bench"])
        if task["strumenti"]:
            verify_cmd = _quote_cmd([sys.executable, check_script])
            cmd.extend(["--verify", verify_cmd])

        t0 = time.monotonic()
        run_timeout = max(30, int(task["timeout_s"]) + 30)
        status = "error"
        passed = False
        detail = ""

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                env=env,
                cwd=str(REPO_ROOT),
                timeout=run_timeout,
            )
            elapsed = round(time.monotonic() - t0, 2)
            if task["strumenti"]:
                if proc.returncode == 0:
                    passed = True
                    status = "ok"
                elif proc.returncode == 4:
                    passed = False
                    status = "fail"
                    detail = _extract_reason(proc.stdout, proc.stderr)
                else:
                    passed = False
                    status = "error"
                    detail = _extract_reason(proc.stdout, proc.stderr)
            else:
                if proc.returncode != 0:
                    passed = False
                    status = "error"
                    detail = _extract_reason(proc.stdout, proc.stderr)
                else:
                    if not answer_path.is_file():
                        answer_path.write_text(proc.stdout or "", encoding="utf-8")
                    try:
                        chk = subprocess.run(
                            [sys.executable, check_script],
                            cwd=str(workdir),
                            capture_output=True,
                            text=True,
                            timeout=min(60, int(task["timeout_s"])),
                        )
                        passed = chk.returncode == 0
                        status = "ok" if passed else "fail"
                        if not passed:
                            detail = ((chk.stdout or "") + " " + (chk.stderr or "")).strip()[:200]
                    except subprocess.TimeoutExpired:
                        passed = False
                        status = "timeout"
                        detail = "check.py timed out"
                    # Record outcome in registry for text-only tasks as well
                    try:
                        subprocess.run(
                            [
                                sys.executable,
                                str(REGISTA_PY),
                                "outcome",
                                run_id,
                                "ok" if passed else "rifatto",
                                "--note",
                                "bench",
                            ],
                            capture_output=True,
                            text=True,
                            env=env,
                            cwd=str(REPO_ROOT),
                            timeout=15,
                        )
                    except (OSError, subprocess.SubprocessError):
                        pass
        except subprocess.TimeoutExpired:
            elapsed = round(time.monotonic() - t0, 2)
            passed = False
            status = "timeout"
            detail = f"timed out after {run_timeout}s"
        except OSError as exc:
            elapsed = round(time.monotonic() - t0, 2)
            passed = False
            status = "error"
            detail = str(exc)[:200]

    rec = _read_registry_entry(regista_mod, cfg, run_id)
    duration_s = elapsed
    tokens_in = 0
    tokens_out = 0
    if rec:
        if _is_num(rec.get("durata_s")):
            duration_s = float(rec["durata_s"])
        uso = rec.get("uso") or {}
        if _is_num(uso.get("input")):
            tokens_in = int(uso["input"])
        if _is_num(uso.get("output")):
            tokens_out = int(uso["output"])
        if not detail and rec.get("motivo_qualita"):
            detail = str(rec["motivo_qualita"])[:200]
        elif not detail and rec.get("dettaglio"):
            detail = str(rec["dettaglio"])[:200]

    return {
        "run_id": run_id,
        "profile": arm["profile"],
        "effort": arm["effort"],
        "arm": arm["arm"],
        "provider": arm["provider"],
        "category": task["categoria"],
        "task": task["nome"],
        "title": task["titolo"],
        "passed": passed,
        "status": status,
        "duration_s": round(duration_s, 2),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_in + tokens_out,
        "detail": detail,
    }


def _extract_reason(stdout: str, stderr: str) -> str:
    combined = ((stdout or "") + "\n" + (stderr or "")).strip()
    for line in reversed(combined.splitlines()):
        s = line.strip()
        if s:
            return s[:200]
    return ""


def get_priore_n0(cfg: dict) -> float:
    instr = cfg.get("instradamento") or {}
    val = (instr.get("apprendimento") or {}).get("priore_n0")
    if _is_num(val) and val > 0:
        return float(val)
    val = (instr.get("qualita") or {}).get("priore_n0")
    if _is_num(val) and val > 0:
        return float(val)
    return 6.0


def current_q(cfg: dict, estensioni_mod, profile: str, category: str) -> float:
    """Resolve current q for (profile, category) from capacita.q, or fall back to prior p0."""
    cap = ((cfg.get("instradamento") or {}).get("capacita") or {}).get(profile) or {}
    q_map = cap.get("q")
    if isinstance(q_map, dict) and _is_num(q_map.get(category)):
        return float(q_map[category])
    prof = ((cfg.get("profili") or {}).get("modelli") or {}).get(profile) or {}
    punt = (prof.get("punteggi") or {}).get(category)
    if _is_num(punt):
        soglia = (((cfg.get("instradamento") or {}).get("qualita") or {}).get("soglie") or {}).get("media", 4)
        return float(estensioni_mod.p0_da_margine(cfg, punt, soglia))
    return 0.5


def aggregate_results(cfg: dict, estensioni_mod, results: list[dict]) -> tuple[list[dict], float]:
    """Aggregate run results into (profile, category) rows with proposed Bayesian q."""
    n0 = get_priore_n0(cfg)
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in results:
        grouped.setdefault((row["profile"], row["category"]), []).append(row)

    summary: list[dict] = []
    for (profile, category), rows in sorted(grouped.items()):
        total = len(rows)
        successes = sum(1 for r in rows if r["passed"])
        avg_time_s = round(sum(r["duration_s"] for r in rows) / total, 2) if total else 0.0
        avg_tokens = int(round(sum(r["tokens_total"] for r in rows) / total)) if total else 0
        q_curr = round(current_q(cfg, estensioni_mod, profile, category), 4)
        q_prop = round((successes + q_curr * n0) / (total + n0), 4)
        summary.append(
            {
                "profile": profile,
                "category": category,
                "successes": successes,
                "total": total,
                "avg_time_s": avg_time_s,
                "avg_tokens": avg_tokens,
                "q_current": q_curr,
                "q_proposed": q_prop,
                "delta": round(q_prop - q_curr, 4),
            }
        )
    return summary, n0


def format_summary_table(summary: list[dict]) -> str:
    if not summary:
        return t("bench.no_results")
    headers = (
        t("bench.col_profile"),
        t("bench.col_category"),
        t("bench.col_pass"),
        t("bench.col_time"),
        t("bench.col_tokens"),
        "q_curr",
        "q_prop",
        "Delta",
    )
    rows_txt = [
        (
            r["profile"],
            r["category"],
            f"{r['successes']}/{r['total']}",
            f"{r['avg_time_s']:.1f}s",
            str(r["avg_tokens"]) if r["avg_tokens"] else "-",
            f"{r['q_current']:.3f}",
            f"{r['q_proposed']:.3f}",
            f"{r['delta']:+.3f}",
        )
        for r in summary
    ]
    widths = [max(len(headers[i]), *(len(row[i]) for row in rows_txt)) for i in range(len(headers))]
    fmt = "  ".join(f"{{:<{w}}}" if i < 2 else f"{{:>{w}}}" for i, w in enumerate(widths))
    lines = [
        fmt.format(*headers),
        "  ".join("-" * w for w in widths),
    ]
    for row in rows_txt:
        lines.append(fmt.format(*row))
    return "\n".join(lines)


def render_markdown_report(
    config_path: Path,
    summary: list[dict],
    results: list[dict],
    skipped: list[dict],
    n0: float,
    parallel: int,
) -> str:
    now_str = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# regista bench report",
        "",
        f"- **Date**: {now_str}",
        f"- **Config**: `{config_path}`",
        f"- **Prior weight (n0)**: `{n0}`",
        f"- **Delegations executed**: `{len(results)}` (parallel=`{parallel}`, skipped=`{len(skipped)}`)",
        "",
        "## Profile x Category Summary & Proposed `q`",
        "",
        "| Profile | Category | Pass/Total | Avg Time (s) | Avg Tokens | q_current | q_proposed | Delta |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in summary:
        tok_s = str(r["avg_tokens"]) if r["avg_tokens"] else "-"
        lines.append(
            f"| `{r['profile']}` | `{r['category']}` | {r['successes']}/{r['total']} "
            f"| {r['avg_time_s']:.2f} | {tok_s} | {r['q_current']:.4f} | {r['q_proposed']:.4f} | {r['delta']:+.4f} |"
        )

    lines.extend(
        [
            "",
            "## Per-Run Details",
            "",
            "| Arm | Category | Task | Status | Time (s) | Tokens | Detail |",
            "|---|---|---|---|---:|---:|---|",
        ]
    )
    for r in results:
        tok_s = str(r["tokens_total"]) if r["tokens_total"] else "-"
        det = (r["detail"] or "").replace("|", "/").replace("\n", " ")
        lines.append(
            f"| `{r['arm']}` | `{r['category']}` | `{r['task']}` | {r['status']} "
            f"| {r['duration_s']:.2f} | {tok_s} | {det} |"
        )

    if skipped:
        lines.extend(["", "## Skipped Combinations", ""])
        for sk in skipped:
            lines.append(f"- `{sk['arm']['arm']}` on `{sk['task']['categoria']}/{sk['task']['nome']}`: {sk['reason']}")

    lines.append("")
    return "\n".join(lines)


def apply_proposals(
    regista_mod,
    config_path: Path,
    summary: list[dict],
    assume_yes: bool = False,
) -> tuple[bool, Path | None, list[str]]:
    """Apply proposed q scores ONLY to instradamento.capacita with backup and valida()."""
    if not summary:
        return False, None, []

    print(t("bench.apply_hdr"))
    for r in summary:
        print(f"  capacita.{r['profile']}.q.{r['category']}: {r['q_current']:.4f} -> {r['q_proposed']:.4f} ({r['delta']:+.4f})")

    if not assume_yes:
        try:
            ans = input(t("bench.apply_prompt", path=config_path)).strip().lower()
        except EOFError:
            ans = ""
        if ans not in ("y", "yes", "s", "si"):
            print(t("bench.apply_aborted"))
            return False, None, []

    with open(config_path, encoding="utf-8") as fh:
        raw_original = fh.read()
    cfg = json.loads(raw_original)
    new_cfg = copy.deepcopy(cfg)

    instr = new_cfg.setdefault("instradamento", {})
    cap_section = instr.setdefault("capacita", {})
    for r in summary:
        pid = r["profile"]
        entry = cap_section.setdefault(pid, {})
        q_map = entry.setdefault("q", {})
        if not isinstance(q_map, dict):
            q_map = {}
            entry["q"] = q_map
        q_map[r["category"]] = r["q_proposed"]

    errors = regista_mod.valida(new_cfg)
    if errors:
        return False, None, errors

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_path = Path(f"{config_path}.bak-bench-{stamp}")
    if backup_path.exists():
        backup_path = Path(f"{config_path}.bak-bench-{stamp}-{uuid.uuid4().hex[:4]}")
    backup_path.write_text(raw_original, encoding="utf-8")
    _chmod_private(backup_path)

    serialized = json.dumps(new_cfg, ensure_ascii=False, indent=2) + "\n"
    regista_mod.scrivi_testo_atomico(str(config_path), serialized)
    _chmod_private(config_path)
    return True, backup_path, []


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="regista bench",
        description=t("bench.desc"),
    )
    parser.add_argument(
        "--category",
        "--categoria",
        dest="categories",
        nargs="+",
        action="extend",
        help=t("bench.help_category"),
    )
    parser.add_argument(
        "--profile",
        "--profilo",
        dest="profiles",
        nargs="+",
        action="extend",
        help=t("bench.help_profile"),
    )
    parser.add_argument(
        "--tasks",
        "--compiti",
        dest="tasks",
        type=int,
        default=None,
        help=t("bench.help_tasks"),
    )
    parser.add_argument(
        "--parallel",
        "--paralleli",
        dest="parallel",
        type=int,
        default=1,
        help=t("bench.help_parallel"),
    )
    parser.add_argument(
        "--dry-run",
        "--secco",
        dest="dry_run",
        action="store_true",
        help=t("bench.help_dry_run"),
    )
    parser.add_argument(
        "--apply",
        "--applica",
        dest="apply",
        action="store_true",
        help=t("bench.help_apply"),
    )
    parser.add_argument(
        "--yes",
        "-y",
        dest="yes",
        action="store_true",
        help=t("bench.help_yes"),
    )
    parser.add_argument(
        "--report",
        dest="report",
        metavar="FILE.md",
        help=t("bench.help_report"),
    )
    parser.add_argument(
        "--list",
        dest="list_tasks",
        action="store_true",
        help=t("bench.help_list"),
    )
    parser.add_argument(
        "--tasks-dir",
        dest="tasks_dir",
        default=None,
        help=t("bench.help_tasks_dir"),
    )
    parser.add_argument(
        "--config",
        dest="config",
        default=None,
        help=t("bench.help_config"),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    I18N.carica_lingua_config()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.tasks is not None and args.tasks < 1:
        print(t("bench.err_tasks_ge1"), file=sys.stderr)
        return 2
    if args.parallel < 1:
        print(t("bench.err_parallel_ge1"), file=sys.stderr)
        return 2

    tasks_dir = Path(args.tasks_dir).resolve() if args.tasks_dir else DEFAULT_TASKS_DIR
    categories = _split_multi(args.categories)
    profiles = _split_multi(args.profiles)

    try:
        tasks = discover_tasks(tasks_dir, categories=categories or None, max_per_category=args.tasks)
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(t("bench.err_loading_tasks", err=exc), file=sys.stderr)
        return 2

    if args.list_tasks:
        print(t("bench.list_hdr", dir=tasks_dir, n=len(tasks)))
        for task in tasks:
            tools_s = "tools" if task["strumenti"] else "text-only"
            print(f"  {task['categoria']:<12} {task['nome']:<24} [{tools_s:<9}] {task['timeout_s']:>3}s  {task['titolo']}")
        return 0

    regista_mod, estensioni_mod = _import_engine()
    config_path = _resolve_config_path(regista_mod, args.config)
    try:
        cfg = regista_mod.carica_config(str(config_path))
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(t("bench.err_reading_cfg", path=config_path, err=exc), file=sys.stderr)
        return 2

    errors = regista_mod.valida(cfg)
    if errors:
        print(t("common.invalid_config_hdr", errors="\n- ".join(errors)), file=sys.stderr)
        return 2

    try:
        arms = discover_arms(cfg, profiles_filter=profiles or None)
    except ValueError as exc:
        print(t("common.error_prefix", msg=exc), file=sys.stderr)
        return 2

    if not arms:
        print(t("bench.no_arms"), file=sys.stderr)
        return 1
    if not tasks:
        print(t("bench.no_tasks"), file=sys.stderr)
        return 1

    planned, skipped = plan_runs(cfg, arms, tasks)
    est_low, est_high = _estimate_seconds(planned, args.parallel)
    quota_line = _provider_quota_summary(cfg, planned)

    print(t("bench.quota_notice", n=len(planned), summary=quota_line))
    print(t("bench.est_runtime", low=_fmt_duration(est_low), high=_fmt_duration(est_high), par=args.parallel, skip=len(skipped)))

    if args.dry_run:
        print(t("bench.dry_run_hdr"))
        for idx, item in enumerate(planned, 1):
            a = item["arm"]
            task = item["task"]
            tools_s = "tools" if task["strumenti"] else "text-only"
            print(
                f"  {idx:>3}. {a['arm']:<26} ({a['provider']:<17}) -> "
                f"{task['categoria']}/{task['nome']} [{tools_s}, timeout={task['timeout_s']}s]"
            )
        if skipped:
            print(t("bench.skipped_hdr"))
            for sk in skipped:
                print(
                    f"  - {sk['arm']['arm']:<26} x {sk['task']['categoria']}/{sk['task']['nome']}: {sk['reason']}"
                )
        return 0

    if not planned:
        print(t("bench.nothing_to_run"))
        return 0

    env = dict(os.environ)
    env["REGISTA_CONFIG"] = str(config_path)
    supports_note = _regista_run_supports_note(env)

    print(t("bench.running", n=len(planned)))
    results: list[dict] = []
    if args.parallel == 1:
        for idx, item in enumerate(planned, 1):
            res = execute_one(regista_mod, cfg, config_path, item, idx, supports_note)
            results.append(res)
            mark = "PASS" if res["passed"] else res["status"].upper()
            print(
                f"  [{idx}/{len(planned)}] {res['arm']:<24} {res['category']}/{res['task']:<22} "
                f"{mark:<7} {res['duration_s']:>5.1f}s  tok={res['tokens_total']}"
            )
    else:
        indexed_results: dict[int, dict] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as pool:
            futures = {
                pool.submit(execute_one, regista_mod, cfg, config_path, item, idx, supports_note): idx
                for idx, item in enumerate(planned, 1)
            }
            done_count = 0
            for fut in concurrent.futures.as_completed(futures):
                idx = futures[fut]
                res = fut.result()
                indexed_results[idx] = res
                done_count += 1
                mark = "PASS" if res["passed"] else res["status"].upper()
                print(
                    f"  [{done_count}/{len(planned)}] {res['arm']:<24} {res['category']}/{res['task']:<22} "
                    f"{mark:<7} {res['duration_s']:>5.1f}s  tok={res['tokens_total']}"
                )
        results = [indexed_results[i] for i in sorted(indexed_results)]

    summary, n0 = aggregate_results(cfg, estensioni_mod, results)
    print(t("bench.results_hdr", n0=n0))
    print(format_summary_table(summary))

    if args.report:
        report_path = Path(regista_mod.espandi(args.report))
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_text = render_markdown_report(config_path, summary, results, skipped, n0, args.parallel)
        report_path.write_text(report_text, encoding="utf-8")
        print(t("bench.report_written", path=report_path))

    if args.apply:
        applied, backup_path, val_errors = apply_proposals(regista_mod, config_path, summary, assume_yes=args.yes)
        if val_errors:
            print(t("common.refuse_invalid_config", errors="\n- ".join(val_errors)), file=sys.stderr)
            return 1
        if applied:
            print(t("bench.updated_cfg", path=config_path, bak=backup_path))
    else:
        print(t("bench.unchanged_cfg"))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
