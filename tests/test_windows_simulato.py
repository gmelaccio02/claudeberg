"""Windows-specific regressions from the windows-latest CI run, simulated so they also run on macOS/Linux."""
import datetime as dt
import importlib
import json
import os
import stat

import pytest

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX-only behavior")


def _registratore(chiamate):
    def _run(cmd, *args, **kwargs):
        chiamate.append(list(cmd))

        class _Esito:
            returncode = 0
            stdout = ""
            stderr = ""

        return _Esito()

    return _run


def test_chmod_privato_windows_never_touches_file_acls(isolated_env, tmp_path, monkeypatch):
    """icacls (OI)(CI) + /inheritance:r on a FILE left it unreadable on Windows: only directories get ACLs."""
    plat = isolated_env["regista"].PLAT
    chiamate = []
    monkeypatch.setattr(plat, "IS_WINDOWS", True)
    monkeypatch.setattr(plat, "_sid_utente_windows", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.setattr(plat.subprocess, "run", _registratore(chiamate))

    f = tmp_path / "config.json"
    f.write_text("{}", encoding="utf-8")
    plat.chmod_privato(str(f), is_dir=False, mode=0o600)
    plat.chmod_privato(str(f), is_dir=True)  # wrong caller flag: still no ACL change on a file
    assert chiamate == []

    d = tmp_path / "dati"
    d.mkdir()
    plat.chmod_privato(str(d), is_dir=True)
    assert len(chiamate) == 1
    assert chiamate[0][0] == "icacls" and chiamate[0][1] == str(d)


def test_panel_chmod_sicuro_passes_is_dir_and_mode_by_keyword(isolated_env, tmp_path, monkeypatch):
    panel = importlib.import_module("pannello_server")
    ricevute = []

    def _finto(path, is_dir=False, mode=None):
        ricevute.append((path, is_dir, mode))

    monkeypatch.setattr(panel.P, "chmod_privato", _finto)
    f = tmp_path / "config.json"
    f.write_text("{}", encoding="utf-8")
    d = tmp_path / "demo"
    d.mkdir()
    panel._chmod_sicuro(str(f), 0o600)
    panel._chmod_sicuro(str(d), 0o700)
    assert ricevute == [(str(f), False, 0o600), (str(d), True, 0o700)]


@posix_only
def test_panel_demo_files_are_0600_not_0700(isolated_env, tmp_path):
    panel = importlib.import_module("pannello_server")
    f = tmp_path / "sub" / "quote.json"
    panel._scrivi_file_demo(str(f), "{}")
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600


def test_codex_quota_reads_sessions_from_userprofile_on_windows(isolated_env, tmp_path, monkeypatch):
    """On Windows the home is USERPROFILE (not HOME): Codex session files must be found there."""
    R = isolated_env["regista"]
    profilo = tmp_path / "profilo-windows"
    sess = profilo / ".codex" / "sessions" / "2026" / "12" / "01"
    sess.mkdir(parents=True)
    adesso = R.ora()
    rec = {
        "timestamp": R.iso(adesso - dt.timedelta(minutes=2)),
        "type": "event_msg",
        "payload": {
            "rate_limits": {
                "primary": {
                    "used_percent": 25.0,
                    "window_minutes": 300,
                    "resets_at": int((adesso + dt.timedelta(hours=3)).timestamp()),
                },
                "plan_type": "plus",
            }
        },
    }
    (sess / "rollout-win.jsonl").write_text(json.dumps(rec) + "\n", encoding="utf-8")

    monkeypatch.setenv("HOME", str(tmp_path / "home-posix-vuota"))
    monkeypatch.setenv("USERPROFILE", str(profilo))
    monkeypatch.setattr(R.PLAT, "IS_WINDOWS", True)
    rl = R._leggi_codex_quota()
    assert rl is not None
    assert rl["rimanente"] == 75.0
