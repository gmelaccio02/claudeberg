"""Tests for Spec 19/12/2026: Qwen cleanup, automatic input trimming, batch sampling."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

from conftest import write_config


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _make_custom_agent(tmp_path: Path, name: str, body: str) -> Path:
    script = tmp_path / name
    script.write_text(body, encoding="utf-8")
    os.chmod(script, 0o700)
    return script


# ---------------------------------------------------------------- 1. Qwen cleanup
def test_pulisci_risposta_qwen_unit(isolated_env):
    R = isolated_env["regista"]

    # Combined preamble + outer fenced block + trailing RIASSUNTO + trailing whitespace
    raw = (
        "Here is the revised paragraph:\n\n"
        "```markdown\n"
        "Prima riga pulita.\n"
        "Seconda riga pulita.\n"
        "```\n\n"
        "## RIASSUNTO:\n"
        "- fatto tutto\n   "
    )
    assert R.pulisci_risposta_qwen(raw) == "Prima riga pulita.\nSeconda riga pulita."

    # Italian preamble followed by blank line
    raw_it = "Ecco il testo richiesto:\n\nSolo il contenuto.   \n\n**RIASSUNTO:**\n- ok\n"
    assert R.pulisci_risposta_qwen(raw_it) == "Solo il contenuto."

    # Preamble NOT followed by blank line is preserved
    no_blank = "Here is the list:\n- item 1\n- item 2"
    assert R.pulisci_risposta_qwen(no_blank) == no_blank

    # Multiple fenced blocks are NOT unwrapped
    multi = "```python\na = 1\n```\n\n```python\nb = 2\n```"
    assert R.pulisci_risposta_qwen(multi) == multi

    # Cleaning must never return an empty string (keep original if emptied)
    only_summary = "RIASSUNTO:\n- solo questo"
    assert R.pulisci_risposta_qwen(only_summary) == only_summary
    empty_fence = "```\n   \n```"
    assert R.pulisci_risposta_qwen(empty_fence) == empty_fence

    # Already clean text stays identical
    clean = "Testo gia' pulito."
    assert R.pulisci_risposta_qwen(clean) == clean


def test_qwen_cleanup_single_and_log_flag(isolated_env, monkeypatch, tmp_path):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]

    agent = _make_custom_agent(
        tmp_path,
        "fake_qwen_clean.py",
        """#!/usr/bin/env python3
print("Ecco il testo:\\n\\n```markdown\\nTesto pulito finale.\\n```\\n\\nRIASSUNTO:\\n- eseguito\\n")
""",
    )
    for prov in cfg["fornitori"].values():
        prov["comando"] = [sys.executable, str(agent), "--model", "{modello}", "{prompt}"]
    write_config(isolated_env["config_path"], cfg)

    work_dir = tmp_path / "work"
    work_dir.mkdir()

    # 1) Local Qwen + text-only prompt -> cleaned + "pulita": true in registro
    out_clean = tmp_path / "out_clean.md"
    rc = R.main([
        "run", "Rewrite the paragraph. Reply with text only.",
        "--model", "qwen-locale",
        "--cwd", str(work_dir),
        "--out", str(out_clean),
        "--no-cache",
    ])
    assert rc == 0
    assert out_clean.read_text(encoding="utf-8") == "Testo pulito finale."
    reg = _read_jsonl(isolated_env["data_dir"] / "registro.jsonl")
    assert reg[-1]["fornitore"] == "locale-qwen"
    assert reg[-1].get("pulita") is True

    # 2) Local Qwen WITHOUT text-only phrase -> untouched + no "pulita" flag
    out_raw = tmp_path / "out_raw.md"
    rc2 = R.main([
        "run", "Analizza questo argomento in dettaglio.",
        "--model", "qwen-locale",
        "--cwd", str(work_dir),
        "--out", str(out_raw),
        "--no-cache",
    ])
    assert rc2 == 0
    assert "RIASSUNTO:" in out_raw.read_text(encoding="utf-8")
    reg2 = _read_jsonl(isolated_env["data_dir"] / "registro.jsonl")
    assert not reg2[-1].get("pulita")

    # 3) Non-Qwen provider WITH text-only phrase -> untouched
    out_cloud = tmp_path / "out_cloud.md"
    rc3 = R.main([
        "run", "Reply with text only.",
        "--model", "gemini-hydrogen",
        "--effort", "medium",
        "--cwd", str(work_dir),
        "--out", str(out_cloud),
        "--no-cache",
    ])
    assert rc3 == 0
    assert "RIASSUNTO:" in out_cloud.read_text(encoding="utf-8")
    reg3 = _read_jsonl(isolated_env["data_dir"] / "registro.jsonl")
    assert not reg3[-1].get("pulita")


def test_qwen_cleanup_batch(isolated_env, tmp_path):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]

    agent = _make_custom_agent(
        tmp_path,
        "fake_qwen_batch_clean.py",
        """#!/usr/bin/env python3
import re, sys
prompt = sys.argv[-1]
m_nonce = re.search(r"<<<RISPOSTA-([0-9a-f]+)-ID>>>", prompt)
m_ids = re.search(r"(?:Expected IDs|ID attesi):\\s*(.+)", prompt)
if m_nonce and m_ids:
    nonce = m_nonce.group(1)
    for item_id in [x.strip() for x in m_ids.group(1).split(",") if x.strip()]:
        print(f"<<<RISPOSTA-{nonce}-{item_id}>>>")
        print(f"Here is {item_id}:\\n\\n```text\\nPulito {item_id}\\n```\\n\\nRIASSUNTO:\\n- ok")
        print(f"<<<FINE-RISPOSTA-{nonce}-{item_id}>>>")
""",
    )
    for prov in cfg["fornitori"].values():
        prov["comando"] = [sys.executable, str(agent), "{prompt}"]
    write_config(isolated_env["config_path"], cfg)

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    o1, o2 = tmp_path / "b1.md", tmp_path / "b2.md"
    batch_file = tmp_path / "batch_clean.jsonl"
    batch_file.write_text(
        json.dumps({"id": "a1", "compito": "Restituisci solo il testo A1", "out": str(o1)}) + "\n"
        + json.dumps({"id": "a2", "compito": "Restituisci solo il testo A2", "out": str(o2)}) + "\n",
        encoding="utf-8",
    )

    rc = R.main([
        "run", "--batch", str(batch_file),
        "--category", "serie",
        "--model", "qwen-locale",
        "--cwd", str(work_dir),
        "--no-cache",
    ])
    assert rc == 0
    assert o1.read_text(encoding="utf-8") == "Pulito a1"
    assert o2.read_text(encoding="utf-8") == "Pulito a2"
    reg = _read_jsonl(isolated_env["data_dir"] / "registro.jsonl")
    assert any(v.get("pulita") is True for v in reg)


# ---------------------------------------------------------------- 2. Input trimming
def test_taglia_input_unit_single_and_priority(isolated_env, tmp_path):
    R = isolated_env["regista"]

    # Small file: no trimming
    small = tmp_path / "small.txt"
    small.write_text(" ".join(f"w{i}" for i in range(100)), encoding="utf-8")
    paths_s, info_s = R.taglia_input([str(small)], 500)
    assert paths_s == [str(small)]
    assert info_s["tagliato"] is False

    # Single oversized file: head + marker + tail, <= limite_token
    big = tmp_path / "big.txt"
    big_words = [f"tok{i}" for i in range(2000)]
    big.write_text(" ".join(big_words), encoding="utf-8")
    paths_b, info_b = R.taglia_input([str(big)], 700)
    try:
        assert info_b["tagliato"] is True
        assert info_b["token_dopo"] <= 700
        assert paths_b[0] != str(big)
        trimmed_txt = Path(paths_b[0]).read_text(encoding="utf-8")
        assert trimmed_txt.startswith("tok0 tok1")
        assert "tok1999" in trimmed_txt
        assert re.search(r"\[\.\.\. \d+ words omitted by regista \.\.\.\]", trimmed_txt)
        assert int(round(len(trimmed_txt.split()) * 1.4)) <= 700
    finally:
        if info_b.get("temp_dir"):
            shutil.rmtree(info_b["temp_dir"], ignore_errors=True)

    # Multi-file priority case 1: main fits, secondary files trimmed first (main untouched!)
    main_f = tmp_path / "main.txt"
    aux1 = tmp_path / "aux1.txt"
    aux2 = tmp_path / "aux2.txt"
    main_f.write_text(" ".join(f"m{i}" for i in range(300)), encoding="utf-8")
    aux1.write_text(" ".join(f"a{i}" for i in range(1000)), encoding="utf-8")
    aux2.write_text(" ".join(f"b{i}" for i in range(1000)), encoding="utf-8")
    paths_m, info_m = R.taglia_input([str(main_f), str(aux1), str(aux2)], 700)
    try:
        assert info_m["tagliato"] is True
        assert info_m["token_dopo"] <= 700
        assert paths_m[0] == str(main_f)  # main document untouched!
        assert info_m["per_file"][0]["tagliato"] is False
        assert info_m["per_file"][1]["tagliato"] is True
        assert info_m["per_file"][2]["tagliato"] is True
    finally:
        if info_m.get("temp_dir"):
            shutil.rmtree(info_m["temp_dir"], ignore_errors=True)

    # Multi-file priority case 2: main itself exceeds budget -> main trimmed LEAST (higher retention ratio)
    main_huge = tmp_path / "main_huge.txt"
    main_huge.write_text(" ".join(f"M{i}" for i in range(1500)), encoding="utf-8")
    paths_h, info_h = R.taglia_input([str(main_huge), str(aux1)], 700)
    try:
        assert info_h["tagliato"] is True
        assert info_h["token_dopo"] <= 700
        pf0, pf1 = info_h["per_file"][0], info_h["per_file"][1]
        ratio0 = pf0["parole_dopo"] / pf0["parole_prima"]
        ratio1 = pf1["parole_dopo"] / pf1["parole_prima"]
        assert ratio0 > ratio1
    finally:
        if info_h.get("temp_dir"):
            shutil.rmtree(info_h["temp_dir"], ignore_errors=True)


def test_qwen_auto_trim_router_and_no_trimming_fallback(isolated_env, monkeypatch, tmp_path, capsys):
    R = isolated_env["regista"]

    agent_log = tmp_path / "trim_agent.jsonl"
    monkeypatch.setenv("FAKE_AGENT_LOG", str(agent_log))

    work_dir = tmp_path / "work"
    work_dir.mkdir()

    # Create a file exceeding 60% of qwen-locale's 20K context (~14K-16K tokens)
    big_doc = tmp_path / "paper.md"
    big_doc.write_text(" ".join(f"word{i}" for i in range(9500)), encoding="utf-8")

    # 1) Forced local Qwen: automatically trims instead of refusing with 'nessun modello adatto'
    out1 = tmp_path / "out_trim_qwen.md"
    rc1 = R.main([
        "run", "Summarize the main findings.",
        "--model", "qwen-locale",
        "--input", str(big_doc),
        "--cwd", str(work_dir),
        "--out", str(out1),
        "--no-cache",
    ])
    captured1 = capsys.readouterr().out
    assert rc1 == 0, captured1
    m_taglio = re.search(r"taglio:\s*(\d+)%→(\d+)%\s*\(file paper\.md\)", captured1)
    assert m_taglio is not None, f"Missing taglio note in stdout:\n{captured1}"
    assert int(m_taglio.group(1)) > 60
    assert int(m_taglio.group(2)) <= 55
    calls1 = _read_jsonl(agent_log)
    assert len(calls1) == 1
    assert "words omitted by regista" in calls1[0]["prompt"]

    # 2) Routed task WITH "no trimming": must NOT trim, falls back to cloud model with full text
    out2 = tmp_path / "out_notrim_en.md"
    rc2 = R.main([
        "run", "Summarize everything with no trimming please.",
        "--category", "sintesi",
        "--rubric", "0,0,0",
        "--input", str(big_doc),
        "--cwd", str(work_dir),
        "--out", str(out2),
        "--no-cache",
    ])
    captured2 = capsys.readouterr().out
    assert rc2 == 0, captured2
    assert "taglio:" not in captured2
    calls2 = _read_jsonl(agent_log)
    assert len(calls2) == 2
    assert calls2[1]["model"] != "basso"
    assert "words omitted by regista" not in calls2[1]["prompt"]
    assert "word4750" in calls2[1]["prompt"]  # middle of document intact

    # 3) Routed task WITH "non tagliare": also falls back without trimming
    out3 = tmp_path / "out_notrim_it.md"
    rc3 = R.main([
        "run", "Riassumi tutto ma non tagliare il documento.",
        "--category", "sintesi",
        "--rubric", "0,0,0",
        "--input", str(big_doc),
        "--cwd", str(work_dir),
        "--out", str(out3),
        "--no-cache",
    ])
    captured3 = capsys.readouterr().out
    assert rc3 == 0, captured3
    assert "taglio:" not in captured3
    calls3 = _read_jsonl(agent_log)
    assert len(calls3) == 3
    assert "words omitted by regista" not in calls3[2]["prompt"]


# ---------------------------------------------------------------- 3. Batch sampling (--campione)
def _install_batch_and_verifier_agent(isolated_env, tmp_path: Path):
    cfg = isolated_env["cfg"]
    agent = _make_custom_agent(
        tmp_path,
        "fake_batch_verifier.py",
        """#!/usr/bin/env python3
import argparse, json, os, re, sys

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="m")
ap.add_argument("--effort", default="")
ap.add_argument("prompt", nargs="?", default="")
args = ap.parse_args()
prompt = args.prompt

log_path = os.environ.get("FAKE_BV_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        rec = {"model": args.model, "effort": args.effort, "is_verifier": "Score this answer 1-5" in prompt}
        fh.write(json.dumps(rec) + "\\n")

if "Score this answer 1-5" in prompt:
    score = os.environ.get("FAKE_VERIFIER_SCORE", "4")
    errors = os.environ.get("FAKE_VERIFIER_ERRORS", "none")
    print(f"SCORE: {score}\\nERRORS: {errors}")
    raise SystemExit(0)

m_nonce = re.search(r"<<<RISPOSTA-([0-9a-f]+)-ID>>>", prompt)
m_ids = re.search(r"(?:Expected IDs|ID attesi):\\s*(.+)", prompt)
if m_nonce and m_ids:
    nonce = m_nonce.group(1)
    for item_id in [x.strip() for x in m_ids.group(1).split(",") if x.strip()]:
        print(f"<<<RISPOSTA-{nonce}-{item_id}>>>")
        print(f"risposta {args.model} per {item_id}")
        print(f"<<<FINE-RISPOSTA-{nonce}-{item_id}>>>")
else:
    print(f"risposta singola {args.model}")
""",
    )
    for prov in cfg["fornitori"].values():
        prov["comando"] = [
            sys.executable, str(agent),
            "--model", "{modello}", "--effort", "{effort}", "{prompt}",
        ]
    write_config(isolated_env["config_path"], cfg)


def test_batch_campione_pass_and_deterministic_seed(isolated_env, monkeypatch, tmp_path, capsys):
    R = isolated_env["regista"]
    _install_batch_and_verifier_agent(isolated_env, tmp_path)

    log_path = tmp_path / "bv_pass.jsonl"
    monkeypatch.setenv("FAKE_BV_LOG", str(log_path))
    monkeypatch.setenv("FAKE_VERIFIER_SCORE", "4")
    monkeypatch.setenv("FAKE_VERIFIER_ERRORS", "none")

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    batch_file = tmp_path / "lotto_seed.jsonl"
    rows = [
        {"id": f"item{i}", "compito": f"Classifica elemento {i}", "out": str(tmp_path / f"o{i}.md")}
        for i in range(1, 7)
    ]
    batch_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rc1 = R.main([
        "run", "--batch", str(batch_file),
        "--category", "serie",
        "--rubric", "1,1,1",
        "--cwd", str(work_dir),
        "--campione", "3",
        "--no-cache",
    ])
    out1 = capsys.readouterr().out
    assert rc1 == 0
    assert "CAMPIONE: n=2, media=4.00, scarse=0.0% → SUPERATO" in out1

    report_path = Path(str(batch_file) + ".campione.json")
    assert report_path.exists()
    rep1 = json.loads(report_path.read_text(encoding="utf-8"))
    assert rep1["n"] == 2
    assert rep1["media"] == 4.0
    assert rep1["esito"] == "SUPERATO"
    assert rep1["verificatore"] == "gemini-hydrogen:medium"
    ids1 = [v["id"] for v in rep1["voci"]]
    assert len(ids1) == 2

    # Second run with same batch filename must pick the exact same sampled IDs
    rc2 = R.main([
        "run", "--batch", str(batch_file),
        "--category", "serie",
        "--rubric", "1,1,1",
        "--cwd", str(work_dir),
        "--campione", "3",
        "--no-cache",
    ])
    capsys.readouterr()
    assert rc2 == 0
    rep2 = json.loads(report_path.read_text(encoding="utf-8"))
    assert [v["id"] for v in rep2["voci"]] == ids1


def test_batch_campione_fail_exit_6(isolated_env, monkeypatch, tmp_path, capsys):
    R = isolated_env["regista"]
    _install_batch_and_verifier_agent(isolated_env, tmp_path)

    monkeypatch.setenv("FAKE_VERIFIER_SCORE", "2")
    monkeypatch.setenv("FAKE_VERIFIER_ERRORS", "incomplete extraction")

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    batch_file = tmp_path / "lotto_fail.jsonl"
    rows = [
        {"id": f"f{i}", "compito": f"Estrai dati {i}", "out": str(tmp_path / f"f{i}.md")}
        for i in range(1, 5)
    ]
    batch_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rc = R.main([
        "run", "--batch", str(batch_file),
        "--category", "serie",
        "--rubric", "1,1,1",
        "--cwd", str(work_dir),
        "--campione", "2",
        "--soglia-media", "3",
        "--soglia-scarse", "0.25",
        "--no-cache",
    ])
    out = capsys.readouterr().out
    assert rc == 6
    assert "CAMPIONE: n=2, media=2.00, scarse=100.0% → FALLITO" in out
    rep = json.loads(Path(str(batch_file) + ".campione.json").read_text(encoding="utf-8"))
    assert rep["esito"] == "FALLITO"
    assert rep["rifatto"] is False


def test_batch_campione_fail_rifai_se_fallisce(isolated_env, monkeypatch, tmp_path, capsys):
    R = isolated_env["regista"]
    _install_batch_and_verifier_agent(isolated_env, tmp_path)

    log_path = tmp_path / "bv_rifai.jsonl"
    monkeypatch.setenv("FAKE_BV_LOG", str(log_path))
    monkeypatch.setenv("FAKE_VERIFIER_SCORE", "1")
    monkeypatch.setenv("FAKE_VERIFIER_ERRORS", "wrong output")

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    batch_file = tmp_path / "lotto_rifai.jsonl"
    outs = [tmp_path / f"r{i}.md" for i in range(1, 4)]
    rows = [
        {"id": f"r{i}", "compito": f"Classifica {i}", "out": str(outs[i - 1])}
        for i in range(1, 4)
    ]
    batch_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rc = R.main([
        "run", "--batch", str(batch_file),
        "--category", "serie",
        "--model", "qwen-locale",
        "--cwd", str(work_dir),
        "--campione", "3",
        "--verificatore", "gemini-hydrogen:medium",
        "--rifai-se-fallisce",
        "--no-cache",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert "CAMPIONE: n=1, media=1.00, scarse=100.0% → FALLITO" in out

    # Every item must have its previous Qwen output saved in <out>.prima
    # and its <out> overwritten with the verifier model's output
    for i, o in enumerate(outs, start=1):
        prima = Path(str(o) + ".prima")
        assert prima.exists(), f"Missing backup {prima}"
        assert f"per r{i}" in prima.read_text(encoding="utf-8")
        assert "gemini-4-hydrogen-medium" in o.read_text(encoding="utf-8")

    rep = json.loads(Path(str(batch_file) + ".campione.json").read_text(encoding="utf-8"))
    assert rep["esito"] == "FALLITO"
    assert rep["rifatto"] is True
    assert rep["rifatto_ok"] == 3
    assert rep["rifatto_falliti"] == 0
