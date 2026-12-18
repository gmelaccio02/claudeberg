"""Tests for Funzione 6: richer FrugalGPT-style scorer, trivial-check downweighting, and observational sample judge."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace


def _make_args(**kw):
    base = dict(
        compito="", file=None, input=None, out=None, nome="test-scorer",
        categoria="codice", categoria_fissa=False, difficolta="facile", rubrica=None,
        ruolo="normale", verifica=None, criteri=None, cwd=".", fornitore=None,
        modello="gemini-hydrogen", effort="low", consenti_disattivati=False,
        secco=False, righe=10, da=None, tipo=None, livello=None, escludi=None, stdin=False,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _read_registro(data_dir):
    p = Path(data_dir) / "registro.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_campiona_giudice_deterministic_with_seed(isolated_env):
    X = isolated_env["estensioni"]
    ids = [f"task-{i}" for i in range(100)]
    run1 = [X.campiona_giudice(i, 0.2, seme=42) for i in ids]
    run2 = [X.campiona_giudice(i, 0.2, seme=42) for i in ids]
    assert run1 == run2
    count = sum(run1)
    assert 10 <= count <= 30
    assert all(not X.campiona_giudice(i, 0.0, seme=42) for i in ids[:10])
    assert all(X.campiona_giudice(i, 1.0, seme=42) for i in ids[:10])


def test_controllo_e_banale_rules(isolated_env):
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]
    assert X.controllo_e_banale("true", "exit 0", cfg) is True
    assert X.controllo_e_banale("test -f foo.txt", "exit 0", cfg) is True
    assert X.controllo_e_banale("echo ok", "exit 0: OK", cfg) is True
    assert X.controllo_e_banale("python check.py", "exit 0", cfg) is True
    # Known test runners and explicit test indicators are rich, not trivial
    assert X.controllo_e_banale("python -m pytest -q", "exit 0", cfg) is False
    assert X.controllo_e_banale("npm test", "exit 0: OK", cfg) is False
    assert X.controllo_e_banale("python check.py", "exit 0: 12 passed", cfg) is False
    assert X.controllo_e_banale("python check.py", "exit 0: all checks completed cleanly with 5 assertions", cfg) is False


def test_beta_frazionario_e_banale_in_statistiche(isolated_env):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]
    cfg["instradamento"]["qualita"]["decadimento"] = 1.0
    now = R.iso(R.ora())

    voci = [
        # 1. Trivial check passed without judge -> pos += 0.35, gate coverage = 0.35
        {
            "id": "d1", "fornitore": "agy-gemini", "braccio": "gemini-hydrogen:low",
            "categoria": "codice", "macro": "codice", "difficolta": "facile",
            "esito": "ok", "esito_qualita": "ok", "controllo_banale": True,
            "peso_qualita": 0.35, "quando": now,
        },
        # 2. Sampled judge continuous score 0.7 with weight 0.8 -> pos += 0.56, neg += 0.24
        {
            "id": "d2", "fornitore": "agy-gemini", "braccio": "gemini-hydrogen:low",
            "categoria": "codice", "macro": "codice", "difficolta": "facile",
            "esito": "ok", "esito_qualita": "ok", "controllo_banale": True,
            "voto_qualita": 0.7, "peso_qualita": 0.8, "giudizio_campione": "giudicato",
            "quando": now,
        },
        # 3. Director outcome overrides sampled judge score
        {
            "id": "d3", "fornitore": "agy-gemini", "braccio": "gemini-hydrogen:low",
            "categoria": "codice", "macro": "codice", "difficolta": "facile",
            "esito": "ok", "esito_qualita": "ok", "voto_qualita": 0.2,
            "peso_qualita": 0.8, "quando": now,
        },
        {"evento": "esito", "id": "d3", "esito_regista": "ok", "quando": now},
    ]
    st = X.statistiche(R, cfg, voci=voci)
    g = st["qualita"][("gemini-hydrogen:low", "codice", "facile")]
    assert abs(g["pos"] - (0.35 + 0.56 + 1.0)) < 1e-6
    assert abs(g["neg"] - 0.24) < 1e-6
    assert g["n"] == 3
    # Gate coverage: d1=0.35, d2=1.0, d3=1.0 -> 2.35 out of 3
    assert abs(st["gate"]["con_esito"] - 2.35) < 1e-6


def test_parsa_voto_giudice(isolated_env):
    X = isolated_env["estensioni"]
    assert X.parsa_voto_giudice("VOTO: 0.8 - ben fatto") == (0.8, "ben fatto")
    assert X.parsa_voto_giudice("SCORE: 0,4 - incompleto") == (0.4, "incompleto")
    assert X.parsa_voto_giudice("0.9/1.0 - solid") == (0.9, "solid")
    assert X.parsa_voto_giudice("risposta non valida") == (None, "")
    assert X.parsa_voto_giudice("VOTO: 1.5 - fuori scala") == (None, "")


def test_giudice_famiglia_diversa(isolated_env, monkeypatch):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]
    stato = R._stato_quote(cfg)
    chiamati = []

    def fake_esegui_su(cfg_, fornitore, scelta, prompt, cwd, log_path, categoria=None):
        chiamati.append((fornitore, scelta["modello"], scelta["effort"]))
        return "ok", "VOTO: 0.9 - ottimo", "", {"input": 100, "output": 10}

    monkeypatch.setattr(R, "esegui_su", fake_esegui_su)
    log_path = str(isolated_env["data_dir"] / "log-fam.txt")
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)

    # Worker is qwen (locale-qwen): judge must skip qwen-locale and pick another family (e.g. codex/gpt-6-luna)
    qual, _, chiave, voto = X.verifica_criteri(
        R, cfg, None, "risposta ok", [], str(isolated_env["tmp_path"]),
        "qwen", stato, log_path, "codice", compito="scrivi funzione", difficolta="facile", voto_continuo=True,
    )
    assert qual == "ok"
    assert voto == 0.9
    assert chiave is not None and not chiave.startswith("qwen-locale")
    assert chiamati and chiamati[0][0] != "locale-qwen"

    # Worker is anthropic on difficile: judge must also skip qwen-locale on difficile and pick cloud different family
    chiamati.clear()
    qual2, _, chiave2, voto2 = X.verifica_criteri(
        R, cfg, None, "risposta ok", [], str(isolated_env["tmp_path"]),
        "claude", stato, log_path, "codice", compito="compito difficile", difficolta="difficile", voto_continuo=True,
    )
    assert qual2 == "ok"
    assert voto2 == 0.9
    assert chiave2 is not None and not chiave2.startswith("qwen-locale")


def test_campione_avviso_sotto_05_senza_cascata(isolated_env, monkeypatch, capsys):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]
    cfg["instradamento"]["verificatore"]["campione_probabilita"] = 1.0
    cfg["instradamento"]["verificatore"]["cascata_su_campione"] = False
    cfg["instradamento"]["verificatore"]["budget_campione_giorno"] = 10

    isolated_env["config_path"].write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    calls = []

    def fake_esegui_su(cfg_, fornitore, scelta, prompt, cwd, log_path, categoria=None):
        calls.append((fornitore, categoria))
        if categoria == "verifica":
            return "ok", "VOTO: 0.3 - manca dettaglio chiave", "", {"input": 50, "output": 10}
        return "ok", "Risposta operaio completa.", "", {"input": 100, "output": 20}

    monkeypatch.setattr(R, "esegui_su", fake_esegui_su)
    args = _make_args(
        compito="Spiega il flusso di routing", nome="campione-warn",
        verifica=f"{sys.executable} -c 'print(1)'", cwd=str(isolated_env["tmp_path"]),
    )
    rc = R.cmd_esegui(args)
    assert rc == 0
    # Only 1 worker call (no cascade!) + 1 verifier call
    worker_calls = [c for c in calls if c[1] != "verifica"]
    assert len(worker_calls) == 1
    captured = capsys.readouterr()
    assert "0.30" in captured.err
    recs = [r for r in _read_registro(isolated_env["data_dir"]) if r.get("ruolo") != "verificatore"]
    assert len(recs) == 1
    assert recs[0]["voto_qualita"] == 0.3
    assert recs[0]["giudizio_campione"] == "giudicato"
    assert recs[0]["controllo_banale"] is True


def test_giudice_non_risponde_non_giudicato(isolated_env, monkeypatch):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]
    cfg["instradamento"]["verificatore"]["campione_probabilita"] = 1.0
    cfg["instradamento"]["verificatore"]["budget_campione_giorno"] = 10

    isolated_env["config_path"].write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def fake_esegui_su(cfg_, fornitore, scelta, prompt, cwd, log_path, categoria=None):
        if categoria == "verifica":
            return "timeout", "", "verifier timed out", None
        return "ok", "Risposta operaio valida.", "", {"input": 100, "output": 20}

    monkeypatch.setattr(R, "esegui_su", fake_esegui_su)
    args = _make_args(
        compito="Genera report sintetico", nome="campione-timeout",
        verifica=f"{sys.executable} -c 'print(1)'", cwd=str(isolated_env["tmp_path"]),
    )
    rc = R.cmd_esegui(args)
    assert rc == 0
    recs = [r for r in _read_registro(isolated_env["data_dir"]) if r.get("ruolo") != "verificatore"]
    assert len(recs) == 1
    assert recs[0]["voto_qualita"] is None
    assert recs[0]["giudizio_campione"] == "non giudicato"
