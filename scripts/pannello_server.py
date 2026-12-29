#!/usr/bin/env python3
"""Server locale del pannello regista (solo 127.0.0.1, libreria standard).

API (tutte le /api/* richiedono l'header X-Regista-Token con il token di sessione):
  GET  /                    pannello.html
  GET  /api/stato           {config, quote (cache), fornitori, registro (ultime 100 voci), percorso_config, demo}
  POST /api/config          body = config completo; valida, fa backup, salva, sincronizza i subagenti
  POST /api/quote           rilegge le quote subito
  POST /api/verifica/<nome> prova rapida di un fornitore ("Rispondi solo PRONTO")
  GET  /api/inventario      {configurato, percorso, aggiornato, testo} dal file in config.pannello.inventario
  POST /api/inventario/versioni  esegue lo script in config.pannello.script_versioni (senza shell)
  GET  /api/live                stato in diretta degli agenti (operai in corso + pannello.script_diretta)
  GET  /api/bilancio?giorni=N    bilancio deleghe e risparmio token (ultimi N giorni, default 7)
  GET  /api/piani                elenco piani con avanzamento
  GET  /api/locale               stato live modello locale {acceso, modello, ram_libera, render}
  GET  /api/instrada?categoria=C&difficolta=D[&escludi=a,b]  ordine di instradamento su quote in cache
  POST /api/instrada/simula      simulatore completo (rubrica/difficolta, verifica/criteri, ruolo, escludi, input, bozza)
  GET  /api/ping                 ultimo controllo dal vivo dei modelli [{fornitore, modello, effort, esito, secondi}]
  POST /api/ping                 esegue ping di un fornitore o di tutti (in demo simula)
  POST /api/esito                registra esito di qualita' (ok|rifatto|scartato) di una delega
  GET  /api/backup               elenco backup del config in config-backup/
  POST /api/backup/ripristina    ripristina un backup salvando prima il config corrente
  POST /api/locale/avvia         avvia modello locale (in demo simula)
  POST /api/locale/ferma         ferma modello locale (in demo simula)
  POST /api/piani/nuovo          crea un piano condiviso
  POST /api/piani/segna          segna lo stato di una riga di un piano
"""
import collections
import datetime as dt
import hmac
import io
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

QUI = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(QUI)
sys.path.insert(0, QUI)
try:
    import _piattaforma as P  # noqa: E402
except Exception:  # noqa: BLE001
    P = None
import estensioni as X  # noqa: E402
try:
    import qwen_locale as QL  # noqa: E402
except Exception:  # noqa: BLE001
    QL = None
import regista as R  # noqa: E402

HTML = os.path.join(REPO_ROOT, "pannello", "pannello.html")
REGISTA_PY = os.path.join(QUI, "regista.py")
CONFIG_EXAMPLE = os.path.join(REPO_ROOT, "config.example.json")
DEMO_DATA_DIR = os.path.join(REPO_ROOT, "examples", "demo")
MAX_CORPO = 2 * 1024 * 1024  # 2 MiB
SOCKET_TIMEOUT = 30
_NOME_SICURO_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ISO_UTC_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")
SECURITY_HEADERS = (
    (
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    ),
    ("X-Frame-Options", "DENY"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
)
_LOCK_CONFIG = threading.Lock()
_LOCK_QUOTE = threading.Lock()
_SEM_COSTOSI = threading.BoundedSemaphore(2)


class _ErroreCorpo(Exception):
    def __init__(self, codice, messaggio):
        super().__init__(messaggio)
        self.codice = codice
        self.messaggio = messaggio


def _chmod_sicuro(path, mode):
    if P is not None:
        fn = getattr(P, "chmod_privato", None)
        if callable(fn):
            try:
                # Keyword arguments: the second positional parameter of chmod_privato is is_dir, not mode.
                # Passing mode positionally made every file look like a directory (0700 on POSIX, and on
                # Windows icacls /inheritance:r + (OI)(CI) on a file left it unreadable -> panel crash).
                fn(path, is_dir=os.path.isdir(path), mode=mode)
                return
            except Exception:  # noqa: BLE001
                pass
    try:
        os.chmod(path, mode)
    except (OSError, NotImplementedError):
        pass


def _config_pannello(cfg):
    p = cfg.get("pannello") if isinstance(cfg, dict) else None
    return p if isinstance(p, dict) else {}


def _percorso_config_opzionale(val):
    if not isinstance(val, str) or not val.strip():
        return None
    return os.path.realpath(os.path.expanduser(val.strip()))


def _leggi_quote_cache(cfg):
    return R.leggi_json(os.path.join(R.cartella_dati(cfg), "quote.json"), {})


def _shift_iso_testo(testo, delta):
    if not delta:
        return testo

    def _rep(m):
        t = R.da_iso(m.group(0))
        return R.iso(t + delta) if t is not None else m.group(0)

    return _ISO_UTC_RE.sub(_rep, testo)


def _calcola_delta_demo(quote_path):
    q_dati = R.leggi_json(quote_path, {})
    ts_list = []
    if isinstance(q_dati, dict):
        for v in q_dati.values():
            if isinstance(v, dict):
                t = R.da_iso(v.get("aggiornato"))
                if t is not None:
                    ts_list.append(t)
    if not ts_list:
        return dt.timedelta(0)
    return R.ora() - max(ts_list)


def _scrivi_file_demo(path, testo):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(testo)
    _chmod_sicuro(path, 0o600)


def _demo_inventory_markdown():
    return (
        "# Local Tools Inventory (Demo)\n\n"
        "Synthetic neutral example shown in demo mode. Configure `pannello.inventario` in `config.json` "
        "to display your own Markdown inventory file.\n\n"
        "| Tool | Category | Expected version | Notes |\n"
        "|---|---|---|---|\n"
        "| `python3` | Runtime | >= 3.10 | Standard library only for core engine |\n"
        "| `git` | VCS | >= 2.30 | Workspace inspection and diffs |\n"
        "| `node` | Runtime | >= 20 | Optional JS tooling and checks |\n"
        "| `local-llm` | Local worker | Optional | Zero-quota helper via `llama-server` |\n"
    )


def _demo_ping_text():
    return (
        "agy-gemini | gemini-4-neon-medium | medium | ok | 2.1s\n"
        "agy-gemini | gemini-4-hydrogen-low | low | ok | 1.3s\n"
        "agy-claude | claude-sonnet-5-5-medium | medium | ok | 2.8s\n"
        "codex | gpt-6-luna | low | ok | 1.9s\n"
        "claude-principale | sonnet | low | ok | 2.4s\n"
        "locale-qwen | basso | low | ok | 1.1s\n"
    )


def _demo_piani_contenuti(oggi_str):
    piano_attivo = (
        "# Plan: Demo API Authentication Refactor\n\n"
        "- **Created:** %s\n"
        "- **Mode:** Synthetic demo plan\n"
        "- **Note:** Example shared plan that any director can resume across sessions.\n\n"
        "| id | stato | operaio | categoria | difficolta | input | output | verifica | dipende |\n"
        "|---|---|---|---|---|---|---|---|---|\n"
        "| T1 | fatto | agy-gemini | codice | facile | src/auth/legacy.py | src/auth/tokens.py | pytest -q | - |\n"
        "| T2 | fatto | codex | codice | media | src/auth/tokens.py | src/auth/middleware.py | pytest -q | T1 |\n"
        "| T3 | in-corso | agy-claude | codice | media | src/auth/middleware.py | tests/test_auth.py | pytest -q | T2 |\n"
        "| T4 | da-fare | - | documenti | facile | src/auth/ | docs/auth-guide.md | criteria.md | T2 |\n"
        "| T5 | bloccato | - | verifica | media | docs/auth-guide.md | reports/audit.md | checklist.md | T3, T4 |\n"
    ) % oggi_str
    piano_completo = (
        "# Plan: Demo Release Checklist\n\n"
        "- **Created:** %s\n"
        "- **Mode:** Synthetic completed demo plan\n\n"
        "| id | stato | operaio | categoria | difficolta | input | output | verifica | dipende |\n"
        "|---|---|---|---|---|---|---|---|---|\n"
        "| R1 | fatto | locale-qwen | serie | facile | CHANGELOG.md | notes.md | script | - |\n"
        "| R2 | fatto | agy-gemini | documenti | facile | README.md | docs/quickstart.md | criteria.md | R1 |\n"
        "| R3 | fatto | codex | verifica | media | tests/ | reports/ci.txt | pytest -q | R2 |\n"
    ) % oggi_str
    return [
        ("%s-demo-api-refactor.md" % oggi_str, piano_attivo),
        ("%s-demo-release-checklist.md" % oggi_str, piano_completo),
    ]


def prepara_ambiente_demo():
    """Prepara una cartella temporanea isolata con config e dati sintetici traslati ad adesso."""
    if not os.path.isfile(CONFIG_EXAMPLE):
        raise FileNotFoundError("config.example.json non trovato: %s" % CONFIG_EXAMPLE)
    tmp_dir = tempfile.mkdtemp(prefix="claudeberg-panel-demo-")
    _chmod_sicuro(tmp_dir, 0o700)

    try:
        with open(CONFIG_EXAMPLE, encoding="utf-8") as fh:
            cfg = json.load(fh)

        cfg["lingua"] = "en"
        cfg.setdefault("esecuzione", {})["cartella_dati"] = tmp_dir
        reg = cfg.setdefault("regista", {})
        reg["avvio"] = {"medio": "regista start", "alto": "regista start --high"}
        if isinstance(cfg.get("domande"), dict):
            cfg["domande"]["nota_limite"] = (
                "No limit on clarifying questions: ask everything needed before executing."
            )
        if isinstance(cfg.get("soglia"), dict):
            cfg["soglia"]["descrizione"] = (
                "Meeting any single threshold below triggers splitting the task across workers."
            )
        if isinstance(cfg.get("catene"), dict):
            cfg["catene"]["nota"] = (
                "Fallback provider order per task type (regista run --type X)."
            )
        if isinstance(cfg.get("registi"), dict):
            cfg["registi"]["nota"] = (
                "Coordinator model settings per host platform (editable examples)."
            )
            if isinstance(cfg["registi"].get("codex"), dict):
                cfg["registi"]["codex"]["nota"] = (
                    "Editable example: on a free plan, Codex models are used as workers only."
                )
        if isinstance(cfg.get("profili"), dict):
            cfg["profili"]["nota"] = (
                "Capability scores (1-5) and classic thresholds used to rank models across task categories."
            )

        demo_labels = {
            "agy-gemini": "AGY - Gemini Neon",
            "agy-claude": "AGY - Claude (shared quota)",
            "claude-principale": "Claude Code - Primary account",
            "claude2": "Claude Code - Secondary account (optional)",
            "locale-qwen": "Local LLM - Qwen3.5 (zero quota)",
            "codex": "Codex - OpenAI models (free plan example)",
        }
        fornitori = cfg.get("fornitori")
        if isinstance(fornitori, dict):
            for fid, f in fornitori.items():
                if isinstance(f, dict):
                    f.pop("subagenti", None)
                    if fid in demo_labels:
                        f["etichetta"] = demo_labels[fid]

        modelli_dir = os.path.join(tmp_dir, "modelli")
        os.makedirs(modelli_dir, exist_ok=True)
        _chmod_sicuro(modelli_dir, 0o700)
        if isinstance(cfg.get("instradamento"), dict) and isinstance(cfg["instradamento"].get("inventario"), dict):
            cfg["instradamento"]["inventario"]["file"] = os.path.join(modelli_dir, "inventario.json")
            cfg["instradamento"]["inventario"]["ping_txt"] = os.path.join(modelli_dir, "ping.txt")

        inv_md = os.path.join(tmp_dir, "demo-inventory.md")
        _scrivi_file_demo(inv_md, _demo_inventory_markdown())
        cfg["pannello"] = {"inventario": inv_md, "script_versioni": None}

        _scrivi_file_demo(os.path.join(modelli_dir, "ping.txt"), _demo_ping_text())

        quote_src = os.path.join(DEMO_DATA_DIR, "quote.json")
        delta = _calcola_delta_demo(quote_src) if os.path.isfile(quote_src) else dt.timedelta(0)
        for fname in ("quote.json", "registro.jsonl", "inventario.json"):
            src = os.path.join(DEMO_DATA_DIR, fname)
            if os.path.isfile(src):
                with open(src, encoding="utf-8") as fh:
                    contenuto = fh.read()
                dest = os.path.join(modelli_dir, fname) if fname == "inventario.json" else os.path.join(tmp_dir, fname)
                _scrivi_file_demo(dest, _shift_iso_testo(contenuto, delta))

        piani_dir = os.path.join(tmp_dir, "piani")
        os.makedirs(piani_dir, exist_ok=True)
        _chmod_sicuro(piani_dir, 0o700)
        oggi_str = time.strftime("%Y-%m-%d")
        for nome_piano, contenuto_piano in _demo_piani_contenuti(oggi_str):
            _scrivi_file_demo(os.path.join(piani_dir, nome_piano), contenuto_piano)

        cfg_path = os.path.join(tmp_dir, "config.json")
        _scrivi_file_demo(cfg_path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
        return tmp_dir, cfg_path
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def stato_completo(forza=False, aggiorna=False, config_path=None, demo=False):
    cfg = R.carica_config(config_path)
    if (aggiorna or forza) and not demo:
        with _LOCK_QUOTE:
            quote = R.aggiorna_quote(cfg, forza=forza)
    else:
        quote = _leggi_quote_cache(cfg)
    reg = os.path.join(R.cartella_dati(cfg), "registro.jsonl")
    voci_q = collections.deque(maxlen=100)
    esiti = {}
    if os.path.exists(reg):
        with open(reg, encoding="utf-8") as fh:
            for r in fh:
                try:
                    obj = json.loads(r)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if obj.get("evento") == "esito" and obj.get("id"):
                    esiti[obj["id"]] = {
                        "esito_regista": obj.get("esito_regista") or "",
                        "nota": obj.get("nota") or "",
                        "quando": obj.get("quando") or "",
                    }
                elif not obj.get("evento"):
                    voci_q.append(obj)
    voci = list(voci_q)
    cfg_eval = dict(cfg, _demo=True) if demo else cfg
    return {
        "config": cfg,
        "quote": quote,
        "fornitori": R.descrivi_fornitori(cfg_eval, quote),
        "registro": list(reversed(voci)),
        "esiti": esiti,
        "percorso_config": config_path or R.CONFIG,
        "demo": bool(demo),
    }


def _bilancio_arricchito(cfg, giorni):
    b = X.calcola_bilancio(R, cfg, giorni)
    limite = R.ora() - dt.timedelta(days=giorni)
    per_esiti = {}
    reg = os.path.join(R.cartella_dati(cfg), "registro.jsonl")
    if os.path.exists(reg):
        with open(reg, encoding="utf-8") as fh:
            for r in fh:
                try:
                    v = json.loads(r)
                except ValueError:
                    continue
                if not isinstance(v, dict) or v.get("evento") or not v.get("fornitore"):
                    continue
                ts = R.da_iso(v.get("quando"))
                if ts is None or ts < limite:
                    continue
                fn = v["fornitore"]
                es = str(v.get("esito") or "altro").lower()
                bucket = es if es in ("ok", "quota", "fermo", "errore", "login") else "altro"
                c = per_esiti.setdefault(fn, {"ok": 0, "quota": 0, "fermo": 0, "errore": 0, "login": 0, "altro": 0})
                c[bucket] += 1
    b["per_fornitore_esiti"] = per_esiti
    return b


def _elenco_piani_dettagliato(cfg):
    piani = X.elenco_piani(R, cfg)
    for p in piani:
        righe_out = []
        try:
            with open(p["file"], encoding="utf-8") as fh:
                testo = fh.read()
            for celle in X._righe_piano(testo):
                righe_out.append({
                    "id": celle[0] if len(celle) > 0 else "",
                    "stato": celle[1] if len(celle) > 1 else "",
                    "operaio": celle[2] if len(celle) > 2 else "",
                    "categoria": celle[3] if len(celle) > 3 else "",
                    "difficolta": celle[4] if len(celle) > 4 else "",
                    "output": celle[6] if len(celle) > 6 else "",
                })
        except OSError:
            pass
        p["righe"] = righe_out
    return piani


def _leggi_ping_righe(cfg):
    righe = []
    ping_path = os.path.join(R.cartella_dati(cfg), "modelli", "ping.txt")
    try:
        with open(ping_path, encoding="utf-8") as fh:
            for riga in fh:
                p = [x.strip() for x in riga.split("|")]
                if len(p) >= 5 and any(p):
                    righe.append({
                        "fornitore": p[0],
                        "modello": p[1],
                        "effort": p[2],
                        "esito": p[3],
                        "secondi": p[4],
                    })
    except OSError:
        pass
    return righe


def _stato_locale(cfg, demo=False, demo_acceso=True):
    L = cfg.get("locale") or {}
    modello_cfg = L.get("modello") or ""
    if demo:
        nome_mod = os.path.basename(modello_cfg) if modello_cfg else "local-small-4b-q4.gguf"
        return {
            "acceso": bool(demo_acceso),
            "modello": "%s (demo)" % nome_mod,
            "ram_libera": 64,
            "render": None,
            "demo": True,
        }
    if QL is None:
        return {
            "acceso": False,
            "modello": os.path.basename(R.espandi(modello_cfg)) if modello_cfg else "",
            "ram_libera": None,
            "render": None,
        }
    vivo = bool(QL.server_vivo(L)) if L.get("porta") else False
    return {
        "acceso": vivo,
        "modello": os.path.basename((QL.modello_corrente(cfg) if vivo else "") or R.espandi(modello_cfg)) if modello_cfg else "",
        "ram_libera": QL.ram_libera_percento(),
        "render": QL.render_in_corso(L) if L else None,
    }


STATI_LIVE = ("lavora", "attivo", "fermo", "errore")


def _voce_live(v):
    """Solo testo breve e campi noti: lo script e' esterno."""
    if not isinstance(v, dict):
        return None
    righe = v.get("righe") if isinstance(v.get("righe"), list) else []
    return {
        "nome": str(v.get("nome") or "?")[:80],
        "stato": v.get("stato") if v.get("stato") in STATI_LIVE else "fermo",
        "adesso": str(v.get("adesso") or "")[:300],
        "nota": str(v.get("nota") or "")[:200],
        "righe": [str(x)[:240] for x in righe[-8:]],
    }


def _operai_live(cfg):
    voci = []
    d = X._dir_in_corso(R, cfg)
    for fn in sorted(os.listdir(d)):
        v = R.leggi_json(os.path.join(d, fn), None) if fn.endswith(".json") else None
        if not isinstance(v, dict) or not isinstance(v.get("pid"), int) or not P.pid_vivo(v["pid"]):
            continue
        voci.append({"nome": str(v.get("braccio") or v.get("fornitore") or "?"), "stato": "lavora",
                     "adesso": str(v.get("id") or ""), "nota": "", "inizio": v.get("inizio"), "righe": []})
    return voci


def _demo_live():
    return [{"titolo": "Demo", "voci": [
        {"nome": "Writer", "stato": "lavora", "adesso": "Drafting the release notes", "nota": "", "righe": ["Read: CHANGELOG.md", "Bash: git log --oneline"]},
        {"nome": "Publisher", "stato": "attivo", "adesso": "Next post in 2 h 10 min", "nota": "3 scheduled", "righe": []},
        {"nome": "Researcher", "stato": "fermo", "adesso": "", "nota": "last job yesterday", "righe": []}]}]


def _stato_live(cfg, demo=False):
    """Operai del regista piu' i gruppi dello script opzionale pannello.script_diretta (stampa JSON con --json)."""
    fuori = {"configurato": demo, "operai": [] if demo else _operai_live(cfg), "gruppi": _demo_live() if demo else [], "errore": "", "ora": time.strftime("%H:%M:%S")}
    script = None if demo else _percorso_config_opzionale(_config_pannello(cfg).get("script_diretta"))
    if not script:
        return fuori
    fuori["configurato"] = True
    try:
        res = subprocess.run([script, "--json"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        if res.returncode != 0:
            raise ValueError((res.stderr or "").strip()[-200:] or "exit %d" % res.returncode)
        dati = json.loads(res.stdout)
        gruppi = dati.get("gruppi") if isinstance(dati, dict) else None
        for g in gruppi if isinstance(gruppi, list) else []:
            if isinstance(g, dict):
                voci = [_voce_live(v) for v in (g.get("voci") if isinstance(g.get("voci"), list) else [])]
                fuori["gruppi"].append({"titolo": str(g.get("titolo") or "")[:80], "voci": [v for v in voci if v]})
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        fuori["errore"] = str(e)[:300]
    return fuori


def _crea_backup_file(target_cfg, bdir):
    os.makedirs(bdir, mode=0o700, exist_ok=True)
    _chmod_sicuro(bdir, 0o700)
    ora_s = time.time()
    ms = int((ora_s % 1) * 1000)
    nome_bak = "config-%s-%03d-%s.json" % (
        time.strftime("%Y%m%d-%H%M%S", time.localtime(ora_s)), ms, uuid.uuid4().hex[:4]
    )
    dst_bak = os.path.join(bdir, nome_bak)
    if os.path.exists(target_cfg):
        shutil.copy2(target_cfg, dst_bak)
        _chmod_sicuro(dst_bak, 0o600)
        return nome_bak
    return None


def _elenco_backup(bdir):
    out = []
    if not bdir or not os.path.isdir(bdir):
        return out
    try:
        nomi = os.listdir(bdir)
    except OSError:
        return out
    for fn in nomi:
        if not fn.endswith(".json") or not _NOME_SICURO_RE.match(fn):
            continue
        p = os.path.join(bdir, fn)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        ts_iso = R.iso(dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc))
        out.append({
            "nome": fn,
            "dimensione": st.st_size,
            "modificato": ts_iso,
            "mtime": st.st_mtime,
        })
    out.sort(key=lambda x: (x["mtime"], x["nome"]), reverse=True)
    for item in out:
        item.pop("mtime", None)
    return out


class _ServerPannello(ThreadingHTTPServer):
    daemon_threads = True
    # Su Windows SO_REUSEADDR permette di legarsi a una porta gia' in ascolto:
    # li' serve l'uso esclusivo, altrimenti un secondo pannello parte senza errore.
    allow_reuse_address = os.name != "nt"
    demo_mode = False
    demo_dir = None
    config_path = None
    demo_locale_acceso = True

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def chiudi_demo(self):
        d = getattr(self, "demo_dir", None)
        if d:
            self.demo_dir = None
            shutil.rmtree(d, ignore_errors=True)


class Gestore(BaseHTTPRequestHandler):
    timeout = SOCKET_TIMEOUT

    def setup(self):
        super().setup()
        try:
            self.request.settimeout(SOCKET_TIMEOUT)
        except OSError:
            pass

    def log_message(self, *a):
        pass

    def end_headers(self):
        for k, v in SECURITY_HEADERS:
            self.send_header(k, v)
        super().end_headers()

    def _is_demo(self):
        return bool(getattr(self.server, "demo_mode", False))

    def _config_path(self):
        return getattr(self.server, "config_path", None)

    def _carica_cfg(self):
        return R.carica_config(self._config_path())

    def _json(self, codice, dati):
        b = json.dumps(dati, ensure_ascii=False).encode("utf-8")
        self.send_response(codice)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _porta(self):
        return self.server.server_port

    def _host_valido(self):
        porta = self._porta()
        host = (self.headers.get("Host") or "").strip().lower()
        return host in ("127.0.0.1:%d" % porta, "localhost:%d" % porta)

    def _origini_ammesse(self):
        porta = self._porta()
        return ("http://127.0.0.1:%d" % porta, "http://localhost:%d" % porta)

    def _origine_valida(self, obbligatoria=False):
        orig = (self.headers.get("Origin") or "").strip().lower()
        if not orig:
            return not obbligatoria
        return orig in self._origini_ammesse()

    def _sec_fetch_site_valido(self):
        sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        return (not sfs) or sfs in ("same-origin", "none")

    def _token_valido(self):
        atteso = getattr(self.server, "regista_token", None)
        if not isinstance(atteso, str) or not atteso:
            return False
        ricevuto = (self.headers.get("X-Regista-Token") or "").strip()
        return bool(ricevuto) and hmac.compare_digest(ricevuto, atteso)

    def _corpo(self):
        if self.headers.get("Transfer-Encoding"):
            raise _ErroreCorpo(411, "Transfer-Encoding non supportato; usa Content-Length")
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or raw_len == "":
            return ""
        try:
            n = int(raw_len)
        except ValueError:
            raise _ErroreCorpo(400, "Content-Length non valido")
        if n < 0:
            raise _ErroreCorpo(400, "Content-Length negativo")
        if n > MAX_CORPO:
            raise _ErroreCorpo(413, "richiesta troppo grande (massimo %d byte)" % MAX_CORPO)
        try:
            grezzo = self.rfile.read(n) if n else b""
        except (TimeoutError, OSError):
            raise _ErroreCorpo(408, "timeout lettura corpo richiesta")
        try:
            return grezzo.decode("utf-8")
        except UnicodeDecodeError:
            raise _ErroreCorpo(400, "corpo richiesta non in UTF-8 valido")

    def do_GET(self):
        if not self._host_valido():
            return self._json(403, {"errore": "host non ammesso"})
        if not self._origine_valida(obbligatoria=False):
            return self._json(403, {"errore": "origine non ammessa"})
        if not self._sec_fetch_site_valido():
            return self._json(403, {"errore": "contesto richiesta non ammesso"})
        parsed = urlsplit(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            with open(HTML, "rb") as fh:
                b = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if path.startswith("/api/"):
            if not self._token_valido():
                return self._json(403, {"errore": "token di sessione mancante o non valido"})
        if path == "/api/stato":
            self._json(200, stato_completo(aggiorna=False, config_path=self._config_path(), demo=self._is_demo()))
        elif path == "/api/inventario":
            cfg = self._carica_cfg()
            p_cfg = _config_pannello(cfg)
            inv_path = _percorso_config_opzionale(p_cfg.get("inventario"))
            has_script = True if self._is_demo() else (_percorso_config_opzionale(p_cfg.get("script_versioni")) is not None)
            if not inv_path:
                if self._is_demo():
                    return self._json(200, {
                        "configurato": True,
                        "script_versioni_configurato": True,
                        "percorso": "demo-inventory.md",
                        "aggiornato": time.strftime("%Y-%m-%d %H:%M"),
                        "testo": _demo_inventory_markdown(),
                    })
                return self._json(200, {
                    "configurato": False,
                    "script_versioni_configurato": has_script,
                    "percorso": None,
                    "aggiornato": None,
                    "testo": "",
                    "messaggio": "Inventario non configurato (imposta pannello.inventario in config.json).",
                })
            try:
                st = os.stat(inv_path)
                if not stat.S_ISREG(st.st_mode):
                    testo, agg = "Inventario non e' un file regolare: %s" % inv_path, None
                else:
                    with open(inv_path, encoding="utf-8") as fh:
                        testo = fh.read()
                    agg = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            except OSError as e:
                testo, agg = "Inventario non trovato: %s" % e, None
            self._json(200, {
                "configurato": True,
                "script_versioni_configurato": has_script,
                "percorso": "demo-inventory.md" if self._is_demo() else inv_path,
                "aggiornato": agg,
                "testo": testo,
            })
        elif path == "/api/live":
            self._json(200, _stato_live(self._carica_cfg(), demo=self._is_demo()))
        elif path == "/api/bilancio":
            qs = parse_qs(parsed.query)
            try:
                giorni = int((qs.get("giorni") or ["7"])[0])
                if giorni < 1:
                    giorni = 1
            except ValueError:
                giorni = 7
            self._json(200, _bilancio_arricchito(self._carica_cfg(), giorni))
        elif path == "/api/piani":
            self._json(200, _elenco_piani_dettagliato(self._carica_cfg()))
        elif path == "/api/locale":
            cfg = self._carica_cfg()
            self._json(200, _stato_locale(
                cfg,
                demo=self._is_demo(),
                demo_acceso=getattr(self.server, "demo_locale_acceso", True),
            ))
        elif path == "/api/backup":
            cfg = self._carica_cfg()
            if self._is_demo() and self.server.demo_dir:
                bdir = os.path.join(self.server.demo_dir, "config-backup")
            else:
                bdir = os.path.join(R.cartella_dati(cfg), "config-backup")
            self._json(200, _elenco_backup(bdir))
        elif path == "/api/instrada":
            qs = parse_qs(parsed.query)
            cat = (qs.get("categoria") or [""])[0]
            diff = (qs.get("difficolta") or [""])[0]
            escludi = (qs.get("escludi") or [""])[0].strip()
            cfg = self._carica_cfg()
            if self._is_demo():
                cfg = dict(cfg, _demo=True)
            categorie = (cfg.get("profili") or {}).get("categorie") or {}
            if cat not in categorie:
                return self._json(400, {"errore": "categoria non valida: %r" % cat, "categorie": list(categorie)})
            if diff not in ("facile", "media", "difficile"):
                return self._json(400, {"errore": "difficolta non valida: %r" % diff})
            try:
                stato = _leggi_quote_cache(cfg)
                sc = R.instrada(cfg, cat, diff, stato, set(x for x in escludi.split(",") if x))
            except SystemExit as e:
                return self._json(400, {"errore": str(e)})
            dati = [{"fornitore": n, **s} for n, s in sc]
            self._json(200, dati)
        elif path == "/api/ping":
            self._json(200, _leggi_ping_righe(self._carica_cfg()))
        else:
            self._json(404, {"errore": "non trovato"})

    def do_POST(self):
        # protezione CSRF, DNS rebinding e accesso locale: Host, Origin, X-Regista e X-Regista-Token
        if not self._host_valido():
            return self._json(403, {"errore": "host non ammesso"})
        if not self._origine_valida(obbligatoria=True):
            return self._json(403, {"errore": "origine non ammessa"})
        if not self._sec_fetch_site_valido():
            return self._json(403, {"errore": "contesto richiesta non ammesso"})
        if self.headers.get("X-Regista") != "1":
            return self._json(403, {"errore": "header X-Regista mancante o non valido"})
        if not self._token_valido():
            return self._json(403, {"errore": "token di sessione mancante o non valido"})
        path = urlsplit(self.path).path
        if path == "/api/config":
            try:
                corpo = self._corpo()
                nuovo = json.loads(corpo)
            except _ErroreCorpo as e:
                return self._json(e.codice, {"ok": False, "errore": e.messaggio, "errori": [e.messaggio]})
            except ValueError as e:
                return self._json(400, {"ok": False, "errori": ["JSON non valido: %s" % e]})
            is_demo = self._is_demo()
            errori = R.valida(nuovo, demo=is_demo)
            if errori:
                return self._json(400, {"ok": False, "errori": errori})
            with _LOCK_CONFIG:
                target_cfg = self._config_path() or R.CONFIG
                if is_demo and self.server.demo_dir:
                    nuovo.setdefault("esecuzione", {})["cartella_dati"] = self.server.demo_dir
                    bdir = os.path.join(self.server.demo_dir, "config-backup")
                else:
                    bdir = os.path.join(R.cartella_dati(nuovo), "config-backup")
                _crea_backup_file(target_cfg, bdir)
                R.scrivi_json(target_cfg, nuovo)
                if not is_demo:
                    R.cmd_sincronizza()
            return self._json(200, {
                "ok": True,
                "stato": stato_completo(aggiorna=False, config_path=self._config_path(), demo=is_demo),
            })
        if path == "/api/instrada/simula":
            try:
                corpo = self._corpo()
                req = json.loads(corpo) if corpo.strip() else {}
            except _ErroreCorpo as e:
                return self._json(e.codice, {"ok": False, "errore": e.messaggio})
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": "JSON non valido: %s" % e})
            if not isinstance(req, dict):
                return self._json(400, {"ok": False, "errore": "il corpo deve essere un oggetto JSON"})
            is_demo = self._is_demo()
            su_bozza = isinstance(req.get("config"), dict)
            if su_bozza:
                bozza = req["config"]
                errori = R.valida(bozza, demo=is_demo)
                if errori:
                    return self._json(400, {"ok": False, "errore": errori[0], "errori": errori})
                cfg_eval = json.loads(json.dumps(bozza))
                if is_demo and self.server.demo_dir:
                    cfg_eval.setdefault("esecuzione", {})["cartella_dati"] = self.server.demo_dir
                    cfg_eval["_demo"] = True
                    inv_cfg = (cfg_eval.get("instradamento") or {}).get("inventario")
                    if isinstance(inv_cfg, dict):
                        mod_dir = os.path.join(self.server.demo_dir, "modelli")
                        inv_cfg["file"] = os.path.join(mod_dir, "inventario.json")
                        inv_cfg["ping_txt"] = os.path.join(mod_dir, "ping.txt")
            else:
                cfg_eval = self._carica_cfg()
                if is_demo:
                    cfg_eval = dict(cfg_eval, _demo=True)

            categorie = (cfg_eval.get("profili") or {}).get("categorie") or {}
            cat = str(req.get("categoria") or "").strip()
            if cat not in categorie:
                return self._json(400, {"ok": False, "errore": "categoria non valida: %r" % cat, "categorie": list(categorie)})

            rub = None
            raw_rub = req.get("rubrica")
            if raw_rub is not None and raw_rub != "":
                try:
                    if isinstance(raw_rub, (list, tuple)):
                        if len(raw_rub) != 3 or not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 2 for v in raw_rub):
                            raise ValueError("rubrica richiede 3 interi 0-2 (apertura, dominio, rischio)")
                        rub = tuple(raw_rub)
                    else:
                        rub = X.leggi_rubrica(raw_rub)
                except ValueError as e:
                    return self._json(400, {"ok": False, "errore": str(e)})

            raw_diff = str(req.get("difficolta") or "").strip().lower()
            diff = R._NORM_DIFF.get(raw_diff, raw_diff) if raw_diff else None
            if diff is not None and diff not in ("facile", "media", "difficile"):
                return self._json(400, {"ok": False, "errore": "difficolta non valida: %r" % diff})

            raw_ruolo = str(req.get("ruolo") or "normale").strip().lower()
            ruolo = R._NORM_RUOLO.get(raw_ruolo, raw_ruolo)
            if ruolo not in ("normale", "esame", "finale"):
                return self._json(400, {"ok": False, "errore": "ruolo non valido: %r" % ruolo})

            verifica = bool(req.get("verifica"))
            criteri = bool(req.get("criteri"))
            controllo = "script" if verifica else ("criteri" if criteri else "regista")

            raw_esc = req.get("escludi")
            if isinstance(raw_esc, list):
                escludi_set = {str(x).strip() for x in raw_esc if str(x).strip()}
            else:
                escludi_set = {x.strip() for x in str(raw_esc or "").split(",") if x.strip()}

            try:
                n_file = max(0, int(req.get("n_file") or 0))
            except (TypeError, ValueError):
                return self._json(400, {"ok": False, "errore": "n_file deve essere un intero >= 0"})
            try:
                if req.get("ctx_tok") is not None and req.get("ctx_tok") != "":
                    ctx_tok = max(0, int(req["ctx_tok"]))
                elif req.get("ctx_tok_k") is not None and req.get("ctx_tok_k") != "":
                    ctx_tok = max(0, int(round(float(req["ctx_tok_k"]) * 1000)))
                elif req.get("input_kb") is not None and req.get("input_kb") != "":
                    ctx_tok = max(0, int(round(float(req["input_kb"]) * 1024 / 3.5)))
                else:
                    ctx_tok = 0
            except (TypeError, ValueError):
                return self._json(400, {"ok": False, "errore": "dimensione contesto non valida"})

            stato = _leggi_quote_cache(cfg_eval)
            tutti = bool(req.get("tutti", True))
            if X.instradamento_attivo(cfg_eval):
                try:
                    piano = X.pianifica(
                        R, cfg_eval, stato,
                        categoria=cat, difficolta=diff, rubrica=rub,
                        ruolo=ruolo, controllo=controllo, escludi=escludi_set,
                        n_file=n_file, ctx_tok=ctx_tok,
                    )
                except (SystemExit, ValueError) as e:
                    return self._json(400, {"ok": False, "errore": str(e)})
                sc = R._scelte_da_piano(piano)
                bracci = [{"fornitore": n, **s} for n, s in sc]
                buf = io.StringIO()
                R._stampa_piano(piano, tutti=tutti, stream=buf)
                return self._json(200, {
                    "ok": True,
                    "modo_motore": "costo_atteso",
                    "su_bozza": su_bozza,
                    "categoria": piano["categoria"],
                    "macro": piano["macro"],
                    "difficolta": piano["difficolta"],
                    "fonte_difficolta": piano["fonte_difficolta"],
                    "rubrica": piano["rubrica"],
                    "ruolo": piano["ruolo"],
                    "controllo": piano["controllo"],
                    "q_min": piano["q_min"],
                    "p7": piano["p7"],
                    "gate": piano["gate"],
                    "lambda": piano["lambda"],
                    "avvisi": piano["avvisi"],
                    "scelto": piano["scelto"]["chiave"] if piano["scelto"] else None,
                    "modo": piano["modo"],
                    "bracci": bracci,
                    "spiegazione": buf.getvalue().strip(),
                })
            try:
                eff_diff = diff or "media"
                sc = R._instrada_classico(cfg_eval, cat, eff_diff, stato, escludi_set)
            except (SystemExit, ValueError) as e:
                return self._json(400, {"ok": False, "errore": str(e)})
            bracci = [{"fornitore": n, **s} for n, s in sc]
            scelto = next((x for x in bracci if x.get("disponibile") and x.get("soglia_ok")), None)
            spieg = "Classic routing (instradamento.attivo=false): category %s, difficulty %s. %s" % (
                cat, eff_diff,
                ("Chosen: %s (%s, score %s, cost %s)" % (
                    scelto["fornitore"], scelto.get("etichetta") or scelto.get("modello"),
                    scelto.get("punteggio"), scelto.get("costo"),
                )) if scelto else "No available model meets the classic threshold.",
            )
            return self._json(200, {
                "ok": True,
                "modo_motore": "classico",
                "su_bozza": su_bozza,
                "categoria": cat,
                "difficolta": eff_diff,
                "fonte_difficolta": "classico",
                "rubrica": None,
                "ruolo": ruolo,
                "controllo": controllo,
                "q_min": None,
                "avvisi": [],
                "scelto": (scelto.get("id") if scelto else None),
                "modo": "classico",
                "bracci": bracci,
                "spiegazione": spieg,
            })
        if path == "/api/esito":
            try:
                corpo = self._corpo()
                req = json.loads(corpo)
            except _ErroreCorpo as e:
                return self._json(e.codice, {"ok": False, "errore": e.messaggio})
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": "JSON non valido: %s" % e})
            if not isinstance(req, dict):
                return self._json(400, {"ok": False, "errore": "il corpo deve essere un oggetto JSON"})
            try:
                ident = R.nome_sicuro(str(req.get("id") or "").strip(), "id")
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": str(e)})
            raw_val = str(req.get("valore") or "").strip().lower()
            valore = R._NORM_ESITO.get(raw_val, raw_val)
            if valore not in ("ok", "rifatto", "scartato"):
                return self._json(400, {"ok": False, "errore": "valore esito non valido: %r (ammessi: ok, rifatto, scartato)" % raw_val})
            nota = str(req.get("nota") or "")[:300]
            cfg = self._carica_cfg()
            R.registra(cfg, {"evento": "esito", "id": ident, "esito_regista": valore, "nota": nota})
            return self._json(200, {
                "ok": True,
                "id": ident,
                "valore": valore,
                "stato": stato_completo(aggiorna=False, config_path=self._config_path(), demo=self._is_demo()),
            })
        if path == "/api/backup/ripristina":
            try:
                corpo = self._corpo()
                req = json.loads(corpo)
            except _ErroreCorpo as e:
                return self._json(e.codice, {"ok": False, "errore": e.messaggio})
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": "JSON non valido: %s" % e})
            if not isinstance(req, dict):
                return self._json(400, {"ok": False, "errore": "il corpo deve essere un oggetto JSON"})
            nome = str(req.get("nome") or "").strip()
            try:
                R.nome_sicuro(nome, "backup")
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": str(e)})
            if not nome.endswith(".json"):
                return self._json(400, {"ok": False, "errore": "nome backup non valido"})
            is_demo = self._is_demo()
            with _LOCK_CONFIG:
                cfg_cur = self._carica_cfg()
                target_cfg = self._config_path() or R.CONFIG
                if is_demo and self.server.demo_dir:
                    bdir = os.path.join(self.server.demo_dir, "config-backup")
                else:
                    bdir = os.path.join(R.cartella_dati(cfg_cur), "config-backup")
                try:
                    src_bak = R.percorso_confinato(bdir, nome)
                except ValueError as e:
                    return self._json(400, {"ok": False, "errore": str(e)})
                if not os.path.isfile(src_bak):
                    return self._json(404, {"ok": False, "errore": "backup non trovato: %s" % nome})
                try:
                    with open(src_bak, encoding="utf-8") as fh:
                        ripristinato = json.load(fh)
                except (OSError, ValueError) as e:
                    return self._json(400, {"ok": False, "errore": "backup illeggibile: %s" % e})
                errori = R.valida(ripristinato, demo=is_demo)
                if errori:
                    return self._json(400, {"ok": False, "errore": errori[0], "errori": errori})
                if is_demo and self.server.demo_dir:
                    ripristinato.setdefault("esecuzione", {})["cartella_dati"] = self.server.demo_dir
                bak_corrente = _crea_backup_file(target_cfg, bdir)
                R.scrivi_json(target_cfg, ripristinato)
                if not is_demo:
                    R.cmd_sincronizza()
            return self._json(200, {
                "ok": True,
                "ripristinato": nome,
                "backup_corrente": bak_corrente,
                "backups": _elenco_backup(bdir),
                "stato": stato_completo(aggiorna=False, config_path=self._config_path(), demo=is_demo),
            })
        if path == "/api/ping":
            try:
                corpo = self._corpo()
                req = json.loads(corpo) if corpo.strip() else {}
            except _ErroreCorpo as e:
                return self._json(e.codice, {"ok": False, "errore": e.messaggio})
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": "JSON non valido: %s" % e})
            if not isinstance(req, dict):
                return self._json(400, {"ok": False, "errore": "il corpo deve essere un oggetto JSON"})
            cfg = self._carica_cfg()
            fornitori = cfg.get("fornitori") or {}
            raw_f = req.get("fornitore")
            nome = str(raw_f).strip() if raw_f is not None else ""
            if nome in ("", "*", "all", "tutti"):
                nome = None
            if nome is not None:
                if not _NOME_SICURO_RE.match(nome) or nome not in fornitori:
                    return self._json(400, {"ok": False, "errore": "fornitore sconosciuto: %r" % nome})
            if self._is_demo():
                ping_path = os.path.join(R.cartella_dati(cfg), "modelli", "ping.txt")
                if not os.path.exists(ping_path):
                    _scrivi_file_demo(ping_path, _demo_ping_text())
                righe = _leggi_ping_righe(cfg)
                if nome:
                    righe_f = [r for r in righe if r.get("fornitore") == nome]
                    esito = "[DEMO] %s ping ok in 0.4s (simulated probe, no external CLI invoked)" % nome
                else:
                    righe_f = righe
                    esito = "[DEMO] ping simulated for %d arms (no external CLI invoked)" % len(righe)
                return self._json(200, {
                    "ok": True,
                    "demo": True,
                    "fornitore": nome,
                    "esito": esito,
                    "righe": righe_f if nome and righe_f else righe,
                    "stato": stato_completo(aggiorna=False, config_path=self._config_path(), demo=True),
                })
            if not _SEM_COSTOSI.acquire(blocking=False):
                return self._json(429, {"ok": False, "errore": "troppe operazioni concorrenti in corso"})
            try:
                if nome:
                    r = subprocess.run([sys.executable, REGISTA_PY, "verifica", nome],
                                       shell=False, capture_output=True, text=True, timeout=600)
                    esito_txt = (r.stdout + r.stderr).strip()
                else:
                    logs = []
                    res_inv = X.esegui_ping(R, cfg, stampa=logs.append)
                    if res_inv is None:
                        return self._json(400, {"ok": False, "errore": "\n".join(logs) or "ping non disponibile"})
                    esito_txt = "\n".join(logs).strip() or "ping completato"
            except subprocess.TimeoutExpired:
                return self._json(504, {"ok": False, "errore": "timeout durante il ping"})
            except OSError as e:
                return self._json(500, {"ok": False, "errore": "errore avvio ping: %s" % e})
            finally:
                _SEM_COSTOSI.release()
            return self._json(200, {
                "ok": True,
                "fornitore": nome,
                "esito": esito_txt,
                "righe": _leggi_ping_righe(cfg),
                "stato": stato_completo(aggiorna=False, config_path=self._config_path(), demo=False),
            })
        if path in ("/api/locale/avvia", "/api/locale/ferma"):
            azione = "avvia" if path.endswith("/avvia") else "ferma"
            try:
                corpo = self._corpo()
                req = json.loads(corpo) if corpo.strip() else {}
            except _ErroreCorpo as e:
                return self._json(e.codice, {"ok": False, "errore": e.messaggio})
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": "JSON non valido: %s" % e})
            if not isinstance(req, dict):
                req = {}
            cfg = self._carica_cfg()
            if self._is_demo():
                self.server.demo_locale_acceso = (azione == "avvia")
                msg = "[DEMO] Local model server %s (simulated)" % ("started" if azione == "avvia" else "stopped")
                return self._json(200, {
                    "ok": True,
                    "demo": True,
                    "messaggio": msg,
                    "locale": _stato_locale(cfg, demo=True, demo_acceso=self.server.demo_locale_acceso),
                })
            if QL is None:
                return self._json(400, {"ok": False, "errore": "qwen_locale non disponibile"})
            L = cfg.get("locale") or {}
            if not L.get("porta"):
                return self._json(400, {"ok": False, "errore": "locale.porta non configurata"})
            if not _SEM_COSTOSI.acquire(blocking=False):
                return self._json(429, {"ok": False, "errore": "troppe operazioni concorrenti in corso"})
            try:
                if azione == "avvia":
                    livello = str(req.get("livello") or "basso").strip()
                    QL.avvia_server(cfg, L, livello=livello)
                    msg = "Modello locale avviato"
                else:
                    QL.ferma(cfg, L)
                    msg = "Modello locale fermato"
            except (SystemExit, Exception) as e:  # noqa: BLE001
                return self._json(500, {"ok": False, "errore": str(e)})
            finally:
                _SEM_COSTOSI.release()
            return self._json(200, {
                "ok": True,
                "messaggio": msg,
                "locale": _stato_locale(cfg, demo=False),
            })
        if path == "/api/piani/nuovo":
            try:
                corpo = self._corpo()
                req = json.loads(corpo)
            except _ErroreCorpo as e:
                return self._json(e.codice, {"ok": False, "errore": e.messaggio})
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": "JSON non valido: %s" % e})
            if not isinstance(req, dict):
                return self._json(400, {"ok": False, "errore": "il corpo deve essere un oggetto JSON"})
            titolo = str(req.get("titolo") or req.get("tema") or "").strip()
            if not titolo:
                return self._json(400, {"ok": False, "errore": "titolo piano obbligatorio"})
            if len(titolo) > 160:
                titolo = titolo[:160]
            cfg = self._carica_cfg()
            slug = re.sub(r"[^a-z0-9]+", "-", titolo.lower()).strip("-")[:50] or "piano"
            piani_dir = X._dir_piani(R, cfg)
            base_name = "%s-%s" % (time.strftime("%Y-%m-%d"), slug)
            fname = R.nome_sicuro("%s.md" % base_name, "piano")
            p = R.percorso_confinato(piani_dir, fname)
            suffix = 2
            while os.path.exists(p) and suffix < 100:
                fname = R.nome_sicuro("%s-%d.md" % (base_name, suffix), "piano")
                p = R.percorso_confinato(piani_dir, fname)
                suffix += 1
            if os.path.exists(p):
                return self._json(409, {"ok": False, "errore": "esiste gia' un piano con questo nome"})
            contenuto = X.MODELLO_PIANO.replace("{tema}", titolo).replace("{quando}", time.strftime("%Y-%m-%d %H:%M"))
            X._scrivi_atomico(p, contenuto)
            return self._json(200, {
                "ok": True,
                "nome": fname,
                "file": p,
                "piani": _elenco_piani_dettagliato(cfg),
            })
        if path == "/api/piani/segna":
            try:
                corpo = self._corpo()
                req = json.loads(corpo)
            except _ErroreCorpo as e:
                return self._json(e.codice, {"ok": False, "errore": e.messaggio})
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": "JSON non valido: %s" % e})
            if not isinstance(req, dict):
                return self._json(400, {"ok": False, "errore": "il corpo deve essere un oggetto JSON"})
            piano_nome = str(req.get("piano") or "").strip()
            ident = str(req.get("id") or "").strip()
            raw_stato = str(req.get("stato") or "").strip().lower()
            stato_norm = X._STATI_ALIAS.get(raw_stato, raw_stato)
            if not piano_nome or not ident:
                return self._json(400, {"ok": False, "errore": "richiesti 'piano' e 'id'"})
            if stato_norm not in X.STATI:
                return self._json(400, {"ok": False, "errore": "stato non valido: %r (ammessi: %s)" % (raw_stato, ", ".join(X.STATI))})
            cfg = self._carica_cfg()
            try:
                trovati = X._cerca_piani(R, cfg, piano_nome)
            except ValueError as e:
                return self._json(400, {"ok": False, "errore": str(e)})
            if not trovati:
                return self._json(404, {"ok": False, "errore": "piano non trovato: %s" % piano_nome})
            if len(trovati) > 1:
                return self._json(400, {"ok": False, "errore": "piano ambiguo: %s" % piano_nome})
            p = trovati[0]
            try:
                with open(p, encoding="utf-8") as fh:
                    righe = fh.read().splitlines()
            except OSError as e:
                return self._json(500, {"ok": False, "errore": "impossibile leggere il piano: %s" % e})
            fatto = False
            for i, r in enumerate(righe):
                if r.startswith("|") and not re.match(r"^\|\s*-+", r):
                    celle = r.strip().strip("|").split("|")
                    if celle[0].strip() == ident and len(celle) > 1:
                        celle[1] = " %s " % stato_norm
                        righe[i] = "|" + "|".join(celle) + "|"
                        fatto = True
            if not fatto:
                return self._json(404, {"ok": False, "errore": "compito non trovato nel piano: %s" % ident})
            X._scrivi_atomico(p, "\n".join(righe) + "\n")
            return self._json(200, {
                "ok": True,
                "piano": piano_nome,
                "id": ident,
                "stato": stato_norm,
                "piani": _elenco_piani_dettagliato(cfg),
            })
        if path == "/api/inventario/versioni":
            if self._is_demo():
                return self._json(200, {
                    "ok": True,
                    "righe": [
                        ["python3", "3.12.0 (demo)"],
                        ["git", "2.45.0 (demo)"],
                        ["node", "22.0.0 (demo)"],
                        ["local-llm", "ready (demo)"],
                    ],
                    "quando": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
            cfg = self._carica_cfg()
            scr_path = _percorso_config_opzionale(_config_pannello(cfg).get("script_versioni"))
            if not scr_path:
                return self._json(400, {"ok": False, "errore": "non configurato"})
            try:
                st = os.stat(scr_path)
            except OSError:
                return self._json(400, {"ok": False, "errore": "script non trovato"})
            if not stat.S_ISREG(st.st_mode):
                return self._json(400, {"ok": False, "errore": "script_versioni deve essere un file regolare"})
            if os.access(scr_path, os.X_OK):
                cmd = [scr_path]
            elif scr_path.endswith(".sh"):
                cmd = [shutil.which("bash") or "/bin/bash", scr_path]
            elif scr_path.endswith(".py"):
                cmd = [sys.executable, scr_path]
            else:
                return self._json(400, {"ok": False, "errore": "script_versioni non eseguibile"})
            if not _SEM_COSTOSI.acquire(blocking=False):
                return self._json(429, {"ok": False, "errore": "troppe operazioni concorrenti in corso"})
            try:
                r = subprocess.run(cmd, shell=False, capture_output=True, text=True, timeout=300)
            except subprocess.TimeoutExpired:
                return self._json(504, {"ok": False, "errore": "timeout nella verifica versioni"})
            except OSError as e:
                return self._json(500, {"ok": False, "errore": "errore avvio verifica versioni: %s" % e})
            finally:
                _SEM_COSTOSI.release()
            righe = [l.split("\t", 1) for l in r.stdout.splitlines() if "\t" in l]
            return self._json(200, {"ok": True, "righe": righe, "quando": time.strftime("%Y-%m-%d %H:%M:%S")})
        if path == "/api/quote":
            if self._is_demo():
                if self.server.demo_dir:
                    quote_src = os.path.join(DEMO_DATA_DIR, "quote.json")
                    if os.path.isfile(quote_src):
                        delta = _calcola_delta_demo(quote_src)
                        with open(quote_src, encoding="utf-8") as fh:
                            contenuto = fh.read()
                        _scrivi_file_demo(os.path.join(self.server.demo_dir, "quote.json"), _shift_iso_testo(contenuto, delta))
                dati = stato_completo(aggiorna=False, config_path=self._config_path(), demo=True)
                dati["ping_claude"] = {"demo": "simulated (no external CLI invoked)"}
                return self._json(200, dati)
            if not _SEM_COSTOSI.acquire(blocking=False):
                return self._json(429, {"errore": "troppe operazioni concorrenti in corso"})
            try:
                try:
                    ping = R.ping_quote_claude(self._carica_cfg())
                except Exception as e:  # noqa: BLE001
                    ping = {"errore": str(e)}
                dati = stato_completo(forza=True, aggiorna=True, config_path=self._config_path(), demo=False)
                dati["ping_claude"] = ping
                return self._json(200, dati)
            finally:
                _SEM_COSTOSI.release()
        if path.startswith("/api/verifica/"):
            nome = unquote(path.rsplit("/", 1)[1])
            fornitori = self._carica_cfg().get("fornitori") or {}
            if not _NOME_SICURO_RE.match(nome) or nome not in fornitori:
                return self._json(400, {"errore": "fornitore sconosciuto: %r" % nome})
            if self._is_demo():
                stato = stato_completo(aggiorna=False, config_path=self._config_path(), demo=True)
                return self._json(200, {
                    "esito": "[DEMO] %s ok in 0.4s READY (synthetic probe, no external CLI invoked)" % nome,
                    "stato": stato,
                })
            if not _SEM_COSTOSI.acquire(blocking=False):
                return self._json(429, {"errore": "troppe operazioni concorrenti in corso"})
            try:
                r = subprocess.run([sys.executable, REGISTA_PY, "verifica", nome],
                                   shell=False, capture_output=True, text=True, timeout=600)
            except subprocess.TimeoutExpired:
                return self._json(504, {"errore": "timeout nella verifica di %s" % nome})
            except OSError as e:
                return self._json(500, {"errore": "errore avvio verifica: %s" % e})
            finally:
                _SEM_COSTOSI.release()
            return self._json(200, {
                "esito": (r.stdout + r.stderr).strip(),
                "stato": stato_completo(aggiorna=False, config_path=self._config_path(), demo=False),
            })
        self._json(404, {"errore": "non trovato"})


def crea_server(porta=8765, demo=False, token=None):
    """Crea e configura l'istanza HTTP del pannello (opzionalmente in modalita' demo)."""
    demo_dir = None
    config_path = None
    if demo:
        demo_dir, config_path = prepara_ambiente_demo()
    try:
        srv = _ServerPannello(("127.0.0.1", porta), Gestore)
    except Exception:
        if demo_dir:
            shutil.rmtree(demo_dir, ignore_errors=True)
        raise
    srv.regista_token = token or secrets.token_urlsafe(32)
    srv.demo_mode = bool(demo)
    srv.demo_dir = demo_dir
    srv.config_path = config_path
    return srv


_ERRNO_PORTA_OCCUPATA = {48, 98, 10048, 10013}  # EADDRINUSE macOS/Linux, WSAEADDRINUSE/WSAEACCES


def _porta_occupata(exc):
    import errno
    return isinstance(exc, OSError) and (exc.errno == errno.EADDRINUSE or exc.errno in _ERRNO_PORTA_OCCUPATA
                                         or getattr(exc, "winerror", None) in _ERRNO_PORTA_OCCUPATA)


def percorso_token(porta, cfg=None):
    """File runtime privato (0600) con il token URL del pannello vero in ascolto su <porta>."""
    try:
        cfg = cfg if cfg is not None else R.carica_config()
        d = R.cartella_dati(cfg)
    except Exception:  # noqa: BLE001  config assente o illeggibile: cartella dati predefinita
        d = os.path.expanduser("~/.local/share/regista")
        if P is not None:
            P.assicura_dir_privata(d)
        else:
            os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, "pannello-%d.token" % int(porta))


def _scrivi_token(path, token):
    if P is not None:
        P.scrivi_atomico(path, token + "\n", mode=0o600)
    else:  # pragma: no cover
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")


def _leggi_token(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def token_funziona(porta, token, timeout=5.0):
    """True se il pannello in ascolto su 127.0.0.1:<porta> accetta il token (GET autenticata)."""
    if not token:
        return False
    import urllib.request
    req = urllib.request.Request("http://127.0.0.1:%d/api/backup" % int(porta),
                                 headers={"X-Regista-Token": token})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _apri_browser(url):
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass


def avvia(porta=8765, apri_browser=True, demo=False, token_path=None):
    """Avvia il pannello. Ritorna il codice di uscita (0 ok, 2 porta occupata da altro)."""
    t = R.t
    try:
        srv = crea_server(porta=porta, demo=demo)
    except OSError as e:
        if not _porta_occupata(e):
            raise
        tp = token_path or percorso_token(porta)
        tok = "" if demo else _leggi_token(tp)
        if tok and token_funziona(porta, tok):
            url = "http://127.0.0.1:%d/#t=%s" % (porta, tok)
            print(t("panel.already_running", url=url), flush=True)
            if apri_browser:
                _apri_browser(url)
            return 0
        sys.stderr.write(t("panel.port_busy", porta=porta))
        sys.stderr.flush()
        return 2
    url = "http://127.0.0.1:%d/#t=%s" % (srv.server_port, srv.regista_token)
    tp = None
    if not demo:
        tp = token_path or percorso_token(srv.server_port)
        try:
            _scrivi_token(tp, srv.regista_token)
        except OSError:
            tp = None
    if demo:
        print("Director panel (DEMO) at %s (Ctrl+C to stop)" % url, flush=True)
    else:
        print("Director panel at %s (Ctrl+C to stop)" % url, flush=True)
    if apri_browser:
        threading.Timer(0.5, lambda: _apri_browser(url)).start()
    term_prec = None
    if tp and threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM"):
        def _su_term(_s, _f):
            raise KeyboardInterrupt
        try:
            term_prec = signal.signal(signal.SIGTERM, _su_term)  # chiusura pulita: rimuove il file token
        except (ValueError, OSError):
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        srv.chiudi_demo()
        if term_prec is not None:
            try:
                signal.signal(signal.SIGTERM, term_prec)
            except (ValueError, OSError):
                pass
        if tp and _leggi_token(tp) == srv.regista_token:
            try:
                os.remove(tp)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="pannello_server.py",
                                 description="Local director panel server (127.0.0.1 only).")
    ap.add_argument("porta", nargs="?", type=int, default=8765, help="local port (default 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open browser")
    ap.add_argument("--demo", action="store_true", help="start with synthetic demo data in a temp directory")
    arg = ap.parse_args()
    if not 1024 <= arg.porta <= 65535:
        ap.error("invalid port: use a number between 1024 and 65535")
    sys.exit(avvia(arg.porta, not arg.no_browser, demo=arg.demo))
