#!/usr/bin/env python3
"""Probe one model arm: ping_modelli.py PROVIDER MODEL [EFFORT]

Python port of ping_modelli.sh (works on macOS, Linux and native Windows, standard library only).
Prints: provider|model|effort|outcome|seconds   (used by `regista inventory --ping`)
Runs from an empty temporary folder; the prompt only asks the model to answer "OK".
Exit code: 0 on a normal probe (the outcome is in the printed line), 2 for an unsupported provider.
"""
import os
import subprocess
import sys
import tempfile
import time

QUI = os.path.dirname(os.path.abspath(__file__))
if QUI not in sys.path:
    sys.path.insert(0, QUI)
import _i18n as I18N  # noqa: E402
import _piattaforma as PLAT  # noqa: E402

t = I18N.t

TIMEOUT_S = 180
PROMPT = "Reply with the single word OK."


def costruisci(provider, model, effort):
    """Command line for the provider, or None if the provider is not supported."""
    if provider == "agy":
        return ["agy", "--model", model, "--dangerously-skip-permissions", "-p", PROMPT]
    if provider == "codex":
        return ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-m", model,
                "-c", 'model_reasoning_effort="%s"' % effort, PROMPT]
    return None


def esegui(cmd, cwd, timeout=TIMEOUT_S):
    """Run cmd in cwd with stdout+stderr merged. Returns (returncode, output); 124 on timeout (like `timeout`)."""
    cmd, tmp = PLAT.prepara_comando(cmd)
    p = None
    try:
        p = PLAT.avvia_gruppo(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        try:
            out, _ = p.communicate(timeout=timeout)
            return p.returncode, out or ""
        except subprocess.TimeoutExpired:
            PLAT.termina_albero(p)
            try:
                out, _ = p.communicate(timeout=5)
            except (subprocess.TimeoutExpired, ValueError):
                out = ""
            return 124, out or ""
    except OSError as ex:
        return 127, str(ex)
    finally:
        if p is not None:
            PLAT.chiudi_gruppo(p)
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def esito(rc, out):
    """'ok' if one of the last 3 lines contains OK, otherwise 'ERR(rc): <last 2 lines, max 140 chars>'."""
    righe = (out or "").splitlines()
    if any("OK" in r for r in righe[-3:]):
        return "ok"
    coda = " ".join(righe[-2:])[:140]
    return "ERR(%d): %s" % (rc, coda)


def main(argv=None):
    PLAT.console_utf8()
    I18N.carica_lingua_config()
    argv = list(sys.argv[1:] if argv is None else argv)
    f = argv[0] if len(argv) > 0 else ""
    m = argv[1] if len(argv) > 1 else ""
    e = argv[2] if len(argv) > 2 else ""
    cmd = costruisci(f, m, e)
    if cmd is None:
        print("%s|%s|%s|ERR: %s|0s" % (f, m, e or "-", t("ping.unsupported_provider")))
        return 2
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="ping-") as work:
        rc, out = esegui(cmd, work)
    s = int(time.time() - t0)
    print("%s|%s|%s|%s|%ds" % (f, m, e or "-", esito(rc, out), s))
    return 0


if __name__ == "__main__":
    sys.exit(main())
