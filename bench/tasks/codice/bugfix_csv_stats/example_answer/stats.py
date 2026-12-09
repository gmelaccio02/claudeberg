import csv


def summarize_csv(path, column):
    values = []
    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise KeyError(column)
        fieldnames = [name.strip() for name in reader.fieldnames]
        if column not in fieldnames:
            raise KeyError(column)
        for raw_row in reader:
            if not raw_row:
                continue
            cleaned = {
                k.strip(): (v.strip() if isinstance(v, str) else "")
                for k, v in raw_row.items()
                if k is not None
            }
            if not any(cleaned.values()):
                continue
            cell = cleaned.get(column, "")
            if not cell:
                continue
            values.append(float(cell))
    if not values:
        raise ValueError(f"No numeric values in column {column!r}")
    values.sort()
    n = len(values)
    if n % 2 == 1:
        median = values[n // 2]
    else:
        median = (values[n // 2 - 1] + values[n // 2]) / 2.0
    return {
        "count": n,
        "mean": round(sum(values) / n, 2),
        "median": round(median, 2),
        "min": round(values[0], 2),
        "max": round(values[-1], 2),
    }
