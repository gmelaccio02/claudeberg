"""R4: con un'installazione a symlink regista e qwen-locale risolvono lo stesso config."""
import json
import os
import subprocess
import sys

import pytest

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")

_SONDA = r"""
import json, runpy, sys
ql = runpy.run_path(sys.argv[1], run_name="sonda_qwen")
print(json.dumps({"qwen": ql["R"].CONFIG, "regista_file": ql["R"].__file__}))
"""
_SONDA_R = r"""
import json, runpy, sys
r = runpy.run_path(sys.argv[1], run_name="sonda_regista")
print(json.dumps({"regista": r["CONFIG"]}))
"""


def _esegui(codice, script, env):
    r = subprocess.run([sys.executable, "-c", codice, script], capture_output=True, text=True,
                       env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="symlink richiesti")
def test_symlinked_install_resolves_same_config(tmp_path):
    inst = tmp_path / "skill-finta"
    inst.mkdir()
    os.symlink(SCRIPTS, inst / "scripts")
    env = {k: v for k, v in os.environ.items() if k != "REGISTA_CONFIG"}
    env["HOME"] = str(tmp_path / "home")
    atteso = os.path.join(str(inst), "config.json")
    q = _esegui(_SONDA, str(inst / "scripts" / "qwen_locale.py"), env)
    r = _esegui(_SONDA_R, str(inst / "scripts" / "regista.py"), env)
    assert q["qwen"] == r["regista"] == atteso
    assert q["regista_file"].startswith(str(inst))

    env["REGISTA_CONFIG"] = str(tmp_path / "altro.json")
    q = _esegui(_SONDA, str(inst / "scripts" / "qwen_locale.py"), env)
    r = _esegui(_SONDA_R, str(inst / "scripts" / "regista.py"), env)
    assert q["qwen"] == r["regista"] == str(tmp_path / "altro.json")
