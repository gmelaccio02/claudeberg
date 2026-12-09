"""Unified Python CLI entry points for Steven Claudeberg."""
from __future__ import annotations

import sys
from pathlib import Path


def _ensure_repo_on_path() -> Path:
    root = Path(__file__).resolve().parent.parent
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    return root


def _delegate_worker(argv: list[str] | None, subcmd: str, usage_line: str) -> int:
    _ensure_repo_on_path()
    from scripts import regista

    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        sys.stderr.write(f"{usage_line}\n")
        return 2
    if args[0] in ("-h", "--help"):
        return int(regista.main([subcmd, "--help"]) or 0)
    task = args[0]
    rest = args[1:]
    if rest and rest[0] == "-":
        return int(regista.main([subcmd, task, "--stdin", *rest[1:]]) or 0)
    return int(regista.main([subcmd, task, *rest]) or 0)


def main_regista(argv: list[str] | None = None) -> int:
    _ensure_repo_on_path()
    from scripts import regista

    return int(regista.main(argv) or 0)


def main_worker(argv: list[str] | None = None) -> int:
    return _delegate_worker(
        argv,
        "run",
        'Usage: worker "task" [-] --category C --rubric A,D,R --cwd DIR [options]',
    )


def main_operaio(argv: list[str] | None = None) -> int:
    return _delegate_worker(
        argv,
        "esegui",
        'Uso / Usage: operaio-agy "compito" [-] --categoria/--category C --rubrica/--rubric A,D,R --cwd DIR [opzioni]',
    )


def main_qwen_locale(argv: list[str] | None = None) -> int:
    _ensure_repo_on_path()
    from scripts import qwen_locale

    return int(qwen_locale.main(argv) or 0)


def main_promemoria(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help") for a in args):
        sys.stdout.write("Usage: regista-promemoria (reads Claude Code UserPromptSubmit JSON from stdin)\n")
        return 0
    _ensure_repo_on_path()
    from scripts import hook_promemoria

    return int(hook_promemoria.main(args) or 0)
