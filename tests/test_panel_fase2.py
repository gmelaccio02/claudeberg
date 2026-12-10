"""Phase 2 tests for the director panel: routing editor save/validation, draft simulator,
delegation outcome recording, config backup list & restore, simulated ping, local model
start/stop, shared plan create & mark, charts data, and neutral labels."""
import copy
import http.client
import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time

from conftest import CONFIG_EXAMPLE, REPO_ROOT, SCRIPTS_DIR

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

PANNELLO_HTML = REPO_ROOT / "pannello" / "pannello.html"


def _http(port, method, path, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = body.encode("utf-8") if isinstance(body, str) else body
            hdrs.setdefault("Content-Length", str(len(raw)))
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8", "replace")
        return resp.status, dict(resp.getheaders()), text
    finally:
        conn.close()


def _start_demo_server():
    panel = importlib.import_module("pannello_server")
    srv = panel.crea_server(porta=0, demo=True)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return srv, thread


def _stop_demo_server(srv, thread):
    demo_dir = srv.demo_dir
    srv.shutdown()
    srv.server_close()
    srv.chiudi_demo()
    thread.join(timeout=5)
    assert not thread.is_alive()
    if demo_dir:
        assert not os.path.exists(demo_dir)


def test_panel_fase2_routing_save_validation_and_draft_simulator():
    srv, thread = _start_demo_server()
    port = srv.server_port
    token = srv.regista_token
    example_before = CONFIG_EXAMPLE.read_bytes()

    auth_get = {"X-Regista-Token": token}
    auth_post = {
        "X-Regista-Token": token,
        "X-Regista": "1",
        "Origin": "http://127.0.0.1:%d" % port,
        "Content-Type": "application/json",
    }

    try:
        # Token protection on new endpoints
        st_unauth, _, _ = _http(port, "POST", "/api/instrada/simula", body="{}")
        assert st_unauth == 403
        st_bak_unauth, _, _ = _http(port, "GET", "/api/backup")
        assert st_bak_unauth == 403

        # Load initial state
        st, _, body = _http(port, "GET", "/api/stato", headers=auth_get)
        assert st == 200
        stato = json.loads(body)
        cfg_orig = stato["config"]

        # 1) Save valid routing configuration edits
        cfg_valid = copy.deepcopy(cfg_orig)
        cfg_valid["instradamento"]["riserva_regista"]["percento"]["claude-principale"] = 30
        cfg_valid["instradamento"]["quota"]["base_lambda"]["codex"] = 0.4
        cfg_valid["instradamento"]["qualita"]["q_min"]["media"] = 0.82
        cfg_valid["instradamento"]["cascata"]["salti_max"] = 3
        cfg_valid["instradamento"]["interruttore"]["errori"] = 4
        st_ok, _, body_ok = _http(port, "POST", "/api/config", headers=auth_post, body=json.dumps(cfg_valid))
        assert st_ok == 200, body_ok
        saved = json.loads(body_ok)
        assert saved["ok"] is True
        assert saved["stato"]["config"]["instradamento"]["riserva_regista"]["percento"]["claude-principale"] == 30
        assert saved["stato"]["config"]["instradamento"]["qualita"]["q_min"]["media"] == 0.82
        assert saved["stato"]["config"]["instradamento"]["cascata"]["salti_max"] == 3

        # 2) Reject invalid routing configuration with explicit validation message
        cfg_bad = copy.deepcopy(cfg_valid)
        cfg_bad["instradamento"]["qualita"]["q_min"]["media"] = 1.5
        cfg_bad["instradamento"]["cascata"]["salti_max"] = 9
        cfg_bad["instradamento"]["quota"]["base_lambda"]["codex"] = -2
        st_bad, _, body_bad = _http(port, "POST", "/api/config", headers=auth_post, body=json.dumps(cfg_bad))
        assert st_bad == 400
        err_data = json.loads(body_bad)
        assert err_data["ok"] is False
        assert isinstance(err_data["errori"], list) and len(err_data["errori"]) >= 3
        joined = "\n".join(err_data["errori"])
        assert "instradamento.qualita.q_min" in joined
        assert "instradamento.cascata.salti_max" in joined
        assert "instradamento.quota.base_lambda" in joined

        # 3) Full simulator on UNSAVED draft (must validate, route, and NOT write to disk)
        draft_cfg = copy.deepcopy(cfg_valid)
        draft_cfg["instradamento"]["qualita"]["q_min"]["difficile"] = 0.91
        draft_cfg["instradamento"]["quota"]["base_lambda"]["agy-gemini"] = 9.5
        sim_req = {
            "config": draft_cfg,
            "categoria": "codice",
            "rubrica": [1, 1, 1],
            "verifica": True,
            "criteri": False,
            "ruolo": "normale",
            "escludi": ["codex"],
            "n_file": 3,
            "ctx_tok": 30000,
        }
        st_sim, _, body_sim = _http(port, "POST", "/api/instrada/simula", headers=auth_post, body=json.dumps(sim_req))
        assert st_sim == 200, body_sim
        sim = json.loads(body_sim)
        assert sim["ok"] is True
        assert sim["su_bozza"] is True
        assert sim["modo_motore"] == "costo_atteso"
        assert sim["controllo"] == "script"
        assert sim["rubrica"]["totale"] >= 3
        assert len(sim["bracci"]) >= 1
        assert "spiegazione" in sim and "Lambda" in sim["spiegazione"]
        # Draft lambda must be reflected in simulation result
        assert any(b["fornitore"] == "agy-gemini" and b["lambda"] is not None and b["lambda"] >= 5.0 for b in sim["bracci"])
        # Excluded provider must not be marked available
        assert all(not b["disponibile"] for b in sim["bracci"] if b["fornitore"] == "codex")

        # Confirm draft was NOT persisted to disk
        st_after, _, body_after = _http(port, "GET", "/api/stato", headers=auth_get)
        assert st_after == 200
        assert json.loads(body_after)["config"]["instradamento"]["quota"]["base_lambda"]["agy-gemini"] != 9.5

        # Invalid draft rejected by simulator with 400 and error list
        bad_sim_req = {"config": cfg_bad, "categoria": "codice", "difficolta": "media"}
        st_bsim, _, body_bsim = _http(port, "POST", "/api/instrada/simula", headers=auth_post, body=json.dumps(bad_sim_req))
        assert st_bsim == 400
        assert json.loads(body_bsim)["ok"] is False

        assert CONFIG_EXAMPLE.read_bytes() == example_before
    finally:
        _stop_demo_server(srv, thread)


def test_panel_fase2_actions_outcome_backup_ping_local_plans_and_charts():
    srv, thread = _start_demo_server()
    port = srv.server_port
    token = srv.regista_token

    auth_get = {"X-Regista-Token": token}
    auth_post = {
        "X-Regista-Token": token,
        "X-Regista": "1",
        "Origin": "http://127.0.0.1:%d" % port,
        "Content-Type": "application/json",
    }

    try:
        st, _, body = _http(port, "GET", "/api/stato", headers=auth_get)
        assert st == 200
        stato0 = json.loads(body)
        cfg0 = stato0["config"]
        assert any(v.get("storia") for v in stato0["quote"].values() if isinstance(v, dict))

        # 1) Record quality outcome from Delegation log
        first_id = next(r["id"] for r in stato0["registro"] if r.get("id"))
        st_out, _, body_out = _http(
            port, "POST", "/api/esito", headers=auth_post,
            body=json.dumps({"id": first_id, "valore": "rifatto", "nota": "phase2 test"}),
        )
        assert st_out == 200, body_out
        out_res = json.loads(body_out)
        assert out_res["ok"] is True
        assert out_res["stato"]["esiti"][first_id]["esito_regista"] == "rifatto"
        assert out_res["stato"]["esiti"][first_id]["nota"] == "phase2 test"

        # Invalid outcome rejected
        st_out_bad, _, _ = _http(
            port, "POST", "/api/esito", headers=auth_post,
            body=json.dumps({"id": first_id, "valore": "invalid-val"}),
        )
        assert st_out_bad == 400

        # 2) Config backup list & restore (creates backup of current before restoring)
        cfg_v1 = copy.deepcopy(cfg0)
        cfg_v1["regista"]["effort_predefinito"] = "low"
        st_s1, _, _ = _http(port, "POST", "/api/config", headers=auth_post, body=json.dumps(cfg_v1))
        assert st_s1 == 200
        time.sleep(0.02)
        cfg_v2 = copy.deepcopy(cfg_v1)
        cfg_v2["regista"]["effort_predefinito"] = "high"
        st_s2, _, _ = _http(port, "POST", "/api/config", headers=auth_post, body=json.dumps(cfg_v2))
        assert st_s2 == 200

        st_bak, _, body_bak = _http(port, "GET", "/api/backup", headers=auth_get)
        assert st_bak == 200
        backups = json.loads(body_bak)
        assert len(backups) >= 2
        # Most recent backup holds cfg_v1 (effort_predefinito == "low")
        target_bak = backups[0]["nome"]
        st_res, _, body_res = _http(
            port, "POST", "/api/backup/ripristina", headers=auth_post,
            body=json.dumps({"nome": target_bak}),
        )
        assert st_res == 200, body_res
        res_data = json.loads(body_res)
        assert res_data["ok"] is True
        assert res_data["backup_corrente"] is not None
        assert res_data["stato"]["config"]["regista"]["effort_predefinito"] == "low"
        # Current (cfg_v2) was backed up before restoring, so backup count increased by 1
        assert len(res_data["backups"]) == len(backups) + 1

        # Path traversal rejected
        st_trav, _, _ = _http(
            port, "POST", "/api/backup/ripristina", headers=auth_post,
            body=json.dumps({"nome": "../config.json"}),
        )
        assert st_trav == 400

        # 3) Simulated ping in demo (single provider and all)
        st_p1, _, body_p1 = _http(
            port, "POST", "/api/ping", headers=auth_post,
            body=json.dumps({"fornitore": "agy-gemini"}),
        )
        assert st_p1 == 200, body_p1
        p1 = json.loads(body_p1)
        assert p1["ok"] is True and p1["demo"] is True and "[DEMO]" in p1["esito"]

        st_pall, _, body_pall = _http(port, "POST", "/api/ping", headers=auth_post, body=json.dumps({}))
        assert st_pall == 200, body_pall
        pall = json.loads(body_pall)
        assert pall["ok"] is True and pall["demo"] is True and len(pall["righe"]) >= 1

        # 4) Local model stop & start simulated in demo
        st_stop, _, body_stop = _http(port, "POST", "/api/locale/ferma", headers=auth_post, body="{}")
        assert st_stop == 200
        assert json.loads(body_stop)["locale"]["acceso"] is False

        st_loc_get, _, body_loc_get = _http(port, "GET", "/api/locale", headers=auth_get)
        assert st_loc_get == 200
        assert json.loads(body_loc_get)["acceso"] is False

        st_start, _, body_start = _http(port, "POST", "/api/locale/avvia", headers=auth_post, body="{}")
        assert st_start == 200
        assert json.loads(body_start)["locale"]["acceso"] is True

        # 5) Create shared plan and mark row status
        st_pnew, _, body_pnew = _http(
            port, "POST", "/api/piani/nuovo", headers=auth_post,
            body=json.dumps({"titolo": "Phase 2 Panel Test Plan"}),
        )
        assert st_pnew == 200, body_pnew
        pnew = json.loads(body_pnew)
        assert pnew["ok"] is True
        plan_name = pnew["nome"]
        assert any(p["nome"] == plan_name and len(p.get("righe") or []) >= 1 for p in pnew["piani"])

        st_pmark, _, body_pmark = _http(
            port, "POST", "/api/piani/segna", headers=auth_post,
            body=json.dumps({"piano": plan_name, "id": "A", "stato": "fatto"}),
        )
        assert st_pmark == 200, body_pmark
        pmark = json.loads(body_pmark)
        assert pmark["ok"] is True
        updated = next(p for p in pmark["piani"] if p["nome"] == plan_name)
        assert updated["stati"]["fatto"] == 1

        # 6) Bilancio includes per_fornitore_esiti breakdown for inline SVG chart
        st_bil, _, body_bil = _http(port, "GET", "/api/bilancio?giorni=7", headers=auth_get)
        assert st_bil == 200
        bil = json.loads(body_bil)
        assert "per_fornitore_esiti" in bil and len(bil["per_fornitore_esiti"]) >= 1
    finally:
        _stop_demo_server(srv, thread)


def test_panel_fase2_html_neutral_labels_and_routing_tab(tmp_path):
    html = PANNELLO_HTML.read_text(encoding="utf-8")
    # Routing tab positioned between Models and Director
    pos_mod = html.index('id="tab-modelli"')
    pos_rt = html.index('id="tab-instradamento"')
    pos_reg = html.index('id="tab-regista"')
    assert pos_mod < pos_rt < pos_reg

    # Neutral savings labels (no hardcoded "Claude" in savings strings)
    assert "Stima token Claude risparmiati" not in html
    assert "Deleghe ok fuori da Claude" not in html
    assert "Director tokens saved ({director})" in html

    # No external CDN / script / link tags (CSP compliance)
    assert "cdn." not in html.lower()
    assert "<script src=" not in html.lower()

    if shutil.which("node") is not None:
        # pannello.html ships exactly one inline script block
        assert html.count("<script>") == html.count("</script>") == 1
        script_js = html.split("<script>", 1)[1].split("</script>", 1)[0]
        js_file = tmp_path / "fase2.js"
        js_file.write_text(script_js, encoding="utf-8")
        chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, chk.stderr
