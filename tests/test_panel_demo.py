"""Tests for panel demo mode, i18n dictionary completeness, JS syntax, and Windows-safe helpers."""
import datetime as dt
import http.client
import importlib
import json
import os
import re
import shutil
import subprocess
import threading

from conftest import CONFIG_EXAMPLE, REPO_ROOT

PANNELLO_HTML = REPO_ROOT / "pannello" / "pannello.html"
PANNELLO_SERVER = REPO_ROOT / "scripts" / "pannello_server.py"

# Generic leak check: absolute home paths must never appear in shipped files.
# Maintainers can add private words locally (never committed) with
# CLAUDEBERG_PRIVACY_WORDS="word1,word2".
FORBIDDEN_WORDS = ("/Users/", "C:\\Users\\", "/home/runner") + tuple(
    w.strip() for w in os.environ.get("CLAUDEBERG_PRIVACY_WORDS", "").split(",") if w.strip()
)


def _http_request(port, method, path, headers=None, body=None):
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


def test_panel_demo_server_apis_and_save_isolation():
    panel = importlib.import_module("pannello_server")
    example_before = CONFIG_EXAMPLE.read_bytes()
    example_mtime_before = CONFIG_EXAMPLE.stat().st_mtime_ns

    srv = panel.crea_server(porta=0, demo=True)
    port = srv.server_port
    token = srv.regista_token
    demo_dir = srv.demo_dir
    assert demo_dir and os.path.isdir(demo_dir)

    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    auth_get = {"X-Regista-Token": token}
    auth_post = {
        "X-Regista-Token": token,
        "X-Regista": "1",
        "Origin": "http://127.0.0.1:%d" % port,
        "Content-Type": "application/json",
    }

    try:
        # 1) Root HTML serves demo banner, language switcher, and I18N dictionary
        st_html, _, body_html = _http_request(port, "GET", "/")
        assert st_html == 200
        assert 'id="demo-banner"' in body_html
        assert 'id="lang-en"' in body_html and 'id="lang-it"' in body_html
        assert "var I18N =" in body_html

        # 2) GET /api/stato returns synthetic quotes, shifted future resets, providers, and clean log
        st_stato, _, body_stato = _http_request(port, "GET", "/api/stato", headers=auth_get)
        assert st_stato == 200
        stato = json.loads(body_stato)
        assert stato["demo"] is True
        assert stato["config"]["lingua"] == "en"
        assert stato["config"]["regista"]["avvio"]["medio"] == "regista start"
        assert stato["config"]["regista"]["avvio"]["alto"] == "regista start --high"
        assert stato["config"]["esecuzione"]["cartella_dati"] == demo_dir

        # Synthetic quotas with non-expired reset timestamps
        quote = stato["quote"]
        assert "agy-gemini" in quote and "claude-principale" in quote and "codex" in quote
        now_utc = dt.datetime.now(dt.timezone.utc)
        reset_checked = 0
        for q_info in quote.values():
            if not isinstance(q_info, dict):
                continue
            for win_info in (q_info.get("finestre") or {}).values():
                if isinstance(win_info, dict) and win_info.get("ripristino"):
                    ts = dt.datetime.fromisoformat(win_info["ripristino"].replace("Z", "+00:00"))
                    assert ts > now_utc, "demo countdown expired: %s <= %s" % (ts, now_utc)
                    reset_checked += 1
        assert reset_checked >= 4

        # Synthetic delegation log contains delegations and excludes outcome-only events
        registro = stato["registro"]
        assert len(registro) >= 10
        assert all(isinstance(r, dict) and not r.get("evento") and r.get("fornitore") for r in registro)

        # Synthetic providers report available in demo mode without probing real PATH
        assert any(f["fornitore"] == "agy-gemini" and f["disponibile"] for f in stato["fornitori"])

        # 3) Savings, plans, local model, inventory, ping, and routing preview
        st_bil, _, body_bil = _http_request(port, "GET", "/api/bilancio?giorni=7", headers=auth_get)
        assert st_bil == 200
        bil = json.loads(body_bil)
        assert bil["deleghe"] > 0
        assert bil["stima_token_claude_risparmiati"] > 0

        st_piani, _, body_piani = _http_request(port, "GET", "/api/piani", headers=auth_get)
        assert st_piani == 200
        piani = json.loads(body_piani)
        assert isinstance(piani, list) and len(piani) >= 1
        assert piani[0]["compiti"] > 0

        st_loc, _, body_loc = _http_request(port, "GET", "/api/locale", headers=auth_get)
        assert st_loc == 200
        loc = json.loads(body_loc)
        assert loc["demo"] is True and loc["acceso"] is True

        st_inv, _, body_inv = _http_request(port, "GET", "/api/inventario", headers=auth_get)
        assert st_inv == 200
        inv = json.loads(body_inv)
        assert inv["configurato"] is True and "Demo" in inv["testo"]

        st_ping, _, body_ping = _http_request(port, "GET", "/api/ping", headers=auth_get)
        assert st_ping == 200
        assert len(json.loads(body_ping)) >= 1

        st_rt, _, body_rt = _http_request(
            port,
            "GET",
            "/api/instrada?categoria=codice&difficolta=media",
            headers=auth_get,
        )
        assert st_rt == 200
        assert len(json.loads(body_rt)) >= 1

        # 4) Demo POST /api/quote and /api/verifica/<nome> succeed without calling real CLIs
        st_qpost, _, body_qpost = _http_request(port, "POST", "/api/quote", headers=auth_post, body="")
        assert st_qpost == 200
        assert "ping_claude" in json.loads(body_qpost)

        st_ver, _, body_ver = _http_request(port, "POST", "/api/verifica/agy-gemini", headers=auth_post, body="")
        assert st_ver == 200
        assert "[DEMO]" in json.loads(body_ver)["esito"]

        # 5) POST /api/config saves only into temp demo copy and never touches config.example.json
        edited = json.loads(json.dumps(stato["config"]))
        edited["regista"]["effort_predefinito"] = "high"
        edited["lingua"] = "it"
        st_save, _, body_save = _http_request(
            port,
            "POST",
            "/api/config",
            headers=auth_post,
            body=json.dumps(edited),
        )
        assert st_save == 200, body_save
        saved = json.loads(body_save)
        assert saved["ok"] is True
        assert saved["stato"]["config"]["regista"]["effort_predefinito"] == "high"
        assert saved["stato"]["config"]["lingua"] == "it"
        assert saved["stato"]["config"]["esecuzione"]["cartella_dati"] == demo_dir

        # Reload verifies persistence in temp copy
        st_re, _, body_re = _http_request(port, "GET", "/api/stato", headers=auth_get)
        assert st_re == 200
        assert json.loads(body_re)["config"]["regista"]["effort_predefinito"] == "high"

        # config.example.json untouched on disk
        assert CONFIG_EXAMPLE.read_bytes() == example_before
        assert CONFIG_EXAMPLE.stat().st_mtime_ns == example_mtime_before
    finally:
        srv.shutdown()
        srv.server_close()
        srv.chiudi_demo()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert not os.path.exists(demo_dir)


def test_panel_js_syntax_i18n_keys_and_no_forbidden_words(tmp_path):
    html = PANNELLO_HTML.read_text(encoding="utf-8")
    server_src = PANNELLO_SERVER.read_text(encoding="utf-8")

    # No forbidden personal words in either file
    for word in FORBIDDEN_WORDS:
        assert word.lower() not in html.lower(), "forbidden word %r found in pannello.html" % word
        assert word.lower() not in server_src.lower(), "forbidden word %r found in pannello_server.py" % word

    # pannello.html ships exactly one inline script block
    assert html.count("<script>") == html.count("</script>") == 1
    script_js = html.split("<script>", 1)[1].split("</script>", 1)[0]
    js = script_js

    js_file = tmp_path / "pannello_extracted.js"
    js_file.write_text(js, encoding="utf-8")

    if shutil.which("node") is not None:
        chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, "node --check failed: %s" % chk.stderr

        eval_i18n = (
            'const fs = require("fs");'
            'const vm = require("vm");'
            'const src = fs.readFileSync(process.argv[1], "utf8");'
            'const m = src.match(/var I18N = (\\{[\\s\\S]*?\\n  \\});/);'
            'if (!m) { process.exit(2); }'
            'const obj = vm.runInNewContext("(" + m[1] + ")");'
            'process.stdout.write(JSON.stringify(obj));'
        )
        res = subprocess.run(["node", "-e", eval_i18n, str(js_file)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr
        i18n = json.loads(res.stdout)
        en_keys = set(i18n["en"].keys())
        it_keys = set(i18n["it"].keys())
        assert en_keys == it_keys, "en/it key mismatch: %r vs %r" % (en_keys - it_keys, it_keys - en_keys)
        assert all(isinstance(v, str) and v.strip() for v in i18n["en"].values())
        assert all(isinstance(v, str) and v.strip() for v in i18n["it"].values())

        # Extract every referenced key across t(...), helpIcon(...), labelWithHelp(...), tabIntroHtml(...), data-i18n*
        used = set()
        for pat in (
            r'\bt\(\s*["\']([^"\']+)["\']',
            r'\bhelpIcon\(\s*["\']([^"\']+)["\']',
            r'\blabelWithHelp\([^,]+,\s*["\']([^"\']+)["\']',
            r'data-i18n="([^"]+)"',
            r'data-i18n-aria="([^"]+)"',
        ):
            used.update(re.findall(pat, html))
        for m_intro in re.finditer(r'tabIntroHtml\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,\s*"([^"]+)"', html):
            used.update(m_intro.groups())
        for m_reg in re.finditer(r'regField\(\s*"[^"]+"\s*,\s*"[^"]+"\s*,\s*"([^"]+)"(?:\s*,\s*"([^"]+)")?', html):
            for grp in m_reg.groups():
                if grp:
                    used.add(grp)
        for map_name in ("SOGLIA_LABEL_KEYS", "SOGLIA_HELP_KEYS", "ESECUZIONE_LABEL_KEYS", "ESECUZIONE_HELP_KEYS"):
            m_map = re.search(r"var %s\s*=\s*\{([\s\S]*?)\};" % map_name, js)
            assert m_map is not None
            used.update(re.findall(r':\s*"([^"]+)"', m_map.group(1)))

        assert used, "expected non-empty I18N key references"
        missing_en = sorted(used - en_keys)
        missing_it = sorted(used - it_keys)
        assert not missing_en, "missing en I18N keys: %r" % missing_en
        assert not missing_it, "missing it I18N keys: %r" % missing_it


def test_panel_windows_safe_chmod_fallback(tmp_path, monkeypatch):
    panel = importlib.import_module("pannello_server")
    sample = tmp_path / "demo.json"
    sample.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(panel, "P", None)

    def _boom(_path, _mode):
        raise NotImplementedError("simulated Windows chmod")

    monkeypatch.setattr(os, "chmod", _boom)
    # Must not raise
    panel._chmod_sicuro(str(sample), 0o600)
