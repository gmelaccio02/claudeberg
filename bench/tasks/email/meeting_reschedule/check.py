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

    if not re.search(r"^\s*\**Subject:\**\s*\S+", text, re.M | re.I):
        fail("missing Subject: line")

    for tok in ("Morgan", "Q3 Architecture Review", "Wednesday", "14:00", "Thursday", "11:00", "Monday", "17:00"):
        if tok.lower() not in text.lower():
            fail(f"missing required detail {tok!r}")

    words = re.findall(r"\w+", text)
    if not (45 <= len(words) <= 140):
        fail(f"word count {len(words)} outside [45, 140]")

    print("OK")


if __name__ == "__main__":
    main()
