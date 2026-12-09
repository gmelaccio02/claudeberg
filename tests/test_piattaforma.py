"""Tests for scripts/_piattaforma.py (POSIX functions for real, Windows paths simulated) and ping_modelli.py."""
import ctypes
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _piattaforma as PLAT  # noqa: E402
import ping_modelli  # noqa: E402

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX-only behavior")


# ------------------------------------------------------------------ POSIX, real behavior
def test_ora_locale_str_format():
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", PLAT.ora_locale_str())
    assert PLAT.ora_locale_str(0).startswith(("1970-01-01", "1969-12-31"))


def test_home_and_espandi(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert PLAT.home() == str(tmp_path)
    assert PLAT.espandi("~/x") == os.path.join(str(tmp_path), "x")
    monkeypatch.setenv("QUALCOSA", "v")
    assert PLAT.espandi("${QUALCOSA}/y") == "v/y"
    assert PLAT.espandi(None) is None


@posix_only
def test_scrivi_atomico_posix(tmp_path):
    target = tmp_path / "sub" / "file.txt"
    PLAT.scrivi_atomico(str(target), "ciao\nè")
    assert target.read_text(encoding="utf-8") == "ciao\nè"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    assert [p.name for p in target.parent.iterdir()] == ["file.txt"]
    # an existing parent directory must NOT be restricted
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    os.chmod(shared, 0o755)  # noqa: S103  (deliberate: a pre-existing shared dir must not be restricted)
    PLAT.scrivi_atomico(str(shared / "a.txt"), "x", mode=0o644)
    assert stat.S_IMODE(shared.stat().st_mode) == 0o755
    assert stat.S_IMODE((shared / "a.txt").stat().st_mode) == 0o644


@posix_only
def test_chmod_privato_e_dir_privata(tmp_path):
    f = tmp_path / "f"
    f.write_text("x", encoding="utf-8")
    os.chmod(f, 0o644)
    PLAT.chmod_privato(str(f))
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    d = PLAT.assicura_dir_privata(str(tmp_path / "d1" / "d2"))
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    PLAT.chmod_privato(str(tmp_path / "inesistente"))  # never raises


@posix_only
def test_lock_unlock_e_lock_file(tmp_path):
    p = tmp_path / "x.lock"
    with PLAT.lock_file(str(p)) as fh:
        assert not fh.closed
    with open(p, "a+", encoding="utf-8") as fh:
        PLAT.lock(fh)
        PLAT.unlock(fh)


def test_pid_vivo_posix():
    assert PLAT.pid_vivo(os.getpid()) is True
    assert PLAT.pid_vivo(0) is False
    assert PLAT.pid_vivo(-5) is False
    assert PLAT.pid_vivo("abc") is False
    assert PLAT.pid_vivo(True) is False
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert PLAT.pid_vivo(p.pid) is False


@posix_only
def test_avvia_gruppo_termina_albero_e_cpu():
    p = PLAT.avvia_gruppo([sys.executable, "-c", "import time; time.sleep(60)"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        assert os.getpgid(p.pid) == p.pid  # new session / group
        cpu = PLAT.cpu_gruppo(p)
        assert isinstance(cpu, float) and cpu >= 0.0
        assert PLAT.cpu_gruppo(p.pid) >= 0.0
        t0 = time.time()
        PLAT.termina_albero(p)
        assert p.poll() is not None
        assert time.time() - t0 < 15
    finally:
        if p.poll() is None:
            p.kill()
        PLAT.chiudi_gruppo(p)


@posix_only
def test_ram_e_processi_posix():
    ram = PLAT.ram_libera_percento()
    assert ram is None or 0 <= ram <= 100
    procs = PLAT.processi_attivi()
    assert any(pid == os.getpid() for pid, _ in procs)
    mine = PLAT.processi_attivi(["python"])
    assert isinstance(mine, list)


def test_trova_comando_e_prepara_comando_posix():
    assert PLAT.trova_comando("") is None
    assert PLAT.trova_comando("comando-che-non-esiste-xyz") is None
    argv = [sys.executable, "-c", "print(1)\nprint(2)"]
    cmd, tmp = PLAT.prepara_comando(argv)
    if os.name != "nt":
        assert cmd == argv and tmp is None
    assert PLAT.prepara_comando([]) == ([], None)


def test_stem_exe():
    assert PLAT.stem_exe("C:\\Tools\\Claude.CMD") in ("claude", "c:\\tools\\claude")  # backslash only splits on Windows
    assert PLAT.stem_exe("/usr/local/bin/agy") == "agy"
    assert PLAT.stem_exe("llama-server.exe") == "llama-server"
    assert PLAT.stem_exe("Codex.ps1") == "codex"
    assert PLAT.stem_exe("") == ""


# ------------------------------------------------------------------ Windows, simulated
class FakeMsvcrt:
    LK_NBLCK = 2
    LK_UNLCK = 0

    def __init__(self, fail_times=0):
        self.fail_times = fail_times
        self.calls = []

    def locking(self, fd, mode, nbytes):
        self.calls.append((mode, nbytes))
        if mode == self.LK_NBLCK and self.fail_times > 0:
            self.fail_times -= 1
            raise PermissionError(13, "locked")


def test_lock_windows_con_retry(monkeypatch, tmp_path):
    fake = FakeMsvcrt(fail_times=3)
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    monkeypatch.setattr(PLAT, "msvcrt", fake, raising=False)
    with open(tmp_path / "w.lock", "a+", encoding="utf-8") as fh:
        PLAT.lock(fh, intervallo=0.001)
        PLAT.unlock(fh)
    modes = [m for m, _ in fake.calls]
    assert modes.count(FakeMsvcrt.LK_NBLCK) == 4  # 3 failures + 1 success
    assert modes[-1] == FakeMsvcrt.LK_UNLCK
    assert all(n == 1 for _, n in fake.calls)


def test_lock_windows_timeout(monkeypatch, tmp_path):
    fake = FakeMsvcrt(fail_times=10**6)
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    monkeypatch.setattr(PLAT, "msvcrt", fake, raising=False)
    with open(tmp_path / "w.lock", "a+", encoding="utf-8") as fh:
        with pytest.raises(TimeoutError):
            PLAT.lock(fh, timeout=0.05, intervallo=0.005)


def test_pid_vivo_windows_non_usa_os_kill(monkeypatch):
    def vieta(*a, **k):
        raise AssertionError("os.kill non va mai chiamato su Windows (CTRL_C_EVENT)")

    monkeypatch.setattr(os, "kill", vieta)
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)

    class FakeK32:
        def OpenProcess(self, access, inherit, pid):
            return 77 if pid == 4242 else 0

        def GetExitCodeProcess(self, h, ref):
            ref._obj.value = 259  # STILL_ACTIVE
            return 1

        def CloseHandle(self, h):
            return 1

    monkeypatch.setattr(PLAT, "_kernel32", lambda: FakeK32())
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 87, raising=False)
    assert PLAT.pid_vivo(4242) is True
    assert PLAT.pid_vivo(9999) is False  # OpenProcess failed, not access denied


def test_pid_vivo_windows_fallback_tasklist(monkeypatch):
    monkeypatch.setattr(os, "kill", lambda *a, **k: (_ for _ in ()).throw(AssertionError("os.kill")))
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    monkeypatch.setattr(PLAT, "_kernel32", lambda: None)
    visti = []

    def fake_run(cmd, **kw):
        visti.append(cmd)
        out = '"python.exe","4242","Console","1","10.000 K"\n'
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert PLAT.pid_vivo(4242) is True
    assert PLAT.pid_vivo(4243) is False
    assert visti and visti[0][0] == "tasklist"


def test_cpu_gruppo_windows_sconosciuta_e_none(monkeypatch):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    monkeypatch.setattr(PLAT, "_cpu_totale_windows_s", lambda proc: None)
    assert PLAT.cpu_gruppo(subprocess.Popen([sys.executable, "-c", "pass"])) is None


def test_ram_windows(monkeypatch):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)

    class FakeK32:
        def GlobalMemoryStatusEx(self, ref):
            ref._obj.ullTotalPhys = 1000
            ref._obj.ullAvailPhys = 250
            return 1

    monkeypatch.setattr(PLAT, "_kernel32", lambda: FakeK32())
    assert PLAT.ram_libera_percento() == 25


def test_processi_attivi_windows_tasklist(monkeypatch):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    out = '"ffmpeg.exe","100","Console","1","5 K"\n"Remotion Render.exe","200","Console","1","5 K"\n'
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=""))
    assert PLAT.processi_attivi() == [(100, "ffmpeg.exe"), (200, "Remotion Render.exe")]
    assert PLAT.processi_attivi(["ffmpeg"]) == [(100, "ffmpeg.exe")]


def test_prepara_comando_windows_cmd_e_riga_lunga(monkeypatch, tmp_path):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    monkeypatch.setenv("COMSPEC", "C:\\Windows\\System32\\cmd.exe")
    monkeypatch.setattr(PLAT, "trova_comando",
                        lambda n: {"claude": "C:\\npm\\claude.cmd", "agy": "C:\\bin\\agy.exe",
                                   "pwsh": "C:\\ps\\pwsh.exe", "tool": "C:\\npm\\tool.ps1"}.get(n))
    # .cmd wrapper: goes through cmd /d /c, metacharacters escaped
    cmd, tmp = PLAT.prepara_comando(["claude", "-p", "--model", "a&b"])
    assert cmd[:4] == ["C:\\Windows\\System32\\cmd.exe", "/d", "/c", "C:\\npm\\claude.cmd"]
    assert "a^&b" in cmd and tmp is None
    # .exe: direct
    cmd, tmp = PLAT.prepara_comando(["agy", "--model", "x"])
    assert cmd == ["C:\\bin\\agy.exe", "--model", "x"] and tmp is None
    # .ps1: PowerShell wrapper
    cmd, tmp = PLAT.prepara_comando(["tool", "x"])
    assert cmd[0] == "C:\\ps\\pwsh.exe" and "-File" in cmd and cmd[-2:] == ["C:\\npm\\tool.ps1", "x"]
    # newline argument towards a .cmd: moved to a file
    cmd, tmp = PLAT.prepara_comando(["claude", "-p", "riga1\nriga2"], dati_dir=str(tmp_path))
    try:
        assert tmp and os.path.isfile(tmp)
        assert Path(tmp).read_text(encoding="utf-8") == "riga1\nriga2"
        assert not any("\n" in a for a in cmd)
        assert tmp in cmd[-1]
    finally:
        os.unlink(tmp)
    # very long command line: longest argument moved to a file (UTF-8)
    lungo = "è" * 9000
    cmd, tmp = PLAT.prepara_comando(["agy", "-p", lungo], dati_dir=str(tmp_path))
    try:
        assert tmp and Path(tmp).read_text(encoding="utf-8") == lungo
        assert sum(len(a) for a in cmd) < 8000
    finally:
        os.unlink(tmp)


def test_avvia_gruppo_windows_flags(monkeypatch):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    visti = {}

    class FakePopen:
        _handle = None
        pid = 1

        def __init__(self, cmd, **kw):
            visti.update(kw)

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(PLAT, "_assegna_job_windows", lambda proc: "JOB")
    p = PLAT.avvia_gruppo(["x"], start_new_session=True, text=True, staccato=True)
    assert "start_new_session" not in visti
    assert visti["creationflags"] & PLAT._CREATE_NEW_PROCESS_GROUP
    assert visti["creationflags"] & PLAT._CREATE_NO_WINDOW
    assert visti["encoding"] == "utf-8" and visti["errors"] == "replace"
    assert p._job_handle == "JOB"


def test_scrivi_atomico_retry_permission_error_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    monkeypatch.setattr(PLAT, "chmod_privato", lambda *a, **k: None)
    monkeypatch.setattr(PLAT, "assicura_dir_privata", lambda p: p)
    reale = os.replace
    n = {"v": 0}

    def flaky(src, dst):
        n["v"] += 1
        if n["v"] < 3:
            raise PermissionError(13, "in uso")
        return reale(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    target = tmp_path / "a.txt"
    PLAT.scrivi_atomico(str(target), "ok\n")
    assert target.read_bytes() == b"ok\n"  # LF, no CRLF translation
    assert n["v"] == 3


def test_console_utf8_windows(monkeypatch):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    chiamate = []

    class S:
        def reconfigure(self, **kw):
            chiamate.append(kw)

    monkeypatch.setattr(sys, "stdout", S())
    monkeypatch.setattr(sys, "stderr", S())
    monkeypatch.setattr(sys, "stdin", S())
    PLAT.console_utf8()
    assert len(chiamate) == 3 and all(c["encoding"] == "utf-8" for c in chiamate)


def test_chmod_privato_windows_non_solleva(monkeypatch, tmp_path):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", True)
    monkeypatch.setattr(PLAT, "_WIN_USER_SID", "S-1-5-21-1")

    def boom(*a, **k):
        raise OSError("icacls assente")

    monkeypatch.setattr(subprocess, "run", boom)
    PLAT.chmod_privato(str(tmp_path), is_dir=True)
    PLAT.chmod_privato(str(tmp_path / "f"), is_dir=False)


# ------------------------------------------------------------------ import without fcntl (Windows-like)
def test_moduli_importabili_senza_fcntl():
    code = (
        "import sys\n"
        "sys.modules['fcntl'] = None\n"
        "sys.path.insert(0, %r)\n"
        "import _piattaforma, regista, estensioni, qwen_locale, ping_modelli\n"
        "print('OK')\n" % str(SCRIPTS_DIR)
    )
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().endswith("OK")


def test_lock_senza_fcntl_su_posix_solleva_errore_chiaro(monkeypatch, tmp_path):
    monkeypatch.setattr(PLAT, "IS_WINDOWS", False)
    monkeypatch.setattr(PLAT, "fcntl", None, raising=False)
    with open(tmp_path / "l", "a+", encoding="utf-8") as fh:
        with pytest.raises(RuntimeError):
            PLAT.lock(fh)


# ------------------------------------------------------------------ ping_modelli.py
def test_ping_costruisci_e_esito():
    assert ping_modelli.costruisci("x", "m", "") is None
    c = ping_modelli.costruisci("agy", "m1", "")
    assert c[:3] == ["agy", "--model", "m1"] and c[-2] == "-p"
    c = ping_modelli.costruisci("codex", "m2", "high")
    assert c[0:2] == ["codex", "exec"] and 'model_reasoning_effort="high"' in c
    assert ping_modelli.esito(0, "a\nb\nOK\n") == "ok"
    assert ping_modelli.esito(0, "OK\n1\n2\n3\n").startswith("ERR(0): ")
    assert ping_modelli.esito(3, "x\ny\nz\n") == "ERR(3): y z"
    assert len(ping_modelli.esito(1, "q" * 500)) <= len("ERR(1): ") + 140


def test_ping_esegui_ok_timeout_e_assente():
    rc, out = ping_modelli.esegui([sys.executable, "-c", "print('OK')"], cwd=os.getcwd())
    assert rc == 0 and ping_modelli.esito(rc, out) == "ok"
    t0 = time.time()
    rc, out = ping_modelli.esegui([sys.executable, "-c", "import time; time.sleep(60)"], cwd=os.getcwd(), timeout=1)
    assert rc == 124 and time.time() - t0 < 30
    rc, out = ping_modelli.esegui(["comando-inesistente-xyz"], cwd=os.getcwd())
    assert rc == 127


def test_ping_main_provider_non_supportato():
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / "ping_modelli.py"), "foo", "m"],
                       capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 2
    assert r.stdout.strip() == "foo|m|-|ERR: unsupported provider (agy, codex)|0s"


def test_comando_ping_estensioni_py_usa_sys_executable():
    import estensioni
    assert estensioni._comando_ping("/x/ping_modelli.py", "agy", "m", "") == [sys.executable, "/x/ping_modelli.py", "agy", "m"]
    assert estensioni._comando_ping("/x/ping.sh", "codex", "m", "high")[1:] == ["/x/ping.sh", "codex", "m", "high"]
