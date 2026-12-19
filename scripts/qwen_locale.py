#!/usr/bin/env python3
"""qwen-locale - aiutante locale gratuito (llama-server), per il regista e per gli operai.

Uso:
  qwen-locale "istruzioni" [--livello basso|medio|alto|massimo] [--input FILE ...] [--sistema TESTO] [--forza]
  cat file | qwen-locale "istruzioni" -          (il "-" accoda lo stdin)
  qwen-locale stato | avvia | ferma
  qwen-locale pull [<nome>] [--url URL] [--sha256 HEX] [--dest DIR]
  qwen-locale chat [--livello basso|medio|alto|massimo] [--forza] [--no-browser]
  qwen-locale recommend [--json]

Livelli: basso = senza ragionamento (rapido); medio = ragionamento breve; alto = ragionamento ampio;
massimo = ragionamento libero. I valori stanno in config.json -> "locale".
Il server parte da solo alla prima richiesta e si spegne dopo 'spegni_dopo_minuti' di inattivita'.
Due modelli, un solo server alla volta (si scambiano al volo in pochi secondi):
- piccolo ('modello'): SEMPRE disponibile, anche durante i render; si ferma solo se la RAM
  libera e' sotto 'ram_libera_min_percento' (freno d'emergenza);
- grande ('modello_grande'): per i livelli in 'livelli_grande' quando NON c'e' un render
  (processi in 'processi_bloccanti') e la RAM libera e' >= 'grande_ram_libera_min_percento';
  se il piccolo e' acceso e occupato, alto/massimo aspetta che si liberi (fino a 'attesa_occupato_minuti',
  predefinito 10 min) e poi passa al grande se le condizioni lo permettono, altrimenti usa il piccolo.
Se nemmeno il piccolo puo' partire esce con codice 75 e "OCCUPATO" (il regista passa al fornitore successivo).
La risposta esce su stdout man mano che viene generata; il ragionamento (se attivo) va su stderr.
"""
import argparse
import contextlib
import ctypes
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

# Stessa regola di regista (PLAT.cartella_script): abspath, cosi' con un'installazione a symlink
# regista viene importato dalla stessa cartella e legge lo stesso config.json.
QUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, QUI)
import _i18n as I18N  # noqa: E402
import regista as R  # noqa: E402
import _piattaforma as PLAT  # noqa: E402

t = I18N.t

OCCUPATO = 75

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORTA = 8788
DEFAULT_CARTELLA_MODELLI = "~/models"
PULL_CHUNK_SIZE = 65536
DEFAULT_MODELLO = "~/models/qwen/Qwen3.5-4B-UD-Q4_K_XL.gguf"
DEFAULT_MODELLO_GRANDE = "~/models/qwen/Qwen3.5-9B-UD-Q4_K_XL.gguf"
DEFAULT_LIVELLI = {
    "basso": {"ragionamento": False, "temperatura": 0.7, "max_token": 4096},
    "medio": {"ragionamento": True, "budget_ragionamento": 1024, "temperatura": 0.6, "max_token": 8192},
    "alto": {"ragionamento": True, "budget_ragionamento": 4096, "temperatura": 0.6, "max_token": 16384},
    "massimo": {"ragionamento": True, "budget_ragionamento": -1, "temperatura": 0.6, "max_token": 32768},
}

# Pattern di processi pesanti (es. render) che impediscono il passaggio al modello grande
DEFAULT_PROCESSI_BLOCCANTI = (
    r"[Bb]lender.* -b( |$)",
    r"remotion(\.js)? (render|still|benchmark)",
    r"@remotion/(renderer|cli).*render",
)

# Processi/script esclusi dal controllo processi_bloccanti (shell, orchestrazione, ricerca)
DEFAULT_PROCESSI_ESCLUSI = (
    "agy", "claude", "codex", "regista", "qwen-locale", "worker",
    "sh", "bash", "zsh", "fish", "cmd", "powershell", "pwsh", "conhost",
    "grep", "egrep", "fgrep", "rg", "ps", "sed", "awk", "git",
    "cat", "less", "head", "tail", "vim", "nvim", "nano",
    "regista.py", "qwen_locale.py", "pannello_server.py", "estensioni.py",
)

_ram_avviso_emesso = False


def cfg_locale():
    c = R.carica_config()
    return c, c.get("locale") or {}


def _host(L):
    h = str((L or {}).get("host") or DEFAULT_HOST).strip()
    return h or DEFAULT_HOST


def _host_url(L):
    h = _host(L)
    h_clean = h[1:-1] if (h.startswith("[") and h.endswith("]")) else h
    try:
        if ipaddress.ip_address(h_clean).is_unspecified:
            return DEFAULT_HOST
    except ValueError:
        pass
    if ":" in h and not h.startswith("["):
        return "[%s]" % h
    return h


def _porta(L):
    return int((L or {}).get("porta", DEFAULT_PORTA))


def _percorso_modello(L):
    return R.espandi(L.get("modello") or DEFAULT_MODELLO)


def _percorso_modello_grande(L):
    val = L["modello_grande"] if "modello_grande" in L else DEFAULT_MODELLO_GRANDE
    return R.espandi(val) if val else ""


def dati(c):
    base = R.cartella_dati(c)
    os.makedirs(base, mode=0o700, exist_ok=True)
    d = os.path.join(base, "locale")
    os.makedirs(d, mode=0o700, exist_ok=True)
    PLAT.chmod_privato(d, is_dir=True)
    return d


def url(L, path):
    return "http://%s:%d%s" % (_host_url(L), _porta(L), path)


def _path_api_key(c):
    return os.path.join(dati(c), "api_key")


def _leggi_api_key(c):
    if c is None:
        return ""
    try:
        with open(_path_api_key(c), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _salva_api_key(c, key):
    _scrivi_atomico(_path_api_key(c), key + "\n", mode=0o600)


def _headers_auth(c=None, extra=None):
    h = dict(extra) if extra else {}
    key = _leggi_api_key(c)
    if key:
        h["Authorization"] = "Bearer " + key
    return h


def _cmd_oscurato(cmd):
    out = []
    nascondi = False
    for arg in cmd:
        if nascondi:
            out.append("***")
            nascondi = False
        elif arg == "--api-key":
            out.append(arg)
            nascondi = True
        elif arg.startswith("--api-key="):
            out.append("--api-key=***")
        else:
            out.append(arg)
    return " ".join(out)


def _scrivi_atomico(path, testo, mode=0o600):
    PLAT.scrivi_atomico(path, testo, mode=mode)


@contextlib.contextmanager
def _lock_server(c):
    lock_path = os.path.join(dati(c), "server.lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | PLAT.O_BINARY, 0o600)
    PLAT.chmod_privato(lock_path, is_dir=False)
    with os.fdopen(fd, "a+", encoding="utf-8") as fh:
        PLAT.lock(fh)
        try:
            yield
        finally:
            PLAT.unlock(fh)


def _pid_vivo(pid):
    # Su Windows PLAT.pid_vivo non usa os.kill(pid, 0) (equivale a CTRL_C_EVENT).
    return PLAT.pid_vivo(pid)


def _e_llama_server(pid):
    if PLAT.IS_WINDOWS:
        return PLAT.nome_eseguibile_pid(pid) == "llama-server"
    try:
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return False
    if not out:
        return False
    return os.path.basename(out.split()[0]) == "llama-server"


def _termina_pid(pid, attesa=15):
    """Termina pid verificando che sia davvero llama-server, con escalation a SIGKILL."""
    if not _pid_vivo(pid):
        return "morto"
    if not _e_llama_server(pid):
        return "altro_processo"
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return "spento"
    except OSError:
        return "errore"
    t0 = time.time()
    while _pid_vivo(pid) and time.time() - t0 < attesa:
        time.sleep(0.3)
    if not _pid_vivo(pid):
        return "spento"
    if not _e_llama_server(pid):
        return "spento"
    try:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except ProcessLookupError:
        return "spento"
    except OSError:
        return "errore"
    t1 = time.time()
    while _pid_vivo(pid) and time.time() - t1 < 5:
        time.sleep(0.2)
    return "forzato" if not _pid_vivo(pid) else "bloccato"


def _rimuovi_file_server(d, pid_atteso=None):
    pidf = os.path.join(d, "server.pid")
    modf = os.path.join(d, "server.modello")
    keyf = os.path.join(d, "api_key")
    if pid_atteso is not None:
        try:
            with open(pidf, encoding="utf-8") as fh:
                if int(fh.read().strip()) != pid_atteso:
                    return
        except (OSError, ValueError):
            return
    for p in (pidf, modf, keyf):
        try:
            os.remove(p)
        except OSError:
            pass


def _server_gestito_vivo(c):
    """True se server.pid punta a un processo llama-server attivo."""
    pidf = os.path.join(dati(c), "server.pid")
    try:
        with open(pidf, encoding="utf-8") as fh:
            pid = int(fh.read().strip())
    except (OSError, ValueError):
        return False
    return _pid_vivo(pid) and _e_llama_server(pid)


def server_vivo(L, c=None):
    # /health e' esente da autenticazione in llama-server; invia comunque il token se disponibile
    try:
        req = urllib.request.Request(url(L, "/health"), headers=_headers_auth(c))
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.load(r).get("status") == "ok"
    except Exception:  # noqa: BLE001
        return False


def _verifica_auth_server(c, L):
    """Controlla se la api-key locale e' accettata dal server ('ok', 'unauthorized', 'errore')."""
    headers = _headers_auth(c)
    for ep in ("/slots", "/v1/models"):
        try:
            req = urllib.request.Request(url(L, ep), headers=headers)
            with urllib.request.urlopen(req, timeout=5):
                return "ok"
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return "unauthorized"
            if ep == "/slots" and e.code == 501:
                continue
            return "errore"
        except Exception:  # noqa: BLE001
            return "errore"
    return "errore"


def _ram_da_memory_pressure():
    return PLAT._ram_da_memory_pressure()


def _ram_da_proc_meminfo(path="/proc/meminfo"):
    return PLAT._ram_da_proc_meminfo(path)


def ram_libera_percento():
    """RAM libera in percentuale (macOS: memory_pressure; Linux: /proc/meminfo; Windows: GlobalMemoryStatusEx)."""
    return PLAT.ram_libera_percento()


def _avvisa_ram_non_determinabile():
    global _ram_avviso_emesso
    if not _ram_avviso_emesso:
        _ram_avviso_emesso = True
        sys.stderr.write(t("qwen.ram_unknown_warn"))
        sys.stderr.flush()


def _processi_bloccanti_cfg(L):
    raw = L.get("processi_bloccanti") if isinstance(L, dict) else None
    if raw is None:
        return list(DEFAULT_PROCESSI_BLOCCANTI)
    if isinstance(raw, (list, tuple)):
        return [str(p) for p in raw if isinstance(p, str) and p]
    return list(DEFAULT_PROCESSI_BLOCCANTI)


def _processi_esclusi_cfg(L):
    raw = L.get("processi_esclusi") if isinstance(L, dict) else None
    if raw is None:
        base = DEFAULT_PROCESSI_ESCLUSI
    elif isinstance(raw, (list, tuple)):
        base = raw
    else:
        base = DEFAULT_PROCESSI_ESCLUSI
    return frozenset(str(x).strip().lower() for x in base if str(x).strip())


def render_in_corso(L):
    patterns = _processi_bloccanti_cfg(L)
    if not patterns:
        return None
    esclusi = _processi_esclusi_cfg(L)
    procs = PLAT.processi_attivi()  # [(pid, comando)]: ps su POSIX, tasklist (solo nome immagine) su Windows
    if not procs:
        return None
    mio_pid = os.getpid()
    for pid, cmd in procs:
        if pid == mio_pid:
            continue
        # Windows: tasklist da' solo il nome immagine (puo' contenere spazi), non una riga di comando
        parti = [cmd] if PLAT.IS_WINDOWS else cmd.split()
        if not parti:
            continue
        exe = PLAT.stem_exe(parti[0])
        if exe in esclusi or "qwen_locale" in parti[0]:
            continue
        if exe.startswith("python") and len(parti) > 1:
            script = os.path.basename(parti[1]).lower()
            if script in esclusi or "qwen_locale" in parti[1]:
                continue
        for pat in patterns:
            try:
                if re.search(pat, cmd):
                    return cmd[:120]
            except re.error:
                continue
    return None


def modello_corrente(c):
    try:
        with open(os.path.join(dati(c), "server.modello"), encoding="utf-8") as fh:
            return fh.read().strip()
    except Exception:  # noqa: BLE001
        return ""


def server_occupato(L, c=None):
    try:
        req = urllib.request.Request(url(L, "/slots"), headers=_headers_auth(c))
        with urllib.request.urlopen(req, timeout=5) as r:
            return any(s.get("is_processing") for s in json.load(r))
    except Exception:  # noqa: BLE001
        return False


def scegli_modello(c, L, livello, forza=False):
    """Restituisce (percorso, motivo). Il grande solo per i livelli previsti, senza render e con RAM."""
    piccolo = _percorso_modello(L)
    grande = _percorso_modello_grande(L)
    corrente = modello_corrente(c) if server_vivo(L, c) else ""
    if not grande or not os.path.exists(grande):
        return piccolo, t("qwen.choose_small")
    render = render_in_corso(L)
    if livello in L.get("livelli_grande", []):
        if forza:
            return grande, t("qwen.choose_large_forced")
        if render:
            return piccolo, t("qwen.choose_small_render")
        if corrente == grande:
            return grande, t("qwen.choose_large")
        ram = ram_libera_percento()
        if ram is None:
            _avvisa_ram_non_determinabile()
            return grande, t("qwen.choose_large_ram_unknown")
        libera = ram + (L.get("ram_piccolo_percento", 22) if corrente == piccolo else 0)
        if libera >= L.get("grande_ram_libera_min_percento", 50):
            return grande, t("qwen.choose_large")
        return piccolo, t("qwen.choose_small_low_ram", free=libera, min_ram=L.get("grande_ram_libera_min_percento", 50))
    if corrente == grande and not render:
        return grande, t("qwen.choose_large_running")
    return piccolo, t("qwen.choose_small")


def _ferma_sbloccato(c, L):
    d = dati(c)
    pidf = os.path.join(d, "server.pid")
    try:
        with open(pidf, encoding="utf-8") as fh:
            pid = int(fh.read().strip())
    except (OSError, ValueError):
        return t("qwen.stop_none")
    esito = _termina_pid(pid, attesa=15)
    if esito in ("spento", "forzato", "morto", "altro_processo"):
        _rimuovi_file_server(d, pid_atteso=pid)
    if esito == "spento":
        return t("qwen.stop_ok", pid=pid)
    if esito == "forzato":
        return t("qwen.stop_forced", pid=pid)
    if esito == "morto":
        return t("qwen.stop_dead", pid=pid)
    if esito == "altro_processo":
        return t("qwen.stop_other_proc", pid=pid)
    return t("qwen.stop_failed", pid=pid)


def _ferma_e_attendi(c, L, attesa=30):
    _ferma_sbloccato(c, L)
    t0 = time.time()
    while server_vivo(L, c) and time.time() - t0 < attesa:
        time.sleep(0.5)
    return not server_vivo(L, c)


def _avvia_processo(c, L, modello, motivo, forza):
    """Avvia llama-server (da chiamare sotto _lock_server)."""
    if not forza:
        libera = ram_libera_percento()
        min_ram = L.get("ram_libera_min_percento", 0)
        if libera is None:
            _avvisa_ram_non_determinabile()
        elif libera < min_ram:
            return False, t("qwen.start_low_ram", free=libera, min_ram=min_ram)
    if not os.path.exists(modello):
        return False, t("qwen.start_model_missing", path=modello)
    d = dati(c)
    api_key = secrets.token_urlsafe(32)
    cmd = ["llama-server", "-m", modello, "--host", _host(L), "--port", str(_porta(L)),
           "-c", str(L.get("contesto", 20480)), "-np", str(L.get("paralleli", 1)),
           "--jinja", "--no-mmproj", "--api-key", api_key]
    if L.get("mtp"):
        cmd += ["--spec-type", "draft-mtp"]
    cmd += L.get("argomenti_extra", [])
    log_path = os.path.join(d, "server.log")
    try:
        fd_log = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | PLAT.O_BINARY, 0o600)
        PLAT.chmod_privato(log_path, is_dir=False)
        with os.fdopen(fd_log, "a", encoding="utf-8") as log:
            log.write("\n=== avvio %s ===\n%s\n" % (PLAT.ora_locale_str(), _cmd_oscurato(cmd)))
            log.flush()
            cmd_avvio = PLAT.prepara_comando(cmd)[0]
            p = PLAT.avvia_gruppo(cmd_avvio, stdout=log, stderr=log, stdin=subprocess.DEVNULL, staccato=True)
    except OSError as e:
        return False, t("qwen.start_launch_err", err=e)
    _salva_api_key(c, api_key)
    _scrivi_atomico(os.path.join(d, "server.pid"), str(p.pid))
    _scrivi_atomico(os.path.join(d, "server.modello"), modello)
    t0 = time.time()
    while time.time() - t0 < L.get("attesa_avvio_secondi", 240):
        if p.poll() is not None:
            _rimuovi_file_server(d, pid_atteso=p.pid)
            return False, t("qwen.start_exited", log=log_path)
        if server_vivo(L, c):
            tocca(c)
            # guardiano: avviato solo a server pronto, per evitare processi orfani
            PLAT.avvia_gruppo(
                [sys.executable, os.path.realpath(__file__), "_guardiano", str(p.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, staccato=True,
            )
            return True, t("qwen.start_ready", model=os.path.basename(modello), sec=time.time() - t0, reason=motivo)
        time.sleep(1)
    # Timeout avvio: termina il processo prima di restituire errore
    _termina_pid(p.pid, attesa=10)
    try:
        p.wait(timeout=2)
    except Exception:  # noqa: BLE001
        pass
    _rimuovi_file_server(d, pid_atteso=p.pid)
    return False, t("qwen.start_timeout")


def avvia_server(c, L, forza=False, livello="basso"):
    piccolo = _percorso_modello(L)
    grande = _percorso_modello_grande(L)
    vuole_grande = (livello in L.get("livelli_grande", [])) and bool(grande) and os.path.exists(grande)
    attesa_min = L.get("attesa_occupato_minuti", 10)
    try:
        attesa_max = max(0.0, float(attesa_min)) * 60.0
    except (TypeError, ValueError):
        attesa_max = 600.0
    inizio_attesa = None
    ultimo_avviso = 0.0

    while True:
        with _lock_server(c):
            vivo = server_vivo(L, c)
            corrente = modello_corrente(c) if vivo else ""
            if vivo:
                chiave = _leggi_api_key(c)
                auth = _verifica_auth_server(c, L)
                gestito = _server_gestito_vivo(c)

                if auth == "unauthorized":
                    if not gestito:
                        return False, t("qwen.start_unauth_external", port=_porta(L))
                    sys.stderr.write(t("qwen.start_rekey_warn"))
                    sys.stderr.flush()
                    if not _ferma_e_attendi(c, L):
                        return False, t("qwen.start_cannot_stop_prev", port=_porta(L))
                    modello, motivo = scegli_modello(c, L, livello, forza)
                    return _avvia_processo(c, L, modello, motivo, forza)

                senza_chiave = (auth == "ok" and not chiave)
                occupato = server_occupato(L, c)

                # alto/massimo non usa il 4B occupato; aspetta che si liberi e poi rivaluta il 9B
                if vuole_grande and corrente == piccolo and occupato:
                    ora = time.time()
                    if inizio_attesa is None:
                        inizio_attesa = ora
                        ultimo_avviso = ora
                        if attesa_max > 0:
                            sys.stderr.write(t(
                                "qwen.start_busy_wait",
                                small=os.path.basename(piccolo),
                                large=os.path.basename(grande),
                                mins=attesa_max / 60.0,
                            ))
                            sys.stderr.flush()
                    if ora - inizio_attesa >= attesa_max:
                        return False, t(
                            "qwen.start_busy_timeout",
                            small=os.path.basename(piccolo),
                            mins=attesa_max / 60.0,
                            large=os.path.basename(grande),
                        )
                    if ora - ultimo_avviso >= 60:
                        ultimo_avviso = ora
                        sys.stderr.write(t("qwen.start_still_waiting", elapsed=int(ora - inizio_attesa), max_s=attesa_max))
                        sys.stderr.flush()
                else:
                    modello, motivo = scegli_modello(c, L, livello, forza)
                    if senza_chiave:
                        if gestito and not occupato:
                            sys.stderr.write(t("qwen.start_restart_auth"))
                            sys.stderr.flush()
                            if not _ferma_e_attendi(c, L):
                                return False, t("qwen.start_cannot_stop_prev", port=_porta(L))
                            return _avvia_processo(c, L, modello, motivo, forza)
                        sys.stderr.write(t("qwen.start_noauth_warn"))
                        sys.stderr.flush()
                    if corrente == modello or (not corrente and not gestito):
                        tocca(c)
                        extra = "; " + motivo if ":" in motivo else ""
                        return True, t("qwen.start_already_on", model=os.path.basename(corrente or modello), extra=extra)
                    if occupato:
                        # Percorso basso/medio (o grande gia' acceso e occupato): invariato
                        tocca(c)
                        return True, t("qwen.start_already_on", model=os.path.basename(corrente or modello), extra="")
                    if not gestito:
                        tocca(c)
                        return True, t("qwen.start_already_external", model=os.path.basename(modello))
                    if not _ferma_e_attendi(c, L):
                        return False, t("qwen.start_cannot_stop_prev", port=_porta(L))
                    return _avvia_processo(c, L, modello, motivo, forza)
            else:
                modello, motivo = scegli_modello(c, L, livello, forza)
                return _avvia_processo(c, L, modello, motivo, forza)
        time.sleep(5)


def tocca(c, percorso=None):
    path = percorso or os.path.join(dati(c), "ultimo_uso")
    _scrivi_atomico(path, str(time.time()))


def ferma(c, L):
    with _lock_server(c):
        return _ferma_sbloccato(c, L)


def guardiano(pid):
    c, L = cfg_locale()
    limite = L.get("spegni_dopo_minuti", 15) * 60
    d = dati(c)
    f = os.path.join(d, "ultimo_uso")
    ultimo_task = None  # ogni richiesta (anche dalla chat nel browser) cambia id_task
    while True:
        time.sleep(30)
        if not _pid_vivo(pid) or not _e_llama_server(pid):
            return
        try:
            with open(f, encoding="utf-8") as fh:
                ultimo = float(fh.read().strip())
        except Exception:  # noqa: BLE001
            ultimo = time.time()
        attivi = False
        try:
            req = urllib.request.Request(url(L, "/slots"), headers=_headers_auth(c))
            with urllib.request.urlopen(req, timeout=5) as r:
                slots = json.load(r)
            attivi = any(s.get("is_processing") for s in slots)
            task = tuple(s.get("id_task") for s in slots)
            if ultimo_task is not None and task != ultimo_task:
                ultimo = time.time()
                _scrivi_atomico(f, str(ultimo))
            ultimo_task = task
        except Exception:  # noqa: BLE001
            pass
        if not attivi and time.time() - ultimo > limite:
            with _lock_server(c):
                # Ricontrolla sotto lock: una richiesta appena entrata aggiorna ultimo_uso
                try:
                    with open(f, encoding="utf-8") as fh:
                        ultimo = float(fh.read().strip())
                except Exception:  # noqa: BLE001
                    pass
                if not server_occupato(L, c) and time.time() - ultimo > limite:
                    if _e_llama_server(pid):
                        _termina_pid(pid, attesa=15)
                        _rimuovi_file_server(d, pid_atteso=pid)
                    return


def _stima_token_prompt(L, msgs, c=None):
    """Stima i token del prompt usando /tokenize del server locale con fallback prudente."""
    testo = "\n".join(m.get("content", "") for m in msgs)
    try:
        req = urllib.request.Request(
            url(L, "/tokenize"),
            data=json.dumps({"content": testo}).encode("utf-8"),
            headers=_headers_auth(c, {"Content-Type": "application/json"}),
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            toks = json.load(r).get("tokens")
            if isinstance(toks, list):
                return len(toks) + 64  # margine per il template chat
    except Exception:  # noqa: BLE001
        pass
    return max(1, len(testo) // 3) + 64


def chiedi(c, L, testo, livello, sistema, uso_out=None):
    livelli = L.get("livelli") or DEFAULT_LIVELLI
    lv = livelli.get(livello) or livelli.get("basso") or DEFAULT_LIVELLI["basso"]
    msgs = []
    base = t("worker.local_system_base", _lang=I18N.lingua_operai(c))
    base += "\n" + t("worker.local_language_rule", _lang=I18N.lingua_operai(c))
    msgs.append({"role": "system", "content": base + ("\n\n" + sistema if sistema else "")})
    msgs.append({"role": "user", "content": testo})
    contesto = int(L.get("contesto", 20480))
    richiesti = int(lv.get("max_token", 8192))
    prompt_tok = _stima_token_prompt(L, msgs, c=c)
    max_tok = min(richiesti, max(1, contesto - prompt_tok))
    corpo = {"messages": msgs, "stream": True, "stream_options": {"include_usage": True},
             "temperature": lv.get("temperatura", 0.6),
             "max_tokens": max_tok,
             "chat_template_kwargs": {"enable_thinking": bool(lv.get("ragionamento"))}}
    if lv.get("ragionamento") and lv.get("budget_ragionamento") is not None:
        corpo["thinking_budget_tokens"] = lv["budget_ragionamento"]
        corpo["reasoning_budget"] = lv["budget_ragionamento"]
    req = urllib.request.Request(
        url(L, "/v1/chat/completions"),
        data=json.dumps(corpo).encode("utf-8"),
        headers=_headers_auth(c, {"Content-Type": "application/json"}),
    )
    path_uso = os.path.join(dati(c), "ultimo_uso")
    tocca(c, path_uso)
    ultimo_tocco = time.time()
    risposta = []
    uso = {}
    try:
        with urllib.request.urlopen(req, timeout=L.get("timeout_richiesta_secondi", 3600)) as r:
            for riga in r:
                riga = riga.decode("utf-8", "replace").strip()
                if not riga.startswith("data:"):
                    continue
                dato = riga[5:].strip()
                if dato == "[DONE]":
                    break
                try:
                    ev = json.loads(dato)
                except ValueError:
                    continue
                if ev.get("usage"):
                    uso = ev["usage"]
                if not ev.get("choices"):
                    continue
                delta = ev["choices"][0].get("delta", {})
                if delta.get("reasoning_content"):
                    sys.stderr.write(delta["reasoning_content"])
                    sys.stderr.flush()
                if delta.get("content"):
                    risposta.append(delta["content"])
                    sys.stdout.write(delta["content"])
                    sys.stdout.flush()
                ora = time.time()
                if ora - ultimo_tocco >= 15:
                    tocca(c, path_uso)
                    ultimo_tocco = ora
    finally:
        tocca(c, path_uso)
    sys.stdout.write("\n")
    if uso:
        if isinstance(uso_out, dict):
            uso_out.update(uso)
        sys.stderr.write("\n[uso] input=%s output=%s\n" % (uso.get("prompt_tokens", 0), uso.get("completion_tokens", 0)))
    return "".join(risposta)


# ---------------------------------------------------------------- pull / chat / recommend
class _HttpOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Accetta solo redirect http/https (mai file:// o altri schemi)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        scheme = urllib.parse.urlparse(newurl).scheme.lower()
        if scheme not in ("http", "https"):
            raise urllib.error.URLError(t("qwen.pull_redirect_disallowed", scheme=scheme))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(PULL_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _formatta_dimensione(n):
    val = float(max(0, n))
    for unita in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unita == "TB":
            return ("%d B" % int(val)) if unita == "B" else ("%.1f %s" % (val, unita))
        val /= 1024.0
    return "%.1f TB" % val


def _stampa_progresso(scaricati, totale, finale=False):
    if totale and totale > 0:
        pct = min(100.0, 100.0 * scaricati / totale)
        barre = int(pct // 5)
        barra = "#" * barre + "-" * (20 - barre)
        riga = "[pull] [%s] %5.1f%% (%s / %s)" % (
            barra, pct, _formatta_dimensione(scaricati), _formatta_dimensione(totale),
        )
    else:
        riga = "[pull] %s" % _formatta_dimensione(scaricati)
    if finale:
        sys.stderr.write("\r" + riga + "\n")
    elif sys.stderr.isatty():
        sys.stderr.write("\r" + riga)
    else:
        sys.stderr.write(riga + "\n")
    sys.stderr.flush()


def _cartella_modelli_default(L):
    raw = (L or {}).get("cartella_modelli") or DEFAULT_CARTELLA_MODELLI
    return os.path.abspath(PLAT.espandi(str(raw)))


def _cartella_esistente_per_disk_usage(path):
    cur = os.path.abspath(path)
    while not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def _parse_content_range(val):
    """Estrae (start, end, total) da header Content-Range 'bytes S-E/T', oppure (None, None, None)."""
    if not val:
        return None, None, None
    m = re.match(r"^\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*$", str(val), re.IGNORECASE)
    if not m:
        return None, None, None
    start = int(m.group(1))
    end = int(m.group(2))
    tot = int(m.group(3)) if m.group(3).isdigit() else None
    return start, end, tot


def _estrai_nome_file_pull(nome, voce, parsed_url):
    cand = None
    if isinstance(voce, dict):
        for k in ("file", "filename", "nome_file"):
            if voce.get(k):
                cand = str(voce[k]).strip()
                break
    if not cand:
        path_dec = urllib.parse.unquote(parsed_url.path or "").rstrip("/")
        url_base = os.path.basename(path_dec)
        if url_base:
            cand = url_base
    if not cand and nome:
        cand = str(nome).strip()
        if cand and "." not in cand:
            cand += ".gguf"
    if not cand:
        return None
    if cand in (".", "..") or "/" in cand or "\\" in cand or "\x00" in cand:
        return None
    return cand


def _promuovi_modello(part_path, final_path, digest):
    PLAT.replace_atomico(part_path, final_path)
    if not PLAT.IS_WINDOWS:
        try:
            os.chmod(final_path, 0o644)
        except OSError:
            pass
    sha_path = final_path + ".sha256"
    PLAT.scrivi_atomico(sha_path, "%s  %s\n" % (digest, os.path.basename(final_path)), mode=0o644)
    return sha_path


def pull_modello(L, nome=None, src_url=None, expected_sha256=None, dest_dir=None, timeout=60):
    """Scarica un modello GGUF con ripresa Range da .part, controllo spazio disco e verifica SHA-256.

    Se la verifica SHA-256 fallisce, non crea il file finale, rimuove il file .part corrotto e ritorna (False, errore).
    Non esegue mai il file scaricato.
    """
    L = L or {}
    catalogo = L.get("modelli") if isinstance(L.get("modelli"), dict) else {}
    voce = catalogo.get(nome) if (nome and nome in catalogo) else None
    if voce is not None and not isinstance(voce, dict):
        return False, t("qwen.pull_invalid_catalog_entry", name=nome)

    if nome and voce is None and not src_url:
        return False, t("qwen.pull_model_unknown", name=nome)

    url_finale = (src_url or (voce.get("url") if voce else "") or "").strip()
    sha_raw = (expected_sha256 or (voce.get("sha256") if voce else "") or "").strip()
    if not url_finale:
        return False, t("qwen.pull_need_url")
    if not sha_raw:
        return False, t("qwen.pull_need_sha")

    parsed = urllib.parse.urlparse(url_finale)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False, t("qwen.pull_bad_url", url=url_finale)

    sha_norm = sha_raw.lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha_norm):
        return False, t("qwen.pull_bad_sha")

    dest_path = os.path.abspath(PLAT.espandi(dest_dir)) if dest_dir else _cartella_modelli_default(L)
    filename = _estrai_nome_file_pull(nome, voce, parsed)
    if not filename:
        return False, t("qwen.pull_bad_filename")

    final_path = os.path.abspath(os.path.join(dest_path, filename))
    try:
        if os.path.commonpath([dest_path, final_path]) != dest_path:
            return False, t("qwen.pull_dest_outside")
    except ValueError:
        return False, t("qwen.pull_dest_invalid")

    part_path = final_path + ".part"
    sha_path = final_path + ".sha256"

    if os.path.exists(final_path):
        if not os.path.isfile(final_path):
            return False, t("qwen.pull_dest_not_file", path=final_path)
        esistente = _sha256_file(final_path)
        if hmac.compare_digest(esistente, sha_norm):
            PLAT.scrivi_atomico(sha_path, "%s  %s\n" % (esistente, os.path.basename(final_path)), mode=0o644)
            return True, t("qwen.pull_already_verified", path=final_path)
        return False, t("qwen.pull_sha_conflict", path=final_path)

    # Controllo preliminare spazio su disco prima di creare cartelle o aprire connessioni
    check_dir = _cartella_esistente_per_disk_usage(dest_path)
    try:
        disk = shutil.disk_usage(check_dir)
    except OSError as e:
        return False, t("qwen.pull_disk_check_err", dir=check_dir, err=e)

    offset = 0
    if os.path.isfile(part_path):
        try:
            offset = os.path.getsize(part_path)
        except OSError:
            offset = 0

    expected_size = None
    if isinstance(voce, dict):
        for k in ("dimensione_byte", "size_bytes"):
            if voce.get(k) is not None:
                try:
                    expected_size = int(voce[k])
                except (TypeError, ValueError):
                    expected_size = None
                break

    if disk.free <= 0:
        return False, t("qwen.pull_disk_zero", dir=check_dir)
    if expected_size is not None and expected_size > offset and disk.free < (expected_size - offset):
        return False, t(
            "qwen.pull_disk_low",
            need=_formatta_dimensione(expected_size - offset),
            avail=_formatta_dimensione(disk.free),
        )

    os.makedirs(dest_path, exist_ok=True)
    opener = urllib.request.build_opener(_HttpOnlyRedirectHandler())

    # Scarica (eventuale retry senza Range se 416 con .part non valido)
    for tentativo in range(2):
        headers = {"User-Agent": "claudeberg-local-pull/1"}
        if offset > 0:
            headers["Range"] = "bytes=%d-" % offset
        req = urllib.request.Request(url_finale, headers=headers)
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code == 416 and offset > 0 and tentativo == 0 and os.path.isfile(part_path):
                # Il file .part potrebbe essere gia' completo oppure oltre la dimensione remota
                digest_part = _sha256_file(part_path)
                if hmac.compare_digest(digest_part, sha_norm):
                    _promuovi_modello(part_path, final_path, digest_part)
                    return True, final_path
                offset = 0
                continue
            return False, t("qwen.pull_http_err", code=e.code, url=url_finale)
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as e:
            return False, t("qwen.pull_net_err", url=url_finale, err=e)

        with resp:
            status = getattr(resp, "status", 200)
            cl_hdr = resp.headers.get("Content-Length")
            try:
                content_len = int(cl_hdr) if cl_hdr is not None else None
            except ValueError:
                content_len = None

            if offset > 0 and status == 206:
                cr_start, _cr_end, cr_total = _parse_content_range(resp.headers.get("Content-Range"))
                if cr_start is not None and cr_start != offset:
                    offset = 0
                    mode = "wb"
                    totale = cr_total if cr_total is not None else content_len
                    rimanenti = content_len
                else:
                    mode = "ab"
                    totale = cr_total if cr_total is not None else (
                        (offset + content_len) if content_len is not None else None
                    )
                    rimanenti = content_len if content_len is not None else (
                        (totale - offset) if totale is not None else None
                    )
            else:
                offset = 0
                mode = "wb"
                totale = content_len
                rimanenti = content_len

            try:
                disk_now = shutil.disk_usage(dest_path)
            except OSError as e:
                return False, t("qwen.pull_disk_verify_err", err=e)
            if rimanenti is not None and disk_now.free < rimanenti:
                return False, t(
                    "qwen.pull_disk_low",
                    need=_formatta_dimensione(rimanenti),
                    avail=_formatta_dimensione(disk_now.free),
                )

            scaricati = offset
            ultimo_stampa = 0.0
            try:
                with open(part_path, mode) as fh:
                    while True:
                        blocco = resp.read(PULL_CHUNK_SIZE)
                        if not blocco:
                            break
                        fh.write(blocco)
                        scaricati += len(blocco)
                        ora = time.monotonic()
                        if ora - ultimo_stampa >= 0.2:
                            _stampa_progresso(scaricati, totale, finale=False)
                            ultimo_stampa = ora
                    fh.flush()
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as e:
                return False, t("qwen.pull_interrupted", err=e)
            _stampa_progresso(scaricati, totale, finale=True)
        break

    digest = _sha256_file(part_path)
    if not hmac.compare_digest(digest, sha_norm):
        try:
            os.remove(part_path)
        except OSError:
            pass
        return False, t("qwen.pull_sha_mismatch", exp=sha_norm, got=digest)

    _promuovi_modello(part_path, final_path, digest)
    return True, final_path


def _copia_appunti_mac(testo):
    """Copia testo negli appunti macOS con pbcopy (mai stampato). True se riuscito."""
    if sys.platform != "darwin":
        return False
    try:
        r = subprocess.run(["pbcopy"], input=testo, text=True, timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def apri_chat(c, L, livello="basso", forza=False, apri_browser=True, copia_chiave=False):
    """Avvia il server se spento e apre la chat web di llama-server nel browser predefinito."""
    ok, msg = avvia_server(c, L, forza=forza, livello=livello)
    if not ok:
        return False, msg
    chat_url = url(L, "/")
    sys.stderr.write("[locale] %s\n" % msg)
    key_path = _path_api_key(c)
    if os.path.isfile(key_path):
        sys.stderr.write(t("qwen.chat_apikey_hint", path=key_path))
        if copia_chiave:
            try:
                with open(key_path, encoding="utf-8") as fk:
                    chiave = fk.read().strip()
            except OSError:
                chiave = ""
            if chiave and _copia_appunti_mac(chiave):
                sys.stderr.write(t("qwen.chat_key_copied"))
            else:
                sys.stderr.write(t("qwen.chat_key_copy_failed"))
        elif sys.platform == "darwin":
            sys.stderr.write(t("qwen.chat_key_copy_tip"))
    sys.stderr.flush()
    if apri_browser:
        try:
            aperto = webbrowser.open(chat_url)
            if not aperto:
                sys.stderr.write(t("qwen.chat_browser_failed"))
                sys.stderr.flush()
        except Exception as e:  # noqa: BLE001
            sys.stderr.write(t("qwen.chat_browser_err", err=e))
            sys.stderr.flush()
    return True, chat_url


def _ram_totale_da_windows():
    k32 = PLAT._kernel32()
    if k32 is None:
        return None
    try:
        st = PLAT._MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(PLAT._MEMORYSTATUSEX)
        if k32.GlobalMemoryStatusEx(ctypes.byref(st)) and st.ullTotalPhys:
            return st.ullTotalPhys / (1024.0 ** 3)
    except Exception:  # noqa: BLE001
        pass
    return None


def _ram_totale_da_macos():
    try:
        out = subprocess.run(
            ["sysctl", "-n", "hw.memsize"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        ).stdout.strip()
        if out.isdigit():
            return int(out) / (1024.0 ** 3)
    except Exception:  # noqa: BLE001
        pass
    return None


def _ram_totale_da_proc_meminfo(path="/proc/meminfo"):
    try:
        with open(path, encoding="utf-8") as fh:
            for riga in fh:
                if riga.startswith("MemTotal:"):
                    parti = riga.split()
                    if len(parti) >= 2 and parti[1].isdigit():
                        return int(parti[1]) / (1024.0 * 1024.0)
    except Exception:  # noqa: BLE001
        pass
    return None


def ram_totale_gb():
    """RAM fisica totale del sistema in GiB (float), oppure None se non determinabile."""
    plat_fn = getattr(PLAT, "ram_totale_gb", None)
    if callable(plat_fn):
        val = plat_fn()
        if val is not None:
            return float(val)
    if PLAT.IS_WINDOWS or sys.platform == "win32":
        return _ram_totale_da_windows()
    if sys.platform == "darwin":
        val = _ram_totale_da_macos()
        if val is not None:
            return val
    elif sys.platform.startswith("linux"):
        val = _ram_totale_da_proc_meminfo()
        if val is not None:
            return val
    else:
        for fn in (_ram_totale_da_proc_meminfo, _ram_totale_da_macos):
            val = fn()
            if val is not None:
                return val
    if hasattr(os, "sysconf"):
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if isinstance(pages, int) and isinstance(page_size, int) and pages > 0 and page_size > 0:
                return (pages * page_size) / (1024.0 ** 3)
        except (ValueError, OSError):
            pass
    return None


def rileva_gpu():
    """Rilevamento GPU best-effort (NVIDIA via nvidia-smi, Apple Silicon Metal, AMD ROCm)."""
    nvidia = PLAT.trova_comando("nvidia-smi")
    if nvidia:
        try:
            r = subprocess.run(
                [nvidia, "--query-gpu=name,memory.total", "--format=csv,noheader"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            righe = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
            if r.returncode == 0 and righe:
                return {"presente": True, "tipo": "cuda", "dettaglio": "; ".join(righe)}
        except Exception:  # noqa: BLE001
            pass

    if sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64"):
        brand = "Apple Silicon"
        try:
            out = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            ).stdout.strip()
            if out:
                brand = out
        except Exception:  # noqa: BLE001
            pass
        return {"presente": True, "tipo": "metal", "dettaglio": "%s (unified memory / Metal)" % brand}

    rocm = PLAT.trova_comando("rocm-smi")
    if rocm:
        return {"presente": True, "tipo": "rocm", "dettaglio": "AMD ROCm GPU detected"}

    return {"presente": False, "tipo": "cpu", "dettaglio": t("qwen.gpu_none")}


def raccomanda_modello(ram_gb=None, gpu=None):
    """Propone la taglia di modello GGUF in base alla RAM totale (tabella prudente) e alla GPU."""
    if ram_gb is None:
        ram_gb = ram_totale_gb()
    if gpu is None:
        gpu = rileva_gpu()

    if ram_gb is None:
        fascia = t("qwen.rec_tier_unknown")
        taglia = "1-4B Q4"
        quant = "Q4_K_M / Q4_K_XL"
        strategia = t("qwen.rec_strat_unknown")
    elif ram_gb < 12.0:
        fascia = "<=8 GB"
        taglia = "1-4B Q4"
        quant = "Q4_K_M / Q4_K_XL"
        strategia = t("qwen.rec_strat_8")
    elif ram_gb < 24.0:
        fascia = "16 GB"
        taglia = "4-9B Q4"
        quant = "Q4_K_M / Q4_K_XL"
        strategia = t("qwen.rec_strat_16")
    elif ram_gb < 48.0:
        fascia = "32 GB"
        taglia = t("qwen.rec_size_32")
        quant = "Q4_K_M / Q4_K_XL"
        strategia = t("qwen.rec_strat_32")
    else:
        fascia = "64+ GB"
        taglia = "30B Q4"
        quant = "Q4_K_M / Q4_K_XL"
        strategia = t("qwen.rec_strat_64")

    return {
        "ram_totale_gb": round(ram_gb, 1) if ram_gb is not None else None,
        "fascia_ram": fascia,
        "taglia": taglia,
        "quantizzazione": quant,
        "strategia": strategia,
        "gpu": gpu,
        "nota": t("qwen.rec_note"),
    }


def _formatta_raccomandazione(rec):
    ram_str = ("%.1f GB" % rec["ram_totale_gb"]) if rec["ram_totale_gb"] is not None else t("common.na")
    gpu = rec.get("gpu") or {}
    gpu_str = gpu.get("dettaglio") or (gpu.get("tipo", "gpu") if gpu.get("presente") else t("common.none"))
    return t(
        "qwen.rec_fmt",
        ram=ram_str,
        tier=rec["fascia_ram"],
        gpu=gpu_str,
        size=rec["taglia"],
        quant=rec["quantizzazione"],
        strat=rec["strategia"],
        note=rec["nota"],
    )


def main(argv=None):
    PLAT.console_utf8()
    I18N.carica_lingua_config()
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] in ("-h", "--help"):
        print(t("qwen.doc"))
        return 0
    c, L = cfg_locale()
    livelli_validi = list(L.get("livelli", {}).keys()) or ["basso", "medio", "alto", "massimo"]

    if a[0] == "_guardiano":
        p = argparse.ArgumentParser(prog="qwen-locale _guardiano")
        p.add_argument("pid", type=int)
        ns = p.parse_args(a[1:])
        guardiano(ns.pid)
        return 0

    if a[0] in ("stato", "status"):
        argparse.ArgumentParser(prog="qwen-locale status").parse_args(a[1:])
        vivo = server_vivo(L, c)
        ram = ram_libera_percento()
        ram_str = ("%d%%" % ram) if ram is not None else t("common.na")
        print(t(
            "qwen.status_line",
            state=t("qwen.status_on") if vivo else t("qwen.status_off"),
            model=os.path.basename(modello_corrente(c) if vivo else _percorso_modello(L)),
            ram=ram_str,
            render=render_in_corso(L) or t("common.none"),
        ))
        return 0

    if a[0] in ("avvia", "start"):
        p = argparse.ArgumentParser(prog="qwen-locale start")
        p.add_argument("--level", "--livello", dest="livello", choices=livelli_validi, default="basso")
        p.add_argument("--force", "--forza", dest="forza", action="store_true")
        ns = p.parse_args(a[1:])
        ok, msg = avvia_server(c, L, forza=ns.forza, livello=ns.livello)
        print(("OK " if ok else "OCCUPATO ") + msg)
        return 0 if ok else OCCUPATO

    if a[0] in ("ferma", "stop"):
        argparse.ArgumentParser(prog="qwen-locale stop").parse_args(a[1:])
        print(ferma(c, L))
        return 0

    if a[0] == "pull":
        p = argparse.ArgumentParser(prog="qwen-locale pull")
        p.add_argument("nome", nargs="?", default=None, help=t("qwen.help_pull_name"))
        p.add_argument("--url", dest="url", default=None, help=t("qwen.help_pull_url"))
        p.add_argument("--sha256", dest="sha256", default=None, help=t("qwen.help_pull_sha"))
        p.add_argument("--dest", dest="dest", default=None, help=t("qwen.help_pull_dest"))
        ns = p.parse_args(a[1:])
        ok, msg = pull_modello(L, nome=ns.nome, src_url=ns.url, expected_sha256=ns.sha256, dest_dir=ns.dest)
        if not ok:
            print(t("qwen.pull_err_prefix", msg=msg), file=sys.stderr)
            return 1
        print(msg)
        return 0

    if a[0] == "chat":
        p = argparse.ArgumentParser(prog="qwen-locale chat")
        p.add_argument("--level", "--livello", dest="livello", choices=livelli_validi, default="basso")
        p.add_argument("--force", "--forza", dest="forza", action="store_true")
        p.add_argument("--no-browser", action="store_true", help=t("qwen.help_chat_nobrowser"))
        p.add_argument("--copy-key", "--copia-chiave", dest="copia_chiave", action="store_true",
                       help=t("qwen.help_chat_copykey"))
        ns = p.parse_args(a[1:])
        ok, res = apri_chat(c, L, livello=ns.livello, forza=ns.forza, apri_browser=not ns.no_browser,
                            copia_chiave=ns.copia_chiave)
        if not ok:
            print("OCCUPATO: " + res, file=sys.stderr)
            return OCCUPATO
        print(res)
        return 0

    if a[0] == "recommend":
        p = argparse.ArgumentParser(prog="qwen-locale recommend")
        p.add_argument("--json", action="store_true", help=t("qwen.help_rec_json"))
        ns = p.parse_args(a[1:])
        rec = raccomanda_modello()
        if ns.json:
            print(json.dumps(rec, ensure_ascii=False, indent=2))
        else:
            print(_formatta_raccomandazione(rec))
        return 0

    p = argparse.ArgumentParser(prog="qwen-locale", add_help=True)
    p.add_argument("testo", help=t("qwen.help_prompt"))
    p.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    p.add_argument("--level", "--livello", dest="livello", choices=livelli_validi, default="basso")
    p.add_argument("--system", "--sistema", dest="sistema", default=None)
    p.add_argument("--input", dest="inputs", action="extend", nargs="+", default=[])
    p.add_argument("--force", "--forza", dest="forza", action="store_true")
    p.add_argument("--category", "--categoria", dest="categoria", default="diretta")
    ns = p.parse_args(a)

    testo = ns.testo
    stdin = False
    if testo == "-":
        testo = ""
        stdin = True
    for ex in ns.extra:
        if ex == "-":
            stdin = True
        else:
            p.error(t("qwen.unexpected_arg", arg=ex))
    files = []
    for f in ns.inputs:
        if f == "-":
            stdin = True
        else:
            files.append(f)

    if stdin:
        dati_stdin = sys.stdin.read()
        testo = (testo + "\n\n" + dati_stdin) if testo else dati_stdin
    for f in files:
        try:
            with open(R.espandi(f), encoding="utf-8", errors="replace") as fh:
                contenuto = fh.read()
        except OSError as e:
            print(t("qwen.file_read_err", path=f, err=e), file=sys.stderr)
            return 2
        testo += "\n\n--- FILE %s ---\n%s" % (f, contenuto)

    ok, msg = avvia_server(c, L, forza=ns.forza, livello=ns.livello)
    sys.stderr.write("[locale] %s\n" % msg)
    if not ok:
        print("OCCUPATO: " + msg, file=sys.stderr)
        return OCCUPATO
    t0 = time.time()
    uso_raw = {}
    esito = "ok"
    dett = ""
    try:
        chiedi(c, L, testo, ns.livello, ns.sistema, uso_out=uso_raw)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as e:
        esito = "errore"
        dett = str(e)[:200]
        print(t("qwen.server_err", err=e), file=sys.stderr)
    durata_s = round(time.time() - t0, 1)
    uso = None
    if isinstance(uso_raw, dict):
        inp = uso_raw.get("prompt_tokens") or uso_raw.get("input") or 0
        out = uso_raw.get("completion_tokens") or uso_raw.get("output") or 0
        if inp or out:
            uso = {"input": inp, "output": out}
    mod_nome = os.path.basename(modello_corrente(c) or _percorso_modello(L))
    R.registra(c, {
        "id": "qwen-" + R.nuovo_id() if hasattr(R, "nuovo_id") else ("qwen-%d" % int(t0 * 1000)),
        "fornitore": "locale-qwen",
        "modello": mod_nome,
        "livello": ns.livello,
        "esito": esito,
        "durata_s": durata_s,
        "uso": uso,
        "categoria": ns.categoria,
        "diretta": True,
        "compito": testo[:140],
        "dettaglio": dett,
    })
    return 0 if esito == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
