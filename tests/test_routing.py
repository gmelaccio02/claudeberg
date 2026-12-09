"""Tests for shadow price lambda, planning, capability filters, circuit breaker, and zero-quota failover."""
import copy
import datetime as dt


def _iso_offset(R, hours=0, minutes=0):
    return R.iso(R.ora() + dt.timedelta(hours=hours, minutes=minutes))


def test_lambda_scarce_exceeds_expiring_quota(isolated_env):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    # Give both providers the same base_lambda to isolate the sigma scarcity effect.
    cfg["instradamento"]["quota"]["base_lambda"]["agy-gemini"] = 1.0
    cfg["instradamento"]["quota"]["base_lambda"]["agy-claude"] = 1.0

    # Same burn rate B = 2%/h over the last 4 hours (8% consumed in 4h).
    t_old = _iso_offset(R, hours=-4)
    t_now = _iso_offset(R, hours=0)
    stato = {
        "agy-gemini": {
            "finestre": {"weekly": {"rimanente": 10.0, "ripristino": _iso_offset(R, hours=100)}},
            "storia": [[t_old, {"weekly": 18.0}], [t_now, {"weekly": 10.0}]],
        },
        "agy-claude": {
            "finestre": {"weekly": {"rimanente": 80.0, "ripristino": _iso_offset(R, hours=2)}},
            "storia": [[t_old, {"weekly": 88.0}], [t_now, {"weekly": 80.0}]],
        },
    }

    lam = X.lambda_gruppi(R, cfg, stato)
    assert lam["agy-gemini"]["lambda"] > lam["agy-claude"]["lambda"]
    assert lam["agy-gemini"]["finestre"]["weekly"]["sigma"] > lam["agy-claude"]["finestre"]["weekly"]["sigma"]


def test_lambda_reserves_and_in_flight_delegations(isolated_env):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    stato = {
        "claude-principale": {
            "finestre": {"weekly": {"rimanente": 30.0, "ripristino": _iso_offset(R, hours=48)}},
        },
        "agy-gemini": {
            "finestre": {"weekly": {"rimanente": 50.0, "ripristino": _iso_offset(R, hours=48)}},
        },
    }

    # With 25% reserve on claude-principale weekly, effective remaining is only 5% -> much higher sigma.
    lam_with_res = X.lambda_gruppi(R, cfg, stato)
    cfg_no_res = copy.deepcopy(cfg)
    cfg_no_res["instradamento"]["riserva_regista"]["percento"] = {}
    lam_no_res = X.lambda_gruppi(R, cfg_no_res, stato)
    assert lam_with_res["claude-principale"]["finestre"]["weekly"]["riserva"] == 25.0
    assert lam_with_res["claude-principale"]["lambda"] > lam_no_res["claude-principale"]["lambda"]

    # In-flight delegations increase prenotato and therefore sigma/lambda.
    lam_idle = X.lambda_gruppi(R, cfg, stato, in_corso={})
    lam_busy = X.lambda_gruppi(R, cfg, stato, in_corso={"agy-gemini": 5})
    assert lam_busy["agy-gemini"]["finestre"]["weekly"]["prenotato"] > 0
    assert lam_busy["agy-gemini"]["lambda"] > lam_idle["agy-gemini"]["lambda"]

    # Verify on-disk tracking of in-flight delegations (segna_in_corso / deleghe_in_corso / togli_in_corso).
    marker = X.segna_in_corso(R, cfg, "job-1", "agy-gemini", "gemini-neon:medium")
    try:
        counts = X.deleghe_in_corso(R, cfg)
        assert counts.get("agy-gemini") == 1
    finally:
        X.togli_in_corso(marker)
    assert X.deleghe_in_corso(R, cfg).get("agy-gemini", 0) == 0


def test_pianifica_min_expected_cost_and_fallback_warning(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "it")
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    stato = {name: {"rimanente": 90.0, "ripristino": _iso_offset(R, hours=24)} for name in cfg["fornitori"]}

    piano = X.pianifica(R, cfg, stato, categoria="codice", difficolta="facile", controllo="regista")
    ammessi = [c for c in piano["candidati"] if c["ammesso"]]
    assert ammessi, "expected at least one eligible arm"
    min_e = min(c["E"] for c in ammessi)
    assert piano["sicuro"]["E"] == min_e
    assert piano["scelto"]["chiave"] == piano["sicuro"]["chiave"]

    # Fallback with warning when no arm meets q_min.
    cfg_strict = copy.deepcopy(cfg)
    cfg_strict["instradamento"]["qualita"]["q_min"]["difficile"] = 0.99
    piano_fb = X.pianifica(R, cfg_strict, stato, categoria="codice", difficolta="difficile", controllo="regista")
    assert any("nessun braccio raggiunge q_min" in av for av in piano_fb["avvisi"])
    max_q = max(c["q"] for c in piano_fb["candidati"])
    assert piano_fb["scelto"]["q"] == max_q


def test_pianifica_capability_filters_tools_vision_context(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "it")
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    stato = {name: {"rimanente": 90.0, "ripristino": _iso_offset(R, hours=24)} for name in cfg["fornitori"]}

    # Tools required for "codice" -> qwen-locale (strumenti=False) excluded.
    p_code = X.pianifica(R, cfg, stato, categoria="codice", difficolta="facile", controllo="regista")
    escl_code = {c["chiave"]: c["motivo"] for c in p_code["esclusi"]}
    assert "qwen-locale:basso" in escl_code
    assert "strumenti" in escl_code["qwen-locale:basso"]

    # Vision required for "visione" -> gpt-6-luna (visione=False) excluded.
    p_vis = X.pianifica(R, cfg, stato, categoria="visione", difficolta="facile", controllo="regista")
    escl_vis = {c["chiave"]: c["motivo"] for c in p_vis["esclusi"]}
    assert "gpt-6-luna:low" in escl_vis
    assert "visione" in escl_vis["gpt-6-luna:low"]
    assert all(X.capacita(cfg, c["pid"]).get("visione") is not False for c in p_vis["candidati"])

    # Context filter: 150K tokens exceeds 60% of 200K (120K), so 200K models are excluded while 400K/1000K stay.
    p_ctx = X.pianifica(R, cfg, stato, categoria="codice", difficolta="media", controllo="regista", ctx_tok=150000)
    escl_ctx = {c["chiave"]: c["motivo"] for c in p_ctx["esclusi"]}
    assert "sonnet-agy:medium" in escl_ctx
    assert "contesto" in escl_ctx["sonnet-agy:medium"]
    assert any(c["pid"] == "gemini-neon" for c in p_ctx["candidati"])


def test_circuit_breaker_opens_on_technical_errors_only(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "it")
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    stato = {name: {"rimanente": 90.0, "ripristino": _iso_offset(R, hours=24)} for name in cfg["fornitori"]}

    # 3 quota/rete errors must NOT open the circuit breaker.
    for idx in range(3):
        R.registra(
            cfg,
            {
                "id": "q-%d" % idx,
                "fornitore": "agy-gemini",
                "braccio": "gemini-neon:medium",
                "esito": "quota",
                "categoria": "codice",
            },
        )
    assert "gemini-neon:medium" not in X.statistiche(R, cfg)["interruttori"]

    # 3 recent technical errors MUST open the circuit breaker for gemini-hydrogen:low.
    for idx in range(3):
        R.registra(
            cfg,
            {
                "id": "err-%d" % idx,
                "fornitore": "agy-gemini",
                "braccio": "gemini-hydrogen:low",
                "esito": "errore",
                "categoria": "codice",
            },
        )
    st = X.statistiche(R, cfg)
    assert "gemini-hydrogen:low" in st["interruttori"]

    piano = X.pianifica(R, cfg, stato, categoria="codice", difficolta="facile", controllo="regista")
    escl = {c["chiave"]: c["motivo"] for c in piano["esclusi"]}
    assert "gemini-hydrogen:low" in escl
    assert "interruttore aperto" in escl["gemini-hydrogen:low"]


def test_zero_quota_failover_and_segna_esaurito(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "it")
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    stato = {name: {"rimanente": 80.0, "ripristino": _iso_offset(R, hours=24)} for name in cfg["fornitori"]}
    stato["agy-gemini"] = {"rimanente": 0, "ripristino": _iso_offset(R, hours=4)}

    ok, reason = R.disponibile(cfg, "agy-gemini", stato)
    assert ok is False
    assert "0%" in reason

    piano = X.pianifica(R, cfg, stato, categoria="codice", difficolta="facile", controllo="regista")
    assert all(c["fornitore"] != "agy-gemini" for c in piano["candidati"])
    assert piano["scelto"] is not None
    assert piano["scelto"]["fornitore"] != "agy-gemini"

    # segna_esaurito with reset hint marks provider unavailable until future reset.
    R.segna_esaurito(cfg, "codex", "quota esaurita", "rate limit reached, resets in 2h")
    stato_salvato = R._stato_quote(cfg)
    assert stato_salvato["codex"].get("esaurito_fino") is not None
    ok_codex, reason_codex = R.disponibile(cfg, "codex", stato_salvato)
    assert ok_codex is False
    assert "quota esaurita fino a" in reason_codex
