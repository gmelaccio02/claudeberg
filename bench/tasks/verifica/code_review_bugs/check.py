import json
import os
import sys


def fail(msg):
    print("FAIL:", msg)
    sys.exit(1)


ORIGINAL_SIGNATURES = (
    "def add_stock(stock, sku, qty):",
    "stock[sku] = qty",
    "if qty > available + 1:",
    "return round(total_revenue / total_sold, 2)",
)


def main():
    if not os.path.isfile("inventory.py"):
        fail("inventory.py missing")
    with open("inventory.py", encoding="utf-8") as fh:
        src = fh.read()
    for sig in ORIGINAL_SIGNATURES:
        if sig not in src:
            fail("inventory.py appears to have been modified; audit must be read-only")

    if not os.path.isfile("audit.json"):
        fail("missing audit.json")
    try:
        with open("audit.json", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        fail(f"invalid audit.json: {exc}")

    if not isinstance(data, dict) or data.get("file") != "inventory.py":
        fail("audit.json must be an object with file='inventory.py'")

    defects = data.get("defects")
    if not isinstance(defects, list) or len(defects) < 3:
        fail("expected at least 3 defects")

    found_funcs = set()
    valid_sev = {"high", "medium", "low"}
    for item in defects:
        if not isinstance(item, dict):
            fail("each defect must be an object")
        fn = str(item.get("function", "")).strip()
        sev = str(item.get("severity", "")).strip().lower()
        desc = str(item.get("description", "")).strip()
        if sev not in valid_sev:
            fail(f"invalid severity {sev!r}")
        if not fn or len(desc) < 10:
            fail(f"incomplete defect entry: {item!r}")
        found_funcs.add(fn)

    expected_funcs = {"add_stock", "remove_stock", "average_price"}
    missing = expected_funcs - found_funcs
    if missing:
        fail(f"missing defects for functions: {sorted(missing)}")

    print("OK")


if __name__ == "__main__":
    main()
