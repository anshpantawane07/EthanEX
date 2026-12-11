#!/usr/bin/env python3
"""
Build backend/data/vehicles.json from backend/data/vehicle_models.csv.

    python scripts/build_vehicles.py

To add a vehicle: add ONE row to vehicle_models.csv (brand, model, category Bike|Scooter|Car, start year,
end year or blank if still on sale, typical real-world km/L) and run this script. Each model is expanded into
one entry per emission era it existed in:

    Era A  up to 2019         BS4 or older            -> INCOMPATIBLE for E20 (conservative), max E10
    Era B  2020 - 2022        BS6 Phase 1             -> CAUTION for E20, max E10
    Era C  2023 (April) on    BS6 Phase 2             -> SAFE for E20, max E20

IMPORTANT: this is a RULE-BASED classification by model year, not a per-model manufacturer certificate.
Vehicles sold before 1 April 2023 were generally built to E10 standards. Launch/discontinue years and mileage
are approximate. Always check the owner's manual or the manufacturer for the exact variant.
Electric and diesel-only vehicles are not included (E20 concerns petrol engines).
"""
import csv, json, re
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "backend" / "data"
RULE_NOTE = "Classified by model year and emission norm (rule-based), not a manufacturer certificate. Check your owner's manual for your exact variant."

ERAS = [  # tag, first year, last year, norm, status, max E
    ("bs4", 0, 2019, "BS4 or older", "INCOMPATIBLE", 10),
    ("bs6p1", 2020, 2022, "BS6 Phase 1", "CAUTION", 10),
    ("bs6p2", 2023, 9999, "BS6 Phase 2", "SAFE", 20),
]
PARTS = {
    "bs4": ["Rubber fuel hoses and lines", "Fuel pump, float valve and gaskets", "Carburetor or injector seals and O-rings"],
    "bs6p1": ["Fuel system seals and gaskets", "Fuel pump components (long-term)"],
    "bs6p2": [],
}
FUEL_SYSTEM = {"Bike": ("Carburetor or early fuel injection", "Fuel injection"),
               "Scooter": ("Carburetor or early fuel injection", "Fuel injection"),
               "Car": ("Fuel injection", "Fuel injection")}


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def note(tag, norm, years):
    if tag == "bs4":
        return (f"{norm} era ({years}). Built to E10 standards at most. Higher ethanol can swell or harden rubber parts and "
                f"corrode metal parts over time. {RULE_NOTE}")
    if tag == "bs6p1":
        return (f"BS6 Phase 1 era ({years}). E10 compliant. Many manufacturers say these models tolerate E20, but it is a grey area; "
                f"expect a small mileage drop. {RULE_NOTE}")
    return (f"BS6 Phase 2 era ({years}, April 2023 onwards). Built to run on E20. Expect a small drop in km/L. {RULE_NOTE}")


def build():
    out = []
    with open(DATA / "vehicle_models.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            start = int(row["start"]); end = int(row["end"]) if row["end"] else None
            cat = row["category"]; vtype = "Four-Wheeler" if cat == "Car" else "Two-Wheeler"
            for tag, lo, hi, norm, status, max_e in ERAS:
                a = max(start, lo)
                b = min(end if end is not None else 9999, hi)
                if a > b:
                    continue
                last = "present" if (end is None and hi == 9999) else str(b)
                years = f"{a}–{last}" if str(a) != last else str(a)
                fs = FUEL_SYSTEM[cat][0 if tag == "bs4" else 1]
                out.append({
                    "id": f"{slug(row['brand'] + ' ' + row['model'])}-{tag}",
                    "name": f"{row['brand']} {row['model']}",
                    "brand": row["brand"], "model": row["model"], "category": cat, "type": vtype,
                    "year": a, "years": years,
                    "emission_norm": norm, "fuel_system": fs,
                    "compliance_status": status, "max_ethanol_pct": max_e,
                    "vulnerable_parts": PARTS[tag],
                    "base_mileage_kmpl": float(row["mileage"]) if "." in row["mileage"] else int(row["mileage"]),
                    "notes": note(tag, norm, years),
                })
    out.sort(key=lambda v: (v["type"] != "Two-Wheeler", v["brand"], v["model"], v["year"]))
    return out


if __name__ == "__main__":
    vehicles = build()
    ids = [v["id"] for v in vehicles]
    assert len(ids) == len(set(ids)), "duplicate ids - check the CSV for repeated rows"
    (DATA / "vehicles.json").write_text(json.dumps(vehicles, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    bikes = sum(v["type"] == "Two-Wheeler" for v in vehicles)
    print(f"Wrote {len(vehicles)} vehicle entries ({bikes} two-wheeler, {len(vehicles)-bikes} car) "
          f"from {sum(1 for _ in open(DATA/'vehicle_models.csv', encoding='utf-8'))-1} models.")
