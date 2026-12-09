import os
import re
import sys


def fail(msg):
    print("FAIL:", msg)
    sys.exit(1)


def main():
    path = "CHANGELOG_2_4.md"
    if not os.path.isfile(path):
        fail(f"missing {path}")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()

    if not re.search(r"^#\s+LedgerLite\s+v2\.4\.0\s*$", text, re.M):
        fail("missing title '# LedgerLite v2.4.0'")

    required_headings = [
        "## Summary",
        "## Breaking Changes",
        "## New Features",
        "## Bug Fixes",
        "## Migration Guide",
    ]
    for heading in required_headings:
        if not re.search(r"^" + re.escape(heading) + r"\s*$", text, re.M):
            fail(f"missing heading {heading!r}")

    for token in ("2026-03-15", "parse_date", "export_csv", "import_batch", "3.10"):
        if token not in text:
            fail(f"missing required detail {token!r}")

    bullets = re.findall(r"^\s*[-*]\s+\S+", text, re.M)
    if len(bullets) < 4:
        fail(f"expected at least 4 bullet points, found {len(bullets)}")

    words = re.findall(r"\w+", text)
    if not (120 <= len(words) <= 500):
        fail(f"word count {len(words)} outside [120, 500]")

    print("OK")


if __name__ == "__main__":
    main()
