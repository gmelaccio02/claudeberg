"""Tests for qwen-locale pull (Range resume, SHA-256, disk space), chat, and recommend."""
import collections
import hashlib
import http.server
import importlib
import json
import os
import re
import shutil
import stat
import subprocess
import threading

import pytest

from conftest import write_config


class _RangeFileServer:
    """Local threaded HTTP server serving in-memory files with Range (206) support."""

    def __init__(self, files):
        self.files = dict(files)
        self.requests = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # noqa: A002
                return

            def do_GET(self):  # noqa: N802
                name = self.path.lstrip("/")
                range_hdr = self.headers.get("Range")
                outer.requests.append({"path": self.path, "range": range_hdr})
                if name not in outer.files:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = outer.files[name]
                total = len(data)
                if range_hdr:
                    m = re.match(r"^bytes=(\d+)-(\d*)$", range_hdr.strip())
                    if not m:
                        self.send_response(416)
                        self.send_header("Content-Range", "bytes */%d" % total)
                        self.end_headers()
                        return
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else (total - 1)
                    if start >= total or end < start:
                        self.send_response(416)
                        self.send_header("Content-Range", "bytes */%d" % total)
                        self.end_headers()
                        return
                    end = min(end, total - 1)
                    chunk = data[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return

                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                self.wfile.write(data)

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_port
        self._thread = threading.Thread(target=self._srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def url(self, name):
        return "http://127.0.0.1:%d/%s" % (self.port, name)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=5)


def test_pull_full_valid_sha256_and_config_catalog(isolated_env, tmp_path, capsys):
    ql = importlib.import_module("qwen_locale")
    payload = b"GGUF-FAKE-MODEL-CONTENT-" * 200
    digest = hashlib.sha256(payload).hexdigest()

    with _RangeFileServer({"tiny-model.gguf": payload}) as srv:
        # 1) Direct pull with --url, --sha256, --dest
        dest = tmp_path / "dl-direct"
        rc = ql.main(["pull", "--url", srv.url("tiny-model.gguf"), "--sha256", digest, "--dest", str(dest)])
        out = capsys.readouterr()
        assert rc == 0, out.err

        final_file = dest / "tiny-model.gguf"
        sha_file = dest / "tiny-model.gguf.sha256"
        part_file = dest / "tiny-model.gguf.part"
        assert final_file.is_file()
        assert final_file.read_bytes() == payload
        assert sha_file.is_file()
        assert sha_file.read_text(encoding="utf-8") == "%s  tiny-model.gguf\n" % digest
        assert not part_file.exists()
        assert "[pull]" in out.err
        if os.name != "nt":
            assert (stat.S_IMODE(os.stat(final_file).st_mode) & 0o111) == 0

        # 2) Named pull via config locale.modelli and locale.cartella_modelli
        cfg = isolated_env["cfg"]
        models_dir = tmp_path / "cfg-models"
        cfg["locale"]["cartella_modelli"] = str(models_dir)
        cfg["locale"]["modelli"] = {
            "tiny-alias": {
                "url": srv.url("tiny-model.gguf"),
                "sha256": digest,
                "file": "aliased.gguf",
            }
        }
        write_config(isolated_env["config_path"], cfg)

        rc2 = ql.main(["pull", "tiny-alias"])
        out2 = capsys.readouterr()
        assert rc2 == 0, out2.err
        aliased = models_dir / "aliased.gguf"
        assert aliased.is_file()
        assert aliased.read_bytes() == payload
        assert (models_dir / "aliased.gguf.sha256").read_text(encoding="utf-8") == "%s  aliased.gguf\n" % digest


def test_pull_wrong_sha256_removes_part_and_creates_no_final(isolated_env, tmp_path, capsys):
    ql = importlib.import_module("qwen_locale")
    payload = b"GGUF-CORRUPT-CHECK-" * 64
    wrong_sha = "0" * 64

    with _RangeFileServer({"bad.gguf": payload}) as srv:
        dest = tmp_path / "dl-bad"
        rc = ql.main(["pull", "--url", srv.url("bad.gguf"), "--sha256", wrong_sha, "--dest", str(dest)])
        out = capsys.readouterr()
        assert rc == 1
        assert "SHA-256" in out.err
        assert not (dest / "bad.gguf").exists()
        assert not (dest / "bad.gguf.sha256").exists()
        # Documented policy: corrupt .part is removed on SHA-256 mismatch.
        assert not (dest / "bad.gguf.part").exists()


def test_pull_resume_from_partial_part_with_range(isolated_env, tmp_path, capsys):
    ql = importlib.import_module("qwen_locale")
    payload = bytes(range(256)) * 20  # 5120 bytes
    digest = hashlib.sha256(payload).hexdigest()
    split_at = 1300

    dest = tmp_path / "dl-resume"
    dest.mkdir()
    part_file = dest / "resume.gguf.part"
    part_file.write_bytes(payload[:split_at])

    with _RangeFileServer({"resume.gguf": payload}) as srv:
        rc = ql.main(["pull", "--url", srv.url("resume.gguf"), "--sha256", digest, "--dest", str(dest)])
        out = capsys.readouterr()
        assert rc == 0, out.err

        assert len(srv.requests) == 1
        assert srv.requests[0]["range"] == "bytes=%d-" % split_at

        final_file = dest / "resume.gguf"
        assert final_file.is_file()
        assert final_file.read_bytes() == payload
        assert (dest / "resume.gguf.sha256").read_text(encoding="utf-8") == "%s  resume.gguf\n" % digest
        assert not part_file.exists()


def test_pull_checks_disk_space_before_download(isolated_env, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("REGISTA_LANG", "it")
    ql = importlib.import_module("qwen_locale")
    payload = b"X" * 4096
    digest = hashlib.sha256(payload).hexdigest()
    Usage = collections.namedtuple("Usage", ["total", "used", "free"])

    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(10000, 9990, 10))
    with _RangeFileServer({"big.gguf": payload}) as srv:
        dest = tmp_path / "dl-nospace"
        rc = ql.main(["pull", "--url", srv.url("big.gguf"), "--sha256", digest, "--dest", str(dest)])
        out = capsys.readouterr()
        assert rc == 1
        assert "spazio su disco insufficiente" in out.err.lower()
        assert not (dest / "big.gguf").exists()
        assert not (dest / "big.gguf.part").exists()


def test_chat_opens_browser_with_simulated_running_server(isolated_env, monkeypatch, capsys):
    ql = importlib.import_module("qwen_locale")
    cfg = isolated_env["cfg"]
    cfg["locale"]["host"] = "127.0.0.1"
    cfg["locale"]["porta"] = 18788
    write_config(isolated_env["config_path"], cfg)

    # Simulate an already-running server matching the configured small model.
    small_model = ql._percorso_modello(cfg["locale"])
    monkeypatch.setattr(ql, "server_vivo", lambda _L, _c=None: True)
    monkeypatch.setattr(ql, "_verifica_auth_server", lambda _c, _L: "ok")
    monkeypatch.setattr(ql, "_server_gestito_vivo", lambda _c: True)
    monkeypatch.setattr(ql, "server_occupato", lambda _L, _c=None: False)
    monkeypatch.setattr(ql, "modello_corrente", lambda _c: small_model)
    monkeypatch.setattr(ql, "_leggi_api_key", lambda _c: "fake-token")

    opened = []
    monkeypatch.setattr(ql.webbrowser, "open", lambda u: opened.append(u) or True)

    rc = ql.main(["chat", "--livello", "basso"])
    out = capsys.readouterr()
    expected_url = "http://127.0.0.1:18788/"
    assert rc == 0, out.err
    assert out.out.strip() == expected_url
    assert opened == [expected_url]

    # --no-browser prints the URL without calling webbrowser.open
    opened.clear()
    rc2 = ql.main(["chat", "--livello", "basso", "--no-browser"])
    out2 = capsys.readouterr()
    assert rc2 == 0, out2.err
    assert out2.out.strip() == expected_url
    assert opened == []


@pytest.mark.parametrize(
    "ram_gb,expected_tier,expected_size",
    [
        (8.0, "<=8 GB", "1-4B"),
        (16.0, "16 GB", "4-9B"),
        (32.0, "32 GB", "14B"),
        (64.0, "64+ GB", "30B"),
        (128.0, "64+ GB", "30B"),
    ],
)
def test_recommend_with_simulated_ram(isolated_env, monkeypatch, capsys, ram_gb, expected_tier, expected_size):
    ql = importlib.import_module("qwen_locale")
    monkeypatch.setattr(ql, "ram_totale_gb", lambda: ram_gb)
    monkeypatch.setattr(
        ql,
        "rileva_gpu",
        lambda: {"presente": True, "tipo": "cuda", "dettaglio": "Fake RTX GPU (16384 MiB)"},
    )

    rc = ql.main(["recommend"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    assert expected_tier in out.out
    assert expected_size in out.out
    assert "Fake RTX GPU" in out.out

    rc_json = ql.main(["recommend", "--json"])
    out_json = capsys.readouterr()
    assert rc_json == 0, out_json.err
    data = json.loads(out_json.out)
    assert data["ram_totale_gb"] == ram_gb
    assert data["fascia_ram"] == expected_tier
    assert expected_size in data["taglia"]
    assert data["gpu"]["presente"] is True
    assert data["gpu"]["tipo"] == "cuda"


def test_chat_copy_key_uses_pbcopy_without_printing_key(isolated_env, monkeypatch, capsys):
    ql = importlib.import_module("qwen_locale")
    cfg = isolated_env["cfg"]
    cfg["locale"]["host"] = "127.0.0.1"
    cfg["locale"]["porta"] = 18789
    write_config(isolated_env["config_path"], cfg)
    small_model = ql._percorso_modello(cfg["locale"])
    monkeypatch.setattr(ql, "server_vivo", lambda _L, _c=None: True)
    monkeypatch.setattr(ql, "_verifica_auth_server", lambda _c, _L: "ok")
    monkeypatch.setattr(ql, "_server_gestito_vivo", lambda _c: True)
    monkeypatch.setattr(ql, "server_occupato", lambda _L, _c=None: False)
    monkeypatch.setattr(ql, "modello_corrente", lambda _c: small_model)
    monkeypatch.setattr(ql, "_leggi_api_key", lambda _c: "chiave-finta-xyz")
    key_paths = []
    orig_path = ql._path_api_key

    def finto_path(c):
        p = orig_path(c)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("chiave-finta-xyz\n")
        key_paths.append(p)
        return p

    monkeypatch.setattr(ql, "_path_api_key", finto_path)
    monkeypatch.setattr(ql.sys, "platform", "darwin")
    copied = []

    vero_run = subprocess.run

    def finto_run(cmd, **kw):
        if cmd and cmd[0] != "pbcopy":  # e.g. icacls on Windows (private data dirs)
            return vero_run(cmd, **kw)
        copied.append((cmd, kw.get("input")))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(ql.subprocess, "run", finto_run)
    rc = ql.main(["chat", "--no-browser", "--copy-key"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    assert copied == [(["pbcopy"], "chiave-finta-xyz")]
    assert "chiave-finta-xyz" not in out.out + out.err
    assert key_paths[0] in out.err
    assert "401" in out.err

    # without the flag nothing is copied, only the tip is shown
    copied.clear()
    rc = ql.main(["chat", "--no-browser"])
    out = capsys.readouterr()
    assert rc == 0 and copied == []
    assert "--copy-key" in out.err
