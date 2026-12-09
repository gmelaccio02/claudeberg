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
        text = strip_summary(fh.read())

    for heading in ("## Key Facts", "## Financial Summary", "## Risks & Timeline"):
        if not re.search(r"^" + re.escape(heading) + r"\s*$", text, re.M):
            fail(f"missing heading {heading!r}")

    bullets = re.findall(r"^\s*[-*]\s+\S+", text, re.M)
    if len(bullets) < 4:
        fail(f"expected at least 4 bullets, found {len(bullets)}")

    required_tokens = ["48", "18.4", "34%", "October 2026", "8"]
    for tok in required_tokens:
        if tok.lower() not in text.lower():
            fail(f"missing required figure {tok!r}")

    words = re.findall(r"\w+", text)
    if not (80 <= len(words) <= 220):
        fail(f"word count {len(words)} outside [80, 220]")

    print("OK")


if __name__ == "__main__":
    main()
