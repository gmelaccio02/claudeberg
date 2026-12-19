"""Estensioni di Steven Claudeberg: esiti e bilancio, piani ripristinabili, verificatori a zero token, stima token.

Comandi (via `regista`, alias inglesi tra parentesi):
  regista esito (outcome) ID ok|rifatto|scartato [--nota/--note TESTO]
  regista bilancio (report) [--giorni/--days 7] [--json]
  regista piano (plan) [elenco|list]
  regista piano (plan) nuovo|new "tema"
  regista piano (plan) mostra|show FILE
  regista piano (plan) segna|mark FILE ID STATO   (da-fare|in-corso|fatto|bloccato / todo|in-progress|done|blocked)
  regista controlla (check) sezioni|sections FILE --min N [--modello/--pattern REGEX] [--id ID]
  regista controlla (check) json FILE [--chiavi/--keys a,b,c] [--id ID]
  regista controlla (check) parole|words FILE --max N [--modello/--pattern REGEX] [--id ID]
  regista controlla (check) link|links FILE [--id ID]
  regista controlla (check) esiste|exists FILE [FILE ...] [--id ID]
  regista controlla (check) perimetro|scope DIR --dal/--since "AAAA-MM-GG HH:MM" [--consentiti/--allowed f1,f2] [--id ID]
  regista misura (measure) FILE_O_DIR [FILE_O_DIR ...]
"""
import datetime as dt
import hashlib
import json
import math
import os
import re
import secrets
import stat
import sys
import time
import types
from urllib.parse import unquote

_QUI = os.path.dirname(os.path.abspath(__file__))
if _QUI not in sys.path:
    sys.path.insert(0, _QUI)
import _i18n as I18N  # noqa: E402
import _piattaforma as PLAT  # noqa: E402  (primitive multipiattaforma)

t = I18N.t

STATI = ("da-fare", "in-corso", "fatto", "bloccato")
_STATI_ALIAS = {"todo": "da-fare", "in-progress": "in-corso", "done": "fatto", "blocked": "bloccato"}


def _fornitori_claude_cfg(cfg):
    propri = (cfg.get("registi") or {}).get("claude", {}).get("fornitori_propri")
    if isinstance(propri, list) and propri:
        return [n for n in (cfg.get("fornitori") or {}) if n in propri]
    return [n for n, f in (cfg.get("fornitori") or {}).items()
            if isinstance(f, dict) and f.get("parser") == "claude-stream"]


# ---------------------------------------------------------------- esiti e bilancio
def _registro(R, cfg):
    p = os.path.join(R.cartella_dati(cfg), "registro.jsonl")
    voci = []
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            for r in fh:
                try:
                    voci.append(json.loads(r))
                except ValueError:
                    pass
    return voci


def cmd_esito(R, a):
    cfg = R.carica_config()
    try:
        ident = R.nome_sicuro(a.id, "id")
    except ValueError as e:
        print(t("common.error_prefix", msg=e), file=sys.stderr)
        return 2
    R.registra(cfg, {"evento": "esito", "id": ident, "esito_regista": a.valore, "nota": (a.nota or "")[:300]})
    if a.valore in ("rifatto", "scartato"):
        cache_invalida_per_id(R, cfg, ident)
    print(t("estensioni.outcome_recorded", id=ident, val=a.valore))
    return 0


_APGR_TAUS = tuple(round(0.60 + j * (0.96 - 0.60) / 9.0, 4) for j in range(10))
_APGR_INDICI_5 = (0, 2, 4, 7, 9)


def _teq_uso(uso):
    if not isinstance(uso, dict):
        return 0.0
    return ((uso.get("output") or 0) + 0.1 * (uso.get("input") or 0)) / 1000.0


def _carica_preferenze(R, cfg, baseline_chiave):
    """Legge preferenze.jsonl (se presente) e aggrega vittorie/pareggi verso baseline_chiave."""
    I = _I(cfg)
    pref_cfg = I.get("preferenze") if isinstance(I.get("preferenze"), dict) else {}
    if pref_cfg.get("attivo") is False:
        return {}
    # solo un nome di file dentro la cartella dati (niente percorsi o "..")
    fname = os.path.basename(str(pref_cfg.get("file") or "")) or "preferenze.jsonl"
    path = os.path.join(R.cartella_dati(cfg), fname)
    if not os.path.exists(path):
        return {}
    peso = float(pref_cfg["peso"]) if _num(pref_cfg.get("peso")) else 0.75
    stats = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for riga in fh:
                try:
                    v = json.loads(riga)
                except ValueError:
                    continue
                if not isinstance(v, dict):
                    continue
                ba, bb = v.get("braccio_a"), v.get("braccio_b")
                vinc = v.get("vincitore")
                if not ba or not bb or vinc is None:
                    continue
                vinc_s = str(vinc).strip().lower()
                macro = v.get("macro") or (macro_di(cfg, v.get("categoria")) if v.get("categoria") else None)
                diff = v.get("difficolta")
                # Determina se il braccio economico (diverso dalla baseline forte) ha vinto/pareggiato o perso
                if bb == baseline_chiave and ba != baseline_chiave:
                    arm = ba
                    ok_rel = vinc_s in ("a", "1", "pareggio", "tie", ba.lower())
                elif ba == baseline_chiave and bb != baseline_chiave:
                    arm = bb
                    ok_rel = vinc_s in ("b", "2", "pareggio", "tie", bb.lower())
                else:
                    continue
                for pk in ((arm, macro, diff), (arm, macro), (arm, None)):
                    if len(pk) == 3 and (pk[1] is None or pk[2] is None):
                        continue
                    if len(pk) == 2 and pk[1] is None:
                        continue
                    g = stats.setdefault(pk, {"pos": 0.0, "neg": 0.0, "n": 0})
                    if ok_rel:
                        g["pos"] += peso
                    else:
                        g["neg"] += peso
                    g["n"] += 1
    except OSError:
        return {}
    return stats


def _risolvi_braccio_chiave(cfg, chiave):
    """Risolve 'pid:effort' in un dizionario braccio, o None se non valido/assente."""
    if not isinstance(chiave, str) or ":" not in chiave:
        return None
    pid, eff = chiave.split(":", 1)
    mod = (cfg.get("profili") or {}).get("modelli") or {}
    forn = cfg.get("fornitori") or {}
    if pid in mod and isinstance(mod[pid], dict) and mod[pid].get("fornitore") in forn:
        return risolvi_braccio(cfg, pid, eff)
    return None


def _stima_tok_braccio(cfg, st, b, macro):
    K = _I(cfg).get("costo") or {}
    molt = _ordine_effort(cfg)
    T, _ = _stima(
        cfg, st["tok"], b["chiave"], macro, b["pid"], b["effort_nome"],
        K.get("token_iniziali_k"),
        priore=(float(K.get("token_predefiniti_k", 30)) * molt.get(b["effort_nome"], 1.0), ""),
    )
    if _num(T) and T > 0:
        return float(T)
    return float(K.get("token_predefiniti_k", 30)) * molt.get(b["effort_nome"], 1.0)


def _q_beta_braccio(cfg, st, b, cat, macro, diff, pref_stats=None):
    Q = _I(cfg).get("qualita") or {}
    punt = b["punteggi"].get(cat) if cat else None
    if punt is None and b["punteggi"]:
        punt = sum(b["punteggi"].values()) / float(len(b["punteggi"]))
    delta = (Q.get("delta_effort") or {}).get(b["effort_nome"], 0)
    soglia = (Q.get("soglie") or {}).get(diff, 4)
    p0 = p0_da_margine(cfg, punt + delta, soglia) if punt is not None else Q.get("p0_altrimenti", 0.15)
    n0 = Q.get("priore_n0", 6)
    al, be = n0 * p0, n0 * (1.0 - p0)
    if st["gate"]["attivo"]:
        g = st["qualita"].get((b["chiave"], macro, diff)) or {"pos": 0.0, "neg": 0.0}
        al += g["pos"]
        be += g["neg"]
    usato_pref = False
    if pref_stats:
        for pk in ((b["chiave"], macro, diff), (b["chiave"], macro), (b["chiave"], None)):
            ps = pref_stats.get(pk)
            if ps and ps["n"] > 0:
                al += ps["pos"]
                be += ps["neg"]
                usato_pref = True
                break
    q = (al / (al + be)) if (al + be) > 0 else p0
    return max(0.0, min(1.0, float(q))), usato_pref


def _integra_trapezi_fascia(punti, lo, hi):
    """Integra una curva [(c, y)] sulla fascia [lo, hi] con regola dei trapezi, normalizzata su (hi - lo)."""
    if not punti or hi <= lo:
        return None
    by_c = {}
    for c, y in punti:
        cc = max(0.0, min(1.0, float(c)))
        yy = max(0.0, min(1.0, float(y)))
        k = round(cc, 9)
        if k not in by_c or yy > by_c[k]:
            by_c[k] = yy
    pts = sorted(by_c.items())
    if pts[0][0] > 0.0:
        pts.insert(0, (0.0, 0.0))
    if pts[-1][0] < 1.0:
        pts.append((1.0, 1.0))

    def interp(x):
        if x <= pts[0][0]:
            return pts[0][1]
        if x >= pts[-1][0]:
            return pts[-1][1]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
            if x0 <= x <= x1:
                if x1 == x0:
                    return max(y0, y1)
                return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
        return pts[-1][1]

    seg = [(lo, interp(lo))]
    for x, y in pts:
        if lo < x < hi:
            seg.append((x, y))
    seg.append((hi, interp(hi)))
    area = 0.0
    for (x0, y0), (x1, y1) in zip(seg, seg[1:], strict=False):
        area += 0.5 * (y0 + y1) * (x1 - x0)
    return max(0.0, min(1.0, area / (hi - lo)))


def calcola_confronto_router(R, cfg, voci_finestra, tutte_voci=None, baseline=None,
                             escludi_forzati=None, fascia_apgr=None):
    """Funzione 8: misura offline del router contro baseline forte (default gemini-neon:high)
    e baseline economica (piu' economico ammesso), con PGR e curva APGR-Q. Zero chiamate a modelli."""
    I = _I(cfg)
    mis = cfg.get("misura") or {}
    bracci_cfg = tutti_i_bracci(cfg)
    if not bracci_cfg:
        return None
    baseline_req = baseline or mis.get("baseline_forte") or "gemini-neon:high"
    b_forte = _risolvi_braccio_chiave(cfg, baseline_req)
    baseline_fallback = False
    if b_forte is None:
        attivi = [b for b in bracci_cfg if b["attivo"] and (cfg.get("fornitori") or {}).get(b["fornitore"], {}).get("attivo", True)]
        pool_fb = attivi or bracci_cfg
        b_forte = max(
            pool_fb,
            key=lambda b: (
                (sum(b["punteggi"].values()) / float(len(b["punteggi"]))) if b["punteggi"] else 0.0,
                float(capacita(cfg, b["pid"]).get("peso", 1.0)),
                b["chiave"],
            ),
        )
        baseline_fallback = True
    if escludi_forzati is None:
        escludi_forzati = bool(mis.get("escludi_forzati", True))
    if fascia_apgr is None:
        fc = mis.get("apgr_fascia_costo")
        if isinstance(fc, (list, tuple)) and len(fc) == 2 and _num(fc[0]) and _num(fc[1]) and 0 <= fc[0] < fc[1] <= 1:
            fascia_apgr = (float(fc[0]), float(fc[1]))
        else:
            fascia_apgr = (0.2, 0.8)
    else:
        fascia_apgr = (float(fascia_apgr[0]), float(fascia_apgr[1]))
    campioni_min = int(mis["campioni_min_confronto"]) if _num(mis.get("campioni_min_confronto")) else 10

    tutte_voci = tutte_voci if tutte_voci is not None else _registro(R, cfg)
    st = statistiche(R, cfg, voci=tutte_voci)
    em = mappa_etichette(cfg)
    esiti_reg = {
        v["id"]: v["esito_regista"]
        for v in tutte_voci
        if isinstance(v, dict) and v.get("evento") == "esito" and v.get("id")
    }
    pref_stats = _carica_preferenze(R, cfg, b_forte["chiave"])

    Q_quota = I.get("quota") or {}
    base_lam_map = Q_quota.get("base_lambda") or {}
    Q_qual = I.get("qualita") or {}
    REQ = I.get("requisiti") or {}
    CA = I.get("cascata") or {}
    tol_casc = float(CA["tolleranza_q"]) if _num(CA.get("tolleranza_q")) else 0.15
    frac_ctx = float(REQ["contesto_frazione_max"]) if _num(REQ.get("contesto_frazione_max")) else 0.6
    pat_strum = REQ.get("pattern_strumenti_compito") or ""
    cat_strum = set(REQ.get("categorie_con_strumenti") or [])
    cat_vis = set(REQ.get("categorie_con_visione") or [])
    cats_note = set(((cfg.get("profili") or {}).get("categorie") or {}).keys())
    forn_cfg = cfg.get("fornitori") or {}
    bracci_attivi = [
        b for b in bracci_cfg
        if b["attivo"] and forn_cfg.get(b["fornitore"], {}).get("attivo", True)
    ]
    if not bracci_attivi:
        bracci_attivi = list(bracci_cfg)

    def peso_di(braccio_key, forn_nome):
        if braccio_locale(cfg, forn_nome):
            return 0.0
        if isinstance(braccio_key, str) and ":" in braccio_key:
            pid = braccio_key.split(":", 1)[0]
            pv = capacita(cfg, pid).get("peso")
            if _num(pv):
                return float(pv)
        return 1.0

    def base_lam_di(forn_nome):
        if braccio_locale(cfg, forn_nome):
            return 0.0
        v = base_lam_map.get(forn_nome, 1.0)
        return float(v) if _num(v) else 1.0

    # Raggruppa per id nella finestra
    gruppi = {}
    ordine_id = []
    for idx, v in enumerate(voci_finestra):
        if not isinstance(v, dict) or v.get("evento"):
            continue
        gid = v.get("id") or ("_anon_%d" % idx)
        if gid not in gruppi:
            gruppi[gid] = []
            ordine_id.append(gid)
        gruppi[gid].append(v)

    escluse = {
        "prova": 0,
        "diretta": 0,
        "verificatore": 0,
        "controllo_rotto": 0,
        "config": 0,
        "pre_motore": 0,
        "forzato": 0,
    }
    chiamate_ver_incluse = 0
    deleghe_ok_pool = []

    for gid in ordine_id:
        grp = gruppi[gid]
        verifs = [r for r in grp if r.get("ruolo") == "verificatore"]
        operai = [r for r in grp if r.get("ruolo") != "verificatore"]
        if not operai:
            escluse["verificatore"] += len(verifs)
            continue
        if any(r.get("prova") for r in operai):
            escluse["prova"] += 1
            continue
        if any(r.get("diretta") for r in operai):
            escluse["diretta"] += 1
            continue
        if any(r.get("cache_hit") for r in operai):
            continue
        if any(r.get("esito") == "controllo-rotto" or r.get("esito_qualita") == "controllo-rotto" for r in operai):
            escluse["controllo_rotto"] += 1
            continue
        if any(r.get("esito_qualita") == "controllo-sospetto" for r in operai) and gid not in esiti_reg:
            escluse["controllo_rotto"] += 1
            continue
        if all(r.get("esito") == "config" for r in operai):
            escluse["config"] += 1
            continue
        # Risolvi braccio per ogni tentativo operaio
        operai_validi = [r for r in operai if r.get("esito") not in ("config", "controllo-rotto") and r.get("fornitore")]
        if not operai_validi:
            escluse["pre_motore"] += 1
            continue
        arm_per_rec = []
        for r in operai_validi:
            k = r.get("braccio") or em.get((r.get("fornitore"), r.get("modello") or r.get("livello")))
            arm_per_rec.append(k)
        has_router_fields = any(
            r.get("spiegazione") is not None
            or r.get("difficolta") is not None
            or r.get("q_stimata") is not None
            or r.get("lambda") is not None
            or r.get("costo_atteso") is not None
            or r.get("forzato") is not None
            for r in operai_validi
        )
        if not any(arm_per_rec) or not has_router_fields:
            escluse["pre_motore"] += 1
            continue
        if escludi_forzati and any(r.get("forzato") for r in operai_validi):
            escluse["forzato"] += 1
            continue
        chiamate_ver_incluse += len(verifs)
        deleghe_ok_pool.append((gid, operai_validi, arm_per_rec, verifs))

    def _risultato_vuoto():
        return {
            "attivo": True,
            "baseline_forte": baseline_req,
            "baseline_forte_effettiva": b_forte["chiave"],
            "baseline_fallback": baseline_fallback,
            "deleghe_confrontate": 0,
            "deleghe_valutate": 0,
            "deleghe_osservate_su_forte": 0,
            "deleghe_osservate_su_econ": 0,
            "deleghe_con_preferenze": 0,
            "chiamate_verificatore_incluse": chiamate_ver_incluse,
            "escludi_forzati": escludi_forzati,
            "escluse": escluse,
            "campioni_min": campioni_min,
            "bassa_significativita": True,
            "righe": {
                "economico": {"costo_quota": 0.0, "costo_quota_base": 0.0, "risparmio_vs_forte_pct": None,
                              "risparmio_vs_forte_base_pct": None, "successo": None},
                "router": {"costo_quota": 0.0, "costo_quota_base": 0.0, "risparmio_vs_forte_pct": None,
                           "risparmio_vs_forte_base_pct": None, "successo": None},
                "forte": {"costo_quota": 0.0, "costo_quota_base": 0.0, "risparmio_vs_forte_pct": None,
                          "risparmio_vs_forte_base_pct": None, "successo": None},
            },
            "pgr": None,
            "pgr_motivo": "no_data",
            "apgr_q": None,
            "apgr_fascia_costo": [fascia_apgr[0], fascia_apgr[1]],
            "curva_apgr": [],
        }

    if not deleghe_ok_pool:
        return _risultato_vuoto()

    c_obs_tot = 0.0
    c_obs_base_tot = 0.0
    c_forte_tot = 0.0
    c_forte_base_tot = 0.0
    c_econ_tot = 0.0
    c_econ_base_tot = 0.0

    val_router = []
    val_forte = []
    val_econ = []
    obs_su_forte = 0
    obs_su_econ = 0
    con_pref = 0

    # Dati per la simulazione offline APGR-Q
    sim_deleghe = []

    for gid, operai_validi, arm_per_rec, verifs in deleghe_ok_pool:
        # 1. Costo osservato (tutti i tentativi operai + eventuali verificatori)
        lam_per_forn = {}
        for r in operai_validi:
            fn = r.get("fornitore")
            if fn and _num(r.get("lambda")):
                lam_per_forn[fn] = float(r["lambda"])
        c_obs_i = 0.0
        c_obs_base_i = 0.0
        for r, arm_k in zip(operai_validi, arm_per_rec, strict=False):
            fn = r["fornitore"]
            teq = _teq_uso(r.get("uso"))
            bl = base_lam_di(fn)
            lam_k = float(r["lambda"]) if _num(r.get("lambda")) else bl
            pw = peso_di(arm_k, fn)
            c_obs_i += lam_k * pw * teq
            c_obs_base_i += bl * pw * teq
        for rv in verifs:
            fn = rv.get("fornitore")
            if not fn:
                continue
            arm_v = rv.get("braccio") or em.get((fn, rv.get("modello") or rv.get("livello")))
            teq = _teq_uso(rv.get("uso"))
            bl = base_lam_di(fn)
            lam_v = float(rv["lambda"]) if _num(rv.get("lambda")) else lam_per_forn.get(fn, bl)
            pw = peso_di(arm_v, fn)
            c_obs_i += lam_v * pw * teq
            c_obs_base_i += bl * pw * teq

        # 2. Tentativo rappresentativo (ultimo ok, altrimenti ultimo)
        idx_rep = None
        for j in range(len(operai_validi) - 1, -1, -1):
            if operai_validi[j].get("esito") == "ok" and arm_per_rec[j]:
                idx_rep = j
                break
        if idx_rep is None:
            for j in range(len(operai_validi) - 1, -1, -1):
                if arm_per_rec[j]:
                    idx_rep = j
                    break
        if idx_rep is None:
            idx_rep = len(operai_validi) - 1
        rep = operai_validi[idx_rep]
        arm_obs = arm_per_rec[idx_rep]
        cat_i = rep.get("categoria") or (rep.get("tipo") if rep.get("tipo") in cats_note else None)
        macro_i = rep.get("macro") or (macro_di(cfg, cat_i) if cat_i else None)
        diff_i = rep.get("difficolta") or "media"
        ruolo_i = rep.get("ruolo") or ("esame" if cat_i == "esami" else "normale")
        ctrl_i = rep.get("controllo") or "regista"
        teq_rep = _teq_uso(rep.get("uso"))
        if teq_rep <= 0.0:
            teq_rep = sum(_teq_uso(r.get("uso")) for r in operai_validi)

        # Scala token del braccio osservato per riscalare i controfattuali
        b_obs_desc = _risolvi_braccio_chiave(cfg, arm_obs)
        if b_obs_desc is None and isinstance(arm_obs, str) and ":" in arm_obs:
            p_o, e_o = arm_obs.split(":", 1)
            b_obs_desc = {"chiave": arm_obs, "pid": p_o, "effort_nome": e_o, "fornitore": rep["fornitore"]}
        s_obs = _stima_tok_braccio(cfg, st, b_obs_desc, macro_i) if b_obs_desc else None

        def stima_teq_per(b, arm_obs=arm_obs, teq_rep=teq_rep, s_obs=s_obs, macro_i=macro_i):
            if b["chiave"] == arm_obs and teq_rep > 0.0:
                return teq_rep
            s_b = _stima_tok_braccio(cfg, st, b, macro_i)
            if teq_rep > 0.0 and s_obs and s_obs > 0.0:
                return teq_rep * (s_b / s_obs)
            return s_b if teq_rep > 0.0 else 0.0

        def lam_per(b, lam_per_forn=lam_per_forn):
            fn = b["fornitore"]
            if braccio_locale(cfg, fn):
                return 0.0
            if fn in lam_per_forn:
                return lam_per_forn[fn]
            return base_lam_di(fn)

        def costo_per(b):
            t_est = stima_teq_per(b)
            pw = peso_di(b["chiave"], b["fornitore"])
            return lam_per(b) * pw * t_est, base_lam_di(b["fornitore"]) * pw * t_est

        # 3. Candidati ammessi dai filtri hard offline
        ha_pat = bool(pat_strum and re.search(pat_strum, rep.get("compito") or "", re.I))
        solo_ver_testo = (ctrl_i == "script" and macro_i == "testi" and not ha_pat)
        needs_tools = (cat_i in cat_strum) or (ctrl_i == "script" and not solo_ver_testo) or ha_pat
        if b_obs_desc and capacita(cfg, b_obs_desc["pid"]).get("strumenti") is False:
            needs_tools = False
        needs_vision = cat_i in cat_vis
        ctx_tok = (rep.get("rubrica") or {}).get("contesto_token") or 0

        cand_i = []
        for b in bracci_attivi:
            if cat_i and cat_i in cats_note and b["punteggi"].get(cat_i) is None:
                continue
            cap_b = capacita(cfg, b["pid"])
            if needs_tools and cap_b.get("strumenti") is False:
                continue
            if needs_vision and cap_b.get("visione") is False:
                continue
            if _num(cap_b.get("contesto_k")) and ctx_tok > frac_ctx * cap_b["contesto_k"] * 1000:
                continue
            q_b, up_b = _q_beta_braccio(cfg, st, b, cat_i, macro_i, diff_i, pref_stats)
            c_b, c_b_base = costo_per(b)
            cand_i.append({
                "chiave": b["chiave"], "braccio": b, "q": q_b, "usato_pref": up_b,
                "C_quota": c_b, "C_base": c_b_base,
            })
        if not cand_i:
            q_f, up_f = _q_beta_braccio(cfg, st, b_forte, cat_i, macro_i, diff_i, pref_stats)
            c_f, c_f_base = costo_per(b_forte)
            cand_i.append({
                "chiave": b_forte["chiave"], "braccio": b_forte, "q": q_f, "usato_pref": up_f,
                "C_quota": c_f, "C_base": c_f_base,
            })

        # Baseline forte per delega i
        q_forte_beta, up_forte = _q_beta_braccio(cfg, st, b_forte, cat_i, macro_i, diff_i, pref_stats)
        c_forte_i, c_forte_base_i = costo_per(b_forte)
        # Se eseguita interamente su b_forte (un solo tentativo operaio senza verificatore), usa il costo osservato esatto
        su_forte = (arm_obs == b_forte["chiave"])
        if su_forte:
            obs_su_forte += 1
            if len(operai_validi) == 1 and not verifs:
                c_forte_i, c_forte_base_i = c_obs_i, c_obs_base_i

        # Baseline economica per delega i: piu' economico entro la tolleranza della cascata (o q_min)
        ruolo_q = ruolo_i if ruolo_i in ("esame", "finale") else diff_i
        q_min_i = (Q_qual.get("q_min") or {}).get(ruolo_q, 0.8)
        pool_econ = [c for c in cand_i if c["q"] >= q_min_i - tol_casc - 1e-9]
        if not pool_econ:
            pool_econ = cand_i
        b_econ_entry = min(pool_econ, key=lambda c: (c["C_quota"], -c["q"], c["chiave"]))
        su_econ = (arm_obs == b_econ_entry["chiave"])
        if su_econ:
            obs_su_econ += 1
        c_econ_i, c_econ_base_i = b_econ_entry["C_quota"], b_econ_entry["C_base"]
        if su_econ and len(operai_validi) == 1 and not verifs:
            c_econ_i, c_econ_base_i = c_obs_i, c_obs_base_i
        if up_forte or b_econ_entry["usato_pref"]:
            con_pref += 1

        c_obs_tot += c_obs_i
        c_obs_base_tot += c_obs_base_i
        c_forte_tot += c_forte_i
        c_forte_base_tot += c_forte_base_i
        c_econ_tot += c_econ_i
        c_econ_base_tot += c_econ_base_i

        # 4. Successo osservato del router per delega i
        y_obs = None
        if gid in esiti_reg:
            y_obs = 1.0 if esiti_reg[gid] == "ok" else 0.0
        elif not any(r.get("esito") == "ok" for r in operai_validi):
            y_obs = 0.0
        elif rep.get("esito_qualita") == "ok":
            y_obs = 1.0
        elif rep.get("esito_qualita") == "ko":
            y_obs = 0.0

        if y_obs is not None:
            val_router.append(y_obs)
            val_forte.append(y_obs if su_forte else q_forte_beta)
            val_econ.append(y_obs if su_econ else b_econ_entry["q"])

        sim_deleghe.append({
            "cand": cand_i,
            "c_forte": c_forte_i,
            "q_forte": q_forte_beta,
            "c_econ": c_econ_i,
            "q_econ": b_econ_entry["q"],
        })

    n_conf = len(deleghe_ok_pool)
    n_val = len(val_router)

    def pct_risp(c_val, c_ref):
        if c_ref <= 1e-12:
            return None
        return round(100.0 * (1.0 - c_val / c_ref), 1)

    q_router = (sum(val_router) / n_val) if n_val else None
    q_forte = (sum(val_forte) / n_val) if n_val else None
    q_econ = (sum(val_econ) / n_val) if n_val else None

    pgr = None
    pgr_motivo = None
    if n_val == 0:
        pgr_motivo = "no_evaluated"
    elif (q_forte - q_econ) < 0.02:
        pgr_motivo = "gap_insufficiente"
    else:
        pgr = round((q_router - q_econ) / (q_forte - q_econ), 4)

    # 5. Curva APGR-Q offline sulla griglia di 10 soglie tau in [0.60, 0.96]
    curva = []
    apgr_q = None
    q_forte_sim = sum(d["q_forte"] for d in sim_deleghe) / n_conf
    q_econ_sim = sum(d["q_econ"] for d in sim_deleghe) / n_conf
    c_forte_sim_tot = sum(d["c_forte"] for d in sim_deleghe)
    c_econ_sim_tot = sum(d["c_econ"] for d in sim_deleghe)
    gap_sim = q_forte_sim - q_econ_sim

    if c_forte_sim_tot > 1e-12:
        punti_integ = []
        c_econ_norm = max(0.0, min(1.0, c_econ_sim_tot / c_forte_sim_tot))
        if gap_sim >= 0.02:
            punti_integ.append((c_econ_norm, 0.0))
        for tau in _APGR_TAUS:
            c_tau = 0.0
            q_tau_sum = 0.0
            for d in sim_deleghe:
                amm = [c for c in d["cand"] if c["q"] >= tau - 1e-9]
                if amm:
                    sc = min(amm, key=lambda c: (c["C_quota"], -c["q"], c["chiave"]))
                else:
                    sc = max(d["cand"], key=lambda c: (c["q"], -c["C_quota"], c["chiave"]))
                c_tau += sc["C_quota"]
                q_tau_sum += sc["q"]
            c_norm = max(0.0, min(1.0, c_tau / c_forte_sim_tot))
            q_tau = q_tau_sum / n_conf
            if gap_sim >= 0.02:
                pgr_tau = max(0.0, min(1.0, (q_tau - q_econ_sim) / gap_sim))
                punti_integ.append((c_norm, pgr_tau))
            else:
                pgr_tau = None
            curva.append({
                "tau": tau,
                "costo_norm": round(c_norm, 4),
                "q": round(q_tau, 4),
                "pgr": None if pgr_tau is None else round(pgr_tau, 4),
            })
        if gap_sim >= 0.02 and punti_integ:
            punti_integ.append((1.0, 1.0))
            val_apgr = _integra_trapezi_fascia(punti_integ, fascia_apgr[0], fascia_apgr[1])
            apgr_q = None if val_apgr is None else round(val_apgr, 4)

    return {
        "attivo": True,
        "baseline_forte": baseline_req,
        "baseline_forte_effettiva": b_forte["chiave"],
        "baseline_fallback": baseline_fallback,
        "deleghe_confrontate": n_conf,
        "deleghe_valutate": n_val,
        "deleghe_osservate_su_forte": obs_su_forte,
        "deleghe_osservate_su_econ": obs_su_econ,
        "deleghe_con_preferenze": con_pref,
        "chiamate_verificatore_incluse": chiamate_ver_incluse,
        "escludi_forzati": escludi_forzati,
        "escluse": escluse,
        "campioni_min": campioni_min,
        "bassa_significativita": n_conf < campioni_min,
        "righe": {
            "economico": {
                "costo_quota": round(c_econ_tot, 2),
                "costo_quota_base": round(c_econ_base_tot, 2),
                "risparmio_vs_forte_pct": pct_risp(c_econ_tot, c_forte_tot),
                "risparmio_vs_forte_base_pct": pct_risp(c_econ_base_tot, c_forte_base_tot),
                "successo": None if q_econ is None else round(q_econ, 4),
            },
            "router": {
                "costo_quota": round(c_obs_tot, 2),
                "costo_quota_base": round(c_obs_base_tot, 2),
                "risparmio_vs_forte_pct": pct_risp(c_obs_tot, c_forte_tot),
                "risparmio_vs_forte_base_pct": pct_risp(c_obs_base_tot, c_forte_base_tot),
                "successo": None if q_router is None else round(q_router, 4),
            },
            "forte": {
                "costo_quota": round(c_forte_tot, 2),
                "costo_quota_base": round(c_forte_base_tot, 2),
                "risparmio_vs_forte_pct": 0.0 if c_forte_tot > 1e-12 else None,
                "risparmio_vs_forte_base_pct": 0.0 if c_forte_base_tot > 1e-12 else None,
                "successo": None if q_forte is None else round(q_forte, 4),
            },
        },
        "pgr": pgr,
        "pgr_motivo": pgr_motivo,
        "apgr_q": apgr_q,
        "apgr_fascia_costo": [fascia_apgr[0], fascia_apgr[1]],
        "curva_apgr": curva,
    }


def calcola_bilancio(R, cfg, giorni=7, confronta=None, baseline=None):
    limite = R.ora() - dt.timedelta(days=giorni)
    tutte = _registro(R, cfg)
    voci = []
    for v in tutte:
        ts = R.da_iso(v.get("quando"))
        if ts is not None and ts >= limite:
            voci.append(v)
    deleghe_tutte = [v for v in voci if v.get("evento") != "esito" and v.get("fornitore")]
    cache_hits = [v for v in deleghe_tutte if v.get("cache_hit")]
    deleghe = [v for v in deleghe_tutte if not v.get("cache_hit")]
    chiamate_batch_risparmiate = sum(
        max(0, int(v.get("batch_dimensione") or 1) - 1)
        for v in deleghe
        if _num(v.get("batch_dimensione")) and int(v.get("batch_dimensione") or 1) > 1
    )
    esiti = {v["id"]: v["esito_regista"] for v in voci if v.get("evento") == "esito"}
    mis = cfg.get("misura") or {}
    avvio = mis.get("costo_avvio_operaio_claude", 45000)
    per_f = {}
    for v in deleghe:
        f = per_f.setdefault(v["fornitore"], {"deleghe": 0, "ok": 0, "passaggi": 0, "durata_tot": 0.0,
                                              "token_input": 0, "token_output": 0})
        f["deleghe"] += 1
        f["ok"] += v.get("esito") == "ok"
        f["passaggi"] += v.get("esito") in ("fermo", "quota", "login", "errore", "occupato", "config")
        f["durata_tot"] += v.get("durata_s") or 0
        uso = v.get("uso") or {}
        f["token_input"] += uso.get("input") or 0
        f["token_output"] += uso.get("output") or 0
    for f in per_f.values():
        f["durata_media_s"] = round(f["durata_tot"] / f["deleghe"], 1) if f["deleghe"] else 0
        del f["durata_tot"]
    fornitori_claude = set(_fornitori_claude_cfg(cfg))
    fuori = [v for v in deleghe
             if v.get("esito") == "ok"
             and v["fornitore"] not in fornitori_claude
             and esiti.get(v.get("id")) not in ("rifatto", "scartato")]
    tok_fuori = sum(((v.get("uso") or {}).get("input") or 0) + ((v.get("uso") or {}).get("output") or 0) for v in fuori)
    risparmio = tok_fuori + avvio * len(fuori)
    # qualita' per (tipo, fornitore, livello) secondo gli esiti del regista
    gruppi = {}
    for v in deleghe:
        if v.get("esito") != "ok" or v.get("id") not in esiti:
            continue
        k = "%s | %s | %s" % (v.get("tipo") or "predefinita", v["fornitore"], v.get("livello"))
        g = gruppi.setdefault(k, {"valutati": 0, "ok": 0, "rifatti": 0})
        g["valutati"] += 1
        g["ok"] += esiti[v["id"]] == "ok"
        g["rifatti"] += esiti[v["id"]] in ("rifatto", "scartato")
    suggerimenti = []
    soglia = mis.get("soglia_rifatti_percento", 30)
    for k, g in gruppi.items():
        if g["valutati"] >= 5 and 100.0 * g["rifatti"] / g["valutati"] >= soglia:
            suggerimenti.append(t(
                "estensioni.report_sugg_redone",
                key=k,
                pct=round(100.0 * g["rifatti"] / g["valutati"]),
                n=g["valutati"],
            ))
    for nome, f in per_f.items():
        if f["deleghe"] >= 5 and f["passaggi"] / f["deleghe"] > 0.4:
            suggerimenti.append(t(
                "estensioni.report_sugg_failover",
                name=nome,
                failovers=f["passaggi"],
                total=f["deleghe"],
            ))
    senza_esito = len([v for v in deleghe if v.get("esito") == "ok" and v.get("id") not in esiti])
    confronta_attivo = bool(mis.get("confronto_attivo", True)) if confronta is None else bool(confronta)
    confronto = None
    if confronta_attivo:
        confronto = calcola_confronto_router(R, cfg, voci, tutte_voci=tutte, baseline=baseline)
    out = {"giorni": giorni, "deleghe": len(deleghe), "per_fornitore": per_f,
           "deleghe_ok_fuori_da_claude": len(fuori), "token_elaborati_fuori_da_claude": tok_fuori,
           "stima_token_claude_risparmiati": risparmio, "costo_avvio_considerato": avvio,
           "qualita": gruppi, "deleghe_ok_senza_esito": senza_esito, "suggerimenti": suggerimenti,
           "cache_hit": len(cache_hits), "chiamate_batch_risparmiate": chiamate_batch_risparmiate}
    if confronto is not None:
        out["confronto_router"] = confronto
    return out


def _fmt_escluse(escluse, lang=None):
    ordine = (
        ("forzato", "estensioni.report_cmp_excl_forzato"),
        ("pre_motore", "estensioni.report_cmp_excl_pre_motore"),
        ("prova", "estensioni.report_cmp_excl_prova"),
        ("diretta", "estensioni.report_cmp_excl_diretta"),
        ("controllo_rotto", "estensioni.report_cmp_excl_controllo_rotto"),
        ("config", "estensioni.report_cmp_excl_config"),
        ("verificatore", "estensioni.report_cmp_excl_verificatore"),
    )
    pezzi = []
    for k, msg_k in ordine:
        n = (escluse or {}).get(k, 0)
        if n:
            kw = {"n": n}
            if lang:
                kw["_lang"] = lang
            pezzi.append(t(msg_k, **kw))
    return ", ".join(pezzi)


def _fmt_pgr(cmp_data, lang=None):
    kw = {"_lang": lang} if lang else {}
    if cmp_data.get("pgr") is not None:
        return "%.3f" % cmp_data["pgr"]
    motivo = cmp_data.get("pgr_motivo")
    if motivo == "gap_insufficiente":
        return t("estensioni.report_cmp_na_gap", **kw)
    if motivo == "no_evaluated":
        return t("estensioni.report_cmp_na_eval", **kw)
    return t("estensioni.report_cmp_na", **kw)


def _stampa_confronto_router(cmp_data, giorni):
    na = t("estensioni.report_cmp_na")
    n = cmp_data["deleghe_confrontate"]
    if n == 0:
        print(t("estensioni.report_cmp_empty", days=giorni))
        excl = _fmt_escluse(cmp_data.get("escluse"))
        if excl:
            print(t("estensioni.report_cmp_excluded", items=excl))
        return
    bf = cmp_data["baseline_forte_effettiva"]
    print(t("estensioni.report_cmp_header", baseline=bf, n=n))
    if cmp_data.get("baseline_fallback"):
        print(t("estensioni.report_cmp_fallback", req=cmp_data["baseline_forte"], eff=bf))
    if cmp_data.get("bassa_significativita"):
        print(t("estensioni.report_cmp_low_samples", n=n, min=cmp_data["campioni_min"]))
    print("  %-26s %11s %11s %18s %10s" % (
        t("estensioni.report_cmp_col_policy"),
        t("estensioni.report_cmp_col_cost"),
        t("estensioni.report_cmp_col_cost_base"),
        t("estensioni.report_cmp_col_savings"),
        t("estensioni.report_cmp_col_success"),
    ))
    righe = cmp_data["righe"]
    for chiave, label in (
        ("economico", t("estensioni.report_cmp_row_econ")),
        ("router", t("estensioni.report_cmp_row_router")),
        ("forte", t("estensioni.report_cmp_row_strong", arm=bf)),
    ):
        r = righe[chiave]
        risp_s = ("%+.1f%%" % r["risparmio_vs_forte_pct"]) if r["risparmio_vs_forte_pct"] is not None else na
        succ_s = ("%.1f%%" % (100.0 * r["successo"])) if r["successo"] is not None else na
        print("  %-26s %11.2f %11.2f %18s %10s" % (
            label[:26], r["costo_quota"], r["costo_quota_base"], risp_s, succ_s,
        ))
    lo, hi = cmp_data["apgr_fascia_costo"]
    apgr_s = ("%.3f" % cmp_data["apgr_q"]) if cmp_data.get("apgr_q") is not None else na
    print(t("estensioni.report_cmp_pgr", pgr=_fmt_pgr(cmp_data), lo=lo, hi=hi, apgr=apgr_s))
    curva = cmp_data.get("curva_apgr") or []
    if curva:
        print(t("estensioni.report_cmp_curve_hdr"))
        print("    %-6s %12s %10s %10s" % (
            t("estensioni.report_cmp_curve_col_tau"),
            t("estensioni.report_cmp_curve_col_c"),
            t("estensioni.report_cmp_curve_col_q"),
            t("estensioni.report_cmp_curve_col_pgr"),
        ))
        indici = [idx for idx in _APGR_INDICI_5 if idx < len(curva)]
        for idx in indici:
            pt = curva[idx]
            pgr_pt = ("%.3f" % pt["pgr"]) if pt["pgr"] is not None else na
            print("    %-6.2f %11.1f%% %9.1f%% %10s" % (
                pt["tau"], 100.0 * pt["costo_norm"], 100.0 * pt["q"], pgr_pt,
            ))
    excl = _fmt_escluse(cmp_data.get("escluse"))
    if excl:
        print(t("estensioni.report_cmp_excluded", items=excl))
    print(t(
        "estensioni.report_cmp_transparency",
        eval=cmp_data["deleghe_valutate"],
        n=n,
        obs_s=cmp_data["deleghe_osservate_su_forte"],
        obs_e=cmp_data["deleghe_osservate_su_econ"],
        ver=cmp_data["chiamate_verificatore_incluse"],
    ))


def cmd_bilancio(R, a):
    cfg = R.carica_config()
    confronta = False if getattr(a, "senza_confronto", False) else None
    baseline = getattr(a, "baseline", None)
    b = calcola_bilancio(R, cfg, a.giorni, confronta=confronta, baseline=baseline)
    if a.json:
        print(json.dumps(b, ensure_ascii=False, indent=1))
        return 0
    print(t("estensioni.report_header", days=b["giorni"], n=b["deleghe"]))
    for n, f in sorted(b["per_fornitore"].items()):
        print(t(
            "estensioni.report_row",
            name=n,
            n=f["deleghe"],
            ok=f["ok"],
            fail=f["passaggi"],
            avg=f["durata_media_s"],
            tin=f["token_input"],
            tout=f["token_output"],
        ))
    print(t(
        "estensioni.report_outside_claude",
        n=b["deleghe_ok_fuori_da_claude"],
        tok=b["token_elaborati_fuori_da_claude"],
    ))
    print(t(
        "estensioni.report_saved_est",
        saved=b["stima_token_claude_risparmiati"],
        start=b["costo_avvio_considerato"],
    ))
    if b.get("cache_hit") or b.get("chiamate_batch_risparmiate"):
        print(t(
            "estensioni.report_cache_batch_line",
            hits=b.get("cache_hit", 0),
            batch_saved=b.get("chiamate_batch_risparmiate", 0),
        ))
    if b["deleghe_ok_senza_esito"]:
        print(t("estensioni.report_unrated", n=b["deleghe_ok_senza_esito"]))
    for s in b["suggerimenti"]:
        print(t("estensioni.report_suggestion", msg=s))
    if b.get("confronto_router") is not None:
        _stampa_confronto_router(b["confronto_router"], b["giorni"])
    return 0


# ---------------------------------------------------------------- piani
MODELLO_PIANO = """# Piano: {tema}
Creato: {quando} · regista: Steven Claudeberg
Obiettivo: [DA COMPLETARE]
Risposte alle domande iniziali: [DA COMPLETARE]

| id | stato | operaio | categoria | difficoltà | input | output (proprietario unico) | verifica | dipende |
|---|---|---|---|---|---|---|---|---|
| A | da-fare | | | | | | | |

## Note e decisioni
"""


def _scrivi_atomico(path, testo):
    PLAT.scrivi_atomico(path, testo)


def _dir_piani(R, cfg):
    return R.assicura_dir_privata(os.path.join(R.cartella_dati(cfg), "piani"))


def _righe_piano(testo):
    righe = []
    for r in testo.splitlines():
        if r.startswith("|") and not re.match(r"^\|\s*-+", r):
            celle = [c.strip() for c in r.strip().strip("|").split("|")]
            if celle and celle[0] not in ("id", ""):
                righe.append(celle)
    return righe


def _cerca_piani(R, cfg, nome):
    d = _dir_piani(R, cfg)
    d_real = os.path.realpath(d)
    if not isinstance(nome, str) or not nome.strip():
        raise ValueError(t("estensioni.plan_empty_name"))
    if os.path.isabs(nome) or nome.startswith("~"):
        esp = os.path.realpath(R.espandi(nome))
        try:
            dentro = (os.path.commonpath([d_real, esp]) == d_real and esp != d_real)
        except ValueError:
            dentro = False
        if not dentro:
            raise ValueError(t("estensioni.plan_outside_dir", name=nome))
        return [esp] if os.path.isfile(esp) else []
    parti = [p for p in nome.replace("\\", "/").split("/") if p]
    if not parti or ".." in nome:
        raise ValueError(t("estensioni.plan_invalid_name", name=nome))
    for parte in parti:
        R.nome_sicuro(parte, "piano")
    cand_dir = R.percorso_confinato(d_real, *parti)
    if os.path.isfile(cand_dir):
        return [cand_dir]
    if not nome.endswith(".md"):
        cand_md = R.percorso_confinato(d_real, *(parti[:-1] + [parti[-1] + ".md"]))
        if os.path.isfile(cand_md):
            return [cand_md]
    tutti = []
    for radice, _, files in os.walk(d):
        for f in sorted(files):
            if f.endswith(".md"):
                tutti.append(os.path.join(radice, f))
    tutti.sort()
    esatti = [
        p for p in tutti
        if os.path.basename(p) in (nome, nome + ".md") or os.path.relpath(p, d) in (nome, nome + ".md")
    ]
    if esatti:
        return esatti
    return [p for p in tutti if nome in os.path.relpath(p, d)]


def _trova_piano(R, cfg, nome):
    trovati = _cerca_piani(R, cfg, nome)
    return trovati[0] if len(trovati) == 1 else None


def elenco_piani(R, cfg):
    out = []
    d = _dir_piani(R, cfg)
    for radice, _, files in os.walk(d):
        for f in sorted(files):
            if not f.endswith(".md"):
                continue
            p = os.path.join(radice, f)
            try:
                with open(p, encoding="utf-8") as fh:
                    testo = fh.read()
                mtime = os.path.getmtime(p)
            except OSError:
                continue
            if not re.search(r"^\|\s*id\s*\|\s*stato\s*\|", testo, re.M):
                continue  # non e' un piano (file di lavoro degli operai)
            righe = _righe_piano(testo)
            conta = {s: 0 for s in STATI}
            for c in righe:
                if len(c) > 1 and c[1] in conta:
                    conta[c[1]] += 1
            out.append({"file": p, "nome": os.path.relpath(p, d), "compiti": len(righe), "stati": conta,
                        "modificato": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))})
    return sorted(out, key=lambda x: x["modificato"], reverse=True)


def cmd_piano(R, a):
    cfg = R.carica_config()
    args = a.argomenti or []
    sub = args[0] if args else ""
    if not args or sub in ("elenco", "list"):
        piani = elenco_piani(R, cfg)
        if not piani:
            print(t("estensioni.plan_none"))
        for p in piani:
            s = p["stati"]
            print(t(
                "estensioni.plan_list_row",
                mod=p["modificato"],
                name=p["nome"],
                tot=p["compiti"],
                done=s["fatto"],
                prog=s["in-corso"],
                todo=s["da-fare"],
                blk=s["bloccato"],
            ))
        return 0
    if sub in ("nuovo", "new") and len(args) > 1:
        tema = args[1]
        slug = re.sub(r"[^a-z0-9]+", "-", tema.lower()).strip("-")[:50] or "piano"
        fname = R.nome_sicuro("%s-%s.md" % (time.strftime("%Y-%m-%d"), slug), "piano")
        p = R.percorso_confinato(_dir_piani(R, cfg), fname)
        if os.path.exists(p):
            print(t("estensioni.plan_exists", path=p))
            return 1
        contenuto = MODELLO_PIANO.replace("{tema}", tema).replace("{quando}", time.strftime("%Y-%m-%d %H:%M"))
        _scrivi_atomico(p, contenuto)
        print(p)
        return 0
    if sub in ("mostra", "show") and len(args) > 1:
        d = _dir_piani(R, cfg)
        try:
            trovati = _cerca_piani(R, cfg, args[1])
        except ValueError as e:
            print(t("common.error_prefix", msg=e), file=sys.stderr)
            return 2
        if not trovati:
            print(t("estensioni.plan_not_found"))
            return 1
        if len(trovati) > 1:
            print(t("estensioni.plan_ambiguous", n=len(trovati)))
            for cand in trovati:
                print("- " + os.path.relpath(cand, d))
            return 1
        try:
            with open(trovati[0], encoding="utf-8") as fh:
                print(fh.read())
        except OSError as e:
            print(t("estensioni.plan_read_err", err=e))
            return 1
        return 0
    if sub in ("segna", "mark") and len(args) > 3:
        d = _dir_piani(R, cfg)
        try:
            trovati = _cerca_piani(R, cfg, args[1])
        except ValueError as e:
            print(t("common.error_prefix", msg=e), file=sys.stderr)
            return 2
        ident, stato = args[2], _STATI_ALIAS.get(args[3], args[3])
        if stato not in STATI:
            print(t("estensioni.plan_mark_usage", states="|".join(STATI)))
            return 1
        if not trovati:
            print(t("estensioni.plan_not_found"))
            return 1
        if len(trovati) > 1:
            print(t("estensioni.plan_ambiguous", n=len(trovati)))
            for cand in trovati:
                print("- " + os.path.relpath(cand, d))
            return 1
        p = trovati[0]
        try:
            with open(p, encoding="utf-8") as fh:
                righe = fh.read().splitlines()
        except OSError as e:
            print(t("estensioni.plan_read_err", err=e))
            return 1
        fatto = False
        for i, r in enumerate(righe):
            if r.startswith("|") and not re.match(r"^\|\s*-+", r):
                celle = r.strip().strip("|").split("|")
                if celle[0].strip() == ident and len(celle) > 1:
                    celle[1] = " %s " % stato
                    righe[i] = "|" + "|".join(celle) + "|"
                    fatto = True
        if fatto:
            _scrivi_atomico(p, "\n".join(righe) + "\n")
        print(t("estensioni.plan_task_marked", id=ident, state=stato) if fatto else t("estensioni.plan_task_missing"))
        return 0 if fatto else 1
    print(t("estensioni.doc"))
    return 1


# ---------------------------------------------------------------- verificatori (zero token)
def _opz(args, nome, predefinito=None):
    nomi = (nome,) if isinstance(nome, str) else nome
    for n in nomi:
        if n in args:
            i = args.index(n)
            return args[i + 1] if i + 1 < len(args) else predefinito
    return predefinito


_CONTROLLA_ALIAS = {
    "exists": "esiste",
    "sections": "sezioni",
    "words": "parole",
    "links": "link",
    "scope": "perimetro",
}


def _esiste_delega(R, cfg, id_delega):
    for v in _registro(R, cfg):
        if isinstance(v, dict) and not v.get("evento") and v.get("fornitore") and v.get("id") == id_delega:
            return True
    return False


def cmd_controlla(R, a):
    args = list(a.argomenti or [])
    if not args:
        print(t("estensioni.doc"))
        return 2
    tipo, resto = _CONTROLLA_ALIAS.get(args[0], args[0]), args[1:]
    id_delega = None
    if "--id" in resto:
        id_delega = _opz(resto, "--id")
        if not id_delega or id_delega.startswith("--"):
            print(t("estensioni.check_id_required"))
            return 2
        try:
            id_delega = R.nome_sicuro(id_delega, "id")
        except ValueError as e:
            print(t("common.error_prefix", msg=e), file=sys.stderr)
            return 2
        idx = resto.index("--id")
        resto = resto[:idx] + resto[idx + 2:]
        cfg = R.carica_config()
        if not _esiste_delega(R, cfg, id_delega):
            print(t("estensioni.check_id_missing", id=id_delega))
            return 2
    problemi, info = [], ""
    if tipo == "esiste":
        if not resto:
            print(t("estensioni.check_exists_usage"))
            return 2
        problemi = [t("estensioni.check_missing_file", path=f) for f in resto if not os.path.exists(R.espandi(f))]
        info = t("estensioni.check_files_checked", n=len(resto))
    elif tipo == "sezioni":
        if not resto or resto[0].startswith("--"):
            print(t("estensioni.check_sections_usage"))
            return 2
        f = R.espandi(resto[0])
        modello = _opz(resto, ("--modello", "--pattern"), r"^#{1,3} ")
        try:
            rx = re.compile(modello)
        except re.error as e:
            print(t("estensioni.check_bad_regex", err=e))
            return 2
        try:
            minimo = int(_opz(resto, "--min", "1"))
        except (ValueError, TypeError):
            print(t("estensioni.check_bad_min"))
            return 2
        try:
            with open(f, encoding="utf-8") as fh:
                n = sum(1 for r in fh if rx.match(r))
        except OSError as e:
            print(t("common.cannot_read_file", path=f, err=e))
            return 2
        info = t("estensioni.check_sections_info", n=n)
        if n < minimo:
            problemi.append(t("estensioni.check_sections_low", n=n, min_n=minimo))
    elif tipo == "json":
        if not resto or resto[0].startswith("--"):
            print(t("estensioni.check_json_usage"))
            return 2
        f = R.espandi(resto[0])
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except OSError as e:
            print(t("common.cannot_read_file", path=f, err=e))
            return 2
        except ValueError as e:
            problemi.append(t("estensioni.check_json_invalid", err=e))
        else:
            chiavi = [c for c in (_opz(resto, ("--chiavi", "--keys"), "") or "").split(",") if c]
            elementi = d if isinstance(d, list) else [d]
            for i, el in enumerate(elementi):
                for c in chiavi:
                    if not isinstance(el, dict) or c not in el:
                        problemi.append(t("estensioni.check_json_missing_key", i=i, key=c))
            info = t("estensioni.check_json_info", n=len(elementi))
    elif tipo == "parole":
        if not resto or resto[0].startswith("--"):
            print(t("estensioni.check_words_usage"))
            return 2
        f = R.espandi(resto[0])
        try:
            massimo = int(_opz(resto, "--max", "9"))
        except (ValueError, TypeError):
            print(t("estensioni.check_bad_max"))
            return 2
        modello_opt = _opz(resto, ("--modello", "--pattern"))
        modello = modello_opt or r".+"
        try:
            rx = re.compile(modello)
        except re.error as e:
            print(t("estensioni.check_bad_regex", err=e))
            return 2
        n = 0
        try:
            with open(f, encoding="utf-8") as fh:
                for i, r in enumerate(fh, 1):
                    if rx.search(r):
                        n += 1
                        testo_r = rx.sub("", r, count=1) if modello_opt else r
                        parole = len(re.findall(r"\w+", testo_r))
                        if parole > massimo:
                            problemi.append(t("estensioni.check_words_over", line=i, words=parole, max_w=massimo))
        except OSError as e:
            print(t("common.cannot_read_file", path=f, err=e))
            return 2
        info = t("estensioni.check_words_info", n=n)
    elif tipo == "link":
        if not resto or resto[0].startswith("--"):
            print(t("estensioni.check_links_usage"))
            return 2
        f = R.espandi(resto[0])
        base = os.path.dirname(f)
        try:
            with open(f, encoding="utf-8") as fh:
                testo = fh.read()
        except OSError as e:
            print(t("common.cannot_read_file", path=f, err=e))
            return 2
        link = re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", testo) + re.findall(r'(?:href|src)="([^"#]+)', testo)
        locali = [l for l in link if not re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)", l)]
        controllati = 0
        for l in locali:
            pulito = unquote(l.split("?", 1)[0])
            if not pulito:
                continue
            controllati += 1
            if not os.path.exists(os.path.join(base, pulito)):
                problemi.append(t("estensioni.check_broken_link", link=l))
        info = t("estensioni.check_links_info", n=controllati)
    elif tipo == "perimetro":
        if not resto or resto[0].startswith("--"):
            print(t("estensioni.check_scope_usage"))
            return 2
        d = R.espandi(resto[0])
        if not os.path.isdir(d):
            print(t("estensioni.check_dir_missing", path=d))
            return 2
        dal_str = _opz(resto, ("--dal", "--since"))
        if not dal_str:
            print(t("estensioni.check_scope_usage"))
            return 2
        try:
            dal = time.mktime(time.strptime(dal_str, "%Y-%m-%d %H:%M"))
        except (ValueError, TypeError):
            print(t("estensioni.check_bad_since", val=dal_str))
            return 2
        consentiti = [c for c in (_opz(resto, ("--consentiti", "--allowed"), "") or "").split(",") if c]
        toccati = []
        for radice, dirs, files in os.walk(d):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x != "node_modules"]
            for f in files:
                p = os.path.join(radice, f)
                try:
                    if os.path.getmtime(p) >= dal:
                        toccati.append(os.path.relpath(p, d))
                except OSError:
                    pass
        fuori = [t_p for t_p in toccati if not any(t_p == c or t_p.startswith(c.rstrip("/") + "/") for c in consentiti)]
        problemi = [t("estensioni.check_out_of_scope", path=t_p) for t_p in fuori]
        info = t("estensioni.check_scope_info", n=len(toccati))
    else:
        print(t("estensioni.check_unknown", kind=tipo))
        return 2
    if problemi:
        print(t("estensioni.check_problems", info=info, n=len(problemi)))
        for p in problemi[:30]:
            print("- " + p)
        return 1
    print("OK (%s)" % info)
    if id_delega:
        cmd_esito(R, types.SimpleNamespace(id=id_delega, valore="ok", nota="controlla %s (%s)" % (tipo, info)))
    return 0


# ---------------------------------------------------------------- stima token (R6)
def _e_binario(path):
    try:
        with open(path, "rb") as fh:
            campione = fh.read(8192)
    except OSError:
        return True
    if not campione:
        return False
    if b"\x00" in campione:
        return True
    try:
        campione.decode("utf-8")
        return False
    except UnicodeDecodeError:
        controllo = sum(1 for b in campione if b < 32 and b not in (9, 10, 12, 13))
        return (controllo / len(campione)) > 0.1


def stima_percorsi(R, percorsi):
    """Stima token dei file di testo (byte/3,5), come `regista misura`. Ritorna
    {n_file, byte, token, grandi: [(tok, byte, path)], mancanti: [voce]}."""
    visti = set()
    tot = {"byte": 0, "n": 0}
    grandi, mancanti = [], []

    def considera(p):
        reale = os.path.realpath(p)
        if reale in visti or not os.path.isfile(p) or _e_binario(p):
            return
        try:
            dim = os.path.getsize(p)
        except OSError:
            return
        visti.add(reale)
        tot["byte"] += dim
        tot["n"] += 1
        tok = int(round(dim / 3.5))
        if tok > 2000:
            grandi.append((tok, dim, p))

    for voce in percorsi:
        p = R.espandi(voce)
        if os.path.isfile(p):
            considera(p)
        elif os.path.isdir(p):
            for radice, dirs, files in os.walk(p):
                dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in (".git", "node_modules"))
                for f in sorted(files):
                    considera(os.path.join(radice, f))
        else:
            mancanti.append(voce)
    return {"n_file": tot["n"], "byte": tot["byte"], "token": int(round(tot["byte"] / 3.5)),
            "grandi": sorted(grandi, reverse=True), "mancanti": mancanti}


def cmd_misura(R, a):
    cfg = R.carica_config()
    percorsi = getattr(a, "file", None) or []
    if not percorsi:
        print(t("estensioni.measure_usage"))
        return 2
    soglia = (cfg.get("soglia") or {}).get("token_lettura_min", 30000)
    s = stima_percorsi(R, percorsi)
    for voce in s["mancanti"]:
        print(t("estensioni.measure_missing", path=voce))
    for tok_f, byte_f, path_f in s["grandi"]:
        print("  %8d tok  (%9d byte)  %s" % (tok_f, byte_f, path_f))
    print(t("estensioni.measure_total", files=s["n_file"], bytes=s["byte"], tokens=s["token"], thresh=soglia))
    if s["token"] >= soglia:
        print(t("estensioni.measure_above", thresh=soglia))
    return 0


# ================================================================ instradamento a costo atteso
# Tutti i parametri stanno in config.json, sezione "instradamento"; qui non ci sono valori iniziali.

def _I(cfg):
    v = cfg.get("instradamento")
    return v if isinstance(v, dict) else {}


def instradamento_attivo(cfg):
    return _I(cfg).get("attivo") is True


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def macro_di(cfg, categoria):
    for m, cats in (_I(cfg).get("macro_categorie") or {}).items():
        if categoria in (cats or []):
            return m
    return None


def capacita(cfg, pid):
    return (_I(cfg).get("capacita") or {}).get(pid) or {}


def famiglia(cfg, pid):
    return capacita(cfg, pid).get("famiglia") or pid


def risolvi_braccio(cfg, pid, eff):
    """Braccio = (profilo, effort). Stessa costruzione del modello dell'instradamento a punteggi."""
    p = cfg["profili"]["modelli"][pid]
    tmpl = p["modello"]
    incorporato = "{effort}" in tmpl
    modello = tmpl.replace("{effort}", eff)
    return {"chiave": "%s:%s" % (pid, eff), "pid": pid, "fornitore": p["fornitore"], "effort_nome": eff,
            "modello": modello, "effort": "" if incorporato else eff,
            "etichetta": modello if incorporato else modello + "/" + eff,
            "punteggi": p.get("punteggi") or {}, "attivo": p.get("attivo", True)}


def tutti_i_bracci(cfg):
    mod = (cfg.get("profili") or {}).get("modelli") or {}
    out = []
    for pid, effs in (_I(cfg).get("bracci") or {}).items():
        if pid in mod:
            for e in effs:
                out.append(risolvi_braccio(cfg, pid, e))
    return out


def mappa_etichette(cfg):
    """(fornitore, etichetta) -> chiave del braccio, anche per le voci storiche senza campo braccio."""
    m = {}
    mod = (cfg.get("profili") or {}).get("modelli") or {}
    std = list((_I(cfg).get("costo") or {}).get("moltiplicatore_effort") or {})
    for pid, p in mod.items():
        effs = set((_I(cfg).get("bracci") or {}).get(pid) or []) | set((p.get("effort") or {}).values()) | set(std)
        for e in effs:
            b = risolvi_braccio(cfg, pid, e)
            m.setdefault((b["fornitore"], b["etichetta"]), b["chiave"])
    return m


def _ordine_effort(cfg):
    molt = (_I(cfg).get("costo") or {}).get("moltiplicatore_effort") or {}
    return {k: v for k, v in molt.items() if _num(v)}


# ---------------------------------------------------------------- inventario (P1)
def _chiave_inventario(cfg, b):
    exe = PLAT.stem_exe(cfg["fornitori"][b["fornitore"]]["comando"][0])
    if exe == "agy":
        return "agy|%s|-" % b["modello"]
    if exe == "codex":
        return "codex|%s|%s" % (b["modello"], b["effort"] or "-")
    return None


def _esito_ping(cfg, testo):
    if testo.strip() == "ok":
        return "ok"
    pat = (_I(cfg).get("inventario") or {}).get("pattern_invalido") or "a^"
    return "ko" if re.search(pat, testo, re.I) else "incerto"


def _leggi_ping_txt(R, cfg, path):
    voci = {}
    try:
        quando = R.iso(dt.datetime.fromtimestamp(os.path.getmtime(path), dt.timezone.utc))
        with open(path, encoding="utf-8") as fh:
            for riga in fh:
                p = [x.strip() for x in riga.rstrip("\n").split("|")]
                if len(p) < 5 or not p[0]:
                    continue
                voci["%s|%s|%s" % (p[0], p[1], p[2] or "-")] = {
                    "esito": _esito_ping(cfg, p[3]), "dettaglio": p[3][:160], "secondi": p[4], "quando": quando}
    except OSError:
        pass
    return voci


def carica_inventario(R, cfg):
    inv_cfg = _I(cfg).get("inventario") or {}
    path = R.espandi(inv_cfg.get("file", ""))
    inv = R.leggi_json(path, None) if path else None
    if isinstance(inv, dict) and isinstance(inv.get("voci"), dict):
        return inv
    voci = _leggi_ping_txt(R, cfg, R.espandi(inv_cfg.get("ping_txt", "")))
    inv = {"aggiornato": max((v["quando"] for v in voci.values()), default=None), "fonte": "ping.txt", "voci": voci}
    if voci and path:
        try:
            R.scrivi_json(path, inv)
        except OSError:
            pass
    return inv


def stato_inventario(R, cfg, inv, b):
    """-> (esito ok|ko|incerto|assente|presunto, eta_giorni o None, escluso bool)."""
    k = _chiave_inventario(cfg, b)
    if k is None:
        return "presunto", None, False
    voci = (inv or {}).get("voci") or {}
    v = voci.get(k)
    if v is None and k.startswith("codex|"):
        pref = k.rsplit("|", 1)[0] + "|"
        simili = [x for kk, x in voci.items() if kk.startswith(pref)]
        if simili:
            v = max(simili, key=lambda x: x.get("quando") or "")
    if v is None:
        return "assente", None, False
    q = R.da_iso(v.get("quando"))
    eta = round((R.ora() - q).total_seconds() / 86400.0, 1) if q else None
    giorni = (_I(cfg).get("inventario") or {}).get("giorni_validita", 7)
    escluso = v.get("esito") == "ko" and eta is not None and eta <= giorni
    return v.get("esito", "incerto"), eta, escluso


def _comando_ping(sh, f, m, e):
    """Command line for the ping script: .py runs with sys.executable, .ps1 with PowerShell,
    .cmd/.bat through cmd.exe (Windows), anything else with bash (POSIX shells, Git Bash/WSL on Windows)."""
    ext = os.path.splitext(sh)[1].lower()
    args = [f, m] + ([e] if e else [])
    if ext == ".py":
        return [sys.executable, sh] + args
    if ext in (".ps1", ".cmd", ".bat"):
        return PLAT.prepara_comando([sh] + args)[0]
    return [PLAT.trova_comando("bash") or "bash", sh] + args


def esegui_ping(R, cfg, stampa=print):
    """Rifa' il ping di tutti i bracci agy/codex attivi con ping.sh e aggiorna ping.txt e inventario.json."""
    import subprocess
    import threading
    inv_cfg = _I(cfg).get("inventario") or {}
    sh = R.percorso_progetto(inv_cfg.get("ping_sh", ""))
    try:
        regolare = bool(sh) and stat.S_ISREG(os.stat(sh).st_mode)
    except OSError:
        regolare = False
    if not regolare:
        stampa(t("estensioni.ping_sh_missing", path=sh))
        return None
    da_fare = {}
    for b in tutti_i_bracci(cfg):
        if not b["attivo"] or not cfg["fornitori"][b["fornitore"]].get("attivo", True):
            continue
        k = _chiave_inventario(cfg, b)
        if k and k not in da_fare:
            f, m, e = k.split("|")
            da_fare[k] = (f, m, "" if e == "-" else e)
    risultati = {}
    sem = threading.Semaphore(max(1, int(inv_cfg.get("paralleli_ping", 4))))

    def uno(k, f, m, e):
        with sem:
            try:
                r = subprocess.run(_comando_ping(sh, f, m, e), capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=240)
                riga = (r.stdout.strip().splitlines() or [""])[-1]
            except (OSError, subprocess.TimeoutExpired) as ex:
                riga = "%s|%s|%s|ERR: %s|-" % (f, m, e or "-", ex)
            risultati[k] = riga

    th = [threading.Thread(target=uno, args=(k,) + v) for k, v in sorted(da_fare.items())]
    for thr in th:
        thr.start()
    for thr in th:
        thr.join(300)
    adesso = R.iso(R.ora())
    inv = carica_inventario(R, cfg)
    voci = dict(inv.get("voci") or {})
    righe = []
    for k in sorted(risultati):
        riga = risultati[k]
        p = [x.strip() for x in riga.split("|")]
        if len(p) < 5:
            p = k.split("|") + [t("estensioni.ping_unreadable", raw=riga[:100]), "-"]
        voci[k] = {"esito": _esito_ping(cfg, p[3]), "dettaglio": p[3][:160], "secondi": p[4], "quando": adesso}
        righe.append("|".join(p[:5]))
    ping_txt = R.espandi(inv_cfg.get("ping_txt", ""))
    if righe and ping_txt:
        R.scrivi_testo_atomico(ping_txt, "\n".join(righe) + "\n")
    inv = {"aggiornato": adesso, "fonte": "ping", "voci": voci}
    R.scrivi_json(R.espandi(inv_cfg["file"]), inv)
    return inv


def cmd_inventario(R, a):
    cfg = R.carica_config()
    if getattr(a, "ping", False):
        print(t("estensioni.inv_ping_running"))
        if esegui_ping(R, cfg) is None:
            return 1
    inv = carica_inventario(R, cfg)
    giorni = (_I(cfg).get("inventario") or {}).get("giorni_validita", 7)
    print(t("estensioni.inv_header", updated=inv.get("aggiornato") or t("common.never"), src=inv.get("fonte", "?"), days=giorni))
    conta = {}
    for b in tutti_i_bracci(cfg):
        es, eta, escluso = stato_inventario(R, cfg, inv, b)
        if not b["attivo"]:
            nota = t("estensioni.inv_disabled")
        elif escluso:
            nota = t("estensioni.inv_excluded")
        elif es in ("assente",) or (eta is not None and eta > giorni):
            nota = t("estensioni.inv_stale")
        elif es == "presunto":
            nota = t("estensioni.inv_assumed")
        elif es == "incerto":
            nota = t("estensioni.inv_uncertain")
        else:
            nota = ""
        conta[es] = conta.get(es, 0) + 1
        print("  %-24s %-18s %-30s %-8s %-6s %s" % (b["chiave"], b["fornitore"], b["etichetta"], es,
                                                    t("estensioni.inv_age", days=eta) if eta is not None else "-", nota))
    print(t("estensioni.inv_total", items=", ".join("%s %d" % kv for kv in sorted(conta.items()))))
    return 0


# ---------------------------------------------------------------- registro e statistiche (P5, P7)
def _qual_valore(x):
    return {"ok": 1.0, "ko": -1.0, "rifatto": -1.0, "scartato": -1.0}.get(x)


def statistiche(R, cfg, voci=None):
    """Una sola lettura del registro: token e minuti per braccio, errori tecnici, esiti di qualita',
    interruttori, rete giu', soglia di apprendimento, consumo di quota per delega."""
    I = _I(cfg)
    voci = voci if voci is not None else _registro(R, cfg)
    em = mappa_etichette(cfg)
    adesso = R.ora()
    deleghe, esiti_reg = [], {}
    for v in voci:
        if not isinstance(v, dict) or v.get("prova") or v.get("cache_hit"):
            continue
        if v.get("evento") == "esito" and v.get("id"):
            esiti_reg[v["id"]] = v
        elif not v.get("evento") and v.get("fornitore"):
            deleghe.append(v)
    tok, minuti, tech, qual, dq, cd = {}, {}, {}, {}, {}, {}
    ultimo_ok = {}
    per_id = {}
    _esiti_ctrl_non_valido = ("controllo-rotto", "controllo-sospetto")
    ids_ctrl_non_valido = {
        v.get("id") for v in deleghe
        if v.get("id") and (
            v.get("esito") in _esiti_ctrl_non_valido
            or v.get("esito_qualita") in _esiti_ctrl_non_valido
        )
    }
    for i, v in enumerate(deleghe):
        if v.get("ruolo") == "verificatore":
            continue
        k = v.get("braccio") or em.get((v["fornitore"], v.get("modello") or v.get("livello")))
        v["_braccio"] = k
        v["_macro"] = v.get("macro") or macro_di(cfg, v.get("categoria") or v.get("tipo"))
        per_id.setdefault(v.get("id"), []).append(i)
        es = v.get("esito")
        if k and es not in ("rete", "quota", "occupato", "config", "controllo-rotto"):
            t = tech.setdefault(k, [0, 0, []])
            t[0] += 1
            if es in ("errore", "fermo", "login"):
                t[1] += 1
                t[2].append(R.da_iso(v.get("quando")))
        if es == "ok" and k and not v.get("diretta"):
            ultimo_ok[v.get("id")] = i
            uso = v.get("uso") or {}
            if uso.get("output") or uso.get("input"):
                teq = ((uso.get("output") or 0) + 0.1 * (uso.get("input") or 0)) / 1000.0
                for kk in ((k, v["_macro"]), (k, None)):
                    tok.setdefault(kk, []).append(teq)
            if _num(v.get("durata_s")):
                for kk in ((k, v["_macro"]), (k, None)):
                    minuti.setdefault(kk, []).append(v["durata_s"] / 60.0)
        qp, qd = v.get("quota_prima"), v.get("quota_dopo")
        if isinstance(qp, dict) and isinstance(qd, dict):
            delta = [qp[w] - qd[w] for w in qp if _num(qp.get(w)) and _num(qd.get(w))]
            if delta:
                dq.setdefault(v["fornitore"], []).append(max(0.0, max(delta)))
            cd.setdefault(v["fornitore"], []).append((R.da_iso(v.get("quando")), qp, qd))
    # esiti di qualita': automatici (verifica/criteri) per tentativo, del regista sull'ultimo tentativo ok
    Q = I.get("qualita") or {}
    ore_impl = Q.get("accettazione_implicita_ore", 24)
    peso_impl = Q.get("accettazione_implicita_peso", 0.5)
    peso_banale = float(Q["peso_controllo_banale"]) if _num(Q.get("peso_controllo_banale")) else 0.35
    peso_giudice = float(Q["peso_giudice"]) if _num(Q.get("peso_giudice")) else 0.8
    eventi = []  # (indice, braccio, macro, d, delta_pos, delta_neg)
    con_esito = {}
    for i, v in enumerate(deleghe):
        if v.get("ruolo") == "verificatore" or not v.get("_braccio"):
            continue
        vid = v.get("id")
        eq = v.get("esito_qualita")
        reg = esiti_reg.get(vid)
        dp = dn = None
        if reg is not None and ultimo_ok.get(vid) == i:
            val = _qual_valore(reg.get("esito_regista"))
            if val is not None:
                dp = 1.0 if val > 0 else 0.0
                dn = 0.0 if val > 0 else 1.0
                con_esito[vid] = 1.0
        elif eq in _esiti_ctrl_non_valido or v.get("esito") == "controllo-rotto" or vid in ids_ctrl_non_valido:
            # Esiti di controllo rotto/sospetto non devono mai pesare su alpha/beta (ne' accettazione implicita)
            continue
        else:
            voto_q = v.get("voto_qualita")
            banale = bool(v.get("controllo_banale"))
            if _num(voto_q) and 0.0 <= float(voto_q) <= 1.0:
                voto_f = float(voto_q)
                if eq == "ok" and not banale and str(v.get("qualita_fonte") or "").startswith("verifica"):
                    v_eff = (1.0 + peso_giudice * voto_f) / (1.0 + peso_giudice)
                    u_eff = 1.0
                else:
                    v_eff = voto_f
                    u_eff = (
                        float(v["peso_qualita"])
                        if (_num(v.get("peso_qualita")) and 0.0 < float(v["peso_qualita"]) <= 1.0)
                        else peso_giudice
                    )
                dp = u_eff * v_eff
                dn = u_eff * (1.0 - v_eff)
                con_esito[vid] = max(con_esito.get(vid, 0.0), 1.0)
            else:
                val = _qual_valore(eq)
                if val is not None:
                    if val > 0:
                        u_eff = (
                            float(v["peso_qualita"])
                            if (_num(v.get("peso_qualita")) and 0.0 < float(v["peso_qualita"]) <= 1.0)
                            else (peso_banale if banale else 1.0)
                        )
                        dp, dn = u_eff, 0.0
                        con_esito[vid] = max(con_esito.get(vid, 0.0), peso_banale if banale else 1.0)
                    else:
                        dp, dn = 0.0, 1.0
                        con_esito[vid] = max(con_esito.get(vid, 0.0), 1.0)
                elif v.get("esito") == "ok" and ultimo_ok.get(vid) == i:
                    q = R.da_iso(v.get("quando"))
                    if q and (adesso - q).total_seconds() > ore_impl * 3600:
                        dp, dn = float(peso_impl), 0.0
        if dp is not None and v.get("difficolta"):
            eventi.append((i, v["_braccio"], v["_macro"], v["difficolta"], dp, dn))
    dec = Q.get("decadimento", 1.0)
    for i, k, m, d, dp, dn in reversed(eventi):
        g = qual.setdefault((k, m, d), {"pos": 0.0, "neg": 0.0, "n": 0, "peso": 1.0})
        g["pos"] += dp * g["peso"]
        g["neg"] += dn * g["peso"]
        g["n"] += 1
        g["peso"] *= dec
    if pref_stats := _carica_preferenze(R, cfg, (I.get("preferenze") or {}).get("braccio_riferimento") or "gemini-neon:high"):
        for pk, ps in pref_stats.items():
            if len(pk) == 3 and pk[1] is not None and pk[2] is not None and ps.get("n", 0) > 0:
                g = qual.setdefault(pk, {"pos": 0.0, "neg": 0.0, "n": 0, "peso": 1.0})
                g["pos"] += ps["pos"]
                g["neg"] += ps["neg"]
                g["n"] += ps["n"]
    # soglia P7/P8: ultime N deleghe concluse con esito tecnico ok (esclusi controlli rotti/sospetti senza esito umano)
    A = I.get("apprendimento") or {}
    n_fin = A.get("finestra_deleghe", 30)
    ids_ok = sorted(
        (x for x in ultimo_ok if x not in ids_ctrl_non_valido or x in esiti_reg),
        key=lambda x: ultimo_ok[x],
    )[-n_fin:]
    n_con_raw = sum(con_esito.get(x, 0.0) for x in ids_ok)
    n_con = int(round(n_con_raw)) if abs(n_con_raw - round(n_con_raw)) < 1e-9 else round(n_con_raw, 2)
    pct = round(100.0 * n_con_raw / len(ids_ok), 1) if ids_ok else 0.0
    gate = {"con_esito": n_con, "totale": len(ids_ok), "percento": pct,
            "attivo": bool(ids_ok) and len(ids_ok) >= n_fin and pct >= A.get("soglia_esiti_percento", 80)}
    # interruttore: N errori tecnici in M minuti -> pausa
    IT = I.get("interruttore") or {}
    interr = {}
    for k, (_, _, quando) in tech.items():
        rec = sorted(q for q in quando if q and (adesso - q).total_seconds() <= IT.get("minuti", 30) * 60)
        if len(rec) >= IT.get("errori", 3):
            fino = rec[-1] + dt.timedelta(minutes=IT.get("pausa_minuti", 30))
            if fino > adesso:
                interr[k] = fino
    # rete giu' a livello globale
    RG = I.get("rete_giu") or {}
    rete = [v for v in deleghe if v.get("esito") == "rete" and R.da_iso(v.get("quando"))
            and (adesso - R.da_iso(v.get("quando"))).total_seconds() <= RG.get("minuti", 10) * 60]
    rete_giu = (len(rete) >= RG.get("esiti", 3) and len({v["fornitore"] for v in rete}) >= RG.get("fornitori_min", 2))
    return {"tok": tok, "minuti": minuti, "tech": {k: (t[0], t[1]) for k, t in tech.items()}, "qualita": qual,
            "gate": gate, "interruttori": interr, "rete_giu": rete_giu, "delta_quota": dq,
            "consumo_deleghe": cd}


def stato_apprendimento(R, cfg):
    return statistiche(R, cfg)["gate"]


# ---------------------------------------------------------------- deleghe in corso (P9: entrano nel ritmo B)
def _dir_in_corso(R, cfg):
    return R.assicura_dir_privata(os.path.join(R.cartella_dati(cfg), "in-corso"))


def segna_in_corso(R, cfg, ident, fornitore, chiave):
    ident_ok = R.nome_sicuro(str(ident), "id")
    path = R.percorso_confinato(_dir_in_corso(R, cfg), "%d-%s-%s.json" % (os.getpid(), ident_ok, int(time.time() * 1000)))
    R.scrivi_json(path, {"pid": os.getpid(), "id": ident_ok, "fornitore": fornitore, "braccio": chiave,
                         "inizio": R.iso(R.ora())})
    return path


def togli_in_corso(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def deleghe_in_corso(R, cfg):
    conta = {}
    d = _dir_in_corso(R, cfg)
    for fn in os.listdir(d):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(d, fn)
        v = R.leggi_json(p, None)
        vivo = False
        if isinstance(v, dict) and isinstance(v.get("pid"), int):
            vivo = PLAT.pid_vivo(v["pid"])
        if not vivo:
            togli_in_corso(p)
            continue
        conta[v.get("fornitore")] = conta.get(v.get("fornitore"), 0) + 1
    return conta


# ---------------------------------------------------------------- prezzo ombra della quota (P4, P12)
def riserva_finestra(cfg, stato, fornitore, finestra):
    I = _I(cfg)
    rr = I.get("riserva_regista") or {}
    ris = 0.0
    if finestra == rr.get("finestra", "weekly") and _num((rr.get("percento") or {}).get(fornitore)):
        ris = float(rr["percento"][fornitore])
    old = (cfg.get("profili") or {}).get("riserva_regista")
    if isinstance(old, dict) and old.get("fornitore") == fornitore and finestra == "weekly":
        us = None
        for n_cl in _fornitori_claude_cfg(cfg):
            v_us = (stato.get(n_cl) or {}).get("usato_settimana")
            if _num(v_us):
                us = v_us
                break
        if _num(us) and _num(old.get("se_claude_oltre")) and us > old["se_claude_oltre"] and _num(old.get("lascia_percento")):
            ris = max(ris, float(old["lascia_percento"]))
    return ris


def _consumo(R, cfg, voce, finestra, rim, ore, deleghe=None):
    """Consumo B in %/h. Ordine delle fonti (Q2): 1) storia delle letture di quota (quote.json, ultime storia_ore,
    dopo l'ultimo ripristino; include il consumo interattivo dell'utente); 2) quota spesa dalle deleghe registrate
    (quota_prima - quota_dopo nelle ultime storia_ore); 3) neutro B = R/H. Ritorna (B, descrizione, tipo)."""
    Q = _I(cfg).get("quota") or {}
    adesso = R.ora()
    storia_ore = Q.get("storia_ore", 48) if _num(Q.get("storia_ore")) else 48
    punti = []
    for p in voce.get("storia") or []:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            continue
        ts_s, valori = p
        q = R.da_iso(ts_s)
        if q is None or not isinstance(valori, dict) or not _num(valori.get(finestra)):
            continue
        if (adesso - q).total_seconds() <= storia_ore * 3600:
            punti.append((q, float(valori[finestra])))
    punti.sort()
    seg = []
    for q, r in punti:
        if seg and r > seg[-1][1] + 1:
            seg = []
        seg.append((q, r))
    if len(seg) >= 2:
        ore_span = (seg[-1][0] - seg[0][0]).total_seconds() / 3600.0
        if ore_span >= Q.get("storia_ore_min", 1):
            return (max(0.0, (seg[0][1] - seg[-1][1]) / ore_span), t("estensioni.burn_history", hours=ore_span),
                    "storia")
    spesa, n = 0.0, 0
    for quando, qp, qd in deleghe or ():
        if quando is None or (adesso - quando).total_seconds() > storia_ore * 3600:
            continue
        if _num(qp.get(finestra)) and _num(qd.get(finestra)):
            spesa += max(0.0, float(qp[finestra]) - float(qd[finestra]))
            n += 1
    if n:
        return spesa / float(storia_ore), t("estensioni.burn_delegations", n=n, hours=storia_ore), "deleghe"
    return (rim / ore if ore > 0 else 0.0), t("estensioni.burn_neutral"), "neutro"


def braccio_locale(cfg, fornitore, base=None):
    """Fornitore a costo zero: base_lambda 0 oppure quota.metodo 'locale'."""
    if base is None:
        base = ((_I(cfg).get("quota") or {}).get("base_lambda") or {}).get(fornitore, 1)
    f = (cfg.get("fornitori") or {}).get(fornitore) or {}
    return (_num(base) and float(base) == 0) or (f.get("quota") or {}).get("metodo") == "locale"


def lambda_gruppi(R, cfg, stato, in_corso=None, delta_quota=None, consumo_deleghe=None):
    I = _I(cfg)
    Q = I.get("quota") or {}
    adesso = R.ora()
    in_corso = in_corso or {}
    delta_quota = delta_quota or {}
    consumo_deleghe = consumo_deleghe or {}
    soglia_sc = Q.get("soglia_scarsita", 20) if _num(Q.get("soglia_scarsita")) else 20
    sig_sc = Q.get("sigma_scarsita_min", 1.0) if _num(Q.get("sigma_scarsita_min")) else 1.0
    camp = (I.get("costo") or {}).get("campioni_min", 3)
    res = {}
    for forn in cfg["fornitori"]:
        base = (Q.get("base_lambda") or {}).get(forn, 1)
        v = stato.get(forn) or {}
        fin = v.get("finestre") if isinstance(v.get("finestre"), dict) and v.get("finestre") else None
        if fin is None:
            fin = {"unica": {"rimanente": v.get("rimanente"), "ripristino": v.get("ripristino")}} if _num(v.get("rimanente")) else {}
        dq = delta_quota.get(forn) or []
        per_delega = (sorted(dq)[len(dq) // 2] if len(dq) >= camp
                      else (Q.get("quota_per_delega_percento") or {}).get(forn, 0))
        prenotato = in_corso.get(forn, 0) * per_delega
        locale = braccio_locale(cfg, forn, base)
        dett, smax = {}, None
        for w, x in fin.items():
            if not isinstance(x, dict) or not _num(x.get("rimanente")):
                continue
            rim = float(x["rimanente"])
            rip = R.da_iso(x.get("ripristino"))
            ore_w = (Q.get("ore_finestra") or {}).get(w, (Q.get("ore_finestra") or {}).get("unica", 168))
            H = max((rip - adesso).total_seconds() / 3600.0, 0.1) if rip and rip > adesso else float(ore_w)
            ris = riserva_finestra(cfg, stato, forn, w)
            B, fonte, tipo_B = _consumo(R, cfg, v, w, rim, H, consumo_deleghe.get(forn))
            sig = (B * H + prenotato + 1.0) / max(rim - ris, 0.5)
            sig = min(max(sig, Q.get("sigma_min", 0.1)), Q.get("sigma_max", 5))
            scarsa = (not locale) and rim < soglia_sc and sig < sig_sc
            if scarsa:  # Q2: pavimento di scarsita' (quota rimasta sotto soglia_scarsita)
                sig = float(sig_sc)
            dett[w] = {"R": rim, "H": round(H, 1), "B": round(B, 3), "fonte_B": fonte, "tipo_B": tipo_B,
                       "riserva": ris, "prenotato": round(prenotato, 2), "sigma": round(sig, 3), "scarsita": scarsa}
            smax = sig if smax is None else max(smax, sig)
        res[forn] = {"lambda": round(base * (smax if smax is not None else 1.0), 3), "base": base,
                     "finestre": dett, "in_corso": in_corso.get(forn, 0)}
    return res


# ---------------------------------------------------------------- rubrica della difficolta' (P2)
def leggi_rubrica(testo):
    """'A,D,R' con valori 0-2 -> (a, d, r) oppure ValueError."""
    parti = [x.strip() for x in str(testo).split(",")]
    if len(parti) != 3 or not all(x in ("0", "1", "2") for x in parti):
        raise ValueError(t("estensioni.rubric_invalid"))
    return tuple(int(x) for x in parti)


_RE_PERCORSO = re.compile(r"(?<![\w.:/])((?:~|/)[^\s'\"`<>|;,()\[\]{}]+)")


def stima_contesto(R, compito, inputs=()):
    """File toccati e contesto: --input + percorsi citati nel compito (stima di `regista misura`).
    Il compito contiene gia' il testo degli --input accodati."""
    citati = set()
    testo_compito = re.split(r"\n\n--- FILE |<<<DATI-[0-9a-f]+>>>", compito or "", maxsplit=1)[0]  # i percorsi dentro gli --input non contano
    for m in _RE_PERCORSO.finditer(testo_compito):
        p = m.group(1).rstrip(".:")
        pe = R.espandi(p)
        if os.path.isfile(pe) or (not os.path.exists(pe) and re.search(r"\.\w{1,6}$", pe)):
            citati.add(os.path.realpath(pe) if os.path.exists(pe) else pe)
    ins = set(os.path.realpath(R.espandi(x)) for x in (inputs or []))
    extra = [p for p in citati if p not in ins and os.path.isfile(p)]
    tok = int(round(len((compito or "").encode("utf-8", "replace")) / 3.5)) + stima_percorsi(R, extra)["token"]
    return {"n_file": len(citati | ins), "token": tok}


def calcola_rubrica(cfg, voci, n_file, ctx_tok, ruolo="normale"):
    RB = _I(cfg).get("rubrica") or {}
    a, d, r = voci
    if ruolo in ("esame", "finale"):
        r = 2
    fs, cs = RB.get("file_soglie", [1, 4]), RB.get("contesto_soglie_k", [20, 100])
    f = 0 if n_file <= fs[0] else (1 if n_file <= fs[1] else 2)
    ck = ctx_tok / 1000.0
    c = 0 if ck < cs[0] else (1 if ck <= cs[1] else 2)
    tot = f + c + a + d + r
    diff = "facile" if tot <= RB.get("facile_max", 3) else ("media" if tot <= RB.get("media_max", 6) else "difficile")
    pieno = RB.get("difficile_se_giudizio_pieno") and a + d + r == 6
    if pieno:
        diff = "difficile"
    return {"file": f, "contesto": c, "apertura": a, "dominio": d, "rischio": r, "totale": tot,
            "n_file": n_file, "contesto_token": ctx_tok, "difficolta": diff, "giudizio_pieno": bool(pieno)}


# ---------------------------------------------------------------- qualita' e costo atteso (P3, P5, P7, P9)
def p0_da_margine(cfg, s, soglia):
    Q = _I(cfg).get("qualita") or {}
    m = s - soglia
    for mm, p in sorted(Q.get("tabella_p0") or [], key=lambda x: -x[0]):
        if m >= mm - 1e-9:
            return p
    return Q.get("p0_altrimenti", 0.15)


def _mediana(xs):
    xs = sorted(xs)
    n = len(xs)
    return None if not n else (xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0)


def _stima(cfg, serie, chiave, macro, pid, eff, tabella=None, priore=None):
    """Mediana per (braccio, macro), poi (braccio), con almeno campioni_min dati. Altrimenti stima a priori
    (effort vicino dello stesso profilo riscalato, tabella iniziale, priore del chiamante); i pochi campioni
    propri si fondono con la stima a priori pesata campioni_min. Ritorna (valore, fonte) o (None, None)."""
    K = _I(cfg).get("costo") or {}
    camp = K.get("campioni_min", 3)
    molt = _ordine_effort(cfg)
    if macro is not None:
        xs = serie.get((chiave, macro)) or []
        if len(xs) >= camp:
            return _mediana(xs), t("estensioni.est_log_macro", macro=macro, n=len(xs))
    tutti = serie.get((chiave, None)) or []
    if len(tutti) >= camp:
        return _mediana(tutti), t("estensioni.est_log", n=len(tutti))
    # pochi campioni: si fondono solo quelli della stessa macro-categoria
    propri = (serie.get((chiave, macro)) or []) if macro is not None else tutti
    p, fonte_p = None, None
    riscala = not capacita(cfg, pid).get("effort_cambia_modello")
    if riscala:
        for (k2, m2), xs in serie.items():
            if m2 is None and k2.startswith(pid + ":") and len(xs) >= camp:
                e2 = k2.split(":", 1)[1]
                if e2 in molt and eff in molt and molt[e2]:
                    p, fonte_p = _mediana(xs) * molt[eff] / molt[e2], t("estensioni.est_log_scaled", eff=e2)
                    break
    tab = tabella or {}
    if p is None and chiave in tab:
        p, fonte_p = float(tab[chiave]), t("estensioni.est_table")
    if p is None and riscala:
        for k2, val in tab.items():
            if k2.startswith(pid + ":"):
                e2 = k2.split(":", 1)[1]
                if e2 in molt and eff in molt and molt[e2]:
                    p, fonte_p = float(val) * molt[eff] / molt[e2], t("estensioni.est_table_scaled", eff=e2)
                    break
    if p is None and priore is not None:
        p, fonte_p = priore
    if propri:
        m = _mediana(propri)
        if p is None:
            return m, t("estensioni.est_log", n=len(propri))
        return (len(propri) * m + camp * p) / (len(propri) + camp), t(
            "estensioni.est_blend",
            macro=(macro + " ") if macro else "",
            n=len(propri),
            prior=fonte_p,
        )
    return p, fonte_p


def _filtro_braccio(R, cfg, b, stato, inv, st, req, escludi, fornitore):
    if b["fornitore"] in escludi:
        return t("estensioni.filter_exclude")
    if fornitore and b["fornitore"] != fornitore:
        return t("estensioni.filter_provider", prov=fornitore)
    if b["fornitore"] not in cfg["fornitori"]:
        return t("estensioni.filter_missing_provider")
    if not b["attivo"]:
        return t("estensioni.filter_disabled_profile")
    _, eta, escluso = stato_inventario(R, cfg, inv, b)
    if escluso:
        return t("estensioni.filter_inv_ko", days=eta)
    cap = capacita(cfg, b["pid"])
    if req.get("strumenti") and cap.get("strumenti") is False:
        return t("estensioni.filter_needs_tools")
    if req.get("visione") and cap.get("visione") is False:
        return t("estensioni.filter_needs_vision")
    frac = (_I(cfg).get("requisiti") or {}).get("contesto_frazione_max", 0.6)
    if _num(cap.get("contesto_k")) and req.get("token", 0) > frac * cap["contesto_k"] * 1000:
        return t("estensioni.filter_context", tok=req["token"] // 1000, pct=int(frac * 100), cap=cap["contesto_k"])
    ok, perche = R.disponibile(cfg, b["fornitore"], stato, {"modello": b["modello"], "effort": b["effort"],
                                                             "etichetta": b["etichetta"]})
    if not ok:
        return perche
    fino = st["interruttori"].get(b["chiave"])
    if fino:
        return t("estensioni.filter_breaker", until=R.iso(fino)[11:16])
    return None


def risolvi_forzatura(cfg, modello, effort, fornitore=None):
    """--modello M (id del profilo o nome del modello) [--effort E] [--fornitore F] -> bracci candidati."""
    mod = (cfg.get("profili") or {}).get("modelli") or {}
    trovati = []
    for pid, p in mod.items():
        if fornitore and p.get("fornitore") != fornitore:
            continue
        tmpl = p.get("modello", "")
        nome = tmpl.replace("-{effort}", "").replace("{effort}", "")
        if modello in (pid, nome, tmpl) or (effort and tmpl.replace("{effort}", effort) == modello):
            trovati.append(pid)
    return trovati


DEFAULT_PATTERN_ESAMI = r"\b(quiz|esonero|flashcard|domande a risposta multipla|simulazion[ei] d'esame|domande d'esame|prova d'esame)\b|\b(?<!in )esam[ei]\b"


def controlla_coerenza_categoria(cfg, categoria, compito="", inputs=(), fissa=False):
    """Se compito o nomi file --input contengono parole d'esame e categoria != 'esami', forza 'esami'."""
    if fissa or categoria == "esami":
        return categoria, None
    REQ = _I(cfg).get("requisiti") or {}
    pat = REQ.get("pattern_esami") or DEFAULT_PATTERN_ESAMI
    testo = (compito or "") + "\n" + "\n".join(str(x) for x in (inputs or ()))
    if pat and re.search(pat, testo, re.I):
        return "esami", t("regista.category_exam_override", declared=categoria or "")
    return categoria, None


def pianifica(R, cfg, stato, categoria=None, difficolta=None, rubrica=None, ruolo="normale", controllo="regista",
              escludi=(), fornitore=None, modello=None, effort=None, n_file=0, ctx_tok=0, compito="",
              con_input=False, rng=None):
    """Passi 0-5 del progetto: difficolta', filtri, qualita', costo atteso, scelta, partenza della cascata."""
    import random
    rng = rng or random.Random()
    I = _I(cfg)
    Q, K = I.get("qualita") or {}, I.get("costo") or {}
    avvisi = []
    escludi = set(escludi or ())
    macro = macro_di(cfg, categoria) if categoria else None
    ruolo_eff = "esame" if (categoria == "esami" and ruolo == "normale") else ruolo
    rub = calcola_rubrica(cfg, rubrica, n_file, ctx_tok, ruolo_eff) if rubrica is not None else None
    if difficolta:
        d, fonte_d = difficolta, "--difficolta"
    elif rub:
        d, fonte_d = rub["difficolta"], "rubrica"
    else:
        d, fonte_d = "media", "predefinita"
        if categoria:
            avvisi.append(t("estensioni.plan_missing_rubric_warn"))
    REQ = I.get("requisiti") or {}
    try:  # il pattern viene dal config dell'utente: un'espressione non valida non deve fermare il piano
        ha_pattern_strumenti = bool(REQ.get("pattern_strumenti_compito")
                                    and re.search(REQ["pattern_strumenti_compito"], compito or "", re.I))
    except re.error:
        ha_pattern_strumenti = False
    solo_verifica_testo = (controllo == "script" and macro == "testi" and not ha_pattern_strumenti and bool(con_input))
    req = {"strumenti": categoria in (REQ.get("categorie_con_strumenti") or [])
           or (controllo == "script" and not solo_verifica_testo)
           or ha_pattern_strumenti,
           "visione": categoria in (REQ.get("categorie_con_visione") or []), "token": ctx_tok}
    st = statistiche(R, cfg)
    gate = st["gate"]
    p7 = gate["attivo"]
    in_corso = deleghe_in_corso(R, cfg)
    lam = lambda_gruppi(R, cfg, stato, in_corso, st["delta_quota"], st.get("consumo_deleghe"))
    inv = carica_inventario(R, cfg)
    forzato = bool(modello)
    if forzato:
        pids = risolvi_forzatura(cfg, modello, effort, fornitore)
        if not pids:
            raise ValueError(t(
                "estensioni.plan_model_not_found",
                model=modello,
                prov=t("estensioni.plan_model_prov_suffix", prov=fornitore) if fornitore else "",
            ))
        bracci = []
        for pid in pids:
            p = cfg["profili"]["modelli"][pid]
            eff = effort or (p.get("effort") or {}).get(d) or "medium"
            if eff not in ((I.get("bracci") or {}).get(pid) or []):
                avvisi.append(t("estensioni.plan_effort_forced_warn", eff=eff, pid=pid))
            bracci.append(risolvi_braccio(cfg, pid, eff))
    else:
        bracci = tutti_i_bracci(cfg)
    if st["rete_giu"]:
        avvisi.append(t("estensioni.plan_net_down_warn"))
    candidati, esclusi = [], []
    for b in bracci:
        if categoria and not forzato and b["punteggi"].get(categoria) is None:
            continue
        motivo = _filtro_braccio(R, cfg, b, stato, inv, st, req, escludi, fornitore)
        if motivo:
            esclusi.append(dict(b, motivo=motivo))
            continue
        cap = capacita(cfg, b["pid"])
        punt = b["punteggi"].get(categoria) if categoria else None
        delta = (Q.get("delta_effort") or {}).get(b["effort_nome"], 0)
        soglia = (Q.get("soglie") or {}).get(d, 4)
        q_br = (cap.get("q_braccio") or {}).get(b["effort_nome"], {}).get(categoria) if categoria else None
        q_cat = (cap.get("q") or {}).get(categoria) if categoria else None
        if _num(q_br) and 0.0 <= float(q_br) <= 1.0:
            s = (punt + delta) if punt is not None else None
            p0 = max(1e-4, min(1.0 - 1e-4, float(q_br)))
        elif _num(q_cat) and 0.0 <= float(q_cat) <= 1.0:
            s = (punt + delta) if punt is not None else None
            delta_med = (Q.get("delta_effort") or {}).get("medium", 0)
            qb = max(1e-4, min(1.0 - 1e-4, float(q_cat)))
            d_eff = float(delta) - float(delta_med)
            p0 = qb if abs(d_eff) < 1e-9 else 1.0 / (1.0 + math.exp(-(math.log(qb / (1.0 - qb)) + d_eff * 0.5)))
        elif punt is not None:
            s = punt + delta
            p0 = p0_da_margine(cfg, s, soglia)
        else:
            s, p0 = None, None
        n0 = Q.get("priore_n0", 6)
        g = st["qualita"].get((b["chiave"], macro, d)) or {"pos": 0.0, "neg": 0.0, "n": 0}
        if p0 is not None:
            al, be = n0 * p0, n0 * (1 - p0)
            if p7:
                al, be = al + g["pos"], be + g["neg"]
            q = al / (al + be)
        else:
            al = be = None
            q = None
        T, fonte_T = _stima(cfg, st["tok"], b["chiave"], macro, b["pid"], b["effort_nome"], K.get("token_iniziali_k"),
                            priore=(float(K.get("token_predefiniti_k", 30)) * _ordine_effort(cfg).get(b["effort_nome"], 1.0),
                                    t("estensioni.est_default")))
        vel = cap.get("velocita") or 60
        dur_m, fonte_t = _stima(cfg, st["minuti"], b["chiave"], macro, b["pid"], b["effort_nome"],
                                priore=(K.get("minuti_fissi", 0.5) + T * 1000.0 / (vel * 60.0),
                                        t("estensioni.est_speed", vel=vel)))
        n_t, f_t = st["tech"].get(b["chiave"], (0, 0))
        a0, b0 = (K.get("p_tech_priore") or [0.5, 9.5])
        p_tech = (f_t + a0) / (n_t + a0 + b0)
        l_g = lam.get(b["fornitore"], {}).get("lambda", 1.0)
        peso = cap.get("peso", 1.0)
        wt = K.get("w_t_per_minuto", 2)
        c_tok = l_g * peso * T
        c_tempo = wt * dur_m + p_tech * wt * K.get("penalita_tecnica_minuti", 3)
        candidati.append(dict(b, punteggio=punt, s=s, p0=p0, alfa=al, beta=be, n_gruppo=g["n"], q=q,
                              T=T, fonte_T=fonte_T, minuti=dur_m, fonte_minuti=fonte_t, p_tech=p_tech,
                              lam=l_g, peso=peso, c_tok=c_tok, c_tempo=c_tempo, C1=c_tok + c_tempo,
                              famiglia=famiglia(cfg, b["pid"])))
    c_ver = (K.get("verifica") or {}).get(controllo, 0)
    ruolo_q = ruolo_eff if ruolo_eff in ("esame", "finale") else d
    q_min = (Q.get("q_min") or {}).get(ruolo_q, 0.8)
    if candidati:
        rif = max(candidati, key=lambda c: ((c["q"] if c["q"] is not None else 0), -c["C1"]))
        for c in candidati:
            qq = c["q"] if c["q"] is not None else 1.0
            c["c_ver"] = c_ver
            c["rifacimento"] = (1 - qq) * (rif["C1"] + c_ver)
            c["E"] = c["C1"] + c_ver + c["rifacimento"]
            c["ammesso"] = forzato or (c["q"] is not None and c["q"] >= q_min - 1e-9)
    # P10: effort medio di base sui compiti medi
    base = (Q.get("effort_base") or {}).get(d)
    if base and not forzato:
        molt = _ordine_effort(cfg)
        pid_base = {c["pid"] for c in candidati if c["effort_nome"] == base and c["ammesso"]}
        for c in candidati:
            if c["ammesso"] and c["pid"] in pid_base and molt.get(c["effort_nome"], 0) > molt.get(base, 0):
                c["ammesso"] = False
                c["nota"] = t("estensioni.plan_above_base_effort")
    ammessi = sorted([c for c in candidati if c["ammesso"]], key=lambda c: c["E"])
    PL = I.get("preferenza_locale") if isinstance(I.get("preferenza_locale"), dict) else {}
    if ammessi and not forzato and PL.get("attiva", True):
        marg = float(PL["margine"]) if _num(PL.get("margine")) else 0.10
        loc = [c for c in ammessi if braccio_locale(cfg, c["fornitore"], (lam.get(c["fornitore"]) or {}).get("base"))]
        if loc and loc[0] is not ammessi[0] and loc[0]["E"] <= ammessi[0]["E"] * (1 + marg) + 1e-9:
            loc[0]["preferenza_locale"] = True
            ammessi.remove(loc[0])
            ammessi.insert(0, loc[0])
    altri = sorted([c for c in candidati if not c["ammesso"]], key=lambda c: (-(c["q"] or 0), c["E"]))
    if not ammessi and altri:
        avvisi.append(t("estensioni.plan_no_arm_qmin", q_min=q_min))
    sicuro = ammessi[0] if ammessi else (altri[0] if altri else None)
    scelto, modo = sicuro, ("forzato" if forzato else "sicuro")
    esplorazione = False
    controllo_ok = controllo in ("script", "criteri")
    EX = I.get("esplorazione") or {}
    prob_diff = EX.get("probabilita_per_difficolta") if isinstance(EX.get("probabilita_per_difficolta"), dict) else {}
    prob_espl = prob_diff.get(d, EX.get("probabilita", 0.1))
    n_max_eff = EX.get("n_max_facile", 15) if d == "facile" else EX.get("n_max", 10)
    p0_min_eff = EX.get("p0_min_facile", 0.50) if d == "facile" else EX.get("p0_min", 0.6)
    if (sicuro and not forzato and p7 and d in ("facile", "media") and ruolo_eff == "normale" and controllo_ok
            and rng.random() < prob_espl):
        pool = []
        for c in candidati:
            if (c["q"] is not None and c["n_gruppo"] < n_max_eff and (c["p0"] or 0) >= p0_min_eff
                    and c["lam"] <= EX.get("lambda_max", 2)):
                qt = rng.betavariate(max(c["alfa"], 1e-3), max(c["beta"], 1e-3))
                if qt >= q_min - EX.get("tolleranza_q", 0.1):
                    e_t = c["C1"] + c_ver + (1 - qt) * (sicuro["C1"] + c_ver)
                    pool.append((e_t, c))
        if pool:
            e_t, c = min(pool, key=lambda x: x[0])
            if c is not sicuro:
                scelto, modo, esplorazione = c, "esplorazione", True
    CA = I.get("cascata") or {}
    cascata_ok = (controllo_ok and d != "difficile" and ruolo_eff == "normale" and not forzato)
    if sicuro and cascata_ok and not esplorazione:
        econ = [c for c in candidati if c["q"] is not None and c["q"] >= q_min - CA.get("tolleranza_q", 0.15)]
        if econ:
            c = min(econ, key=lambda x: x["C1"])
            e_c = c["C1"] + c_ver + (1 - c["q"]) * (sicuro["C1"] + c_ver)
            c["E_cascata"] = e_c
            pref_loc = sicuro.get("preferenza_locale") and not braccio_locale(cfg, c["fornitore"])
            if c is not sicuro and e_c < sicuro["E"] and not pref_loc:
                scelto, modo = c, "cascata"
    ordine = ([scelto] if scelto else []) + [c for c in ammessi + altri if c is not scelto]
    return {"categoria": categoria, "macro": macro, "difficolta": d, "fonte_difficolta": fonte_d, "rubrica": rub,
            "ruolo": ruolo_eff, "controllo": controllo, "q_min": q_min, "c_ver": c_ver, "gate": gate,
            "p7": p7, "lambda": lam, "candidati": candidati, "ordine": ordine, "esclusi": esclusi,
            "sicuro": sicuro, "scelto": scelto, "modo": modo, "esplorazione": esplorazione,
            "cascata_ok": cascata_ok, "forzato": forzato, "avvisi": avvisi, "rete_giu": st["rete_giu"],
            "requisiti": req}


def prossimo_salto(cfg, piano, corrente, provati, ultimo_salto):
    """Cascata (P6): braccio con q piu' alto di almeno salto_q_min o di altra famiglia; l'ultimo salto va
    al sicuro; un'esplorazione fallita torna subito al sicuro."""
    CA = _I(cfg).get("cascata") or {}
    sicuro = piano["sicuro"]
    if sicuro and sicuro["chiave"] not in provati and (ultimo_salto or corrente.get("_esplorazione")):
        return sicuro
    q_cur = corrente.get("q") or 0
    soglia = piano["q_min"] - CA.get("tolleranza_q", 0.15)
    for c in sorted(piano["candidati"], key=lambda x: x["E"]):
        if c["chiave"] in provati or (c["q"] or 0) < soglia:
            continue
        if (c["q"] or 0) >= q_cur + CA.get("salto_q_min", 0.05) or c["famiglia"] != corrente.get("famiglia"):
            return c
    if sicuro and sicuro["chiave"] not in provati:
        return sicuro
    return None


def formato_risposta(cfg, categoria):
    F = _I(cfg).get("formato_risposta") or {}
    righe = [F.get("predefinito")] + ([F.get(categoria)] if categoria else [])
    return "\n".join(r for r in righe if r)


# ---------------------------------------------------------------- controlli di qualita' (P6, P7, P11)
_RE_VERIFICA_ROTTA = re.compile(
    r"syntax error|unexpected EOF|command not found|No such file or directory: .*(?:sh|bash)"
    # Windows cmd.exe (English / Italian)
    r"|is not recognized as an internal or external command"
    r"|non .{1,3} riconosciuto come comando interno o esterno",
    re.I,
)
_RE_TMP_PATH = re.compile(
    r"(?:/private)?/(?:var/folders|tmp)/[^\s'\"`,;:)\]]+"
    r"|[A-Za-z]:\\[^\s'\"`,;:)\]]*\\(?:Temp|tmp)\\[^\s'\"`,;:)\]]+",
    re.I,
)
_RE_DURATA = re.compile(
    r"\b\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\b"
    r"|\b\d+(?:\.\d+)?\s*(?:ms|us|ns|µs|sec|secs|seconds?|min|mins|minutes?|hrs?|hours?|s|m|h)\b",
    re.I,
)
_RE_HEX_ADDR = re.compile(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]+")
_RE_NUMERI = re.compile(r"\d+(?:\.\d+)?")


def normalizza_output_verifica(testo):
    """Normalizza l'output di --verifica togliendo percorsi temporanei, durate, indirizzi hex e numeri.
    Ritorna '' se l'output non contiene altro oltre al codice d'uscita (es. 'exit 1')."""
    if not testo:
        return ""
    s_raw = str(testo).strip()
    corpo = re.sub(r"^exit\s+-?\d+\s*:?\s*", "", s_raw, flags=re.I)
    if not corpo.strip():
        return ""
    s = _RE_TMP_PATH.sub("<TMP>", s_raw)
    s = _RE_DURATA.sub("<DUR>", s)
    s = _RE_HEX_ADDR.sub("<HEX>", s)
    s = _RE_NUMERI.sub("<N>", s)
    return re.sub(r"\s+", " ", s).strip()


def precontrollo_verifica(comando, cwd, timeout):
    """Esegue --verifica una volta prima di delegare per intercettare comandi rotti (126/127 o errori shell).
    Ritorna (stato, dettaglio) con stato in ('ok', 'ko', 'rotto')."""
    import subprocess
    try:
        r = subprocess.run(comando, shell=True, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return "ko", t("estensioni.verify_timeout", sec=timeout)
    except OSError as e:
        return "rotto", t("estensioni.verify_launch_err", err=e)
    stderr = r.stderr or ""
    uscita = ((r.stdout or "") + stderr).strip()
    dett = "exit %d%s" % (r.returncode, (": " + uscita[-300:]) if uscita else "")
    if r.returncode in (126, 127, 9009) or _RE_VERIFICA_ROTTA.search(stderr):
        return "rotto", dett
    if r.returncode == 0:
        return "ok", dett
    return "ko", dett


def esegui_verifica(comando, cwd, timeout, risposta_path=None):
    import os
    import subprocess
    env = None
    if risposta_path:
        env = dict(os.environ)
        env["REGISTA_RISPOSTA"] = str(risposta_path)
    try:
        r = subprocess.run(comando, shell=True, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, env=env)
        uscita = ((r.stdout or "") + (r.stderr or "")).strip()
        return r.returncode == 0, "exit %d%s" % (r.returncode, (": " + uscita[-300:]) if uscita else "")
    except subprocess.TimeoutExpired:
        return False, t("estensioni.verify_timeout", sec=timeout)
    except OSError as e:
        return False, t("estensioni.verify_launch_err", err=e)


def _testo_file_modificati(cwd, righe, limite):
    pezzi, tot = [], 0
    for r in righe:
        p = re.sub(r"^[ MADRCU?!]{1,2} ", "", r).strip()
        pe = os.path.join(cwd, p)
        if not os.path.isfile(pe) or _e_binario(pe):
            continue
        try:
            with open(pe, encoding="utf-8", errors="replace") as fh:
                testo = fh.read(limite)
        except OSError:
            continue
        pezzi.append("--- FILE %s ---\n%s" % (p, testo))
        tot += len(testo)
        if tot >= limite:
            break
    return "\n\n".join(pezzi)[:limite]


DEFAULT_PATTERN_CONTROLLO_BANALE = r"^\s*(test\s+-[efds]|ls\b|true\b|regista\s+(controlla|check)\s+(esiste|exists))"
_RE_RUNNER_NOTI = re.compile(
    r"\b(pytest|py\.test|unittest|npm\s+test|pnpm\s+test|yarn\s+test|cargo\s+test|go\s+test|vitest|jest|mocha)\b",
    re.I,
)
_RE_INDICATORI_TEST = re.compile(r"\b(passed|failed|tests?|assertions?|assert)\b", re.I)


def controllo_e_banale(comando, dettaglio, cfg=None):
    """Classifica un --verifica passato (exit 0) come banale o ricco con regole deterministiche."""
    if _RE_RUNNER_NOTI.search(comando or ""):
        return False
    Q = _I(cfg or {}).get("qualita") or {}
    pat = Q.get("pattern_controllo_banale") or DEFAULT_PATTERN_CONTROLLO_BANALE
    if pat and re.search(pat, comando or "", re.I):
        return True
    s = str(dettaglio or "")
    if s.startswith("exit 0: "):
        uscita = s[len("exit 0: "):]
    elif s == "exit 0":
        uscita = ""
    else:
        uscita = s
    if _RE_INDICATORI_TEST.search(uscita):
        return False
    max_car = int(Q["output_banale_max_caratteri"]) if _num(Q.get("output_banale_max_caratteri")) else 16
    return len(uscita.strip()) <= max_car


def campiona_giudice(ident, prob, seme=None):
    """Campionamento deterministico 1 su N basato su ident e seme opzionale."""
    import random
    if not _num(prob) or float(prob) <= 0.0:
        return False
    if float(prob) >= 1.0:
        return True
    chiave = str(ident) if seme is None else ("%s:%s" % (seme, ident))
    return random.Random(chiave).random() < float(prob)


def giudizi_campione_oggi(R, cfg):
    """Conta quante chiamate al giudice campionario sono gia' state registrate oggi."""
    oggi = R.ora().strftime("%Y-%m-%d")
    return sum(
        1 for v in _registro(R, cfg)
        if isinstance(v, dict) and not v.get("prova")
        and v.get("giudizio_campione") == "giudicato"
        and str(v.get("quando") or "")[:10] == oggi
    )


def parsa_voto_giudice(testo):
    """Estrae un voto continuo in [0.0, 1.0] e una motivazione dalla risposta del giudice."""
    if not testo:
        return None, ""
    for riga in reversed(str(testo).splitlines()):
        r = riga.strip()
        if not r:
            continue
        m = re.match(
            r"^(?:VOTO|SCORE)\s*[:=]\s*([01](?:[.,]\d+)?)(?:\s*/\s*1(?:[.,]0+)?)?(?:\s*[-–:]\s*(.*))?$",
            r,
            re.I,
        ) or re.match(
            r"^([01](?:[.,]\d+)?)(?:\s*/\s*1(?:[.,]0+)?)?(?:\s*[-–:]\s*(.*))?$",
            r,
        )
        if not m:
            continue
        try:
            val = float(m.group(1).replace(",", "."))
        except ValueError:
            continue
        if 0.0 <= val <= 1.0:
            motivo = (m.group(2) or "").strip()[:200]
            return round(val, 3), motivo
    return None, ""


def verifica_criteri(R, cfg, criteri, risposta, file_mod, cwd, famiglia_operaio, stato, log_path, categoria,
                     compito="", difficolta=None, voto_continuo=None):
    """P11: un verificatore di famiglia diversa giudica il lavoro sui criteri scritti o sul compito.
    Ritorna (esito ok|ko|None, motivo, chiave del verificatore, voto 0..1|None)."""
    V = _I(cfg).get("verificatore") or {}
    if categoria not in (V.get("categorie") or []):
        return None, t("estensioni.verifier_cat_excluded", cat=categoria), None, None
    lang_op = I18N.lingua_operai(cfg)
    lim = V.get("max_caratteri", 40000)
    materiale = t("worker.verifier_response_hdr", _lang=lang_op) + (risposta or "")[-lim // 2:]
    extra = _testo_file_modificati(cwd, file_mod or [], lim // 2)
    if extra:
        materiale += t("worker.verifier_files_hdr", _lang=lang_op) + extra
    usa_voto = bool(V.get("voto_continuo", True)) if voto_continuo is None else bool(voto_continuo)
    if criteri is not None and criteri.strip():
        target_txt = criteri.strip()
        target_lbl = t("worker.verifier_criteria_label", _lang=lang_op)
    else:
        target_txt = (compito or "").strip()
        target_lbl = t("worker.verifier_task_label", _lang=lang_op)
    if not target_txt:
        return None, t("estensioni.verifier_none"), None, None
    work_enc = R.incapsula_dati(materiale, t("worker.verifier_work_label", _lang=lang_op), lang=lang_op)
    crit_enc = R.incapsula_dati(target_txt, target_lbl, lang=lang_op)
    if usa_voto:
        prompt = t("worker.verifier_score_prompt", _lang=lang_op, target_name=target_lbl, criteria=crit_enc, work=work_enc)
    else:
        prompt = t("worker.verifier_prompt", _lang=lang_op, criteria=crit_enc, work=work_enc)
    for pid, eff in V.get("ordine") or []:
        if pid not in (cfg.get("profili") or {}).get("modelli", {}) or famiglia(cfg, pid) == famiglia_operaio:
            continue
        b = risolvi_braccio(cfg, pid, eff)
        if difficolta == "difficile" and braccio_locale(cfg, b["fornitore"]):
            continue
        cap = capacita(cfg, pid)
        frac = (_I(cfg).get("requisiti") or {}).get("contesto_frazione_max", 0.6)
        if _num(cap.get("contesto_k")) and len(prompt) / 3.5 > frac * cap["contesto_k"] * 1000:
            continue
        sc = {"modello": b["modello"], "effort": b["effort"], "etichetta": b["etichetta"]}
        if hasattr(R, "_aggiorna_stato_da_disco"):
            stato = R._aggiorna_stato_da_disco(cfg, stato, b["fornitore"])
        ok, _ = R.disponibile(cfg, b["fornitore"], stato, sc)
        if not ok:
            continue
        t0 = time.time()
        esito, testo, dett, uso = R.esegui_su(cfg, b["fornitore"], sc, prompt, cwd, log_path, categoria="verifica")
        if esito == "ok" and (testo or "").lstrip().upper().startswith("NON_POSSO"):
            esito, dett = "errore", t("estensioni.verifier_no_tools", text=testo.strip()[:150])
        R.registra(cfg, {"id": os.path.basename(log_path)[:-4], "fornitore": b["fornitore"], "livello": b["etichetta"],
                         "braccio": b["chiave"], "esito": esito, "tipo": "verifica", "ruolo": "verificatore",
                         "durata_s": round(time.time() - t0, 1), "dettaglio": (dett or "")[:200], "uso": uso,
                         "compito": "verifica sui criteri"})
        if esito != "ok":
            continue
        if usa_voto:
            voto, motivo = parsa_voto_giudice(testo)
            if voto is not None:
                soglia = float(V["soglia_voto_ok"]) if _num(V.get("soglia_voto_ok")) else 0.6
                return ("ok" if voto >= soglia else "ko"), (motivo or ("%.2f" % voto)), b["chiave"], voto
        else:
            trovati = re.findall(r"^\W*(OK|KO)\b[ :\-]*(.*)$", testo or "", re.M)
            if trovati:
                v, motivo = trovati[-1]
                voto = 1.0 if v == "OK" else 0.0
                return ("ok" if v == "OK" else "ko"), (motivo.strip()[:200] or v), b["chiave"], voto
    return None, t("estensioni.verifier_none"), None, None


# ---------------------------------------------------------------- pulizia del registro (P1)
def cmd_pulisci_registro(R, a):
    """Rietichetta errori di rete tramite pattern_rete, completa modello, braccio, categoria e macro-categoria;
    --segna-prove ID,ID marca deleghe di collaudo (restano nel registro, escono dalle statistiche).
    Senza --applica mostra solo cosa cambierebbe."""
    cfg = R.carica_config()
    dati = R.cartella_dati(cfg)
    path = os.path.join(dati, "registro.jsonl")
    pat_rete = cfg["esecuzione"].get("pattern_rete") or "a^"
    em = mappa_etichette(cfg)
    categorie = (cfg.get("profili") or {}).get("categorie") or {}
    marca = "v1"
    prove = set(x for x in (getattr(a, "segna_prove", None) or "").split(",") if x)
    with R._lock_file(os.path.join(dati, "registro.lock")):
        righe = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
        nuove, conta = [], {"rete": 0, "modello": 0, "braccio": 0, "categoria": 0, "macro": 0}
        for r in righe:
            try:
                v = json.loads(r)
            except ValueError:
                nuove.append(r)
                continue
            if isinstance(v, dict) and v.get("id") in prove and not v.get("prova"):
                v["prova"] = True
                conta["prove"] = conta.get("prove", 0) + 1
            if not isinstance(v, dict) or v.get("evento") or not v.get("fornitore") or v.get("pulito") == marca:
                nuove.append(json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else r)
                continue
            det = str(v.get("dettaglio") or "")
            if v.get("esito") == "errore" and re.search(pat_rete, det, re.I):
                v["esito_originale"], v["esito"] = v["esito"], "rete"
                v["nota_pulizia"] = "errore di rete rilevato da pattern_rete"
                conta["rete"] += 1
            f = cfg["fornitori"].get(v["fornitore"]) or {}
            liv = v.get("livello")
            if not v.get("modello") and isinstance(liv, str) and liv in (f.get("modelli") or {}) \
                    and (f.get("quota") or {}).get("metodo") != "locale":
                m = f["modelli"][liv]
                v["modello"] = (m["modello"] + "/" + m.get("effort", "")) if isinstance(m, dict) else m
                conta["modello"] += 1
            k = v.get("braccio") or em.get((v["fornitore"], v.get("modello") or liv))
            if k and not v.get("braccio"):
                v["braccio"] = k
                conta["braccio"] += 1
            cat = v.get("categoria") or (v.get("tipo") if v.get("tipo") in categorie else None)
            if cat and not v.get("categoria"):
                v["categoria"] = cat
                conta["categoria"] += 1
            if cat and not v.get("macro") and macro_di(cfg, cat):
                v["macro"] = macro_di(cfg, cat)
                conta["macro"] += 1
            v["pulito"] = marca
            nuove.append(json.dumps(v, ensure_ascii=False))
        print(t(
            "estensioni.clean_summary",
            rows=len(righe),
            net=conta["rete"],
            mod=conta["modello"],
            arm=conta["braccio"],
            cat=conta["categoria"],
            macro=conta["macro"],
            tests=conta.get("prove", 0),
        ))
        if not getattr(a, "applica", False):
            print(t("estensioni.clean_dry"))
            return 0
        bak = path + ".bak-" + time.strftime("%Y%m%d-%H%M%S")
        with R.apri_privato(bak, "w", encoding="utf-8") as fh:
            fh.write("\n".join(righe) + ("\n" if righe else ""))
        R.scrivi_testo_atomico(path, "\n".join(nuove) + ("\n" if nuove else ""))
        print(t("estensioni.clean_written", bak=bak))
    return 0


# ---------------------------------------------------------------- cache esatta e accorpamento (Funzione 9)
_CACHE_CAT_DEFAULT = ("serie", "sintesi", "verifica", "documenti", "dati", "email")
_CACHE_PAT_SENSIBILI = r"(?i)(password|api[_-]?key|secret|bearer|\.env|private[_-]?key)"


def cache_cfg(cfg):
    I = _I(cfg)
    raw = I.get("cache") if isinstance(I.get("cache"), dict) else {}
    cats = raw.get("categorie_ammesse")
    return {
        "attiva": bool(raw.get("attiva", True)),
        "ttl_ore": float(raw["ttl_ore"]) if _num(raw.get("ttl_ore")) else 168.0,
        "max_mb": float(raw["max_mb"]) if _num(raw.get("max_mb")) else 50.0,
        "categorie_ammesse": list(cats) if isinstance(cats, list) else list(_CACHE_CAT_DEFAULT),
        "pattern_sensibili": raw.get("pattern_sensibili") if "pattern_sensibili" in raw else _CACHE_PAT_SENSIBILI,
    }


def cache_ammessa(cfg, categoria, strumenti, compito="", input_paths=(), criteri="", no_cache=False):
    if no_cache or strumenti:
        return False
    cc = cache_cfg(cfg)
    if not cc["attiva"]:
        return False
    if not categoria or categoria not in cc["categorie_ammesse"]:
        return False
    pat = cc["pattern_sensibili"]
    if pat:
        try:
            rx = re.compile(pat)
        except re.error:
            rx = None
        if rx is not None:
            if rx.search(compito or "") or rx.search(criteri or ""):
                return False
            for p in input_paths or ():
                if rx.search(str(p)):
                    return False
    return True


def _normalizza_prompt_cache(testo):
    return re.sub(r"<<<(FINE-)?DATI-[0-9a-f]+>>>", r"<<<\1DATI>>>", testo or "")


def hash_file_input(R, input_paths=()):
    hashes = []
    for p in input_paths or ():
        with open(R.espandi(p), "rb") as fh:
            hashes.append(hashlib.sha256(fh.read()).hexdigest())
    hashes.sort()
    return hashlib.sha256("|".join(hashes).encode("utf-8")).hexdigest()


def chiave_cache(R, prompt_completo, input_paths, braccio, categoria, criteri=""):
    h_prompt = hashlib.sha256(_normalizza_prompt_cache(prompt_completo).encode("utf-8", errors="replace")).hexdigest()
    h_input = hash_file_input(R, input_paths)
    h_crit = hashlib.sha256((criteri or "").encode("utf-8", errors="replace")).hexdigest()
    raw = "|".join(("v1", h_prompt, h_input, str(braccio or ""), str(categoria or ""), h_crit))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _dir_cache(R, cfg, crea=False):
    base = os.path.join(R.cartella_dati(cfg), "cache")
    if crea:
        R.assicura_dir_privata(base)
    return base


def _iter_voci_cache(cache_dir):
    if not os.path.isdir(cache_dir):
        return
    for pref in os.listdir(cache_dir):
        sub = os.path.join(cache_dir, pref)
        if not os.path.isdir(sub):
            continue
        for fn in os.listdir(sub):
            if fn.endswith(".json"):
                yield os.path.join(sub, fn)


def cache_cerca(R, cfg, chiave):
    cc = cache_cfg(cfg)
    if not cc["attiva"] or cc["ttl_ore"] <= 0:
        return None
    cache_dir = _dir_cache(R, cfg, crea=False)
    path = os.path.join(cache_dir, chiave[:2], chiave + ".json")
    if not os.path.exists(path):
        return None
    voce = R.leggi_json(path, None)
    if not isinstance(voce, dict) or "risposta" not in voce:
        return None
    adesso = R.ora()
    scade = R.da_iso(voce.get("scade_il"))
    creato = R.da_iso(voce.get("creato"))
    scaduta = False
    if scade is not None and adesso >= scade:
        scaduta = True
    elif creato is not None and (adesso - creato).total_seconds() >= cc["ttl_ore"] * 3600.0:
        scaduta = True
    if scaduta:
        try:
            os.unlink(path)
        except OSError:
            pass
        return None
    try:
        voce["ultimo_uso"] = R.iso(adesso)
        R.scrivi_json(path, voce)
    except OSError:
        pass
    return voce


def cache_applica_limite(R, cfg):
    cc = cache_cfg(cfg)
    cache_dir = _dir_cache(R, cfg, crea=False)
    if not os.path.isdir(cache_dir):
        return 0
    limite = max(0.0, cc["max_mb"]) * 1024.0 * 1024.0
    adesso = R.ora()
    rimosse = 0
    attive = []
    tot_bytes = 0
    for path in list(_iter_voci_cache(cache_dir)):
        try:
            sz = os.path.getsize(path)
        except OSError:
            continue
        voce = R.leggi_json(path, None)
        scade = R.da_iso(voce.get("scade_il")) if isinstance(voce, dict) else None
        if not isinstance(voce, dict) or (scade is not None and adesso >= scade):
            try:
                os.unlink(path)
                rimosse += 1
            except OSError:
                pass
            continue
        lu = R.da_iso(voce.get("ultimo_uso")) or R.da_iso(voce.get("creato")) or adesso
        attive.append((lu, sz, path))
        tot_bytes += sz
    if tot_bytes > limite:
        attive.sort(key=lambda x: x[0])
        for _, sz, path in attive:
            if tot_bytes <= limite:
                break
            try:
                os.unlink(path)
                tot_bytes -= sz
                rimosse += 1
            except OSError:
                pass
    return rimosse


def cache_salva(R, cfg, chiave, *, id_origine, braccio, fornitore, livello, modello, effort,
                categoria, esito_qualita, qualita_fonte, risposta):
    cc = cache_cfg(cfg)
    if not cc["attiva"] or cc["ttl_ore"] <= 0:
        return None
    cache_dir = _dir_cache(R, cfg, crea=True)
    sub = R.assicura_dir_privata(os.path.join(cache_dir, chiave[:2]))
    path = R.percorso_confinato(sub, chiave + ".json")
    adesso = R.ora()
    scade = adesso + dt.timedelta(hours=float(cc["ttl_ore"]))
    voce = {
        "v": 1,
        "chiave": chiave,
        "creato": R.iso(adesso),
        "scade_il": R.iso(scade),
        "ultimo_uso": R.iso(adesso),
        "id_origine": id_origine,
        "braccio": braccio,
        "fornitore": fornitore,
        "livello": livello,
        "modello": modello,
        "effort": effort,
        "categoria": categoria,
        "esito_qualita": esito_qualita,
        "qualita_fonte": qualita_fonte,
        "risposta": risposta,
        "dimensione": len((risposta or "").encode("utf-8", errors="replace")),
    }
    R.scrivi_json(path, voce)
    cache_applica_limite(R, cfg)
    return path


def cache_invalida_per_id(R, cfg, ident):
    cache_dir = _dir_cache(R, cfg, crea=False)
    if not os.path.isdir(cache_dir):
        return 0
    rimosse = 0
    for path in list(_iter_voci_cache(cache_dir)):
        voce = R.leggi_json(path, None)
        if isinstance(voce, dict) and voce.get("id_origine") == ident:
            try:
                os.unlink(path)
                rimosse += 1
            except OSError:
                pass
    return rimosse


def cache_statistiche(R, cfg):
    cache_dir = _dir_cache(R, cfg, crea=False)
    if not os.path.isdir(cache_dir):
        return {"entries": 0, "expired": 0, "size_bytes": 0, "path": cache_dir}
    adesso = R.ora()
    entries, expired, size_bytes = 0, 0, 0
    for path in _iter_voci_cache(cache_dir):
        entries += 1
        try:
            size_bytes += os.path.getsize(path)
        except OSError:
            pass
        voce = R.leggi_json(path, None)
        scade = R.da_iso(voce.get("scade_il")) if isinstance(voce, dict) else None
        if scade is not None and adesso >= scade:
            expired += 1
    return {"entries": entries, "expired": expired, "size_bytes": size_bytes, "path": cache_dir}


def cache_svuota(R, cfg):
    cache_dir = _dir_cache(R, cfg, crea=False)
    if not os.path.isdir(cache_dir):
        return {"count": 0, "size_bytes": 0, "path": cache_dir}
    count, size_bytes = 0, 0
    for path in list(_iter_voci_cache(cache_dir)):
        try:
            size_bytes += os.path.getsize(path)
        except OSError:
            pass
        try:
            os.unlink(path)
            count += 1
        except OSError:
            pass
    for pref in os.listdir(cache_dir):
        sub = os.path.join(cache_dir, pref)
        if os.path.isdir(sub):
            try:
                os.rmdir(sub)
            except OSError:
                pass
    return {"count": count, "size_bytes": size_bytes, "path": cache_dir}


def accorpamento_cfg(cfg):
    I = _I(cfg)
    raw = I.get("accorpamento") if isinstance(I.get("accorpamento"), dict) else {}
    cats = raw.get("categorie")
    return {
        "attivo": bool(raw.get("attivo", True)),
        "categorie": list(cats) if isinstance(cats, list) else ["serie"],
        "max_elementi": int(raw["max_elementi"]) if _num(raw.get("max_elementi")) else 8,
        "max_token_elemento": int(raw["max_token_elemento"]) if _num(raw.get("max_token_elemento")) else 1500,
        "contesto_frazione_max": float(raw["contesto_frazione_max"]) if _num(raw.get("contesto_frazione_max")) else 0.35,
        "riprova_singoli_su_errore": bool(raw.get("riprova_singoli_su_errore", True)),
    }


def carica_batch_jsonl(R, path):
    p = R.espandi(path)
    try:
        with open(p, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as e:
        raise ValueError(t("regista.run_batch_invalid_file", path=path, err=e))
    items = []
    seen_ids = set()
    for idx, line in enumerate(lines, start=1):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError as e:
            raise ValueError(t("regista.run_batch_invalid_line", line=idx, path=path, err=e))
        if not isinstance(obj, dict) or not str(obj.get("id") or "").strip() or not isinstance(obj.get("compito"), str) or not obj["compito"].strip():
            raise ValueError(t("regista.run_batch_invalid_line", line=idx, path=path, err="missing id or compito"))
        item_id = str(obj["id"]).strip()
        if item_id in seen_ids:
            raise ValueError(t("regista.run_batch_duplicate_id", id=item_id, path=path))
        seen_ids.add(item_id)
        inp = obj.get("input")
        if inp is None:
            inp_list = []
        elif isinstance(inp, str):
            inp_list = [inp] if inp.strip() else []
        elif isinstance(inp, list) and all(isinstance(x, str) for x in inp):
            inp_list = [x for x in inp if x.strip()]
        else:
            raise ValueError(t("regista.run_batch_invalid_line", line=idx, path=path, err="invalid input"))
        out_p = obj.get("out")
        if out_p is not None and (not isinstance(out_p, str) or not out_p.strip()):
            raise ValueError(t("regista.run_batch_invalid_line", line=idx, path=path, err="invalid out"))
        items.append({"id": item_id, "compito": obj["compito"], "input": inp_list, "out": out_p})
    if not items:
        raise ValueError(t("regista.run_batch_empty", path=path))
    return items


def impacchetta_lotti(items, cfg, base_tokens=0, contesto_k=128):
    ac = accorpamento_cfg(cfg)
    max_el = max(1, ac["max_elementi"])
    max_tok_el = max(1, ac["max_token_elemento"])
    cap_tok = max(1000, int(ac["contesto_frazione_max"] * float(contesto_k or 128) * 1000))
    lotti, singoli = [], []
    cur = []
    cur_tok = base_tokens
    for it in items:
        tok = max(1, len(it.get("prompt_testo") or it.get("compito") or "") // 4)
        if tok > max_tok_el:
            singoli.append(it)
            continue
        ovh = 80
        if cur and (len(cur) >= max_el or cur_tok + tok + ovh > cap_tok):
            if len(cur) == 1:
                singoli.extend(cur)
            else:
                lotti.append(cur)
            cur = [it]
            cur_tok = base_tokens + tok + ovh
        else:
            cur.append(it)
            cur_tok += tok + ovh
    if cur:
        if len(cur) == 1:
            singoli.extend(cur)
        else:
            lotti.append(cur)
    return lotti, singoli


def costruisci_prompt_lotto(R, lotto, lang_op=None):
    nonce = secrets.token_hex(4)
    blocks = []
    for it in lotto:
        blocks.append(R.incapsula_dati(it["prompt_testo"], etichetta="ID: %s" % it["id"], lang=lang_op))
    prompt = t(
        "worker.batch_prompt",
        _lang=lang_op,
        n=len(lotto),
        nonce=nonce,
        ids=", ".join(it["id"] for it in lotto),
        items="\n\n".join(blocks),
    )
    return nonce, prompt


def separa_risposte_lotto(testo, nonce, ids):
    trovati = {}
    mancanti = []
    for item_id in ids:
        pat = re.compile(
            r"<<<RISPOSTA-%s-%s>>>\r?\n?(.*?)\r?\n?<<<FINE-RISPOSTA-%s-%s>>>"
            % (re.escape(nonce), re.escape(item_id), re.escape(nonce), re.escape(item_id)),
            re.DOTALL,
        )
        matches = pat.findall(testo or "")
        if len(matches) == 1 and matches[0].strip():
            trovati[item_id] = matches[0].strip()
        else:
            mancanti.append(item_id)
    return trovati, mancanti
