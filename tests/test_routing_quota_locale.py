"""Tests for local preference (Q1), burn-rate sources and scarcity floor (Q2),
disabled-provider handling (R2) and quota/lambda formatting (R3). Invented data only."""
import copy
import datetime as dt
import types


def _iso(R, hours=0):
    return R.iso(R.ora() + dt.timedelta(hours=hours))


def _stato_pieno(R, cfg):
    return {n: {"rimanente": 90.0, "ripristino": _iso(R, 24)} for n in cfg["fornitori"]}


def _cat_con_locale(cfg):
    pz = cfg["profili"]["modelli"]["qwen-locale"].get("punteggi") or {}
    return next(k for k, v in pz.items() if v is not None)


# ---------------------------------------------------------------- Q1 preferenza locale
def test_local_preference_within_margin(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "en")
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    cat = _cat_con_locale(cfg)
    stato = _stato_pieno(R, cfg)
    cfg["instradamento"]["qualita"]["q_min"] = {k: 0.0 for k in ("facile", "media", "difficile", "esame", "finale")}
    cfg["instradamento"]["preferenza_locale"] = {"attiva": True, "margine": 1000}
    p = X.pianifica(R, cfg, stato, categoria=cat, difficolta="facile", controllo="regista")
    assert p["sicuro"]["fornitore"] == "locale-qwen"
    assert p["sicuro"].get("preferenza_locale") or p["sicuro"]["E"] == min(
        c["E"] for c in p["candidati"] if c["ammesso"])
    # disabled preference -> pure minimum E[C]
    cfg["instradamento"]["preferenza_locale"] = {"attiva": False}
    p2 = X.pianifica(R, cfg, stato, categoria=cat, difficolta="facile", controllo="regista")
    assert p2["sicuro"]["E"] == min(c["E"] for c in p2["candidati"] if c["ammesso"])
    assert not any(c.get("preferenza_locale") for c in p2["candidati"])


def test_local_preference_never_below_qmin(isolated_env):
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    cat = _cat_con_locale(cfg)
    cfg["instradamento"]["preferenza_locale"] = {"attiva": True, "margine": 1000}
    cfg["instradamento"]["qualita"]["q_min"]["facile"] = 0.999
    p = X.pianifica(R, cfg, _stato_pieno(R, cfg), categoria=cat, difficolta="facile", controllo="regista")
    assert not any(c.get("preferenza_locale") for c in p["candidati"])


def test_local_preference_defaults_when_key_missing(isolated_env):
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    cfg["instradamento"].pop("preferenza_locale", None)
    cat = _cat_con_locale(cfg)
    p = X.pianifica(R, cfg, _stato_pieno(R, cfg), categoria=cat, difficolta="facile", controllo="regista")
    amm = sorted((c for c in p["candidati"] if c["ammesso"]), key=lambda c: c["E"])
    loc = [c for c in amm if c["fornitore"] == "locale-qwen"]
    if loc and loc[0]["E"] <= amm[0]["E"] * 1.10:
        assert p["sicuro"] is loc[0]
    else:
        assert p["sicuro"] is amm[0]


def test_braccio_locale(isolated_env):
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]
    assert X.braccio_locale(cfg, "locale-qwen")
    assert not X.braccio_locale(cfg, "agy-gemini")


# ---------------------------------------------------------------- Q2 fonti di B e scarsita'
def test_burn_from_history(isolated_env):
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    cfg = isolated_env["cfg"]
    voce = {"storia": [[_iso(R, -4), {"weekly": 50.0}], [_iso(R, 0), {"weekly": 42.0}]]}
    B, _, tipo = X._consumo(R, cfg, voce, "weekly", 42.0, 100.0,
                            [(R.ora(), {"weekly": 50.0}, {"weekly": 10.0})])
    assert tipo == "storia" and abs(B - 2.0) < 1e-6


def test_burn_from_delegations_when_no_history(isolated_env):
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    cfg["instradamento"]["quota"]["storia_ore"] = 48
    dele = [(R.ora() - dt.timedelta(hours=1), {"weekly": 60.0}, {"weekly": 54.0}),
            (R.ora() - dt.timedelta(hours=2), {"weekly": 66.0}, {"weekly": 60.0}),
            (R.ora() - dt.timedelta(hours=100), {"weekly": 99.0}, {"weekly": 0.0})]  # outside the window
    B, _, tipo = X._consumo(R, cfg, {}, "weekly", 54.0, 100.0, dele)
    assert tipo == "deleghe" and abs(B - 12.0 / 48) < 1e-6


def test_burn_neutral_fallback(isolated_env):
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    B, _, tipo = X._consumo(R, isolated_env["cfg"], {"storia": [[_iso(R, -1), {"weekly": 30.0}]]},
                            "weekly", 30.0, 60.0, None)
    assert tipo == "neutro" and abs(B - 0.5) < 1e-6


def test_lambda_uses_logged_delegations(isolated_env):
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    stato = {"agy-gemini": {"finestre": {"weekly": {"rimanente": 60.0, "ripristino": _iso(R, 48)}}}}
    cd = {"agy-gemini": [(R.ora(), {"weekly": 70.0}, {"weekly": 60.0})]}
    lam = X.lambda_gruppi(R, cfg, stato, consumo_deleghe=cd)
    assert lam["agy-gemini"]["finestre"]["weekly"]["tipo_B"] == "deleghe"


def test_scarcity_floor(isolated_env):
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    flat = [[_iso(R, -30), {"weekly": 14.3}], [_iso(R, 0), {"weekly": 14.1}]]
    stato = {"agy-gemini": {"finestre": {"weekly": {"rimanente": 14.1, "ripristino": _iso(R, 41)}},
                            "storia": flat},
             "locale-qwen": {"finestre": {"weekly": {"rimanente": 5.0, "ripristino": _iso(R, 41)}}}}
    lam = X.lambda_gruppi(R, cfg, stato)
    w = lam["agy-gemini"]["finestre"]["weekly"]
    assert w["scarsita"] and w["sigma"] >= 1.0
    assert lam["locale-qwen"]["lambda"] == 0
    assert not lam["locale-qwen"]["finestre"]["weekly"]["scarsita"]
    cfg["instradamento"]["quota"]["soglia_scarsita"] = 10
    lam2 = X.lambda_gruppi(R, cfg, stato)
    assert not lam2["agy-gemini"]["finestre"]["weekly"]["scarsita"]
    assert lam2["agy-gemini"]["finestre"]["weekly"]["sigma"] < 1.0
    cfg["instradamento"]["quota"].update({"soglia_scarsita": 20, "sigma_scarsita_min": 2.5})
    assert X.lambda_gruppi(R, cfg, stato)["agy-gemini"]["finestre"]["weekly"]["sigma"] == 2.5


# ---------------------------------------------------------------- R3 formattazione
def test_lambda_line_formatting(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "en")
    R = isolated_env["regista"]
    assert R.riga_lambda({}, []) == "none"
    lam = {"agy-gemini": {"lambda": 1.0, "finestre": {"weekly": {
        "R": 14, "H": 41, "B": 0.4, "tipo_B": "storia", "sigma": 1.0, "scarsita": True, "riserva": 0}}},
        "locale-qwen": {"lambda": 0.0, "finestre": {}}}
    txt = R.riga_lambda(lam, ["agy-gemini", "locale-qwen"])
    assert "B0.4 history" in txt and "scarce" in txt and "locale-qwen 0.00" in txt
    monkeypatch.setenv("REGISTA_LANG", "it")
    assert R.riga_lambda({}, []) == "nessuno"


def test_quota_window_formatting(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "en")
    R = isolated_env["regista"]
    assert R.fmt_quota_finestra("5h", {"rimanente": 100, "ripristino": None}) == "5h 100%"
    assert "(resets 12-11 18:05)" in R.fmt_quota_finestra(
        "5h", {"rimanente": 99.6, "ripristino": "2026-12-11T18:05:30Z"})
    assert R.fmt_quota_finestra("weekly", {"rimanente": None}) == "weekly ?%"
    cfg = copy.deepcopy(isolated_env["cfg"])
    righe = {r["fornitore"]: r for r in R.descrivi_fornitori(cfg, {"codex": {}})}
    assert righe["codex"]["quote"] == "quota unknown"


# ---------------------------------------------------------------- R2 fornitori disattivati
def test_disabled_provider_message_and_overrides(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "en")
    R = isolated_env["regista"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    cfg["fornitori"]["claude2"]["attivo"] = False
    msg = R.abilita_temporanei(copy.deepcopy(cfg), "claude2", False, env={})
    assert "claude2 is disabled in the config (attivo=false)" in msg and "--allow-disabled" in msg
    c1 = copy.deepcopy(cfg)
    assert R.abilita_temporanei(c1, "claude2", True, env={}) is None and c1["fornitori"]["claude2"]["attivo"]
    c2 = copy.deepcopy(cfg)
    assert R.abilita_temporanei(c2, "claude2", False, env={"REGISTA_ENABLE": "x, claude2"}) is None
    c3 = copy.deepcopy(cfg)
    R.abilita_temporanei(c3, None, False, env={"REGISTA_ENABLE": "claude2"})
    assert c3["fornitori"]["claude2"]["attivo"] is True


def test_route_disabled_provider_cli_does_not_touch_config(isolated_env, monkeypatch, capsys):
    import json
    monkeypatch.setenv("REGISTA_LANG", "en")
    monkeypatch.delenv("REGISTA_ENABLE", raising=False)
    R = isolated_env["regista"]
    path = isolated_env["config_path"]
    cfg = json.loads(path.read_text())
    cfg["fornitori"]["claude2"]["attivo"] = False
    path.write_text(json.dumps(cfg))
    before = path.read_text()
    cat = _cat_con_locale(cfg)
    a = types.SimpleNamespace(categoria=cat, difficolta="facile", escludi=None, json=False, fornitore="claude2",
                              input=None, cwd=None, compito=None, tutti=False, demo=False, explain=False,
                              modello=None, effort=None, rubrica=None, ruolo=None, verifica=None, criteri=None,
                              consenti_disattivati=False)
    assert R.cmd_instrada(a) == 2
    assert "claude2 is disabled in the config" in capsys.readouterr().err
    a.consenti_disattivati = True
    R.cmd_instrada(a)
    assert "disabled in the config (attivo" not in capsys.readouterr().err
    assert path.read_text() == before


def test_local_preference_flips_close_call(isolated_env):
    R, X = isolated_env["regista"], isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    cat = _cat_con_locale(cfg)
    cfg["instradamento"]["qualita"]["q_min"] = {k: 0.0 for k in ("facile", "media", "difficile", "esame", "finale")}
    for f in cfg["instradamento"]["quota"]["base_lambda"]:
        if f != "locale-qwen":
            cfg["instradamento"]["quota"]["base_lambda"][f] = 1e-6  # remote arms nearly free
    stato = _stato_pieno(R, cfg)
    cfg["instradamento"]["preferenza_locale"] = {"attiva": True, "margine": 0.0}
    p0 = X.pianifica(R, cfg, stato, categoria=cat, difficolta="facile", controllo="regista")
    best = p0["sicuro"]
    loc = min((c for c in p0["candidati"] if c["ammesso"] and c["fornitore"] == "locale-qwen"), key=lambda c: c["E"])
    assert best["fornitore"] != "locale-qwen" and loc["E"] > best["E"]
    cfg["instradamento"]["preferenza_locale"]["margine"] = loc["E"] / best["E"] - 1 + 0.01
    p1 = X.pianifica(R, cfg, stato, categoria=cat, difficolta="facile", controllo="regista")
    assert p1["sicuro"]["fornitore"] == "locale-qwen" and p1["sicuro"]["preferenza_locale"]
    assert p1["scelto"]["fornitore"] == "locale-qwen"
