"""Tests for scripts/bench.py and all benchmark tasks under bench/tasks/."""
import copy
import importlib
import json
import shutil
import subprocess
import sys

import pytest

from conftest import FAKE_AGENT, REPO_ROOT, SCRIPTS_DIR, build_test_config, write_config

TASKS_DIR = REPO_ROOT / "bench" / "tasks"


def _import_bench():
    scripts_str = str(SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    return importlib.import_module("bench")


def _import_regista():
    scripts_str = str(SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    return importlib.import_module("regista")


def _minimal_bench_config(tmp_path, tool_env, notool_env=None):
    """Build a minimal isolated config with 1 tool-enabled profile and 1 tool-less profile."""
    cfg = build_test_config(tmp_path)
    base_prov = {
        "etichetta": "Fake bench provider",
        "tipo": "cli",
        "attivo": True,
        "comando": [sys.executable, str(FAKE_AGENT), "--model", "{modello}", "--effort", "{effort}", "{prompt}"],
        "env": {},
        "parser": "testo",
        "modelli": {
            "basso": {"modello": "fake-m", "effort": "low"},
            "medio": {"modello": "fake-m", "effort": "medium"},
            "alto": {"modello": "fake-m", "effort": "high"},
            "massimo": {"modello": "fake-m", "effort": "xhigh"},
        },
        "livello_predefinito": "basso",
        "quota": {"metodo": "errore"},
        "pattern_quota": r"RESOURCE_EXHAUSTED|quota (exceeded|exhausted)|rate.?limit",
        "pattern_login": r"unauthenticated|not logged in",
    }

    p_tools = copy.deepcopy(base_prov)
    p_tools["etichetta"] = "Fake Tools Provider"
    p_tools["env"] = dict(tool_env)

    p_local = copy.deepcopy(base_prov)
    p_local["etichetta"] = "Fake Local Provider"
    p_local["quota"] = {"metodo": "locale"}
    p_local["env"] = dict(notool_env or {})

    cfg["fornitori"] = {"fake-tools": p_tools, "fake-local": p_local}
    cfg["catena"] = ["fake-tools", "fake-local"]
    cfg.pop("catene", None)
    cfg["profili"]["riserva_regista"] = None
    cfg["profili"]["modelli"] = {
        "worker-tools": {
            "fornitore": "fake-tools",
            "modello": "tools-model",
            "costo": 1,
            "effort": {"facile": "low", "media": "medium", "difficile": "high"},
            "attivo": True,
            "punteggi": {
                "codice": 4,
                "documenti": 4,
                "dati": 4,
                "sintesi": 4,
                "email": 4,
                "verifica": 4,
                "ricerche": 4,
                "copioni": 4,
            },
        },
        "worker-notools": {
            "fornitore": "fake-local",
            "modello": "local-model",
            "costo": 0,
            "effort": {"facile": "basso", "media": "alto"},
            "attivo": True,
            "punteggi": {
                "documenti": 3,
                "dati": 3,
                "sintesi": 3,
                "email": 3,
                "verifica": 3,
                "copioni": 3,
            },
        },
    }

    instr = cfg["instradamento"]
    instr["bracci"] = {"worker-tools": ["low"], "worker-notools": ["basso"]}
    instr["capacita"] = {
        "worker-tools": {
            "famiglia": "alpha",
            "strumenti": True,
            "visione": True,
            "contesto_k": 200,
            "peso": 1.0,
            "velocita": 100,
        },
        "worker-notools": {
            "famiglia": "local",
            "strumenti": False,
            "visione": False,
            "contesto_k": 20,
            "peso": 0,
            "velocita": 30,
        },
    }
    instr["costo"]["token_iniziali_k"] = {"worker-tools:low": 10, "worker-notools:basso": 2}
    instr["quota"]["base_lambda"] = {"fake-tools": 1.0, "fake-local": 0}
    instr["quota"]["quota_per_delega_percento"] = {"fake-tools": 1, "fake-local": 0}
    instr["riserva_regista"]["percento"] = {}
    instr["verificatore"]["ordine"] = [["worker-tools", "low"]]
    return cfg


def _all_task_dirs():
    return sorted(
        p.parent
        for p in TASKS_DIR.glob("*/*/task.json")
        if p.is_file()
    )


def test_task_suite_minimum_category_coverage():
    bench = _import_bench()
    tasks = bench.discover_tasks(TASKS_DIR)
    counts = {}
    for t in tasks:
        counts[t["categoria"]] = counts.get(t["categoria"], 0) + 1

    for cat in ("codice", "documenti", "dati", "sintesi", "email", "verifica"):
        assert counts.get(cat, 0) >= 2, f"expected >= 2 tasks for {cat}, got {counts.get(cat, 0)}"
    for cat in ("ricerche", "copioni"):
        assert counts.get(cat, 0) >= 1, f"expected >= 1 task for {cat}, got {counts.get(cat, 0)}"


@pytest.mark.parametrize("task_dir", _all_task_dirs(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_task_check_passes_example_and_fails_wrong(task_dir, tmp_path):
    meta = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    for key in ("categoria", "titolo", "prompt", "strumenti", "timeout_s", "check"):
        assert key in meta, f"{task_dir}: missing {key}"

    check_file = task_dir / meta["check"]
    assert check_file.is_file(), f"missing check script {check_file}"

    example_dir = task_dir / "example_answer"
    assert example_dir.is_dir(), f"missing example_answer/ in {task_dir}"
    example_files = list(example_dir.iterdir())
    assert example_files, f"empty example_answer/ in {task_dir}"

    # Positive case: starter files + example_answer
    pos_dir = tmp_path / "pos"
    pos_dir.mkdir()
    for entry in task_dir.iterdir():
        if entry.name in {"task.json", "example_answer", "__pycache__"}:
            continue
        dest = pos_dir / entry.name
        if entry.is_dir():
            shutil.copytree(entry, dest)
        else:
            shutil.copy2(entry, dest)
    for entry in example_files:
        dest = pos_dir / entry.name
        if entry.is_dir():
            shutil.copytree(entry, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(entry, dest)

    res_pos = subprocess.run(
        [sys.executable, meta["check"]],
        cwd=str(pos_dir),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_pos.returncode == 0, f"positive check failed for {task_dir}: {res_pos.stdout}\n{res_pos.stderr}"

    # Negative case: starter files only + obviously wrong answer.txt
    neg_dir = tmp_path / "neg"
    neg_dir.mkdir()
    for entry in task_dir.iterdir():
        if entry.name in {"task.json", "example_answer", "__pycache__"}:
            continue
        dest = neg_dir / entry.name
        if entry.is_dir():
            shutil.copytree(entry, dest)
        else:
            shutil.copy2(entry, dest)
    (neg_dir / "answer.txt").write_text("completely wrong empty placeholder output\n", encoding="utf-8")

    res_neg = subprocess.run(
        [sys.executable, meta["check"]],
        cwd=str(neg_dir),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_neg.returncode != 0, f"negative check unexpectedly passed for {task_dir}"


def test_dry_run_executes_nothing_and_skips_toolless(tmp_path, monkeypatch, capsys):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    calls_log = tmp_path / "calls.jsonl"

    cfg = _minimal_bench_config(
        tmp_path,
        tool_env={"FAKE_AGENT_LOG": str(calls_log)},
        notool_env={"FAKE_AGENT_LOG": str(calls_log)},
    )
    cfg_path = write_config(tmp_path / "config.json", cfg)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv("REGISTA_CONFIG", str(cfg_path))

    bench = _import_bench()
    rc = bench.main(["--category", "codice", "email", "--tasks", "1", "--dry-run"])
    out = capsys.readouterr().out

    assert rc == 0
    assert "DRY RUN" in out
    assert "Quota notice:" in out
    assert "Estimated runtime:" in out
    # worker-notools must be skipped on codice (strumenti=True), but planned on email (strumenti=False)
    assert "worker-notools:basso" in out
    assert "Skipped (tool requirements):" in out
    assert not calls_log.exists(), "dry-run must not invoke any worker"
    assert not (tmp_path / "data" / "registro.jsonl").exists(), "dry-run must not write registry"


def test_run_with_fake_agent_produces_table_proposal_and_report(tmp_path, monkeypatch, capsys):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    calls_log = tmp_path / "calls.jsonl"

    # Load known-good solution for dati/sales_aggregation so fake_agent passes the --verify check
    good_metrics = (TASKS_DIR / "dati" / "sales_aggregation" / "example_answer" / "metrics.json").read_text(
        encoding="utf-8"
    )
    cfg = _minimal_bench_config(
        tmp_path,
        tool_env={
            "FAKE_AGENT_MODE": "ok",
            "FAKE_AGENT_WRITE_FILE": "metrics.json",
            "FAKE_AGENT_WRITE_CONTENT": good_metrics,
            "FAKE_AGENT_LOG": str(calls_log),
            "FAKE_AGENT_USAGE": "500,250",
        },
        notool_env={
            "FAKE_AGENT_MODE": "ok",
            "FAKE_AGENT_LOG": str(calls_log),
            "FAKE_AGENT_USAGE": "300,150",
        },
    )
    cfg_path = write_config(tmp_path / "config.json", cfg)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv("REGISTA_CONFIG", str(cfg_path))

    report_file = tmp_path / "bench_report.md"
    bench = _import_bench()
    rc = bench.main(
        [
            "--category",
            "dati",
            "--profile",
            "worker-tools",
            "--tasks",
            "2",
            "--report",
            str(report_file),
        ]
    )
    out = capsys.readouterr().out

    assert rc == 0
    assert "Quota notice:" in out
    assert "worker-tools" in out
    assert "dati" in out
    # 1 pass (sales_aggregation with metrics.json) + 1 fail (ab_test_summary with fake_agent default text) => 1/2
    assert "1/2" in out
    assert "750" in out  # 500 + 250 tokens
    assert "Config unchanged." in out

    # Registry recorded both delegations
    reg_file = tmp_path / "data" / "registro.jsonl"
    assert reg_file.is_file()
    entries = [json.loads(line) for line in reg_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    delegations = [e for e in entries if not e.get("evento")]
    assert len(delegations) == 2

    # Report file written with Markdown table
    assert report_file.is_file()
    rep = report_file.read_text(encoding="utf-8")
    assert "# regista bench report" in rep
    assert "| `worker-tools` | `dati` | 1/2 |" in rep

    # Without --apply, no backup created and config unchanged
    assert not list(tmp_path.glob("config.json.bak-bench-*"))


def test_apply_updates_only_capacita_and_creates_backup(tmp_path, monkeypatch, capsys):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    good_slugify = (TASKS_DIR / "codice" / "cli_slugify" / "example_answer" / "slugify.py").read_text(
        encoding="utf-8"
    )
    cfg = _minimal_bench_config(
        tmp_path,
        tool_env={
            "FAKE_AGENT_MODE": "ok",
            "FAKE_AGENT_WRITE_FILE": "slugify.py",
            "FAKE_AGENT_WRITE_CONTENT": good_slugify,
            "FAKE_AGENT_USAGE": "400,200",
        },
    )
    cfg_path = write_config(tmp_path / "config.json", cfg)
    original_raw = cfg_path.read_text(encoding="utf-8")
    original_cfg = json.loads(original_raw)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv("REGISTA_CONFIG", str(cfg_path))

    # Build a 1-task custom tasks_dir containing only codice/cli_slugify for a fast deterministic pass
    custom_tasks = tmp_path / "custom_tasks"
    shutil.copytree(TASKS_DIR / "codice" / "cli_slugify", custom_tasks / "codice" / "cli_slugify")

    bench = _import_bench()
    regista = _import_regista()

    # First test declining confirmation: config must stay untouched and no backup created
    monkeypatch.setattr("builtins.input", lambda _: "n")
    rc_abort = bench.main(
        [
            "--tasks-dir",
            str(custom_tasks),
            "--profile",
            "worker-tools",
            "--apply",
        ]
    )
    assert rc_abort == 0
    assert cfg_path.read_text(encoding="utf-8") == original_raw
    assert not list(tmp_path.glob("config.json.bak-bench-*"))

    # Now confirm with "y"
    monkeypatch.setattr("builtins.input", lambda _: "y")
    rc_apply = bench.main(
        [
            "--tasks-dir",
            str(custom_tasks),
            "--profile",
            "worker-tools",
            "--apply",
        ]
    )
    out = capsys.readouterr().out
    assert rc_apply == 0
    assert "Updated instradamento.capacita" in out

    backups = list(tmp_path.glob("config.json.bak-bench-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == original_raw

    updated_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert regista.valida(updated_cfg) == []

    # Verify q calculation: punteggio=4, soglia media=4 -> p0=0.85, n0=6, 1/1 pass => (1 + 0.85*6) / 7 = 0.8714
    expected_q = round((1 + 0.85 * 6) / (1 + 6), 4)
    assert updated_cfg["instradamento"]["capacita"]["worker-tools"]["q"]["codice"] == expected_q

    # Verify ONLY instradamento.capacita changed
    updated_without_q = copy.deepcopy(updated_cfg)
    del updated_without_q["instradamento"]["capacita"]["worker-tools"]["q"]
    assert updated_without_q == original_cfg
