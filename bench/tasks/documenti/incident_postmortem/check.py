import os
import re
import sys


def fail(msg):
    print("FAIL:", msg)
    sys.exit(1)


def strip_summary(text):
    m = re.search(r"^\s*\**RIASSUNTO:?\**:?\s*$", text, re.M | re.I)
    return text[: m.start()].strip() if m else text.strip()


def main():
    if not os.path.isfile("answer.txt"):
        fail("missing answer.txt")
    with open("answer.txt", encoding="utf-8") as fh:
        raw = fh.read()
    text = strip_summary(raw)

    headings = [
        "## Incident Overview",
        "## Timeline",
        "## Root Cause",
        "## Action Items",
    ]
    for heading in headings:
        if not re.search(r"^" + re.escape(heading) + r"\s*$", text, re.M):
            fail(f"missing heading {heading!r}")

    if "2026-02-10" not in text:
        fail("missing date 2026-02-10")
    if "35" not in text:
        fail("missing duration 35 minutes")
    if "1,420" not in text and "1420" not in text:
        fail("missing impact count 1,420")
    if "tls" not in text.lower() or "cert" not in text.lower():
        fail("missing TLS certificate root cause")

    action_idx = text.find("## Action Items")
    action_body = text[action_idx:]
    items = re.findall(r"^\s*(?:[-*]|\d+[.)])\s+\S+", action_body, re.M)
    if len(items) < 3:
        fail(f"expected at least 3 action items, found {len(items)}")

    words = re.findall(r"\w+", text)
    if not (100 <= len(words) <= 450):
        fail(f"word count {len(words)} outside [100, 450]")

    print("OK")


if __name__ == "__main__":
    main()
