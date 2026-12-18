"""Tests for B1 (direct qwen-locale logging), B2 (REGISTA_RISPOSTA / tools optional), B3 (exam category guard)."""
import importlib
import json
import os
import sys
from pathlib import Path

from conftest import build_test_config, write_config


def test_b1_qwen_diretto_registra_ed_escluso_da_gate(isolated_env, monkeypatch, capsys):
    cfg = isolated_env["cfg"]
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]

    qwen = importlib.import_module("qwen_locale")
    monkeypatch.setattr(qwen, "cfg_locale", lambda: (cfg, cfg["locale"]))
    monkeypatch.setattr(qwen, "avvia_server", lambda c, L, forza=False, livello="basso": (True, "ok"))
    monkeypatch.setattr(qwen, "modello_corrente", lambda c: str(cfg["locale"]["modello"]))

    def fake_chiedi(c, L, testo, livello, sistema, uso_out=None):
        if isinstance(uso_out, dict):
            uso_out.update({"prompt_tokens": 120, "completion_tokens": 45})
        return "risposta locale"

    monkeypatch.setattr(qwen, "chiedi", fake_chiedi)

    rc = qwen.main(["riassumi questo testo", "--livello", "basso"])
    assert rc == 0

    reg_path = Path(isolated_env["data_dir"]) / "registro.jsonl"
    voci = [json.loads(r) for r in reg_path.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert len(voci) == 1
    v = voci[0]
    assert v["fornitore"] == "locale-qwen"
    assert v["diretta"] is True
    assert v["categoria"] == "diretta"
    assert v["esito"] == "ok"
    assert v["livello"] == "basso"
    assert v["uso"] == {"input": 120, "output": 45}

    # Esclusa dal gate P7 e dalla finestra delle 30 deleghe
    st = X.statistiche(R, cfg)
    assert st["gate"]["totale"] == 0

    # Inclusa in regista bilancio
    out = R.esporta_bilancio(cfg, 7, "json")
    assert "locale-qwen" in out


def test_b2_qwen_ammesso_con_verifica_su_testo_e_regista_risposta(isolated_env, tmp_path, monkeypatch):
    cfg = isolated_env["cfg"]
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    monkeypatch.setattr(R, "disponibile", lambda c, f, s, m=None: (True, "ok"))
    stato = R.aggiorna_quote(cfg)

    cfg["instradamento"].setdefault("macro_categorie", {})["testi"] = "testi"
    rub = (0, 0, 0)
    # Categoria di testo con --verifica e --input: strumenti NON richiesti (Qwen ammesso)
    piano_ok = X.pianifica(
        R, cfg, stato, categoria="testi", rubrica=rub, controllo="script",
        compito="Riassumi il documento", con_input=True,
    )
    assert piano_ok["requisiti"]["strumenti"] is False

    # Se il compito chiede di scrivere file, gli strumenti tornano obbligatori -> qwen escluso
    piano_no = X.pianifica(
        R, cfg, stato, categoria="testi", rubrica=rub, controllo="script",
        compito="Scrivi il riassunto nel file /tmp/out.md", con_input=True,
    )
    assert piano_no["requisiti"]["strumenti"] is True

    # REGISTA_RISPOSTA passato all'ambiente di esegui_verifica
    risp_file = tmp_path / "risposta.md"
    risp_file.write_text("contenuto", encoding="utf-8")
    ok, dett = X.esegui_verifica(
        "%s -c \"import os,sys; sys.exit(0 if os.environ.get('REGISTA_RISPOSTA')==%r else 1)\""
        % (sys.executable, str(risp_file)),
        str(tmp_path),
        10,
        risposta_path=str(risp_file),
    )
    assert ok, dett


def test_b3_coerenza_categoria_esami_e_categoria_fissa(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    cfg = build_test_config(tmp_path)
    cfg_path = write_config(tmp_path / "config.json", cfg)
    monkeypatch.setenv("REGISTA_CONFIG", str(cfg_path))
    monkeypatch.setenv("REGISTA_LANG", "it")

    R = importlib.import_module("regista")
    X = importlib.import_module("estensioni")
    monkeypatch.setattr(R, "CONFIG", str(cfg_path))

    # 1) serie + quiz -> override a esami
    cat, avv = X.controlla_coerenza_categoria(cfg, "serie", "Esegui il compito in BRIEF.md", ["quiz.json"])
    assert cat == "esami"
    assert avv is not None

    # 2) --categoria-fissa mantiene serie
    cat_f, avv_f = X.controlla_coerenza_categoria(cfg, "serie", "Esegui il quiz", [], fissa=True)
    assert cat_f == "serie"
    assert avv_f is None
