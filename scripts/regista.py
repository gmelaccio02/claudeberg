#!/usr/bin/env python3
"""regista - smista i compiti agli operai secondo config.json.

Comandi (alias inglesi tra parentesi):
  regista esegui (run) "compito" --categoria/--category C
                 [--rubrica/--rubric A,D,R | --difficolta/--difficulty D] --cwd DIR
                 [--ruolo/--role normale|esame|finale] [--verifica/--verify "comando"]
                 [--criteri/--criteria FILE] [--modello/--model M --effort E]
                 [--fornitore/--provider F] [--escludi/--exclude f1,f2] [--secco/--dry-run]
      Instradamento a costo atteso (config.instradamento): qualita' stimata, prezzo ombra
      della quota, tempo, rifacimento e verifica; cascata sui facili/medi con controllo.
  regista instrada (route) --categoria/--category C [--rubrica/--rubric A,D,R] [--demo] [...]
      Mostra candidati con q, E[C] e componenti; --demo usa dati sintetici senza CLI esterne.
  regista inventario (inventory) [--ping]     modelli verificati col ping (KO <= 7 giorni = escluso)
  regista pulisci-registro (clean-log) [--applica]  completa campi e rietichetta errori di rete
  regista quote (quotas) [--json] [--forza]   stato delle quote di ogni fornitore
  regista stato (status)                      fornitori, disponibilita', ultime deleghe
  regista verifica (probe) [FORNITORE]        prova rapida dei fornitori
  regista sincronizza-agenti (sync-agents)    aggiorna i subagenti Claude dal config
  regista esito (outcome) ID VALORE [--nota]  registra esito di qualita' su una delega
  regista bilancio (report) [--giorni N]      report aggregato e token risparmiati
  regista piano (plan) [nuovo|mostra|segna]   gestione piani condivisi
  regista controlla (check) ...               verificatori deterministici a zero token
  regista misura (measure) FILE [FILE ...]    stima token dei file di testo e confronto soglia
  regista pannello (panel) [--porta 8765]     apre il pannello di configurazione
  regista config                              stampa il percorso del config

Solo libreria standard: funziona con qualsiasi Python 3.10+.
"""
import argparse
import collections
from contextlib import contextmanager
import copy
import csv
import datetime as dt
import glob
import inspect
import io
import json
import os
import random
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

QUI = os.path.dirname(os.path.abspath(__file__))  # bootstrap; stessa regola di PLAT.cartella_script
if QUI not in sys.path:
    sys.path.insert(0, QUI)
import _i18n as I18N  # noqa: E402
import _piattaforma as PLAT  # noqa: E402  (primitive multipiattaforma: lock, processi, percorsi)

QUI = PLAT.cartella_script(__file__)

t = I18N.t

PLAT.console_utf8()
RADICE = PLAT.radice_skill(__file__)
CONFIG_ESEMPIO = os.path.join(RADICE, "config.example.json")
CONFIG = PLAT.percorso_config(__file__)
_RE_NOME_SICURO = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_RE_ISO_SHIFT = re.compile(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\b")
_RE_ENV_VAR = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PATTERN_QUOTA_PREDEFINITO = (
    r"RESOURCE_EXHAUSTED|quota[ _-]?(exceeded|exhausted|reached)|rate[ _.-]?limit"
    r"|limit (reached|exceeded)|usage limit|third-party usage limit|individual quota"
    r"|hit your limit|insufficient_quota|insufficient[ _-]?credits|too many requests|\b429\b"
)
_PATTERN_LOGIN_PREDEFINITO = (
    r"unauthenticated|unauthorized|not logged in|please (log|sign) in"
    r"|OAuth.*(expired|invalid|failed|error|required)|failed to authenticate"
    r"|invalid[ _-]?api[ _-]?key|please run /login|\b401\b"
)
_PATTERN_CONFIG_PREDEFINITO = (
    r"invalid model selection|not recognized as a known model"
    r"|unknown model|unsupported model|invalid[ _-]?model\b"
    r"|model\s+['\"`]?[\w.:/-]+['\"`]?\s+(?:not found|does not exist|is not available|is not supported)"
)
_RE_DETTAGLIO_CAUSA = re.compile(r"error|usage limit|turn\.failed", re.I)
_RE_DETTAGLIO_RESET = re.compile(r"resets?\s+(?:in|at|\d)|try again in|retry in|\|\d{10}\b", re.I)
_PREZZO_PRUDENTE_MTOK = {"input": 3.0, "output": 15.0}
_EFFORT_SUFFISSI = ("/low", "/medium", "/high", "/xhigh", "/basso", "/medio", "/alto", "/massimo")
_PARSER_CLI_VALIDI = ("testo", "agy-stream", "claude-stream", "codex-json", "jsonl")
_QUOTA_METODI_VALIDI = ("agy-usage", "codex-sessioni", "errore", "errori", "locale", "budget")


def _senza_strumenti(f):
    """True se il fornitore non dispone di strumenti (file/comandi/web), come il modello locale."""
    if not isinstance(f, dict):
        return False
    if f.get("strumenti") is False:
        return True
    if f.get("strumenti") is True:
        return False
    return f.get("tipo") == "openai" or (f.get("quota") or {}).get("metodo") == "locale"


def _pattern_fornitore(f, campo, predefinito):
    pat = f.get(campo)
    if pat is not None:
        return pat
    if (f.get("quota") or {}).get("metodo") == "locale":
        return "a^"
    return predefinito


def _risolvi_modello(f, livello):
    """Risolve (modello, effort, etichetta) da livello (stringa o dict di scelta)."""
    if isinstance(livello, dict):
        m = livello
    else:
        m = f["modelli"].get(livello) or f["modelli"][f.get("livello_predefinito", "basso")]
    modello, effort = (m["modello"], m.get("effort", "")) if isinstance(m, dict) else (m, "")
    etichetta = (m.get("etichetta") if isinstance(m, dict) else None) or (
        modello + ("/" + effort if effort else "")
    )
    return modello, effort, etichetta


def _compat_estensioni(mod):
    """Assicura compatibilita' di estensioni.py con fornitori tipo 'openai' e 'strumenti: false'."""
    if mod is None or getattr(mod, "_regista_compat_openai", False):
        return mod
    orig_chiave = getattr(mod, "_chiave_inventario", None)
    if callable(orig_chiave):
        def _chiave_sicura(cfg, b):
            f = (cfg.get("fornitori") or {}).get(b["fornitore"]) or {}
            if f.get("tipo") == "openai" or not f.get("comando"):
                return None
            return orig_chiave(cfg, b)
        mod._chiave_inventario = _chiave_sicura
    orig_cap = getattr(mod, "capacita", None)
    if callable(orig_cap):
        def _cap_sicura(cfg, pid):
            cap = orig_cap(cfg, pid)
            p = ((cfg.get("profili") or {}).get("modelli") or {}).get(pid) or {}
            f = (cfg.get("fornitori") or {}).get(p.get("fornitore")) or {}
            if _senza_strumenti(f) and cap.get("strumenti") is not False:
                cap = dict(cap, strumenti=False)
            return cap
        mod.capacita = _cap_sicura
    mod._regista_compat_openai = True
    return mod


def _compat_estensioni_se_caricato():
    mod = sys.modules.get("estensioni")
    if mod is not None:
        _compat_estensioni(mod)


# ---------------------------------------------------------------- utilita'
def ora():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def da_iso(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def espandi(p):
    return PLAT.espandi(p)


def percorso_progetto(p):
    """Like espandi(), but relative paths are resolved against the repository root (RADICE)."""
    e = espandi(p)
    return e if (not e or os.path.isabs(e)) else os.path.join(RADICE, e)


def nome_sicuro(val, etichetta="nome"):
    """Valida un identificativo sicuro ([A-Za-z0-9._-], senza '..' ne' separatori)."""
    if not isinstance(val, str) or not _RE_NOME_SICURO.match(val) or val in (".", "..") or ".." in val:
        raise ValueError(t("common.invalid_name", label=etichetta, val=val))
    return val


def percorso_confinato(base_dir, *parti):
    """Risolve un percorso sotto base_dir verificando che resti confinato in base_dir."""
    base = os.path.realpath(base_dir)
    target = os.path.realpath(os.path.join(base, *parti))
    try:
        dentro = (os.path.commonpath([base, target]) == base and target != base)
    except ValueError:
        dentro = False
    if not dentro:
        raise ValueError(t("common.path_outside", base=base, rel=os.path.join(*parti)))
    return target


def assicura_dir_privata(path):
    """Crea la directory con permessi 0700 (e restringe i permessi se gia' esiste piu' larga)."""
    return PLAT.assicura_dir_privata(path)


def _chmod_privato(path):
    PLAT.chmod_privato(path, is_dir=False)


def apri_privato(path, modo="a", encoding="utf-8"):
    """Apre un file con permessi 0600 (anche se preesistente)."""
    flags = os.O_CREAT
    if "+" in modo:
        flags |= os.O_RDWR
    else:
        flags |= os.O_WRONLY
    if "a" in modo:
        flags |= os.O_APPEND
    elif "w" in modo:
        flags |= os.O_TRUNC
    fd = os.open(path, flags | PLAT.O_BINARY, 0o600)
    _chmod_privato(path)
    return os.fdopen(fd, modo, encoding=encoding)


def _lingua_operai(cfg=None):
    return I18N.lingua_operai(cfg)


def incapsula_dati(testo, etichetta=None, lang=None):
    """Racchiude dati esterni o output di modelli tra marcatori con nonce casuale."""
    nonce = secrets.token_hex(4)
    avviso = t("worker.anti_injection", _lang=lang)
    testa = ("[%s]\n" % etichetta) if etichetta else ""
    return "%s%s\n<<<DATI-%s>>>\n%s\n<<<FINE-DATI-%s>>>" % (testa, avviso, nonce, testo, nonce)


def carica_config(path=None):
    p = path or CONFIG
    if not os.path.exists(p):
        raise SystemExit(t("regista.config_not_found", path=p))
    with open(p, encoding="utf-8") as f:
        cfg = json.load(f)
    if isinstance(cfg, dict):
        I18N.imposta_lingua(cfg.get("lingua"))
    return cfg


def cartella_dati(cfg):
    d = espandi(cfg["esecuzione"].get("cartella_dati", "~/.local/share/regista"))
    assicura_dir_privata(d)
    assicura_dir_privata(os.path.join(d, "risultati"))
    assicura_dir_privata(os.path.join(d, "slot"))
    return d


def leggi_json(path, predefinito):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return predefinito


@contextmanager
def _lock_file(path):
    """Lock esclusivo breve su file dedicato (fcntl.flock su POSIX, msvcrt.locking su Windows)."""
    assicura_dir_privata(os.path.dirname(os.path.abspath(path)))
    with apri_privato(path, "a+", encoding="utf-8") as lf:
        PLAT.lock(lf)
        try:
            yield lf
        finally:
            PLAT.unlock(lf)


def scrivi_testo_atomico(path, testo, mode=0o600):
    PLAT.scrivi_atomico(path, testo, mode=mode)


def scrivi_json(path, dati):
    scrivi_testo_atomico(path, json.dumps(dati, ensure_ascii=False, indent=2), mode=0o600)


def registra(cfg, voce):
    voce = dict(voce, quando=iso(ora()))
    dati = cartella_dati(cfg)
    with _lock_file(os.path.join(dati, "registro.lock")):
        with apri_privato(os.path.join(dati, "registro.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(voce, ensure_ascii=False) + "\n")
            f.flush()


# ---------------------------------------------------------------- quote
def _quote_lock(cfg):
    return _lock_file(os.path.join(cartella_dati(cfg), "quote.lock"))


def _stato_quote(cfg):
    return leggi_json(os.path.join(cartella_dati(cfg), "quote.json"), {})


def _salva_stato_quote(cfg, stato):
    scrivi_json(os.path.join(cartella_dati(cfg), "quote.json"), stato)


def _aggiorna_stato_da_disco(cfg, stato, nome=None):
    """Rilegge quote.json da disco sotto lock (senza rete) e fonde esaurimenti/login scritti da processi paralleli."""
    with _quote_lock(cfg):
        disco = _stato_quote(cfg)
    if not isinstance(disco, dict) or not disco:
        return stato
    nuovo = dict(stato or {})
    chiavi = [nome] if nome else list(disco.keys())
    for k in chiavi:
        vd = disco.get(k)
        if not isinstance(vd, dict):
            continue
        vc = dict(nuovo.get(k) or {})
        for campo in ("esaurito_fino", "esaurito_il", "motivo", "login_scaduto", "esauriti_consecutivi"):
            if campo in vd:
                vc[campo] = vd[campo]
        if vd.get("rimanente") is not None and vd["rimanente"] <= 0:
            vc["rimanente"] = vd["rimanente"]
            if vd.get("ripristino") is not None:
                vc["ripristino"] = vd["ripristino"]
        nuovo[k] = vc
    return nuovo


def _leggi_agy_usage():
    try:
        out = subprocess.run(PLAT.prepara_comando(["agy", "usage", "--json"])[0], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=90).stdout
        return json.loads(out)["command"]["data"]["groups"]
    except Exception as e:  # noqa: BLE001
        return {"errore": str(e)}


def _leggi_codex_quota():
    """Ultima quota registrata da Codex nei file di sessione (exec --json non la riporta)."""
    try:
        fs = sorted(glob.glob(PLAT.espandi("~/.codex/sessions/**/*.jsonl"), recursive=True),
                    key=os.path.getmtime)[-5:]
        adesso = ora()
        for f in reversed(fs):
            with open(f, encoding="utf-8", errors="ignore") as fh:
                righe = [r for r in fh if '"rate_limits"' in r]
            if not righe:
                continue
            for riga in reversed(righe):
                try:
                    raw = json.loads(riga)
                except ValueError:
                    continue
                if not isinstance(raw, dict):
                    continue
                ts_val = raw.get("timestamp")
                ts_dt = None
                if isinstance(ts_val, str):
                    ts_dt = da_iso(ts_val)
                elif isinstance(ts_val, (int, float)) and not isinstance(ts_val, bool):
                    ts_dt = dt.datetime.fromtimestamp(ts_val, dt.timezone.utc)
                if ts_dt is None:
                    ts_dt = dt.datetime.fromtimestamp(os.path.getmtime(f), dt.timezone.utc)
                pay = raw.get("payload") if isinstance(raw.get("payload"), dict) else raw
                info = pay.get("info") if isinstance(pay.get("info"), dict) else {}
                rl = pay.get("rate_limits") or info.get("rate_limits") or {}
                if not isinstance(rl, dict) or not rl:
                    continue
                finestre = {}
                attive = []
                trovata = False
                for chiave_src, chiave_def in (("primary", "5h"), ("secondary", "weekly")):
                    w = rl.get(chiave_src)
                    if not isinstance(w, dict) or not w:
                        continue
                    u = w.get("used_percent")
                    if not isinstance(u, (int, float)) or isinstance(u, bool):
                        continue
                    trovata = True
                    rip = w.get("resets_at")
                    rip_dt = (dt.datetime.fromtimestamp(rip, dt.timezone.utc)
                              if isinstance(rip, (int, float)) and not isinstance(rip, bool) else None)
                    if rip_dt and rip_dt <= adesso:
                        continue
                    wm = w.get("window_minutes")
                    if isinstance(wm, (int, float)) and not isinstance(wm, bool):
                        if wm <= 1440:
                            k_fin = "5h"
                        elif wm <= 20160:
                            k_fin = "weekly"
                        else:
                            k_fin = "unica"
                    else:
                        k_fin = chiave_def
                    u_eff = max(0.0, min(100.0, float(u)))
                    rim_w = round(max(0.0, 100.0 - u_eff), 1)
                    rip_iso = iso(rip_dt) if rip_dt else None
                    finestre[k_fin] = {"rimanente": rim_w, "ripristino": rip_iso}
                    attive.append((rim_w, rip_dt, rip_iso, k_fin))
                if not trovata:
                    continue
                if not attive:
                    return {
                        "rimanente": None,
                        "used_percent": None,
                        "finestre": {},
                        "piano": rl.get("plan_type"),
                        "ripristino": None,
                        "scaduto": True,
                        "timestamp": iso(ts_dt),
                    }
                rim_min = min(x[0] for x in attive)
                vincolanti = [x for x in attive if x[0] == rim_min]
                if rim_min <= 0:
                    con_rip = [x for x in vincolanti if x[1] is not None]
                    scelta = max(con_rip, key=lambda x: x[1]) if con_rip else vincolanti[0]
                else:
                    con_rip = [x for x in vincolanti if x[1] is not None]
                    scelta = min(con_rip, key=lambda x: x[1]) if con_rip else vincolanti[0]
                return {
                    "rimanente": rim_min,
                    "used_percent": round(max(0.0, 100.0 - rim_min), 1),
                    "finestre": finestre,
                    "piano": rl.get("plan_type"),
                    "ripristino": scelta[2],
                    "scaduto": False,
                    "timestamp": iso(ts_dt),
                }
    except Exception:  # noqa: BLE001
        return None
    return None


def _fornitori_claude(cfg):
    propri = (cfg.get("registi") or {}).get("claude", {}).get("fornitori_propri")
    if isinstance(propri, list) and propri:
        return [n for n in cfg["fornitori"] if n in propri]
    return [n for n, f in cfg["fornitori"].items() if isinstance(f, dict) and f.get("parser") == "claude-stream"]


def _usato_settimana_claude(cfg, stato):
    for n in _fornitori_claude(cfg):
        us = (stato.get(n) or {}).get("usato_settimana")
        if _e_num(us):
            return us
    return None


def salva_quota_claude(cfg, nome, info):
    """Salva quota-claude-<nome>.json (stesso formato della statusline) da un rate_limit_event
    di `claude -p --output-format stream-json`. Utilizzo in frazione 0-1 -> percentuale."""
    try:
        nome = nome_sicuro(nome, "fornitore")
        fin = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
        def blocco(chiave):
            w = fin.get(chiave)
            if not isinstance(w, dict) and info.get("rateLimitType") == chiave:
                w = info
            if not isinstance(w, dict) or not isinstance(w.get("utilization"), (int, float)):
                return None
            rip = w.get("resetsAt")
            return {"usato_percento": round(float(w["utilization"]) * 100, 1),
                    "ripristino": iso(dt.datetime.fromtimestamp(rip, dt.timezone.utc))
                    if isinstance(rip, (int, float)) else None}
        dati = {"cinque_ore": blocco("five_hour"), "settimana": blocco("seven_day"),
                "aggiornato": iso(ora()), "fonte": "operaio"}
        if dati["cinque_ore"] is None and dati["settimana"] is None:
            return False
        path = percorso_confinato(cartella_dati(cfg), "quota-claude-%s.json" % nome)
        vecchio = leggi_json(path, None)
        if isinstance(vecchio, dict):  # tiene la finestra che l'evento non riporta
            for k in ("cinque_ore", "settimana"):
                if dati[k] is None and isinstance(vecchio.get(k), dict):
                    dati[k] = vecchio[k]
        scrivi_json(path, dati)
        return True
    except Exception:  # noqa: BLE001 - la quota non deve mai far fallire una delega
        return False


def ping_quote_claude(cfg, max_eta_secondi=1800, forza=False):
    """Per ogni account Claude con quota assente o piu' vecchia di max_eta_secondi lancia un ping
    minimo (Haiku, una parola) e salva la quota dal rate_limit_event. Ritorna {nome: esito}."""
    import threading as _th
    esiti = {}

    def uno(nome):
        if not cfg["fornitori"][nome].get("attivo", True):
            esiti[nome] = "disattivato"  # never spend quota on a disabled account
            return
        if not forza and _leggi_claude_quota(cfg, nome, max_eta_secondi=max_eta_secondi):
            esiti[nome] = t("regista.ping_recent")
            return
        f = cfg["fornitori"][nome]
        env = dict(os.environ)
        env.update({k: espandi(v) for k, v in (f.get("env") or {}).items()})
        cmd = PLAT.prepara_comando(["claude", "-p", "--model", "haiku", "--output-format", "stream-json",
                                    "--verbose", "Reply with OK only"])[0]
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=120,
                               cwd=espandi("~"), stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            esiti[nome] = t("regista.ping_error", err=e)
            return
        info = None
        for riga in r.stdout.splitlines():
            try:
                ev = json.loads(riga)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "rate_limit_event":
                info = ev.get("rate_limit_info")
        if isinstance(info, dict) and salva_quota_claude(cfg, nome, info):
            esiti[nome] = t("regista.ping_updated")
        else:
            err = (r.stderr or r.stdout or "").strip().splitlines()
            esiti[nome] = t("regista.ping_no_data", extra=(": " + err[-1][:120]) if err else "")

    th = [_th.Thread(target=uno, args=(n,)) for n in _fornitori_claude(cfg)
          if cfg["fornitori"][n].get("attivo", True)]
    for thread in th:
        thread.start()
    for thread in th:
        thread.join(150)
    return esiti


def _leggi_claude_quota(cfg, nome, adesso=None, max_eta_secondi=1800):
    """Legge quota-claude-<fornitore>.json scritto dalla statusline se aggiornato da <30 min."""
    try:
        nome = nome_sicuro(nome, "fornitore")
        path = percorso_confinato(cartella_dati(cfg), "quota-claude-%s.json" % nome)
    except ValueError:
        return None
    d = leggi_json(path, None)
    if not isinstance(d, dict):
        return None
    agg = da_iso(d.get("aggiornato"))
    if agg is None:
        return None
    adesso = adesso or ora()
    if (adesso - agg).total_seconds() >= max_eta_secondi:
        return None
    finestre = {}
    usati = []
    usato_settimana = None
    for chiave_src, chiave_dst in (("settimana", "weekly"), ("cinque_ore", "5h")):
        bl = d.get(chiave_src)
        if not isinstance(bl, dict):
            continue
        u = bl.get("usato_percento")
        if not isinstance(u, (int, float)) or isinstance(u, bool):
            continue
        rip_str = bl.get("ripristino")
        rip_dt = da_iso(rip_str)
        if rip_dt and rip_dt <= adesso:
            u_eff = 0.0
            rip_str = None
        else:
            u_eff = max(0.0, min(100.0, float(u)))
        rim_w = round(max(0.0, 100.0 - u_eff), 1)
        finestre[chiave_dst] = {"rimanente": rim_w, "ripristino": rip_str}
        usati.append((u_eff, rip_str, chiave_dst))
        if chiave_src == "settimana":
            usato_settimana = round(u_eff, 1)
    if not usati:
        return None
    max_u = max(x[0] for x in usati)
    rim = round(max(0.0, 100.0 - max_u), 1)
    limitanti = [x for x in usati if x[0] == max_u]
    if rim <= 0:
        con_rip = [(da_iso(x[1]), x[1]) for x in usati if x[0] >= 100.0 and da_iso(x[1])]
        ripristino = max(con_rip, key=lambda t: t[0])[1] if con_rip else limitanti[0][1]
    else:
        ripristino = limitanti[0][1]
    return {
        "rimanente": rim,
        "finestre": finestre,
        "ripristino": ripristino,
        "usato_settimana": usato_settimana,
        "aggiornato": d.get("aggiornato"),
    }


def _avvisa_quota_claude(cfg, stato, stream=None):
    massimo = None
    for nome in _fornitori_claude(cfg):
        us = (stato.get(nome) or {}).get("usato_settimana")
        if isinstance(us, (int, float)) and not isinstance(us, bool):
            if massimo is None or us > massimo:
                massimo = us
    if massimo is not None and massimo >= 90:
        print(t("regista.claude_quota_warn", pct="%g" % massimo), file=stream or sys.stdout)


def _aggiungi_storia(cfg, voce, adesso):
    """P4: tiene in quote.json la storia breve delle quote rimaste (per il ritmo di consumo B)."""
    q = (cfg.get("instradamento") or {}).get("quota") if isinstance(cfg.get("instradamento"), dict) else None
    if not isinstance(q, dict) or not _e_num(q.get("storia_ore")):
        return
    fin = voce.get("finestre") if isinstance(voce.get("finestre"), dict) else None
    if fin:
        valori = {w: x.get("rimanente") for w, x in fin.items() if isinstance(x, dict) and _e_num(x.get("rimanente"))}
    elif _e_num(voce.get("rimanente")):
        valori = {"unica": voce["rimanente"]}
    else:
        valori = {}
    storia = [p for p in (voce.get("storia") or []) if isinstance(p, list) and len(p) == 2 and da_iso(p[0])
              and (adesso - da_iso(p[0])).total_seconds() <= q["storia_ore"] * 3600]
    t = da_iso(voce.get("aggiornato")) or adesso  # l'ora della lettura, non della chiamata
    if valori and t <= adesso:
        ultimo = storia[-1] if storia else None
        if ultimo is None or (t > da_iso(ultimo[0]) and (
                ultimo[1] != valori or (t - da_iso(ultimo[0])).total_seconds() >= 1800)):
            storia.append([iso(t), valori])
    if storia or "storia" in voce:
        voce["storia"] = storia[-300:]


def _limiti_mese_corrente(adesso=None):
    """Ritorna (inizio_mese_utc, inizio_prossimo_mese_utc) calcolati nel fuso orario locale."""
    adesso = adesso or ora()
    tz_loc = dt.datetime.now().astimezone().tzinfo
    loc = adesso.astimezone(tz_loc)
    inizio_loc = loc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if loc.month == 12:
        prossimo_loc = inizio_loc.replace(year=loc.year + 1, month=1)
    else:
        prossimo_loc = inizio_loc.replace(month=loc.month + 1)
    return inizio_loc.astimezone(dt.timezone.utc), prossimo_loc.astimezone(dt.timezone.utc)


def _leggi_voci_registro(cfg):
    p = os.path.join(cartella_dati(cfg), "registro.jsonl")
    voci = []
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as fh:
                for r in fh:
                    try:
                        v = json.loads(r)
                    except ValueError:
                        continue
                    if isinstance(v, dict):
                        voci.append(v)
        except OSError:
            pass
    return voci


def _modello_da_voce(voce_reg, fornitore_cfg):
    mod = voce_reg.get("modello")
    if isinstance(mod, str) and mod.strip():
        return mod.strip()
    liv = voce_reg.get("livello")
    if isinstance(liv, str) and liv.strip():
        modelli = (fornitore_cfg or {}).get("modelli") or {}
        if liv in modelli:
            m = modelli[liv]
            if isinstance(m, dict) and isinstance(m.get("modello"), str):
                return m["modello"]
            if isinstance(m, str):
                return m
        return liv.strip()
    return ""


def _trova_prezzo_modello(modello, prezzi_per_mtok):
    """Ritorna ({input, output}, trovato_bool). Se assente usa una stima prudente."""
    prezzi = prezzi_per_mtok if isinstance(prezzi_per_mtok, dict) else {}
    candidati = [modello] if modello else []
    if modello:
        low_m = modello.lower()
        for suf in _EFFORT_SUFFISSI:
            if low_m.endswith(suf):
                candidati.append(modello[: -len(suf)])
                break
    for cand in candidati:
        p = prezzi.get(cand)
        if isinstance(p, dict) and _e_num(p.get("input")) and _e_num(p.get("output")):
            return {"input": float(p["input"]), "output": float(p["output"])}, True
    max_in = max(
        [_PREZZO_PRUDENTE_MTOK["input"]]
        + [float(v["input"]) for v in prezzi.values() if isinstance(v, dict) and _e_num(v.get("input"))]
    )
    max_out = max(
        [_PREZZO_PRUDENTE_MTOK["output"]]
        + [float(v["output"]) for v in prezzi.values() if isinstance(v, dict) and _e_num(v.get("output"))]
    )
    return {"input": max_in, "output": max_out}, False


def calcola_quota_budget(cfg, nome, adesso=None, voci_reg=None):
    """Calcola spesa del mese corrente, rimanente% e ripristino per un fornitore con quota 'budget'."""
    adesso = adesso or ora()
    f = cfg["fornitori"][nome]
    q = f.get("quota") or {}
    budget_mensile = float(q["budget_mensile"])
    valuta = q.get("valuta") or "USD"
    prezzi = q.get("prezzi_per_mtok") if isinstance(q.get("prezzi_per_mtok"), dict) else {}
    inizio_utc, prossimo_utc = _limiti_mese_corrente(adesso)
    voci = voci_reg if voci_reg is not None else _leggi_voci_registro(cfg)

    spesa_tot = 0.0
    mancanti = set()
    for v in voci:
        if v.get("evento") or v.get("fornitore") != nome:
            continue
        ts = da_iso(v.get("quando"))
        if ts is None or ts < inizio_utc or ts >= prossimo_utc:
            continue
        uso = v.get("uso")
        if not isinstance(uso, dict):
            continue
        tok_in = int(uso.get("input") or 0) if _e_num(uso.get("input")) else 0
        tok_out = int(uso.get("output") or 0) if _e_num(uso.get("output")) else 0
        if tok_in <= 0 and tok_out <= 0:
            continue
        mod = _modello_da_voce(v, f)
        prezzo, trovato = _trova_prezzo_modello(mod, prezzi)
        if not trovato:
            mancanti.add(mod or "<sconosciuto>")
        spesa_tot += (max(0, tok_in) * prezzo["input"] + max(0, tok_out) * prezzo["output"]) / 1_000_000.0

    spesa = round(spesa_tot, 6)
    rim_frac = max(0.0, 1.0 - (spesa / budget_mensile)) if budget_mensile > 0 else 0.0
    rim_pct = round(rim_frac * 100.0, 1)
    rim_budget = round(max(0.0, budget_mensile - spesa), 2)
    ripristino_iso = iso(prossimo_utc)
    avviso = None
    if mancanti:
        avviso = t("regista.budget_prices_missing", models=", ".join(sorted(mancanti)))

    # Ritmo di spesa mensile B (%/h) codificato nella storia per la stessa formula sigma di estensioni.lambda_gruppi
    Q_instr = (cfg.get("instradamento") or {}).get("quota") if isinstance(cfg.get("instradamento"), dict) else None
    storia_ore = float((Q_instr or {}).get("storia_ore", 48))
    storia_min = float((Q_instr or {}).get("storia_ore_min", 1))
    ore_mese = max(0.0, (adesso - inizio_utc).total_seconds() / 3600.0)
    speso_pct = min(100.0, (100.0 * spesa / budget_mensile) if budget_mensile > 0 else 100.0)
    b_mese = speso_pct / max(ore_mese, 24.0)
    span_h = min(24.0, max(storia_min + 1.0, storia_ore / 2.0))
    if span_h >= storia_ore:
        span_h = max(storia_min + 0.1, storia_ore * 0.5)
    r_prima = min(100.0, rim_pct + b_mese * span_h)
    storia = [
        [iso(adesso - dt.timedelta(hours=span_h)), {"unica": round(r_prima, 4)}],
        [iso(adesso), {"unica": rim_pct}],
    ]

    return {
        "rimanente": rim_pct,
        "ripristino": ripristino_iso,
        "spesa": round(spesa, 4),
        "budget_mensile": budget_mensile,
        "rimanente_budget": rim_budget,
        "valuta": valuta,
        "avviso": avviso,
        "storia": storia,
        "aggiornato": iso(adesso),
        "fonte": "budget",
    }


def aggiorna_quote(cfg, forza=False, soli=None):
    """Restituisce {fornitore: {rimanente, ripristino, stato, motivo, aggiornato}}."""
    _compat_estensioni_se_caricato()
    cache = cfg["esecuzione"].get("cache_quote_secondi", 120)
    soli_set = set(soli) if soli is not None else None
    nomi_target = [n for n in cfg["fornitori"] if soli_set is None or n in soli_set]
    forn_claude = set(_fornitori_claude(cfg))
    nomi_aggiorna = list(nomi_target) + [n for n in _fornitori_claude(cfg) if n not in nomi_target]

    # Fase 1: lettura breve sotto lock per capire quali quote vanno interrogate dal vivo
    serve_agy = []
    serve_codex = []
    serve_budget = []
    adesso = ora()
    with _quote_lock(cfg):
        stato_ini = _stato_quote(cfg)
        for nome in nomi_target:
            q = cfg["fornitori"][nome].get("quota", {})
            voce = stato_ini.get(nome, {})
            agg = da_iso(voce.get("aggiornato"))
            scaduta = forza or not agg or (adesso - agg).total_seconds() > cache
            if q.get("metodo") == "agy-usage" and scaduta:
                serve_agy.append(nome)
            elif q.get("metodo") == "codex-sessioni":
                rip_dt = da_iso(voce.get("ripristino"))
                if scaduta or (rip_dt and adesso >= rip_dt):
                    serve_codex.append(nome)
            elif q.get("metodo") == "budget":
                serve_budget.append(nome)

    # Fase 2: interrogazioni lente FUORI dal lock
    gruppi_agy = _leggi_agy_usage() if serve_agy else None
    codex_rl = _leggi_codex_quota() if serve_codex else None
    voci_reg = _leggi_voci_registro(cfg) if serve_budget else None

    # Fase 3: rilettura, merge e scrittura atomica sotto lock breve
    with _quote_lock(cfg):
        stato = _stato_quote(cfg)
        adesso = ora()
        for nome in nomi_aggiorna:
            f = cfg["fornitori"][nome]
            q = f.get("quota", {})
            voce = dict(stato.get(nome, {}))
            if nome in serve_agy:
                if isinstance(gruppi_agy, dict):
                    # Non aggiorna 'aggiornato' cosi' al prossimo giro ritenta invece di cachare il fallimento
                    voce["motivo"] = t("regista.quota_read_failed", err=gruppi_agy["errore"][:120])
                elif isinstance(gruppi_agy, list):
                    g = next((g for g in gruppi_agy if isinstance(g, dict) and g.get("name") == q.get("gruppo")), None)
                    if g and g.get("buckets"):
                        b = min(g["buckets"], key=lambda x: x.get("remaining_fraction", 1))
                        rim = round(b.get("remaining_fraction", 0) * 100, 1)
                        voce.update(
                            rimanente=rim,
                            finestre={x["window"]: {"rimanente": round(x.get("remaining_fraction", 0) * 100, 1),
                                                    "ripristino": x.get("reset_time")}
                                      for x in g["buckets"] if isinstance(x, dict) and "window" in x},
                            ripristino=b.get("reset_time"),
                            aggiornato=iso(adesso),
                            motivo=None,
                        )
                        if rim > 0:
                            voce.pop("esaurito_fino", None)
                            voce.pop("esauriti_consecutivi", None)
            if q.get("metodo") == "budget":
                bq = calcola_quota_budget(cfg, nome, adesso=adesso, voci_reg=voci_reg)
                voce.update(bq)
                if not bq.get("avviso"):
                    voce.pop("avviso", None)
                if bq["rimanente"] <= 0:
                    voce["esaurito_fino"] = bq["ripristino"]
                    voce["motivo"] = t(
                        "regista.budget_exhausted",
                        spent=bq["spesa"],
                        budget=bq["budget_mensile"],
                        currency=bq["valuta"],
                    )
                elif (voce.get("motivo") or "").startswith(("budget mensile esaurito", "monthly budget exhausted")):
                    voce.pop("esaurito_fino", None)
                    voce.pop("esaurito_il", None)
                    voce.pop("motivo", None)
                    voce.pop("esauriti_consecutivi", None)
            if q.get("metodo") == "codex-sessioni":
                if nome in serve_codex:
                    if codex_rl is not None:
                        ts_codex = da_iso(codex_rl.get("timestamp"))
                        es_il = da_iso(voce.get("esaurito_il"))
                        dato_vecchio = es_il is not None and (ts_codex is None or ts_codex <= es_il)
                        if codex_rl.get("scaduto") or codex_rl.get("rimanente") is None or dato_vecchio:
                            # Un dato scaduto o precedente a esaurito_il non cancella mai uno stato di esaurimento
                            voce["rimanente"] = None
                            voce["ripristino"] = None
                            voce.pop("finestre", None)
                            voce["piano"] = codex_rl.get("piano")
                            voce["aggiornato"] = iso(adesso)
                        else:
                            rim = codex_rl["rimanente"]
                            voce.update(
                                rimanente=rim,
                                finestre=codex_rl.get("finestre") or {},
                                ripristino=codex_rl.get("ripristino"),
                                piano=codex_rl.get("piano"),
                                aggiornato=iso(adesso),
                            )
                            if rim <= 0:
                                rip_dt = da_iso(codex_rl.get("ripristino"))
                                if rip_dt and rip_dt > adesso:
                                    voce["esaurito_fino"] = codex_rl["ripristino"]
                                    voce["motivo"] = t("regista.codex_quota_exhausted")
                            else:
                                voce.pop("esaurito_fino", None)
                                voce.pop("esaurito_il", None)
                                voce.pop("motivo", None)
                                voce.pop("esauriti_consecutivi", None)
                # Se le finestre o il ripristino salvati in cache sono gia' passati, la vecchia quota non vale piu'
                fin_cache = voce.get("finestre")
                if isinstance(fin_cache, dict) and fin_cache:
                    attive_c = {}
                    for wk, wv in fin_cache.items():
                        if not isinstance(wv, dict):
                            continue
                        wrip = da_iso(wv.get("ripristino"))
                        if wrip and adesso >= wrip:
                            continue
                        attive_c[wk] = wv
                    if not attive_c:
                        voce["rimanente"] = None
                        voce["ripristino"] = None
                        voce.pop("finestre", None)
                    elif len(attive_c) != len(fin_cache):
                        voce["finestre"] = attive_c
                        vals = [(wv.get("rimanente"), wv.get("ripristino"))
                                for wv in attive_c.values() if _e_num(wv.get("rimanente"))]
                        if vals:
                            min_w = min(vals, key=lambda t: t[0])
                            voce["rimanente"] = min_w[0]
                            voce["ripristino"] = min_w[1]
                else:
                    rip_dt = da_iso(voce.get("ripristino"))
                    if rip_dt and adesso >= rip_dt:
                        voce["rimanente"] = None
                        voce["ripristino"] = None
            if nome in forn_claude:
                cq = _leggi_claude_quota(cfg, nome, adesso=adesso)
                if cq is not None:
                    voce.update(
                        rimanente=cq["rimanente"],
                        finestre=cq["finestre"],
                        ripristino=cq["ripristino"],
                        usato_settimana=cq["usato_settimana"],
                        aggiornato=cq["aggiornato"],
                        fonte="claude-statusline",
                    )
                    if cq["rimanente"] <= 0:
                        rip_dt = da_iso(cq["ripristino"])
                        if rip_dt and rip_dt > adesso:
                            voce["esaurito_fino"] = cq["ripristino"]
                            voce["motivo"] = t("regista.claude_quota_exhausted")
                    else:
                        es_il = da_iso(voce.get("esaurito_il"))
                        agg_cq = da_iso(cq["aggiornato"])
                        if es_il is None or (agg_cq is not None and agg_cq > es_il):
                            voce.pop("esaurito_fino", None)
                            voce.pop("esaurito_il", None)
                            voce.pop("esauriti_consecutivi", None)
                            voce["motivo"] = None
                elif voce.get("fonte") == "claude-statusline":
                    for k_rm in ("rimanente", "finestre", "ripristino", "usato_settimana", "aggiornato", "fonte"):
                        voce.pop(k_rm, None)
            # Stato "esaurito" registrato da un errore: vale fino al ripristino
            fino = da_iso(voce.get("esaurito_fino"))
            if fino and adesso >= fino:
                voce.pop("esaurito_fino", None)
                voce.pop("esaurito_il", None)
                voce.pop("motivo", None)
                voce.pop("esauriti_consecutivi", None)
                if voce.get("rimanente") is not None and voce["rimanente"] <= 0:
                    voce["rimanente"] = None
            if q.get("metodo") != "budget":
                _aggiungi_storia(cfg, voce, adesso)
            stato[nome] = voce
        _salva_stato_quote(cfg, stato)
        return stato


def disponibile(cfg, nome, stato, livello=None):
    f = cfg["fornitori"][nome]
    if not f.get("attivo", True):
        return False, t("regista.disp_disabled")
    if f.get("tipo") == "openai":
        if not isinstance(f.get("url"), str) or not f["url"].strip():
            return False, t("regista.disp_missing_openai_url")
    else:
        exe = f["comando"][0]
        if not cfg.get("_demo") and not PLAT.trova_comando(exe):
            return False, t("regista.disp_cmd_not_found", exe=exe)
    v = stato.get(nome, {})
    if v.get("login_scaduto"):
        return False, t("regista.disp_login_expired", detail=v["login_scaduto"])
    adesso = ora()
    fino = da_iso(v.get("esaurito_fino"))
    if fino and adesso < fino:
        return False, t("regista.disp_quota_until", until=v["esaurito_fino"])
    if v.get("rimanente") is not None and v["rimanente"] <= 0:
        rip_dt = da_iso(v.get("ripristino"))
        if not rip_dt or adesso < rip_dt:
            return False, t("regista.disp_quota_zero", reset=v.get("ripristino"))
    ris = (cfg.get("profili") or {}).get("riserva_regista")
    if isinstance(ris, dict) and ris.get("fornitore") == nome:
        lascia = ris.get("lascia_percento")
        soglia_cl = ris.get("se_claude_oltre")
        if (isinstance(lascia, (int, float)) and not isinstance(lascia, bool)
                and isinstance(soglia_cl, (int, float)) and not isinstance(soglia_cl, bool)):
            us_cl = _usato_settimana_claude(cfg, stato)
            if isinstance(us_cl, (int, float)) and not isinstance(us_cl, bool) and us_cl > soglia_cl:
                fin = v.get("finestre") if isinstance(v.get("finestre"), dict) else {}
                wk = fin.get("weekly") if isinstance(fin.get("weekly"), dict) else None
                if wk is None:
                    wk = next((val for k, val in fin.items()
                               if isinstance(val, dict) and ("week" in k.lower() or "sett" in k.lower())), None)
                rim_sett = wk.get("rimanente") if wk is not None else v.get("rimanente")
                if isinstance(rim_sett, (int, float)) and not isinstance(rim_sett, bool) and rim_sett < lascia:
                    return False, t("regista.disp_reserve_agy")
    # P12: quota settimanale lasciata al regista sugli account Claude (config.instradamento.riserva_regista)
    instr = cfg.get("instradamento") if isinstance(cfg.get("instradamento"), dict) else {}
    rr = instr.get("riserva_regista") if instr.get("attivo") is True else None
    if isinstance(rr, dict) and _e_num((rr.get("percento") or {}).get(nome)):
        fin = v.get("finestre") if isinstance(v.get("finestre"), dict) else {}
        wk = fin.get(rr.get("finestra", "weekly"))
        rim_w = wk.get("rimanente") if isinstance(wk, dict) else None
        if _e_num(rim_w) and rim_w < rr["percento"][nome]:
            return False, t("regista.disp_reserve_director", rem=rim_w, min_pct=rr["percento"][nome])
    ammessi = f.get("livelli_ammessi")
    if ammessi:
        if isinstance(livello, str) and livello not in ammessi:
            return False, t("regista.disp_level_not_allowed", level=livello)
        if isinstance(livello, dict):
            lv_val = livello.get("modello") if f.get("quota", {}).get("metodo") == "locale" else None
            if lv_val and lv_val in cfg.get("livelli", []) and lv_val not in ammessi:
                return False, t("regista.disp_level_not_allowed", level=lv_val)
    return True, "ok"


def _estrai_ripristino(testo):
    """Prova a ricavare un datetime UTC di reset quota dai messaggi delle CLI."""
    if not testo:
        return None
    adesso = ora()
    # 1) formato "limit reached|<epoch>"
    m = re.search(r"\|(\d{10})\b", testo)
    if m:
        t = dt.datetime.fromtimestamp(int(m.group(1)), dt.timezone.utc)
        if t > adesso:
            return t
    # 2) timestamp ISO-8601
    m = re.search(r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2}))\b", testo)
    if m:
        t = da_iso(m.group(1))
        if t and t > adesso:
            return t
    # 3) durata relativa: "resets in 2h 30m", "try again in 45m", "wait in 1h"
    m = re.search(
        r"(?:resets?|retry|try again|wait)\s+in\s+(?:(\d+)\s*h(?:ours?|rs?)?\s*)?(?:(\d+)\s*m(?:in(?:utes?)?)?\s*)?(?:(\d+)\s*s(?:ec(?:onds?)?)?)?",
        testo, re.I,
    )
    if m and any(m.groups()):
        ore = int(m.group(1) or 0)
        minuti = int(m.group(2) or 0)
        secondi = int(m.group(3) or 0)
        tot = ore * 3600 + minuti * 60 + secondi
        if tot > 0:
            return adesso + dt.timedelta(seconds=tot)
    # 4) orario testuale: "resets 8pm", "resets at 8:30pm (Europe/Rome)", "resets 14:00 UTC"
    m = re.search(
        r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?:\s*\(?([A-Za-z_]+/[A-Za-z_+-]+|UTC|GMT)\)?)?",
        testo, re.I,
    )
    if m and (m.group(2) is not None or m.group(3) is not None):
        hh = int(m.group(1))
        mm = int(m.group(2) or 0)
        ampm = (m.group(3) or "").lower()
        tz_nome = m.group(4)
        if ampm == "pm" and hh < 12:
            hh += 12
        elif ampm == "am" and hh == 12:
            hh = 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            tz = None
            if tz_nome:
                if tz_nome.upper() in ("UTC", "GMT"):
                    tz = dt.timezone.utc
                elif ZoneInfo is not None:
                    try:
                        tz = ZoneInfo(tz_nome)
                    except Exception:  # noqa: BLE001
                        tz = None
            if tz is None:
                tz = dt.datetime.now().astimezone().tzinfo
            locale_ora = adesso.astimezone(tz)
            cand = locale_ora.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand <= locale_ora:
                cand += dt.timedelta(days=1)
            return cand.astimezone(dt.timezone.utc)
    return None


def segna_esaurito(cfg, nome, motivo, testo=""):
    with _quote_lock(cfg):
        stato = _stato_quote(cfg)
        v = dict(stato.get(nome, {}))
        adesso = ora()
        fino = da_iso(v.get("ripristino"))
        if not fino or fino <= adesso:
            fino = _estrai_ripristino(testo)
        if not fino:
            consec = int(v.get("esauriti_consecutivi", 0))
            base = cfg["esecuzione"].get("riprova_quota_senza_orario_minuti", 60)
            attesa_min = base * min(2 ** consec, 4)
            fino = adesso + dt.timedelta(minutes=attesa_min)
            v["esauriti_consecutivi"] = consec + 1
        else:
            v.pop("esauriti_consecutivi", None)
        v.update(esaurito_fino=iso(fino), esaurito_il=iso(adesso), motivo=motivo,
                 rimanente=0 if v.get("rimanente") is not None else None)
        stato[nome] = v
        _salva_stato_quote(cfg, stato)


def segna_login(cfg, nome, messaggio):
    with _quote_lock(cfg):
        stato = _stato_quote(cfg)
        stato.setdefault(nome, {})["login_scaduto"] = messaggio[:160]
        _salva_stato_quote(cfg, stato)


def pulisci_login(cfg, nome):
    with _quote_lock(cfg):
        stato = _stato_quote(cfg)
        if stato.get(nome, {}).pop("login_scaduto", None):
            _salva_stato_quote(cfg, stato)


# ---------------------------------------------------------------- slot (parallelo)
class Slot:
    """Conteggio delle chiamate contemporanee per fornitore. 0 = nessun limite."""

    def __init__(self, cfg, nome):
        self.nome = nome_sicuro(nome, "fornitore")
        self.max = cfg["esecuzione"].get("max_paralleli_per_fornitore", 0) or 0
        self.timeout = cfg["esecuzione"].get("attesa_slot_secondi", 600) or 0
        self.dir = percorso_confinato(os.path.join(cartella_dati(cfg), "slot"), self.nome)
        self.file = None

    def __enter__(self):
        if self.max <= 0:
            return self
        assicura_dir_privata(self.dir)
        lock_path = os.path.join(self.dir, ".lock")
        t0 = time.time()
        while True:
            with _lock_file(lock_path):
                vivi = 0
                for p in os.listdir(self.dir):
                    if p.startswith("."):
                        continue
                    percorso = os.path.join(self.dir, p)
                    try:
                        pid = int(p.split("-", 1)[0])
                    except ValueError:
                        try:
                            os.remove(percorso)
                        except OSError:
                            pass
                        continue
                    # pid_vivo: processo di un altro utente = vivo (NON rimuovere); su Windows senza os.kill(pid, 0)
                    if PLAT.pid_vivo(pid):
                        vivi += 1
                    else:
                        try:
                            os.remove(percorso)
                        except OSError:
                            pass
                if vivi < self.max:
                    nome_slot = "%d-%d-%s" % (os.getpid(), threading.get_ident(), uuid.uuid4().hex[:6])
                    self.file = percorso_confinato(self.dir, nome_slot)
                    with apri_privato(self.file, "w", encoding="utf-8"):
                        pass
                    return self
            if self.timeout and time.time() - t0 > self.timeout:
                raise TimeoutError(t("regista.slot_timeout", name=self.nome, sec=self.timeout))
            time.sleep(2)

    def __exit__(self, *a):
        if self.file:
            try:
                os.remove(self.file)
            except OSError:
                pass


# ---------------------------------------------------------------- parser di output
def _percorso_json(obj, percorso):
    """Naviga un percorso puntato con chiavi dict e indici interi su liste (es. 'message.content.0.text')."""
    if not isinstance(percorso, str) or not percorso:
        return None
    cur = obj
    for seg in percorso.split("."):
        if isinstance(cur, dict):
            if seg not in cur:
                return None
            cur = cur[seg]
        elif isinstance(cur, list):
            if not seg.isdigit():
                return None
            idx = int(seg)
            if idx < 0 or idx >= len(cur):
                return None
            cur = cur[idx]
        else:
            return None
    return cur


def _estrai_testo_valore(val):
    if isinstance(val, str):
        return val if val else None
    if isinstance(val, list):
        parti = []
        for el in val:
            if isinstance(el, str) and el:
                parti.append(el)
            elif isinstance(el, dict) and isinstance(el.get("text"), str) and el["text"]:
                if el.get("type") in (None, "text", "output_text"):
                    parti.append(el["text"])
        return "\n".join(parti) if parti else None
    return None


def _applica_evento_jsonl(ev, acc, jcfg):
    """Applica un singolo oggetto JSON all'accumulatore `acc` secondo la specifica `jsonl` (contratto §2)."""
    if not isinstance(ev, dict):
        return
    jcfg = jcfg if isinstance(jcfg, dict) else {}

    # 1) Errori (controllati prima di filtro_tipo cosi' gli eventi di errore non vengono mai filtrati)
    err_path = jcfg.get("errore")
    err_val = _percorso_json(ev, err_path) if err_path else None
    if err_val is None and isinstance(err_path, str) and "." in err_path:
        radice_err = _percorso_json(ev, err_path.split(".", 1)[0])
        if isinstance(radice_err, str) and radice_err:
            err_val = radice_err
    if err_val is None and ev.get("is_error") is True:
        err_val = _percorso_json(ev, "result") or _percorso_json(ev, "message") or ev
    if err_val is None and ev.get("type") in ("error", "turn.failed"):
        err_val = ev
    if err_val:
        acc["errore"] = err_val[:400] if isinstance(err_val, str) else json.dumps(err_val, ensure_ascii=False)[:400]

    # 2) Token di input / output (controllati prima di filtro_tipo per eventi stats/step_finish)
    u_in = _percorso_json(ev, jcfg.get("uso_input")) if jcfg.get("uso_input") else None
    u_out = _percorso_json(ev, jcfg.get("uso_output")) if jcfg.get("uso_output") else None
    if _e_num(u_in) or _e_num(u_out):
        uso = dict(acc.get("uso") or {"input": 0, "output": 0})
        if _e_num(u_in):
            uso["input"] = max(0, int(u_in))
        if _e_num(u_out):
            uso["output"] = max(0, int(u_out))
        acc["uso"] = uso

    # 3) Filtro per tipo (opzionale)
    filtro = jcfg.get("filtro_tipo")
    if isinstance(filtro, dict) and filtro.get("campo") and isinstance(filtro.get("valori"), list):
        if _percorso_json(ev, filtro["campo"]) not in filtro["valori"]:
            return

    # 4) Testo: il primo percorso trovato vince
    for percorso in (jcfg.get("testo") or []):
        txt = _estrai_testo_valore(_percorso_json(ev, percorso))
        if txt:
            if jcfg.get("json_unico") or (ev.get("type") == "result" and not ev.get("is_error")):
                acc["finale"] = txt
            else:
                if not acc["testo"]:
                    acc["testo"] = txt
                elif ev.get("delta") is True or percorso.endswith("delta") or acc["testo"].endswith(("\n", " ")):
                    acc["testo"] += txt
                else:
                    acc["testo"] += "\n" + txt
            break


def finalizza_estrai(parser, acc, jsonl_cfg=None):
    """Completa il parsing di json_unico a fine stream (incluso fallback su testo grezzo in caso d'errore)."""
    if parser != "jsonl":
        return
    jcfg = jsonl_cfg if isinstance(jsonl_cfg, dict) else (acc.get("_jsonl") if isinstance(acc.get("_jsonl"), dict) else {})
    if not jcfg.get("json_unico") or acc.get("_json_unico_ok"):
        return
    buf = acc.get("_buf") or ""
    if not buf.strip():
        return
    try:
        ev = json.loads(buf)
    except ValueError:
        acc["grezzo"] = acc.get("grezzo", "") + buf
        return
    if isinstance(ev, dict):
        _applica_evento_jsonl(ev, acc, jcfg)
        acc["_json_unico_ok"] = True
    elif isinstance(ev, list):
        for item in ev:
            if isinstance(item, dict):
                _applica_evento_jsonl(item, acc, jcfg)
        acc["_json_unico_ok"] = True
    else:
        acc["grezzo"] = acc.get("grezzo", "") + buf


def estrai(parser, riga, acc, jsonl_cfg=None):
    """Aggiorna acc = {'testo': str, 'finale': str|None, 'errore': str|None}."""
    if parser == "testo":
        acc["testo"] += riga
        return
    if parser == "jsonl":
        jcfg = jsonl_cfg if isinstance(jsonl_cfg, dict) else (acc.get("_jsonl") if isinstance(acc.get("_jsonl"), dict) else {})
        if jcfg.get("json_unico"):
            acc["_buf"] = acc.get("_buf", "") + riga
            try:
                ev_u = json.loads(acc["_buf"])
            except ValueError:
                return
            if isinstance(ev_u, dict):
                _applica_evento_jsonl(ev_u, acc, jcfg)
                acc["_json_unico_ok"] = True
            elif isinstance(ev_u, list):
                for item in ev_u:
                    if isinstance(item, dict):
                        _applica_evento_jsonl(item, acc, jcfg)
                acc["_json_unico_ok"] = True
            return
        try:
            ev = json.loads(riga)
        except ValueError:
            acc["grezzo"] = acc.get("grezzo", "") + riga
            return
        if not isinstance(ev, dict):
            acc["grezzo"] = acc.get("grezzo", "") + riga
            return
        _applica_evento_jsonl(ev, acc, jcfg)
        return
    try:
        ev = json.loads(riga)
    except ValueError:
        acc["grezzo"] = acc.get("grezzo", "") + riga
        return
    if not isinstance(ev, dict):
        acc["grezzo"] = acc.get("grezzo", "") + riga
        return
    if parser == "agy-stream":
        if ev.get("event") == "step_update":
            su = ev.get("step_update")
            if isinstance(su, dict) and su.get("step_type") == "agent_response" and isinstance(su.get("text_delta"), str):
                acc["testo"] += su["text_delta"]
        elif ev.get("event") == "result":
            r = ev.get("result")
            if isinstance(r, dict):
                u = r.get("usage") if isinstance(r.get("usage"), dict) else {}
                acc["uso"] = {
                    "input": u.get("input_tokens") or 0,
                    "output": (u.get("output_tokens") or 0) + (u.get("thinking_tokens") or 0),
                }
                if r.get("status") not in (None, "SUCCESS"):
                    acc["errore"] = json.dumps(r)[:400]
                else:
                    resp = r.get("response")
                    acc["finale"] = resp if isinstance(resp, str) and resp else acc["testo"]
        elif ev.get("event") == "error" or bool(ev.get("error")):
            acc["errore"] = json.dumps(ev)[:400]
    elif parser == "codex-json":
        t = ev.get("type")
        it = ev.get("item") if isinstance(ev.get("item"), dict) else {}
        if t == "item.completed" and it.get("type") == "agent_message":
            txt = it.get("text")
            if isinstance(txt, str) and txt:
                acc["testo"] = (acc["testo"] + "\n\n" + txt) if acc["testo"] else txt
        elif t == "turn.completed":
            u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
            acc["uso"] = {
                "input": u.get("input_tokens") or 0,
                "output": (u.get("output_tokens") or 0) + (u.get("reasoning_output_tokens") or 0),
            }
        elif t in ("turn.failed", "error"):
            acc["errore"] = json.dumps(ev)[:400]
    elif parser == "claude-stream":
        t = ev.get("type")
        if t == "rate_limit_event" and isinstance(ev.get("rate_limit_info"), dict):
            acc["rate"] = ev["rate_limit_info"]
        elif t == "assistant":
            msg = ev.get("message")
            contenuto = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(contenuto, list):
                for c in contenuto:
                    if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str):
                        acc["testo"] += c["text"] + "\n"
        elif t == "result":
            u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
            acc["uso"] = {
                "input": (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                         + (u.get("cache_read_input_tokens") or 0),
                "output": u.get("output_tokens") or 0,
            }
            if ev.get("is_error"):
                acc["errore"] = str(ev.get("result") or "")[:400]
            else:
                res = ev.get("result")
                acc["finale"] = res if isinstance(res, str) and res else acc["testo"]


def _crea_file_prompt(prompt, dati_dir=None):
    """Scrive un prompt troppo grande in un file temporaneo 0600 per evitare ARG_MAX."""
    return PLAT._scrivi_prompt_tmp(prompt, dati_dir=dati_dir)


def costruisci_comando(f, livello, prompt, dati_dir=None):
    modello, effort, etichetta = _risolvi_modello(f, livello)
    # Sostituisci {modello} ed {effort} prima di {prompt}; rimuovi il flag precedente se {effort} e' vuoto
    cmd_base = []
    for tok in f["comando"]:
        if "{effort}" in tok and not effort:
            if cmd_base and cmd_base[-1].startswith("-"):
                cmd_base.pop()
            continue
        cmd_base.append(tok.replace("{modello}", modello).replace("{effort}", effort))

    parser = f.get("parser", "testo")
    exe = PLAT.stem_exe(cmd_base[0]) if cmd_base else ""
    stdin_text = None
    tmp_prompt = None
    cmd = []

    if parser == "claude-stream":
        # claude -p legge il prompt da stdin evitando ARG_MAX, ps e flag-injection
        cmd = [x for x in cmd_base if x != "{prompt}"]
        stdin_text = prompt
    elif parser == "codex-json":
        # codex exec legge da stdin quando il prompt e' "-"
        cmd = ["-" if x == "{prompt}" else x for x in cmd_base]
        stdin_text = prompt
    elif exe == "qwen-locale":
        # qwen-locale accoda stdin quando riceve "-"
        cmd = ["" if x == "{prompt}" else x for x in cmd_base]
        if "-" not in cmd:
            cmd.append("-")
        stdin_text = prompt
    else:
        # CLI che richiedono il prompt in argv (es. agy -p): evita ARG_MAX via file 0600 e protegge da flag-injection
        val_prompt = prompt
        if len(prompt.encode("utf-8", "replace")) > 120000:
            tmp_prompt = _crea_file_prompt(prompt, dati_dir=dati_dir)
            val_prompt = t("worker.read_prompt_file", path=tmp_prompt)
        for x in cmd_base:
            if x == "{prompt}":
                if val_prompt.startswith("-") and (not cmd or cmd[-1] not in ("-p", "--print", "--prompt")):
                    cmd.append("--")
                cmd.append(val_prompt)
            else:
                cmd.append(x)

    env = dict(os.environ)
    env.update({k: espandi(v) for k, v in f.get("env", {}).items()})
    return cmd, env, etichetta, stdin_text, tmp_prompt


def _cpu_gruppo(gruppo):
    """Somma %CPU del gruppo di processi (processo o pgid). POSIX: float (0.0 se errore);
    Windows: float oppure None = non misurabile (NON deve far scattare l'inattivita')."""
    return PLAT.cpu_gruppo(gruppo)


def _esegui_openai(cfg, nome, livello, prompt, log_path, categoria=None):
    """Esegue un fornitore tipo 'openai' tramite scripts/openai_compat.py senza subprocess."""
    import openai_compat  # noqa: E402

    f = cfg["fornitori"][nome]
    modello, _, etichetta = _risolvi_modello(f, livello)
    inatt_min = cfg["esecuzione"].get("inattivita_minuti", 5)
    if categoria:
        inatt_min = (cfg["esecuzione"].get("inattivita_per_categoria") or {}).get(categoria, inatt_min)
    tot = (cfg["esecuzione"].get("timeout_totale_minuti", 0) or 0) * 60
    timeout = tot if tot > 0 else max(inatt_min * 60, 300)

    try:
        with Slot(cfg, nome), apri_privato(log_path, "a", encoding="utf-8") as log:
            log.write("\n=== %s %s %s (openai) ===\n[prompt, ultime 600 lettere] %s\n" % (
                iso(ora()), nome, etichetta, prompt[-600:],
            ))
            esito, testo, dett, uso = openai_compat.chiama_chat(f, modello, prompt, timeout=timeout)
            log.write("[openai] esito=%s uso=%s%s\n" % (
                esito, json.dumps(uso, ensure_ascii=False) if uso else "null",
                (" dett=" + dett[:300]) if dett else "",
            ))
            if testo:
                log.write(testo + ("\n" if not testo.endswith("\n") else ""))
            return esito, testo, dett, uso
    except TimeoutError as e:
        return "occupato", "", str(e), None


def _seleziona_dettaglio(testo, limite=400, extra_pat=None, preserva_reset=False):
    """Seleziona preferibilmente le righe con causa reale (error/ERROR/usage limit/turn.failed),
    evitando che warning iniziali (es. WARN codex_mcp_startup) occupino dett[:200]."""
    righe = [r.strip() for r in (testo or "").splitlines() if r.strip()]
    if not righe:
        return ""
    rilevanti = [r for r in righe if _RE_DETTAGLIO_CAUSA.search(r)]
    if extra_pat:
        for r in righe:
            if r not in rilevanti and re.search(extra_pat, r, re.I):
                rilevanti.append(r)
    if preserva_reset:
        for r in righe:
            if r not in rilevanti and _RE_DETTAGLIO_RESET.search(r):
                rilevanti.append(r)
    if rilevanti:
        uniche = list(dict.fromkeys(rilevanti))
        cap = min(limite, 200) if len(uniche) > 1 else limite
        scelte = []
        tot = 0
        for r in reversed(uniche):
            add = len(r) + (1 if scelte else 0)
            if scelte and tot + add > cap:
                break
            scelte.append(r)
            tot += add
        scelte.reverse()
        return "\n".join(scelte)[:limite]
    return (testo or "").strip()[-limite:]


# ---------------------------------------------------------------- esecuzione
def esegui_su(cfg, nome, livello, prompt, cwd, log_path, categoria=None):
    """Esegue un fornitore. Ritorna (esito, testo, dettaglio, uso) con esito in
    ok | quota | login | occupato | config | rete | fermo | errore."""
    f = cfg["fornitori"][nome]
    if f.get("tipo") == "openai":
        return _esegui_openai(cfg, nome, livello, prompt, log_path, categoria=categoria)
    dati_dir = cartella_dati(cfg)
    cmd, env, modello, stdin_text, tmp_prompt = costruisci_comando(f, livello, prompt, dati_dir=dati_dir)
    pat_quota = _pattern_fornitore(f, "pattern_quota", _PATTERN_QUOTA_PREDEFINITO)
    pat_login = _pattern_fornitore(f, "pattern_login", _PATTERN_LOGIN_PREDEFINITO)
    jsonl_cfg = f.get("jsonl") if isinstance(f.get("jsonl"), dict) else None
    inatt_min = cfg["esecuzione"].get("inattivita_minuti", 5)
    if categoria:
        inatt_min = (cfg["esecuzione"].get("inattivita_per_categoria") or {}).get(categoria, inatt_min)
    inatt = inatt_min * 60
    tot = (cfg["esecuzione"].get("timeout_totale_minuti", 0) or 0) * 60
    acc = {"testo": "", "finale": None, "errore": None}
    ultimo = [time.time()]
    righe_err = []
    inizio = time.time()
    log_lock = threading.Lock()
    stato_lock = threading.Lock()
    log_chiuso = [False]
    motivo = None
    p = None

    try:
        with Slot(cfg, nome), apri_privato(log_path, "a", encoding="utf-8") as log:
            def scrivi_log(s):
                with log_lock:
                    if not log_chiuso[0]:
                        try:
                            log.write(s)
                        except ValueError:
                            pass

            scrivi_log("\n=== %s %s %s ===\n[prompt, ultime 600 lettere] %s\n" % (iso(ora()), nome, modello, prompt[-600:]))
            stdin_mode = subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL
            try:
                cmd_avvio, tmp_prompt_win = PLAT.prepara_comando(cmd, dati_dir=dati_dir)
                if tmp_prompt_win and not tmp_prompt:
                    tmp_prompt = tmp_prompt_win
                p = PLAT.avvia_gruppo(cmd_avvio, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      stdin=stdin_mode, text=True, encoding="utf-8", errors="replace", bufsize=1)
            except OSError as e:
                scrivi_log("[errore avvio] %s\n" % e)
                with log_lock:
                    log_chiuso[0] = True
                return "errore", "", t("regista.start_failed", err=e), None

            def leggi_err():
                try:
                    for r in p.stderr:
                        with stato_lock:
                            righe_err.append(r)
                            ultimo[0] = time.time()
                        scrivi_log("[err] " + r)
                except ValueError:
                    pass

            te = threading.Thread(target=leggi_err, daemon=True)
            te.start()

            def leggi_out():
                parser = f.get("parser", "testo")
                try:
                    for r in p.stdout:
                        with stato_lock:
                            ultimo[0] = time.time()
                        scrivi_log(r)
                        try:
                            with stato_lock:
                                estrai(parser, r, acc, jsonl_cfg)
                        except Exception as e:  # noqa: BLE001
                            scrivi_log("[parser-err] %s\n" % e)
                except ValueError:
                    pass

            to = threading.Thread(target=leggi_out, daemon=True)
            to.start()

            ti = None
            if stdin_text is not None and p.stdin is not None:
                def scrivi_in():
                    try:
                        p.stdin.write(stdin_text)
                        p.stdin.flush()
                    except OSError:
                        pass
                    finally:
                        try:
                            p.stdin.close()
                        except OSError:
                            pass

                ti = threading.Thread(target=scrivi_in, daemon=True)
                ti.start()

            try:
                while p.poll() is None:
                    time.sleep(1)
                    with stato_lock:
                        silenzio = time.time() - ultimo[0]
                        testo_err = "".join(righe_err[-20:]) + (acc.get("errore") or "")
                    if silenzio > inatt:
                        cpu = _cpu_gruppo(p)
                        if cpu is None:
                            # Windows: CPU non misurabile = "sconosciuto", non e' prova di inattivita'
                            with stato_lock:
                                ultimo[0] = time.time()
                            scrivi_log("[vivo] silenzioso, CPU non misurabile su questa piattaforma: timer azzerato\n")
                        elif cpu > 2.0:
                            with stato_lock:
                                ultimo[0] = time.time()
                            scrivi_log("[vivo] silenzioso ma CPU gruppo %.1f%% > 2%%, timer azzerato\n" % cpu)
                        else:
                            motivo = t("regista.idle_stopped", mins=round(inatt / 60, 2))
                    elif tot and time.time() - inizio > tot:
                        motivo = t("regista.total_timeout")
                    if re.search(pat_quota, testo_err, re.I):
                        motivo = "quota"
                    if motivo:
                        PLAT.termina_albero(p)
                        break
            finally:
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                to.join(5)
                te.join(5)
                if ti is not None:
                    ti.join(2)
                PLAT.chiudi_gruppo(p)
                for pipe in (p.stdout, p.stderr, p.stdin):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except OSError:
                            pass
                with log_lock:
                    log_chiuso[0] = True
    except TimeoutError as e:
        return "occupato", "", str(e), None
    finally:
        if tmp_prompt:
            try:
                os.unlink(tmp_prompt)
            except OSError:
                pass

    finalizza_estrai(f.get("parser", "testo"), acc, jsonl_cfg)
    if acc.get("rate") and nome in _fornitori_claude(cfg):
        salva_quota_claude(cfg, nome, acc["rate"])
    testo = acc["finale"] if acc["finale"] is not None else acc["testo"]
    m_uso = re.search(r"\[uso\] input=(\d+) output=(\d+)", "".join(righe_err))
    if m_uso:
        acc["uso"] = {"input": int(m_uso.group(1)), "output": int(m_uso.group(2))}
    uso = acc.get("uso")
    err_righe_src = "\n".join(x for x in ("".join(righe_err), acc.get("errore") or "", acc.get("grezzo", "")) if x)
    fallito = (p.returncode not in (0, None)) or bool(acc.get("errore"))
    err_match = err_righe_src or (testo if fallito else "")
    pat_config = _pattern_fornitore(f, "pattern_config", _PATTERN_CONFIG_PREDEFINITO)
    if motivo == "quota" or (fallito and re.search(pat_quota, err_match, re.I)):
        return "quota", testo, _seleziona_dettaglio(err_match, 400, extra_pat=pat_quota, preserva_reset=True), uso
    if fallito and re.search(pat_login, err_match, re.I):
        return "login", testo, _seleziona_dettaglio(err_match, 300, extra_pat=pat_login), uso
    if p.returncode == 75 or re.search(r"^OCCUPATO", err_match, re.M):
        return "occupato", testo, err_match.strip()[-200:], uso
    if fallito and pat_config and re.search(pat_config, err_match, re.I):
        return "config", testo, _seleziona_dettaglio(err_match, 400, extra_pat=pat_config), uso
    pat_rete = cfg["esecuzione"].get("pattern_rete")
    if fallito and pat_rete and f.get("quota", {}).get("metodo") != "locale" and re.search(pat_rete, err_match, re.I):
        return "rete", testo, _seleziona_dettaglio(err_match, 400, extra_pat=pat_rete), uso
    if motivo:
        return "fermo", testo, motivo, uso
    if fallito:
        dett_err = _seleziona_dettaglio(err_righe_src, 400) or acc.get("errore") or t("regista.exit_code", code=p.returncode)
        return "errore", testo, dett_err, uso
    return "ok", testo, "", uso


def riassunto(testo, n=10):
    matches = list(re.finditer(
        r"^\s*\**(?:RIASSUNTO|SUMMARY):?\**:?\s*$|^\s*\**(?:RIASSUNTO|SUMMARY)\**:", testo, re.M | re.I
    ))
    pezzo = testo[matches[-1].start():] if matches else testo
    righe = [r for r in pezzo.strip().splitlines() if r.strip()]
    return "\n".join(righe[: n + 1])


_RE_SOLO_TESTO = re.compile(
    r"\b(?:text\s+only|only|solo\s+il\s+testo|reply\s+with|do\s+not\s+create\s+files)\b",
    re.I,
)
_RE_RIASSUNTO_FINE = re.compile(r"^[ \t]*[#* \t]*RIASSUNTO\b", re.M | re.I)
_RE_PREAMBOLO = re.compile(
    r"^[ \t]*(?:here\s+(?:is|are)|here's|ecco|di\s+seguito)\b[^\n]*:[ \t]*\r?\n[ \t]*\r?\n",
    re.I,
)
_RE_VIETA_TAGLIO = re.compile(r"\b(?:no\s+trimming|non\s+tagliare)\b", re.I)


def _e_fornitore_qwen(cfg, nome, modello_id=None):
    nomi_qwen = ("locale-qwen", "qwen-locale")
    if nome in nomi_qwen or modello_id in nomi_qwen:
        return True
    f = (cfg.get("fornitori") or {}).get(nome) or {}
    return (f.get("quota") or {}).get("metodo") == "locale" and "qwen" in str(nome or "").lower()


def _testo_compito_puro(compito):
    return re.split(r"\n\n--- FILE |<<<DATI-[0-9a-f]+>>>", compito or "", maxsplit=1)[0]


def _chiede_solo_testo(compito):
    return bool(_RE_SOLO_TESTO.search(_testo_compito_puro(compito)))


def _sbusta_fence_unico(testo):
    s = testo.strip()
    righe = s.splitlines()
    if len(righe) < 2:
        return testo
    if not re.match(r"^[ \t]*```[^\n`]*$", righe[0]) or not re.match(r"^[ \t]*```[ \t]*$", righe[-1]):
        return testo
    depth = 0
    for r in righe[1:-1]:
        if re.match(r"^[ \t]*```[ \t]*$", r):
            if depth == 0:
                return testo
            depth -= 1
        elif re.match(r"^[ \t]*```[^\s`]+", r):
            depth += 1
    if depth != 0:
        return testo
    return "\n".join(righe[1:-1])


def pulisci_risposta_qwen(testo: str) -> str:
    """Pulisce le risposte di Qwen locale per compiti di solo testo:
    rimuove RIASSUNTO finale, sbusta un singolo blocco fenced, toglie preamboli
    ('Here is ...:', 'Ecco ...:') seguiti da riga vuota, e rimuove spazi finali.
    Se la pulizia svuota il testo, restituisce l'originale."""
    if not isinstance(testo, str) or not testo:
        return testo
    s = _sbusta_fence_unico(testo)
    m_rias = _RE_RIASSUNTO_FINE.search(s)
    if m_rias:
        s = s[:m_rias.start()]
    s_lead = s.lstrip("\r\n")
    m_pre = _RE_PREAMBOLO.match(s_lead)
    if m_pre:
        s = s_lead[m_pre.end():]
    s2 = _sbusta_fence_unico(s)
    if s2 != s:
        s = s2
        m_rias2 = _RE_RIASSUNTO_FINE.search(s)
        if m_rias2:
            s = s[:m_rias2.start()]
        s_lead2 = s.lstrip("\r\n")
        m_pre2 = _RE_PREAMBOLO.match(s_lead2)
        if m_pre2:
            s = s_lead2[m_pre2.end():]
    s = s.rstrip()
    if not s.strip():
        return testo
    return s


def _stima_token_parole(testo: str) -> int:
    return int(round(len((testo or "").split()) * 1.4))


def _taglia_testo_testa_coda(testo: str, max_parole: int) -> tuple[str, int, int]:
    spans = [m.span() for m in re.finditer(r"\S+", testo)]
    n = len(spans)
    if n <= max_parole or max_parole <= 0:
        return testo, n, 0
    utili = max(2, max_parole - 7)
    if utili >= n:
        return testo, n, 0
    testa_n = max(1, utili // 2)
    coda_n = max(1, utili - testa_n)
    if testa_n + coda_n >= n:
        return testo, n, 0
    omesse = n - testa_n - coda_n
    testa = testo[:spans[testa_n - 1][1]].rstrip()
    coda = testo[spans[n - coda_n][0]:].lstrip()
    marcatore = "[... %d words omitted by regista ...]" % omesse
    nuovo = "%s\n%s\n%s\n" % (testa, marcatore, coda)
    return nuovo, testa_n + coda_n + 7, omesse


def taglia_input(paths: list[str], limite_token: int) -> tuple[list[str], dict]:
    """Costruisce copie tagliate in una cartella temporanea se i file superano limite_token
    (stima: parole * 1.4). Il primo file (documento principale) viene tagliato per ultimo e meno."""
    paths = list(paths or [])
    if not paths:
        return [], {
            "tagliato": False, "token_prima": 0, "token_dopo": 0,
            "file_tagliati": [], "temp_dir": None, "per_file": [],
        }
    testi, parole = [], []
    for p in paths:
        with open(espandi(p), encoding="utf-8", errors="replace") as fh:
            txt = fh.read()
        testi.append(txt)
        parole.append(len(txt.split()))
    tot_parole_prima = sum(parole)
    tok_prima = int(round(tot_parole_prima * 1.4))
    max_parole_tot = max(1, int(limite_token / 1.4))

    if tok_prima <= limite_token or tot_parole_prima <= max_parole_tot:
        return list(paths), {
            "tagliato": False,
            "token_prima": tok_prima,
            "token_dopo": tok_prima,
            "file_tagliati": [],
            "temp_dir": None,
            "per_file": [
                {"originale": p, "usato": p, "tagliato": False,
                 "parole_prima": n, "parole_dopo": n, "parole_omesse": 0}
                for p, n in zip(paths, parole, strict=False)
            ],
        }

    k = len(paths)
    if k == 1:
        quote = [max_parole_tot]
    else:
        n0 = parole[0]
        sec = parole[1:]
        n_sec = sum(sec)
        min_per_sec = 20
        min_sec_tot = sum(min(n, min_per_sec) for n in sec)
        if n_sec == 0:
            quote = [max_parole_tot] + [0] * (k - 1)
        elif n0 <= max_parole_tot - min_sec_tot:
            budget_sec = max_parole_tot - n0
            quote_sec = [min(n, max(min(n, min_per_sec), int(budget_sec * n / n_sec))) for n in sec]
            while sum(quote_sec) > budget_sec:
                idx_max = max(range(len(quote_sec)), key=lambda i: quote_sec[i] - min(sec[i], 10))
                if quote_sec[idx_max] <= min(sec[idx_max], 10):
                    break
                quote_sec[idx_max] -= 1
            quote = [n0] + quote_sec
        else:
            r0 = min(1.0, max_parole_tot / float(n0 + 0.25 * n_sec))
            r_sec = 0.25 * r0
            quote_sec = [min(n, max(min(n, 10), int(r_sec * n))) for n in sec]
            q0 = min(n0, max(10, max_parole_tot - sum(quote_sec)))
            while q0 + sum(quote_sec) > max_parole_tot:
                if sum(quote_sec) > len(sec) * 2:
                    idx_max = max(range(len(quote_sec)), key=lambda i: quote_sec[i])
                    quote_sec[idx_max] = max(0, quote_sec[idx_max] - 1)
                elif q0 > 10:
                    q0 -= 1
                else:
                    break
            quote = [q0] + quote_sec

    temp_dir = tempfile.mkdtemp(prefix="regista-trim-")
    nuovi_percorsi, file_tagliati, per_file = [], [], []
    nomi_usati = set()
    tot_parole_dopo = 0
    for idx, (p, txt, n_prima, q_target) in enumerate(zip(paths, testi, parole, quote, strict=False)):
        if q_target < n_prima:
            txt_t, n_dopo, omesse = _taglia_testo_testa_coda(txt, q_target)
            if omesse > 0:
                base = os.path.basename(p) or ("input_%d.txt" % idx)
                if base in nomi_usati:
                    base = "%d_%s" % (idx, base)
                nomi_usati.add(base)
                dest = os.path.join(temp_dir, base)
                scrivi_testo_atomico(dest, txt_t)
                nuovi_percorsi.append(dest)
                file_tagliati.append(os.path.basename(p) or base)
                per_file.append({
                    "originale": p, "usato": dest, "tagliato": True,
                    "parole_prima": n_prima, "parole_dopo": n_dopo, "parole_omesse": omesse,
                })
                tot_parole_dopo += n_dopo
                continue
        nuovi_percorsi.append(p)
        per_file.append({
            "originale": p, "usato": p, "tagliato": False,
            "parole_prima": n_prima, "parole_dopo": n_prima, "parole_omesse": 0,
        })
        tot_parole_dopo += n_prima

    if not file_tagliati:
        shutil.rmtree(temp_dir, ignore_errors=True)
        temp_dir = None

    return nuovi_percorsi, {
        "tagliato": bool(file_tagliati),
        "token_prima": tok_prima,
        "token_dopo": int(round(tot_parole_dopo * 1.4)),
        "file_tagliati": file_tagliati,
        "temp_dir": temp_dir,
        "per_file": per_file,
    }


def _componi_compito_con_inputs(compito_base, orig_paths, actual_paths, lang_op):
    testo = compito_base
    for orig_p, act_p in zip(orig_paths, actual_paths, strict=False):
        with open(espandi(act_p), encoding="utf-8", errors="replace") as fh:
            testo += "\n\n--- FILE %s ---\n%s" % (orig_p, incapsula_dati(fh.read(), lang=lang_op))
    return testo


def _qwen_esclusi_per_contesto(cfg, X, piano):
    out = []
    for c in piano.get("esclusi") or []:
        if not _e_fornitore_qwen(cfg, c["fornitore"], c.get("pid")):
            continue
        cap_k = X.capacita(cfg, c["pid"]).get("contesto_k")
        if cap_k and re.search(r"(?:contesto|context)\s+\d+K\s*>\s*\d+%", c.get("motivo") or "", re.I):
            out.append((c, float(cap_k)))
    return out


def _tenta_taglio_qwen(a, cfg, X, R, stato, escludi, op, piano, compito_base, inputs_eff, cwd, lang_op):
    """Se Qwen locale e' escluso per limite di contesto e gli input possono essere tagliati al 55%,
    costruisce copie tagliate e ricalcola il piano. Ritorna (piano, op, compito_qwen, nota_taglio, temp_dir)."""
    if not inputs_eff or _RE_VIETA_TAGLIO.search(compito_base or ""):
        return piano, op, None, "", None
    qwen_ctx = _qwen_esclusi_per_contesto(cfg, X, piano)
    if not qwen_ctx:
        return piano, op, None, "", None
    cap_k = max(k for _, k in qwen_ctx)
    cap_tok = int(cap_k * 1000)
    target_tot = int(0.55 * cap_tok)

    if piano["ordine"]:
        op_sim = dict(op, ctx_tok=min(op["ctx_tok"], target_tot))
        try:
            piano_sim = X.pianifica(R, cfg, stato, a.categoria, escludi=escludi, **op_sim)
        except ValueError:
            return piano, op, None, "", None
        if not piano_sim["ordine"] or not _e_fornitore_qwen(cfg, piano_sim["scelto"]["fornitore"], piano_sim["scelto"].get("pid")):
            return piano, op, None, "", None

    inputs_risolti = [espandi(p) if os.path.exists(espandi(p)) else _risolvi_input_path(p, cwd) for p in inputs_eff]
    tok_base_parole = _stima_token_parole(compito_base)
    tok_base_bytes = int(round(len((compito_base or "").encode("utf-8", "replace")) / 3.5))
    limite_inp = max(100, target_tot - tok_base_parole)

    trim_info = None
    nuovi_paths = inputs_risolti
    compito_tagliato = None
    op_nuovo = op
    for _ in range(3):
        prev_dir = trim_info.get("temp_dir") if trim_info else None
        nuovi_paths, trim_info = taglia_input(inputs_risolti, limite_inp)
        if prev_dir and prev_dir != trim_info.get("temp_dir"):
            shutil.rmtree(prev_dir, ignore_errors=True)
        if not trim_info["tagliato"]:
            break
        compito_tagliato = _componi_compito_con_inputs(compito_base, inputs_eff, nuovi_paths, lang_op)
        op_nuovo = _opzioni_instradamento(a, cfg, compito_tagliato, nuovi_paths)
        if op_nuovo["ctx_tok"] <= target_tot:
            break
        inp_bytes_tok = max(1, op_nuovo["ctx_tok"] - tok_base_bytes)
        disponibile_tok = max(100, target_tot - tok_base_bytes - 80 * len(inputs_risolti))
        ratio = max(0.2, min(0.92, disponibile_tok / float(inp_bytes_tok)))
        nuovo_lim = max(100, int(trim_info["token_dopo"] * ratio))
        if nuovo_lim >= limite_inp:
            nuovo_lim = max(100, int(limite_inp * 0.8))
        limite_inp = nuovo_lim

    if not trim_info or not trim_info["tagliato"] or compito_tagliato is None:
        if trim_info and trim_info.get("temp_dir"):
            shutil.rmtree(trim_info["temp_dir"], ignore_errors=True)
        return piano, op, None, "", None

    try:
        piano_nuovo = X.pianifica(R, cfg, stato, a.categoria, escludi=escludi, **op_nuovo)
    except ValueError:
        if trim_info.get("temp_dir"):
            shutil.rmtree(trim_info["temp_dir"], ignore_errors=True)
        return piano, op, None, "", None

    if not piano_nuovo["ordine"] or not _e_fornitore_qwen(cfg, piano_nuovo["scelto"]["fornitore"], piano_nuovo["scelto"].get("pid")):
        if trim_info.get("temp_dir"):
            shutil.rmtree(trim_info["temp_dir"], ignore_errors=True)
        return piano, op, None, "", None

    pct_prima = int(round(100.0 * op["ctx_tok"] / float(cap_tok)))
    pct_dopo = int(round(100.0 * op_nuovo["ctx_tok"] / float(cap_tok)))
    nota = "  taglio: %d%%→%d%% (file %s)" % (pct_prima, pct_dopo, ", ".join(trim_info["file_tagliati"]))
    return piano_nuovo, op_nuovo, compito_tagliato, nota, trim_info.get("temp_dir")


def _parsa_score_campione(testo):
    if not testo:
        return None, ""
    m = re.search(r"\*{0,2}SCORE\*{0,2}\s*[:=]\s*\*{0,2}([1-5])(?:\s*/\s*5)?\b", testo, re.I)
    score = int(m.group(1)) if m else None
    m_err = re.search(r"\*{0,2}ERRORS?\*{0,2}\s*[:=]\s*(.*)", testo, re.I | re.S)
    errors = m_err.group(1).strip()[:400] if m_err else ""
    return score, errors


def _risolvi_verificatore_spec(cfg, X, spec):
    spec = (spec or "gemini-hydrogen:medium").strip()
    if ":" in spec:
        mod_spec, eff_spec = spec.split(":", 1)
    else:
        mod_spec, eff_spec = spec, None
    pids = X.risolvi_forzatura(cfg, mod_spec, eff_spec)
    if not pids:
        raise ValueError(t("estensioni.plan_model_not_found", model=mod_spec, prov=""))
    pid = pids[0]
    p = cfg["profili"]["modelli"][pid]
    eff = eff_spec or (p.get("effort") or {}).get("media") or "medium"
    return X.risolvi_braccio(cfg, pid, eff), mod_spec, eff_spec


def _verifica_campione_batch(a, cfg, items, ok_items, base_compito, cwd, ris_dir, batch_ident, fail_n):
    X = _x()
    lang_op = _lingua_operai(cfg)
    n_step = getattr(a, "campione", None)
    if n_step is None or a.secco:
        return 0 if fail_n == 0 else 1
    if n_step < 1:
        print("Errore: --campione deve essere >= 1", file=sys.stderr)
        return 2
    ver_spec = getattr(a, "verificatore", None) or "gemini-hydrogen:medium"
    soglia_media = float(getattr(a, "soglia_media", 3.0))
    soglia_scarse = float(getattr(a, "soglia_scarse", 0.25))
    try:
        ver_b, ver_mod_spec, ver_eff_spec = _risolvi_verificatore_spec(cfg, X, ver_spec)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2

    batch_abs = os.path.abspath(espandi(a.batch))
    seed_name = os.path.basename(batch_abs)
    rng = random.Random(seed_name)
    if ok_items:
        n_pick = min(len(ok_items), max(1, len(ok_items) // n_step))
        campionati = rng.sample(ok_items, n_pick)
    else:
        campionati = []

    sc_ver = {"modello": ver_b["modello"], "effort": ver_b["effort"], "etichetta": ver_b["etichetta"]}
    log_path = percorso_confinato(ris_dir, batch_ident + "-campione.log")
    voci = []
    for it in campionati:
        try:
            with open(it["out_path"], encoding="utf-8", errors="replace") as fh:
                risp_testo = fh.read()
        except OSError:
            risp_testo = ""
        inp_txt, _ = _leggi_inputs_compito(it["input_risolti"], cwd, lang_op)
        prompt_ver = (
            "Score this answer 1-5 against the task and the inputs "
            "(5 = fully correct and faithful, 3 = usable with fixes, 1 = unreliable). "
            "Reply: SCORE: <n> then ERRORS: <short list>\n\n"
            "TASK:\n" + incapsula_dati(base_compito + it["compito"], "TASK", lang=lang_op)
            + inp_txt
            + "\n\nANSWER:\n" + incapsula_dati(risp_testo, "ANSWER", lang=lang_op)
        )
        t0 = time.time()
        esito_v, testo_v, dett_v, uso_v = esegui_su(
            cfg, ver_b["fornitore"], sc_ver, prompt_ver, cwd, log_path, categoria="verifica"
        )
        durata_v = round(time.time() - t0, 1)
        registra(cfg, {
            "id": "%s-camp-%s" % (batch_ident, it["id"]),
            "fornitore": ver_b["fornitore"], "livello": ver_b["etichetta"],
            "braccio": ver_b["chiave"], "modello": ver_b["modello"], "effort": ver_b["effort_nome"],
            "esito": esito_v, "tipo": "verifica", "ruolo": "verificatore",
            "durata_s": durata_v, "dettaglio": (dett_v or "")[:200],
            "uso": uso_v, "compito": "verifica campione lotto",
        })
        if esito_v == "ok":
            score, errors = _parsa_score_campione(testo_v)
        else:
            score, errors = None, (dett_v or esito_v)[:200]
        voci.append({
            "id": it["id"], "out": it["out_path"], "score": score,
            "errors": errors, "esito_verifica": esito_v,
        })

    voti = [v["score"] for v in voci if v["score"] is not None]
    n_val = len(voti)
    if n_val > 0:
        media = sum(voti) / float(n_val)
        scarse_frac = sum(1 for s in voti if s <= 2) / float(n_val)
        superato = (media >= soglia_media) and (scarse_frac <= soglia_scarse)
    else:
        media = 0.0
        scarse_frac = 1.0
        superato = False
    esito_lbl = "SUPERATO" if superato else "FALLITO"
    print("CAMPIONE: n=%d, media=%.2f, scarse=%.1f%% → %s" % (n_val, media, scarse_frac * 100.0, esito_lbl))

    report_path = espandi(a.batch) + ".campione.json"
    report = {
        "batch": espandi(a.batch),
        "verificatore": ver_b["chiave"],
        "campione_passo": n_step,
        "seme": seed_name,
        "soglia_media": soglia_media,
        "soglia_scarse": soglia_scarse,
        "n": n_val,
        "media": round(media, 3),
        "scarse": round(scarse_frac, 4),
        "scarse_pct": round(scarse_frac * 100.0, 1),
        "esito": esito_lbl,
        "superato": superato,
        "rifatto": False,
        "voci": voci,
    }
    scrivi_testo_atomico(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    if superato:
        return 0 if fail_n == 0 else 1

    if not getattr(a, "rifai_se_fallisce", False):
        return 6

    rifai_ok, rifai_fail = 0, 0
    escl_rifai = [x for x in (a.escludi or "").split(",") if x and x != ver_b["fornitore"]]
    for it in items:
        if os.path.exists(it["out_path"]):
            with open(it["out_path"], encoding="utf-8", errors="replace") as fh:
                prev_txt = fh.read()
            scrivi_testo_atomico(it["out_path"] + ".prima", prev_txt)
        sub_a = argparse.Namespace(**vars(a))
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", it["id"]).strip("._-") or "item"
        sub_a.batch = None
        sub_a.compito = it["prompt_testo"]
        sub_a._compito_base = base_compito + it["compito"]
        sub_a._input_gia_inclusi = it["input_risolti"]
        sub_a.input = []
        sub_a.out = it["out_path"]
        sub_a.nome = "%s-rifai-%s" % (batch_ident, safe_id)
        sub_a.modello = ver_mod_spec
        sub_a.effort = ver_eff_spec
        sub_a.fornitore = None
        sub_a.da = None
        sub_a.tipo = None
        sub_a.livello = None
        sub_a.escludi = ",".join(escl_rifai) or None
        sub_a.no_cache = True
        sub_a.campione = None
        sub_a.rifai_se_fallisce = False
        if _cmd_esegui_singolo(sub_a, cfg) == 0:
            rifai_ok += 1
        else:
            rifai_fail += 1
    report["rifatto"] = True
    report["rifatto_ok"] = rifai_ok
    report["rifatto_falliti"] = rifai_fail
    scrivi_testo_atomico(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return 0 if rifai_fail == 0 else 1


def _fornitori_categoria(cfg, categoria, difficolta, escludi=()):
    prof = cfg.get("profili") or {}
    return {
        p["fornitore"] for p in prof.get("modelli", {}).values()
        if p.get("attivo", True)
        and p.get("fornitore") in cfg["fornitori"]
        and p.get("fornitore") not in escludi
        and (p.get("punteggi") or {}).get(categoria) is not None
        and (p.get("effort") or {}).get(difficolta) is not None
    }


def _instrada_classico(cfg, categoria, difficolta, stato, escludi=()):
    """(Instradamento deterministico a punteggi, usato se instradamento.attivo e' false.)
    Sceglie modello+effort dalla mappa (config.profili): il piu' economico che raggiunge il
    punteggio minimo per la difficolta', tra quelli disponibili; poi gli altri disponibili come
    riserva; infine i non disponibili.
    Ritorna [(fornitore, {modello, effort, etichetta, punteggio}), ...] in ordine di tentativo."""
    prof = cfg.get("profili") or {}
    if categoria not in prof.get("categorie", {}):
        raise SystemExit(t("common.unknown_category", name=categoria, valid=", ".join(prof.get("categorie", {}))))
    minimo = prof.get("soglie", {"facile": 3, "media": 4, "difficile": 5}).get(difficolta, 4)
    adatti_ok, riserva_ok, adatti_no, riserva_no = [], [], [], []
    for pid, p in prof.get("modelli", {}).items():
        forn = p["fornitore"]
        if forn in escludi or forn not in cfg["fornitori"] or not p.get("attivo", True):
            continue
        punt = (p.get("punteggi") or {}).get(categoria)
        eff = (p.get("effort") or {}).get(difficolta)
        if punt is None or eff is None:
            continue
        modello = p["modello"].replace("{effort}", eff)
        sc = {"modello": modello, "effort": "" if "{effort}" in p["modello"] else eff,
              "etichetta": modello + ("" if "{effort}" in p["modello"] else "/" + eff), "punteggio": punt, "id": pid,
              "soglia_ok": punt >= minimo}
        ok, perche = disponibile(cfg, forn, stato, sc)
        costo = p.get("costo", 3)
        rim = (stato.get(forn) or {}).get("rimanente")
        if rim is not None:
            for pen in sorted(prof.get("penalita_quota", []), key=lambda x: x["sotto"]):
                if rim < pen["sotto"]:
                    costo += pen["aggiungi"]
                    break
        sc.update(costo=costo, disponibile=ok, perche=perche)
        voce = (costo, -punt, pid, forn, sc)
        if ok:
            (adatti_ok if punt >= minimo else riserva_ok).append(voce)
        else:
            (adatti_no if punt >= minimo else riserva_no).append(voce)
    adatti_ok.sort(key=lambda x: (x[0], x[1], x[2]))
    riserva_ok.sort(key=lambda x: (x[1], x[0], x[2]))  # sotto soglia: prima i piu' bravi
    adatti_no.sort(key=lambda x: (x[0], x[1], x[2]))
    riserva_no.sort(key=lambda x: (x[1], x[0], x[2]))
    return [(v[3], v[4]) for v in adatti_ok + riserva_ok + adatti_no + riserva_no]


def _x():
    if QUI not in sys.path:
        sys.path.insert(0, QUI)
    import estensioni  # noqa: E402
    return _compat_estensioni(estensioni)


def instrada(cfg, categoria, difficolta, stato, escludi=(), **opzioni):
    """Ordine di tentativo [(fornitore, scelta)]. Con config.instradamento.attivo usa il costo atteso
    (P1-P12); altrimenti l'instradamento a punteggi. Le chiavi storiche di 'scelta' restano (pannello)."""
    X = _x()
    if not X.instradamento_attivo(cfg):
        return _instrada_classico(cfg, categoria, difficolta, stato, escludi)
    prof = cfg.get("profili") or {}
    if categoria not in prof.get("categorie", {}):
        raise SystemExit(t("common.unknown_category", name=categoria, valid=", ".join(prof.get("categorie", {}))))
    piano = X.pianifica(sys.modules[__name__], cfg, stato, categoria, difficolta, escludi=escludi, **opzioni)
    return _scelte_da_piano(piano)


def _scelte_da_piano(piano):
    out = []
    for c in piano["ordine"]:
        out.append((c["fornitore"], _scelta(c, piano)))
    for c in piano["esclusi"]:
        out.append((c["fornitore"], {"modello": c["modello"], "effort": c["effort"], "etichetta": c["etichetta"],
                                     "punteggio": (c.get("punteggi") or {}).get(piano["categoria"]), "id": c["pid"],
                                     "braccio": c["chiave"], "soglia_ok": False, "costo": None,
                                     "disponibile": False, "perche": c["motivo"]}))
    return out


def _scelta(c, piano):
    return {"modello": c["modello"], "effort": c["effort"], "etichetta": c["etichetta"], "punteggio": c["punteggio"],
            "id": c["pid"], "braccio": c["chiave"], "soglia_ok": bool(c["ammesso"]),
            "costo": round(c["E"], 1), "disponibile": True, "perche": c.get("nota") or "ok",
            "q": None if c["q"] is None else round(c["q"], 3), "E": round(c["E"], 1),
            "parti": {"token_x_lambda": round(c["c_tok"], 1), "tempo": round(c["c_tempo"], 1),
                      "rifacimento": round(c["rifacimento"], 1), "verifica": c["c_ver"]},
            "lambda": c["lam"], "T_k": round(c["T"], 1), "minuti": round(c["minuti"], 1),
            "scelto": c is piano["scelto"], "modo": piano["modo"] if c is piano["scelto"] else "",
            "esplorazione": bool(piano["esplorazione"] and c is piano["scelto"]), "famiglia": c["famiglia"]}


def _opzioni_instradamento(a, cfg, compito="", inputs=()):
    """Argomenti comuni di esegui/instrada -> opzioni di pianifica (rubrica, ruolo, controllo, contesto)."""
    X = _x()
    rub = None
    if getattr(a, "rubrica", None):
        rub = X.leggi_rubrica(a.rubrica)
    if getattr(a, "verifica", None):
        controllo = "script"
    elif getattr(a, "criteri", None):
        controllo = "criteri"
    else:
        controllo = "regista"
    ctx = X.stima_contesto(sys.modules[__name__], compito, inputs)
    return {"difficolta": getattr(a, "difficolta", None), "rubrica": rub, "ruolo": getattr(a, "ruolo", None) or "normale",
            "controllo": controllo, "fornitore": getattr(a, "fornitore", None), "modello": getattr(a, "modello", None),
            "effort": getattr(a, "effort", None), "n_file": ctx["n_file"], "ctx_tok": ctx["token"], "compito": compito,
            "con_input": bool(inputs)}


def _lbl_val(kind, val, lang=None):
    key = {
        ("diff", "facile"): "regista.lbl_diff_facile",
        ("diff", "media"): "regista.lbl_diff_media",
        ("diff", "difficile"): "regista.lbl_diff_difficile",
        ("src", "--difficolta"): "regista.lbl_src_diff",
        ("src", "rubrica"): "regista.lbl_src_rubrica",
        ("src", "predefinita"): "regista.lbl_src_default",
        ("role", "normale"): "regista.lbl_role_normale",
        ("role", "esame"): "regista.lbl_role_esame",
        ("role", "finale"): "regista.lbl_role_finale",
        ("ctrl", "regista"): "regista.lbl_ctrl_regista",
        ("ctrl", "script"): "regista.lbl_ctrl_script",
        ("ctrl", "criteri"): "regista.lbl_ctrl_criteri",
        ("mode", "sicuro"): "regista.lbl_mode_sicuro",
        ("mode", "cascata"): "regista.lbl_mode_cascata",
        ("mode", "esplorazione"): "regista.lbl_mode_esplorazione",
        ("mode", "forzato"): "regista.lbl_mode_forzato",
    }.get((kind, val))
    return t(key, _lang=lang) if key else val


def _stampa_piano(piano, tutti=False, stream=None, cfg_righe=None):
    out = stream or sys.stdout
    rub = piano["rubrica"]
    if rub:
        r_txt = t(
            "regista.plan_rubric_detail",
            file=rub["file"],
            ctx=rub["contesto"],
            openness=rub["apertura"],
            domain=rub["dominio"],
            risk=rub["rischio"],
            total=rub["totale"],
            full=t("regista.plan_rubric_full") if rub["giudizio_pieno"] else "",
        )
    else:
        r_txt = t("regista.plan_no_rubric")
    print(t(
        "regista.plan_header",
        cat=piano["categoria"] or "-",
        macro=piano["macro"] or "-",
        diff=_lbl_val("diff", piano["difficolta"]),
        src=_lbl_val("src", piano["fonte_difficolta"]),
        rub=r_txt,
        role=_lbl_val("role", piano["ruolo"]),
        ctrl=_lbl_val("ctrl", piano["controllo"]),
        q_min=piano["q_min"],
    ), file=out)
    g = piano["gate"]
    print(t(
        "regista.plan_learning",
        state=t("regista.plan_p7_on") if piano["p7"] else t("regista.plan_p7_off"),
        ok=g["con_esito"],
        tot=g["totale"],
        pct=g["percento"],
        extra="" if piano["p7"] else t("regista.plan_p7_expl_off"),
    ), file=out)
    usati = sorted({c["fornitore"] for c in piano["candidati"]})
    lam_items = riga_lambda(piano["lambda"], usati)
    print(t("regista.plan_lambda_hdr", items=lam_items), file=out)
    for av in piano["avvisi"]:
        print(t("common.warning_prefix", msg=av), file=out)
    print(" #  %-24s %-17s %5s %6s = %6s + %5s + %5s + %4s  %5s  %s" % (
        t("regista.plan_col_arm"), t("regista.plan_col_provider"), "q", "E[C]", "tok*L",
        t("regista.plan_col_time"), t("regista.plan_col_rework"), t("regista.plan_col_verify"), "L",
        t("regista.plan_col_notes")), file=out)
    righe_max = (cfg_righe if cfg_righe else 12) if not tutti else len(piano["ordine"])
    for i, c in enumerate(piano["ordine"], 1):
        if i > righe_max:
            print(t("regista.plan_more_arms", n=len(piano["ordine"]) - righe_max), file=out)
            break
        note = []
        if c is piano["scelto"]:
            note.append(t("regista.plan_chosen_tag", mode=_lbl_val("mode", piano["modo"])))
        elif c is piano["sicuro"]:
            note.append(t("regista.plan_safe_tag"))
        if c.get("preferenza_locale"):
            note.append(t("regista.plan_local_pref_tag"))
        if not c["ammesso"]:
            note.append(c.get("nota") or t("regista.plan_below_qmin"))
        print("%2d  %-24s %-17s %5s %6.1f = %6.1f + %5.1f + %5.1f + %4.0f  %5.2f  %s" % (
            i, c["chiave"], c["fornitore"], "-" if c["q"] is None else "%.2f" % c["q"], c["E"], c["c_tok"],
            c["c_tempo"], c["rifacimento"], c["c_ver"], c["lam"], " ".join(note)), file=out)
        if tutti:
            print(t(
                "regista.plan_arm_detail",
                T=c["T"],
                src_T=c["fonte_T"],
                mins=c["minuti"],
                src_t=c["fonte_minuti"],
                ptech=c["p_tech"],
                weight=c["peso"],
                n=c["n_gruppo"],
            ), file=out)
    if piano["esclusi"]:
        per = {}
        for c in piano["esclusi"]:
            per.setdefault(c["motivo"], []).append(c["chiave"])
        excl_txt = " | ".join("%s: %s" % (m, ", ".join(ks if tutti else ks[:4]) + (
            "" if tutti or len(ks) <= 4 else " +%d" % (len(ks) - 4))) for m, ks in per.items())
        print(t("regista.plan_excluded", items=excl_txt), file=out)


def riga_lambda(lam, fornitori):
    """Voci della riga Lambda (R3: 'none' se vuota; Q2: fonte di B e pavimento di scarsita')."""
    voci = []
    for f in fornitori:
        if f not in lam:
            continue
        fin = lam[f].get("finestre") or {}
        parti = []
        for w, x in fin.items():
            tipo = x.get("tipo_B")
            src = {"storia": " " + t("estensioni.burn_short_storia"),
                   "deleghe": " " + t("estensioni.burn_short_deleghe"),
                   "neutro": " " + t("estensioni.burn_short_neutro")}.get(tipo, "")
            parti.append("%s R%.0f H%.0f B%s%s s%.2f%s%s" % (
                w, x["R"], x["H"], x["B"], src, x["sigma"],
                t("regista.plan_scarcity_tag") if x.get("scarsita") else "",
                t("regista.plan_lambda_res", res=x["riserva"]) if x.get("riserva") else ""))
        voci.append("%s %.2f%s" % (f, lam[f]["lambda"], (" [" + ", ".join(parti) + "]") if parti else ""))
    return " | ".join(voci) if voci else t("regista.plan_lambda_none")


def fmt_quota_finestra(w, x):
    """R3: '5h 40% (resets 12-11 18:00)'; senza ripristino noto niente parentesi; quota ignota = '?'."""
    rem = x.get("rimanente") if isinstance(x, dict) else None
    rem_s = rem if _e_num(rem) else "?"
    rip = ((x.get("ripristino") if isinstance(x, dict) else None) or "")[5:16].replace("T", " ")
    if rip:
        return t("regista.quota_win_fmt", win=w, rem=rem_s, date=rip)
    return t("regista.quota_win_fmt_noreset", win=w, rem=rem_s)


def abilita_temporanei(cfg, fornitore=None, consenti=False, env=None):
    """R2: attiva SOLO in memoria i fornitori di REGISTA_ENABLE=prov1,prov2 e, con --allow-disabled, quello
    richiesto. Il config su disco non cambia. Ritorna il messaggio d'errore se il fornitore richiesto resta
    disattivato, altrimenti None."""
    env = os.environ if env is None else env
    nomi = {x.strip() for x in (env.get("REGISTA_ENABLE") or "").split(",") if x.strip()}
    if consenti and fornitore:
        nomi.add(fornitore)
    for n in nomi:
        f = (cfg.get("fornitori") or {}).get(n)
        if isinstance(f, dict) and not f.get("attivo", True):
            f["attivo"] = True
    f = (cfg.get("fornitori") or {}).get(fornitore) if fornitore else None
    if isinstance(f, dict) and not f.get("attivo", True):
        return t("regista.provider_disabled_explicit", prov=fornitore)
    return None


def _percorso_config_demo():
    env_cfg = os.environ.get("REGISTA_CONFIG")
    if env_cfg:
        return env_cfg
    if os.path.exists(CONFIG_ESEMPIO):
        return CONFIG_ESEMPIO
    if os.path.exists(CONFIG):
        return CONFIG
    return CONFIG_ESEMPIO


def _shift_iso_testo(testo, delta):
    if not delta:
        return testo
    def _rep(m):
        t = da_iso(m.group(0))
        return iso(t + delta) if t is not None else m.group(0)
    return _RE_ISO_SHIFT.sub(_rep, testo)


def _prepara_demo(cfg, tmp_dir):
    """Copia examples/demo/ in tmp_dir traslando i timestamp rispetto all'ora corrente."""
    demo_src = os.path.join(RADICE, "examples", "demo")
    if not os.path.isdir(demo_src):
        raise SystemExit(t("regista.demo_dir_missing", path=demo_src))
    assicura_dir_privata(tmp_dir)
    q_dati = leggi_json(os.path.join(demo_src, "quote.json"), {})
    ts_list = []
    if isinstance(q_dati, dict):
        for v in q_dati.values():
            if isinstance(v, dict):
                ts = da_iso(v.get("aggiornato"))
                if ts is not None:
                    ts_list.append(ts)
    delta = (ora() - max(ts_list)) if ts_list else dt.timedelta(0)
    for fname in ("quote.json", "registro.jsonl", "inventario.json"):
        src = os.path.join(demo_src, fname)
        if os.path.isfile(src):
            with open(src, encoding="utf-8") as fh:
                contenuto = fh.read()
            scrivi_testo_atomico(os.path.join(tmp_dir, fname), _shift_iso_testo(contenuto, delta))
    cfg_demo = json.loads(json.dumps(cfg))
    cfg_demo["_demo"] = True
    cfg_demo.setdefault("esecuzione", {})["cartella_dati"] = tmp_dir
    if isinstance(cfg_demo.get("instradamento"), dict) and isinstance(cfg_demo["instradamento"].get("inventario"), dict):
        cfg_demo["instradamento"]["inventario"]["file"] = os.path.join(tmp_dir, "inventario.json")
        cfg_demo["instradamento"]["inventario"]["ping_txt"] = os.path.join(tmp_dir, "ping.txt")
    return cfg_demo


def _cmd_instrada_con_cfg(a, cfg, demo=False):
    escludi = set(x for x in (a.escludi or "").split(",") if x)
    categorie = (cfg.get("profili") or {}).get("categorie", {})
    if a.categoria not in categorie:
        print(t("common.unknown_category", name=a.categoria, valid=", ".join(categorie)), file=sys.stderr)
        return 2
    err = abilita_temporanei(cfg, a.fornitore, getattr(a, "consenti_disattivati", False))
    if err:
        print(err, file=sys.stderr)
        return 2
    X = _x()
    if not X.instradamento_attivo(cfg):
        diff = a.difficolta or "media"
        stato = _stato_quote(cfg) if demo else aggiorna_quote(cfg, soli=_fornitori_categoria(cfg, a.categoria, diff, escludi))
        sc = _instrada_classico(cfg, a.categoria, diff, stato, escludi)
        if a.json:
            print(json.dumps([{"fornitore": n, **s} for n, s in sc], ensure_ascii=False))
            return 0
        if demo:
            print(t("regista.demo_banner"))
        _avvisa_quota_claude(cfg, stato)
        print(t("regista.classic_header", cat=a.categoria, diff=diff))
        for i, (n, s) in enumerate(sc, 1):
            print(t(
                "regista.classic_row",
                idx=i,
                prov=n,
                label=s["etichetta"],
                score=s["punteggio"],
                cost=s["costo"],
                sub="" if s["soglia_ok"] else t("regista.classic_below_thresh"),
                unavail="" if s["disponibile"] else t("regista.classic_unavail", reason=s["perche"]),
            ))
        if getattr(a, "explain", False):
            print()
            print(_formatta_spiegazione_classica(sc, cfg, a.categoria, diff))
        return 0
    compito = a.compito or ""
    for path in a.input or []:
        try:
            with open(espandi(path), encoding="utf-8", errors="replace") as fh:
                compito += "\n\n--- FILE %s ---\n%s" % (path, fh.read())
        except OSError as e:
            print(t("regista.cannot_read_input", path=path, err=e), file=sys.stderr)
            return 2
    try:
        op = _opzioni_instradamento(a, cfg, compito, a.input or [])
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    stato = _stato_quote(cfg) if demo else aggiorna_quote(cfg)
    try:
        piano = X.pianifica(sys.modules[__name__], cfg, stato, a.categoria, escludi=escludi, **op)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    if a.json:
        _avvisa_quota_claude(cfg, stato, stream=sys.stderr)
        print(json.dumps([{"fornitore": n, **s} for n, s in _scelte_da_piano(piano)], ensure_ascii=False))
        return 0
    if demo:
        print(t("regista.demo_banner"))
    _avvisa_quota_claude(cfg, stato)
    _stampa_piano(piano, tutti=a.tutti, cfg_righe=cfg["instradamento"].get("righe_instrada"))
    if getattr(a, "explain", False):
        print()
        print(formatta_spiegazione_piano(piano, cfg))
    return 0


def cmd_instrada(a):
    if getattr(a, "demo", False):
        cfg_base = carica_config(_percorso_config_demo())
        with tempfile.TemporaryDirectory(prefix="regista-demo-") as tmp_dir:
            cfg_demo = _prepara_demo(cfg_base, tmp_dir)
            return _cmd_instrada_con_cfg(a, cfg_demo, demo=True)
    return _cmd_instrada_con_cfg(a, carica_config(), demo=False)


def _file_modificati(cwd, t0):
    """Elenca file modificati in cwd (git status --short o fallback mtime >= t0)."""
    try:
        r = subprocess.run(["git", "-C", cwd, "status", "--short"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        if r.returncode == 0:
            righe = [x for x in r.stdout.splitlines() if x.strip()]
            return righe[:40]
    except Exception:  # noqa: BLE001
        pass
    toccati = []
    try:
        base_depth = cwd.rstrip(os.sep).count(os.sep)
        for radice, dirs, files in os.walk(cwd):
            if radice.rstrip(os.sep).count(os.sep) - base_depth >= 3:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
            for fn in files:
                p = os.path.join(radice, fn)
                try:
                    if os.path.getmtime(p) >= t0:
                        toccati.append(os.path.relpath(p, cwd))
                        if len(toccati) >= 40:
                            return toccati
                except OSError:
                    pass
    except OSError:
        pass
    return toccati


def _risolvi_input_path(path, cwd):
    p = espandi(path)
    if os.path.exists(p) or os.path.isabs(p) or not cwd:
        return p
    cand = os.path.join(cwd, p)
    return cand if os.path.exists(cand) else p


def _leggi_inputs_compito(inputs, cwd, lang_op):
    testo = ""
    risolti = []
    for path in inputs or []:
        p = _risolvi_input_path(path, cwd)
        with open(p, encoding="utf-8", errors="replace") as fh:
            testo += "\n\n--- FILE %s ---\n%s" % (path, incapsula_dati(fh.read(), lang=lang_op))
        risolti.append(p)
    return testo, risolti


def _esegui_batch(a, cfg):
    X = _x()
    R = sys.modules[__name__]
    lang_op = _lingua_operai(cfg)
    cwd = espandi(a.cwd)
    if not os.path.isdir(cwd):
        print(t("regista.run_missing_cwd_dir", cwd=cwd), file=sys.stderr)
        return 2
    try:
        items = X.carica_batch_jsonl(R, a.batch)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    dati = cartella_dati(cfg)
    ris_dir = os.path.join(dati, "risultati")
    batch_ident = nome_sicuro(a.nome, "--nome") if a.nome else (
        "batch-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    )
    base_compito = (a.compito + "\n\n") if a.compito and a.compito != "-" else ""
    for it in items:
        try:
            inp_txt, inp_risolti = _leggi_inputs_compito(it["input"], cwd, lang_op)
        except OSError as e:
            print(t("regista.cannot_read_input", path=",".join(it["input"]), err=e), file=sys.stderr)
            return 2
        it["prompt_testo"] = base_compito + it["compito"] + inp_txt
        it["input_risolti"] = inp_risolti
        if it["out"]:
            p_out = espandi(it["out"])
            it["out_path"] = p_out if os.path.isabs(p_out) else os.path.join(cwd, p_out)
        else:
            safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", it["id"]).strip("._-") or "item"
            it["out_path"] = percorso_confinato(ris_dir, "%s-%s.md" % (batch_ident, safe_id))

    nuovo = bool(a.modello) or (bool(a.categoria) and X.instradamento_attivo(cfg))
    escludi = set(x for x in (a.escludi or "").split(",") if x)

    def _run_singolo(it):
        sub_a = argparse.Namespace(**vars(a))
        sub_a.batch = None
        sub_a.compito = it["prompt_testo"]
        sub_a._compito_base = base_compito + it["compito"]
        sub_a.out = it["out_path"]
        sub_a.nome = "%s-%s" % (batch_ident, re.sub(r"[^A-Za-z0-9._-]+", "_", it["id"]).strip("._-") or "item")
        # Evita doppia lettura input in cmd_esegui: passiamo input_risolti solo per hash cache via _input_gia_inclusi
        sub_a._input_gia_inclusi = it["input_risolti"]
        sub_a.input = []
        sub_a.campione = None
        sub_a.rifai_se_fallisce = False
        return _cmd_esegui_singolo(sub_a, cfg)

    if not nuovo:
        ok_n, fail_n = 0, 0
        ok_items = []
        for it in items:
            if _run_singolo(it) == 0:
                ok_n += 1
                ok_items.append(it)
            else:
                fail_n += 1
        print(t("regista.run_batch_summary", ok=ok_n, total=len(items), cache=0, batched=0, single=ok_n, failed=fail_n))
        return _verifica_campione_batch(a, cfg, items, ok_items, base_compito, cwd, ris_dir, batch_ident, fail_n)

    stato = aggiorna_quote(cfg)
    try:
        op = _opzioni_instradamento(a, cfg, items[0]["prompt_testo"], items[0]["input_risolti"])
        piano = X.pianifica(R, cfg, stato, a.categoria, escludi=escludi, **op)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    if not piano["ordine"]:
        if (items[0]["input_risolti"]
                and not _RE_VIETA_TAGLIO.search(base_compito + items[0]["compito"])
                and _qwen_esclusi_per_contesto(cfg, X, piano)):
            ok_n, fail_n = 0, 0
            ok_items = []
            for it in items:
                if _run_singolo(it) == 0:
                    ok_n += 1
                    ok_items.append(it)
                else:
                    fail_n += 1
            print(t("regista.run_batch_summary", ok=ok_n, total=len(items), cache=0, batched=0, single=ok_n, failed=fail_n))
            return _verifica_campione_batch(a, cfg, items, ok_items, base_compito, cwd, ris_dir, batch_ident, fail_n)
        motivi = sorted({c["motivo"] for c in piano["esclusi"]})
        print(t("regista.run_esito_no_model", reasons="; ".join(motivi)[:300] or t("regista.run_no_arm_for_cat")))
        return 1
    if piano["rete_giu"] and not a.secco:
        print(t("regista.run_esito_net_down", id=batch_ident))
        return 3

    sc = piano["scelto"]
    nome = sc["fornitore"]
    f = cfg["fornitori"][nome]
    scelta = {"modello": sc["modello"], "effort": sc["effort"], "etichetta": sc["etichetta"]}
    formato = X.formato_risposta(cfg, a.categoria)
    istruzioni = _istruzioni_operaio(cfg, f, formato)
    task_hdr = t("worker.task_header", _lang=lang_op)
    ac = X.accorpamento_cfg(cfg)

    cache_n, batched_n, single_n, fail_n = 0, 0, 0, 0
    ok_items = []
    rimanenti = []
    for it in items:
        usa_c = X.cache_ammessa(
            cfg, a.categoria, piano["requisiti"]["strumenti"],
            compito=it["prompt_testo"], input_paths=it["input_risolti"],
            no_cache=bool(getattr(a, "no_cache", False)),
        )
        it["_usa_cache"] = usa_c
        if usa_c and not a.secco:
            full_p = istruzioni + "\n\n" + task_hdr + "\n" + it["prompt_testo"]
            k_c = X.chiave_cache(R, full_p, it["input_risolti"], sc["chiave"], a.categoria)
            it["_cache_key"] = k_c
            hit = X.cache_cerca(R, cfg, k_c)
            if hit is not None:
                scrivi_testo_atomico(it["out_path"], hit["risposta"])
                registra(cfg, {
                    "id": "%s-%s" % (batch_ident, it["id"]),
                    "fornitore": nome, "livello": sc["etichetta"], "esito": "ok",
                    "tipo": a.categoria or "predefinita", "categoria": a.categoria,
                    "macro": piano["macro"], "difficolta": piano["difficolta"],
                    "braccio": sc["chiave"], "modello": sc["modello"], "effort": sc["effort_nome"],
                    "durata_s": 0.0, "dettaglio": "cache_hit", "compito": it["compito"][:140],
                    "uso": {"input": 0, "output": 0}, "esito_qualita": hit.get("esito_qualita"),
                    "qualita_fonte": "cache", "controllo": piano["controllo"],
                    "cascata": 0, "tentativo": 0, "forzato": piano["forzato"],
                    "cache_hit": True, "cache_chiave": k_c,
                })
                cache_n += 1
                ok_items.append(it)
                continue
        rimanenti.append(it)

    batch_ok = (
        ac["attivo"]
        and a.categoria in ac["categorie"]
        and not a.verifica
        and not a.criteri
        and not a.secco
        and len(rimanenti) >= 2
    )
    if batch_ok:
        cap_k = X.capacita(cfg, sc["pid"]).get("contesto_k", 128)
        base_tok = max(1, (len(istruzioni) + len(task_hdr)) // 4)
        lotti, singoli = X.impacchetta_lotti(rimanenti, cfg, base_tokens=base_tok, contesto_k=cap_k)
    else:
        lotti, singoli = [], rimanenti

    log_path = percorso_confinato(ris_dir, batch_ident + ".log")
    e_qwen_lotto = _e_fornitore_qwen(cfg, nome, sc.get("pid"))
    for idx_l, lotto in enumerate(lotti, start=1):
        nonce, batch_prompt = X.costruisci_prompt_lotto(R, lotto, lang_op=lang_op)
        full_prompt = istruzioni + "\n\n" + task_hdr + "\n" + batch_prompt
        t0 = time.time()
        marca = X.segna_in_corso(R, cfg, "%s-L%d" % (batch_ident, idx_l), nome, sc["chiave"])
        try:
            esito, testo, dett, uso = esegui_su(cfg, nome, scelta, full_prompt, cwd, log_path, categoria=a.categoria)
        finally:
            X.togli_in_corso(marca)
        durata = round(time.time() - t0, 1)
        if esito == "ok":
            trovati, mancanti = X.separa_risposte_lotto(testo, nonce, [it["id"] for it in lotto])
            lotto_pulita = False
            for it in lotto:
                if it["id"] in trovati:
                    risp = trovati[it["id"]]
                    if e_qwen_lotto and _chiede_solo_testo(base_compito + it["compito"]):
                        risp_p = pulisci_risposta_qwen(risp)
                        if risp_p != risp:
                            risp = risp_p
                            lotto_pulita = True
                    scrivi_testo_atomico(it["out_path"], risp)
                    if it.get("_usa_cache") and it.get("_cache_key"):
                        X.cache_salva(
                            R, cfg, it["_cache_key"],
                            id_origine="%s-%s" % (batch_ident, it["id"]),
                            braccio=sc["chiave"], fornitore=nome, livello=sc["etichetta"],
                            modello=sc["modello"], effort=sc["effort_nome"], categoria=a.categoria,
                            esito_qualita=None, qualita_fonte=None, risposta=risp,
                        )
                    batched_n += 1
                    ok_items.append(it)
            voce_lotto = {
                "id": "%s-L%d" % (batch_ident, idx_l),
                "fornitore": nome, "livello": sc["etichetta"], "esito": "ok",
                "tipo": a.categoria or "predefinita", "categoria": a.categoria,
                "macro": piano["macro"], "difficolta": piano["difficolta"],
                "braccio": sc["chiave"], "modello": sc["modello"], "effort": sc["effort_nome"],
                "durata_s": durata, "dettaglio": "batch:%d/%d" % (len(trovati), len(lotto)),
                "compito": "batch(%d)" % len(lotto), "uso": uso,
                "controllo": piano["controllo"], "cascata": 0, "tentativo": 1,
                "forzato": piano["forzato"], "batch_dimensione": len(lotto),
            }
            if lotto_pulita:
                voce_lotto["pulita"] = True
            registra(cfg, voce_lotto)
            if mancanti:
                if ac["riprova_singoli_su_errore"]:
                    print(t("regista.run_batch_fallback_single", n=len(mancanti)), file=sys.stderr, flush=True)
                    for it in lotto:
                        if it["id"] in mancanti:
                            if _run_singolo(it) == 0:
                                single_n += 1
                                ok_items.append(it)
                            else:
                                fail_n += 1
                else:
                    fail_n += len(mancanti)
        else:
            if ac["riprova_singoli_su_errore"]:
                print(t("regista.run_batch_fallback_single", n=len(lotto)), file=sys.stderr, flush=True)
                for it in lotto:
                    if _run_singolo(it) == 0:
                        single_n += 1
                        ok_items.append(it)
                    else:
                        fail_n += 1
            else:
                fail_n += len(lotto)

    for it in singoli:
        if _run_singolo(it) == 0:
            single_n += 1
            ok_items.append(it)
        else:
            fail_n += 1

    ok_tot = cache_n + batched_n + single_n
    print(t("regista.run_batch_summary", ok=ok_tot, total=len(items), cache=cache_n,
            batched=batched_n, single=single_n, failed=fail_n))
    return _verifica_campione_batch(a, cfg, items, ok_items, base_compito, cwd, ris_dir, batch_ident, fail_n)


def cmd_esegui(a):
    cfg = carica_config()
    if not a.cwd:
        print(t("regista.run_missing_cwd"), file=sys.stderr)
        return 2
    if getattr(a, "batch", None):
        return _esegui_batch(a, cfg)
    if not a.compito:
        print(t("regista.run_missing_task_or_batch"), file=sys.stderr)
        return 2
    return _cmd_esegui_singolo(a, cfg)


def _cmd_esegui_singolo(a, cfg):
    lang_op = _lingua_operai(cfg)
    cwd = espandi(a.cwd)
    if not os.path.isdir(cwd):
        print(t("regista.run_missing_cwd_dir", cwd=cwd), file=sys.stderr)
        return 2
    X = _x()
    nuovo = bool(a.modello) or (bool(a.categoria) and X.instradamento_attivo(cfg))
    if a.effort and not a.modello:
        print(t("regista.run_effort_needs_model"), file=sys.stderr)
        return 2
    if (a.categoria or a.modello) and any((a.da, a.tipo, a.livello)):
        print(t("regista.run_cat_conflict"), file=sys.stderr)
        return 2
    if a.categoria and a.fornitore and not nuovo:
        print(t("regista.run_cat_prov_conflict"), file=sys.stderr)
        return 2
    if not nuovo and any((a.rubrica, a.verifica, a.criteri, a.ruolo)):
        print(t("regista.run_opts_need_cat"), file=sys.stderr)
        return 2
    if a.fornitore and a.fornitore not in cfg["fornitori"]:
        print(t("common.unknown_provider", name=a.fornitore, valid=", ".join(cfg["fornitori"])), file=sys.stderr)
        return 2
    err = abilita_temporanei(cfg, a.fornitore, getattr(a, "consenti_disattivati", False))
    if err:
        print(err, file=sys.stderr)
        return 2
    if a.tipo and a.tipo != "predefinita":
        catene_cfg = cfg.get("catene") or {}
        if a.tipo not in catene_cfg or not isinstance(catene_cfg[a.tipo], list):
            validi = ["predefinita"] + [k for k, v in catene_cfg.items() if isinstance(v, list)]
            print(t("regista.run_unknown_chain_type", tipo=a.tipo, valid=", ".join(validi)), file=sys.stderr)
            return 2
    if a.categoria:
        categorie = (cfg.get("profili") or {}).get("categorie", {})
        if a.categoria not in categorie:
            print(t("common.unknown_category", name=a.categoria, valid=", ".join(categorie)), file=sys.stderr)
            return 2

    catena = []
    if not a.categoria and not a.modello:
        catena = [a.fornitore] if a.fornitore else list(
            cfg.get("catene", {}).get(a.tipo) if a.tipo and a.tipo != "predefinita" else cfg["catena"])
        if a.da:
            if a.da not in catena:
                print(t("regista.run_da_not_in_chain", da=a.da, chain=", ".join(catena)), file=sys.stderr)
                return 2
            catena = catena[catena.index(a.da):]

    dati = cartella_dati(cfg)
    compito = a.compito
    if compito == "-":
        compito = sys.stdin.read()
    elif a.stdin and not sys.stdin.isatty():
        compito = compito + "\n\n" + incapsula_dati(sys.stdin.read(), "STDIN", lang=lang_op)
    compito_base = getattr(a, "_compito_base", None)
    if compito_base is None:
        compito_base = compito
        a._compito_base = compito_base
    for path in a.input or []:
        try:
            with open(espandi(path), encoding="utf-8", errors="replace") as fh:
                compito += "\n\n--- FILE %s ---\n%s" % (path, incapsula_dati(fh.read(), lang=lang_op))
        except OSError as e:
            print(t("regista.cannot_read_input", path=path, err=e), file=sys.stderr)
            return 2

    try:
        ident = nome_sicuro(a.nome, "--nome") if a.nome else (
            dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        )
        ris_dir = os.path.join(dati, "risultati")
        out = espandi(a.out) if a.out else percorso_confinato(ris_dir, ident + ".md")
        log_path = percorso_confinato(ris_dir, ident + ".log")
    except ValueError as e:
        print(t("common.error_prefix", msg=e), file=sys.stderr)
        return 2
    # guardia: --out non deve mai coincidere con un file prodotto dall'operaio
    mtime_out = os.path.getmtime(out) if os.path.exists(out) else None

    def scrivi_risultato(testo_ris):
        nonlocal out, mtime_out
        cur = os.path.getmtime(out) if os.path.exists(out) else None
        if cur is not None and cur != mtime_out:
            cand = percorso_confinato(ris_dir, ident + ".risposta.md")
            if os.path.abspath(cand) == os.path.abspath(out) or os.path.exists(cand):
                cand = percorso_confinato(ris_dir, ident + "." + uuid.uuid4().hex[:4] + ".risposta.md")
            out = cand
            print(t("regista.run_out_modified", out=out))
        scrivi_testo_atomico(out, testo_ris)
        mtime_out = os.path.getmtime(out)  # le nostre scritture non contano come modifiche esterne
        return out

    escludi = set(x for x in (a.escludi or "").split(",") if x)
    if nuovo:
        return _esegui_instradato(a, cfg, compito, cwd, dati, ident, log_path, scrivi_risultato, escludi)
    if a.categoria:  # instradamento a punteggi (instradamento.attivo = false)
        diff = a.difficolta or "media"
        stato = aggiorna_quote(cfg, soli=_fornitori_categoria(cfg, a.categoria, diff, escludi))
        _avvisa_quota_claude(cfg, stato)
        scelte = _instrada_classico(cfg, a.categoria, diff, stato, escludi)
        if not scelte:
            print(t("regista.run_no_model_cat", cat=a.categoria))
            return 1
        print(t("regista.run_routing_classic", chain=" > ".join("%s/%s" % (n, sc["etichetta"]) for n, sc in scelte[:4])))
    else:
        scelte = [(n, None) for n in catena if n not in escludi]
        stato = aggiorna_quote(cfg, soli=[n for n, _ in scelte])
        _avvisa_quota_claude(cfg, stato)
    if a.secco:
        chain_txt = " > ".join(
            "%s/%s%s" % (n, (sc or {}).get("etichetta") or a.livello or cfg["fornitori"][n].get("livello_predefinito", "alto"),
                         "" if disponibile(cfg, n, stato, sc or a.livello)[0] else t(
                             "regista.run_unavail_paren", reason=disponibile(cfg, n, stato, sc or a.livello)[1]))
            for n, sc in scelte
        )
        print(t("regista.run_dry_chain", chain=chain_txt))
        return 0

    parziale = ""
    interrotto = False
    inizio_delega = time.time()
    passaggi = []
    attese_rete = cfg["esecuzione"].get("attese_rete_secondi", [60, 120, 240])
    formato = X.formato_risposta(cfg, None) if X.instradamento_attivo(cfg) else ""
    task_hdr = t("worker.task_header", _lang=lang_op)

    for idx, (nome, scelta) in enumerate(scelte):
        f = cfg["fornitori"][nome]
        livello = scelta or a.livello or f.get("livello_predefinito", "alto")
        stato = _aggiorna_stato_da_disco(cfg, stato, nome)
        ok, perche = disponibile(cfg, nome, stato, livello)
        if not ok:
            lbl = nome if not scelta else nome + "/" + scelta["etichetta"]
            passaggi.append(t("regista.run_skipped", label=lbl, reason=perche))
            if a.fornitore:
                etichetta_pre = livello["etichetta"] if isinstance(livello, dict) else livello
                print(t("regista.run_forced_unavail", prov=nome, label=etichetta_pre, reason=perche))
                print(t("regista.run_steps", steps=" | ".join(passaggi)))
                return 1
            continue
        prompt = _istruzioni_operaio(cfg, f, formato) + "\n\n" + task_hdr + "\n" + compito
        file_mod = _file_modificati(cwd, inizio_delega) if (interrotto and not _senza_strumenti(f)) else []
        prompt += _blocco_parziale(cfg, parziale, file_mod)

        modello_reale, _, _ = _risolvi_modello(f, livello)
        etichetta = livello["etichetta"] if isinstance(livello, dict) else livello
        tentativi_rete = 0
        saltato_dopo_rete = False
        while True:
            if tentativi_rete > 0:
                stato = _aggiorna_stato_da_disco(cfg, stato, nome)
                ok_r, perche_r = disponibile(cfg, nome, stato, livello)
                if not ok_r:
                    passaggi.append(t("regista.run_skipped", label=nome + "/" + etichetta, reason=perche_r))
                    if a.fornitore:
                        print(t("regista.run_forced_unavail", prov=nome, label=etichetta, reason=perche_r))
                        print(t("regista.run_steps", steps=" | ".join(passaggi)))
                        return 1
                    saltato_dopo_rete = True
                    break
            t0 = time.time()
            esito, testo, dett, uso = esegui_su(cfg, nome, livello, prompt, cwd, log_path, categoria=a.categoria)
            durata = round(time.time() - t0, 1)
            if esito == "ok" and testo.lstrip().upper().startswith("NON_POSSO"):
                esito, dett = "errore", t("regista.run_no_tools", text=testo.strip()[:150])
            pulita = False
            if esito == "ok" and _e_fornitore_qwen(cfg, nome) and _chiede_solo_testo(compito_base):
                testo_p = pulisci_risposta_qwen(testo)
                if testo_p != testo:
                    testo = testo_p
                    pulita = True
            voce_reg = {"id": ident, "fornitore": nome, "livello": etichetta, "modello": modello_reale,
                        "esito": esito, "tipo": a.categoria or a.tipo or "predefinita",
                        "durata_s": durata, "dettaglio": dett[:200], "compito": compito[:140], "uso": uso}
            if pulita:
                voce_reg["pulita"] = True
            registra(cfg, voce_reg)
            if f.get("quota", {}).get("metodo") == "budget":
                stato = aggiorna_quote(cfg, soli=[nome])
            passaggi.append("%s/%s: %s in %ss%s" % (nome, etichetta, esito, durata, (" (" + dett[:80] + ")") if dett else ""))
            if esito == "rete":
                if tentativi_rete < len(attese_rete):
                    attesa = attese_rete[tentativi_rete]
                    tentativi_rete += 1
                    print(t("regista.run_net_wait", prov=nome, label=etichetta, sec=attesa,
                            attempt=tentativi_rete, total=len(attese_rete)), file=sys.stderr, flush=True)
                    time.sleep(attesa)
                    continue
                if parziale.strip():
                    scrivi_risultato(parziale)
                print(t("regista.run_esito_net", prov=nome, label=etichetta, id=ident, n=len(attese_rete)))
                print(t("regista.run_steps", steps=" | ".join(passaggi)))
                return 3
            break

        if saltato_dopo_rete:
            continue
        if esito == "ok":
            pulisci_login(cfg, nome)
            scrivi_risultato(testo)
            print(t("regista.run_esito_ok", prov=nome, label=etichetta, id=ident, out=out, extra=""))
            if len(passaggi) > 1:
                print(t("regista.run_steps", steps=" | ".join(passaggi)))
            print(incapsula_dati(riassunto(testo, a.righe), t("worker.summary_label")))
            return 0
        if esito == "quota":
            segna_esaurito(cfg, nome, t("regista.run_quota_during_task"), dett)
        elif esito == "login":
            segna_login(cfg, nome, dett.strip() or t("regista.run_auth_failed"))
        elif esito == "config":
            print(t("regista.run_config_hint", prov=nome, label=etichetta, arm=modello_reale, detail=dett[:160]),
                  file=sys.stderr, flush=True)
        # Accumula lavoro parziale solo dal testo prodotto su interruzione, mai errori CLI
        if esito in ("fermo", "quota", "timeout"):
            interrotto = True
            if testo.strip():
                parziale = (parziale + "\n" + testo).strip()
        rimanenti = [n for n, _ in scelte[idx + 1:]]
        if rimanenti:
            stato = aggiorna_quote(cfg, soli=rimanenti)
    if parziale.strip():
        scrivi_risultato(parziale)
        print(t("regista.run_esito_none_partial", out=out))
    else:
        print(t("regista.run_esito_none"))
    print(t("regista.run_steps", steps=" | ".join(passaggi)))
    return 1


def _istruzioni_operaio(cfg, f, formato=""):
    lang_op = _lingua_operai(cfg)
    if _senza_strumenti(f):
        return (
            f.get("istruzioni_operaio")
            or cfg.get("istruzioni_operaio_locale")
            or t("worker.default_local_instructions", _lang=lang_op)
        )
    return cfg.get("istruzioni_operaio", "") + (("\n" + formato) if formato else "")


def _blocco_parziale(cfg, parziale, file_mod):
    if not (parziale or file_mod):
        return ""
    lang_op = _lingua_operai(cfg)
    lim = cfg["esecuzione"].get("max_caratteri_lavoro_parziale", 20000)
    parti = []
    if file_mod:
        parti.append(t("worker.partial_files_hdr", _lang=lang_op, files="\n".join("- " + x for x in file_mod)))
    if parziale:
        parti.append(parziale[-lim:])
    blocco = t("worker.partial_header", _lang=lang_op)
    blocco += incapsula_dati("\n\n".join(parti), lang=lang_op)
    return blocco


def _quota_istantanea(stato, nome):
    v = stato.get(nome) or {}
    fin = v.get("finestre")
    if isinstance(fin, dict) and fin:
        return {w: x.get("rimanente") for w, x in fin.items() if isinstance(x, dict)}
    if _e_num(v.get("rimanente")):
        return {"unica": v["rimanente"]}
    return None


def _esegui_instradato(a, cfg, compito, cwd, dati, ident, log_path, scrivi_risultato, escludi):
    """Instradamento a costo atteso (P1-P12): braccio scelto, ripieghi tecnici, controllo di qualita'
    (--verifica o --criteri), cascata al massimo di N salti, registro completo per l'apprendimento."""
    X = _x()
    R = sys.modules[__name__]
    inputs_eff = getattr(a, "_input_gia_inclusi", None)
    if inputs_eff is None:
        inputs_eff = a.input or []
    compito_originale = compito
    compito_base = getattr(a, "_compito_base", None)
    if compito_base is None:
        compito_base = _testo_compito_puro(compito)
    try:
        op = _opzioni_instradamento(a, cfg, compito, inputs_eff)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    lang_op = _lingua_operai(cfg)
    task_hdr = t("worker.task_header", _lang=lang_op)
    criteri = None
    if a.criteri:
        try:
            with open(espandi(a.criteri), encoding="utf-8", errors="replace") as fh:
                criteri = fh.read()
        except OSError as e:
            print(t("regista.run_cannot_read_criteria", path=a.criteri, err=e), file=sys.stderr)
            return 2
    stato = aggiorna_quote(cfg)
    _avvisa_quota_claude(cfg, stato)
    cat_dichiarata = a.categoria
    cat_usata, avv_cat = X.controlla_coerenza_categoria(
        cfg, a.categoria, compito, inputs_eff, fissa=getattr(a, "categoria_fissa", False))
    if avv_cat:
        print(avv_cat, file=sys.stderr, flush=True)
        a.categoria = cat_usata
    try:
        piano = X.pianifica(R, cfg, stato, a.categoria, escludi=escludi, **op)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    piano, op, compito_qwen, nota_taglio, trim_temp_dir = _tenta_taglio_qwen(
        a, cfg, X, R, stato, escludi, op, piano, compito_base, inputs_eff, cwd, lang_op
    )
    if compito_qwen is not None:
        compito = compito_qwen
    try:
        return _esegui_instradato_corpo(
            a, cfg, X, R, compito, compito_originale, compito_base, compito_qwen, nota_taglio,
            inputs_eff, op, piano, stato, cat_dichiarata, criteri, cwd, dati, ident, log_path,
            scrivi_risultato, escludi, lang_op, task_hdr,
        )
    finally:
        if trim_temp_dir:
            shutil.rmtree(trim_temp_dir, ignore_errors=True)


def _esegui_instradato_corpo(
    a, cfg, X, R, compito, compito_originale, compito_base, compito_qwen, nota_taglio,
    inputs_eff, op, piano, stato, cat_dichiarata, criteri, cwd, dati, ident, log_path,
    scrivi_risultato, escludi, lang_op, task_hdr,
):
    import shlex
    I = cfg.get("instradamento") or {}
    for av in piano["avvisi"]:
        print(t("common.warning_prefix", msg=av), file=sys.stderr)
    if not piano["ordine"]:
        motivi = sorted({c["motivo"] for c in piano["esclusi"]})
        print(t("regista.run_esito_no_model", reasons="; ".join(motivi)[:300] or t("regista.run_no_arm_for_cat")))
        return 1
    if piano["rete_giu"] and not a.secco:
        print(t("regista.run_esito_net_down", id=ident))
        return 3
    sc = piano["scelto"]
    rub = piano["rubrica"]
    print(t(
        "regista.run_routing_hdr",
        diff=piano["difficolta"],
        src=piano["fonte_difficolta"],
        score=(" %d/10" % rub["totale"]) if rub else "",
        mode=piano["modo"],
        chain=" > ".join("%s/%s" % (c["fornitore"], c["etichetta"]) for c in piano["ordine"][:4]),
    ), flush=True)
    if a.secco:
        f = cfg["fornitori"][sc["fornitore"]]
        if f.get("tipo") == "openai":
            cmd_txt = "POST %s/chat/completions (%s)" % ((f.get("url") or "").rstrip("/"), sc["modello"])
        else:
            cmd, _, _, _, tmp = costruisci_comando(f, {"modello": sc["modello"], "effort": sc["effort"],
                                                       "etichetta": sc["etichetta"]}, "<TASK>", dati_dir=dati)
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            cmd_txt = " ".join(shlex.quote(x) for x in cmd)
        ok, perche = disponibile(cfg, sc["fornitore"], stato, {"modello": sc["modello"], "effort": sc["effort"]})
        print(t(
            "regista.run_dry_routed",
            prov=sc["fornitore"],
            label=sc["etichetta"],
            arm=sc["chiave"],
            unavail="" if ok else "  " + t("regista.classic_unavail", reason=perche),
            cmd=cmd_txt,
        ))
        if a.verifica:
            print(t("regista.run_dry_verify", cmd=a.verifica))
        elif criteri is not None:
            print(t("regista.run_dry_criteria", path=a.criteri))
        _stampa_piano(piano, cfg_righe=cfg["instradamento"].get("righe_instrada"))
        return 0

    I = cfg.get("instradamento") or {}
    CA = I.get("cascata") or {}
    salti_max = CA.get("salti_max", 2)
    timeout_ver = CA.get("timeout_verifica_secondi", 300)
    # A1: pre-controllo --verifica prima di lanciare qualsiasi operaio
    norm_pre = ""
    if a.verifica:
        t0_pre = time.time()
        stato_pre, dett_pre = X.precontrollo_verifica(a.verifica, cwd, timeout_ver)
        norm_pre = X.normalizza_output_verifica(dett_pre) if stato_pre == "ko" else ""
        durata_pre = round(time.time() - t0_pre, 1)
        if stato_pre == "rotto":
            registra(cfg, {"id": ident, "fornitore": None, "livello": None, "esito": "controllo-rotto",
                           "tipo": a.categoria or "predefinita", "categoria": a.categoria,
                           "categoria_dichiarata": cat_dichiarata, "macro": piano["macro"],
                           "difficolta": piano["difficolta"], "fonte_difficolta": piano["fonte_difficolta"],
                           "rubrica": rub, "ruolo": piano["ruolo"], "braccio": None, "modello": None,
                           "effort": None, "durata_s": durata_pre, "dettaglio": dett_pre[:200],
                           "compito": compito[:140], "uso": None, "esito_qualita": "controllo-rotto",
                           "qualita_fonte": "precontrollo", "motivo_qualita": dett_pre[:200],
                           "controllo": piano["controllo"], "cascata": 0, "tentativo": 0,
                           "forzato": piano["forzato"]})
            print(t("regista.run_esito_check_broken", id=ident, reason=dett_pre[:200]))
            return 5
        if stato_pre == "ok":
            print(t("regista.run_precheck_already_pass"), file=sys.stderr, flush=True)

    formato = X.formato_risposta(cfg, a.categoria)
    attese_rete = cfg["esecuzione"].get("attese_rete_secondi", [60, 120, 240])
    lim = cfg["esecuzione"].get("max_caratteri_lavoro_parziale", 20000)
    corrente = sc
    corrente["_esplorazione"] = piano["esplorazione"]
    provati, passaggi = set(), []
    salti = 0
    parziale, nota_cascata = "", ""
    interrotto = False
    inizio_delega = time.time()
    tentativo = 0
    ko_verifica_precedenti = {}  # norm_output -> chiave braccio
    ultimo_arm_ko = None

    def prossimo_tecnico():
        if piano["forzato"]:
            return None
        return next((c for c in piano["ordine"] if c["chiave"] not in provati), None)

    def reinstrada_senza(forn_escluso):
        nonlocal piano
        escludi.add(forn_escluso)
        try:
            piano_nuovo = X.pianifica(R, cfg, stato, a.categoria, escludi=escludi, **op)
        except ValueError:
            return None
        if not piano_nuovo or not piano_nuovo["ordine"]:
            return None
        piano = piano_nuovo
        if salti > 0 and ultimo_arm_ko is not None:
            cand = X.prossimo_salto(cfg, piano, ultimo_arm_ko, provati, ultimo_salto=(salti >= salti_max))
            if cand is not None:
                cand["_esplorazione"] = False
                return cand
        return next((x for x in piano["ordine"] if x["chiave"] not in provati), None)

    while corrente is not None:
        c = corrente
        provati.add(c["chiave"])
        nome = c["fornitore"]
        f = cfg["fornitori"][nome]
        scelta = {"modello": c["modello"], "effort": c["effort"], "etichetta": c["etichetta"]}
        etichetta = c["etichetta"]
        # A2: rileggi da disco lo stato delle quote prima di ogni avvio (nessuna rete)
        stato = _aggiorna_stato_da_disco(cfg, stato)
        ok, perche = disponibile(cfg, nome, stato, scelta)
        if not ok:
            passaggi.append(t("regista.run_skipped", label=nome + "/" + etichetta, reason=perche))
            if piano["forzato"] or a.fornitore:
                print(t("regista.run_forced_unavail", prov=nome, label=etichetta, reason=perche))
                if parziale.strip():
                    scrivi_risultato(parziale)
                print(t("regista.run_steps", steps=" | ".join(passaggi)))
                return 1
            print(t("regista.run_rerouted_quota", prov=nome, label=etichetta, reason=perche), file=sys.stderr, flush=True)
            corrente = reinstrada_senza(nome)
            continue
        compito_braccio = (
            compito_qwen if (compito_qwen is not None and _e_fornitore_qwen(cfg, nome, c.get("pid")))
            else compito_originale
        )
        extra_taglio = nota_taglio if (nota_taglio and _e_fornitore_qwen(cfg, nome, c.get("pid"))) else ""
        prompt = _istruzioni_operaio(cfg, f, formato) + "\n\n" + task_hdr + "\n" + compito_braccio
        usa_cache = (
            tentativo == 0
            and not interrotto
            and not nota_cascata
            and not parziale
            and X.cache_ammessa(
                cfg, a.categoria, piano["requisiti"]["strumenti"],
                compito=compito_braccio, input_paths=inputs_eff, criteri=criteri or "",
                no_cache=bool(getattr(a, "no_cache", False)),
            )
        )
        chiave_c = (
            X.chiave_cache(R, prompt, inputs_eff, c["chiave"], a.categoria, criteri=criteri or "")
            if usa_cache else None
        )
        if usa_cache and chiave_c:
            hit = X.cache_cerca(R, cfg, chiave_c)
            if hit is not None:
                out = scrivi_risultato(hit["risposta"])
                registra(cfg, {
                    "id": ident, "fornitore": nome, "livello": etichetta, "esito": "ok",
                    "tipo": a.categoria or "predefinita", "categoria": a.categoria,
                    "categoria_dichiarata": cat_dichiarata, "macro": piano["macro"],
                    "difficolta": piano["difficolta"], "fonte_difficolta": piano["fonte_difficolta"],
                    "rubrica": rub, "ruolo": piano["ruolo"], "braccio": c["chiave"],
                    "modello": c["modello"], "effort": c["effort_nome"], "durata_s": 0.0,
                    "dettaglio": "cache_hit", "compito": compito[:140],
                    "uso": {"input": 0, "output": 0}, "esito_qualita": hit.get("esito_qualita"),
                    "qualita_fonte": "cache", "motivo_qualita": "",
                    "controllo": piano["controllo"], "cascata": 0, "tentativo": 0,
                    "forzato": piano["forzato"], "cache_hit": True, "cache_chiave": chiave_c,
                })
                print(t("regista.run_esito_ok", prov=nome, label=etichetta, id=ident, out=out,
                        extra=t("regista.cache_hit_note") + extra_taglio))
                print(incapsula_dati(riassunto(hit["risposta"], a.righe), t("worker.summary_label")))
                return 0
        file_mod = _file_modificati(cwd, inizio_delega) if (interrotto and not _senza_strumenti(f)) else []
        prompt += _blocco_parziale(cfg, parziale, file_mod) + nota_cascata
        quota_prima = _quota_istantanea(stato, nome)
        tentativi_rete = 0
        non_disp_retry = None
        while True:
            if tentativi_rete > 0:
                stato = _aggiorna_stato_da_disco(cfg, stato)
                ok_r, perche_r = disponibile(cfg, nome, stato, scelta)
                if not ok_r:
                    non_disp_retry = perche_r
                    break
            tentativo += 1
            t0 = time.time()
            marca = X.segna_in_corso(R, cfg, ident, nome, c["chiave"])
            try:
                esito, testo, dett, uso = esegui_su(cfg, nome, scelta, prompt, cwd, log_path, categoria=a.categoria)
            finally:
                X.togli_in_corso(marca)
            durata = round(time.time() - t0, 1)
            if esito == "ok" and testo.lstrip().upper().startswith("NON_POSSO"):
                esito, dett = "errore", t("regista.run_no_tools", text=testo.strip()[:150])
            pulita = False
            if esito == "ok" and _e_fornitore_qwen(cfg, nome, c.get("pid")) and _chiede_solo_testo(compito_base):
                testo_p = pulisci_risposta_qwen(testo)
                if testo_p != testo:
                    testo = testo_p
                    pulita = True
            qual, fonte_q, motivo_q = None, None, ""
            voto_qual, peso_qual, ctrl_banale, giudizio_camp = None, None, None, None
            if esito == "ok":
                Q = I.get("qualita") or {}
                V = I.get("verificatore") or {}
                if a.verifica:
                    out_risp = scrivi_risultato(testo)
                    okv, motivo_q = X.esegui_verifica(a.verifica, cwd, timeout_ver, risposta_path=out_risp)
                    fonte_q = "verifica"
                    if okv:
                        qual = "ok"
                        ctrl_banale = X.controllo_e_banale(a.verifica, motivo_q, cfg)
                        peso_qual = Q.get("peso_controllo_banale", 0.35) if ctrl_banale else 1.0
                        prob_camp = V.get("campione_probabilita", 0.2)
                        budget_camp = V.get("budget_campione_giorno", 10)
                        seme_camp = V.get("campione_seme")
                        if (a.categoria in (V.get("categorie") or []) and prob_camp > 0 and budget_camp > 0
                                and X.campiona_giudice(ident, prob_camp, seme=seme_camp)
                                and X.giudizi_campione_oggi(R, cfg) < budget_camp):
                            try:
                                _q_c, _m_c, _kv_c, _v_c = X.verifica_criteri(
                                    R, cfg, None, testo, _file_modificati(cwd, inizio_delega), cwd,
                                    c["famiglia"], stato, log_path, a.categoria,
                                    compito=compito, difficolta=piano["difficolta"], voto_continuo=True,
                                )
                            except Exception as _ex:
                                _q_c, _m_c, _kv_c, _v_c = None, str(_ex), None, None
                            if _v_c is not None:
                                voto_qual = _v_c
                                giudizio_camp = "giudicato"
                                peso_qual = Q.get("peso_giudice", 0.8) if ctrl_banale else 1.0
                                if _kv_c:
                                    fonte_q = "verifica+" + _kv_c
                                if _v_c < 0.5:
                                    print(t("regista.run_sample_judge_warn", score=_v_c, arm=_kv_c or "?",
                                            reason=(_m_c or "")[:160]), file=sys.stderr, flush=True)
                                    if V.get("cascata_su_campione", False):
                                        qual = "ko"
                                        motivo_q = _m_c or motivo_q
                            else:
                                giudizio_camp = "non giudicato"
                    else:
                        norm_q = X.normalizza_output_verifica(motivo_q)
                        if (norm_q and norm_pre and norm_q == norm_pre
                                and norm_q in ko_verifica_precedenti and ko_verifica_precedenti[norm_q] != c["chiave"]):
                            qual = "controllo-sospetto"
                        else:
                            qual = "ko"
                            peso_qual = 1.0
                            ctrl_banale = False
                            if norm_q:
                                ko_verifica_precedenti.setdefault(norm_q, c["chiave"])
                elif criteri is not None:
                    voto_cont = bool(V.get("voto_continuo", True))
                    qual, motivo_q, chiave_v, voto_qual = X.verifica_criteri(
                        R, cfg, criteri, testo, _file_modificati(cwd, inizio_delega), cwd, c["famiglia"], stato,
                        log_path, a.categoria, compito=compito, difficolta=piano["difficolta"], voto_continuo=voto_cont)
                    fonte_q = "criteri" + ((" " + chiave_v) if chiave_v else "")
                    if voto_qual is not None:
                        peso_qual = Q.get("peso_giudice", 0.8)
                    if qual is None:
                        print(t("regista.run_verifier_unavail", reason=motivo_q), file=sys.stderr)
                stato = aggiorna_quote(cfg, soli=[nome])
            rub = piano["rubrica"]
            secondo_snap = None
            if len(piano["ordine"]) > 1:
                sec = piano["ordine"][1]
                secondo_snap = {
                    "braccio": sec["chiave"],
                    "fornitore": sec["fornitore"],
                    "E": round(sec["E"], 2),
                    "q": None if sec["q"] is None else round(sec["q"], 3),
                    "ammesso": bool(sec["ammesso"]),
                }
            spieg_snap = {
                "modo": piano["modo"],
                "q_min": piano["q_min"],
                "C1": round(c["C1"], 2),
                "c_tok": round(c["c_tok"], 2),
                "c_tempo": round(c["c_tempo"], 2),
                "c_ver": c["c_ver"],
                "rifacimento": round(c["rifacimento"], 2),
                "T_k": round(c["T"], 2),
                "minuti": round(c["minuti"], 2),
                "lambda_dettaglio": piano["lambda"].get(nome),
                "secondo": secondo_snap,
                "esclusi": _riassumi_esclusi(piano["esclusi"]),
            }
            voce_reg = {"id": ident, "fornitore": nome, "livello": etichetta, "esito": esito,
                        "tipo": a.categoria or "predefinita", "categoria": a.categoria,
                        "categoria_dichiarata": cat_dichiarata, "macro": piano["macro"],
                        "difficolta": piano["difficolta"], "fonte_difficolta": piano["fonte_difficolta"],
                        "rubrica": rub, "ruolo": piano["ruolo"], "braccio": c["chiave"], "modello": c["modello"],
                        "effort": c["effort_nome"], "durata_s": durata, "dettaglio": dett[:200],
                        "compito": compito[:140], "uso": uso, "esito_qualita": qual, "qualita_fonte": fonte_q,
                        "motivo_qualita": (motivo_q or "")[:200], "voto_qualita": voto_qual,
                        "peso_qualita": peso_qual, "controllo_banale": ctrl_banale,
                        "giudizio_campione": giudizio_camp, "controllo": piano["controllo"],
                        "quota_prima": quota_prima,
                        "quota_dopo": _quota_istantanea(stato, nome) if esito == "ok" else None,
                        "esplorazione": bool(c.get("_esplorazione")), "cascata": salti, "tentativo": tentativo,
                        "forzato": piano["forzato"], "q_stimata": None if c["q"] is None else round(c["q"], 3),
                        "costo_atteso": round(c["E"], 1), "lambda": c["lam"], "spiegazione": spieg_snap}
            if pulita:
                voce_reg["pulita"] = True
            registra(cfg, voce_reg)
            if f.get("quota", {}).get("metodo") == "budget":
                stato = aggiorna_quote(cfg, soli=[nome])
            passaggi.append("%s/%s: %s in %ss%s%s" % (nome, etichetta, esito, durata,
                                                      (" (" + dett[:80] + ")") if dett else "",
                                                      t("regista.run_step_check", qual=qual) if qual else ""))
            if esito == "rete":
                if tentativi_rete < len(attese_rete):
                    attesa = attese_rete[tentativi_rete]
                    tentativi_rete += 1
                    print(t("regista.run_net_wait", prov=nome, label=etichetta, sec=attesa,
                            attempt=tentativi_rete, total=len(attese_rete)), file=sys.stderr, flush=True)
                    time.sleep(attesa)
                    continue
                if parziale.strip():
                    scrivi_risultato(parziale)
                print(t("regista.run_esito_net", prov=nome, label=etichetta, id=ident, n=len(attese_rete)))
                print(t("regista.run_steps", steps=" | ".join(passaggi)))
                return 3
            break

        if non_disp_retry is not None:
            passaggi.append(t("regista.run_skipped", label=nome + "/" + etichetta, reason=non_disp_retry))
            if piano["forzato"] or a.fornitore:
                print(t("regista.run_forced_unavail", prov=nome, label=etichetta, reason=non_disp_retry))
                if parziale.strip():
                    scrivi_risultato(parziale)
                print(t("regista.run_steps", steps=" | ".join(passaggi)))
                return 1
            print(t("regista.run_rerouted_quota", prov=nome, label=etichetta, reason=non_disp_retry),
                  file=sys.stderr, flush=True)
            corrente = reinstrada_senza(nome)
            continue

        if esito == "ok":
            pulisci_login(cfg, nome)
            if qual == "controllo-sospetto":
                out = scrivi_risultato(testo)
                print(t(
                    "regista.run_esito_check_suspect",
                    prov=nome,
                    label=etichetta,
                    id=ident,
                    out=out,
                    reason=(motivo_q or t("worker.cascade_check_failed"))[:160],
                ))
                print(t("regista.run_steps", steps=" | ".join(passaggi)))
                return 5
            if qual != "ko":
                out = scrivi_risultato(testo)
                if usa_cache and chiave_c:
                    X.cache_salva(
                        R, cfg, chiave_c,
                        id_origine=ident, braccio=c["chiave"], fornitore=nome, livello=etichetta,
                        modello=c["modello"], effort=c["effort_nome"], categoria=a.categoria,
                        esito_qualita=qual, qualita_fonte=fonte_q, risposta=testo,
                    )
                q_txt = t("regista.run_qual_done", qual=qual, src=fonte_q) if qual else t("regista.run_qual_pending", id=ident)
                print(t("regista.run_esito_ok", prov=nome, label=etichetta, id=ident, out=out, extra=q_txt + extra_taglio))
                if len(passaggi) > 1:
                    print(t("regista.run_steps", steps=" | ".join(passaggi)))
                print(incapsula_dati(riassunto(testo, a.righe), t("worker.summary_label")))
                return 0
            ultimo_arm_ko = c
            prossimo = None
            if piano["cascata_ok"] and salti < salti_max:
                prossimo = X.prossimo_salto(cfg, piano, c, provati, ultimo_salto=(salti + 1 >= salti_max))
            if prossimo is not None:
                salti += 1
                fm = _file_modificati(cwd, inizio_delega)
                parti_casc = [t(
                    "worker.cascade_check_outcome",
                    _lang=lang_op,
                    reason=motivo_q or t("worker.cascade_check_failed", _lang=lang_op),
                )]
                if fm:
                    parti_casc.append(t("worker.cascade_files_hdr", _lang=lang_op, files="\n".join("- " + x for x in fm)))
                if testo.strip():
                    parti_casc.append(t("worker.cascade_prev_tail", _lang=lang_op, tail=testo[-(lim // 2):]))
                nota_cascata = t(
                    "worker.cascade_header",
                    _lang=lang_op,
                    arm=c["chiave"],
                    data=incapsula_dati("\n\n".join(parti_casc), lang=lang_op),
                )
                print(t(
                    "regista.run_cascade_log",
                    n=salti,
                    max=salti_max,
                    arm=c["chiave"],
                    reason=(motivo_q or "")[:80],
                    prov=prossimo["fornitore"],
                    label=prossimo["etichetta"],
                ), file=sys.stderr, flush=True)
                prossimo["_esplorazione"] = False
                corrente = prossimo
                continue
            out = scrivi_risultato(testo)
            if salti:
                perche_stop = t("regista.run_cascade_stopped", n=salti, max=salti_max)
            elif not piano["cascata_ok"]:
                perche_stop = (
                    t("regista.run_no_cascade_hard") if piano["difficolta"] == "difficile" else
                    t("regista.run_no_cascade_role", role=piano["ruolo"]) if piano["ruolo"] != "normale" else
                    t("regista.run_no_cascade_forced") if piano["forzato"] else t("regista.run_no_cascade_unchecked")
                )
            else:
                perche_stop = t("regista.run_no_better_arm")
            print(t(
                "regista.run_esito_check_failed",
                prov=nome,
                label=etichetta,
                id=ident,
                out=out,
                reason=(motivo_q or t("worker.cascade_check_failed"))[:160],
                stop=perche_stop,
            ))
            print(t("regista.run_steps", steps=" | ".join(passaggi)))
            return 4
        if esito == "quota":
            segna_esaurito(cfg, nome, t("regista.run_quota_during_task"), dett)
        elif esito == "login":
            segna_login(cfg, nome, dett.strip() or t("regista.run_auth_failed"))
        elif esito == "config":
            print(t("regista.run_config_hint", prov=nome, label=etichetta, arm=c["chiave"], detail=dett[:160]),
                  file=sys.stderr, flush=True)
        if esito in ("fermo", "quota", "timeout"):
            interrotto = True
            if testo.strip():
                parziale = (parziale + "\n" + testo).strip()
        corrente = prossimo_tecnico()
        if corrente is not None:
            stato = aggiorna_quote(cfg, soli=[corrente["fornitore"]])
    if parziale.strip():
        out = scrivi_risultato(parziale)
        print(t("regista.run_esito_none_partial", out=out))
    else:
        print(t("regista.run_esito_none"))
    print(t("regista.run_steps", steps=" | ".join(passaggi)))
    return 1


# ---------------------------------------------------------------- altri comandi
def descrivi_fornitori(cfg, stato):
    righe = []
    for nome in cfg["fornitori"]:
        ok, perche = disponibile(cfg, nome, stato)
        v = stato.get(nome, {})
        f = cfg["fornitori"][nome]
        q_cfg = f.get("quota") or {}
        q = ""
        if q_cfg.get("metodo") == "budget" and _e_num(v.get("budget_mensile")):
            bm = float(v["budget_mensile"])
            rim_val = v.get("rimanente_budget")
            if not _e_num(rim_val):
                rim_val = max(0.0, bm - float(v.get("spesa") or 0.0))
            valuta = v.get("valuta") or q_cfg.get("valuta") or "USD"
            rim_pct = float(v["rimanente"]) if _e_num(v.get("rimanente")) else 0.0
            rip_dt = da_iso(v.get("ripristino"))
            rip_str = rip_dt.astimezone().strftime("%m-%d") if rip_dt else ""
            pct_str = "%g" % round(rim_pct, 1)
            q = t(
                "regista.quota_budget_fmt",
                rem=float(rim_val),
                tot=bm,
                cur=valuta,
                pct=pct_str,
                resets=t("regista.quota_resets", date=rip_str) if rip_str else "",
            )
            if v.get("avviso"):
                q += " [%s]" % v["avviso"]
        elif q_cfg.get("metodo") == "locale":
            q = t("regista.quota_local")
        elif v.get("finestre"):
            q = " | ".join(fmt_quota_finestra(w, x) for w, x in v["finestre"].items())
        elif v.get("rimanente") is not None:
            rip = (v.get("ripristino") or "")[5:16].replace("T", " ")
            q = "%s%%%s" % (v["rimanente"], t("regista.quota_single_reset", date=rip) if rip else "")
        if not q:
            q = t("regista.quota_unknown")
        righe.append({"fornitore": nome, "disponibile": ok, "motivo": perche, "quote": q,
                      "in_catena": nome in cfg["catena"]})
    return righe


def cmd_quote(a):
    cfg = carica_config()
    if getattr(a, "aggiorna_claude", False):
        for nome, esito in ping_quote_claude(cfg).items():
            print(t("regista.quota_ping_line", name=nome, outcome=esito))
    stato = aggiorna_quote(cfg, forza=a.forza)
    if a.json:
        print(json.dumps({"stato": stato, "fornitori": descrivi_fornitori(cfg, stato)}, ensure_ascii=False, indent=1))
        return 0
    for r in descrivi_fornitori(cfg, stato):
        print("%-18s %-4s %s %s" % (r["fornitore"], "OK" if r["disponibile"] else "NO",
                                    r["quote"] or "", "" if r["disponibile"] else "- " + r["motivo"]))
    return 0


def _fmt_tok_soglia(n):
    if isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 1000:
        return ("%dK" % int(n // 1000)) if n % 1000 == 0 else ("%gK" % round(n / 1000.0, 1))
    return str(n)


def cmd_stato(a):
    cfg = carica_config()
    print(t(
        "regista.status_director",
        model=cfg["regista"]["modello"],
        eff=cfg["regista"]["effort_predefinito"],
        high=cfg["regista"]["effort_alto"],
        chain=" -> ".join(cfg["catena"]),
    ))
    sog = cfg.get("soglia") or {}
    print(t(
        "regista.status_threshold",
        steps=sog.get("passi_min", "?"),
        tok=_fmt_tok_soglia(sog.get("token_lettura_min", "?")),
        files=sog.get("file_da_modificare_min", "?"),
        parts=sog.get("parti_indipendenti_min", "?"),
        batch=sog.get("elementi_in_serie_min", "?"),
    ))
    dom = cfg.get("domande") or {}
    modo_dom = t("regista.status_q_always") if dom.get("sempre", True) else t("regista.status_q_on_demand")
    cons_dom = t("regista.status_q_rec") if dom.get("con_risposta_consigliata", True) else ""
    parole_dom = ", ".join(dom.get("parole_per_saltarle") or [])
    semplice_dom = dom.get("semplice") or ""
    print(t("regista.status_questions", mode=modo_dom, rec=cons_dom, skip=parole_dom, simple=semplice_dom))
    stato = aggiorna_quote(cfg, forza=False)
    for r in descrivi_fornitori(cfg, stato):
        print("%-18s %-4s %s %s" % (r["fornitore"], "OK" if r["disponibile"] else "NO",
                                    r["quote"] or "", "" if r["disponibile"] else "- " + r["motivo"]))
    _avvisa_quota_claude(cfg, stato)
    X = _x()
    if X.instradamento_attivo(cfg):
        g = X.stato_apprendimento(sys.modules[__name__], cfg)
        print(t(
            "regista.status_routing_active",
            ok=g["con_esito"],
            tot=g["totale"],
            pct=g["percento"],
            state=t("regista.status_p7_on") if g["attivo"] else t("regista.status_p7_off"),
            thresh=(cfg["instradamento"].get("apprendimento") or {}).get("soglia_esiti_percento", 80),
            win=(cfg["instradamento"].get("apprendimento") or {}).get("finestra_deleghe", 30),
        ))
        inv = X.carica_inventario(sys.modules[__name__], cfg)
        ko = sum(1 for v in (inv.get("voci") or {}).values() if v.get("esito") == "ko")
        print(t(
            "regista.status_inventory",
            updated=(inv.get("aggiornato") or t("common.never"))[:16].replace("T", " "),
            entries=len(inv.get("voci") or {}),
            ko=ko,
        ))
        pref_cfg = (cfg["instradamento"].get("preferenze") or {})
        if pref_cfg.get("attivo", True):
            pref_path = os.path.join(cartella_dati(cfg), pref_cfg.get("file") or "preferenze.jsonl")
            if not os.path.exists(pref_path):
                print(t("regista.status_pairwise_never"))
            else:
                age_days = (time.time() - os.path.getmtime(pref_path)) / 86400.0
                if age_days >= 7.0:
                    print(t("regista.status_pairwise_reminder", days=int(age_days)))
    else:
        print(t("regista.status_routing_classic"))
    reg = os.path.join(cartella_dati(cfg), "registro.jsonl")
    if os.path.exists(reg):
        ult = collections.deque(maxlen=5)
        with open(reg, encoding="utf-8") as fh:
            for r in fh:
                try:
                    v = json.loads(r)
                except ValueError:
                    continue
                if isinstance(v, dict) and not v.get("evento"):
                    ult.append(v)
        print(t("regista.status_recent"))
        for v in ult:
            print("  %s %s/%s %s %ss - %s" % (str(v.get("quando", "?"))[5:16], v.get("fornitore", "?"),
                                           v.get("livello", "?"), v.get("esito", "?"), v.get("durata_s", "?"),
                                           str(v.get("compito", ""))[:60].replace("\n", " ")))
    return 0


def cmd_verifica(a):
    cfg = carica_config()
    if a.fornitore and a.fornitore not in cfg["fornitori"]:
        print(t("common.unknown_provider", name=a.fornitore, valid=", ".join(cfg["fornitori"])), file=sys.stderr)
        return 2
    nomi = [a.fornitore] if a.fornitore else list(cfg["fornitori"])
    stato = aggiorna_quote(cfg, forza=True, soli=nomi)
    for nome in nomi:
        ok, perche = disponibile(cfg, nome, stato)
        if not ok and "login" not in perche:
            print(t("regista.probe_skipped", name=nome, reason=perche))
            continue
        log_path = os.path.join(cartella_dati(cfg), "risultati", "verifica.log")
        t0 = time.time()
        f = cfg["fornitori"][nome]
        if f.get("tipo") == "openai":
            import openai_compat  # noqa: E402
            esito, _, dett = openai_compat.sonda_modelli(f)
            testo = dett
        else:
            esito, testo, dett, _ = esegui_su(cfg, nome, "basso", "Reply only with the word READY.", espandi("~"), log_path)
        if esito == "ok":
            pulisci_login(cfg, nome)
        elif esito == "login":
            segna_login(cfg, nome, dett)
        elif esito == "quota":
            segna_esaurito(cfg, nome, t("regista.probe_quota_reason"), dett)
        print("%-18s %s in %.0fs %s" % (nome, esito, time.time() - t0, (testo.strip()[:60] if esito == "ok" else dett[:120])))
    return 0


def cmd_sincronizza(a=None):
    cfg = carica_config()
    fatti = []
    for f in cfg["fornitori"].values():
        for nome, s in (f.get("subagenti") or {}).items():
            path = espandi(s["file"])
            if not os.path.exists(path):
                continue
            m = f["modelli"][s["livello"]]
            modello, effort = (m["modello"], m.get("effort", "")) if isinstance(m, dict) else (m, "")
            with open(path, encoding="utf-8") as fh:
                t_txt = fh.read()
            t2 = re.sub(r"^model:.*$", "model: " + modello, t_txt, count=1, flags=re.M)
            t2 = re.sub(r"^effort:.*$", "effort: " + effort, t2, count=1, flags=re.M) if effort else t2
            if t2 != t_txt:
                scrivi_testo_atomico(path, t2)
                fatti.append("%s -> %s/%s" % (nome, modello, effort))
    print(t("regista.sync_result", items=", ".join(fatti) if fatti else t("regista.sync_none")))
    return 0


def _e_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _controlla_regex(val, etichetta, errori):
    if not isinstance(val, str):
        errori.append(t("valida.regex_string", path=etichetta))
        return
    try:
        re.compile(val)
    except re.error as e:
        errori.append(t("valida.regex_invalid", path=etichetta, err=e))


def valida(cfg, demo=False):
    if not isinstance(cfg, dict):
        return [t("valida.root_object")]
    errori = []
    for k, tipo in (("regista", dict), ("catena", list), ("fornitori", dict), ("esecuzione", dict), ("livelli", list)):
        if k not in cfg:
            errori.append(t("valida.missing_section", key=k))
        elif not isinstance(cfg[k], tipo):
            errori.append(t("valida.invalid_section_type", key=k, expected=tipo.__name__))
    if errori:
        return errori
    for lk in ("lingua", "lingua_operai"):
        if lk in cfg and cfg[lk] is not None and cfg[lk] not in ("en", "it"):
            errori.append(t("valida.invalid_lang", key=lk))
    if not cfg["livelli"] or not all(isinstance(lv, str) and lv for lv in cfg["livelli"]):
        errori.append(t("valida.livelli_nonempty"))
    for n in cfg["catena"]:
        if not isinstance(n, str) or n not in cfg["fornitori"]:
            errori.append(t("valida.catena_missing_provider", name=n))
    if "catene" in cfg:
        if not isinstance(cfg["catene"], dict):
            errori.append(t("valida.must_be_object", path="catene"))
        else:
            for tipo, cat in cfg["catene"].items():
                if isinstance(cat, list):
                    for n in cat:
                        if not isinstance(n, str) or n not in cfg["fornitori"]:
                            errori.append(t("valida.catene_missing_provider", tipo=tipo, name=n))
    vietati = [str(v).lower() for v in (cfg["regista"].get("modelli_vietati") or [])]
    if any(v in str(cfg["regista"].get("modello", "")).lower() for v in vietati):
        errori.append(t("valida.director_forbidden_model"))

    # esecuzione
    esec = cfg["esecuzione"]
    for campo in ("inattivita_minuti", "riprova_quota_senza_orario_minuti", "max_caratteri_lavoro_parziale"):
        if campo in esec and (not _e_num(esec[campo]) or esec[campo] <= 0):
            errori.append(t("valida.must_be_number_gt0", path="esecuzione.%s" % campo))
    for campo in ("timeout_totale_minuti", "max_paralleli_per_fornitore", "cache_quote_secondi", "attesa_slot_secondi"):
        if campo in esec and (not _e_num(esec[campo]) or esec[campo] < 0):
            errori.append(t("valida.must_be_number_ge0", path="esecuzione.%s" % campo))
    if "inattivita_per_categoria" in esec:
        ipc = esec["inattivita_per_categoria"]
        if not isinstance(ipc, dict):
            errori.append(t("valida.must_be_object", path="esecuzione.inattivita_per_categoria"))
        else:
            for k, v in ipc.items():
                if not _e_num(v) or v <= 0:
                    errori.append(t("valida.must_be_number_gt0", path="esecuzione.inattivita_per_categoria.%s" % k))
    if "attese_rete_secondi" in esec:
        ar = esec["attese_rete_secondi"]
        if not isinstance(ar, list) or not all(_e_num(x) and x >= 0 for x in ar):
            errori.append(t("valida.must_be_list_ge0", path="esecuzione.attese_rete_secondi"))
    if esec.get("pattern_rete") is not None and esec.get("pattern_rete") != "":
        _controlla_regex(esec["pattern_rete"], "esecuzione.pattern_rete", errori)
    if "cartella_dati" in esec and (not isinstance(esec["cartella_dati"], str) or not esec["cartella_dati"].strip()):
        errori.append(t("valida.must_be_nonempty_string", path="esecuzione.cartella_dati"))

    # soglia (opzionale)
    if "soglia" in cfg:
        sog = cfg["soglia"]
        if not isinstance(sog, dict):
            errori.append(t("valida.must_be_object", path="soglia"))
        else:
            for campo in ("passi_min", "token_lettura_min", "file_da_modificare_min",
                          "parti_indipendenti_min", "elementi_in_serie_min"):
                if campo in sog and (not _e_num(sog[campo]) or sog[campo] < 0):
                    errori.append(t("valida.must_be_number_ge0", path="soglia.%s" % campo))

    # fornitori
    agents_dir = os.path.realpath(espandi("~/.claude/agents"))
    for n, f in cfg["fornitori"].items():
        try:
            nome_sicuro(n, "fornitore")
        except ValueError as e:
            errori.append(str(e))
        if not isinstance(f, dict):
            errori.append(t("valida.provider_invalid", name=n))
            continue
        tipo_f = f.get("tipo", "cli")
        if tipo_f not in ("cli", "openai"):
            errori.append(t("valida.provider_tipo", name=n, val=tipo_f))
        if "strumenti" in f and not isinstance(f["strumenti"], bool):
            errori.append(t("valida.must_be_bool", path="%s.strumenti" % n))
        if tipo_f == "openai":
            url_f = f.get("url")
            if not isinstance(url_f, str) or not (url_f.startswith("http://") or url_f.startswith("https://")):
                errori.append(t("valida.openai_url", name=n))
            if f.get("chiave_env") is not None:
                cenv = f["chiave_env"]
                if not isinstance(cenv, str) or not _RE_ENV_VAR.match(cenv):
                    errori.append(t("valida.openai_key_env", name=n))
            if "timeout_secondi" in f and (not _e_num(f["timeout_secondi"]) or f["timeout_secondi"] <= 0):
                errori.append(t("valida.must_be_number_gt0", path="%s.timeout_secondi" % n))
            parser_f = f.get("parser", "openai")
            if parser_f != "openai":
                errori.append(t("valida.openai_parser", name=n))
        else:
            cmd = f.get("comando")
            if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd) or "{prompt}" not in cmd:
                errori.append(t("valida.cli_command", name=n))
            parser_f = f.get("parser", "testo")
            if parser_f not in _PARSER_CLI_VALIDI:
                errori.append(t("valida.cli_parser", name=n, parser=parser_f, allowed=", ".join(_PARSER_CLI_VALIDI)))
            elif parser_f == "jsonl":
                jcfg = f.get("jsonl")
                if not isinstance(jcfg, dict):
                    errori.append(t("valida.jsonl_required", name=n))
                else:
                    testo_p = jcfg.get("testo")
                    if not isinstance(testo_p, list) or not testo_p or not all(isinstance(x, str) and x for x in testo_p):
                        errori.append(t("valida.jsonl_testo", name=n))
                    if "json_unico" in jcfg and not isinstance(jcfg["json_unico"], bool):
                        errori.append(t("valida.must_be_bool", path="%s.jsonl.json_unico" % n))
                    if jcfg.get("filtro_tipo") is not None:
                        ft = jcfg["filtro_tipo"]
                        if (not isinstance(ft, dict) or not isinstance(ft.get("campo"), str) or not ft["campo"]
                                or not isinstance(ft.get("valori"), list) or not ft["valori"]):
                            errori.append(t("valida.jsonl_filtro", name=n))
                    for campo_p in ("uso_input", "uso_output", "errore"):
                        if jcfg.get(campo_p) is not None and (not isinstance(jcfg[campo_p], str) or not jcfg[campo_p]):
                            errori.append(t("valida.must_be_nonempty_string", path="%s.jsonl.%s" % (n, campo_p)))
        modelli_f = f.get("modelli")
        if not isinstance(modelli_f, dict):
            errori.append(t("valida.provider_missing_models", name=n))
        else:
            for lv in cfg["livelli"]:
                if lv not in modelli_f:
                    errori.append(t("valida.provider_missing_level", name=n, level=lv))
        if "quota" in f and f["quota"] is not None:
            qf = f["quota"]
            if not isinstance(qf, dict):
                errori.append(t("valida.must_be_object", path="%s.quota" % n))
            else:
                met = qf.get("metodo")
                if met not in _QUOTA_METODI_VALIDI:
                    errori.append(t("valida.quota_method", name=n, method=met, allowed=", ".join(_QUOTA_METODI_VALIDI)))
                elif met == "agy-usage":
                    if not isinstance(qf.get("gruppo"), str) or not qf["gruppo"].strip():
                        errori.append(t("valida.quota_group", name=n))
                elif met == "budget":
                    bm = qf.get("budget_mensile")
                    if not _e_num(bm) or bm <= 0:
                        errori.append(t("valida.quota_budget", name=n))
                    if "valuta" in qf and (not isinstance(qf["valuta"], str) or not qf["valuta"].strip()):
                        errori.append(t("valida.quota_currency", name=n))
                    if "prezzi_per_mtok" in qf and qf["prezzi_per_mtok"] is not None:
                        pm = qf["prezzi_per_mtok"]
                        if not isinstance(pm, dict):
                            errori.append(t("valida.quota_prices_obj", name=n))
                        else:
                            for m_nome, rate in pm.items():
                                if not isinstance(rate, dict) or not _e_num(rate.get("input")) or rate["input"] < 0 \
                                        or not _e_num(rate.get("output")) or rate["output"] < 0:
                                    errori.append(t("valida.quota_prices_entry", name=n, model=m_nome))
        for campo_rx in ("pattern_quota", "pattern_login"):
            if f.get(campo_rx) is not None:
                _controlla_regex(f[campo_rx], "%s.%s" % (n, campo_rx), errori)
        if "subagenti" in f and f["subagenti"] is not None:
            subs = f["subagenti"]
            if not isinstance(subs, dict):
                errori.append(t("valida.must_be_object", path="%s.subagenti" % n))
            else:
                for sn, s in subs.items():
                    if not isinstance(s, dict):
                        errori.append(t("valida.must_be_object", path="%s.subagenti.%s" % (n, sn)))
                        continue
                    sf = s.get("file")
                    if not isinstance(sf, str) or not sf.strip():
                        errori.append(t("valida.subagent_missing_file", name=n, sub=sn))
                    else:
                        p_sub = os.path.realpath(espandi(sf))
                        try:
                            dentro = (os.path.commonpath([agents_dir, p_sub]) == agents_dir and p_sub != agents_dir)
                        except ValueError:
                            dentro = False
                        if not dentro:
                            errori.append(t("valida.subagent_outside", name=n, sub=sn))
                    if isinstance(modelli_f, dict) and s.get("livello") not in modelli_f:
                        errori.append(t("valida.subagent_level", name=n, sub=sn, level=s.get("livello")))

    # profili (opzionale)
    if "profili" in cfg:
        prof = cfg["profili"]
        if not isinstance(prof, dict):
            errori.append(t("valida.must_be_object", path="profili"))
        else:
            if "categorie" in prof and not isinstance(prof["categorie"], dict):
                errori.append(t("valida.must_be_object", path="profili.categorie"))
            if "soglie" in prof:
                soglie = prof["soglie"]
                if not isinstance(soglie, dict):
                    errori.append(t("valida.must_be_object", path="profili.soglie"))
                else:
                    for k, v in soglie.items():
                        if not _e_num(v) or not (1 <= v <= 5):
                            errori.append(t("valida.must_be_number_range", path="profili.soglie.%s" % k, lo=1, hi=5))
            if "penalita_quota" in prof:
                pen = prof["penalita_quota"]
                if not isinstance(pen, list):
                    errori.append(t("valida.must_be_list", path="profili.penalita_quota"))
                else:
                    for i, item in enumerate(pen):
                        if not isinstance(item, dict):
                            errori.append(t("valida.must_be_object", path="profili.penalita_quota[%d]" % i))
                            continue
                        if not _e_num(item.get("sotto")) or not (0 <= item["sotto"] <= 100):
                            errori.append(t("valida.must_be_number_range", path="profili.penalita_quota[%d].sotto" % i, lo=0, hi=100))
                        if not _e_num(item.get("aggiungi")) or item["aggiungi"] < 0:
                            errori.append(t("valida.must_be_number_ge0", path="profili.penalita_quota[%d].aggiungi" % i))
            if "riserva_regista" in prof and prof["riserva_regista"] is not None:
                ris = prof["riserva_regista"]
                if not isinstance(ris, dict):
                    errori.append(t("valida.must_be_object", path="profili.riserva_regista"))
                else:
                    if ris.get("fornitore") not in cfg["fornitori"]:
                        errori.append(t("valida.unknown_provider_ref", path="profili.riserva_regista", provider=ris.get("fornitore")))
                    for ck in ("lascia_percento", "se_claude_oltre"):
                        if not _e_num(ris.get(ck)) or not (0 <= ris[ck] <= 100):
                            errori.append(t("valida.must_be_number_range", path="profili.riserva_regista.%s" % ck, lo=0, hi=100))
            if "modelli" in prof:
                pmod = prof["modelli"]
                if not isinstance(pmod, dict):
                    errori.append(t("valida.must_be_object", path="profili.modelli"))
                else:
                    for pid, p in pmod.items():
                        if not isinstance(p, dict):
                            errori.append(t("valida.must_be_object", path="profili.modelli.%s" % pid))
                            continue
                        if p.get("fornitore") not in cfg["fornitori"]:
                            errori.append(t("valida.unknown_provider_ref", path="profili.modelli.%s" % pid, provider=p.get("fornitore")))
                        if not isinstance(p.get("modello"), str) or not p["modello"].strip():
                            errori.append(t("valida.missing_model_field", path="profili.modelli.%s" % pid))
                        if "costo" in p and (not _e_num(p["costo"]) or p["costo"] < 0):
                            errori.append(t("valida.must_be_number_ge0", path="profili.modelli.%s.costo" % pid))
                        if "effort" in p and not isinstance(p["effort"], dict):
                            errori.append(t("valida.must_be_object", path="profili.modelli.%s.effort" % pid))
                        if "punteggi" in p:
                            punt = p["punteggi"]
                            if not isinstance(punt, dict):
                                errori.append(t("valida.must_be_object", path="profili.modelli.%s.punteggi" % pid))
                            else:
                                for cat, val in punt.items():
                                    if not _e_num(val) or not (1 <= val <= 5):
                                        errori.append(t("valida.score_range", path="profili.modelli.%s.punteggi.%s" % (pid, cat)))

    # locale (opzionale)
    if "locale" in cfg:
        loc = cfg["locale"]
        if not isinstance(loc, dict):
            errori.append(t("valida.must_be_object", path="locale"))
        else:
            if "porta" in loc:
                porta = loc["porta"]
                if not isinstance(porta, int) or isinstance(porta, bool) or not (1 <= porta <= 65535):
                    errori.append(t("valida.must_be_int_range", path="locale.porta", lo=1, hi=65535))
            for campo in ("contesto", "paralleli", "spegni_dopo_minuti", "attesa_avvio_secondi", "timeout_richiesta_secondi"):
                if campo in loc and (not _e_num(loc[campo]) or loc[campo] <= 0):
                    errori.append(t("valida.must_be_number_gt0", path="locale.%s" % campo))
            for campo in ("ram_libera_min_percento", "grande_ram_libera_min_percento", "ram_piccolo_percento"):
                if campo in loc and (not _e_num(loc[campo]) or not (0 <= loc[campo] <= 100)):
                    errori.append(t("valida.must_be_number_range", path="locale.%s" % campo, lo=0, hi=100))
            if "processi_bloccanti" in loc:
                pb = loc["processi_bloccanti"]
                if not isinstance(pb, list):
                    errori.append(t("valida.regex_list", path="locale.processi_bloccanti"))
                else:
                    for i, pat in enumerate(pb):
                        _controlla_regex(pat, "locale.processi_bloccanti[%d]" % i, errori)
            if "livelli" in loc:
                llv = loc["livelli"]
                if not isinstance(llv, dict):
                    errori.append(t("valida.must_be_object", path="locale.livelli"))
                else:
                    for ln, lv in llv.items():
                        if not isinstance(lv, dict):
                            errori.append(t("valida.must_be_object", path="locale.livelli.%s" % ln))
                            continue
                        if "temperatura" in lv and (not _e_num(lv["temperatura"]) or lv["temperatura"] < 0):
                            errori.append(t("valida.must_be_number_ge0", path="locale.livelli.%s.temperatura" % ln))
                        if "max_token" in lv and (not _e_num(lv["max_token"]) or lv["max_token"] <= 0):
                            errori.append(t("valida.must_be_number_gt0", path="locale.livelli.%s.max_token" % ln))
                        if "budget_ragionamento" in lv and not _e_num(lv["budget_ragionamento"]):
                            errori.append(t("valida.must_be_number", path="locale.livelli.%s.budget_ragionamento" % ln))

    # misura (opzionale)
    if "misura" in cfg:
        mis = cfg["misura"]
        if not isinstance(mis, dict):
            errori.append(t("valida.must_be_object", path="misura"))
        else:
            if "costo_avvio_operaio_claude" in mis and (not _e_num(mis["costo_avvio_operaio_claude"]) or mis["costo_avvio_operaio_claude"] < 0):
                errori.append(t("valida.must_be_number_ge0", path="misura.costo_avvio_operaio_claude"))
            if "soglia_rifatti_percento" in mis and (not _e_num(mis["soglia_rifatti_percento"]) or not (0 <= mis["soglia_rifatti_percento"] <= 100)):
                errori.append(t("valida.must_be_number_range", path="misura.soglia_rifatti_percento", lo=0, hi=100))
            for bkey in ("confronto_attivo", "escludi_forzati"):
                if bkey in mis and not isinstance(mis[bkey], bool):
                    errori.append(t("valida.must_be_bool", path="misura.%s" % bkey))
            if "baseline_forte" in mis:
                bf = mis["baseline_forte"]
                if not isinstance(bf, str) or ":" not in bf or not all(p.strip() for p in bf.split(":", 1)):
                    errori.append(t("valida.baseline_arm_format", path="misura.baseline_forte"))
            if "apgr_fascia_costo" in mis:
                fc = mis["apgr_fascia_costo"]
                if not (isinstance(fc, list) and len(fc) == 2 and all(_e_num(x) for x in fc) and 0 <= fc[0] < fc[1] <= 1):
                    errori.append(t("valida.apgr_band", path="misura.apgr_fascia_costo"))
            if "campioni_min_confronto" in mis:
                cm = mis["campioni_min_confronto"]
                if not _e_num(cm) or int(cm) != cm or cm < 1:
                    errori.append(t("valida.must_be_number_bounds", path="misura.campioni_min_confronto", lo=" >= 1", hi=""))

    _valida_instradamento(cfg, errori, demo=demo)
    return errori


def _valida_instradamento(cfg, errori, demo=False):
    """Controlla config.instradamento (tutti i parametri iniziali del nuovo instradamento)."""
    if "instradamento" not in cfg:
        return
    I = cfg["instradamento"]
    P = "instradamento"
    if not isinstance(I, dict):
        errori.append(t("valida.must_be_object", path=P))
        return
    if not isinstance(I.get("attivo"), bool):
        errori.append(t("valida.must_be_bool", path="%s.attivo" % P))
    prof = (cfg.get("profili") or {}).get("modelli") or {}
    cats = (cfg.get("profili") or {}).get("categorie") or {}

    def sez(nome):
        v = I.get(nome)
        if not isinstance(v, dict):
            errori.append(t("valida.missing_or_not_object", path="%s.%s" % (P, nome)))
            return {}
        return v

    def num(sezione, nome, val, mn=None, mx=None, intero=False):
        if not _e_num(val) or (intero and int(val) != val) or (mn is not None and val < mn) or (mx is not None and val > mx):
            path_s = ("%s.%s.%s" % (P, sezione, nome)) if sezione else ("%s.%s" % (P, nome))
            errori.append(t(
                "valida.must_be_number_bounds",
                path=path_s,
                lo=(" >= %s" % mn) if mn is not None else "",
                hi=(" <= %s" % mx) if mx is not None else "",
            ))

    br = sez("bracci")
    for pid, effs in br.items():
        if pid not in prof:
            errori.append(t("valida.profile_missing", path="%s.bracci.%s" % (P, pid)))
        if not isinstance(effs, list) or not effs or not all(isinstance(x, str) and x for x in effs):
            errori.append(t("valida.efforts_list", path="%s.bracci.%s" % (P, pid)))
    cap = sez("capacita")
    for pid, c in cap.items():
        if pid == "nota":
            continue
        if pid not in prof:
            errori.append(t("valida.profile_missing", path="%s.capacita.%s" % (P, pid)))
            continue
        if not isinstance(c, dict):
            errori.append(t("valida.must_be_object", path="%s.capacita.%s" % (P, pid)))
            continue
        for k in ("strumenti", "visione", "effort_cambia_modello"):
            if k in c and not isinstance(c[k], bool):
                errori.append(t("valida.must_be_bool", path="%s.capacita.%s.%s" % (P, pid, k)))
        for k in ("contesto_k", "velocita"):
            if k in c:
                num("capacita.%s" % pid, k, c[k], mn=0.001)
        if "q" in c:
            if not isinstance(c["q"], dict):
                errori.append(t("valida.must_be_object", path="%s.capacita.%s.q" % (P, pid)))
            else:
                for ck, qv in c["q"].items():
                    num("capacita.%s.q" % pid, ck, qv, mn=0.0, mx=1.0)
        if "q_braccio" in c:
            if not isinstance(c["q_braccio"], dict):
                errori.append(t("valida.must_be_object", path="%s.capacita.%s.q_braccio" % (P, pid)))
            else:
                for eff_k, cat_map in c["q_braccio"].items():
                    if not isinstance(cat_map, dict):
                        errori.append(t("valida.must_be_object", path="%s.capacita.%s.q_braccio.%s" % (P, pid, eff_k)))
                    else:
                        for ck, qv in cat_map.items():
                            num("capacita.%s.q_braccio.%s" % (pid, eff_k), ck, qv, mn=0.0, mx=1.0)
        if "peso" in c:
            num("capacita.%s" % pid, "peso", c["peso"], mn=0)
    mc = sez("macro_categorie")
    for m, lista in mc.items():
        if not isinstance(lista, list) or not all(x in cats for x in lista):
            errori.append(t("valida.existing_categories", path="%s.macro_categorie.%s" % (P, m)))
    rq = sez("requisiti")
    for k in ("categorie_con_strumenti", "categorie_con_visione"):
        if k in rq and (not isinstance(rq[k], list) or not all(x in cats for x in rq[k])):
            errori.append(t("valida.existing_categories", path="%s.requisiti.%s" % (P, k)))
    if rq.get("pattern_strumenti_compito"):
        _controlla_regex(rq["pattern_strumenti_compito"], "%s.requisiti.pattern_strumenti_compito" % P, errori)
    num("requisiti", "contesto_frazione_max", rq.get("contesto_frazione_max"), 0.05, 1)
    rb = sez("rubrica")
    for k in ("file_soglie", "contesto_soglie_k"):
        v = rb.get(k)
        if not (isinstance(v, list) and len(v) == 2 and all(_e_num(x) for x in v) and v[0] <= v[1]):
            errori.append(t("valida.pair_asc", path="%s.rubrica.%s" % (P, k)))
    num("rubrica", "facile_max", rb.get("facile_max"), 0, 10)
    num("rubrica", "media_max", rb.get("media_max"), 0, 10)
    if _e_num(rb.get("facile_max")) and _e_num(rb.get("media_max")) and rb["facile_max"] >= rb["media_max"]:
        errori.append(t("valida.rubric_order", path="%s.rubrica" % P))
    ql = sez("qualita")
    de = ql.get("delta_effort")
    if not isinstance(de, dict) or not all(_e_num(x) for x in de.values()):
        errori.append(t("valida.delta_effort", path="%s.qualita.delta_effort" % P))
    for nome_d in ("soglie",):
        sg = ql.get(nome_d)
        if not isinstance(sg, dict) or not all(_e_num(sg.get(d)) for d in ("facile", "media", "difficile")):
            errori.append(t("valida.soglie_numeric", path="%s.qualita.soglie" % P))
    tp = ql.get("tabella_p0")
    if not (isinstance(tp, list) and tp and all(isinstance(x, list) and len(x) == 2 and _e_num(x[0]) and _e_num(x[1])
                                                 and 0 <= x[1] <= 1 for x in tp)):
        errori.append(t("valida.tabella_p0", path="%s.qualita.tabella_p0" % P))
    num("qualita", "p0_altrimenti", ql.get("p0_altrimenti"), 0, 1)
    num("qualita", "priore_n0", ql.get("priore_n0"), 0.1)
    num("qualita", "decadimento", ql.get("decadimento"), 0.01, 1)
    num("qualita", "accettazione_implicita_ore", ql.get("accettazione_implicita_ore"), 0)
    num("qualita", "accettazione_implicita_peso", ql.get("accettazione_implicita_peso"), 0, 1)
    if "peso_controllo_banale" in ql:
        num("qualita", "peso_controllo_banale", ql["peso_controllo_banale"], 0, 1)
    if "peso_giudice" in ql:
        num("qualita", "peso_giudice", ql["peso_giudice"], 0, 1)
    if "pattern_controllo_banale" in ql and ql["pattern_controllo_banale"]:
        _controlla_regex(ql["pattern_controllo_banale"], "%s.qualita.pattern_controllo_banale" % P, errori)
    if "output_banale_max_caratteri" in ql:
        num("qualita", "output_banale_max_caratteri", ql["output_banale_max_caratteri"], 0, intero=True)
    qm = ql.get("q_min")
    if not isinstance(qm, dict) or not all(_e_num(qm.get(k)) and 0 <= qm[k] <= 1
                                           for k in ("facile", "media", "difficile", "esame", "finale")):
        errori.append(t("valida.q_min", path="%s.qualita.q_min" % P))
    if "effort_base" in ql and not isinstance(ql["effort_base"], dict):
        errori.append(t("valida.must_be_object", path="%s.qualita.effort_base" % P))
    co = sez("costo")
    num("costo", "w_t_per_minuto", co.get("w_t_per_minuto"), 0)
    num("costo", "penalita_tecnica_minuti", co.get("penalita_tecnica_minuti"), 0)
    num("costo", "campioni_min", co.get("campioni_min"), 1, intero=True)
    num("costo", "token_predefiniti_k", co.get("token_predefiniti_k"), 0)
    num("costo", "minuti_fissi", co.get("minuti_fissi"), 0)
    vr = co.get("verifica")
    if not isinstance(vr, dict) or not all(_e_num(vr.get(k)) and vr[k] >= 0 for k in ("script", "criteri", "regista")):
        errori.append(t("valida.costo_verifica", path="%s.costo.verifica" % P))
    for k in ("token_iniziali_k", "moltiplicatore_effort"):
        v = co.get(k)
        if not isinstance(v, dict) or not all(_e_num(x) and x >= 0 for x in v.values()):
            errori.append(t("valida.obj_ge0", path="%s.costo.%s" % (P, k)))
    pt = co.get("p_tech_priore")
    if not (isinstance(pt, list) and len(pt) == 2 and all(_e_num(x) and x > 0 for x in pt)):
        errori.append(t("valida.p_tech_priore", path="%s.costo.p_tech_priore" % P))
    qu = sez("quota")
    bl = qu.get("base_lambda")
    if not isinstance(bl, dict) or not all(_e_num(x) and x >= 0 for x in bl.values()):
        errori.append(t("valida.base_lambda_obj", path="%s.quota.base_lambda" % P))
    else:
        for n in cfg["fornitori"]:
            if n not in bl:
                errori.append(t("valida.base_lambda_missing", path="%s.quota.base_lambda" % P, provider=n))
    num("quota", "sigma_min", qu.get("sigma_min"), 0.001)
    num("quota", "sigma_max", qu.get("sigma_max"), 0.001)
    if _e_num(qu.get("sigma_min")) and _e_num(qu.get("sigma_max")) and qu["sigma_min"] > qu["sigma_max"]:
        errori.append(t("valida.sigma_order", path="%s.quota" % P))
    num("quota", "storia_ore", qu.get("storia_ore"), 1)
    num("quota", "storia_ore_min", qu.get("storia_ore_min"), 0)
    of = qu.get("ore_finestra")
    if not isinstance(of, dict) or not all(_e_num(x) and x > 0 for x in of.values()) or "unica" not in of:
        errori.append(t("valida.ore_finestra", path="%s.quota.ore_finestra" % P))
    qd = qu.get("quota_per_delega_percento")
    if not isinstance(qd, dict) or not all(_e_num(x) and 0 <= x <= 100 for x in qd.values()):
        errori.append(t("valida.obj_0_100", path="%s.quota.quota_per_delega_percento" % P))
    rr = sez("riserva_regista")
    pc = rr.get("percento")
    if not isinstance(pc, dict) or not all(k in cfg["fornitori"] and _e_num(x) and 0 <= x <= 100 for k, x in pc.items()):
        errori.append(t("valida.riserva_percento", path="%s.riserva_regista.percento" % P))
    if not isinstance(rr.get("finestra"), str):
        errori.append(t("valida.riserva_finestra", path="%s.riserva_regista.finestra" % P))
    ex = sez("esplorazione")
    num("esplorazione", "probabilita", ex.get("probabilita"), 0, 1)
    num("esplorazione", "lambda_max", ex.get("lambda_max"), 0)
    num("esplorazione", "n_max", ex.get("n_max"), 0)
    num("esplorazione", "p0_min", ex.get("p0_min"), 0, 1)
    num("esplorazione", "tolleranza_q", ex.get("tolleranza_q"), 0, 1)
    ca = sez("cascata")
    num("cascata", "salti_max", ca.get("salti_max"), 0, 5, intero=True)
    num("cascata", "tolleranza_q", ca.get("tolleranza_q"), 0, 1)
    num("cascata", "salto_q_min", ca.get("salto_q_min"), 0, 1)
    num("cascata", "timeout_verifica_secondi", ca.get("timeout_verifica_secondi"), 1)
    ap = sez("apprendimento")
    num("apprendimento", "finestra_deleghe", ap.get("finestra_deleghe"), 1, intero=True)
    num("apprendimento", "soglia_esiti_percento", ap.get("soglia_esiti_percento"), 0, 100)
    it = sez("interruttore")
    for k in ("errori", "minuti", "pausa_minuti"):
        num("interruttore", k, it.get(k), 1)
    rg = sez("rete_giu")
    for k in ("esiti", "minuti", "fornitori_min"):
        num("rete_giu", k, rg.get(k), 1)
    iv = sez("inventario")
    for k in ("file", "ping_txt"):
        if not isinstance(iv.get(k), str) or not iv.get(k).strip():
            errori.append(t("valida.nonempty_path", path="%s.inventario.%s" % (P, k)))
    if "ping_sh" in iv and iv["ping_sh"] is not None:
        if not isinstance(iv["ping_sh"], str):
            errori.append(t("valida.must_be_string", path="%s.inventario.ping_sh" % P))
        elif iv["ping_sh"].strip() and not demo:
            p_sh = percorso_progetto(iv["ping_sh"])
            try:
                st_sh = os.stat(p_sh)
                if not stat.S_ISREG(st_sh.st_mode):
                    errori.append(t("valida.ping_sh_regular", path="%s.inventario.ping_sh" % P, file=p_sh))
            except OSError:
                errori.append(t("valida.ping_sh_missing", path="%s.inventario.ping_sh" % P, file=p_sh))
    num("inventario", "giorni_validita", iv.get("giorni_validita"), 0)
    num("inventario", "paralleli_ping", iv.get("paralleli_ping"), 1, intero=True)
    _controlla_regex(iv.get("pattern_invalido"), "%s.inventario.pattern_invalido" % P, errori)
    ve = sez("verificatore")
    if not isinstance(ve.get("categorie"), list) or not all(x in cats for x in ve.get("categorie") or []):
        errori.append(t("valida.existing_categories", path="%s.verificatore.categorie" % P))
    od = ve.get("ordine")
    if not (isinstance(od, list) and all(isinstance(x, list) and len(x) == 2 and x[0] in prof and isinstance(x[1], str)
                                         for x in od)):
        errori.append(t("valida.verificatore_ordine", path="%s.verificatore.ordine" % P))
    num("verificatore", "max_caratteri", ve.get("max_caratteri"), 1000)
    if "campione_probabilita" in ve:
        num("verificatore", "campione_probabilita", ve["campione_probabilita"], 0, 1)
    if "soglia_voto_ok" in ve:
        num("verificatore", "soglia_voto_ok", ve["soglia_voto_ok"], 0, 1)
    if "budget_campione_giorno" in ve:
        num("verificatore", "budget_campione_giorno", ve["budget_campione_giorno"], 0, intero=True)
    for k in ("voto_continuo", "cascata_su_campione"):
        if k in ve and not isinstance(ve[k], bool):
            errori.append(t("valida.must_be_bool", path="%s.verificatore.%s" % (P, k)))
    if "righe_instrada" in I:
        num("", "righe_instrada", I["righe_instrada"], 1, intero=True)
    fr = sez("formato_risposta")
    if not all(isinstance(x, str) for x in fr.values()):
        errori.append(t("valida.formato_risposta", path="%s.formato_risposta" % P))
    if "cache" in I:
        ca_c = I["cache"]
        if not isinstance(ca_c, dict):
            errori.append(t("valida.must_be_object", path="%s.cache" % P))
        else:
            if "attiva" in ca_c and not isinstance(ca_c["attiva"], bool):
                errori.append(t("valida.must_be_bool", path="%s.cache.attiva" % P))
            if "ttl_ore" in ca_c:
                num("cache", "ttl_ore", ca_c["ttl_ore"], 0)
            if "max_mb" in ca_c:
                num("cache", "max_mb", ca_c["max_mb"], 0.1)
            if "categorie_ammesse" in ca_c and (
                not isinstance(ca_c["categorie_ammesse"], list)
                or not all(x in cats for x in ca_c["categorie_ammesse"])
            ):
                errori.append(t("valida.existing_categories", path="%s.cache.categorie_ammesse" % P))
            if ca_c.get("pattern_sensibili"):
                _controlla_regex(ca_c["pattern_sensibili"], "%s.cache.pattern_sensibili" % P, errori)
    if "accorpamento" in I:
        ac_c = I["accorpamento"]
        if not isinstance(ac_c, dict):
            errori.append(t("valida.must_be_object", path="%s.accorpamento" % P))
        else:
            for k in ("attivo", "riprova_singoli_su_errore"):
                if k in ac_c and not isinstance(ac_c[k], bool):
                    errori.append(t("valida.must_be_bool", path="%s.accorpamento.%s" % (P, k)))
            if "categorie" in ac_c and (
                not isinstance(ac_c["categorie"], list)
                or not all(x in cats for x in ac_c["categorie"])
            ):
                errori.append(t("valida.existing_categories", path="%s.accorpamento.categorie" % P))
            if "max_elementi" in ac_c:
                num("accorpamento", "max_elementi", ac_c["max_elementi"], 1, intero=True)
            if "max_token_elemento" in ac_c:
                num("accorpamento", "max_token_elemento", ac_c["max_token_elemento"], 1, intero=True)
            if "contesto_frazione_max" in ac_c:
                num("accorpamento", "contesto_frazione_max", ac_c["contesto_frazione_max"], 0.05, 1)


def _lingua(cfg):
    return I18N.lingua(cfg)


def _riassumi_esclusi(esclusi):
    per = {}
    for c in esclusi or []:
        per.setdefault(c.get("motivo") or "excluded", []).append(c.get("chiave") or c.get("pid") or "?")
    return per


def _formatta_lambda_frase(forn, lam_info, lang):
    if not isinstance(lam_info, dict):
        return t("regista.explain_lambda_na", _lang=lang, prov=forn)
    lam_val = lam_info.get("lambda", 0)
    base = lam_info.get("base", 0)
    finestre = lam_info.get("finestre") or {}
    if not finestre:
        if lam_val == 0:
            return t("regista.explain_lambda_local", _lang=lang, prov=forn)
        return t("regista.explain_lambda_neutral", _lang=lang, prov=forn, lam=lam_val, base=base)
    parti = []
    for w, x in finestre.items():
        ris_txt = t("regista.explain_lambda_reserve", _lang=lang, res=x["riserva"]) if x.get("riserva") else ""
        parti.append(t(
            "regista.explain_lambda_win",
            _lang=lang,
            w=w,
            R=x["R"],
            H=x["H"],
            B=x["B"],
            src=x.get("fonte_B", ""),
            sig=x["sigma"],
            res=ris_txt,
        ))
    return t("regista.explain_lambda_full", _lang=lang, prov=forn, lam=lam_val, base=base, parts="; ".join(parti))


def _formatta_spiegazione_classica(scelte, cfg, categoria, diff):
    lang = _lingua(cfg)
    disp = [(n, s) for n, s in scelte if s.get("disponibile")]
    escl = [(n, s) for n, s in scelte if not s.get("disponibile")]
    righe = [t("regista.explain_classic_hdr", _lang=lang)]
    if not disp:
        righe.append(t("regista.explain_classic_none", _lang=lang))
    else:
        n1, s1 = disp[0]
        righe.append(t(
            "regista.explain_classic_winner",
            _lang=lang,
            id=s1.get("id") or s1.get("modello"),
            label=s1.get("etichetta"),
            prov=n1,
            score=s1.get("punteggio"),
            cost=s1.get("costo"),
            cat=categoria,
            diff=diff,
        ))
        if len(disp) > 1:
            n2, s2 = disp[1]
            righe.append(t(
                "regista.explain_classic_runner",
                _lang=lang,
                id=s2.get("id") or s2.get("modello"),
                prov=n2,
                score=s2.get("punteggio"),
                cost=s2.get("costo"),
            ))
    if escl:
        per = {}
        for n, s in escl:
            per.setdefault(s.get("perche") or "unavailable", []).append(s.get("id") or n)
        det = "; ".join("%s (%s)" % (", ".join(ks), m) for m, ks in per.items())
        righe.append(t("regista.explain_classic_excl", _lang=lang, detail=det))
    else:
        righe.append(t("regista.explain_classic_excl_none", _lang=lang))
    return "\n".join(righe)


def formatta_spiegazione_piano(piano, cfg):
    """Build a plain-language explanation of why the winning arm won."""
    lang = _lingua(cfg)
    scelto = piano.get("scelto")
    righe = [t("regista.explain_hdr", _lang=lang)]
    if not scelto:
        righe.append(t("regista.explain_no_arm", _lang=lang, cat=piano.get("categoria") or "-", diff=piano.get("difficolta") or "-"))
    else:
        q_val = scelto.get("q")
        q_txt = ("%.0f%%" % (q_val * 100.0)) if q_val is not None else t("common.na", _lang=lang)
        rework_pct = ("%.0f%%" % ((1.0 - q_val) * 100.0)) if q_val is not None else "0%"
        righe.append(t(
            "regista.explain_winner",
            _lang=lang,
            arm=scelto["chiave"],
            prov=scelto["fornitore"],
            mode=piano.get("modo", "sicuro"),
            q=q_txt,
            q_min=piano.get("q_min", 0.8) * 100.0,
        ))
        righe.append(t(
            "regista.explain_ec",
            _lang=lang,
            E=scelto["E"],
            C1=scelto["C1"],
            c_tok=scelto["c_tok"],
            T=scelto["T"],
            c_tempo=scelto["c_tempo"],
            mins=scelto["minuti"],
            c_ver=scelto["c_ver"],
            ctrl=piano.get("controllo", "regista"),
            rew=scelto["rifacimento"],
            rew_pct=rework_pct,
        ))
        lam_info = (piano.get("lambda") or {}).get(scelto["fornitore"])
        righe.append(_formatta_lambda_frase(scelto["fornitore"], lam_info, lang))

        ordine = piano.get("ordine") or []
        if len(ordine) >= 2:
            sec = ordine[1]
            diff_e = sec["E"] - scelto["E"]
            sec_q = ("%.0f%%" % (sec["q"] * 100.0)) if sec.get("q") is not None else t("common.na", _lang=lang)
            extra = "" if sec.get("ammesso") else t("regista.explain_sec_below", _lang=lang)
            righe.append(t(
                "regista.explain_runner",
                _lang=lang,
                arm=sec["chiave"],
                prov=sec["fornitore"],
                E=sec["E"],
                q=sec_q,
                diff=diff_e,
                extra=extra,
            ))
        else:
            righe.append(t("regista.explain_runner_none", _lang=lang))

    esclusi_map = _riassumi_esclusi(piano.get("esclusi"))
    if esclusi_map:
        parti = []
        for motivo, chiavi in esclusi_map.items():
            anteprima = ", ".join(chiavi[:5]) + ((" +%d" % (len(chiavi) - 5)) if len(chiavi) > 5 else "")
            parti.append("%s (%s)" % (anteprima, motivo))
        righe.append(t("regista.explain_excl", _lang=lang, detail="; ".join(parti)))
    else:
        righe.append(t("regista.explain_excl_none", _lang=lang))
    return "\n".join(righe)


def _cmd_explain_con_cfg(a, cfg):
    lang = _lingua(cfg)
    X = _x()
    voci = X._registro(sys.modules[__name__], cfg)
    deleghe = [v for v in voci if v.get("id") == a.id and v.get("evento") != "esito"]
    if not deleghe:
        print(t("regista.explain_id_missing", _lang=lang, id=a.id,
                path=os.path.join(cartella_dati(cfg), "registro.jsonl")), file=sys.stderr)
        return 1
    esiti_reg = [v for v in voci if v.get("id") == a.id and v.get("evento") == "esito"]
    v = deleghe[-1]
    esito_umano = esiti_reg[-1].get("esito_regista") if esiti_reg else None

    righe = [t(
        "regista.explain_id_hdr",
        _lang=lang,
        id=v.get("id"),
        when=v.get("quando") or "-",
        cat=v.get("categoria") or v.get("tipo") or "-",
        diff=v.get("difficolta") or "-",
        ctrl=v.get("controllo") or "-",
    )]
    if v.get("compito"):
        righe.append(t("regista.explain_id_task", _lang=lang, task=v["compito"]))

    uso = v.get("uso") or {}
    tok_in, tok_out = uso.get("input") or 0, uso.get("output") or 0
    esito_str = v.get("esito") or "-"
    if esito_umano:
        esito_str += t("regista.explain_id_dir_out", _lang=lang, out=esito_umano)
    elif v.get("esito_qualita"):
        esito_str += t("regista.explain_id_qual_out", _lang=lang, out=v["esito_qualita"])
    righe.append(t(
        "regista.explain_id_exec",
        _lang=lang,
        arm=v.get("braccio") or v.get("modello") or "-",
        prov=v.get("fornitore") or "-",
        out=esito_str,
        dur=v.get("durata_s") or 0,
        tin=tok_in,
        tout=tok_out,
    ))

    snap = v.get("spiegazione") if isinstance(v.get("spiegazione"), dict) else None
    if snap:
        q_val = v.get("q_stimata")
        q_txt = ("%.0f%%" % (q_val * 100.0)) if _e_num(q_val) else t("common.na", _lang=lang)
        rew_pct = ("%.0f%%" % ((1.0 - q_val) * 100.0)) if _e_num(q_val) else "0%"
        righe.append(t(
            "regista.explain_id_ec",
            _lang=lang,
            E=v.get("costo_atteso") or 0,
            C1=snap.get("C1", 0),
            c_tok=snap.get("c_tok", 0),
            c_tempo=snap.get("c_tempo", 0),
            c_ver=snap.get("c_ver", 0),
            rew=snap.get("rifacimento", 0),
            q=q_txt,
            rew_pct=rew_pct,
        ))
        righe.append(_formatta_lambda_frase(v.get("fornitore") or "-", snap.get("lambda_dettaglio"), lang))
        sec = snap.get("secondo")
        if isinstance(sec, dict):
            diff_e = float(sec.get("E", 0)) - float(v.get("costo_atteso") or 0)
            sec_q = ("%.0f%%" % (sec["q"] * 100.0)) if _e_num(sec.get("q")) else t("common.na", _lang=lang)
            righe.append(t(
                "regista.explain_runner",
                _lang=lang,
                arm=sec.get("braccio"),
                prov=sec.get("fornitore"),
                E=sec.get("E", 0),
                q=sec_q,
                diff=diff_e,
                extra="",
            ))
        else:
            righe.append(t("regista.explain_id_runner_none", _lang=lang))
        escl = snap.get("esclusi") or {}
        if escl:
            parti = ["%s (%s)" % (", ".join(ks[:5]), m) for m, ks in escl.items()]
            righe.append(t("regista.explain_excl", _lang=lang, detail="; ".join(parti)))
        else:
            righe.append(t("regista.explain_excl_none", _lang=lang))
    else:
        q_val = v.get("q_stimata")
        e_val = v.get("costo_atteso")
        l_val = v.get("lambda")
        na_s = t("common.na", _lang=lang)
        righe.append(t(
            "regista.explain_id_recorded",
            _lang=lang,
            E=e_val if e_val is not None else na_s,
            q=("%.0f%%" % (q_val * 100.0)) if _e_num(q_val) else na_s,
            lam=l_val if l_val is not None else na_s,
            qb=v.get("quota_prima") or "-",
            qa=v.get("quota_dopo") or "-",
        ))
        cat = v.get("categoria")
        cats = (cfg.get("profili") or {}).get("categorie") or {}
        if cat and cat in cats and X.instradamento_attivo(cfg):
            try:
                stato = _stato_quote(cfg)
                piano = X.pianifica(
                    sys.modules[__name__], cfg, stato, categoria=cat,
                    difficolta=v.get("difficolta") or "media",
                    ruolo=v.get("ruolo") or "normale",
                    controllo=v.get("controllo") or "regista",
                )
                righe.append(t("regista.explain_id_reconstructed", _lang=lang))
                righe.append(formatta_spiegazione_piano(piano, cfg))
            except Exception:  # noqa: BLE001
                pass
    print("\n".join(righe))
    return 0


def cmd_explain(a):
    if getattr(a, "demo", False):
        cfg_base = carica_config(_percorso_config_demo())
        with tempfile.TemporaryDirectory(prefix="regista-demo-") as tmp_dir:
            cfg_demo = _prepara_demo(cfg_base, tmp_dir)
            return _cmd_explain_con_cfg(a, cfg_demo)
    return _cmd_explain_con_cfg(a, carica_config())


def _risolvi_comando_start(cfg, high=False):
    reg = cfg.get("regista") or {}
    registi = cfg.get("registi") or {}
    raw_host = str(reg.get("host") or "claude-code").strip() or "claude-code"
    host_key = "claude" if raw_host == "claude-code" else raw_host
    host_cfg = registi.get(raw_host) or registi.get(host_key) or {}

    avvio = host_cfg.get("avvio") if isinstance(host_cfg, dict) else None
    if isinstance(avvio, list) and avvio and all(isinstance(x, str) for x in avvio):
        return list(avvio), host_key
    if isinstance(avvio, dict):
        chiave = ("alto", "high") if high else ("medio", "medium", "default")
        for k in chiave:
            val = avvio.get(k)
            if isinstance(val, list) and val and all(isinstance(x, str) for x in val):
                return list(val), host_key
            if isinstance(val, str) and val.strip():
                return shlex.split(val), host_key
    if isinstance(avvio, str) and avvio.strip():
        return shlex.split(avvio), host_key

    modello = (host_cfg.get("modello") if isinstance(host_cfg, dict) else None) or reg.get("modello") or ""
    if high:
        effort = (host_cfg.get("effort_alto") if isinstance(host_cfg, dict) else None) or reg.get("effort_alto") or "high"
    else:
        effort = (host_cfg.get("effort") if isinstance(host_cfg, dict) else None) or reg.get("effort_predefinito") or "medium"

    if host_key == "claude":
        cmd = ["claude"]
        if modello:
            cmd += ["--model", str(modello)]
        if effort:
            cmd += ["--effort", str(effort)]
        return cmd, host_key
    if host_key == "agy":
        cmd = ["agy"]
        if modello:
            cmd += ["--model", str(modello)]
        return cmd, host_key
    if host_key == "codex":
        cmd = ["codex"]
        if modello:
            cmd += ["-m", str(modello)]
        if effort:
            cmd += ["-c", 'model_reasoning_effort="%s"' % effort]
        return cmd, host_key
    return [host_key], host_key


_INSTALL_HINTS = {
    "claude": "Install Claude Code CLI: npm install -g @anthropic-ai/claude-code (https://code.claude.com/docs/en/setup)",
    "agy": "Install Antigravity CLI ('agy') and ensure it is in your PATH.",
    "codex": "Install OpenAI Codex CLI: npm install -g @openai/codex",
}


def cmd_start(a):
    cfg = carica_config()
    lang = _lingua(cfg)
    cmd, host_key = _risolvi_comando_start(cfg, high=bool(getattr(a, "high", False)))
    if getattr(a, "dry_run", False):
        print(" ".join(shlex.quote(x) for x in cmd))
        return 0
    exe = PLAT.trova_comando(cmd[0])
    if not exe:
        hint = _INSTALL_HINTS.get(cmd[0]) or _INSTALL_HINTS.get(host_key) or t("regista.start_hint_default", _lang=lang, cmd=cmd[0])
        print(t("regista.start_missing_cli", _lang=lang, cmd=cmd[0], hint=hint), file=sys.stderr)
        return 1
    if PLAT.IS_WINDOWS:
        cmd_prep, _ = PLAT.prepara_comando(cmd)
        return subprocess.run(cmd_prep).returncode
    os.execvp(exe, [cmd[0], *cmd[1:]])  # noqa: S606
    return 0


def _backup_config_file(cfg_path):
    if not os.path.exists(cfg_path):
        return None
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    cand = "%s.bak-%s" % (cfg_path, stamp)
    idx = 1
    while os.path.exists(cand):
        cand = "%s.bak-%s-%d" % (cfg_path, stamp, idx)
        idx += 1
    shutil.copy2(cfg_path, cand)
    PLAT.chmod_privato(cand, is_dir=False)
    return cand


def _rinomina_chiave_dict(d, vecchio, nuovo):
    if not isinstance(d, dict) or vecchio not in d:
        return
    nuovo_d = {}
    for k, v in d.items():
        if k == vecchio:
            nuovo_d[nuovo] = v
        else:
            nuovo_d[k] = v
    d.clear()
    d.update(nuovo_d)


def _sostituisci_in_lista(lst, vecchio, nuovo):
    if not isinstance(lst, list):
        return
    out = []
    for item in lst:
        val = nuovo if item == vecchio else item
        if val not in out:
            out.append(val)
    lst[:] = out


def _rimuovi_da_lista(lst, nome):
    if isinstance(lst, list):
        lst[:] = [x for x in lst if x != nome]


def _salva_config_validato(cfg_path, new_cfg, lang):
    errori = valida(new_cfg)
    if errori:
        print(t("common.refuse_invalid_config", _lang=lang, errors="\n- ".join(errori)), file=sys.stderr)
        return False, None
    bak = _backup_config_file(cfg_path)
    scrivi_testo_atomico(cfg_path, json.dumps(new_cfg, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return True, bak


def cmd_category(a):
    cfg_path = CONFIG
    cfg = carica_config(cfg_path)
    lang = _lingua(cfg)
    azione = {
        "aggiungi": "add",
        "rinomina": "rename",
        "rimuovi": "remove",
        "rm": "remove",
        "delete": "remove",
        "lista": "list",
        "elenco": "list",
    }.get(a.azione, a.azione)

    prof = cfg.setdefault("profili", {})
    cats = prof.setdefault("categorie", {})
    instr = cfg.get("instradamento") if isinstance(cfg.get("instradamento"), dict) else {}

    if azione == "list":
        macros = (instr.get("macro_categorie") or {}) if isinstance(instr, dict) else {}
        strum = set(((instr.get("requisiti") or {}).get("categorie_con_strumenti") or []) if isinstance(instr, dict) else [])
        vis = set(((instr.get("requisiti") or {}).get("categorie_con_visione") or []) if isinstance(instr, dict) else [])
        cat_to_macro = {}
        for m, lst in macros.items():
            if isinstance(lst, list):
                for c_name in lst:
                    cat_to_macro[c_name] = m
        for name, desc in cats.items():
            flags = []
            if name in strum:
                flags.append("tools")
            if name in vis:
                flags.append("vision")
            fl_s = (" [%s]" % ",".join(flags)) if flags else ""
            print("%-16s %-10s %s%s" % (name, cat_to_macro.get(name, "-"), desc, fl_s))
        return 0

    new_cfg = copy.deepcopy(cfg)
    n_prof = new_cfg.setdefault("profili", {})
    n_cats = n_prof.setdefault("categorie", {})
    n_mods = n_prof.setdefault("modelli", {})
    n_instr = new_cfg.get("instradamento") if isinstance(new_cfg.get("instradamento"), dict) else None
    n_esec = new_cfg.setdefault("esecuzione", {})
    n_catene = new_cfg.get("catene") if isinstance(new_cfg.get("catene"), dict) else None

    if azione == "add":
        nome = a.nome
        if not nome:
            print(t("regista.cat_add_usage", _lang=lang), file=sys.stderr)
            return 2
        try:
            nome_sicuro(nome, "categoria")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if nome in n_cats:
            print(t("regista.cat_exists", _lang=lang, name=nome), file=sys.stderr)
            return 2
        like = getattr(a, "like", None)
        if like and like not in n_cats:
            print(t("regista.cat_ref_missing", _lang=lang, name=like), file=sys.stderr)
            return 2

        desc = getattr(a, "descrizione", None) or (n_cats[like] if like else nome)
        n_cats[nome] = desc

        for pid, p in n_mods.items():
            if not isinstance(p, dict):
                continue
            punt = p.setdefault("punteggi", {})
            if like:
                if like in punt:
                    punt[nome] = punt[like]
            else:
                punt[nome] = 3

        if n_instr is not None:
            cap = n_instr.get("capacita")
            if isinstance(cap, dict) and like:
                for pid, c_entry in cap.items():
                    if isinstance(c_entry, dict) and isinstance(c_entry.get("q"), dict) and like in c_entry["q"]:
                        c_entry["q"][nome] = c_entry["q"][like]
            macros = n_instr.get("macro_categorie")
            if isinstance(macros, dict):
                target_macro = getattr(a, "macro", None)
                if not target_macro and like:
                    for m_name, lst in macros.items():
                        if isinstance(lst, list) and like in lst:
                            target_macro = m_name
                            break
                if not target_macro:
                    target_macro = "testi" if "testi" in macros else (next(iter(macros.keys()), None) or "generale")
                lst = macros.setdefault(target_macro, [])
                if nome not in lst:
                    lst.append(nome)
            req = n_instr.get("requisiti")
            if isinstance(req, dict) and like:
                for rk in ("categorie_con_strumenti", "categorie_con_visione"):
                    if isinstance(req.get(rk), list) and like in req[rk] and nome not in req[rk]:
                        req[rk].append(nome)
            ver = n_instr.get("verificatore")
            if isinstance(ver, dict) and isinstance(ver.get("categorie"), list):
                if (like and like in ver["categorie"]) or (not like):
                    if nome not in ver["categorie"]:
                        ver["categorie"].append(nome)
            fr = n_instr.get("formato_risposta")
            if isinstance(fr, dict) and like and like in fr and like != "predefinito":
                fr[nome] = fr[like]

        ipc = n_esec.get("inattivita_per_categoria")
        if isinstance(ipc, dict) and like and like in ipc:
            ipc[nome] = ipc[like]
        if n_catene is not None and like and like != "nota" and isinstance(n_catene.get(like), list):
            n_catene[nome] = list(n_catene[like])

        ok, bak = _salva_config_validato(cfg_path, new_cfg, lang)
        if not ok:
            return 2
        print(t("regista.cat_added", _lang=lang, name=nome, bak=bak or t("common.none", _lang=lang)))
        return 0

    if azione == "rename":
        vecchio, nuovo = a.nome, getattr(a, "nuovo", None)
        if not vecchio or not nuovo:
            print(t("regista.cat_rename_usage", _lang=lang), file=sys.stderr)
            return 2
        if vecchio not in n_cats:
            print(t("regista.cat_missing", _lang=lang, name=vecchio), file=sys.stderr)
            return 2
        try:
            nome_sicuro(nuovo, "categoria")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if nuovo in n_cats:
            print(t("regista.cat_exists", _lang=lang, name=nuovo), file=sys.stderr)
            return 2

        _rinomina_chiave_dict(n_cats, vecchio, nuovo)
        for p in n_mods.values():
            if isinstance(p, dict) and isinstance(p.get("punteggi"), dict):
                _rinomina_chiave_dict(p["punteggi"], vecchio, nuovo)
        if n_instr is not None:
            cap = n_instr.get("capacita")
            if isinstance(cap, dict):
                for c_entry in cap.values():
                    if isinstance(c_entry, dict) and isinstance(c_entry.get("q"), dict):
                        _rinomina_chiave_dict(c_entry["q"], vecchio, nuovo)
            macros = n_instr.get("macro_categorie")
            if isinstance(macros, dict):
                for lst in macros.values():
                    _sostituisci_in_lista(lst, vecchio, nuovo)
            req = n_instr.get("requisiti")
            if isinstance(req, dict):
                for rk in ("categorie_con_strumenti", "categorie_con_visione"):
                    _sostituisci_in_lista(req.get(rk), vecchio, nuovo)
            ver = n_instr.get("verificatore")
            if isinstance(ver, dict):
                _sostituisci_in_lista(ver.get("categorie"), vecchio, nuovo)
            fr = n_instr.get("formato_risposta")
            if isinstance(fr, dict) and vecchio != "predefinito":
                _rinomina_chiave_dict(fr, vecchio, nuovo)
        ipc = n_esec.get("inattivita_per_categoria")
        if isinstance(ipc, dict):
            _rinomina_chiave_dict(ipc, vecchio, nuovo)
        if n_catene is not None and vecchio != "nota" and isinstance(n_catene.get(vecchio), list):
            _rinomina_chiave_dict(n_catene, vecchio, nuovo)

        ok, bak = _salva_config_validato(cfg_path, new_cfg, lang)
        if not ok:
            return 2
        print(t("regista.cat_renamed", _lang=lang, old=vecchio, new=nuovo, bak=bak or t("common.none", _lang=lang)))
        return 0

    if azione == "remove":
        nome = a.nome
        if not nome:
            print(t("regista.cat_remove_usage", _lang=lang), file=sys.stderr)
            return 2
        if nome not in n_cats:
            print(t("regista.cat_missing", _lang=lang, name=nome), file=sys.stderr)
            return 2
        if len(n_cats) <= 1:
            print(t("regista.cat_last", _lang=lang), file=sys.stderr)
            return 2

        n_cats.pop(nome, None)
        for p in n_mods.values():
            if isinstance(p, dict) and isinstance(p.get("punteggi"), dict):
                p["punteggi"].pop(nome, None)
        if n_instr is not None:
            cap = n_instr.get("capacita")
            if isinstance(cap, dict):
                for c_entry in cap.values():
                    if isinstance(c_entry, dict) and isinstance(c_entry.get("q"), dict):
                        c_entry["q"].pop(nome, None)
            macros = n_instr.get("macro_categorie")
            if isinstance(macros, dict):
                for lst in macros.values():
                    _rimuovi_da_lista(lst, nome)
            req = n_instr.get("requisiti")
            if isinstance(req, dict):
                for rk in ("categorie_con_strumenti", "categorie_con_visione"):
                    _rimuovi_da_lista(req.get(rk), nome)
            ver = n_instr.get("verificatore")
            if isinstance(ver, dict):
                _rimuovi_da_lista(ver.get("categorie"), nome)
            fr = n_instr.get("formato_risposta")
            if isinstance(fr, dict) and nome != "predefinito":
                fr.pop(nome, None)
        ipc = n_esec.get("inattivita_per_categoria")
        if isinstance(ipc, dict):
            ipc.pop(nome, None)
        if n_catene is not None and nome != "nota" and isinstance(n_catene.get(nome), list):
            n_catene.pop(nome, None)

        ok, bak = _salva_config_validato(cfg_path, new_cfg, lang)
        if not ok:
            return 2
        print(t("regista.cat_removed", _lang=lang, name=nome, bak=bak or t("common.none", _lang=lang)))
        return 0

    print(t("regista.cat_unknown_action", _lang=lang, action=a.azione), file=sys.stderr)
    return 2


def esporta_bilancio(cfg, giorni, fmt, confronta=None, baseline=None):
    """Export report data in CSV or Markdown including unused-quota token value and router comparison."""
    X = _x()
    lang = _lingua(cfg)
    b = X.calcola_bilancio(sys.modules[__name__], cfg, giorni, confronta=confronta, baseline=baseline)
    limite = ora() - dt.timedelta(days=giorni)
    voci = []
    for v in X._registro(sys.modules[__name__], cfg):
        ts = da_iso(v.get("quando"))
        if ts is not None and ts >= limite:
            voci.append(v)
    deleghe = [v for v in voci if v.get("evento") != "esito" and v.get("fornitore")]
    esiti = {v["id"]: v["esito_regista"] for v in voci if v.get("evento") == "esito"}
    fornitori_claude = set(_fornitori_claude(cfg))

    q_ok_map = collections.Counter()
    q_redone_map = collections.Counter()
    unused_tok_map = collections.Counter()
    for v in deleghe:
        fn = v["fornitore"]
        es_u = esiti.get(v.get("id"))
        if es_u == "ok":
            q_ok_map[fn] += 1
        elif es_u in ("rifatto", "scartato"):
            q_redone_map[fn] += 1
        if v.get("esito") == "ok" and fn not in fornitori_claude and es_u not in ("rifatto", "scartato"):
            uso = v.get("uso") or {}
            unused_tok_map[fn] += (uso.get("input") or 0) + (uso.get("output") or 0)

    righe_dati = []
    for fn, info in sorted(b["per_fornitore"].items()):
        t_in = info["token_input"]
        t_out = info["token_output"]
        righe_dati.append({
            "provider": fn,
            "delegations": info["deleghe"],
            "ok": info["ok"],
            "failovers": info["passaggi"],
            "quality_ok": q_ok_map[fn],
            "quality_redone": q_redone_map[fn],
            "avg_duration_s": info["durata_media_s"],
            "tokens_input": t_in,
            "tokens_output": t_out,
            "tokens_total": t_in + t_out,
            "unused_quota_tokens": unused_tok_map[fn],
        })

    tot_in = sum(r["tokens_input"] for r in righe_dati)
    tot_out = sum(r["tokens_output"] for r in righe_dati)
    tot_row = {
        "provider": "TOTAL",
        "delegations": b["deleghe"],
        "ok": sum(r["ok"] for r in righe_dati),
        "failovers": sum(r["failovers"] for r in righe_dati),
        "quality_ok": sum(r["quality_ok"] for r in righe_dati),
        "quality_redone": sum(r["quality_redone"] for r in righe_dati),
        "avg_duration_s": round(
            sum(r["avg_duration_s"] * r["delegations"] for r in righe_dati) / b["deleghe"], 1
        ) if b["deleghe"] else 0.0,
        "tokens_input": tot_in,
        "tokens_output": tot_out,
        "tokens_total": tot_in + tot_out,
        "unused_quota_tokens": b["token_elaborati_fuori_da_claude"],
    }

    cmp_data = b.get("confronto_router")

    if fmt == "csv":
        buf = io.StringIO()
        cols = [
            "provider", "delegations", "ok", "failovers", "quality_ok", "quality_redone",
            "avg_duration_s", "tokens_input", "tokens_output", "tokens_total", "unused_quota_tokens",
        ]
        if cmp_data is not None:
            cmp_cols = [
                "router_baseline", "router_delegations", "router_quota_cost", "router_quota_cost_base",
                "baseline_strong_cost", "baseline_econ_cost", "savings_vs_strong_pct",
                "router_success", "baseline_strong_success", "baseline_econ_success",
                "router_pgr", "router_apgr_q",
            ]
            cols.extend(cmp_cols)
            for row in righe_dati:
                for ck in cmp_cols:
                    row[ck] = ""
            rg = cmp_data["righe"]
            tot_row.update({
                "router_baseline": cmp_data["baseline_forte_effettiva"],
                "router_delegations": cmp_data["deleghe_confrontate"],
                "router_quota_cost": rg["router"]["costo_quota"] if cmp_data["deleghe_confrontate"] else "",
                "router_quota_cost_base": rg["router"]["costo_quota_base"] if cmp_data["deleghe_confrontate"] else "",
                "baseline_strong_cost": rg["forte"]["costo_quota"] if cmp_data["deleghe_confrontate"] else "",
                "baseline_econ_cost": rg["economico"]["costo_quota"] if cmp_data["deleghe_confrontate"] else "",
                "savings_vs_strong_pct": (
                    rg["router"]["risparmio_vs_forte_pct"]
                    if rg["router"]["risparmio_vs_forte_pct"] is not None else ""
                ),
                "router_success": (
                    rg["router"]["successo"] if rg["router"]["successo"] is not None else ""
                ),
                "baseline_strong_success": (
                    rg["forte"]["successo"] if rg["forte"]["successo"] is not None else ""
                ),
                "baseline_econ_success": (
                    rg["economico"]["successo"] if rg["economico"]["successo"] is not None else ""
                ),
                "router_pgr": cmp_data["pgr"] if cmp_data["pgr"] is not None else "",
                "router_apgr_q": cmp_data["apgr_q"] if cmp_data["apgr_q"] is not None else "",
            })
        writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        writer.writeheader()
        for row in righe_dati:
            writer.writerow(row)
        writer.writerow(tot_row)
        return buf.getvalue()

    # Markdown format
    lines = [
        t("regista.report_md_title", _lang=lang, days=b["giorni"]),
        "",
        "| Provider | Delegations | OK | Failovers | Quality OK | Redone | Avg (s) | Tokens In | Tokens Out | Tokens Total | Unused-Quota Tokens |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in righe_dati + [tot_row]:
        lines.append(
            "| %s | %d | %d | %d | %d | %d | %.1f | %d | %d | %d | %d |"
            % (row["provider"], row["delegations"], row["ok"], row["failovers"], row["quality_ok"],
               row["quality_redone"], row["avg_duration_s"], row["tokens_input"], row["tokens_output"],
               row["tokens_total"], row["unused_quota_tokens"])
        )
    lines.extend([
        "",
        t("regista.report_md_value", _lang=lang, tok=b["token_elaborati_fuori_da_claude"], n=b["deleghe_ok_fuori_da_claude"]),
        t("regista.report_md_saved", _lang=lang, start=b["costo_avvio_considerato"], saved=b["stima_token_claude_risparmiati"]),
    ])
    if cmp_data is not None:
        na = t("estensioni.report_cmp_na", _lang=lang)
        lines.extend(["", t("regista.report_md_cmp_title", _lang=lang), ""])
        n_c = cmp_data["deleghe_confrontate"]
        if n_c == 0:
            lines.append(t("estensioni.report_cmp_empty", _lang=lang, days=b["giorni"]).strip())
            excl = X._fmt_escluse(cmp_data.get("escluse"), lang=lang)
            if excl:
                lines.append(t("estensioni.report_cmp_excluded", _lang=lang, items=excl).strip())
        else:
            bf = cmp_data["baseline_forte_effettiva"]
            if cmp_data.get("baseline_fallback"):
                lines.append("- " + t("estensioni.report_cmp_fallback", _lang=lang, req=cmp_data["baseline_forte"], eff=bf).strip())
            if cmp_data.get("bassa_significativita"):
                lines.append("- " + t("estensioni.report_cmp_low_samples", _lang=lang, n=n_c, min=cmp_data["campioni_min"]).strip())
            lines.extend([
                "| %s | %s | %s | %s | %s |" % (
                    t("estensioni.report_cmp_col_policy", _lang=lang),
                    t("estensioni.report_cmp_col_cost", _lang=lang),
                    t("estensioni.report_cmp_col_cost_base", _lang=lang),
                    t("estensioni.report_cmp_col_savings", _lang=lang),
                    t("estensioni.report_cmp_col_success", _lang=lang),
                ),
                "|---|---:|---:|---:|---:|",
            ])
            rg = cmp_data["righe"]
            for chiave, lbl in (
                ("economico", t("estensioni.report_cmp_row_econ", _lang=lang)),
                ("router", t("estensioni.report_cmp_row_router", _lang=lang)),
                ("forte", t("estensioni.report_cmp_row_strong", _lang=lang, arm=bf)),
            ):
                r = rg[chiave]
                risp_s = ("%+.1f%%" % r["risparmio_vs_forte_pct"]) if r["risparmio_vs_forte_pct"] is not None else na
                succ_s = ("%.1f%%" % (100.0 * r["successo"])) if r["successo"] is not None else na
                lines.append("| %s | %.2f | %.2f | %s | %s |" % (
                    lbl, r["costo_quota"], r["costo_quota_base"], risp_s, succ_s,
                ))
            lo, hi = cmp_data["apgr_fascia_costo"]
            apgr_s = ("%.3f" % cmp_data["apgr_q"]) if cmp_data.get("apgr_q") is not None else na
            lines.extend([
                "",
                "- " + t("estensioni.report_cmp_pgr", _lang=lang, pgr=X._fmt_pgr(cmp_data, lang=lang), lo=lo, hi=hi, apgr=apgr_s).strip(),
            ])
            curva = cmp_data.get("curva_apgr") or []
            if curva:
                lines.extend([
                    "",
                    t("regista.report_md_cmp_curve_title", _lang=lang),
                    "",
                    "| %s | %s | %s | %s |" % (
                        t("estensioni.report_cmp_curve_col_tau", _lang=lang),
                        t("estensioni.report_cmp_curve_col_c", _lang=lang),
                        t("estensioni.report_cmp_curve_col_q", _lang=lang),
                        t("estensioni.report_cmp_curve_col_pgr", _lang=lang),
                    ),
                    "|---:|---:|---:|---:|",
                ])
                for idx in X._APGR_INDICI_5:
                    if idx < len(curva):
                        pt = curva[idx]
                        pgr_pt = ("%.3f" % pt["pgr"]) if pt["pgr"] is not None else na
                        lines.append("| %.2f | %.1f%% | %.1f%% | %s |" % (
                            pt["tau"], 100.0 * pt["costo_norm"], 100.0 * pt["q"], pgr_pt,
                        ))
            excl = X._fmt_escluse(cmp_data.get("escluse"), lang=lang)
            if excl:
                lines.append("")
                lines.append("- " + t("estensioni.report_cmp_excluded", _lang=lang, items=excl).strip())
            lines.append("- " + t(
                "estensioni.report_cmp_transparency",
                _lang=lang,
                eval=cmp_data["deleghe_valutate"],
                n=n_c,
                obs_s=cmp_data["deleghe_osservate_su_forte"],
                obs_e=cmp_data["deleghe_osservate_su_econ"],
                ver=cmp_data["chiamate_verificatore_incluse"],
            ).strip())
    return "\n".join(lines) + "\n"


def cmd_bilancio_wrap(a):
    if getattr(a, "export", None):
        cfg = carica_config()
        confronta = False if getattr(a, "senza_confronto", False) else None
        baseline = getattr(a, "baseline", None)
        testo = esporta_bilancio(cfg, a.giorni, a.export, confronta=confronta, baseline=baseline)
        if getattr(a, "output", None):
            dest = espandi(a.output)
            scrivi_testo_atomico(dest, testo, mode=0o600)
            print(t("regista.report_exported", fmt=a.export, dest=dest))
        else:
            sys.stdout.write(testo)
        return 0
    return _x().cmd_bilancio(sys.modules[__name__], a)


_ALIAS_CMD = {
    "run": "esegui",
    "route": "instrada",
    "status": "stato",
    "quotas": "quote",
    "inventory": "inventario",
    "probe": "verifica",
    "check": "controlla",
    "outcome": "esito",
    "report": "bilancio",
    "plan": "piano",
    "measure": "misura",
    "panel": "pannello",
    "sync-agents": "sincronizza-agenti",
    "clean-log": "pulisci-registro",
    "impostazione": "setup",
    "banco": "bench",
    "diagnosi": "doctor",
    "avvia": "start",
    "spiega": "explain",
    "categoria": "category",
}
_DELEGATED_SUBCMDS = {
    "setup": "setup",
    "impostazione": "setup",
    "bench": "bench",
    "banco": "bench",
    "browser-login": "browser_login",
    "init": "init_wizard",
    "doctor": "doctor",
    "diagnosi": "doctor",
}
_NORM_DIFF = {"easy": "facile", "medium": "media", "hard": "difficile"}
_NORM_RUOLO = {"normal": "normale", "exam": "esame", "final": "finale"}
_NORM_ESITO = {"redone": "rifatto", "discarded": "scartato"}


def _argomenti_instradamento(p):
    p.add_argument("--model", "--modello", dest="modello", help=t("regista.help_model"))
    p.add_argument("--effort", help=t("regista.help_effort"))
    p.add_argument("--rubric", "--rubrica", dest="rubrica", help=t("regista.help_rubric"))
    p.add_argument("--role", "--ruolo", dest="ruolo",
                   choices=["normale", "esame", "finale", "normal", "exam", "final"],
                   help=t("regista.help_role"))
    p.add_argument("--verify", "--verifica", dest="verifica", help=t("regista.help_verify"))
    p.add_argument("--criteria", "--criteri", dest="criteri", help=t("regista.help_criteria"))
    p.add_argument("--allow-disabled", "--consenti-disattivati", dest="consenti_disattivati", action="store_true",
                   help=t("regista.help_allow_disabled"))


def cmd_cache(a):
    cfg = carica_config()
    X = _x()
    R = sys.modules[__name__]
    az = (a.azione or "").lower()
    if az in ("clear", "svuota"):
        res = X.cache_svuota(R, cfg)
        print(t("regista.cache_cleared", count=res["count"], size_kb=res["size_bytes"] / 1024.0))
        return 0
    st = X.cache_statistiche(R, cfg)
    print(t("regista.cache_stats", path=st["path"], entries=st["entries"],
            expired=st["expired"], size_kb=st["size_bytes"] / 1024.0))
    return 0


def cmd_pannello(a):
    if QUI not in sys.path:
        sys.path.insert(0, QUI)
    import pannello_server  # noqa: E402
    params = inspect.signature(pannello_server.avvia).parameters
    if "demo" in params:
        rc = pannello_server.avvia(a.porta, not a.no_browser, demo=bool(getattr(a, "demo", False)))
    else:
        rc = pannello_server.avvia(a.porta, not a.no_browser)
    return rc if isinstance(rc, int) else 0


def _esegui_sottocomando_modulo(mod_name, sub_argv):
    if QUI not in sys.path:
        sys.path.insert(0, QUI)
    import importlib
    mod = importlib.import_module(mod_name)
    return int(mod.main(sub_argv) or 0)


def main(argv=None):
    PLAT.umask_privato()
    I18N.carica_lingua_config(CONFIG)
    argv_list = list(sys.argv[1:] if argv is None else argv)
    if argv_list and argv_list[0] in _DELEGATED_SUBCMDS:
        return _esegui_sottocomando_modulo(_DELEGATED_SUBCMDS[argv_list[0]], argv_list[1:])

    ap = argparse.ArgumentParser(
        prog="regista",
        description=t("regista.cli_desc"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sp = ap.add_subparsers(dest="cmd", required=True)
    e = sp.add_parser("run", aliases=["esegui"], help=t("regista.help_cmd_run"))
    e.add_argument("compito", nargs="?", default=None)
    e.add_argument("--level", "--livello", dest="livello", choices=["basso", "medio", "alto", "massimo"])
    e.add_argument("--provider", "--fornitore", dest="fornitore")
    e.add_argument("--da", help=t("regista.help_da"))
    e.add_argument("--tipo", help=t("regista.help_tipo"))
    e.add_argument("--category", "--categoria", dest="categoria", help=t("regista.help_category"))
    e.add_argument("--fixed-category", "--categoria-fissa", dest="categoria_fissa", action="store_true")
    e.add_argument("--difficulty", "--difficolta", dest="difficolta",
                   choices=["facile", "media", "difficile", "easy", "medium", "hard"])
    e.add_argument("--exclude", "--escludi", dest="escludi", help=t("regista.help_exclude"))
    e.add_argument("--input", nargs="*")
    e.add_argument("--cwd")
    e.add_argument("--out")
    e.add_argument("--name", "--nome", dest="nome")
    e.add_argument("--lines", "--righe", dest="righe", type=int, default=10)
    e.add_argument("--stdin", action="store_true", help=t("regista.help_stdin"))
    e.add_argument("--no-cache", dest="no_cache", action="store_true", help=t("regista.help_no_cache"))
    e.add_argument("--batch", dest="batch", default=None, help=t("regista.help_batch"))
    e.add_argument("--campione", "--sample", dest="campione", type=int, default=None,
                   help="Verifica 1 elemento ogni N del lotto con il verificatore")
    e.add_argument("--verificatore", "--verifier", dest="verificatore", default="gemini-hydrogen:medium",
                   help="Verificatore MODELLO[:EFFORT] per --campione (default: gemini-hydrogen:medium)")
    e.add_argument("--soglia-media", dest="soglia_media", type=float, default=3.0,
                   help="Media minima dei voti (1-5) per superare --campione")
    e.add_argument("--soglia-scarse", dest="soglia_scarse", type=float, default=0.25,
                   help="Quota massima di voti <= 2 per superare --campione")
    e.add_argument("--rifai-se-fallisce", dest="rifai_se_fallisce", action="store_true",
                   help="Se --campione fallisce, riesegue tutto il lotto col verificatore")
    _argomenti_instradamento(e)
    e.add_argument("--dry-run", "--secco", dest="secco", action="store_true", help=t("regista.help_dry_run"))
    ins = sp.add_parser("route", aliases=["instrada"], help=t("regista.help_cmd_route"))
    ins.add_argument("--category", "--categoria", dest="categoria", required=True)
    ins.add_argument("--fixed-category", "--categoria-fissa", dest="categoria_fissa", action="store_true")
    ins.add_argument("--difficulty", "--difficolta", dest="difficolta",
                     choices=["facile", "media", "difficile", "easy", "medium", "hard"])
    ins.add_argument("--exclude", "--escludi", dest="escludi")
    ins.add_argument("--json", action="store_true")
    ins.add_argument("--provider", "--fornitore", dest="fornitore")
    ins.add_argument("--input", nargs="*")
    ins.add_argument("--cwd")
    ins.add_argument("--task", "--compito", dest="compito", help=t("regista.help_task_text"))
    ins.add_argument("--all", "--tutti", dest="tutti", action="store_true", help=t("regista.help_all"))
    ins.add_argument("--demo", action="store_true", help=t("regista.help_demo"))
    ins.add_argument("--explain", "--spiega", dest="explain", action="store_true", help=t("regista.help_explain_flag"))
    _argomenti_instradamento(ins)
    inv = sp.add_parser("inventory", aliases=["inventario"], help=t("regista.help_cmd_inventory"))
    inv.add_argument("--ping", action="store_true", help=t("regista.help_ping"))
    pr = sp.add_parser("clean-log", aliases=["pulisci-registro"], help=t("regista.help_cmd_clean_log"))
    pr.add_argument("--apply", "--applica", dest="applica", action="store_true", help=t("regista.help_apply"))
    pr.add_argument("--mark-tests", "--segna-prove", dest="segna_prove", help=t("regista.help_mark_tests"))
    q = sp.add_parser("quotas", aliases=["quote"], help=t("regista.help_cmd_quotas"))
    q.add_argument("--json", action="store_true")
    q.add_argument("--force", "--forza", dest="forza", action="store_true")
    q.add_argument("--refresh-claude", "--aggiorna-claude", dest="aggiorna_claude", action="store_true",
                   help=t("regista.help_refresh_claude"))
    sp.add_parser("status", aliases=["stato"], help=t("regista.help_cmd_status"))
    v = sp.add_parser("probe", aliases=["verifica"], help=t("regista.help_cmd_probe"))
    v.add_argument("fornitore", nargs="?")
    sp.add_parser("sync-agents", aliases=["sincronizza-agenti"], help=t("regista.help_cmd_sync"))
    p = sp.add_parser("panel", aliases=["pannello"], help=t("regista.help_cmd_panel"))
    p.add_argument("--port", "--porta", dest="porta", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--demo", action="store_true", help=t("regista.help_panel_demo"))
    sp.add_parser("config", help=t("regista.help_cmd_config"))
    es = sp.add_parser("outcome", aliases=["esito"], help=t("regista.help_cmd_outcome"))
    es.add_argument("id")
    es.add_argument("valore", choices=["ok", "rifatto", "scartato", "redone", "discarded"])
    es.add_argument("--note", "--nota", dest="nota")
    bi = sp.add_parser("report", aliases=["bilancio"], help=t("regista.help_cmd_report"))
    bi.add_argument("--days", "--giorni", dest="giorni", type=int, default=7)
    bi.add_argument("--json", action="store_true")
    bi.add_argument("--export", choices=["csv", "md"], default=None, help=t("regista.help_export"))
    bi.add_argument("--output", "-o", dest="output", default=None, help=t("regista.help_export_out"))
    bi.add_argument("--no-compare", "--senza-confronto", dest="senza_confronto", action="store_true",
                    help=t("regista.help_no_compare"))
    bi.add_argument("--baseline", dest="baseline", default=None, help=t("regista.help_baseline"))
    pi = sp.add_parser("plan", aliases=["piano"], help=t("regista.help_cmd_plan"))
    pi.add_argument("argomenti", nargs="*")
    co = sp.add_parser("check", aliases=["controlla"], help=t("regista.help_cmd_check"))
    co.add_argument("argomenti", nargs=argparse.REMAINDER)
    mi = sp.add_parser("measure", aliases=["misura"], help=t("regista.help_cmd_measure"))
    mi.add_argument("file", nargs="+")

    sp.add_parser("init", help=t("regista.help_cmd_init"))
    sp.add_parser("doctor", aliases=["diagnosi"], help=t("regista.help_cmd_doctor"))
    sp.add_parser("setup", aliases=["impostazione"], help=t("regista.help_cmd_setup"))
    sp.add_parser("bench", aliases=["banco"], help=t("regista.help_cmd_bench"))
    sp.add_parser("browser-login", help=t("regista.help_cmd_browser_login"))
    st = sp.add_parser("start", aliases=["avvia"], help=t("regista.help_cmd_start"))
    st.add_argument("--high", "--alto", dest="high", action="store_true", help=t("regista.help_start_high"))
    st.add_argument("--dry-run", "--secco", dest="dry_run", action="store_true", help=t("regista.help_start_dry"))
    ex = sp.add_parser("explain", aliases=["spiega"], help=t("regista.help_cmd_explain"))
    ex.add_argument("id")
    ex.add_argument("--demo", action="store_true", help=t("regista.help_explain_demo"))
    cat = sp.add_parser("category", aliases=["categoria"], help=t("regista.help_cmd_category"))
    cat.add_argument("azione", choices=["add", "aggiungi", "rename", "rinomina", "remove", "rimuovi", "rm", "delete", "list", "lista", "elenco"])
    cat.add_argument("nome", nargs="?")
    cat.add_argument("nuovo", nargs="?")
    cat.add_argument("--like", "--come", dest="like", help=t("regista.help_cat_like"))
    cat.add_argument("--description", "--descrizione", dest="descrizione", help=t("regista.help_cat_desc"))
    cat.add_argument("--macro", dest="macro", help=t("regista.help_cat_macro"))
    ca_cmd = sp.add_parser("cache", help=t("regista.help_cmd_cache"))
    ca_cmd.add_argument("azione", nargs="?", default="stats", choices=["stats", "clear", "stato", "svuota"])

    a = ap.parse_args(argv_list)
    cmd = _ALIAS_CMD.get(a.cmd, a.cmd)
    if getattr(a, "difficolta", None) in _NORM_DIFF:
        a.difficolta = _NORM_DIFF[a.difficolta]
    if getattr(a, "ruolo", None) in _NORM_RUOLO:
        a.ruolo = _NORM_RUOLO[a.ruolo]
    if getattr(a, "valore", None) in _NORM_ESITO:
        a.valore = _NORM_ESITO[a.valore]
    if cmd == "config":
        print(CONFIG)
        return 0
    is_demo = (cmd in ("instrada", "explain", "pannello") and getattr(a, "demo", False))
    if not (cmd == "pannello" and is_demo):
        cfg_valida = carica_config(_percorso_config_demo()) if is_demo else carica_config()
        errori = valida(cfg_valida, demo=is_demo)
        if errori and cmd != "pannello":
            print(t("common.invalid_config_hdr", errors="\n- ".join(errori)))
            return 2
    X = _x()
    if cmd == "bilancio":
        return cmd_bilancio_wrap(a)
    if cmd in ("esito", "piano", "controlla", "misura", "inventario", "pulisci-registro"):
        return {"esito": X.cmd_esito, "piano": X.cmd_piano,
                "controlla": X.cmd_controlla, "misura": X.cmd_misura, "inventario": X.cmd_inventario,
                "pulisci-registro": X.cmd_pulisci_registro}[cmd](sys.modules[__name__], a)
    return {
        "esegui": cmd_esegui,
        "instrada": cmd_instrada,
        "quote": cmd_quote,
        "stato": cmd_stato,
        "verifica": cmd_verifica,
        "sincronizza-agenti": cmd_sincronizza,
        "pannello": cmd_pannello,
        "start": cmd_start,
        "explain": cmd_explain,
        "category": cmd_category,
        "cache": cmd_cache,
    }[cmd](a)


if __name__ == "__main__":
    sys.exit(main())
