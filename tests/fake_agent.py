#!/usr/bin/env python3
"""Deterministic fake worker CLI for offline testing (no external CLIs or network)."""
import argparse
import json
import os
import re
import sys
import time


def main():
    parser = argparse.ArgumentParser(prog="fake_agent")
    parser.add_argument("--model", default="fake-model")
    parser.add_argument("--effort", default="")
    parser.add_argument("--mode", default=None)
    parser.add_argument("prompt", nargs="?", default="")
    args = parser.parse_args()

    prompt = args.prompt
    if prompt == "-" or os.environ.get("FAKE_AGENT_STDIN") == "1":
        prompt = sys.stdin.read()
    # On Windows long prompts are passed as a pointer to a temp file: log the real text
    m_file = re.match(
        r"(?:Leggi ed esegui integralmente le istruzioni contenute nel file|"
        r"Read and execute in full the instructions contained in the file): (.+)$",
        prompt.strip(),
    )
    if m_file and os.path.isfile(m_file.group(1)):
        with open(m_file.group(1), encoding="utf-8") as fh:
            prompt = fh.read()

    mode = args.mode or os.environ.get("FAKE_AGENT_MODE", "ok")
    log_file = os.environ.get("FAKE_AGENT_LOG")
    if log_file:
        entry = {
            "model": args.model,
            "effort": args.effort,
            "mode": mode,
            "cwd": os.getcwd(),
            "prompt": prompt,
        }
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    usage = os.environ.get("FAKE_AGENT_USAGE")
    if usage and "," in usage:
        inp, out = usage.split(",", 1)
        sys.stderr.write("[uso] input=%s output=%s\n" % (inp.strip(), out.strip()))
        sys.stderr.flush()

    if mode == "slow":
        delay = float(os.environ.get("FAKE_AGENT_SLEEP", "2"))
        time.sleep(delay)
        exit_code = int(os.environ.get("FAKE_AGENT_SLOW_EXIT", "0"))
        if exit_code != 0:
            sys.stderr.write("slow agent exited with error\n")
            return exit_code
        print("Output dopo attesa.\n\nRIASSUNTO:\n- completato lentamente")
        return 0

    if mode == "quota":
        partial = os.environ.get("FAKE_AGENT_PARTIAL", "")
        if partial:
            print(partial, flush=True)
        sys.stderr.write("RESOURCE_EXHAUSTED: quota exceeded, resets in 2h\n")
        sys.stderr.flush()
        return 1

    if mode == "error":
        sys.stderr.write("simulated technical failure\n")
        sys.stderr.flush()
        return 1

    if mode == "fail_verify":
        target = os.environ.get("FAKE_AGENT_WRITE_FILE")
        fail_content = os.environ.get("FAKE_AGENT_FAIL_CONTENT")
        if target and fail_content is not None:
            with open(target, "w", encoding="utf-8") as fh:
                fh.write(fail_content)
        print("Tentativo parziale da verificare.\n\nRIASSUNTO:\n- risultato incompleto")
        return 0

    # Default mode: "ok"
    target = os.environ.get("FAKE_AGENT_WRITE_FILE")
    if target:
        content = os.environ.get("FAKE_AGENT_WRITE_CONTENT", "ok\n")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(content)
    print("Compito eseguito da %s (%s).\n\nRIASSUNTO:\n- completato con successo" % (args.model, args.effort or "default"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
