import importlib
import os
import subprocess
import sys


def fail(msg):
    print("FAIL:", msg)
    sys.exit(1)


def main():
    sys.path.insert(0, os.getcwd())
    try:
        mod = importlib.import_module("slugify")
    except Exception as exc:
        fail(f"could not import slugify.py: {exc}")

    if not hasattr(mod, "slugify"):
        fail("slugify function missing")

    cases = [
        ("Hello, World! 2026", None, "hello-world-2026"),
        ("Café & Crème Brûlée", None, "cafe-creme-brulee"),
        ("  ---multiple   spaces___and--dashes---  ", None, "multiple-spaces-and-dashes"),
        ("Hello, World! 2026", 12, "hello-world"),
        ("", None, ""),
    ]
    for text, max_len, expected in cases:
        got = mod.slugify(text, max_length=max_len)
        if got != expected:
            fail(f"slugify({text!r}, max_length={max_len!r}) = {got!r}, expected {expected!r}")

    proc = subprocess.run(
        [sys.executable, "slugify.py", "--max-length", "12", "Hello, World! 2026"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        fail(f"CLI exited with {proc.returncode}: {proc.stderr}")
    if proc.stdout.strip() != "hello-world":
        fail(f"CLI stdout={proc.stdout.strip()!r}, expected 'hello-world'")

    proc2 = subprocess.run(
        [sys.executable, "slugify.py", "--stdin"],
        input="Café déjà vu!\n",
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc2.returncode != 0:
        fail(f"CLI --stdin exited with {proc2.returncode}: {proc2.stderr}")
    if proc2.stdout.strip() != "cafe-deja-vu":
        fail(f"CLI --stdin stdout={proc2.stdout.strip()!r}, expected 'cafe-deja-vu'")

    print("OK")


if __name__ == "__main__":
    main()
