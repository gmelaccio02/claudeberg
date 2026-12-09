import importlib
import os
import sys
import tempfile


def fail(msg):
    print("FAIL:", msg)
    sys.exit(1)


def main():
    sys.path.insert(0, os.getcwd())
    try:
        mod = importlib.import_module("stats")
    except Exception as exc:
        fail(f"could not import stats.py: {exc}")

    if not hasattr(mod, "summarize_csv"):
        fail("summarize_csv function missing")

    # 1. Provided sample.csv: values = [10.50, 20.00, 30.25, 40.00]
    try:
        res = mod.summarize_csv("sample.csv", "price")
    except Exception as exc:
        fail(f"summarize_csv failed on sample.csv: {exc}")

    expected = {"count": 4, "mean": 25.19, "median": 25.12, "min": 10.5, "max": 40.0}
    if not isinstance(res, dict):
        fail(f"expected dict, got {type(res).__name__}")
    for key, exp_val in expected.items():
        if key not in res:
            fail(f"missing key {key}")
        if key == "count":
            if res[key] != exp_val:
                fail(f"count={res[key]}, expected {exp_val}")
        else:
            if abs(float(res[key]) - exp_val) > 0.02:
                fail(f"{key}={res[key]}, expected {exp_val}")

    # 2. Odd count, missing column, empty numeric column
    with tempfile.TemporaryDirectory() as tmp:
        odd_csv = os.path.join(tmp, "odd.csv")
        with open(odd_csv, "w", encoding="utf-8") as fh:
            fh.write("k, val \na, 5\nb, 1\nc, 9\n")
        res_odd = mod.summarize_csv(odd_csv, "val")
        if res_odd.get("count") != 3 or abs(res_odd.get("median", 0) - 5.0) > 0.01:
            fail(f"odd count test failed: {res_odd}")

        try:
            mod.summarize_csv(odd_csv, "nonexistent")
            fail("expected KeyError for missing column")
        except KeyError:
            pass

        empty_csv = os.path.join(tmp, "empty.csv")
        with open(empty_csv, "w", encoding="utf-8") as fh:
            fh.write("k,val\na,\nb,   \n")
        try:
            mod.summarize_csv(empty_csv, "val")
            fail("expected ValueError for empty numeric column")
        except ValueError:
            pass

    print("OK")


if __name__ == "__main__":
    main()
