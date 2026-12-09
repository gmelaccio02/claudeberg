import json
import os
import re
import sys


def fail(msg):
    print("FAIL:", msg)
    sys.exit(1)


def extract_json(text):
    try:
        return json.loads(text)
    except ValueError:
        pass
    blocks = re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.S | re.I)
    for blk in blocks:
        try:
            return json.loads(blk)
        except ValueError:
            continue
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        return json.loads(m.group(0))
    raise ValueError("no JSON object found")


def main():
    if not os.path.isfile("answer.txt"):
        fail("missing answer.txt")
    with open("answer.txt", encoding="utf-8") as fh:
        raw = fh.read()
    try:
        data = extract_json(raw)
    except Exception as exc:
        fail(f"could not parse JSON from answer.txt: {exc}")

    if not isinstance(data, dict):
        fail("expected JSON object")

    checks = [
        ("rate_a", 0.06, 0.001),
        ("rate_b", 0.078, 0.001),
        ("absolute_lift", 0.018, 0.001),
        ("relative_lift_pct", 30.0, 0.2),
        ("z_score", 2.25, 0.05),
    ]
    for key, exp, tol in checks:
        if key not in data:
            fail(f"missing key {key!r}")
        try:
            val = float(data[key])
        except (TypeError, ValueError):
            fail(f"non-numeric {key}={data[key]!r}")
        if abs(val - exp) > tol:
            fail(f"{key}={val}, expected {exp} (+/- {tol})")

    if data.get("winner") != "B":
        fail(f"winner={data.get('winner')!r}, expected 'B'")

    print("OK")


if __name__ == "__main__":
    main()
