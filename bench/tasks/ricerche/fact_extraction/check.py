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
    if data.get("heaviest") != "Borealis-2":
        fail(f"heaviest={data.get('heaviest')!r}, expected 'Borealis-2'")
    if data.get("earliest_year") != 2019:
        fail(f"earliest_year={data.get('earliest_year')!r}, expected 2019")

    sats = data.get("satellites")
    if not isinstance(sats, list) or len(sats) != 3:
        fail("expected 3 satellites")

    by_name = {}
    for sat in sats:
        if not isinstance(sat, dict) or "name" not in sat:
            fail("each satellite must be an object with 'name'")
        by_name[str(sat["name"]).strip()] = sat

    expected = {
        "Aurora-1": (2019, 620, 410, "radiometer"),
        "Borealis-2": (2022, 780, 685, "radar"),
        "Celeste-3": (2024, 540, 320, "imager"),
    }
    for name, (year, orbit, mass, instr_kw) in expected.items():
        if name not in by_name:
            fail(f"missing satellite {name!r}")
        sat = by_name[name]
        if sat.get("launch_year") != year:
            fail(f"{name} launch_year={sat.get('launch_year')}, expected {year}")
        if sat.get("orbit_km") != orbit:
            fail(f"{name} orbit_km={sat.get('orbit_km')}, expected {orbit}")
        if sat.get("mass_kg") != mass:
            fail(f"{name} mass_kg={sat.get('mass_kg')}, expected {mass}")
        instr = str(sat.get("instrument", "")).lower()
        if instr_kw not in instr:
            fail(f"{name} instrument={sat.get('instrument')!r} missing {instr_kw!r}")

    print("OK")


if __name__ == "__main__":
    main()
