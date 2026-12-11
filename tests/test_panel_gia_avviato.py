"""R1: `regista pannello` con la porta gia' occupata (pannello vivo o altro processo) e file token runtime."""
import importlib
import os
import socket
import stat
import sys
import threading

from conftest import SCRIPTS_DIR

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _pannello_vivo():
    panel = importlib.import_module("pannello_server")
    srv = panel.crea_server(porta=0, demo=True)
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    th.start()
    return panel, srv, th


def _ferma(srv, th):
    srv.shutdown()
    srv.server_close()
    th.join(timeout=5)
    srv.chiudi_demo()


def test_already_running_with_valid_saved_token_reuses_url(isolated_env, tmp_path, monkeypatch, capsys):
    panel, srv, th = _pannello_vivo()
    try:
        porta = srv.server_port
        tp = tmp_path / "pannello.token"
        tp.write_text(srv.regista_token + "\n", encoding="utf-8")
        aperti = []
        monkeypatch.setattr(panel.webbrowser, "open", lambda u: aperti.append(u) or True)
        rc = panel.avvia(porta, apri_browser=True, token_path=str(tp))
        out = capsys.readouterr()
        url = "http://127.0.0.1:%d/#t=%s" % (porta, srv.regista_token)
        assert rc == 0
        assert url in out.out
        assert aperti == [url]
        # --no-browser: stesso URL, nessun browser
        aperti.clear()
        assert panel.avvia(porta, apri_browser=False, token_path=str(tp)) == 0
        assert aperti == []
    finally:
        _ferma(srv, th)


def test_busy_port_with_wrong_or_missing_token_fails_cleanly(isolated_env, tmp_path, capsys):
    panel, srv, th = _pannello_vivo()
    try:
        tp = tmp_path / "pannello.token"
        tp.write_text("token-finto-sbagliato\n", encoding="utf-8")
        rc = panel.avvia(srv.server_port, apri_browser=False, token_path=str(tp))
        err = capsys.readouterr().err
        assert rc != 0
        assert "--port" in err and "Traceback" not in err
        rc = panel.avvia(srv.server_port, apri_browser=False, token_path=str(tmp_path / "assente"))
        assert rc != 0
    finally:
        _ferma(srv, th)


def test_busy_port_by_foreign_process(isolated_env, tmp_path, capsys):
    panel = importlib.import_module("pannello_server")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        rc = panel.avvia(s.getsockname()[1], apri_browser=False, token_path=str(tmp_path / "t"))
        assert rc != 0
        assert "--port" in capsys.readouterr().err
    finally:
        s.close()


def test_token_file_private_and_removed_on_shutdown(isolated_env, tmp_path, monkeypatch, capsys):
    panel = importlib.import_module("pannello_server")
    tp = tmp_path / "rt" / "pannello.token"
    tp.parent.mkdir()
    visto = {}

    def finto_serve(self, *a, **k):
        visto["token"] = tp.read_text(encoding="utf-8").strip()
        visto["mode"] = stat.S_IMODE(os.stat(tp).st_mode)
        visto["atteso"] = self.regista_token
        raise KeyboardInterrupt

    monkeypatch.setattr(panel._ServerPannello, "serve_forever", finto_serve)
    rc = panel.avvia(0, apri_browser=False, token_path=str(tp))
    assert rc == 0
    assert visto["token"] == visto["atteso"]
    if os.name != "nt":
        assert visto["mode"] == 0o600
    assert not tp.exists()


def test_default_token_path_in_data_dir(isolated_env):
    panel = importlib.import_module("pannello_server")
    p = panel.percorso_token(8799)
    assert p.endswith("pannello-8799.token")
    assert os.path.isdir(os.path.dirname(p))
