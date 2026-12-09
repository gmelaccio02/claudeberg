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

    decisions = data.get("decisions")
    if not isinstance(decisions, list) or len(decisions) < 3:
        fail("expected at least 3 decisions")
    if not all(isinstance(d, str) and d.strip() for d in decisions):
        fail("each decision must be a non-empty string")

    items = data.get("action_items")
    if not isinstance(items, list) or len(items) < 3:
        fail("expected at least 3 action_items")

    owner_dates = {}
    for item in items:
        if not isinstance(item, dict):
            fail("each action item must be an object")
        for key in ("owner", "task", "due_date"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                fail(f"action item missing non-empty {key!r}")
        owner_dates[item["owner"].strip()] = item["due_date"].strip()

    expected = {"Alice": "2026-05-12", "Bruno": "2026-05-15", "Clara": "2026-05-20"}
    for owner, due in expected.items():
        if owner_dates.get(owner) != due:
            fail(f"owner {owner!r} due_date={owner_dates.get(owner)!r}, expected {due!r}")

    print("OK")


if __name__ == "__main__":
    main()
