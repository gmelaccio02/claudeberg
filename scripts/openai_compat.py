"""Client HTTP OpenAI-compatibile (sola libreria standard Python >= 3.10).

Supporta qualunque server compatibile OpenAI senza CLI dedicata
(Ollama, LM Studio, llama.cpp server, vLLM, OpenRouter, Groq, API compatibili):
- POST {url}/chat/completions per eseguire un compito (brief come messaggio user);
- GET  {url}/models           per `regista probe` (`regista verifica`).

Sicurezza:
- la chiave API viene letta solo da `os.environ[chiave_env]` (se configurato e presente);
- la chiave non viene mai scritta nei log, nel registro o nei messaggi d'errore.
"""
import datetime as dt
from email.utils import parsedate_to_datetime
import json
import os
import re
import socket
import urllib.error
import urllib.request

_RX_QUOTA_DEFAULT = re.compile(
    r"insufficient_quota|insufficient[ _-]?credits|quota[ _-]?(exceeded|exhausted)"
    r"|rate[ _.-]?limit|too many requests|credit balance|limit (reached|exceeded)|\b429\b",
    re.I,
)
_RX_LOGIN_DEFAULT = re.compile(
    r"invalid[ _-]?api[ _-]?key|unauthorized|unauthenticated|authentication (failed|required|error)"
    r"|incorrect api key|missing api key|not logged in|\b401\b",
    re.I,
)
_RX_BEARER = re.compile(r"(Bearer\s+)([^\s\"',;]+)", re.I)


def _e_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _ora_utc():
    return dt.datetime.now(dt.timezone.utc)


def _iso_utc(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def _url_base(fornitore):
    url = (fornitore.get("url") or "").strip().rstrip("/")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("URL OpenAI non valido (atteso http:// o https://): %s" % (url or "<vuoto>"))
    return url


def _leggi_chiave(fornitore):
    nome_env = fornitore.get("chiave_env")
    if isinstance(nome_env, str) and nome_env.strip():
        return os.environ.get(nome_env.strip()) or None
    return None


def maschera_segreti(testo, chiave=None):
    """Rimuove eventuale chiave API o token Bearer da messaggi d'errore e log."""
    if not testo:
        return ""
    out = str(testo)
    if chiave:
        out = out.replace(chiave, "***")
    return _RX_BEARER.sub(r"\1***", out)


def _headers(fornitore, chiave=None, json_body=False):
    h = {
        "Accept": "application/json",
        "User-Agent": "claudeberg-openai-compat/1.0",
    }
    if json_body:
        h["Content-Type"] = "application/json"
    extra = fornitore.get("headers")
    if isinstance(extra, dict):
        for k, v in extra.items():
            if isinstance(k, str) and isinstance(v, str) and k.lower() != "authorization":
                h[k] = v
    if chiave:
        h["Authorization"] = "Bearer " + chiave
    return h


def _parse_retry_after(valore, adesso=None):
    """Interpreta l'header HTTP Retry-After (secondi o HTTP-date) in datetime UTC."""
    if not valore:
        return None
    s = str(valore).strip()
    if not s:
        return None
    adesso = adesso or _ora_utc()
    try:
        sec = float(s)
        if sec > 0:
            return adesso + dt.timedelta(seconds=sec)
        return None
    except ValueError:
        pass
    try:
        t = parsedate_to_datetime(s)
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        else:
            t = t.astimezone(dt.timezone.utc)
        return t if t > adesso else None
    except (TypeError, ValueError, OverflowError):
        return None


def _estrai_messaggio_errore(body):
    if not body:
        return ""
    try:
        data = json.loads(body)
    except ValueError:
        return body.strip()[:300]
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            parti = []
            for k in ("type", "code", "message"):
                val = err.get(k)
                if val is not None and str(val).strip():
                    parti.append(str(val).strip())
            if parti:
                return " - ".join(parti)[:300]
            return json.dumps(err, ensure_ascii=False)[:300]
        if isinstance(err, str) and err.strip():
            return err.strip()[:300]
        det = data.get("detail") or data.get("message")
        if isinstance(det, str) and det.strip():
            return det.strip()[:300]
    return body.strip()[:300]


def _match_pattern_fornitore(fornitore, campo, testo):
    pat = fornitore.get(campo)
    if not isinstance(pat, str) or not pat or pat == "a^":
        return False
    try:
        return bool(re.search(pat, testo, re.I))
    except re.error:
        return False


def _classifica_errore_http(code, body, headers, fornitore, chiave=None):
    """Mappa codice HTTP + corpo in (esito, dettaglio_sanificato)."""
    msg = maschera_segreti(_estrai_messaggio_errore(body), chiave)
    body_clean = maschera_segreti(body or "", chiave)
    retry_val = None
    if headers is not None:
        retry_val = headers.get("Retry-After") or headers.get("retry-after")
    retry_dt = _parse_retry_after(retry_val)
    retry_nota = (" (Retry-After: %s)" % _iso_utc(retry_dt)) if retry_dt else ""
    dettaglio = ("HTTP %s%s%s" % (code, (": " + msg) if msg else "", retry_nota)).strip()[:400]

    if code == 401:
        return "login", dettaglio
    if code in (429, 402):
        return "quota", dettaglio
    if _RX_QUOTA_DEFAULT.search(body_clean) or _match_pattern_fornitore(fornitore, "pattern_quota", body_clean):
        return "quota", dettaglio
    if code == 403 or _RX_LOGIN_DEFAULT.search(body_clean) or _match_pattern_fornitore(fornitore, "pattern_login", body_clean):
        return "login", dettaglio
    return "errore", dettaglio


def _estrai_testo_contenuto(contenuto):
    if isinstance(contenuto, str):
        return contenuto
    if isinstance(contenuto, list):
        parti = []
        for item in contenuto:
            if isinstance(item, str):
                parti.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                if item.get("type") in (None, "text", "output_text"):
                    parti.append(item["text"])
        return "\n".join(p for p in parti if p)
    return ""


def _estrai_uso(data):
    u = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(u, dict):
        return None
    p_tok = u.get("prompt_tokens")
    if p_tok is None:
        p_tok = u.get("input_tokens")
    c_tok = u.get("completion_tokens")
    if c_tok is None:
        c_tok = u.get("output_tokens")
    if not (_e_num(p_tok) or _e_num(c_tok)):
        return None
    return {
        "input": max(0, int(p_tok or 0)),
        "output": max(0, int(c_tok or 0)),
    }


def _classifica_errore_rete(exc, chiave=None):
    ragione = getattr(exc, "reason", exc)
    dett = maschera_segreti(str(ragione or exc), chiave)[:300]
    return "rete", dett or "connessione fallita"


def chiama_chat(fornitore, modello, prompt, timeout=300, system=None):
    """Esegue POST {url}/chat/completions.

    Ritorna (esito, testo, dettaglio, uso) con esito in:
    ok | quota | login | rete | errore.
    """
    chiave = _leggi_chiave(fornitore)
    try:
        base = _url_base(fornitore)
    except ValueError as e:
        return "errore", "", str(e), None

    messaggi = []
    if system:
        messaggi.append({"role": "system", "content": system})
    messaggi.append({"role": "user", "content": prompt})

    corpo = {
        "model": modello,
        "messages": messaggi,
    }
    if _e_num(fornitore.get("temperatura")):
        corpo["temperature"] = float(fornitore["temperatura"])
    if _e_num(fornitore.get("max_token")) and fornitore["max_token"] > 0:
        corpo["max_tokens"] = int(fornitore["max_token"])

    dati_req = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + "/chat/completions",
        data=dati_req,
        headers=_headers(fornitore, chiave=chiave, json_body=True),
        method="POST",
    )
    eff_timeout = fornitore.get("timeout_secondi")
    if not _e_num(eff_timeout) or eff_timeout <= 0:
        eff_timeout = timeout if (_e_num(timeout) and timeout > 0) else 300

    try:
        with urllib.request.urlopen(req, timeout=float(eff_timeout)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            resp_headers = resp.headers
    except urllib.error.HTTPError as e:
        try:
            body_err = e.read(8192).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            body_err = ""
        esito, dett = _classifica_errore_http(e.code, body_err, e.headers, fornitore, chiave=chiave)
        return esito, "", dett, None
    except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError) as e:
        esito, dett = _classifica_errore_rete(e, chiave=chiave)
        return esito, "", dett, None

    try:
        data = json.loads(raw)
    except ValueError as e:
        return "errore", "", maschera_segreti("risposta JSON non valida: %s (%s)" % (e, raw[:180]), chiave), None

    if not isinstance(data, dict):
        return "errore", "", "risposta JSON inattesa (non e' un oggetto)", None

    # Alcuni proxy (es. OpenRouter) possono restituire HTTP 200 con oggetto "error"
    if data.get("error") and not data.get("choices"):
        err_obj = data["error"]
        err_code = err_obj.get("code") if isinstance(err_obj, dict) else 500
        if not isinstance(err_code, int):
            err_code = 500
        esito, dett = _classifica_errore_http(err_code, raw[:4096], resp_headers, fornitore, chiave=chiave)
        return esito, "", dett, _estrai_uso(data)

    uso = _estrai_uso(data)
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return "errore", "", maschera_segreti("risposta senza 'choices': " + raw[:200], chiave), uso

    prima = choices[0] if isinstance(choices[0], dict) else {}
    msg = prima.get("message") if isinstance(prima.get("message"), dict) else {}
    testo = _estrai_testo_contenuto(msg.get("content"))
    if not testo and isinstance(prima.get("text"), str):
        testo = prima["text"]
    return "ok", testo, "", uso


def sonda_modelli(fornitore, timeout=20):
    """Esegue GET {url}/models per `regista probe` / `regista verifica`.

    Ritorna (esito, modelli_id, dettaglio) con esito in:
    ok | quota | login | rete | errore.
    """
    chiave = _leggi_chiave(fornitore)
    try:
        base = _url_base(fornitore)
    except ValueError as e:
        return "errore", [], str(e)

    req = urllib.request.Request(
        base + "/models",
        headers=_headers(fornitore, chiave=chiave, json_body=False),
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        try:
            body_err = e.read(8192).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            body_err = ""
        esito, dett = _classifica_errore_http(e.code, body_err, e.headers, fornitore, chiave=chiave)
        return esito, [], dett
    except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError) as e:
        esito, dett = _classifica_errore_rete(e, chiave=chiave)
        return esito, [], dett

    try:
        data = json.loads(raw)
    except ValueError as e:
        return "errore", [], maschera_segreti("risposta /models non JSON: %s" % e, chiave)

    modelli = []
    if isinstance(data, dict):
        items = data.get("data")
        if not isinstance(items, list):
            items = data.get("models")
        if isinstance(items, list):
            for el in items:
                if isinstance(el, dict):
                    mid = el.get("id") or el.get("name")
                    if isinstance(mid, str) and mid.strip():
                        modelli.append(mid.strip())
                elif isinstance(el, str) and el.strip():
                    modelli.append(el.strip())
    elif isinstance(data, list):
        for el in data:
            if isinstance(el, dict) and isinstance(el.get("id"), str):
                modelli.append(el["id"].strip())
            elif isinstance(el, str) and el.strip():
                modelli.append(el.strip())

    anteprima = ", ".join(modelli[:3]) + ("..." if len(modelli) > 3 else "")
    dettaglio = "%d modelli%s" % (len(modelli), (": " + anteprima) if anteprima else "")
    return "ok", modelli, dettaglio
