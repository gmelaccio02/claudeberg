#!/usr/bin/env python3
"""UserPromptSubmit hook for Claude Code (cross-platform, stdlib only).

Reads Claude Code hook JSON from stdin. Exits silently with status 0 for empty
prompts or slash commands (starting with '/'); otherwise prints the
hookSpecificOutput JSON reminding the director of the Steven Claudeberg method.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def build_hook_output(repo_root: Path | None = None) -> dict:
    root = (repo_root or REPO_ROOT).resolve()
    method_path = (root / "references" / "method.md").as_posix()
    context = (
        "Steven Claudeberg: a simple request = only questions and information "
        "(any change, even one line, goes through the method). "
        f"Otherwise apply the claudeberg skill (method in {method_path}): "
        "regista status, ask every question that matters, plan on file (regista plan), "
        'delegate with worker "task" --category C --rubric A,D,R --cwd DIR [--verify "cmd"] '
        "(preview the choice with regista route), local model for simple work. "
        "When resuming work: regista plan."
    )
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context,
        }
    }


def main(argv: list[str] | None = None) -> int:
    del argv  # No CLI arguments required; kept for standard main(argv) -> int signature.
    _configure_stdio()
    raw = ""
    try:
        if not sys.stdin.isatty():
            raw = sys.stdin.read()
    except Exception:
        return 0

    if not raw or not raw.strip():
        return 0

    try:
        payload = json.loads(raw)
    except ValueError:
        return 0

    prompt = payload.get("prompt", "") if isinstance(payload, dict) else ""
    if not isinstance(prompt, str):
        return 0

    stripped = prompt.strip()
    if not stripped or stripped.startswith("/"):
        return 0

    sys.stdout.write(json.dumps(build_hook_output(), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
