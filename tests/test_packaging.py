"""Packaging, entry points, wrappers, and .gitattributes tests."""
from __future__ import annotations

import importlib
import os
import subprocess
import venv
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
COMMANDS = ("regista", "worker", "operaio-agy", "qwen-locale", "regista-promemoria")


def test_pyproject_toml_valid():
    tomllib = pytest.importorskip("tomllib")
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["name"] == "claudeberg"
    scripts = data["project"]["scripts"]
    for cmd in COMMANDS:
        assert cmd in scripts
        assert scripts[cmd].startswith("scripts._cli:")


@pytest.mark.parametrize("cmd", COMMANDS)
def test_cli_entry_point_help(cmd):
    tomllib = pytest.importorskip("tomllib")
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    target = data["project"]["scripts"][cmd]
    mod_name, func_name = target.split(":", 1)
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, func_name)
    try:
        rc = fn(["--help"])
        assert rc == 0
    except SystemExit as exc:
        assert exc.code in (0, None)


def test_bin_wrappers_present():
    bin_dir = REPO_ROOT / "bin"
    for cmd in COMMANDS:
        assert (bin_dir / cmd).is_file(), f"Missing POSIX wrapper: bin/{cmd}"
        assert (bin_dir / f"{cmd}.cmd").is_file(), f"Missing Windows wrapper: bin/{cmd}.cmd"


def test_gitattributes_rules():
    content = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sh text eol=lf" in content
    assert "bin/* text eol=lf" in content
    assert "*.ps1 text eol=crlf" in content
    assert "*.cmd text eol=crlf" in content
    assert "*.py text eol=lf" in content


def test_editable_install_in_temp_venv(tmp_path):
    venv_dir = tmp_path / "venv"
    venv.create(venv_dir, with_pip=True)
    bin_sub = "Scripts" if os.name == "nt" else "bin"
    py_exe = venv_dir / bin_sub / ("python.exe" if os.name == "nt" else "python")
    regista_exe = venv_dir / bin_sub / ("regista.exe" if os.name == "nt" else "regista")

    def _pip_install(*extra):
        return subprocess.run(
            [str(py_exe), "-m", "pip", "install", "--disable-pip-version-check", "--no-deps", *extra, "-e", str(REPO_ROOT)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )

    # Normal install first: pip fetches a modern setuptools (>=64, PEP 660) in an isolated build env.
    install = _pip_install()
    if install.returncode != 0:
        # Offline fallback: use the setuptools bundled with the venv, if recent enough.
        install = _pip_install("--no-build-isolation")
        too_old = (
            "No module named setuptools" in install.stderr
            or "setuptools.build_meta" in install.stderr
            or "invalid command 'bdist_wheel'" in install.stderr
            or "editable" in install.stderr and "not supported" in install.stderr
        )
        if install.returncode != 0 and too_old:
            pytest.skip("no network and the venv's bundled setuptools is too old for editable installs")
    assert install.returncode == 0, install.stderr

    res = subprocess.run(
        [str(regista_exe), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert res.returncode == 0, res.stderr
