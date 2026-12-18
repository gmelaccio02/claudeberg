"""Tests for Function 8: offline router evaluation in `regista report` / `bilancio`."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
from pathlib import Path

import pytest


def _now_iso(offset_hours: float = 0.0) -> str:
    ts = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=offset_hours)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_log(data_dir: Path, entries: list[dict]) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "registro.jsonl"
    path.write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + ("\n" if entries else ""),
        encoding="utf-8",
    )
    return path


def test_tutti_su_baseline_forte_risparmio_zero(isolated_env):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]

    # 3 deleghe tutte su gemini-neon:high (peso 1.0, base_lambda 1.0), lambda effettivo 1.5
    # Ogni delega: input 10000, output 9000 -> T_eq = (9000 + 0.1*10000)/1000 = 10.0
    # C_obs per delega = 1.5 * 1.0 * 10.0 = 15.0 -> totale = 45.0
    # C_obs_base per delega = 1.0 * 1.0 * 10.0 = 10.0 -> totale = 30.0
    entries = []
    for i in range(3):
        entries.append({
            "quando": _now_iso(i + 1),
            "id": f"strong-{i}",
            "fornitore": "agy-gemini",
            "livello": "gemini-4-neon-high",
            "braccio": "gemini-neon:high",
            "modello": "gemini-4-neon-high",
            "effort": "high",
            "categoria": "codice",
            "macro": "codice",
            "difficolta": "media",
            "ruolo": "normale",
            "controllo": "script",
            "esito": "ok",
            "esito_qualita": "ok",
            "forzato": False,
            "lambda": 1.5,
            "q_stimata": 0.93,
            "uso": {"input": 10000, "output": 9000},
            "durata_s": 20.0,
        })
    _write_log(isolated_env["data_dir"], entries)

    b = X.calcola_bilancio(R, cfg, giorni=7)
    cmp_d = b["confronto_router"]
    assert cmp_d["baseline_forte_effettiva"] == "gemini-neon:high"
    assert cmp_d["deleghe_confrontate"] == 3
    assert cmp_d["deleghe_osservate_su_forte"] == 3
    assert cmp_d["bassa_significativita"] is True  # 3 < 10

    rg = cmp_d["righe"]
    assert rg["router"]["costo_quota"] == pytest.approx(45.0, abs=1e-6)
    assert rg["forte"]["costo_quota"] == pytest.approx(45.0, abs=1e-6)
    assert rg["router"]["costo_quota_base"] == pytest.approx(30.0, abs=1e-6)
    assert rg["forte"]["costo_quota_base"] == pytest.approx(30.0, abs=1e-6)
    assert rg["router"]["risparmio_vs_forte_pct"] == 0.0
    assert rg["router"]["risparmio_vs_forte_base_pct"] == 0.0
    assert rg["router"]["successo"] == 1.0
    assert rg["forte"]["successo"] == 1.0


def test_numeri_attesi_calcolati_a_mano_su_registro_sintetico(isolated_env):
    """Verifica a mano C_obs, C_obs_base, C_forte, risparmio, PGR, cascata+verificatore e APGR-Q."""
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]

    # Riduciamo il pool di bracci a 2 soli bracci chiari per un calcolo a mano esatto:
    # - gemini-hydrogen:low (agy-gemini, peso 0.5, base_lambda 1.0, token_iniziali_k 30*0.6=18.0 -> impostiamo 20.0)
    #   codice punteggio 4 + delta(-0.5) = 3.5; media soglia 4 -> m=-0.5 -> p0 = 0.75
    # - gemini-neon:high (agy-gemini, peso 1.0, base_lambda 1.0, token_iniziali_k 40.0)
    #   codice punteggio 5 + delta(+0.5) = 5.5; media soglia 4 -> m=+1.5 -> p0 = 0.93
    cfg["instradamento"]["bracci"] = {
        "gemini-hydrogen": ["low"],
        "gemini-neon": ["high"],
    }
    # Impostiamo token_iniziali_k = 10.0 / 20.0 (stesso rapporto 2:1 delle mediane empiriche)
    # e campioni_min = 1 cosi' _stima() usa direttamente le mediane empiriche:
    # - gemini-hydrogen:low -> mediana([10, 4, 10]) = 10.0
    # - gemini-neon:high    -> mediana([20]) = 20.0
    # Rapporto esatto S_forte / S_hydro = 20.0 / 10.0 = 2.0
    cfg["instradamento"]["costo"]["token_iniziali_k"] = {
        "gemini-hydrogen:low": 10.0,
        "gemini-neon:high": 20.0,
    }
    cfg["instradamento"]["costo"]["campioni_min"] = 1

    # 2 deleghe valutate (entrambe codice/media, P7 spento -> q_beta = p0: hydro=0.75, neon=0.93):
    # Delega 1 (d1): eseguita su gemini-hydrogen:low, ok, qualita' ok, lambda=2.0
    #   uso: input=0, output=10000 -> T_eq = 10.0
    #   C_obs(d1) = 2.0 * 0.5 * 10.0 = 10.0; C_obs_base(d1) = 1.0 * 0.5 * 10.0 = 5.0
    #   Controfattuale forte (neon:high): T_hat = 10.0 * (40.0 / 20.0) = 20.0
    #   C_forte(d1) = 2.0 * 1.0 * 20.0 = 40.0; C_forte_base(d1) = 1.0 * 1.0 * 20.0 = 20.0
    #   Baseline econ: hydro:low (q=0.75 >= q_min 0.80 - 0.15 = 0.65), osservato diretto -> C_econ(d1) = 10.0, y_econ = 1.0
    #
    # Delega 2 (d2): cascata (tentativo 1 hydro:low ko + tentativo 2 neon:high ok + verificatore hydro:low)
    #   tentativo 1 (hydro:low, ko): input=0, output=4000 -> T_eq=4.0, lam=1.0 -> C=1.0*0.5*4.0 = 2.0 (base 2.0)
    #   tentativo 2 (neon:high, ok): input=0, output=20000 -> T_eq=20.0, lam=1.0 -> C=1.0*1.0*20.0 = 20.0 (base 20.0)
    #   verificatore (hydro:low): input=0, output=2000 -> T_eq=2.0, lam=1.0 -> C=1.0*0.5*2.0 = 1.0 (base 1.0)
    #   C_obs(d2) = 2.0 + 20.0 + 1.0 = 23.0; C_obs_base(d2) = 23.0
    #   Controfattuale forte (neon:high): arm_obs == neon:high -> T_hat = teq_rep = 20.0 -> C_forte(d2) = 20.0 (base 20.0)
    #   Baseline econ (hydro:low): T_hat = 20.0 * (20.0 / 40.0) = 10.0 -> C_econ(d2) = 1.0 * 0.5 * 10.0 = 5.0 (base 5.0)
    #
    # Delega 3 (d3): eseguita su gemini-neon:high (fallita qualita' ko), lam=1.0, output=20000 -> T_eq=20.0
    #   C_obs(d3) = 20.0, C_forte(d3) = 20.0, C_econ(d3) = 1.0 * 0.5 * 10.0 = 5.0
    #   y_obs(d3) = 0.0 -> router=0.0, forte=0.0 (osservato diretto), econ=0.75 (Beta)
    #
    # Nota: cambiamo d3 in ok per verificare un gap netto Q_forte > Q_econ!
    # Con d1(hydro, ok), d2(neon, ok), d3(hydro, ko):
    #   Wait: d1 su hydro ok -> y_router=1, y_forte=0.93, y_econ=1.0
    #   d2 su neon ok -> y_router=1, y_forte=1.0, y_econ=0.75
    #   d3 su hydro ko -> y_router=0, y_forte=0.93, y_econ=0.0
    #   -> Q_router = (1 + 1 + 0)/3 = 2/3 = 0.6667
    #   -> Q_forte  = (0.93 + 1.0 + 0.93)/3 = 2.86/3 = 0.953333...
    #   -> Q_econ   = (1.0 + 0.75 + 0.0)/3 = 1.75/3 = 0.583333...
    #   -> gap = (2.86 - 1.75)/3 = 1.11/3 = 0.37 >= 0.02!
    #   -> PGR = (2.0 - 1.75) / (2.86 - 1.75) = 0.25 / 1.11 = 0.225225... -> 0.2252!
    #   Controlliamo i costi con d3 su hydro:low, lam=1.0, output=10000 (T_eq=10.0):
    #   C_obs(d3) = 1.0 * 0.5 * 10.0 = 5.0 (base 5.0)
    #   C_forte(d3) = 1.0 * 1.0 * 20.0 = 20.0 (base 20.0)
    #   C_econ(d3) = 5.0 (base 5.0)
    #
    # TOTALI CALCOLATI A MANO:
    #   C_obs       = 10.0 + 23.0 + 5.0 = 38.0
    #   C_obs_base  =  5.0 + 23.0 + 5.0 = 33.0
    #   C_forte     = 40.0 + 20.0 + 20.0 = 80.0
    #   C_forte_base= 20.0 + 20.0 + 20.0 = 60.0
    #   C_econ      = 10.0 +  5.0 +  5.0 = 20.0
    #   C_econ_base =  5.0 +  5.0 +  5.0 = 15.0
    #   Risparmio router vs forte      = 100 * (1 - 38/80) = +52.5%
    #   Risparmio router vs forte base = 100 * (1 - 33/60) = +45.0%
    #   Risparmio econ vs forte        = 100 * (1 - 20/80) = +75.0%
    entries = [
        {
            "quando": _now_iso(3), "id": "d1", "fornitore": "agy-gemini",
            "braccio": "gemini-hydrogen:low", "categoria": "codice", "macro": "codice",
            "difficolta": "media", "ruolo": "normale", "controllo": "script",
            "esito": "ok", "esito_qualita": "ok", "forzato": False, "lambda": 2.0,
            "q_stimata": 0.75, "uso": {"input": 0, "output": 10000}, "durata_s": 10.0,
        },
        {
            "quando": _now_iso(2.1), "id": "d2", "fornitore": "agy-gemini",
            "braccio": "gemini-hydrogen:low", "categoria": "codice", "macro": "codice",
            "difficolta": "media", "ruolo": "normale", "controllo": "criteri",
            "esito": "ok", "esito_qualita": "ko", "forzato": False, "lambda": 1.0,
            "q_stimata": 0.75, "cascata": 0, "uso": {"input": 0, "output": 4000}, "durata_s": 8.0,
        },
        {
            "quando": _now_iso(2.05), "id": "d2", "fornitore": "agy-gemini",
            "braccio": "gemini-hydrogen:low", "ruolo": "verificatore",
            "esito": "ok", "uso": {"input": 0, "output": 2000}, "durata_s": 3.0,
        },
        {
            "quando": _now_iso(2.0), "id": "d2", "fornitore": "agy-gemini",
            "braccio": "gemini-neon:high", "categoria": "codice", "macro": "codice",
            "difficolta": "media", "ruolo": "normale", "controllo": "criteri",
            "esito": "ok", "esito_qualita": "ok", "forzato": False, "lambda": 1.0,
            "q_stimata": 0.93, "cascata": 1, "uso": {"input": 0, "output": 20000}, "durata_s": 15.0,
        },
        {
            "quando": _now_iso(1), "id": "d3", "fornitore": "agy-gemini",
            "braccio": "gemini-hydrogen:low", "categoria": "codice", "macro": "codice",
            "difficolta": "media", "ruolo": "normale", "controllo": "script",
            "esito": "ok", "esito_qualita": "ko", "forzato": False, "lambda": 1.0,
            "q_stimata": 0.75, "uso": {"input": 0, "output": 10000}, "durata_s": 10.0,
        },
    ]
    _write_log(isolated_env["data_dir"], entries)

    b = X.calcola_bilancio(R, cfg, giorni=7)
    cmp_d = b["confronto_router"]
    assert cmp_d["deleghe_confrontate"] == 3
    assert cmp_d["deleghe_valutate"] == 3
    assert cmp_d["chiamate_verificatore_incluse"] == 1
    assert cmp_d["deleghe_osservate_su_forte"] == 1
    assert cmp_d["deleghe_osservate_su_econ"] == 2

    rg = cmp_d["righe"]
    assert rg["router"]["costo_quota"] == pytest.approx(38.0, abs=1e-6)
    assert rg["router"]["costo_quota_base"] == pytest.approx(33.0, abs=1e-6)
    assert rg["forte"]["costo_quota"] == pytest.approx(80.0, abs=1e-6)
    assert rg["forte"]["costo_quota_base"] == pytest.approx(60.0, abs=1e-6)
    assert rg["economico"]["costo_quota"] == pytest.approx(20.0, abs=1e-6)
    assert rg["economico"]["costo_quota_base"] == pytest.approx(15.0, abs=1e-6)

    assert rg["router"]["risparmio_vs_forte_pct"] == pytest.approx(52.5, abs=1e-6)
    assert rg["router"]["risparmio_vs_forte_base_pct"] == pytest.approx(45.0, abs=1e-6)
    assert rg["economico"]["risparmio_vs_forte_pct"] == pytest.approx(75.0, abs=1e-6)

    assert rg["router"]["successo"] == pytest.approx(2.0 / 3.0, abs=1e-4)
    assert rg["forte"]["successo"] == pytest.approx(2.86 / 3.0, abs=1e-4)
    assert rg["economico"]["successo"] == pytest.approx(1.75 / 3.0, abs=1e-4)
    assert cmp_d["pgr"] == pytest.approx(0.25 / 1.11, abs=1e-4)
    assert cmp_d["pgr_motivo"] is None

    assert len(cmp_d["curva_apgr"]) == 10
    assert cmp_d["apgr_q"] is not None
    assert 0.0 <= cmp_d["apgr_q"] <= 1.0


def test_integra_trapezi_fascia_esatto(isolated_env):
    X = isolated_env["estensioni"]
    # Diagonale y = c -> media su [0.2, 0.8] e' 0.5
    assert X._integra_trapezi_fascia([(0.0, 0.0), (1.0, 1.0)], 0.2, 0.8) == pytest.approx(0.5, abs=1e-9)
    # Spezzata (0,0) -> (0.2, 0.8) -> (0.8, 1.0) -> (1.0, 1.0): media su [0.2, 0.8] e' (0.8 + 1.0)/2 = 0.9
    assert X._integra_trapezi_fascia([(0.2, 0.8), (0.8, 1.0)], 0.2, 0.8) == pytest.approx(0.9, abs=1e-9)


def test_registro_vuoto_e_output_cli_export(isolated_env, capsys):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]

    # Nessun file registro.jsonl
    b = X.calcola_bilancio(R, cfg, giorni=7)
    assert b["deleghe"] == 0
    cmp_d = b["confronto_router"]
    assert cmp_d["deleghe_confrontate"] == 0
    assert cmp_d["pgr"] is None
    assert cmp_d["pgr_motivo"] == "no_data"
    assert cmp_d["apgr_q"] is None
    assert cmp_d["curva_apgr"] == []

    # cmd_bilancio testuale e JSON senza errori
    rc = X.cmd_bilancio(R, argparse.Namespace(giorni=7, json=False))
    assert rc == 0
    out_txt = capsys.readouterr().out
    assert "no routed delegations" in out_txt.lower() or "nessuna delega instradata" in out_txt.lower()

    rc_j = X.cmd_bilancio(R, argparse.Namespace(giorni=7, json=True))
    assert rc_j == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["confronto_router"]["deleghe_confrontate"] == 0

    # Export MD e CSV senza errori
    md = R.esporta_bilancio(cfg, 7, "md")
    assert "## Router Comparison" in md or "## Confronto Router" in md
    csv_txt = R.esporta_bilancio(cfg, 7, "csv")
    rows = list(csv.DictReader(io.StringIO(csv_txt)))
    assert len(rows) == 1 and rows[0]["provider"] == "TOTAL"
    assert rows[0]["router_delegations"] == "0"


def test_voci_vecchie_senza_campi_e_esclusioni(isolated_env):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]

    entries = [
        # 1. Pre-motore (senza difficolta/spiegazione/q_stimata/lambda/forzato) -> esclusa pre_motore
        {
            "quando": _now_iso(6), "id": "old-pre", "fornitore": "agy-gemini",
            "livello": "medio", "braccio": "gemini-neon:medium",
            "esito": "ok", "durata_s": 12.0,
        },
        # 2. Voce motore vecchia: ha braccio e difficolta, ma SENZA spiegazione, q_stimata, lambda, rubrica, uso
        {
            "quando": _now_iso(5), "id": "old-router-minimal", "fornitore": "agy-gemini",
            "braccio": "gemini-neon:medium", "categoria": "codice", "difficolta": "media",
            "esito": "ok", "esito_qualita": "ok", "durata_s": 15.0,
        },
        # 3. Diretta qwen-locale -> esclusa diretta
        {
            "quando": _now_iso(4), "id": "dir-1", "fornitore": "locale-qwen",
            "braccio": "qwen-locale:basso", "diretta": True, "categoria": "diretta",
            "difficolta": "facile", "esito": "ok", "uso": {"input": 100, "output": 50},
        },
        # 4. Prova -> esclusa prova
        {
            "quando": _now_iso(3.5), "id": "test-1", "fornitore": "agy-gemini",
            "braccio": "gemini-neon:high", "prova": True, "difficolta": "media",
            "esito": "ok", "uso": {"input": 100, "output": 50},
        },
        # 5. Controllo rotto -> esclusa controllo_rotto
        {
            "quando": _now_iso(3), "id": "broken-1", "fornitore": None,
            "braccio": None, "categoria": "codice", "difficolta": "media",
            "esito": "controllo-rotto", "esito_qualita": "controllo-rotto",
        },
        # 6. Errore config -> esclusa config
        {
            "quando": _now_iso(2.5), "id": "cfg-1", "fornitore": "agy-gemini",
            "braccio": "gemini-neon:high", "categoria": "codice", "difficolta": "media",
            "esito": "config",
        },
        # 7. Verificatore isolato (nessun operaio con stesso id) -> esclusa verificatore
        {
            "quando": _now_iso(2), "id": "ver-orphan", "fornitore": "agy-gemini",
            "braccio": "gemini-hydrogen:low", "ruolo": "verificatore",
            "esito": "ok", "uso": {"input": 500, "output": 50},
        },
        # 8. Forzata --modello -> esclusa forzato per default
        {
            "quando": _now_iso(1), "id": "forced-1", "fornitore": "agy-gemini",
            "braccio": "gemini-neon:high", "categoria": "codice", "difficolta": "media",
            "forzato": True, "esito": "ok", "esito_qualita": "ok",
            "uso": {"input": 2000, "output": 1000},
        },
    ]
    _write_log(isolated_env["data_dir"], entries)

    b = X.calcola_bilancio(R, cfg, giorni=7)
    cmp_d = b["confronto_router"]
    assert cmp_d["deleghe_confrontate"] == 1  # solo old-router-minimal
    assert cmp_d["escluse"] == {
        "prova": 1,
        "diretta": 1,
        "verificatore": 1,
        "controllo_rotto": 1,
        "config": 1,
        "pre_motore": 1,
        "forzato": 1,
    }

    # Se disabilitiamo escludi_forzati, entra anche forced-1
    cfg["misura"]["escludi_forzati"] = False
    b2 = X.calcola_bilancio(R, cfg, giorni=7)
    assert b2["confronto_router"]["deleghe_confrontate"] == 2
    assert b2["confronto_router"]["escluse"]["forzato"] == 0


def test_solo_forzati_e_gap_qualita_insufficiente(isolated_env, capsys):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]

    # Solo deleghe forzate
    _write_log(isolated_env["data_dir"], [{
        "quando": _now_iso(1), "id": "f1", "fornitore": "agy-gemini",
        "braccio": "gemini-neon:high", "categoria": "codice", "difficolta": "media",
        "forzato": True, "esito": "ok", "esito_qualita": "ok",
        "uso": {"input": 1000, "output": 1000},
    }])
    b = X.calcola_bilancio(R, cfg, giorni=7)
    assert b["confronto_router"]["deleghe_confrontate"] == 0
    assert b["confronto_router"]["escluse"]["forzato"] == 1

    # Gap qualita' insufficiente (Q_forte == Q_econ): un solo braccio attivo uguale alla baseline forte
    cfg["instradamento"]["bracci"] = {"gemini-neon": ["high"]}
    isolated_env["config_path"].write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_log(isolated_env["data_dir"], [{
        "quando": _now_iso(1), "id": "same-1", "fornitore": "agy-gemini",
        "braccio": "gemini-neon:high", "categoria": "codice", "difficolta": "media",
        "forzato": False, "esito": "ok", "esito_qualita": "ok",
        "uso": {"input": 1000, "output": 1000},
    }])
    b_gap = X.calcola_bilancio(R, cfg, giorni=7)
    cmp_gap = b_gap["confronto_router"]
    assert cmp_gap["pgr"] is None
    assert cmp_gap["pgr_motivo"] == "gap_insufficiente"
    assert cmp_gap["apgr_q"] is None

    X.cmd_bilancio(R, argparse.Namespace(giorni=7, json=False))
    txt = capsys.readouterr().out
    assert "insufficient quality gap" in txt.lower() or "gap qualità insufficiente" in txt.lower()


def test_export_md_csv_e_flag_no_compare_e_baseline(isolated_env, monkeypatch):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]

    entries = [
        {
            "quando": _now_iso(2), "id": "e1", "fornitore": "agy-gemini",
            "braccio": "gemini-hydrogen:low", "categoria": "codice", "macro": "codice",
            "difficolta": "media", "ruolo": "normale", "controllo": "script",
            "esito": "ok", "esito_qualita": "ok", "forzato": False, "lambda": 1.0,
            "q_stimata": 0.75, "uso": {"input": 2000, "output": 3000}, "durata_s": 12.0,
        },
        {
            "quando": _now_iso(1), "id": "e2", "fornitore": "agy-gemini",
            "braccio": "gemini-neon:medium", "categoria": "codice", "macro": "codice",
            "difficolta": "media", "ruolo": "normale", "controllo": "script",
            "esito": "ok", "esito_qualita": "ok", "forzato": False, "lambda": 1.0,
            "q_stimata": 0.93, "uso": {"input": 3000, "output": 5000}, "durata_s": 18.0,
        },
    ]
    _write_log(isolated_env["data_dir"], entries)

    # Export Markdown contiene sezione, tabella e curva
    md = R.esporta_bilancio(cfg, 7, "md")
    assert "## Router Comparison vs. Baselines" in md
    assert "### Cost-Quota / Quality Curve (APGR-Q)" in md
    assert "gemini-neon:high" in md
    assert "PGR:" in md and "APGR-Q" in md
    assert "Methodology note:" in md

    # Export CSV contiene le nuove colonne e valori sulla riga TOTAL
    csv_txt = R.esporta_bilancio(cfg, 7, "csv")
    rows = list(csv.DictReader(io.StringIO(csv_txt)))
    by_prov = {r["provider"]: r for r in rows}
    assert "router_baseline" in by_prov["TOTAL"]
    assert by_prov["TOTAL"]["router_baseline"] == "gemini-neon:high"
    assert by_prov["TOTAL"]["router_delegations"] == "2"
    assert float(by_prov["TOTAL"]["router_quota_cost"]) > 0
    assert float(by_prov["TOTAL"]["baseline_strong_cost"]) > 0
    assert by_prov["agy-gemini"]["router_baseline"] == ""

    # --baseline override
    md_alt = R.esporta_bilancio(cfg, 7, "md", baseline="opus-agy:medium")
    assert "opus-agy:medium" in md_alt

    # --no-compare rimuove la sezione da MD e le colonne da CSV
    md_off = R.esporta_bilancio(cfg, 7, "md", confronta=False)
    assert "Router Comparison" not in md_off
    csv_off = R.esporta_bilancio(cfg, 7, "csv", confronta=False)
    rows_off = list(csv.DictReader(io.StringIO(csv_off)))
    assert "router_baseline" not in rows_off[0]


def test_valida_sezione_misura(isolated_env):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]

    assert R.valida(cfg) == []

    bad = json.loads(json.dumps(cfg))
    bad["misura"]["confronto_attivo"] = "yes"
    bad["misura"]["baseline_forte"] = "senza_due_punti"
    bad["misura"]["apgr_fascia_costo"] = [0.8, 0.2]
    bad["misura"]["campioni_min_confronto"] = 0
    errs = R.valida(bad)
    assert any("misura.confronto_attivo" in e for e in errs)
    assert any("misura.baseline_forte" in e for e in errs)
    assert any("misura.apgr_fascia_costo" in e for e in errs)
    assert any("misura.campioni_min_confronto" in e for e in errs)
