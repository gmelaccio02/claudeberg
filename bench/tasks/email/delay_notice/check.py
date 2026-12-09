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

    for tok in ("ORD-8841", "May 14", "15%", "SORRY15", "support@example.com"):
        if tok not in text:
            fail(f"missing required detail {tok!r}")

    if not re.search(r"\b(dear|hello|hi)\b", text, re.I):
        fail("missing greeting")
    if not re.search(r"\b(regards|sincerely|best|thank you|thanks)\b", text, re.I):
        fail("missing polite sign-off")

    words = re.findall(r"\w+", text)
    if not (70 <= len(words) <= 200):
        fail(f"word count {len(words)} outside [70, 200]")

    print("OK")


if __name__ == "__main__":
    main()
