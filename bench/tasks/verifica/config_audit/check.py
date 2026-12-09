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
    for blk in re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.S | re.I):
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
        fail(f"invalid JSON: {exc}")

    if not isinstance(data, dict):
        fail("expected JSON object")
    if data.get("compliant") is not False:
        fail(f"compliant={data.get('compliant')!r}, expected False")

    violations = data.get("violations")
    if not isinstance(violations, list):
        fail("violations must be a list")

    found_fields = set()
    for item in violations:
        if not isinstance(item, dict):
            fail("each violation must be an object")
        field = str(item.get("field", "")).strip()
        reason = str(item.get("reason", "")).strip()
        if not field or not reason:
            fail(f"violation missing field or reason: {item!r}")
        found_fields.add(field)

    expected = {"debug", "tls_min_version", "timeout_seconds"}
    if found_fields != expected:
        fail(f"violation fields={sorted(found_fields)}, expected {sorted(expected)}")

    print("OK")


if __name__ == "__main__":
    main()
