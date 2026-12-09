"""Tests for pannello_server security/endpoints, qwen_locale Linux RAM & api-key, and install.sh."""
import builtins
import http.client
import importlib
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import threading

import pytest

from conftest import REPO_ROOT


def _http_request(port, method, path, headers=None, host_header=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest(method, path, skip_host=host_header is not None)
        if host_header is not None:
            conn.putheader("Host", host_header)
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        conn.endheaders()
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", "replace")
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


def test_panel_auth_host_check_and_csp_headers(isolated_env):
    panel = importlib.import_module("pannello_server")
    token = secrets.token_urlsafe(24)

    srv = panel._ServerPannello(("127.0.0.1", 0), panel.Gestore)
    srv.regista_token = token
    port = srv.server_port
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    try:
        # 1) Missing token on /api/stato -> 403
        st_no_tok, hdr_no_tok, _ = _http_request(port, "GET", "/api/stato")
        assert st_no_tok == 403
        assert "Content-Security-Policy" in hdr_no_tok

        # 2) Wrong Host header -> 403 (even with valid token)
        st_bad_host, hdr_bad_host, _ = _http_request(
            port,
            "GET",
            "/api/stato",
            headers={"X-Regista-Token": token},
            host_header="evil.example:%d" % port,
        )
        assert st_bad_host == 403
        assert "Content-Security-Policy" in hdr_bad_host

        # 3) Valid token and localhost Host -> 200 JSON + CSP & security headers
        st_ok, hdr_ok, body_ok = _http_request(
            port,
            "GET",
            "/api/stato",
            headers={"X-Regista-Token": token},
        )
        assert st_ok == 200
        payload = json.loads(body_ok)
        assert "config" in payload and "fornitori" in payload
        assert "default-src 'self'" in hdr_ok.get("Content-Security-Policy", "")
        assert "frame-ancestors 'none'" in hdr_ok.get("Content-Security-Policy", "")
        assert hdr_ok.get("X-Frame-Options") == "DENY"
        assert hdr_ok.get("X-Content-Type-Options") == "nosniff"
        assert hdr_ok.get("Referrer-Policy") == "no-referrer"
        assert hdr_ok.get("Cache-Control") == "no-store"

        # 4) Root page serves HTML with CSP
        st_html, hdr_html, body_html = _http_request(port, "GET", "/")
        assert st_html == 200
        assert "<html" in body_html.lower()
        assert "Content-Security-Policy" in hdr_html
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def test_qwen_locale_linux_ram_and_api_key_permissions(isolated_env, tmp_path, monkeypatch):
    ql = importlib.import_module("qwen_locale")
    cfg = isolated_env["cfg"]

    # Simulate Linux /proc/meminfo without touching host system files.
    fake_meminfo = tmp_path / "meminfo"
    fake_meminfo.write_text(
        "MemTotal:       10000000 kB\n"
        "MemFree:         2000000 kB\n"
        "MemAvailable:    6000000 kB\n",
        encoding="utf-8",
    )
    real_open = builtins.open

    def patched_open(file, *args, **kwargs):
        if str(file) == "/proc/meminfo":
            return real_open(fake_meminfo, *args, **kwargs)
        return real_open(file, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(sys, "platform", "linux")
        # _piattaforma decides with IS_WINDOWS (os.name) before sys.platform: simulate Linux on every host.
        mp.setattr(ql.PLAT, "IS_WINDOWS", False)
        mp.setattr(builtins, "open", patched_open)
        assert ql.ram_libera_percento() == 60

    # Save API key and verify 0600 file permissions, 0700 directory, auth header, and log redaction.
    api_key = secrets.token_urlsafe(16)
    ql._salva_api_key(cfg, api_key)
    key_path = ql._path_api_key(cfg)
    assert os.path.isfile(key_path)
    if os.name != "nt":  # POSIX modes; Windows uses best-effort icacls ACLs on the directory.
        assert stat.S_IMODE(os.stat(os.path.dirname(key_path)).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
    assert ql._leggi_api_key(cfg) == api_key
    assert ql._headers_auth(cfg).get("Authorization") == "Bearer " + api_key
    masked = ql._cmd_oscurato(["llama-server", "--api-key", api_key, "--port", "8788"])
    assert api_key not in masked
    assert "--api-key ***" in masked


@pytest.mark.skipif(
    os.name == "nt",
    reason="install.sh targets macOS/Linux; on Windows 'bash' may resolve to the WSL launcher "
    "(install.ps1 has its own test)",
)
def test_install_sh_in_temp_home(tmp_path):
    repo_copy = tmp_path / "repo"
    repo_copy.mkdir()
    shutil.copy2(REPO_ROOT / "install.sh", repo_copy / "install.sh")
    shutil.copy2(REPO_ROOT / "config.example.json", repo_copy / "config.example.json")
    shutil.copytree(REPO_ROOT / "bin", repo_copy / "bin")

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = dict(os.environ, HOME=str(fake_home))

    res = subprocess.run(
        ["bash", str(repo_copy / "install.sh"), "--yes", "--skill-link"],
        env=env,
        cwd=str(repo_copy),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res.returncode == 0, res.stdout + res.stderr

    created_cfg = repo_copy / "config.json"
    assert created_cfg.is_file()
    assert stat.S_IMODE(os.stat(created_cfg).st_mode) == 0o600

    bin_dir = fake_home / ".local" / "bin"
    for cmd in ("regista", "worker", "operaio-agy", "qwen-locale", "regista-promemoria"):
        link = bin_dir / cmd
        assert link.is_symlink(), "missing symlink %s" % link
        assert os.path.realpath(link) == os.path.realpath(repo_copy / "bin" / cmd)

    skill_link = fake_home / ".claude" / "skills" / "claudeberg"
    assert skill_link.is_symlink()
    assert os.path.realpath(skill_link) == os.path.realpath(repo_copy)

    # Second run must be idempotent and never overwrite an existing config.json.
    marker = '{"custom": true}\n'
    created_cfg.write_text(marker, encoding="utf-8")
    res2 = subprocess.run(
        ["bash", str(repo_copy / "install.sh"), "--yes", "--skill-link"],
        env=env,
        cwd=str(repo_copy),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res2.returncode == 0, res2.stdout + res2.stderr
    assert created_cfg.read_text(encoding="utf-8") == marker
