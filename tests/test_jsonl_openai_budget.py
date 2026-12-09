"""Tests for generic JSONL parser, OpenAI-compatible HTTP provider, monthly budget quota, and valida()."""
import copy
import datetime as dt
import http.server
import json
import os
import socket
import subprocess
import sys
import threading

import pytest

from conftest import REPO_ROOT, build_test_config, write_config

PROVIDERS_DIR = REPO_ROOT / "providers"
REGISTA_PY = str(REPO_ROOT / "scripts" / "regista.py")


def _load_provider_template(name):
    with open(PROVIDERS_DIR / f"{name}.json", encoding="utf-8") as fh:
        return json.load(fh)


def _strip_meta(tpl):
    return {k: copy.deepcopy(v) for k, v in tpl.items() if not k.startswith("_")}


def _merge_template_into_cfg(cfg, tpl, provider_id=None):
    """Insert a provider template from providers/ (with its profiles, arms, capabilities, base_lambda) into cfg."""
    pid_prov = provider_id or tpl.get("_config_id") or tpl["_id"]
    prov = _strip_meta(tpl)
    cfg["fornitori"][pid_prov] = prov
    cfg["instradamento"]["quota"]["base_lambda"][pid_prov] = tpl.get("_base_lambda", 1.0)
    cfg["instradamento"]["quota"]["quota_per_delega_percento"].setdefault(pid_prov, 2)
    for prof in tpl.get("_profili", []):
        p = copy.deepcopy(prof)
        prof_id = p.pop("id")
        p["fornitore"] = pid_prov
        cfg["profili"]["modelli"][prof_id] = p
    for arm in tpl.get("_bracci", []):
        cfg["instradamento"]["bracci"][arm["id"]] = list(arm["effort"])
    for cap_id, cap_val in (tpl.get("_capacita") or {}).items():
        cfg["instradamento"]["capacita"][cap_id] = copy.deepcopy(cap_val)
    return pid_prov


def _run_regista(args, env_overrides=None, cwd=None):
    env = dict(os.environ)
    env.pop("REGISTA_CONFIG", None)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, REGISTA_PY, *args],
        env=env,
        cwd=cwd or str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )


class _FakeOpenAIServer:
    """In-process OpenAI-compatible HTTP server for offline tests."""

    def __init__(self):
        self.mode = "ok"
        self.expected_auth = None
        self.reply_text = "Risposta OpenAI OK\nRIASSUNTO:\n- Completato."
        self.usage = {"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165}
        self.retry_after = "300"
        self.models = ["deepseek/deepseek-chat", "openai/o3-mini"]
        self.requests = []
        self._server = None
        self._thread = None

    def start(self):
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # noqa: A002
                return

            def _send_json(self, code, payload, extra_headers=None):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                auth = self.headers.get("Authorization")
                owner.requests.append({"method": "GET", "path": self.path, "auth": auth})
                if owner.mode == "401":
                    self._send_json(401, {"error": {"message": f"Invalid token {auth or ''}"}})
                    return
                if owner.mode == "429":
                    self._send_json(
                        429,
                        {"error": {"type": "insufficient_quota", "message": "Rate limit exceeded"}},
                        extra_headers={"Retry-After": owner.retry_after},
                    )
                    return
                if self.path.rstrip("/").endswith("/models"):
                    self._send_json(200, {"object": "list", "data": [{"id": m} for m in owner.models]})
                    return
                self._send_json(404, {"error": {"message": "not found"}})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                auth = self.headers.get("Authorization")
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}
                owner.requests.append({"method": "POST", "path": self.path, "auth": auth, "body": body})
                if owner.mode == "401":
                    self._send_json(401, {"error": {"message": f"Unauthorized key {auth or ''}"}})
                    return
                if owner.mode == "429":
                    self._send_json(
                        429,
                        {"error": {"code": "insufficient_quota", "message": "Quota exceeded"}},
                        extra_headers={"Retry-After": owner.retry_after},
                    )
                    return
                if owner.expected_auth and auth != owner.expected_auth:
                    self._send_json(401, {"error": {"message": "Invalid API key"}})
                    return
                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-test",
                        "object": "chat.completion",
                        "model": body.get("model", "fake-model"),
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": owner.reply_text},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": owner.usage,
                    },
                )

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def base_url(self):
        host, port = self._server.server_address
        return f"http://{host}:{port}/v1"

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None


@pytest.fixture
def fake_openai():
    srv = _FakeOpenAIServer().start()
    try:
        yield srv
    finally:
        srv.stop()


def _closed_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- 1. Generic JSONL parser
def test_jsonl_parser_three_cli_templates(isolated_env):
    R = isolated_env["regista"]

    # 1) copilot.json: result.text + result.usage.inputTokens/outputTokens + error.message
    copilot_cfg = _load_provider_template("copilot")["jsonl"]
    acc_cop = {"testo": "", "finale": None, "errore": None}
    for line in (
        json.dumps({"type": "system", "text": "ignored init"}),
        json.dumps({"type": "assistant.message", "message": {"content": "Bozza intermedia"}}),
        json.dumps(
            {
                "type": "result",
                "result": {
                    "text": "Risposta finale Copilot",
                    "usage": {"inputTokens": 310, "outputTokens": 95},
                },
            }
        ),
    ):
        R.estrai("jsonl", line + "\n", acc_cop, copilot_cfg)
    assert acc_cop["finale"] == "Risposta finale Copilot"
    assert acc_cop["uso"] == {"input": 310, "output": 95}
    assert acc_cop["errore"] is None

    # 2) cursor-agent.json: type in [result, assistant], usage.input_tokens/output_tokens, error
    cursor_cfg = _load_provider_template("cursor-agent")["jsonl"]
    acc_cur = {"testo": "", "finale": None, "errore": None}
    for line in (
        json.dumps({"type": "tool_use", "content": "ignored tool output"}),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Parte 1"}]}}),
        json.dumps({"type": "result", "result": "Risposta finale Cursor", "usage": {"input_tokens": 500, "output_tokens": 120}}),
    ):
        R.estrai("jsonl", line + "\n", acc_cur, cursor_cfg)
    assert acc_cur["finale"] == "Risposta finale Cursor"
    assert acc_cur["uso"] == {"input": 500, "output": 120}

    # 3) qwen-code.json: message/result + error.message even when type != filtro_tipo
    qwen_cfg = _load_provider_template("qwen-code")["jsonl"]
    acc_qw = {"testo": "", "finale": None, "errore": None}
    for line in (
        json.dumps({"type": "message", "content": "Prima riga."}),
        json.dumps({"type": "message", "content": "Seconda riga.", "usage": {"input_tokens": 210, "output_tokens": 60}}),
    ):
        R.estrai("jsonl", line + "\n", acc_qw, qwen_cfg)
    assert acc_qw["finale"] is None
    assert "Prima riga." in acc_qw["testo"] and "Seconda riga." in acc_qw["testo"]
    assert acc_qw["uso"] == {"input": 210, "output": 60}

    acc_qw_err = {"testo": "", "finale": None, "errore": None}
    R.estrai("jsonl", json.dumps({"type": "error", "error": {"message": "429 rate limit exceeded"}}) + "\n", acc_qw_err, qwen_cfg)
    assert "429 rate limit exceeded" in (acc_qw_err["errore"] or "")

    # 4) amp.json indexed path (message.content.0.text) + json_unico multi-line JSON
    amp_cfg = _load_provider_template("amp")["jsonl"]
    acc_amp = {"testo": "", "finale": None, "errore": None}
    R.estrai(
        "jsonl",
        json.dumps({"type": "result", "message": {"content": [{"type": "text", "text": "Estratto indice 0"}]}}) + "\n",
        acc_amp,
        amp_cfg,
    )
    assert acc_amp["finale"] == "Estratto indice 0"

    unico_cfg = {
        "testo": ["result.text", "result"],
        "uso_input": "usage.input_tokens",
        "uso_output": "usage.output_tokens",
        "errore": "error.message",
        "json_unico": True,
    }
    pretty_json = json.dumps(
        {"result": {"text": "Oggetto JSON unico"}, "usage": {"input_tokens": 80, "output_tokens": 25}},
        indent=2,
    )
    acc_u = {"testo": "", "finale": None, "errore": None}
    for line in pretty_json.splitlines(keepends=True):
        R.estrai("jsonl", line, acc_u, unico_cfg)
    R.finalizza_estrai("jsonl", acc_u, unico_cfg)
    assert acc_u["finale"] == "Oggetto JSON unico"
    assert acc_u["uso"] == {"input": 80, "output": 25}


def test_jsonl_cli_quota_and_login_detection_in_esegui_su(isolated_env, tmp_path):
    R = isolated_env["regista"]
    cfg = copy.deepcopy(isolated_env["cfg"])

    fake_jsonl_cli = tmp_path / "fake_jsonl_cli.py"
    fake_jsonl_cli.write_text(
        "import json, os, sys\n"
        "mode = os.environ.get('MODE', 'ok')\n"
        "if mode == 'quota':\n"
        "    print(json.dumps({'type': 'error', 'error': {'message': 'rate limit reached, resets in 30m'}}))\n"
        "    sys.exit(1)\n"
        "if mode == 'login':\n"
        "    print(json.dumps({'type': 'error', 'error': {'message': '401 unauthorized: please log in'}}))\n"
        "    sys.exit(1)\n"
        "print(json.dumps({'type': 'result', 'result': 'OK jsonl', 'usage': {'input_tokens': 50, 'output_tokens': 12}}))\n",
        encoding="utf-8",
    )

    cfg["fornitori"]["cli-jsonl"] = {
        "etichetta": "Fake JSONL CLI",
        "tipo": "cli",
        "attivo": True,
        "comando": [sys.executable, str(fake_jsonl_cli), "{prompt}"],
        "env": {},
        "parser": "jsonl",
        "jsonl": _load_provider_template("qwen-code")["jsonl"],
        "modelli": {"basso": "m", "medio": "m", "alto": "m", "massimo": "m"},
        "quota": {"metodo": "errori"},
    }
    log_path = str(tmp_path / "run.log")

    esito, testo, _, uso = R.esegui_su(cfg, "cli-jsonl", "basso", "ciao", str(tmp_path), log_path)
    assert esito == "ok" and testo == "OK jsonl" and uso == {"input": 50, "output": 12}

    cfg["fornitori"]["cli-jsonl"]["env"] = {"MODE": "quota"}
    esito_q, _, dett_q, _ = R.esegui_su(cfg, "cli-jsonl", "basso", "ciao", str(tmp_path), log_path)
    assert esito_q == "quota" and "rate limit" in dett_q.lower()

    cfg["fornitori"]["cli-jsonl"]["env"] = {"MODE": "login"}
    esito_l, _, dett_l, _ = R.esegui_su(cfg, "cli-jsonl", "basso", "ciao", str(tmp_path), log_path)
    assert esito_l == "login" and "unauthorized" in dett_l.lower()


# ---------------------------------------------------------------- 2. OpenAI-compatible HTTP provider
def test_openai_compat_e2e_ok_429_401_network_probe_and_key_privacy(tmp_path, fake_openai):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    out_file = tmp_path / "answer.md"

    auth_token_val = "sk-test-demo-do-not-log-987654"  # noqa: S105
    fake_openai.expected_auth = "Bearer " + auth_token_val

    cfg = build_test_config(tmp_path)
    tpl = _load_provider_template("openrouter")
    tpl["url"] = fake_openai.base_url
    tpl["chiave_env"] = "TEST_OPENAI_TOKEN"
    _merge_template_into_cfg(cfg, tpl, "openrouter")
    cfg["catena"] = ["openrouter"]
    cfg["esecuzione"]["attese_rete_secondi"] = [0]
    cfg_path = write_config(tmp_path / "config.json", cfg)

    env = {"HOME": str(fake_home), "REGISTA_CONFIG": str(cfg_path), "TEST_OPENAI_TOKEN": auth_token_val}

    # 1) Successful run: brief sent as user message, output in --out, tokens logged, token never leaked
    res_ok = _run_regista(
        [
            "run",
            "Riassumi questo breve testo di prova",
            "--provider",
            "openrouter",
            "--cwd",
            str(work_dir),
            "--out",
            str(out_file),
            "--name",
            "oai-ok",
        ],
        env_overrides=env,
    )
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert "ESITO: ok" in res_ok.stdout
    assert out_file.read_text(encoding="utf-8") == fake_openai.reply_text
    assert len(fake_openai.requests) == 1
    req_body = fake_openai.requests[0]["body"]
    assert fake_openai.requests[0]["auth"] == "Bearer " + auth_token_val
    assert req_body["messages"][-1]["role"] == "user"
    assert "Riassumi questo breve testo di prova" in req_body["messages"][-1]["content"]

    reg_path = tmp_path / "data" / "registro.jsonl"
    reg_text = reg_path.read_text(encoding="utf-8")
    entries = [json.loads(line) for line in reg_text.splitlines() if line.strip()]
    assert entries[-1]["fornitore"] == "openrouter"
    assert entries[-1]["uso"] == {"input": 120, "output": 45}
    assert auth_token_val not in reg_text
    log_text = (tmp_path / "data" / "risultati" / "oai-ok.log").read_text(encoding="utf-8")
    assert auth_token_val not in log_text

    # 2) Probe uses GET /models
    res_probe = _run_regista(["probe", "openrouter"], env_overrides=env)
    assert res_probe.returncode == 0, res_probe.stdout + res_probe.stderr
    assert "ok" in res_probe.stdout and "2 modelli" in res_probe.stdout
    assert fake_openai.requests[-1]["method"] == "GET"
    assert fake_openai.requests[-1]["path"].endswith("/models")

    # 3) HTTP 429 + Retry-After -> quota esaurita saved with future esaurito_fino
    fake_openai.mode = "429"
    fake_openai.retry_after = "600"
    res_429 = _run_regista(
        ["run", "Seconda richiesta", "--provider", "openrouter", "--cwd", str(work_dir), "--name", "oai-429"],
        env_overrides=env,
    )
    assert res_429.returncode == 1
    assert "openrouter/basso: quota" in res_429.stdout
    q_state = json.loads((tmp_path / "data" / "quote.json").read_text(encoding="utf-8"))
    assert q_state["openrouter"].get("esaurito_fino") is not None

    # Clear quota state before testing 401
    q_state["openrouter"].pop("esaurito_fino", None)
    (tmp_path / "data" / "quote.json").write_text(json.dumps(q_state), encoding="utf-8")

    # 4) HTTP 401 -> login marked and echoed secret masked
    fake_openai.mode = "401"
    res_401 = _run_regista(
        ["run", "Terza richiesta", "--provider", "openrouter", "--cwd", str(work_dir), "--name", "oai-401"],
        env_overrides=env,
    )
    assert res_401.returncode == 1
    assert "openrouter/basso: login" in res_401.stdout
    q_state = json.loads((tmp_path / "data" / "quote.json").read_text(encoding="utf-8"))
    assert q_state["openrouter"].get("login_scaduto")
    assert auth_token_val not in q_state["openrouter"]["login_scaduto"]
    assert auth_token_val not in (tmp_path / "data" / "risultati" / "oai-401.log").read_text(encoding="utf-8")

    # 5) Connection refused -> rete (exit code 3 after retries)
    q_state["openrouter"].pop("login_scaduto", None)
    (tmp_path / "data" / "quote.json").write_text(json.dumps(q_state), encoding="utf-8")
    cfg["fornitori"]["openrouter"]["url"] = f"http://127.0.0.1:{_closed_port()}/v1"
    write_config(cfg_path, cfg)

    res_net = _run_regista(
        ["run", "Quarta richiesta", "--provider", "openrouter", "--cwd", str(work_dir), "--name", "oai-net"],
        env_overrides=env,
    )
    assert res_net.returncode == 3
    assert "ESITO: rete" in res_net.stdout


def test_openai_strumenti_false_excluded_for_code_allowed_for_sintesi(isolated_env, monkeypatch):
    monkeypatch.setenv("REGISTA_LANG", "it")
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])

    tpl = _load_provider_template("openrouter")
    _merge_template_into_cfg(cfg, tpl, "openrouter")
    # Even if capacita omits strumenti, fornitore.strumenti=false must still exclude it for tool categories.
    cfg["instradamento"]["capacita"]["openrouter-fast"].pop("strumenti", None)
    R._compat_estensioni(X)

    stato = R.aggiorna_quote(cfg)
    piano_code = X.pianifica(R, cfg, stato, categoria="codice", difficolta="facile", controllo="regista")
    escl = {c["chiave"]: c["motivo"] for c in piano_code["esclusi"]}
    assert "openrouter-fast:low" in escl
    assert "servono strumenti" in escl["openrouter-fast:low"]

    piano_text = X.pianifica(R, cfg, stato, categoria="sintesi", difficolta="facile", controllo="regista")
    assert any(c["fornitore"] == "openrouter" for c in piano_text["candidati"])


# ---------------------------------------------------------------- 3. Monthly budget quota & shadow price
def test_budget_quota_remaining_shadow_price_exhaustion_and_display(isolated_env, monkeypatch):
    R = isolated_env["regista"]
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])

    # Two budget providers with identical base_lambda=1.0 and budget=20 USD:
    # - budget-low: spent 15/20 -> 25% remaining
    # - budget-high: spent 2/20 -> 90% remaining
    base_tpl = _load_provider_template("openrouter")
    for name in ("budget-low", "budget-high", "budget-full", "budget-noprice"):
        prov = _strip_meta(base_tpl)
        prov["quota"] = {
            "metodo": "budget",
            "budget_mensile": 20.0,
            "valuta": "USD",
            "prezzi_per_mtok": {
                "model-a": {"input": 1.0, "output": 2.0},
            },
        }
        cfg["fornitori"][name] = prov
        cfg["instradamento"]["quota"]["base_lambda"][name] = 1.0
        cfg["instradamento"]["quota"]["quota_per_delega_percento"][name] = 0

    cfg["fornitori"]["budget-noprice"]["quota"]["prezzi_per_mtok"] = {}

    # 15 USD on model-a: 5M input ($5) + 5M output ($10) = $15
    R.registra(
        cfg,
        {
            "id": "b1",
            "fornitore": "budget-low",
            "modello": "model-a",
            "esito": "ok",
            "uso": {"input": 5_000_000, "output": 5_000_000},
        },
    )
    # 2 USD on model-a: 2M input ($2) + 0 output = $2
    R.registra(
        cfg,
        {
            "id": "b2",
            "fornitore": "budget-high",
            "modello": "model-a",
            "esito": "ok",
            "uso": {"input": 2_000_000, "output": 0},
        },
    )
    # 20 USD on model-a: exhausted budget
    R.registra(
        cfg,
        {
            "id": "b3",
            "fornitore": "budget-full",
            "modello": "model-a",
            "esito": "ok",
            "uso": {"input": 10_000_000, "output": 5_000_000},
        },
    )
    # Missing prices -> prudent estimate + avviso
    R.registra(
        cfg,
        {
            "id": "b4",
            "fornitore": "budget-noprice",
            "modello": "mystery-model",
            "esito": "ok",
            "uso": {"input": 100_000, "output": 100_000},
        },
    )
    # Previous month entry must NOT be counted
    reg_file = isolated_env["data_dir"] / "registro.jsonl"
    old_ts = R.iso(R.ora() - dt.timedelta(days=45))
    with open(reg_file, "a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "id": "b-old",
                    "fornitore": "budget-high",
                    "modello": "model-a",
                    "esito": "ok",
                    "uso": {"input": 50_000_000, "output": 50_000_000},
                    "quando": old_ts,
                }
            )
            + "\n"
        )

    stato = R.aggiorna_quote(cfg, forza=True)
    assert stato["budget-low"]["rimanente"] == pytest.approx(25.0)
    assert stato["budget-low"]["spesa"] == pytest.approx(15.0)
    assert stato["budget-high"]["rimanente"] == pytest.approx(90.0)
    assert stato["budget-high"]["spesa"] == pytest.approx(2.0)

    # Shadow price lambda of 25% remaining must exceed lambda of 90% remaining
    lam = X.lambda_gruppi(R, cfg, stato)
    assert lam["budget-low"]["lambda"] > lam["budget-high"]["lambda"]

    # Exhausted budget excludes provider until next month reset
    assert stato["budget-full"]["rimanente"] == 0.0
    monkeypatch.setenv("REGISTA_LANG", "it")
    ok_full, motivo_full = R.disponibile(cfg, "budget-full", stato)
    assert ok_full is False
    assert "esaurit" in motivo_full or "0%" in motivo_full

    # Missing model prices triggers conservative estimate and warning
    assert stato["budget-noprice"]["spesa"] > 0
    assert stato["budget-noprice"].get("avviso")

    # Display formatting in descrivi_fornitori (used by `regista status` and `regista quotas`)
    monkeypatch.setenv("REGISTA_LANG", "en")
    righe = {r["fornitore"]: r for r in R.descrivi_fornitori(cfg, stato)}
    assert "budget 5.00/20.00 USD (25% left, resets " in righe["budget-low"]["quote"]
    assert "budget 18.00/20.00 USD (90% left, resets " in righe["budget-high"]["quote"]
    monkeypatch.setenv("REGISTA_LANG", "it")
    righe_it = {r["fornitore"]: r for r in R.descrivi_fornitori(cfg, stato)}
    assert "locale (costo 0)" in righe_it["locale-qwen"]["quote"]


# ---------------------------------------------------------------- 4. valida()
@pytest.mark.parametrize(
    "tpl_name",
    ["openrouter", "groq", "ollama", "lmstudio", "llamacpp-server", "vllm", "copilot", "cursor-agent", "qwen-code"],
)
def test_valida_accepts_provider_templates(isolated_env, tpl_name):
    R = isolated_env["regista"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    tpl = _load_provider_template(tpl_name)
    _merge_template_into_cfg(cfg, tpl)
    assert R.valida(cfg) == []


def test_valida_rejects_invalid_openai_jsonl_and_budget_configs(isolated_env):
    R = isolated_env["regista"]

    # Bad OpenAI URL + raw secret in chiave_env + wrong parser
    cfg_bad_oai = copy.deepcopy(isolated_env["cfg"])
    tpl = _load_provider_template("openrouter")
    _merge_template_into_cfg(cfg_bad_oai, tpl, "openrouter")
    cfg_bad_oai["fornitori"]["openrouter"]["url"] = "ftp://example.com"
    cfg_bad_oai["fornitori"]["openrouter"]["chiave_env"] = "sk-raw-secret-key"
    cfg_bad_oai["fornitori"]["openrouter"]["parser"] = "jsonl"
    errs = R.valida(cfg_bad_oai)
    assert any("openrouter.url" in e for e in errs)
    assert any("openrouter.chiave_env" in e for e in errs)
    assert any("openrouter.parser" in e for e in errs)

    # Missing jsonl config when parser == "jsonl"
    cfg_bad_jsonl = copy.deepcopy(isolated_env["cfg"])
    tpl_cop = _load_provider_template("copilot")
    _merge_template_into_cfg(cfg_bad_jsonl, tpl_cop, "copilot")
    cfg_bad_jsonl["fornitori"]["copilot"].pop("jsonl")
    errs_j = R.valida(cfg_bad_jsonl)
    assert any("copilot.jsonl" in e for e in errs_j)

    # Invalid budget_mensile and prezzi_per_mtok
    cfg_bad_budget = copy.deepcopy(isolated_env["cfg"])
    _merge_template_into_cfg(cfg_bad_budget, _load_provider_template("openrouter"), "openrouter")
    cfg_bad_budget["fornitori"]["openrouter"]["quota"]["budget_mensile"] = 0
    cfg_bad_budget["fornitori"]["openrouter"]["quota"]["prezzi_per_mtok"] = {"m": {"input": -1, "output": 1}}
    errs_b = R.valida(cfg_bad_budget)
    assert any("budget_mensile" in e for e in errs_b)
    assert any("prezzi_per_mtok" in e for e in errs_b)
