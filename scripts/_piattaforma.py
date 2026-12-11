"""Livello di astrazione multipiattaforma (POSIX + Windows nativo), sola libreria standard Python >= 3.10.

Isola tutte le primitive dipendenti dal sistema operativo usate da regista.py, estensioni.py,
qwen_locale.py e ping_modelli.py:
- console_utf8(): forza UTF-8 su stdin/stdout/stderr su Windows;
- lock(fh) / unlock(fh) / lock_file(path): lock esclusivo via fcntl (POSIX) o msvcrt.locking (Windows, con retry);
- scrivi_atomico(path, testo) / replace_atomico(src, dst): scrittura UTF-8 con newline LF e retry su PermissionError Windows;
- chmod_privato(path) / assicura_dir_privata(path) / umask_privato(): permessi 0600/0700 su POSIX, best-effort su Windows;
- pid_vivo(pid): mai os.kill(pid, 0) su Windows (usa OpenProcess/GetExitCodeProcess via ctypes, fallback tasklist);
- avvia_gruppo(cmd, **kw) / termina_albero(proc) / chiudi_gruppo(proc): isolamento processo e kill dell'intero albero;
- cpu_gruppo(proc): somma %CPU su POSIX (ps), best-effort via Job Object / GetProcessTimes su Windows o None;
- ram_libera_percento(): memory_pressure (macOS), /proc/meminfo (Linux), GlobalMemoryStatusEx (Windows);
- processi_attivi(nomi) / nome_eseguibile_pid(pid): ps su POSIX, tasklist /fo csv / QueryFullProcessImageNameW su Windows;
- trova_comando(nome) / prepara_comando(argv) / stem_exe(token): risoluzione .cmd/.bat/.exe/.ps1, quoting cmd /c e
  offload su file temporaneo se la riga di comando Windows supera ~8000 caratteri o contiene newline verso .cmd/.bat;
- ora_locale_str() / home() / espandi(path): data locale senza %F/%T e home con USERPROFILE su Windows.
"""
from contextlib import contextmanager
import csv
import ctypes
import errno
import io
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

IS_WINDOWS = (os.name == "nt")
O_BINARY = getattr(os, "O_BINARY", 0)

if not IS_WINDOWS:
    try:
        import fcntl
    except ImportError:  # pragma: no cover
        fcntl = None
    msvcrt = None
else:  # pragma: no cover
    fcntl = None
    import msvcrt

# Costanti Win32
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_WIN_EXTS = (".exe", ".cmd", ".bat", ".com", ".ps1")
_CMD_BATCH_EXTS = (".cmd", ".bat")
_WIN_MAX_CMD_LEN = 8000
_WIN_USER_SID = None

# Strutture ctypes Win32 (indipendenti da ctypes.wintypes cosi' importabili anche su POSIX nei test)
_DWORD = ctypes.c_uint32


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", _DWORD), ("dwHighDateTime", _DWORD)]


class _LARGE_INTEGER(ctypes.Structure):
    _fields_ = [("QuadPart", ctypes.c_longlong)]


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", _LARGE_INTEGER),
        ("TotalKernelTime", _LARGE_INTEGER),
        ("ThisPeriodTotalUserTime", _LARGE_INTEGER),
        ("ThisPeriodTotalKernelTime", _LARGE_INTEGER),
        ("TotalPageFaultCount", _DWORD),
        ("TotalProcesses", _DWORD),
        ("ActiveProcesses", _DWORD),
        ("TotalTerminatedProcesses", _DWORD),
    ]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", _DWORD),
        ("dwMemoryLoad", _DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _kernel32():
    win_dll = getattr(ctypes, "WinDLL", None)
    if win_dll is None:
        return None
    try:
        return win_dll("kernel32", use_last_error=True)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- console, tempo, home
def console_utf8():
    """Riconfigura stdin/stdout/stderr in UTF-8 su Windows (no-op sicuro altrove)."""
    if not IS_WINDOWS:
        return
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError, AttributeError):
                pass


def ora_locale_str(ts=None):
    """Data e ora locali in formato 'YYYY-MM-DD HH:MM:SS' (compatibile con MSVC CRT, senza %F/%T)."""
    tm = time.localtime(ts) if ts is not None else time.localtime()
    return time.strftime("%Y-%m-%d %H:%M:%S", tm)


def home():
    """Directory home utente: rispetta USERPROFILE su Windows e HOME su POSIX."""
    if IS_WINDOWS:
        prof = os.environ.get("USERPROFILE")
        if prof:
            return prof
        hd, hp = os.environ.get("HOMEDRIVE"), os.environ.get("HOMEPATH")
        if hd and hp:
            return os.path.join(hd, hp)
        env_home = os.environ.get("HOME")
        if env_home:
            return env_home
    else:
        env_home = os.environ.get("HOME")
        if env_home:
            return env_home
    return os.path.expanduser("~")


def cartella_script(file):
    """Cartella degli script come l'ha invocata l'utente: abspath, NON realpath.

    Con un'installazione a symlink (es. ~/.claude/skills/<skill>/scripts -> repo/scripts) la
    radice resta quella dell'installazione, cosi' regista e qwen-locale leggono lo stesso config.json.
    """
    return os.path.dirname(os.path.abspath(file))


def radice_skill(file):
    """Radice della skill (genitore della cartella degli script), con la stessa regola di cartella_script."""
    return os.path.dirname(cartella_script(file))


def percorso_config(file):
    """Config attivo: REGISTA_CONFIG se impostata, altrimenti <radice_skill>/config.json."""
    return os.environ.get("REGISTA_CONFIG") or os.path.join(radice_skill(file), "config.json")


def espandi(path):
    """Espande variabili d'ambiente e '~' (usando home() su Windows per rispettare USERPROFILE)."""
    if not isinstance(path, str):
        return path
    p = os.path.expandvars(path)
    if IS_WINDOWS and (p == "~" or p.startswith("~/") or p.startswith("~\\")):
        base = home()
        if p == "~":
            return base
        return os.path.join(base, p[2:])
    return os.path.expanduser(p)


def umask_privato():
    """Imposta umask 0077 su POSIX (no-op su Windows)."""
    if not IS_WINDOWS and hasattr(os, "umask"):
        try:
            os.umask(0o077)
        except OSError:
            pass


# ---------------------------------------------------------------- permessi e scrittura atomica
def _sid_utente_windows():
    global _WIN_USER_SID
    if _WIN_USER_SID is not None:
        return _WIN_USER_SID
    try:
        out = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        ).stdout.strip()
        sid = out.rsplit(",", 1)[-1].strip().strip('"')
        _WIN_USER_SID = sid if sid.startswith("S-1-") else ""
    except Exception:  # noqa: BLE001
        _WIN_USER_SID = ""
    return _WIN_USER_SID


def chmod_privato(path, is_dir=False, mode=None):
    """Imposta permessi privati: 0700/0600 su POSIX, best-effort su Windows senza mai sollevare errori."""
    if not IS_WINDOWS:
        target_mode = mode if mode is not None else (0o700 if is_dir else 0o600)
        try:
            cur = stat.S_IMODE(os.stat(path).st_mode)
            if (cur & 0o077) != 0 or (mode is not None and cur != target_mode):
                os.chmod(path, target_mode)
        except OSError:
            pass
        return
    # Windows: applica ACL best-effort solo sulle directory (i file ereditano) senza bloccare in caso d'errore.
    # Verifica reale: icacls con (OI)(CI) su un file fallirebbe dopo /inheritance:r lasciandolo illeggibile.
    if not is_dir or not os.path.isdir(path):
        return
    sid = _sid_utente_windows()
    if not sid:
        return
    try:
        subprocess.run(
            ["icacls", path, "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
    except Exception:  # noqa: BLE001
        pass


def assicura_dir_privata(path):
    """Crea la directory (se assente) e applica permessi privati."""
    esisteva = os.path.isdir(path)
    if IS_WINDOWS:
        os.makedirs(path, exist_ok=True)
        if not esisteva:
            chmod_privato(path, is_dir=True)
    else:
        os.makedirs(path, mode=0o700, exist_ok=True)
        chmod_privato(path, is_dir=True)
    return path


def replace_atomico(src, dst, tentativi=8):
    """os.replace con breve backoff su Windows se un reader/antivirus tiene aperto dst."""
    for i in range(max(1, tentativi)):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not IS_WINDOWS or i == tentativi - 1:
                raise
            time.sleep(0.02 * (i + 1))


def scrivi_atomico(path, testo, mode=0o600, tentativi=8):
    """Scrive testo UTF-8 (newline LF) in modo atomico con permessi privati e retry su PermissionError Windows."""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    # Come l'implementazione originale: crea la cartella se manca (0700) senza restringere una gia' esistente.
    os.makedirs(parent, mode=0o700, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", dir=parent, prefix=".tmp-", suffix=".part",
            encoding="utf-8", newline="\n", delete=False,
        ) as fh:
            tmp_path = fh.name
            chmod_privato(tmp_path, is_dir=False, mode=mode)
            fh.write(testo)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        replace_atomico(tmp_path, abs_path, tentativi=tentativi)
        tmp_path = None
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------- lock esclusivo su file
def _fileno(fh):
    return fh if isinstance(fh, int) else fh.fileno()


def lock(fh, timeout=None, intervallo=0.05):
    """Acquisisce un lock esclusivo sul file (fcntl su POSIX, msvcrt.locking con retry su Windows)."""
    fd = _fileno(fh)
    if not IS_WINDOWS:
        mod = fcntl
        if mod is None:
            raise RuntimeError("modulo fcntl non disponibile su questa piattaforma")
        mod.flock(fd, mod.LOCK_EX)
        return
    mod = msvcrt
    if mod is None:
        raise RuntimeError("modulo msvcrt non disponibile su questa piattaforma")
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
    except OSError:
        pass
    t0 = time.monotonic()
    while True:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            pass
        try:
            mod.locking(fd, mod.LK_NBLCK, 1)
            return
        except OSError as e:
            err = getattr(e, "errno", None)
            if not isinstance(e, PermissionError) and err not in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                raise
            if timeout is not None and (time.monotonic() - t0) >= timeout:
                raise TimeoutError("lock timeout dopo %.2fs" % (time.monotonic() - t0)) from e
            time.sleep(intervallo)


def unlock(fh):
    """Rilascia il lock esclusivo acquisito con lock()."""
    fd = _fileno(fh)
    if not IS_WINDOWS:
        mod = fcntl
        if mod is not None:
            try:
                mod.flock(fd, mod.LOCK_UN)
            except OSError:
                pass
        return
    mod = msvcrt
    if mod is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            pass
        try:
            mod.locking(fd, mod.LK_UNLCK, 1)
        except OSError:
            pass


@contextmanager
def lock_file(path, timeout=None):
    """Context manager per lock esclusivo su file dedicato (rilasciato dal kernel anche in caso di crash)."""
    parent = os.path.dirname(os.path.abspath(path))
    assicura_dir_privata(parent)
    flags = os.O_CREAT | os.O_RDWR | O_BINARY
    fd = os.open(path, flags, 0o600)
    chmod_privato(path, is_dir=False, mode=0o600)
    with os.fdopen(fd, "a+", encoding="utf-8", newline="\n") as fh:
        lock(fh, timeout=timeout)
        try:
            yield fh
        finally:
            unlock(fh)


# ---------------------------------------------------------------- processi: liveness, gruppi, CPU, RAM
def pid_vivo(pid):
    """Ritorna True se pid e' attivo. Su Windows NON usa mai os.kill(pid, 0) (invierebbe CTRL_C_EVENT)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if not IS_WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
    k32 = _kernel32()
    if k32 is not None:
        try:
            h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
            try:
                code = _DWORD(0)
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == _STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:  # noqa: BLE001
            pass
    # Fallback senza os.kill: tasklist /FI "PID eq <pid>" /FO CSV /NH
    try:
        r = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        for riga in csv.reader(io.StringIO(r.stdout or "")):
            if len(riga) >= 2 and riga[1].strip().isdigit() and int(riga[1].strip()) == pid:
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def stem_exe(token):
    """Basename lowercase senza estensione eseguibile Windows (.exe/.cmd/.bat/.ps1/.com)."""
    base = os.path.basename((token or "").strip().strip('"'))
    stem, ext = os.path.splitext(base)
    return (stem if ext.lower() in _WIN_EXTS else base).lower()


def nome_eseguibile_pid(pid):
    """Basename lowercase (senza .exe su Windows) del processo pid, oppure ''."""
    if not isinstance(pid, int) or pid <= 0:
        return ""
    if not IS_WINDOWS:
        try:
            out = subprocess.run(
                ["ps", "-p", str(pid), "-o", "comm="],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            ).stdout.strip()
            return stem_exe(out) if out else ""
        except Exception:  # noqa: BLE001
            return ""
    k32 = _kernel32()
    if k32 is not None:
        try:
            h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if h:
                try:
                    size = _DWORD(32768)
                    buf = ctypes.create_unicode_buffer(size.value)
                    if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                        return stem_exe(buf.value)
                finally:
                    k32.CloseHandle(h)
        except Exception:  # noqa: BLE001
            pass
    try:
        r = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        for riga in csv.reader(io.StringIO(r.stdout or "")):
            if len(riga) >= 2 and riga[1].strip().isdigit() and int(riga[1].strip()) == pid:
                return stem_exe(riga[0])
    except Exception:  # noqa: BLE001
        pass
    return ""


def _assegna_job_windows(proc):
    """Aggancia best-effort proc a un Job Object Win32 (ritorna handle o None)."""
    if not IS_WINDOWS:
        return None
    k32 = _kernel32()
    handle = getattr(proc, "_handle", None)
    if k32 is None or handle is None:
        return None
    try:
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        if k32.AssignProcessToJobObject(job, int(handle)):
            return job
        k32.CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass
    return None


def avvia_gruppo(cmd, **kw):
    """Avvia subprocess.Popen in un nuovo gruppo/sessione di processi (POSIX start_new_session, Windows CREATE_NEW_PROCESS_GROUP)."""
    staccato = kw.pop("staccato", False)
    if kw.get("text"):
        kw.setdefault("encoding", "utf-8")
        kw.setdefault("errors", "replace")
    if IS_WINDOWS:
        kw.pop("start_new_session", None)
        flags = kw.get("creationflags", 0) | _CREATE_NEW_PROCESS_GROUP
        if staccato:
            flags |= _CREATE_NO_WINDOW
        kw["creationflags"] = flags
    else:
        kw.setdefault("start_new_session", True)
    proc = subprocess.Popen(cmd, **kw)
    if IS_WINDOWS:
        proc._job_handle = _assegna_job_windows(proc)
    return proc


def chiudi_gruppo(proc):
    """Rilascia risorse associate al gruppo (handle Job Object su Windows)."""
    if proc is None:
        return
    job = getattr(proc, "_job_handle", None)
    if job:
        proc._job_handle = None
        k32 = _kernel32()
        if k32 is not None:
            try:
                k32.CloseHandle(job)
            except Exception:  # noqa: BLE001
                pass


def termina_albero(proc, attesa_s=3.0):
    """Termina in modo pulito poi forzato l'intero albero di processi avviato con avvia_gruppo()."""
    if proc is None:
        return
    if not IS_WINDOWS:
        sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
        for sig, lim in ((signal.SIGTERM, attesa_s), (sigkill, 1.0)):
            try:
                os.killpg(proc.pid, sig)
            except OSError:
                try:
                    proc.terminate() if sig == signal.SIGTERM else proc.kill()
                except OSError:
                    pass
            t_end = time.monotonic() + lim
            while proc.poll() is None and time.monotonic() < t_end:
                time.sleep(0.2)
            if proc.poll() is not None:
                break
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return

    # Windows: 1) CTRL_BREAK_EVENT al process group
    try:
        ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", 1)
        proc.send_signal(ctrl_break)
    except (OSError, ValueError):
        pass
    t_end = time.monotonic() + attesa_s
    while proc.poll() is None and time.monotonic() < t_end:
        time.sleep(0.2)
    # 2) Job Object TerminateJobObject oppure taskkill /T /F
    if proc.poll() is None:
        job = getattr(proc, "_job_handle", None)
        if job:
            k32 = _kernel32()
            if k32 is not None:
                try:
                    k32.TerminateJobObject(job, 1)
                except Exception:  # noqa: BLE001
                    pass
    if proc.poll() is None:
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            )
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    chiudi_gruppo(proc)


def _cpu_totale_windows_s(proc):
    """Tempo CPU cumulativo (secondi) su Windows via Job Object o GetProcessTimes, oppure None."""
    k32 = _kernel32()
    if k32 is None:
        return None
    job = getattr(proc, "_job_handle", None)
    if job:
        try:
            info = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
            ok = k32.QueryInformationJobObject(job, 1, ctypes.byref(info), ctypes.sizeof(info), None)
            if ok:
                return (info.TotalUserTime.QuadPart + info.TotalKernelTime.QuadPart) / 1e7
        except Exception:  # noqa: BLE001
            pass
    # Fallback: GetProcessTimes sul processo principale
    pid = proc.pid if hasattr(proc, "pid") else int(proc)
    handle = getattr(proc, "_handle", None)
    own_handle = False
    try:
        if handle is None:
            handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            own_handle = bool(handle)
        if not handle:
            return None
        ct, et, kt, ut = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        if not k32.GetProcessTimes(int(handle), ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
            return None
        k_val = (kt.dwHighDateTime << 32) | kt.dwLowDateTime
        u_val = (ut.dwHighDateTime << 32) | ut.dwLowDateTime
        return (k_val + u_val) / 1e7
    except Exception:  # noqa: BLE001
        return None
    finally:
        if own_handle and handle:
            try:
                k32.CloseHandle(handle)
            except Exception:  # noqa: BLE001
                pass


def cpu_gruppo(proc):
    """Somma %CPU del gruppo di processi.
    Su POSIX usa ps (ritorna float, 0.0 su errore come in precedenza).
    Su Windows usa Job Object / GetProcessTimes; ritorna None se non misurabile (il chiamante NON deve
    considerare None come processo fermo/inattivo).
    """
    if not IS_WINDOWS:
        try:
            pgid = proc.pid if hasattr(proc, "pid") else int(proc)
            env = dict(os.environ, LC_ALL="C")
            out = subprocess.run(
                ["ps", "-eo", "pgid=,%cpu="],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, env=env,
            ).stdout
            tot = 0.0
            for riga in out.splitlines():
                parti = riga.split()
                if len(parti) >= 2:
                    try:
                        if int(parti[0]) == pgid:
                            tot += float(parti[1].replace(",", "."))
                    except ValueError:
                        continue
            return tot
        except Exception:  # noqa: BLE001
            return 0.0

    t0 = _cpu_totale_windows_s(proc)
    if t0 is None:
        return None
    w0 = time.monotonic()
    last_cpu = getattr(proc, "_last_cpu_s", None)
    last_wall = getattr(proc, "_last_wall_s", None)
    if last_cpu is not None and last_wall is not None and (w0 - last_wall) >= 0.5:
        pct = max(0.0, 100.0 * (t0 - last_cpu) / (w0 - last_wall))
        if hasattr(proc, "__dict__"):
            proc._last_cpu_s = t0
            proc._last_wall_s = w0
        return pct
    time.sleep(0.25)
    t1 = _cpu_totale_windows_s(proc)
    w1 = time.monotonic()
    if t1 is None or w1 <= w0:
        return None
    if hasattr(proc, "__dict__"):
        proc._last_cpu_s = t1
        proc._last_wall_s = w1
    return max(0.0, 100.0 * (t1 - t0) / (w1 - w0))


def _ram_da_memory_pressure():
    try:
        out = subprocess.run(
            ["memory_pressure"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        ).stdout
        m = re.search(r"free percentage:\s*(\d+)%", out)
        return int(m.group(1)) if m else None
    except Exception:  # noqa: BLE001
        return None


def _ram_da_proc_meminfo(path="/proc/meminfo"):
    try:
        tot = avail = None
        with open(path, encoding="utf-8") as fh:
            for riga in fh:
                if riga.startswith("MemTotal:"):
                    parti = riga.split()
                    if len(parti) >= 2:
                        tot = int(parti[1])
                elif riga.startswith("MemAvailable:"):
                    parti = riga.split()
                    if len(parti) >= 2:
                        avail = int(parti[1])
                if tot is not None and avail is not None:
                    break
        if tot and avail is not None:
            return max(0, min(100, int(round(100.0 * avail / tot))))
    except Exception:  # noqa: BLE001
        pass
    return None


def _ram_da_windows():
    k32 = _kernel32()
    if k32 is None:
        return None
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if k32.GlobalMemoryStatusEx(ctypes.byref(st)) and st.ullTotalPhys:
            return max(0, min(100, int(round(100.0 * st.ullAvailPhys / st.ullTotalPhys))))
    except Exception:  # noqa: BLE001
        pass
    return None


def ram_libera_percento():
    """Percentuale di RAM fisica libera (0..100) o None se non determinabile."""
    if IS_WINDOWS or sys.platform == "win32":
        return _ram_da_windows()
    if sys.platform == "darwin":
        val = _ram_da_memory_pressure()
        if val is not None:
            return val
    elif sys.platform.startswith("linux"):
        val = _ram_da_proc_meminfo()
        if val is not None:
            return val
    else:
        val = _ram_da_proc_meminfo()
        if val is not None:
            return val
        val = _ram_da_memory_pressure()
        if val is not None:
            return val
    return None


def processi_attivi(nomi=None):
    """Elenca processi attivi come [(pid, cmd_o_nome), ...].
    Usa `ps -axo pid=,command=` su POSIX e `tasklist /fo csv /nh` su Windows.
    Se `nomi` e' specificato (iterabile di nomi), filtra i processi il cui eseguibile o comando corrisponde.
    """
    lista = []
    if not IS_WINDOWS:
        try:
            out = subprocess.run(
                ["ps", "-axo", "pid=,command="],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            ).stdout
            for riga in out.splitlines():
                riga = riga.strip()
                if not riga:
                    continue
                pezzi = riga.split(None, 1)
                if len(pezzi) == 2 and pezzi[0].isdigit():
                    lista.append((int(pezzi[0]), pezzi[1]))
        except Exception:  # noqa: BLE001
            return []
    else:
        try:
            out = subprocess.run(
                ["tasklist", "/fo", "csv", "/nh"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            ).stdout
            for riga in csv.reader(io.StringIO(out or "")):
                if len(riga) >= 2 and riga[1].strip().isdigit():
                    lista.append((int(riga[1].strip()), riga[0].strip()))
        except Exception:  # noqa: BLE001
            return []

    if nomi is None:
        return lista
    target = [stem_exe(str(n)) for n in nomi if str(n).strip()]
    if not target:
        return []
    filtrati = []
    for pid, cmd in lista:
        primo = cmd.split()[0] if cmd.split() else cmd
        exe = stem_exe(primo)
        cmd_low = cmd.lower()
        if any(t == exe or t in cmd_low for t in target):
            filtrati.append((pid, cmd))
    return filtrati


# ---------------------------------------------------------------- risoluzione e preparazione comandi
def trova_comando(nome):
    """Risolve un eseguibile nel PATH tramite shutil.which (incluse estensioni .exe/.cmd/.bat su Windows)."""
    if not nome:
        return None
    trovato = shutil.which(nome)
    if trovato:
        return trovato
    if IS_WINDOWS:
        _, ext = os.path.splitext(nome)
        if not ext:
            for cand_ext in (".exe", ".cmd", ".bat", ".com", ".ps1"):
                trovato = shutil.which(nome + cand_ext)
                if trovato:
                    return trovato
    return None


def _quota_arg_cmd(arg):
    """Protegge un argomento destinato a `cmd.exe /d /c` passato come elemento di lista a subprocess.

    Note:
    - Su Windows Python applica `subprocess.list2cmdline` agli elementi della lista: gli argomenti con spazi/tab
      vengono racchiusi automaticamente tra doppi apici `"..."`, quindi metacaratteri `&|<>^()` sono gia' neutrali;
      resta solo `%` (espansione %VAR% di cmd.exe), sostituito con `^%` se fuori apici o gestito via file per i prompt.
    - Gli argomenti SENZA spazi/tab NON vengono quotati da `list2cmdline`: occorre quindi precedere con `^` i
      metacaratteri di cmd.exe (`^`, `&`, `|`, `<`, `>`, `(`, `)`, `!`, `%`) per impedire command injection.
    """
    if not arg:
        return arg
    ha_spazi = (" " in arg) or ("\t" in arg)
    if ha_spazi:
        # Dentro "..." di list2cmdline solo % puo' espandere variabili d'ambiente in cmd.exe
        return arg
    out = []
    for ch in arg:
        if ch in "^&|<>()!%":
            out.append("^" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _scrivi_prompt_tmp(testo, dati_dir=None):
    """Scrive un prompt lungo o multilinea in un file temporaneo UTF-8 privato (ritorna il path)."""
    base = os.path.join(dati_dir, "risultati") if dati_dir else tempfile.gettempdir()
    if dati_dir:
        assicura_dir_privata(base)
    else:
        os.makedirs(base, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix=".prompt-", suffix=".txt", dir=base)
    try:
        chmod_privato(path, is_dir=False, mode=0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(testo)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def prepara_comando(argv, dati_dir=None, max_len=_WIN_MAX_CMD_LEN):
    """Prepara `argv` per `subprocess.Popen`/`run` con `shell=False` in modo multipiattaforma.

    Ritorna `(cmd, tmp_prompt)`:
    - Su POSIX (`not IS_WINDOWS`): ritorna `(list(argv), None)` senza alterazioni.
    - Su Windows (`IS_WINDOWS`):
      1. Risolve `argv[0]` via `trova_comando()` (trova `.exe`, `.cmd`, `.bat`, `.ps1`).
      2. Se la lunghezza stimata della riga di comando supera `max_len` (predefinito 8000 caratteri, sotto il
         limite di 8191 caratteri di `cmd.exe`), oppure se si invoca un wrapper `.cmd`/`.bat` con un argomento
         contenente newline (`\\n`/`\\r`, che `cmd.exe` troncherebbe), sposta l'argomento piu' lungo (il prompt)
         in un file temporaneo UTF-8 privato e lo sostituisce con l'istruzione di lettura del file; il percorso
         del file temporaneo viene restituito in `tmp_prompt` cosi' il chiamante puo' rimuoverlo in `finally:`.
         (Le CLI che supportano stdin, come claude/codex/qwen-locale, passano gia' il prompt via stdin in
         `regista.costruisci_comando` senza mai superare la soglia in argv.)
      3. Per wrapper `.cmd`/`.bat`, avvolge l'invocazione in `[COMSPEC, "/d", "/c", resolved, *arg_quotati]`
         con quoting/escaping sicuro dei metacaratteri `cmd.exe`.
      4. Per script `.ps1`, avvolge in `[pwsh|powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", resolved, ...]`.
    """
    if not argv:
        return [], None
    cmd_in = [str(x) for x in argv]
    if not IS_WINDOWS:
        return cmd_in, None

    resolved = trova_comando(cmd_in[0]) or cmd_in[0]
    args = cmd_in[1:]
    ext = os.path.splitext(resolved)[1].lower()
    is_batch = ext in _CMD_BATCH_EXTS
    tmp_prompt = None

    # Stima lunghezza riga di comando Windows; se > max_len o newline su .cmd/.bat, sposta l'argomento piu' lungo su file
    lunghezza = len(resolved) + 4 + sum(len(a) + 3 for a in args)
    ha_newline_batch = is_batch and any(("\n" in a or "\r" in a) for a in args)
    if args and (lunghezza > max_len or ha_newline_batch):
        idx_max = max(range(len(args)), key=lambda i: (1 if ("\n" in args[i] or "\r" in args[i]) else 0, len(args[i])))
        if len(args[idx_max]) > 0:
            tmp_prompt = _scrivi_prompt_tmp(args[idx_max], dati_dir=dati_dir)
            args = list(args)
            args[idx_max] = "Leggi ed esegui integralmente le istruzioni contenute nel file: %s" % tmp_prompt

    if ext == ".ps1":
        pwsh = trova_comando("pwsh") or trova_comando("powershell") or "powershell.exe"
        return [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", resolved, *args], tmp_prompt

    if is_batch:
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        args_q = [_quota_arg_cmd(a) for a in args]
        return [comspec, "/d", "/c", resolved, *args_q], tmp_prompt

    return [resolved, *args], tmp_prompt
