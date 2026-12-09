import json
import os
import sys


def fail(msg):
    print("FAIL:", msg)
    sys.exit(1)


def main():
    path = "metrics.json"
    if not os.path.isfile(path):
        fail(f"missing {path}")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        fail(f"invalid JSON: {exc}")

    if not isinstance(data, dict):
        fail("expected JSON object")

    if data.get("completed_orders") != 8:
        fail(f"completed_orders={data.get('completed_orders')}, expected 8")
    if abs(float(data.get("total_revenue", -1)) - 1086.0) > 0.01:
        fail(f"total_revenue={data.get('total_revenue')}, expected 1086.0")
    if data.get("top_region") != "South":
        fail(f"top_region={data.get('top_region')!r}, expected 'South'")
    if abs(float(data.get("average_order_value", -1)) - 135.75) > 0.01:
        fail(f"average_order_value={data.get('average_order_value')}, expected 135.75")

    by_reg = data.get("revenue_by_region")
    if not isinstance(by_reg, dict):
        fail("revenue_by_region must be an object")
    expected_reg = {"North": 325.0, "South": 420.0, "West": 341.0}
    for reg, exp in expected_reg.items():
        if reg not in by_reg:
            fail(f"missing region {reg!r}")
        if abs(float(by_reg[reg]) - exp) > 0.01:
            fail(f"region {reg}={by_reg[reg]}, expected {exp}")

    print("OK")


if __name__ == "__main__":
    main()
