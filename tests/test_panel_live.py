"""Scheda «Agenti live»: script opzionale, operai in corso, errori leggibili."""
import importlib
import json
import os
import sys

import pytest
from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts"))
S = importlib.import_module("pannello_server")


@pytest.fixture
def senza_operai(monkeypatch):
    monkeypatch.setattr(S, "_operai_live", lambda cfg: [])


def _script(tmp_path, corpo):
    f = tmp_path / "live.py"
    f.write_text("#!%s\n%s\n" % (sys.executable, corpo), encoding="utf-8")
    f.chmod(0o700)
    return {"pannello": {"script_diretta": str(f)}}


def test_non_configurato(senza_operai):
    d = S._stato_live({})
    assert d["configurato"] is False and d["gruppi"] == [] and d["errore"] == ""


@pytest.mark.skipif(os.name == "nt", reason="script con shebang")
def test_script_valido_e_campi_puliti(tmp_path, senza_operai):
    dati = {"gruppi": [{"titolo": "G", "voci": [{"nome": "A", "stato": "boh", "righe": list("0123456789"), "extra": 1},
                                                 "rotta"]}]}
    d = S._stato_live(_script(tmp_path, "import sys\nassert sys.argv[1:] == ['--json']\nprint(%r)" % json.dumps(dati)))
    voce = d["gruppi"][0]["voci"]
    assert len(voce) == 1 and voce[0]["stato"] == "fermo" and len(voce[0]["righe"]) == 8 and "extra" not in voce[0]


@pytest.mark.skipif(os.name == "nt", reason="script con shebang")
@pytest.mark.parametrize("corpo", ["print('non json')", "raise SystemExit('guasto')", "print('[]')"])
def test_script_rotto_non_blocca(tmp_path, senza_operai, corpo):
    d = S._stato_live(_script(tmp_path, corpo))
    assert d["gruppi"] == [] and (d["errore"] or corpo == "print('[]')")


def test_demo_solo_dati_finti(monkeypatch):
    def vietato(cfg):
        raise AssertionError("la demo non deve leggere gli operai veri")
    monkeypatch.setattr(S, "_operai_live", vietato)
    d = S._stato_live({"pannello": {"script_diretta": "/non/esiste"}}, demo=True)
    assert d["gruppi"][0]["voci"] and d["operai"] == []
