"""Test per le 4 correzioni da uso reale (A1, A2, A3, A4) — completamente offline."""
import json
import os
import re
import subprocess
import sys
import types

from conftest import FAKE_AGENT, REPO_ROOT, build_test_config, write_config

REGISTA_PY = REPO_ROOT / "scripts" / "regista.py"


def _run_regista(args, env_overrides=None):
    env = dict(os.environ)
    env.pop("REGISTA_LANG", None)
    env.pop("REGISTA_CONFIG", None)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(REGISTA_PY)] + list(args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )


def _multi_provider_config(tmp_path, providers_spec, salti_max=2):
    """Costruisce una config minimale offline con i fornitori/profili indicati."""
    cfg = build_test_config(tmp_path)
    cfg["fornitori"] = {}
    cfg["catena"] = []
    cfg["catene"] = {"predefinita": []}
    cfg["profili"]["modelli"] = {}
    cfg["profili"].pop("riserva_regista", None)
    cfg["instradamento"]["bracci"] = {}
    cfg["instradamento"]["capacita"] = {}
    cfg["instradamento"]["quota"]["base_lambda"] = {}
    cfg["instradamento"]["quota"]["quota_per_delega_percento"] = {}
    cfg["instradamento"]["costo"]["token_iniziali_k"] = {}
    cfg["instradamento"]["cascata"]["salti_max"] = salti_max
    cfg["instradamento"]["riserva_regista"] = {"finestra": "weekly", "percento": {}}
    cfg["instradamento"]["verificatore"]["ordine"] = []

    for spec in providers_spec:
        pname = spec["provider"]
        pid = spec["pid"]
        cmd = spec.get("comando") or [
            sys.executable,
            str(FAKE_AGENT),
            "--model",
            "{modello}",
            "--effort",
            "{effort}",
            "{prompt}",
        ]
        prov_cfg = {
            "attivo": True,
            "comando": cmd,
            "parser": spec.get("parser", "testo"),
            "env": dict(spec.get("env") or {}),
            "modelli": {
                "basso": spec["model"],
                "medio": spec["model"],
                "alto": spec["model"],
                "massimo": spec["model"],
            },
            "livello_predefinito": "medio",
            "quota": {"metodo": "errore"},
        }
        if "pattern_quota" in spec:
            prov_cfg["pattern_quota"] = spec["pattern_quota"]
        cfg["fornitori"][pname] = prov_cfg
        cfg["catena"].append(pname)
        cfg["catene"]["predefinita"].append(pname)
        cfg["profili"]["modelli"][pid] = {
            "attivo": True,
            "fornitore": pname,
            "modello": spec["model"],
            "effort": {"facile": "medium", "media": "medium", "difficile": "medium"},
            "costo": spec.get("costo", 1),
            "punteggi": {"codice": spec["score"]},
        }
        cfg["instradamento"]["bracci"][pid] = ["medium"]
        cfg["instradamento"]["capacita"][pid] = {
            "famiglia": spec["famiglia"],
            "strumenti": True,
            "visione": False,
            "contesto_k": 200,
            "peso": spec.get("peso", 1.0),
            "velocita": spec.get("velocita", 80),
        }
        cfg["instradamento"]["quota"]["base_lambda"][pname] = spec.get("base_lambda", 1.0)
        cfg["instradamento"]["quota"]["quota_per_delega_percento"][pname] = 1
        cfg["instradamento"]["costo"]["token_iniziali_k"]["%s:medium" % pid] = spec.get("tok_k", 10)
    return cfg


def _make_args(**kw):
    base = {
        "compito": "esegui il compito",
        "cwd": ".",
        "categoria": "codice",
        "difficolta": None,
        "rubrica": "0,0,0",
        "ruolo": "normale",
        "verifica": None,
        "criteri": None,
        "modello": None,
        "effort": None,
        "fornitore": None,
        "escludi": None,
        "consenti_disattivati": False,
        "da": None,
        "tipo": None,
        "livello": None,
        "stdin": False,
        "input": None,
        "nome": "test-run",
        "out": None,
        "secco": False,
        "righe": 10,
    }
    base.update(kw)
    return types.SimpleNamespace(**base)


# ---------------------------------------------------------------- A1
def test_a1_precontrollo_rotto_senza_delegare(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    calls_log = tmp_path / "calls.jsonl"

    cfg = _multi_provider_config(tmp_path, [
        {"provider": "fake-p1", "pid": "p1", "model": "m1", "score": 5, "famiglia": "f1",
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
    ])
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "it"}

    # (a) virgolette sbilanciate -> errore di sintassi shell (solo POSIX: cmd.exe accetta l'apice singolo)
    if os.name != "nt":
        res_syn = _run_regista([
            "run", "fix test", "--category", "codice", "--rubric", "0,0,0",
            "--cwd", str(work_dir), "--verify", "echo 'virgolette non chiuse", "--name", "pre-syn",
        ], env_overrides=env)
        assert res_syn.returncode == 5, res_syn.stdout + res_syn.stderr
        assert "controllo-rotto" in res_syn.stdout
        assert not calls_log.exists(), "Nessun operaio deve essere avviato se --verifica e' rotto"

    # (b) comando inesistente -> exit 127
    res_127 = _run_regista([
        "run", "fix test", "--category", "codice", "--rubric", "0,0,0",
        "--cwd", str(work_dir), "--verify", "comando_inesistente_claudeberg_987654", "--name", "pre-127",
    ], env_overrides=env)
    assert res_127.returncode == 5, res_127.stdout + res_127.stderr
    assert "controllo-rotto" in res_127.stdout
    assert not calls_log.exists()

    reg_path = tmp_path / "data" / "registro.jsonl"
    voci = [json.loads(r) for r in reg_path.read_text(encoding="utf-8").splitlines() if r.strip()]
    attese = 2 if os.name != "nt" else 1  # su Windows il caso (a) e' saltato
    assert [v["esito"] for v in voci] == ["controllo-rotto"] * attese
    assert all(v["fornitore"] is None for v in voci)


def test_a1_precontrollo_gia_passa_avvisa_e_prosegue(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    calls_log = tmp_path / "calls.jsonl"

    cfg = _multi_provider_config(tmp_path, [
        {"provider": "fake-p1", "pid": "p1", "model": "m1", "score": 5, "famiglia": "f1",
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
    ])
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "it"}

    res = _run_regista([
        "run", "compito", "--category", "codice", "--rubric", "0,0,0",
        "--cwd", str(work_dir), "--verify", "true", "--name", "pre-ok",
    ], env_overrides=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "passa gia' prima del lavoro" in res.stderr
    calls = [json.loads(r) for r in calls_log.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert len(calls) == 1


def test_a1_cascata_output_identico_ferma_con_controllo_sospetto(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    calls_log = tmp_path / "calls.jsonl"
    counter_file = tmp_path / "verify_count.txt"
    verify_script = tmp_path / "broken_check.py"
    verify_script.write_text(
        "import pathlib, sys\n"
        "cf = pathlib.Path(%r)\n"
        "n = int(cf.read_text()) + 1 if cf.exists() else 1\n"
        "cf.write_text(str(n))\n"
        "print(f'37 passed in {n}.42s')\n"
        "sys.stderr.write(f'Traceback (most recent call last):\\n"
        "  File \"/tmp/run_{n}/check.py\", line {10 + n}, in <module>\\n"
        "    assert obj_at_0x{n:04x} is not None\\n"
        "NameError: bad verify harness\\n')\n"
        "sys.exit(1)\n" % str(counter_file),
        encoding="utf-8",
    )

    cfg = _multi_provider_config(tmp_path, [
        {"provider": "prov-1", "pid": "arm-1", "model": "m1", "score": 3, "famiglia": "fam-a",
         "base_lambda": 0.2, "tok_k": 5, "velocita": 120,
         "env": {"FAKE_AGENT_MODE": "fail_verify", "FAKE_AGENT_LOG": str(calls_log)}},
        {"provider": "prov-2", "pid": "arm-2", "model": "m2", "score": 4, "famiglia": "fam-b",
         "base_lambda": 1.0, "tok_k": 10, "velocita": 80,
         "env": {"FAKE_AGENT_MODE": "fail_verify", "FAKE_AGENT_LOG": str(calls_log)}},
        {"provider": "prov-3", "pid": "arm-3", "model": "m3", "score": 5, "famiglia": "fam-c",
         "base_lambda": 3.0, "tok_k": 20, "velocita": 60,
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
    ], salti_max=2)
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "it"}

    res = _run_regista([
        "run", "implementa funzione", "--category", "codice", "--rubric", "0,0,0",
        "--cwd", str(work_dir),
        "--verify", "%s %s" % (sys.executable, verify_script),
        "--name", "casc-sosp",
    ], env_overrides=env)
    assert res.returncode == 5, res.stdout + res.stderr
    assert "ESITO: controllo-sospetto" in res.stdout
    assert "controlla il comando --verifica" in res.stdout

    # Deve fermarsi al secondo braccio senza sprecare il terzo
    calls = [json.loads(r) for r in calls_log.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert len(calls) == 2

    reg_path = tmp_path / "data" / "registro.jsonl"
    voci = [json.loads(r) for r in reg_path.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert len(voci) == 2
    assert voci[0]["esito_qualita"] == "ko"
    assert voci[1]["esito_qualita"] == "controllo-sospetto"


def test_b0_cascata_precontrollo_diverso_non_e_sospetto(tmp_path):
    """Se il precontrollo ha un errore diverso dai due bracci KO identici, NON e' controllo-sospetto."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    calls_log = tmp_path / "calls.jsonl"
    counter_file = tmp_path / "verify_count.txt"
    verify_script = tmp_path / "check_diff_pre.py"
    verify_script.write_text(
        "import pathlib, sys\n"
        "cf = pathlib.Path(%r)\n"
        "n = int(cf.read_text()) + 1 if cf.exists() else 1\n"
        "cf.write_text(str(n))\n"
        "if n == 1:\n"
        "    sys.stderr.write('AssertionError: missing implementation\\n')\n"
        "    sys.exit(1)\n"
        "if n in (2, 3):\n"
        "    sys.stderr.write('AssertionError: wrong edge case\\n')\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n" % str(counter_file),
        encoding="utf-8",
    )

    cfg = _multi_provider_config(tmp_path, [
        {"provider": "prov-1", "pid": "arm-1", "model": "m1", "score": 3, "famiglia": "fam-a",
         "base_lambda": 0.2, "tok_k": 5, "velocita": 120,
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
        {"provider": "prov-2", "pid": "arm-2", "model": "m2", "score": 4, "famiglia": "fam-b",
         "base_lambda": 1.0, "tok_k": 10, "velocita": 80,
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
        {"provider": "prov-3", "pid": "arm-3", "model": "m3", "score": 5, "famiglia": "fam-c",
         "base_lambda": 3.0, "tok_k": 20, "velocita": 60,
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
    ], salti_max=2)
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "it"}

    res = _run_regista([
        "run", "implementa funzione", "--category", "codice", "--rubric", "0,0,0",
        "--cwd", str(work_dir),
        "--verify", "%s %s" % (sys.executable, verify_script),
        "--name", "casc-diff-pre",
    ], env_overrides=env)
    assert res.returncode == 0, res.stdout + res.stderr

    calls = [json.loads(r) for r in calls_log.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert len(calls) == 3

    reg_path = tmp_path / "data" / "registro.jsonl"
    voci = [json.loads(r) for r in reg_path.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert len(voci) == 3
    assert voci[0]["esito_qualita"] == "ko"
    assert voci[1]["esito_qualita"] == "ko"
    assert voci[2]["esito_qualita"] == "ok"


def test_a1_p7_esclude_controllo_rotto_e_sospetto(isolated_env):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]

    vecchio = "2020-01-01T10:00:00Z"  # > 24h: testa anche l'esclusione dall'accettazione implicita
    voci = [
        # Pre-controllo rotto
        {"id": "d-rotto", "quando": vecchio, "fornitore": None, "braccio": None,
         "esito": "controllo-rotto", "esito_qualita": "controllo-rotto",
         "categoria": "codice", "macro": "codice", "difficolta": "media"},
        # Delega sospetta: tentativo 1 ko su armA, tentativo 2 controllo-sospetto su armB
        {"id": "d-sosp", "quando": vecchio, "fornitore": "agy-claude", "braccio": "sonnet-agy:low",
         "esito": "ok", "esito_qualita": "ko",
         "categoria": "codice", "macro": "codice", "difficolta": "media"},
        {"id": "d-sosp", "quando": vecchio, "fornitore": "agy-gemini", "braccio": "gemini-neon:medium",
         "esito": "ok", "esito_qualita": "controllo-sospetto",
         "categoria": "codice", "macro": "codice", "difficolta": "media"},
        # Un vero ko separato DEVE contare
        {"id": "d-vero-ko", "quando": vecchio, "fornitore": "agy-claude", "braccio": "sonnet-agy:low",
         "esito": "ok", "esito_qualita": "ko",
         "categoria": "codice", "macro": "codice", "difficolta": "media"},
    ]
    st = X.statistiche(R, cfg, voci=voci)
    # gemini-neon:medium ha avuto solo controllo-sospetto -> assente da qualita (ne' neg ne' pos implicito)
    assert ("gemini-neon:medium", "codice", "media") not in st["qualita"]
    # sonnet-agy:low deve avere solo il vero ko (neg == 1.0), NON il ko appartenente a d-sosp
    g_sonnet = st["qualita"][("sonnet-agy:low", "codice", "media")]
    assert g_sonnet["neg"] == 1.0
    assert g_sonnet["pos"] == 0.0
    assert g_sonnet["n"] == 1
    # d-sosp escluso anche dalla finestra del gate P7
    assert st["gate"]["totale"] == 1


# ---------------------------------------------------------------- A2
def test_a2_quota_esaurita_altro_processo_reinstrada_senza_lanciare(isolated_env, tmp_path, monkeypatch, capsys):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    calls_log = tmp_path / "calls.jsonl"

    cfg = _multi_provider_config(tmp_path, [
        {"provider": "prov-a", "pid": "arm-a", "model": "model-a", "score": 5, "famiglia": "fam-a",
         "base_lambda": 0.2, "tok_k": 5,
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
        {"provider": "prov-b", "pid": "arm-b", "model": "model-b", "score": 5, "famiglia": "fam-b",
         "base_lambda": 2.0, "tok_k": 15,
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
    ])
    cfg_path = write_config(tmp_path / "config.json", cfg)
    monkeypatch.setattr(R, "CONFIG", str(cfg_path))

    # Simula un altro processo parallelo che marca prov-a esaurito subito dopo la prima pianifica()
    orig_pianifica = X.pianifica
    chiamate = {"n": 0}

    def pianifica_con_corsa(*args, **kwargs):
        piano = orig_pianifica(*args, **kwargs)
        chiamate["n"] += 1
        if chiamate["n"] == 1:
            assert piano["scelto"]["fornitore"] == "prov-a"
            R.segna_esaurito(cfg, "prov-a", "esaurito da processo parallelo", "Third-party quota reached, resets in 2h")
        return piano

    monkeypatch.setattr(X, "pianifica", pianifica_con_corsa)

    rc = R.cmd_esegui(_make_args(cwd=str(work_dir), nome="a2-reroute"))
    out = capsys.readouterr()
    assert rc == 0, out.out + out.err
    assert "prov-b" in out.out
    assert chiamate["n"] == 2  # prima pianifica + reinstradamento dopo rilevazione su disco

    calls = [json.loads(r) for r in calls_log.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert [c["model"] for c in calls] == ["model-b"]  # prov-a MAI lanciato


def test_a2_quota_esaurita_delega_forzata_esce_senza_lanciare(isolated_env, tmp_path, monkeypatch, capsys):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    calls_log = tmp_path / "calls.jsonl"

    cfg = _multi_provider_config(tmp_path, [
        {"provider": "prov-a", "pid": "arm-a", "model": "model-a", "score": 5, "famiglia": "fam-a",
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
        {"provider": "prov-b", "pid": "arm-b", "model": "model-b", "score": 5, "famiglia": "fam-b",
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
    ])
    cfg_path = write_config(tmp_path / "config.json", cfg)
    monkeypatch.setattr(R, "CONFIG", str(cfg_path))

    orig_pianifica = X.pianifica

    def pianifica_e_esaurisci(*args, **kwargs):
        piano = orig_pianifica(*args, **kwargs)
        R.segna_esaurito(cfg, "prov-a", "quota parallela", "Individual quota reached, resets in 1h")
        return piano

    monkeypatch.setattr(X, "pianifica", pianifica_e_esaurisci)

    rc = R.cmd_esegui(_make_args(cwd=str(work_dir), modello="model-a", effort="medium", nome="a2-forced"))
    out = capsys.readouterr()
    assert rc == 1, out.out + out.err
    assert "prov-a" in out.out
    assert not calls_log.exists(), "Delega forzata non deve lanciare un fornitore appena marcato esaurito"


def test_a2_pattern_quota_predefinito_copre_nuovi_messaggi(isolated_env):
    R = isolated_env["regista"]
    pat = R._PATTERN_QUOTA_PREDEFINITO
    for msg in (
        "Third-party quota reached for this account",
        "You have exceeded the third-party usage limit",
        "Individual quota reached",
        "Individual quota exhausted",
        "You've hit your usage limit",
    ):
        assert re.search(pat, msg, re.I) is not None, "Pattern non copre: %r" % msg


# ---------------------------------------------------------------- A3
def test_a3_agy_invalid_model_classificato_config_e_failover(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    calls_log = tmp_path / "calls.jsonl"

    bad_agy = tmp_path / "fake_agy_bad_model.py"
    bad_agy.write_text(
        "import json, os, sys\n"
        "log = os.environ.get('FAKE_AGENT_LOG')\n"
        "if log:\n"
        "    with open(log, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps({'model': 'bad-agy'}) + '\\n')\n"
        "print(json.dumps({\n"
        "    'status': 'ERROR',\n"
        "    'error': 'invalid model selection (--model \"gemini-4-carbon-high\" ...): "
        "model \"gemini-4-carbon-high\" is not recognized as a known model',\n"
        "}))\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )

    cfg = _multi_provider_config(tmp_path, [
        {"provider": "agy-bad", "pid": "bad-arm", "model": "gemini-4-carbon-high", "score": 5,
         "famiglia": "fam-a", "base_lambda": 0.2, "tok_k": 5, "parser": "agy-stream",
         "comando": [sys.executable, str(bad_agy), "{prompt}"],
         "env": {"FAKE_AGENT_LOG": str(calls_log)}},
        {"provider": "fake-ok", "pid": "ok-arm", "model": "good-model", "score": 5,
         "famiglia": "fam-b", "base_lambda": 2.0, "tok_k": 15,
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(calls_log)}},
    ])
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "it"}

    res = _run_regista([
        "run", "scrivi una funzione", "--category", "codice", "--rubric", "0,0,0",
        "--cwd", str(work_dir), "--name", "a3-config",
    ], env_overrides=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "regista inventario --ping" in res.stderr

    # bad-agy chiamato una sola volta (nessun retry sullo stesso braccio), poi failover su good-model
    calls = [json.loads(r) for r in calls_log.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert [c["model"] for c in calls] == ["bad-agy", "good-model"]

    reg_path = tmp_path / "data" / "registro.jsonl"
    voci = [json.loads(r) for r in reg_path.read_text(encoding="utf-8").splitlines() if r.strip()]
    assert len(voci) == 2
    assert voci[0]["esito"] == "config"
    assert voci[1]["esito"] == "ok"


def test_a3_codex_dettaglio_estrae_causa_non_warn_mcp(isolated_env, tmp_path):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]

    fake_codex = tmp_path / "fake_codex.py"
    fake_codex.write_text(
        "import json, os, sys\n"
        "mode = os.environ.get('CODEX_TEST_MODE', 'quota')\n"
        "sys.stderr.write('WARN codex_mcp_startup: MCP server unavailable: foo\\n')\n"
        "sys.stderr.write('WARN codex_mcp_startup: MCP server unavailable: bar\\n')\n"
        "if mode == 'quota':\n"
        "    print(json.dumps({'type': 'turn.failed', 'error': {'message': \"You've hit your usage limit. Try again in 2h\"}}))\n"
        "else:\n"
        "    sys.stderr.write('ERROR: sandbox execution failed unexpectedly\\n')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )

    cfg["fornitori"]["codex-test"] = {
        "attivo": True,
        "comando": [sys.executable, str(fake_codex), "{prompt}"],
        "parser": "codex-json",
        "env": {"CODEX_TEST_MODE": "quota"},
        "modelli": {"medio": "gpt-test"},
        "livello_predefinito": "medio",
        "quota": {"metodo": "errore"},
    }
    log_path = str(tmp_path / "data" / "risultati" / "codex-q.log")
    esito, _, dett, _ = R.esegui_su(cfg, "codex-test", "medio", "ciao", str(tmp_path), log_path)
    assert esito == "quota"
    assert "WARN codex_mcp_startup" not in dett[:200]
    assert "usage limit" in dett[:200] or "turn.failed" in dett[:200]

    cfg["fornitori"]["codex-test"]["env"] = {"CODEX_TEST_MODE": "err"}
    esito_e, _, dett_e, _ = R.esegui_su(cfg, "codex-test", "medio", "ciao", str(tmp_path), log_path)
    assert esito_e == "errore"
    assert "WARN codex_mcp_startup" not in dett_e[:200]
    assert "ERROR: sandbox execution failed" in dett_e[:200]


# ---------------------------------------------------------------- A4
def test_a4_ping_quote_claude_senza_typeerror_thread_closure(isolated_env, monkeypatch):
    R = isolated_env["regista"]
    cfg = isolated_env["cfg"]

    # Rendi attivo un solo fornitore Claude per il test
    for nome, f in cfg["fornitori"].items():
        f["attivo"] = (nome == "claude-principale")
    cfg["fornitori"]["claude-principale"]["comando"] = ["claude", "-p", "{prompt}"]

    # Caso 1: quota gia' recente -> entra nel ramo t("regista.ping_recent")
    ok_save = R.salva_quota_claude(cfg, "claude-principale", {
        "rateLimitType": "seven_day",
        "utilization": 0.25,
        "resetsAt": 1999999999,
    })
    assert ok_save is True
    esiti_recent = R.ping_quote_claude(cfg, max_eta_secondi=1800, forza=False)
    assert "claude-principale" in esiti_recent
    assert esiti_recent["claude-principale"] == R.t("regista.ping_recent")

    # Caso 2: forza=True con subprocess.run finto -> entra nel ramo t("regista.ping_updated")
    fake_stdout = json.dumps({
        "type": "rate_limit_event",
        "rate_limit_info": {
            "rateLimitType": "seven_day",
            "utilization": 0.40,
            "resetsAt": 1999999999,
        },
    }) + "\n"

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 0, stdout=fake_stdout, stderr="")

    monkeypatch.setattr(R.subprocess, "run", fake_run)
    esiti_upd = R.ping_quote_claude(cfg, forza=True)
    assert esiti_upd["claude-principale"] == R.t("regista.ping_updated")


def test_out_con_verifica_resta_nel_file_richiesto(tmp_path):
    """La risposta scritta prima del controllo non deve far deviare --out verso risultati/."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    out_path = tmp_path / "risposta.md"
    cfg = _multi_provider_config(tmp_path, [
        {"provider": "prov-1", "pid": "arm-1", "model": "m1", "score": 5, "famiglia": "fam-a",
         "base_lambda": 0.2, "tok_k": 5, "velocita": 120,
         "env": {"FAKE_AGENT_MODE": "ok", "FAKE_AGENT_LOG": str(tmp_path / "calls.jsonl")}},
    ], salti_max=0)
    cfg_path = write_config(tmp_path / "config.json", cfg)
    env = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "REGISTA_LANG": "it"}
    res = _run_regista([
        "run", "implementa funzione", "--category", "codice", "--rubric", "0,0,0",
        "--cwd", str(work_dir), "--verify", "%s -c pass" % sys.executable,
        "--out", str(out_path), "--name", "out-fisso",
    ], env_overrides=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert out_path.exists() and out_path.read_text(encoding="utf-8").strip()
    assert "risultato: %s" % out_path in res.stdout
