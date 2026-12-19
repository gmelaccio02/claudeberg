import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import bench  # noqa: E402
import estensioni as X  # noqa: E402
import regista as R  # noqa: E402


def _base_cfg(tmp_path: Path) -> dict:
    with open(REPO_ROOT / "config.example.json", encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg["cartella_dati"] = str(tmp_path / "dati")
    cfg.setdefault("esecuzione", {})["cartella_dati"] = cfg["cartella_dati"]
    Path(cfg["cartella_dati"]).mkdir(parents=True, exist_ok=True)
    return cfg


def test_pianifica_reads_q_braccio_with_fallback_to_q(tmp_path, monkeypatch):
    cfg = _base_cfg(tmp_path)
    # CI runners have no provider CLIs (agy, codex): pretend they are installed
    monkeypatch.setattr(R.PLAT, "trova_comando", lambda exe: "/usr/bin/" + exe)
    cfg["instradamento"]["capacita"]["gemini-hydrogen"]["q"] = {"codice": 0.70}
    cfg["instradamento"]["capacita"]["gemini-hydrogen"]["q_braccio"] = {
        "low": {"codice": 0.91},
    }
    stato = {"fornitori": {}}
    piano = X.pianifica(R, cfg, stato, categoria="codice", difficolta="facile", rubrica=(1, 1, 1))
    by_arm = {c["chiave"]: c for c in piano["candidati"]}
    assert by_arm["gemini-hydrogen:low"]["p0"] == pytest.approx(0.91, abs=1e-4)
    # Fallback al profilo per altro effort (medium)
    if "gemini-hydrogen:medium" in by_arm:
        assert by_arm["gemini-hydrogen:medium"]["p0"] == pytest.approx(0.70, abs=1e-4)


def test_statistiche_fuses_preferenze_jsonl(tmp_path, monkeypatch):
    cfg = _base_cfg(tmp_path)
    monkeypatch.setattr(R, "cartella_dati", lambda c: str(tmp_path / "dati"))
    pref_path = Path(cfg["cartella_dati"]) / "preferenze.jsonl"
    entry = {
        "quando": "2026-12-18T10:00:00Z",
        "compito": "codice/demo",
        "categoria": "codice",
        "macro": "codice",
        "difficolta": "facile",
        "braccio_a": "gemini-hydrogen:low",
        "braccio_b": "gemini-neon:high",
        "vincitore": "a",
        "giudice": "sonnet-agy:low",
        "ordine_scambiato": False,
        "check_a": True,
        "check_b": True,
    }
    pref_path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    st = X.statistiche(R, cfg)
    g = st["qualita"].get(("gemini-hydrogen:low", "codice", "facile"))
    assert g is not None
    assert g["pos"] == pytest.approx(0.75, abs=1e-6)
    assert g["n"] == 1


def test_pairwise_uses_cross_family_judge_and_writes_preferenze(tmp_path, monkeypatch):
    cfg = _base_cfg(tmp_path)
    monkeypatch.setattr(R, "cartella_dati", lambda c: str(tmp_path / "dati"))
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    # Verifica che il giudice scelto sia di famiglia diversa da entrambi i bracci
    arm_a = {"profile": "gpt-6-luna", "effort": "low", "provider": "codex"}
    arm_b = {"profile": "gemini-neon", "effort": "high", "provider": "agy-gemini"}
    judge = bench._select_pairwise_judge(cfg, X, arm_a, arm_b)
    assert judge is not None
    assert X.famiglia(cfg, judge["pid"]) not in (
        X.famiglia(cfg, arm_a["profile"]),
        X.famiglia(cfg, arm_b["profile"]),
    )

    # Fake execution: nessun modello reale chiamato
    def fake_run_arm(regista_mod, c, cp, arm, task, idx, supports_note):
        return {"passed": True, "text": f"risposta {arm['profile']}"}

    class FakeProc:
        returncode = 0
        stdout = "1\n"

    monkeypatch.setattr(bench, "_run_arm_for_pairwise", fake_run_arm)
    monkeypatch.setattr(bench.subprocess, "run", lambda *a, **kw: FakeProc())

    tasks = [{
        "name": "t1",
        "nome": "t1",
        "categoria": "codice",
        "difficolta": "facile",
        "strumenti": False,
        "timeout_s": 30,
        "prompt": "Scrivi ciao",
        "dir": tmp_path,
        "check": None,
    }]
    arms = [arm_a, arm_b]
    args = bench.build_parser().parse_args(["--pairwise", "--samples", "1"])
    rc = bench.run_pairwise(R, X, cfg, cfg_path, tasks, arms, args)
    assert rc == 0
    pref_path = Path(cfg["cartella_dati"]) / "preferenze.jsonl"
    assert pref_path.exists()
    lines = [json.loads(riga) for riga in pref_path.read_text(encoding="utf-8").splitlines() if riga.strip()]
    assert len(lines) == 1
    assert lines[0]["vincitore"] in ("a", "b", "pareggio")
    assert X.famiglia(cfg, lines[0]["giudice"].split(":")[0]) not in (
        X.famiglia(cfg, "gpt-6-luna"),
        X.famiglia(cfg, "gemini-neon"),
    )


def test_stato_reminds_after_7_days_and_no_auto_calls(tmp_path, monkeypatch, capsys):
    cfg = _base_cfg(tmp_path)
    pref_path = Path(cfg["cartella_dati"]) / "preferenze.jsonl"
    pref_path.write_text("{}\n", encoding="utf-8")
    old_t = time.time() - 8 * 86400
    os.utime(pref_path, (old_t, old_t))

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("REGISTA_CONFIG", str(cfg_path))
    monkeypatch.setattr(R, "CONFIG", str(cfg_path))
    monkeypatch.setattr(R, "aggiorna_quote", lambda *a, **kw: {"fornitori": {}})

    # Nessuna chiamata a subprocess/modelli deve avvenire in stato
    monkeypatch.setattr(R.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no subprocess")))

    rc = R.cmd_stato(type("Args", (), {"json": False})())
    assert rc == 0
    out = capsys.readouterr().out
    assert "bench --pairwise" in out


def test_parse_pairwise_verdict_formats():
    assert bench._parse_pairwise_verdict("PAREGGIO") == "pareggio"
    assert bench._parse_pairwise_verdict("Risposta 2") == "2"
    assert bench._parse_pairwise_verdict("Preferisco la risposta 1 perche' e' completa") == "1"
    assert bench._parse_pairwise_verdict("nessuna preferenza chiara") is None
