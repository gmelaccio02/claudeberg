"""Regression tests for Codex session quota handling (BUG 1) and panel config helpers (BUG 2-5)."""
import copy
import datetime as dt
import json
import os
import re
import shutil
import subprocess

from conftest import CONFIG_EXAMPLE, REPO_ROOT

PANNELLO_HTML = REPO_ROOT / "pannello" / "pannello.html"


def _write_codex_session(fake_home, record, filename="rollout-test.jsonl"):
    sess_dir = fake_home / ".codex" / "sessions" / "2026" / "12" / "01"
    sess_dir.mkdir(parents=True, exist_ok=True)
    path = sess_dir / filename
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    return path


def _enable_codex_sessions(cfg):
    cfg = copy.deepcopy(cfg)
    cfg["fornitori"]["codex"]["quota"] = {"metodo": "codex-sessioni"}
    return cfg


def test_codex_expired_session_keeps_exhausted_state_and_unknown_remaining(isolated_env, monkeypatch):
    R = isolated_env["regista"]
    fake_home = isolated_env["fake_home"]
    cfg = _enable_codex_sessions(isolated_env["cfg"])

    orig_expanduser = os.path.expanduser
    monkeypatch.setattr(
        os.path,
        "expanduser",
        lambda p: str(fake_home) + p[1:] if isinstance(p, str) and p.startswith("~") else orig_expanduser(p),
    )

    now = R.ora()
    past_ts = R.iso(now - dt.timedelta(days=14))
    past_reset_5h = int((now - dt.timedelta(days=13)).timestamp())
    past_reset_wk = int((now - dt.timedelta(days=7)).timestamp())
    _write_codex_session(
        fake_home,
        {
            "timestamp": past_ts,
            "type": "event_msg",
            "payload": {
                "rate_limits": {
                    "primary": {"used_percent": 4.0, "window_minutes": 300, "resets_at": past_reset_5h},
                    "secondary": {"used_percent": 61.0, "window_minutes": 10080, "resets_at": past_reset_wk},
                    "plan_type": "plus",
                }
            },
        },
    )

    future_until = R.iso(now + dt.timedelta(days=10))
    exhausted_at = R.iso(now - dt.timedelta(minutes=30))
    R._salva_stato_quote(
        cfg,
        {
            "codex": {
                "esaurito_fino": future_until,
                "esaurito_il": exhausted_at,
                "motivo": "usage limit reached",
                "esauriti_consecutivi": 2,
                "rimanente": 0,
            }
        },
    )

    stato = R.aggiorna_quote(cfg, forza=True, soli=["codex"])
    v = stato["codex"]
    assert v["rimanente"] is None
    assert v["ripristino"] is None
    assert "finestre" not in v
    assert v["esaurito_fino"] == future_until
    assert v["esaurito_il"] == exhausted_at
    assert v["motivo"] == "usage limit reached"
    assert v["esauriti_consecutivi"] == 2

    ok, motivo = R.disponibile(cfg, "codex", stato)
    assert ok is False
    assert future_until in motivo


def test_codex_stale_unexpired_session_older_than_esaurito_il_does_not_clear_exhausted(isolated_env, monkeypatch):
    R = isolated_env["regista"]
    fake_home = isolated_env["fake_home"]
    cfg = _enable_codex_sessions(isolated_env["cfg"])

    now = R.ora()
    old_session_ts = R.iso(now - dt.timedelta(days=12))
    future_reset = int((now + dt.timedelta(days=18)).timestamp())
    _write_codex_session(
        fake_home,
        {
            "timestamp": old_session_ts,
            "type": "event_msg",
            "payload": {
                "rate_limits": {
                    "primary": {"used_percent": 0.0, "window_minutes": 43200, "resets_at": future_reset},
                    "secondary": None,
                    "plan_type": "free",
                }
            },
        },
    )

    future_until = R.iso(now + dt.timedelta(days=18))
    exhausted_at = R.iso(now - dt.timedelta(hours=1))
    R._salva_stato_quote(
        cfg,
        {
            "codex": {
                "esaurito_fino": future_until,
                "esaurito_il": exhausted_at,
                "motivo": "usage limit reached",
                "esauriti_consecutivi": 1,
                "rimanente": 0,
            }
        },
    )

    stato = R.aggiorna_quote(cfg, forza=True, soli=["codex"])
    v = stato["codex"]
    assert v["rimanente"] is None
    assert v["esaurito_fino"] == future_until
    assert v["esaurito_il"] == exhausted_at
    assert v["motivo"] == "usage limit reached"
    assert v["esauriti_consecutivi"] == 1


def test_codex_fresh_primary_and_secondary_windows(isolated_env):
    R = isolated_env["regista"]
    fake_home = isolated_env["fake_home"]
    cfg = _enable_codex_sessions(isolated_env["cfg"])

    now = R.ora()
    fresh_ts = R.iso(now - dt.timedelta(minutes=2))
    reset_5h = int((now + dt.timedelta(hours=4)).timestamp())
    reset_wk = int((now + dt.timedelta(days=5)).timestamp())
    _write_codex_session(
        fake_home,
        {
            "timestamp": fresh_ts,
            "type": "event_msg",
            "payload": {
                "rate_limits": {
                    "primary": {"used_percent": 4.0, "window_minutes": 300, "resets_at": reset_5h},
                    "secondary": {"used_percent": 61.0, "window_minutes": 10080, "resets_at": reset_wk},
                    "plan_type": "plus",
                }
            },
        },
    )

    stato = R.aggiorna_quote(cfg, forza=True, soli=["codex"])
    v = stato["codex"]
    assert v["rimanente"] == 39.0
    assert v["piano"] == "plus"
    assert "finestre" in v
    assert v["finestre"]["5h"]["rimanente"] == 96.0
    assert v["finestre"]["weekly"]["rimanente"] == 39.0
    assert v["ripristino"] == v["finestre"]["weekly"]["ripristino"]


def test_pannello_html_bugfixes_and_provider_duplicate_delete_validation(isolated_env):
    R = isolated_env["regista"]
    html = PANNELLO_HTML.read_text(encoding="utf-8")

    # BUG 5: codex-json parser option and locale.spegni_dopo_minuti min="1"
    m_parser = re.search(r"var PARSER_OPTIONS\s*=\s*\[([^\]]+)\]", html)
    assert m_parser is not None and '"codex-json"' in m_parser.group(1)
    assert 'id=\\"locale-spegni\\" min=\\"1\\"' in html

    # BUG 2: nested object fields in esecuzione rendered as sub-fields, not [object Object] number input
    assert "data-esec-obj-key" in html
    assert "data-esec-sub-key" in html

    # BUG 3 & 4: execute extracted JS helpers via node (if available) against config.example.json and check valida()
    if shutil.which("node") is None:
        return

    # pannello.html ships exactly one inline script block
    assert html.count("<script>") == html.count("</script>") == 1
    script_js = html.split("<script>", 1)[1].split("</script>", 1)[0]
    script_src = script_js

    # Extract the IIFE, skip bootstrap network calls, and run duplicate/delete/esecuzione simulations in Node.
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");
const cfgBase = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));

const fakeEl = () => ({
  style: {},
  classList: { add: () => {}, remove: () => {}, toggle: () => {}, contains: () => false },
  setAttribute: () => {},
  getAttribute: () => null,
  appendChild: () => {},
  addEventListener: () => {},
  querySelector: () => null,
  querySelectorAll: () => [],
  innerHTML: "",
  textContent: "",
  value: "",
  disabled: false,
});
const panelRegista = fakeEl();
const sandbox = {
  console,
  URLSearchParams,
  window: { addEventListener: () => {}, location: { hash: "", search: "" }, history: { replaceState: () => {} } },
  location: { hash: "", search: "" },
  document: {
    getElementById: (id) => (id === "panel-regista" ? panelRegista : fakeEl()),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
    createElement: fakeEl,
    body: fakeEl(),
    documentElement: fakeEl(),
  },
  navigator: {},
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  setTimeout: () => 0,
  clearTimeout: () => {},
  setInterval: () => 0,
  clearInterval: () => {},
  fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }),
};
sandbox.globalThis = sandbox;
const exposed = src.replace(
  /initSessionToken\(\);[\s\S]*?\}\)\(\);\s*$/,
  `globalThis.__test = {
      setDraft: (c) => { draftConfig = c; },
      getDraft: () => draftConfig,
      setDupName: (n) => { duplicateDraftName = n; },
      confirmDuplicateProvider,
      confirmDeleteProvider,
      collectProviderDeleteImpact,
      formatProviderDeleteSummary,
      renderRegistaRegole,
    }; })();`
);
vm.runInNewContext(exposed, sandbox);
const api = sandbox.__test;

// BUG 2: renderRegistaRegole on esecuzione with nested object inattivita_per_categoria
const cfgEsec = JSON.parse(JSON.stringify(cfgBase));
cfgEsec.esecuzione.inattivita_per_categoria = { remotion: 20, "3d": 25 };
api.setDraft(cfgEsec);
api.renderRegistaRegole();
const esecHtml = panelRegista.innerHTML;

// BUG 3: duplicate each provider
const dupResults = {};
for (const prov of Object.keys(cfgBase.fornitori)) {
  const c = JSON.parse(JSON.stringify(cfgBase));
  api.setDraft(c);
  api.setDupName(prov + "-copia");
  api.confirmDuplicateProvider(prov);
  dupResults[prov] = api.getDraft();
}

// BUG 4: delete each provider and capture confirmation summary
const delResults = {};
const delSummaries = {};
for (const prov of Object.keys(cfgBase.fornitori)) {
  const c = JSON.parse(JSON.stringify(cfgBase));
  api.setDraft(c);
  delSummaries[prov] = api.formatProviderDeleteSummary(api.collectProviderDeleteImpact(c, prov));
  api.confirmDeleteProvider(prov);
  delResults[prov] = api.getDraft();
}

process.stdout.write(JSON.stringify({ esecHtml, dupResults, delResults, delSummaries }));
"""
    tmp_script = isolated_env["tmp_path"] / "pannello.js"
    tmp_script.write_text(script_src, encoding="utf-8")
    proc = subprocess.run(
        ["node", "-e", harness, str(tmp_script), str(CONFIG_EXAMPLE)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, "node harness failed: %s" % proc.stderr
    out = json.loads(proc.stdout)

    assert "[object Object]" not in out["esecHtml"]
    assert 'data-esec-obj-key="inattivita_per_categoria" data-esec-sub-key="remotion"' in out["esecHtml"]
    assert 'data-esec-obj-key="inattivita_per_categoria" data-esec-sub-key="3d"' in out["esecHtml"]

    for prov, cfg_dup in out["dupResults"].items():
        new_id = prov + "-copia"
        assert new_id in cfg_dup["fornitori"]
        assert new_id in cfg_dup["instradamento"]["quota"]["base_lambda"]
        assert R.valida(cfg_dup, demo=True) == [], "duplicate %s failed valida()" % prov

    for prov, cfg_del in out["delResults"].items():
        assert prov not in cfg_del["fornitori"]
        assert out["delSummaries"][prov], "delete summary should list affected entries for %s" % prov
        assert R.valida(cfg_del, demo=True) == [], "delete %s failed valida(): %r" % (
            prov,
            R.valida(cfg_del, demo=True),
        )
