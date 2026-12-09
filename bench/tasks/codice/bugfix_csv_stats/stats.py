import csv


def summarize_csv(path, column):
    values = []
    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            values.append(float(row[column]))
    values.sort()
    n = len(values)
    median = values[n // 2]
    return {
        "count": n,
        "mean": round(sum(values) / n, 2),
        "median": round(median, 2),
        "min": round(values[0], 2),
        "max": round(values[-1], 2),
    }
