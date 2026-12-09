"""Tests for difficulty rubric parsing and boundary calculation."""
import copy

import pytest


def test_leggi_rubrica_valid_and_invalid(isolated_env):
    X = isolated_env["estensioni"]

    assert X.leggi_rubrica("0,0,0") == (0, 0, 0)
    assert X.leggi_rubrica(" 1 , 2 , 0 ") == (1, 2, 0)
    assert X.leggi_rubrica("2,2,2") == (2, 2, 2)

    for bad in ("", "0,0", "0,0,0,0", "3,0,0", "-1,0,0", "a,1,0", "1;1;1"):
        with pytest.raises(ValueError):
            X.leggi_rubrica(bad)


def test_calcola_rubrica_boundaries(isolated_env):
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]  # facile_max=2, media_max=5, file_soglie=[1,4], contesto_soglie_k=[20,100]

    r_easy_min = X.calcola_rubrica(cfg, (0, 0, 0), n_file=1, ctx_tok=5000)
    assert r_easy_min["totale"] == 0
    assert r_easy_min["difficolta"] == "facile"
    assert r_easy_min["giudizio_pieno"] is False

    r_easy_max = X.calcola_rubrica(cfg, (1, 1, 0), n_file=1, ctx_tok=19999)
    assert r_easy_max["file"] == 0
    assert r_easy_max["contesto"] == 0
    assert r_easy_max["totale"] == 2
    assert r_easy_max["difficolta"] == "facile"

    r_med_min = X.calcola_rubrica(cfg, (1, 1, 1), n_file=1, ctx_tok=0)
    assert r_med_min["totale"] == 3
    assert r_med_min["difficolta"] == "media"

    r_med_max = X.calcola_rubrica(cfg, (2, 2, 1), n_file=1, ctx_tok=0)
    assert r_med_max["totale"] == 5
    assert r_med_max["difficolta"] == "media"

    r_hard_min = X.calcola_rubrica(cfg, (2, 2, 1), n_file=2, ctx_tok=0)
    assert r_hard_min["file"] == 1
    assert r_hard_min["totale"] == 6
    assert r_hard_min["difficolta"] == "difficile"


def test_calcola_rubrica_file_and_context_thresholds(isolated_env):
    X = isolated_env["estensioni"]
    cfg = isolated_env["cfg"]

    assert X.calcola_rubrica(cfg, (0, 0, 0), n_file=1, ctx_tok=0)["file"] == 0
    assert X.calcola_rubrica(cfg, (0, 0, 0), n_file=2, ctx_tok=0)["file"] == 1
    assert X.calcola_rubrica(cfg, (0, 0, 0), n_file=4, ctx_tok=0)["file"] == 1
    assert X.calcola_rubrica(cfg, (0, 0, 0), n_file=5, ctx_tok=0)["file"] == 2

    assert X.calcola_rubrica(cfg, (0, 0, 0), n_file=0, ctx_tok=19999)["contesto"] == 0
    assert X.calcola_rubrica(cfg, (0, 0, 0), n_file=0, ctx_tok=20000)["contesto"] == 1
    assert X.calcola_rubrica(cfg, (0, 0, 0), n_file=0, ctx_tok=100000)["contesto"] == 1
    assert X.calcola_rubrica(cfg, (0, 0, 0), n_file=0, ctx_tok=100001)["contesto"] == 2


def test_calcola_rubrica_full_judgment_and_roles(isolated_env):
    X = isolated_env["estensioni"]
    cfg = copy.deepcopy(isolated_env["cfg"])
    # Raise media_max above 6 to prove full judgment (2+2+2=6) still forces "difficile".
    cfg["instradamento"]["rubrica"]["media_max"] = 7
    cfg["instradamento"]["rubrica"]["difficile_se_giudizio_pieno"] = True

    res = X.calcola_rubrica(cfg, (2, 2, 2), n_file=0, ctx_tok=0)
    assert res["totale"] == 6
    assert res["giudizio_pieno"] is True
    assert res["difficolta"] == "difficile"

    # Exam / final role forces rischio=2, turning (2,2,0) into full judgment.
    res_exam = X.calcola_rubrica(cfg, (2, 2, 0), n_file=0, ctx_tok=0, ruolo="esame")
    assert res_exam["rischio"] == 2
    assert res_exam["giudizio_pieno"] is True
    assert res_exam["difficolta"] == "difficile"

    res_final = X.calcola_rubrica(cfg, (0, 0, 0), n_file=0, ctx_tok=0, ruolo="finale")
    assert res_final["rischio"] == 2
