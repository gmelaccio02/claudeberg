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

    for n in (1, 2, 3, 4):
        if not re.search(rf"\bSCENE\s+{n}\b", text, re.I):
            fail(f"missing SCENE {n}")

    visuals = re.findall(r"^\s*(?:[-*]\s*)?\**VISUAL:\**\s*(.+)$", text, re.M | re.I)
    vos = re.findall(r"^\s*(?:[-*]\s*)?\**VO:\**\s*(.+)$", text, re.M | re.I)
    if len(visuals) < 4:
        fail(f"expected at least 4 VISUAL: lines, found {len(visuals)}")
    if len(vos) < 4:
        fail(f"expected at least 4 VO: lines, found {len(vos)}")

    if "sundesk mini" not in text.lower():
        fail("missing product name 'SunDesk Mini'")
    if "solar" not in text.lower():
        fail("missing keyword 'solar'")

    if not re.search(r"\b(pre-order|preorder|learn more|visit)\b", text, re.I):
        fail("missing call-to-action (Pre-order / Learn more / Visit)")

    vo_words = re.findall(r"\w+", " ".join(vos))
    if not (45 <= len(vo_words) <= 85):
        fail(f"VO word count {len(vo_words)} outside [45, 85]")

    print("OK")


if __name__ == "__main__":
    main()
