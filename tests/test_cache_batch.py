"""Tests for Function 9: exact response cache (9A) and explicit JSONL batching (9B)."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import sys
from pathlib import Path

from conftest import write_config


def _read_agent_calls(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _read_registro(data_dir: Path) -> list[dict]:
    reg = data_dir / "registro.jsonl"
    if not reg.exists():
        return []
    return [json.loads(line) for line in reg.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_cache_hit_tool_free_and_permissions(isolated_env, monkeypatch, tmp_path):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]
    agent_log = tmp_path / "agent_calls.jsonl"
    monkeypatch.setenv("FAKE_AGENT_LOG", str(agent_log))

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    inp = tmp_path / "nota.txt"
    inp.write_text("contenuto iniziale\n", encoding="utf-8")

    # 1st run: cache miss -> calls fake_agent once
    rc1 = R.main([
        "run", "Riassumi il file in 2 righe",
        "--category", "sintesi",
        "--rubric", "1,1,1",
        "--input", str(inp),
        "--cwd", str(work_dir),
        "--out", str(tmp_path / "out1.md"),
    ])
    assert rc1 == 0
    assert len(_read_agent_calls(agent_log)) == 1
    out1_txt = (tmp_path / "out1.md").read_text(encoding="utf-8")
    assert "Compito eseguito" in out1_txt

    # Verify cache permissions (0700 dirs, 0600 files) on POSIX
    cache_dir = isolated_env["data_dir"] / "cache"
    assert cache_dir.is_dir()
    if os.name == "posix":
        assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700
        files = list(cache_dir.rglob("*.json"))
        assert len(files) == 1
        assert stat.S_IMODE(files[0].parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(files[0].stat().st_mode) == 0o600

    # 2nd identical run: cache hit -> 0 new calls to fake_agent
    rc2 = R.main([
        "run", "Riassumi il file in 2 righe",
        "--category", "sintesi",
        "--rubric", "1,1,1",
        "--input", str(inp),
        "--cwd", str(work_dir),
        "--out", str(tmp_path / "out2.md"),
    ])
    assert rc2 == 0
    assert len(_read_agent_calls(agent_log)) == 1
    assert (tmp_path / "out2.md").read_text(encoding="utf-8") == out1_txt

    # Cache hit is logged in registro.jsonl but excluded from P7 (statistiche) and quota cost
    voci = _read_registro(isolated_env["data_dir"])
    hits = [v for v in voci if v.get("cache_hit")]
    assert len(hits) == 1
    assert hits[0]["durata_s"] == 0.0
    assert hits[0]["uso"] == {"input": 0, "output": 0}

    st = X.statistiche(R, cfg)
    assert st["gate"]["totale"] == 1  # only the 1st real delegation, not the cache hit
    bil = X.calcola_bilancio(R, cfg, giorni=7, confronta=False)
    assert bil["deleghe"] == 1
    assert bil["cache_hit"] == 1

    # Changing 1 byte in --input causes a cache miss
    inp.write_text("contenuto modificato\n", encoding="utf-8")
    rc3 = R.main([
        "run", "Riassumi il file in 2 righe",
        "--category", "sintesi",
        "--rubric", "1,1,1",
        "--input", str(inp),
        "--cwd", str(work_dir),
        "--out", str(tmp_path / "out3.md"),
    ])
    assert rc3 == 0
    assert len(_read_agent_calls(agent_log)) == 2


def test_no_cache_for_tools_and_flag_and_expiry_and_clear(isolated_env, monkeypatch, tmp_path):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]
    agent_log = tmp_path / "agent_calls.jsonl"
    monkeypatch.setenv("FAKE_AGENT_LOG", str(agent_log))

    work_dir = tmp_path / "work"
    work_dir.mkdir()

    # Category with tools ("codice"): never cached
    for i in range(2):
        rc = R.main([
            "run", "Scrivi una funzione python",
            "--category", "codice",
            "--rubric", "1,1,1",
            "--cwd", str(work_dir),
            "--out", str(tmp_path / f"code_{i}.md"),
        ])
        assert rc == 0
    assert len(_read_agent_calls(agent_log)) == 2

    # Tool-free category with --no-cache: bypasses cache read & write
    for i in range(2):
        rc = R.main([
            "run", "Sintesi senza cache",
            "--category", "sintesi",
            "--rubric", "1,1,1",
            "--no-cache",
            "--cwd", str(work_dir),
            "--out", str(tmp_path / f"nocache_{i}.md"),
        ])
        assert rc == 0
    assert len(_read_agent_calls(agent_log)) == 4

    # Populate cache, then expire it manually
    rc_ok = R.main([
        "run", "Sintesi da far scadere",
        "--category", "sintesi",
        "--rubric", "1,1,1",
        "--cwd", str(work_dir),
        "--out", str(tmp_path / "exp1.md"),
    ])
    assert rc_ok == 0
    assert len(_read_agent_calls(agent_log)) == 5

    cache_files = list((isolated_env["data_dir"] / "cache").rglob("*.json"))
    assert len(cache_files) == 1
    entry = json.loads(cache_files[0].read_text(encoding="utf-8"))
    past = R.iso(R.ora() - dt.timedelta(hours=200))
    entry["creato"] = past
    entry["scade_il"] = past
    cache_files[0].write_text(json.dumps(entry), encoding="utf-8")

    # Expired entry -> miss -> calls fake_agent again
    rc_exp = R.main([
        "run", "Sintesi da far scadere",
        "--category", "sintesi",
        "--rubric", "1,1,1",
        "--cwd", str(work_dir),
        "--out", str(tmp_path / "exp2.md"),
    ])
    assert rc_exp == 0
    assert len(_read_agent_calls(agent_log)) == 6

    # regista cache clear removes all entries
    assert X.cache_statistiche(R, cfg)["entries"] == 1
    assert R.main(["cache", "clear"]) == 0
    assert X.cache_statistiche(R, cfg)["entries"] == 0


def test_cache_invalidated_on_outcome_redone(isolated_env, monkeypatch, tmp_path):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]
    agent_log = tmp_path / "agent_calls.jsonl"
    monkeypatch.setenv("FAKE_AGENT_LOG", str(agent_log))

    work_dir = tmp_path / "work"
    work_dir.mkdir()

    rc = R.main([
        "run", "Sintesi da rifare",
        "--category", "sintesi",
        "--rubric", "1,1,1",
        "--name", "job-rifai-1",
        "--cwd", str(work_dir),
        "--out", str(tmp_path / "rifai1.md"),
    ])
    assert rc == 0
    assert X.cache_statistiche(R, cfg)["entries"] == 1

    # Marking outcome as redone/rifatto invalidates the cache entry
    assert R.main(["outcome", "job-rifai-1", "rifatto"]) == 0
    assert X.cache_statistiche(R, cfg)["entries"] == 0


def test_batch_three_tasks_split_and_out_files(isolated_env, monkeypatch, tmp_path):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]

    # Create a smart fake agent script that detects batch nonce markers and emits valid blocks
    batch_agent = tmp_path / "fake_batch_agent.py"
    agent_log = tmp_path / "batch_agent_calls.jsonl"
    batch_agent.write_text(
        """#!/usr/bin/env python3
import json, os, re, sys

prompt = sys.argv[-1]
log_file = os.environ.get("FAKE_BATCH_LOG")
if log_file:
    with open(log_file, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"prompt_len": len(prompt)}) + "\\n")

m_nonce = re.search(r"<<<RISPOSTA-([0-9a-f]+)-ID>>>", prompt)
m_ids = re.search(r"(?:Expected IDs|ID attesi):\\s*(.+)", prompt)
if m_nonce and m_ids:
    nonce = m_nonce.group(1)
    ids = [x.strip() for x in m_ids.group(1).split(",") if x.strip()]
    skip_id = os.environ.get("FAKE_BATCH_SKIP_ID", "")
    for item_id in ids:
        if item_id == skip_id:
            continue
        print(f"<<<RISPOSTA-{nonce}-{item_id}>>>")
        print(f"Risposta per {item_id}")
        print(f"<<<FINE-RISPOSTA-{nonce}-{item_id}>>>")
else:
    print("Risposta singola di recupero")
""",
        encoding="utf-8",
    )
    os.chmod(batch_agent, 0o700)
    for prov in cfg["fornitori"].values():
        prov["comando"] = [sys.executable, str(batch_agent), "{prompt}"]
    write_config(isolated_env["config_path"], cfg)
    monkeypatch.setenv("FAKE_BATCH_LOG", str(agent_log))

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    batch_file = tmp_path / "tasks.jsonl"
    out1 = tmp_path / "r1.md"
    out2 = tmp_path / "r2.md"
    out3 = tmp_path / "r3.md"
    batch_file.write_text(
        "\n".join([
            json.dumps({"id": "t1", "compito": "Classifica testo 1", "out": str(out1)}),
            json.dumps({"id": "t2", "compito": "Classifica testo 2", "out": str(out2)}),
            json.dumps({"id": "t3", "compito": "Classifica testo 3", "out": str(out3)}),
        ]) + "\n",
        encoding="utf-8",
    )

    rc = R.main([
        "run", "--batch", str(batch_file),
        "--category", "serie",
        "--rubric", "1,1,1",
        "--cwd", str(work_dir),
    ])
    assert rc == 0
    # Only 1 batched agent call for all 3 tasks!
    assert len(_read_agent_calls(agent_log)) == 1
    assert out1.read_text(encoding="utf-8").strip() == "Risposta per t1"
    assert out2.read_text(encoding="utf-8").strip() == "Risposta per t2"
    assert out3.read_text(encoding="utf-8").strip() == "Risposta per t3"

    # Now test failed separation for t2 -> falls back to single execution ONLY for t2
    R.main(["cache", "clear"])
    agent_log.unlink()
    for p in (out1, out2, out3):
        p.unlink()
    monkeypatch.setenv("FAKE_BATCH_SKIP_ID", "t2")

    rc2 = R.main([
        "run", "--batch", str(batch_file),
        "--category", "serie",
        "--rubric", "1,1,1",
        "--cwd", str(work_dir),
    ])
    assert rc2 == 0
    # 1 batch call + 1 single fallback call for t2 = 2 calls total
    assert len(_read_agent_calls(agent_log)) == 2
    assert out1.read_text(encoding="utf-8").strip() == "Risposta per t1"
    assert out2.read_text(encoding="utf-8").strip() == "Risposta singola di recupero"
    assert out3.read_text(encoding="utf-8").strip() == "Risposta per t3"
