"""
EthanEx business logic (pure Python, no FastAPI imports).

Keeping the maths and the data rules here, away from the web layer, means they can be
tested without starting a server, and explained one function at a time in the viva.
"""

import math
from datetime import datetime, timedelta, timezone
from typing import Optional

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
ENERGY_LOSS_FACTOR = 0.33          # mileage lost per unit of ethanol share (project formula)
BLEND_ETHANOL_PCT = {"E0": 0, "E10": 10, "E20": 20, "XP95": 20}   # XP95: IOCL reportedly confirmed via RTI that it also has 20% ethanol
BLEND_ORDER = ["E0", "E10", "E20", "XP95"]
HIGHLIGHT_ORDER = ("E0", "XP95", "E20", "E10")   # which blend colours a pump on the map: the rarest/most useful first
BLEND_INFO = [
    {"id": "E0", "ethanol_pct": 0, "name": "Ethanol-free (100-octane)",
     "description": "Ethanol-free premium grades: IOCL XP100, HPCL Power100, BPCL Speed100. Reported at select pumps in select cities (Pune included for XP100). Costs more."},
    {"id": "E10", "ethanol_pct": 10, "name": "E10 (legacy)",
     "description": "10% ethanol, 90% petrol. The earlier standard blend; the Petroleum Ministry (July 2026) says E20 is now the standard petrol."},
    {"id": "E20", "ethanol_pct": 20, "name": "E20",
     "description": "20% ethanol, 80% petrol. Now the standard petrol at Indian pumps; designed into vehicles made from April 2023."},
    {"id": "XP95", "ethanol_pct": 10, "name": "XP95 / Speed",
     "description": "Premium 95-octane petrol (IOCL's brand). IOCL has reportedly confirmed in an RTI reply that XP95 also contains 20% ethanol, so it is not an ethanol-free option."},
]
REPORT_WINDOW_DAYS = 7             # a crowd report counts for this long
PRICE_MIN, PRICE_MAX = 50.0, 250.0  # sanity limits for a reported Rs/L price


# ---------------------------------------------------------------------------
# Maths used by the three calculators
# ---------------------------------------------------------------------------
def mileage_and_cost(pump_price: float, base_mileage: float, ethanol_pct: float):
    """energy loss = (E/100)*0.33 ; actual mileage = base*(1-loss) ; cost/km = price/actual."""
    energy_loss = (ethanol_pct / 100.0) * ENERGY_LOSS_FACTOR
    actual = base_mileage * (1 - energy_loss)
    return energy_loss, actual, pump_price / actual


def true_cost(pump_price: float, base_mileage: float, ethanol_pct: float) -> dict:
    loss, actual, cpk = mileage_and_cost(pump_price, base_mileage, ethanol_pct)
    _, m0, c0 = mileage_and_cost(pump_price, base_mileage, 0)
    _, m10, c10 = mileage_and_cost(pump_price, base_mileage, 10)
    d0, d10 = (cpk - c0) * 100, (cpk - c10) * 100
    return {
        "ethanol_pct": ethanol_pct,
        "energy_loss_pct": round(loss * 100, 2),
        "actual_mileage": round(actual, 2),
        "cost_per_km": round(cpk, 3),
        "baseline_e0": {"mileage": round(m0, 2), "cost_per_km": round(c0, 3)},
        "baseline_e10": {"mileage": round(m10, 2), "cost_per_km": round(c10, 3)},
        "extra_cost_per_100km_vs_e0": round(d0, 2),
        "extra_cost_per_100km_vs_e10": round(d10, 2),
        "summary": (f"You pay about Rs {abs(d0):.2f} {'more' if d0 >= 0 else 'less'} per 100 km "
                    "than on E0 petrol at the same pump price."),
    }


def dilution(v_current: float, e_current: float, v_added: float, e_added: float) -> dict:
    """(V1*E1 + V2*E2) / (V1 + V2). Raises ValueError when the tank would hold 0 litres."""
    total = v_current + v_added
    if total <= 0:
        raise ValueError("Total fuel volume must be greater than 0")
    return {"total_volume": round(total, 2),
            "resulting_ethanol_pct": round((v_current * e_current + v_added * e_added) / total, 2)}


# ---------------------------------------------------------------------------
# Vehicle compatibility + search
# ---------------------------------------------------------------------------
ALTERNATIVE_NOTE = ("Ethanol-free options: the 100-octane grades (IOCL XP100, HPCL Power100, BPCL Speed100) are reported at select "
                    "pumps in select cities, including Pune, and cost more. E10 is no longer offered. Confirm at the pump.")
OFFICIAL_NOTE = ("Petroleum Ministry FAQ (10 July 2026): E20 is now the standard petrol, older E10 vehicles do not need "
                 "retrofitting, some rubber parts and gaskets may need earlier replacement, and mileage may drop about 3-5%. "
                 "This app stays conservative so you can check your owner's manual or service centre.")


def compatibility(vehicle: dict, target: float) -> dict:
    max_e, base = vehicle["max_ethanol_pct"], vehicle["compliance_status"]
    label = f"{vehicle['name']} ({vehicle['years']})" if vehicle.get("years") else vehicle["name"]
    if target <= max_e:
        status, parts = "SAFE", []
        advice = f"{label} is classified for up to E{max_e:g}, so E{target:g} is within its limit."
    else:
        status = "INCOMPATIBLE" if base == "INCOMPATIBLE" else "CAUTION"
        parts = vehicle["vulnerable_parts"]
        if status == "INCOMPATIBLE":
            advice = (f"Be careful with E{target:g}. This vehicle is classified only for up to E{max_e:g}. "
                      "Over time ethanol can wear rubber and metal fuel-system parts, so have them checked at service.")
        else:
            advice = (f"E{target:g} is above the E{max_e:g} limit for this model year. It may run, but expect lower "
                      "mileage and possible long-term seal wear. Check the owner's manual or service centre.")
    return {"vehicle_id": vehicle["id"], "vehicle_name": vehicle["name"], "target_blend": target,
            "max_ethanol_pct": max_e, "status": status, "at_risk_parts": parts,
            "advice": advice, "notes": vehicle["notes"],
            "official_note": None if status == "SAFE" else OFFICIAL_NOTE,
            "alternative_note": None if status == "SAFE" else ALTERNATIVE_NOTE}


_TYPE_ALIASES = {"bike": "Two-Wheeler", "scooter": "Two-Wheeler", "two-wheeler": "Two-Wheeler",
                 "2w": "Two-Wheeler", "car": "Four-Wheeler", "four-wheeler": "Four-Wheeler", "4w": "Four-Wheeler"}


def normalise_type(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return _TYPE_ALIASES.get(value.strip().lower(), value)


def year_range(v: dict):
    """'2011-2019' -> (2011, 2019); '2023-present' -> (2023, 9999); single year -> (y, y)."""
    parts = str(v.get("years", v["year"])).replace("\u2013", "-").split("-")
    start = int(parts[0]); end = 9999 if parts[-1] == "present" else int(parts[-1])
    return start, end


def filter_vehicles(vehicles, vtype=None, q=None, brand=None, max_ethanol=None):
    vtype = normalise_type(vtype)
    out = []
    for v in vehicles:
        if vtype and v["type"] != vtype:
            continue
        if brand and v.get("brand", "").lower() != brand.lower():
            continue
        if max_ethanol is not None and v["max_ethanol_pct"] < max_ethanol:
            continue
        if q:
            lo, hi = year_range(v)
            hay = f"{v['name']} {v.get('brand', '')} {v['year']} {v.get('years', '')} {v.get('category', '')} {v.get('emission_norm', '')}".lower()
            words = q.lower().split()
            # a 4-digit word is a YEAR: match any model-year range that contains it (2021 matches 2020-2022)
            if not all((lo <= int(w) <= hi) if (w.isdigit() and len(w) == 4) else (w in hay) for w in words):
                continue
        out.append(v)
    return out


# ---------------------------------------------------------------------------
# Stations: distance + crowd reports
# ---------------------------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance between two points, in kilometres."""
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _parse_time(text: str) -> datetime:
    """Accepts '2026-10-26 18:30' (naive, treated as UTC) or ISO strings with an offset."""
    try:
        dt = datetime.fromisoformat(str(text).replace(" ", "T"))
    except ValueError:                      # e.g. "Not verified yet" for pumps nobody has checked
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def apply_reports(station: dict, reports: list, now: Optional[datetime] = None) -> dict:
    """
    Merge a station's listed data with recent crowd reports (newest report per blend wins).
    `reports` are dicts: {blend, available(bool), price_per_litre|None, created_at(ISO)}.
    Returns a NEW dict; the original sample data is never modified.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=REPORT_WINDOW_DAYS)
    st = dict(station)
    st["available_blends"] = list(station["available_blends"])
    st["price_source"] = station.get("price_source", "listed")
    recent = sorted((r for r in reports if _parse_time(r["created_at"]) >= cutoff),
                    key=lambda r: r["created_at"], reverse=True)

    seen = set()
    for r in recent:                       # newest first -> first one per blend wins
        if r["blend"] in seen:
            continue
        seen.add(r["blend"])
        if r["available"] and r["blend"] not in st["available_blends"]:
            st["available_blends"].append(r["blend"])
        elif not r["available"] and r["blend"] in st["available_blends"]:
            st["available_blends"].remove(r["blend"])
    st["available_blends"].sort(key=BLEND_ORDER.index)

    for r in recent:                       # newest reported price wins
        if r.get("price_per_litre"):
            st["price_per_litre"] = round(float(r["price_per_litre"]), 2)
            st["price_source"] = "reported"
            break

    if st["primary_blend"] not in st["available_blends"] and st["available_blends"]:
        st["primary_blend"] = next(b for b in HIGHLIGHT_ORDER if b in st["available_blends"])

    if reports:
        newest = max(reports, key=lambda r: r["created_at"])["created_at"]
        if _parse_time(newest) > _parse_time(station["last_verified"]):
            st["last_verified"] = newest
    st["verified_reports_count"] = station["verified_reports_count"] + len(reports)
    return st


def with_distance(stations, lat, lng, radius_km=None):
    out = []
    for s in stations:
        d = haversine_km(lat, lng, s["lat"], s["lng"])
        if radius_km is None or d <= radius_km:
            out.append({**s, "distance_km": round(d, 2)})
    return out
