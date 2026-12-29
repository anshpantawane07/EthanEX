"""
EthanEx business logic (pure Python, no FastAPI imports).

Keeping the maths and the data rules here, away from the web layer, means they can be
tested without starting a server, and explained one function at a time in the viva.
"""

import math
import statistics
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
     "description": "Ethanol-free premium grades: IOCL XP100, HPCL Power100, BPCL Speed100. Reported at select pumps in select cities (Pune included for XP100). Costs more.",
     "reference_price_inr": 167.35, "price_range_inr": "167-169",
     "price_note": "Indicative Pune/Maharashtra 100-octane price (XP100/Speed100/Power100); select pumps only. Check pump app.",
     "price_as_of": "2026-12-29"},
    {"id": "E10", "ethanol_pct": 10, "name": "E10 (legacy)",
     "description": "10% ethanol, 90% petrol. The earlier standard blend; India reached 20% blending in 2025-26 and consumers cannot choose between blends at the pump (PIB FAQ, 10 Jul 2026).",
     "reference_price_inr": None, "price_range_inr": None,
     "price_note": "No longer sold at regular retail pumps (PIB FAQ, 10 Jul 2026).",
     "price_as_of": "2026-12-29"},
    {"id": "E20", "ethanol_pct": 20, "name": "E20",
     "description": "20% ethanol, 80% petrol. India reached 20% blending in 2025-26 and consumers cannot choose between blends at the pump (PIB FAQ, 10 Jul 2026); designed into vehicles made from April 2023.",
     "reference_price_inr": 111.90, "price_range_inr": "111.52-112.04",
     "price_note": "Indicative Pune retail rate (Goodreturns, Dec 2026); varies slightly by pump and updates daily at 6 AM.",
     "price_as_of": "2026-12-29"},
    {"id": "XP95", "ethanol_pct": 10, "name": "XP95 / Speed",
     "description": "Premium 95-octane petrol (IOCL's brand). IOCL has reportedly confirmed in an RTI reply that XP95 also contains 20% ethanol, so it is not an ethanol-free option.",
     "reference_price_inr": 114.50, "price_range_inr": "114-121",
     "price_note": "Approximate range (~Rs 2-9/L above regular petrol depending on outlet/revision); verify on IndianOil ONE app.",
     "price_as_of": "2026-12-29"},
]
REPORT_WINDOW_DAYS = 7             # a crowd report counts for this long
PRICE_MIN, PRICE_MAX = 50.0, 250.0  # sanity limits for a reported Rs/L price

# Confidence scoring & price outlier constants (Feature A)
CONF_LOGIT_CLAMP = 6.0
CONF_VOTE_WEIGHT = 2.0
CONF_HALF_LIFE_DAYS = 3.0
PRICE_OUTLIER_Z = 3.5
PRICE_MAD_FLOOR = 2.0
PRICE_OUTLIER_BLENDS = ("E10", "E20")

# Trip-cost ranking constant (Feature C): planning road detour multiplier (round trip = 2 * 1.3 * haversine)
ROAD_FACTOR = 1.3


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
OFFICIAL_NOTE = ("India reached 20% blending in 2025-26 and consumers cannot choose between blends at the pump (PIB FAQ, 10 Jul 2026). "
                 "Older E10 vehicles do not need retrofitting, some rubber parts and gaskets may need earlier replacement, and mileage may drop about 3-5%. "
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


def _logit(p: float) -> float:
    return math.log(p / (1.0 - p))


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def price_stats(stations: list) -> tuple:
    """Return (median, MAD) across the listed prices of all stations."""
    prices = [float(s["price_per_litre"]) for s in stations if s.get("price_per_litre") is not None]
    if not prices:
        return None, None
    med = float(statistics.median(prices))
    mad = float(statistics.median([abs(x - med) for x in prices]))
    return med, mad


def is_price_outlier(price: float, median: Optional[float], mad: Optional[float]) -> bool:
    """Modified z-score test: |0.6745 * (x - median) / max(MAD, 2)| > 3.5."""
    if median is None:
        return False
    scale = max(float(mad or 0.0), PRICE_MAD_FLOOR)
    z = abs(0.6745 * (float(price) - float(median)) / scale)
    return z > PRICE_OUTLIER_Z


def blend_confidence(station: dict, reports: list, now: Optional[datetime] = None) -> dict:
    """
    Time-decayed multi-reporter evidence fusion per blend.

    Prior probability:
      - 0.90 if listed and blends_verified is True
      - 0.60 if listed and assumed / unverified
      - 0.10 if not listed

    Each independent reporter (client_id) gets ONE vote per blend using their newest
    report within REPORT_WINDOW_DAYS (7 days). Anonymous reports (no client_id) count
    separately. Vote weight is +2.0 (available) or -2.0 (not available) multiplied by
    0.5^(age_days / 3). Final logit is clamped to [-6, +6] and passed through sigmoid.
    Labels: High >= 0.80, Medium >= 0.50, else Low.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=REPORT_WINDOW_DAYS)
    listed = set(station.get("available_blends", []))
    verified_flag = station.get("blends_verified") is True

    recent = sorted(
        (r for r in reports if _parse_time(r["created_at"]) >= cutoff),
        key=lambda r: _parse_time(r["created_at"]),
        reverse=True,
    )

    out = {}
    for blend in BLEND_ORDER:
        if blend in listed and verified_flag:
            prior, listed_basis = 0.90, "verified"
        elif blend in listed:
            prior, listed_basis = 0.60, "assumed"
        else:
            prior, listed_basis = 0.10, "none"

        seen_clients = set()
        votes_sum = 0.0
        reporters = 0
        for r in recent:
            if r["blend"] != blend:
                continue
            cid = r.get("client_id")
            if cid:
                if cid in seen_clients:
                    continue
                seen_clients.add(cid)
            reporters += 1
            age_days = max(0.0, (now - _parse_time(r["created_at"])).total_seconds() / 86400.0)
            decay = 0.5 ** (age_days / CONF_HALF_LIFE_DAYS)
            direction = 1.0 if r["available"] else -1.0
            votes_sum += direction * CONF_VOTE_WEIGHT * decay

        logit_val = max(-CONF_LOGIT_CLAMP, min(CONF_LOGIT_CLAMP, _logit(prior) + votes_sum))
        score = _sigmoid(logit_val)
        label = "High" if score >= 0.80 else ("Medium" if score >= 0.50 else "Low")
        basis = "reports" if reporters > 0 else listed_basis
        out[blend] = {
            "score": round(score, 4),
            "label": label,
            "reporters": reporters,
            "basis": basis,
        }
    return out


def apply_reports(station: dict, reports: list, now: Optional[datetime] = None,
                  price_median: Optional[float] = None, price_mad: Optional[float] = None) -> dict:
    """
    Merge a station's listed data with recent crowd reports (newest report per blend wins).
    Also attaches `blend_confidence` and `ignored_price_reports` (E10/E20 outlier guard).
    `reports` are dicts: {blend, available(bool), price_per_litre|None, created_at(ISO), [client_id]}.
    Returns a NEW dict; the original sample data is never modified, and client_id is never exposed.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=REPORT_WINDOW_DAYS)
    st = dict(station)
    st["available_blends"] = list(station["available_blends"])
    st["price_source"] = station.get("price_source", "listed")
    recent = sorted((r for r in reports if _parse_time(r["created_at"]) >= cutoff),
                    key=lambda r: _parse_time(r["created_at"]), reverse=True)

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

    ignored_price_reports = 0
    price_applied = False
    for r in recent:                       # newest valid reported price wins; ignore E10/E20 outliers
        rp = r.get("price_per_litre")
        if rp is None or rp <= 0:
            continue
        if (price_median is not None and r["blend"] in PRICE_OUTLIER_BLENDS
                and is_price_outlier(float(rp), price_median, price_mad)):
            ignored_price_reports += 1
            continue
        if not price_applied:
            st["price_per_litre"] = round(float(rp), 2)
            st["price_source"] = "reported"
            price_applied = True

    if st["primary_blend"] not in st["available_blends"] and st["available_blends"]:
        st["primary_blend"] = next(b for b in HIGHLIGHT_ORDER if b in st["available_blends"])

    if reports:
        newest = max(reports, key=lambda r: _parse_time(r["created_at"]))["created_at"]
        if _parse_time(newest) > _parse_time(station["last_verified"]):
            st["last_verified"] = newest
    st["verified_reports_count"] = station["verified_reports_count"] + len(reports)
    st["ignored_price_reports"] = ignored_price_reports
    st["blend_confidence"] = blend_confidence(station, reports, now)
    return st


# ---------------------------------------------------------------------------
# Feature B: Safe top-up calculator (inverse dilution, vehicle-limited)
# ---------------------------------------------------------------------------
def safe_topup(vehicle: dict, v_current: float, e_current: float, capacity: float) -> dict:
    """
    For each blend Ef in (E0, E10, E20), compute the largest volume V2 that can be added
    without pushing the tank mixture above the vehicle's max_ethanol_pct (E_max):

      (V1*E1 + V2*Ef) / (V1 + V2) <= E_max
        => V2 <= V1 * (E_max - E1) / (Ef - E_max)   when Ef > E_max

    When already over E_max, compute `litres_to_correct` for lower blends (Ef < E_max):
      V2 = V1 * (E1 - E_max) / (E_max - Ef)   (or None if it exceeds free tank space).
    """
    if capacity <= 0:
        raise ValueError("Tank capacity must be greater than 0")
    if v_current < 0 or v_current > capacity:
        raise ValueError("Current volume must be between 0 and tank capacity")
    if e_current < 0 or e_current > 100:
        raise ValueError("Current ethanol % must be between 0 and 100")

    e_max = float(vehicle["max_ethanol_pct"])
    free_space = max(0.0, float(capacity) - float(v_current))
    already_over = v_current > 0 and e_current > e_max

    blends = {}
    corrections = {}
    for name, ef in (("E0", 0.0), ("E10", 10.0), ("E20", 20.0)):
        if ef <= e_max:
            max_safe = free_space
            limited_by = "tank space"
        else:
            if already_over or v_current == 0:
                max_safe = 0.0
                limited_by = "ethanol limit"
            else:
                by_eth = v_current * (e_max - e_current) / (ef - e_max)
                if by_eth < free_space - 1e-9:
                    max_safe = max(0.0, by_eth)
                    limited_by = "ethanol limit"
                else:
                    max_safe = free_space
                    limited_by = "tank space"

        # Floor to 0.01 L so dilution(v_current, e_current, max_safe, ef) stays <= E_max
        max_safe_out = math.floor(max_safe * 100.0 + 1e-9) / 100.0

        if free_space <= 0:
            eth_if_full = float(e_current) if v_current > 0 else 0.0
        else:
            eth_if_full = (v_current * e_current + free_space * ef) / float(capacity)
        eth_if_full_out = round(eth_if_full, 2)
        safe_if_filled = (v_current + free_space <= 0) or (eth_if_full <= e_max + 1e-9)

        litres_to_correct = None
        if already_over and ef < e_max:
            needed = v_current * (e_current - e_max) / (e_max - ef)
            needed_out = math.ceil(needed * 100.0 - 1e-9) / 100.0
            if needed <= free_space + 1e-9:
                litres_to_correct = min(round(free_space, 2), needed_out)
                corrections[name] = litres_to_correct
            else:
                corrections[name] = None

        blends[name] = {
            "ethanol_pct": int(ef),
            "max_safe_litres": max_safe_out,
            "limited_by": limited_by,
            "ethanol_if_filled": eth_if_full_out,
            "safe_if_filled": safe_if_filled,
            "litres_to_correct": litres_to_correct,
        }

    if already_over:
        recommended = next((b for b in ("E0", "E10") if corrections.get(b) is not None), "E0")
    elif e_max >= 20:
        recommended = "E20"
    elif e_max >= 10:
        recommended = "E10"
    else:
        recommended = "E0"

    return {
        "vehicle_id": vehicle["id"],
        "vehicle_name": vehicle["name"],
        "max_ethanol_pct": vehicle["max_ethanol_pct"],
        "v_current": round(float(v_current), 2),
        "e_current": round(float(e_current), 2),
        "tank_capacity": round(float(capacity), 2),
        "free_space_litres": round(free_space, 2),
        "already_over_limit": already_over,
        "recommended_blend": recommended,
        "blends": blends,
        "litres_to_correct": corrections if already_over else None,
    }


# ---------------------------------------------------------------------------
# Feature C: True trip-cost pump ranking
# ---------------------------------------------------------------------------
def rank_pumps(stations: list, vehicle: dict, lat: float, lng: float,
               fill_litres: float = 5.0, base_mileage: Optional[float] = None,
               limit: int = 10) -> dict:
    """
    Rank suitable pumps by true effective cost per useful kilometre after accounting
    for the round-trip detour fuel burned to reach the pump:

      detour_km   = 2 * 1.3 * haversine_km(user, pump)   (planning road factor 1.3)
      M_blend     = base_mileage * (1 - (E / 100) * 0.33)
      useful_km   = fill_litres * M_blend - detour_km
      cost_per_km = fill_litres * price / useful_km

    Only blends with ethanol % <= vehicle.max_ethanol_pct are eligible; pumps with no
    eligible blend are counted in `pumps_skipped_unsuitable`. Pumps with `useful_km <= 0`
    are skipped.
    """
    if fill_litres <= 0:
        raise ValueError("fill_litres must be greater than 0")
    bm = float(base_mileage) if base_mileage is not None else float(vehicle["base_mileage_kmpl"])
    if bm <= 0:
        raise ValueError("base_mileage must be greater than 0")
    if limit <= 0:
        raise ValueError("limit must be greater than 0")

    max_e = float(vehicle["max_ethanol_pct"])
    skipped_unsuitable = 0
    skipped_unreachable = 0
    candidates = []

    for s in stations:
        eligible = [b for b in s.get("available_blends", []) if BLEND_ETHANOL_PCT.get(b, 100) <= max_e]
        if not eligible:
            skipped_unsuitable += 1
            continue

        dist_km = haversine_km(lat, lng, s["lat"], s["lng"])
        detour_km = 2.0 * ROAD_FACTOR * dist_km
        price = float(s["price_per_litre"])

        best_for_pump = None
        for b in eligible:
            eth = BLEND_ETHANOL_PCT[b]
            _, actual_m, _ = mileage_and_cost(price, bm, eth)
            useful_km = fill_litres * actual_m - detour_km
            if useful_km <= 0:
                continue
            eff_cpk = (fill_litres * price) / useful_km
            if best_for_pump is None or eff_cpk < best_for_pump["raw_cpk"]:
                best_for_pump = {
                    "blend": b,
                    "actual_m": actual_m,
                    "useful_km": useful_km,
                    "raw_cpk": eff_cpk,
                }

        if best_for_pump is None:
            skipped_unreachable += 1
            continue

        bc_map = s.get("blend_confidence") or blend_confidence(s, [])
        bc = bc_map.get(best_for_pump["blend"])
        candidates.append({
            "raw_cpk": best_for_pump["raw_cpk"],
            "raw_dist": dist_km,
            "raw_price": price,
            "item": {
                "id": s["id"],
                "name": s["name"],
                "brand": s.get("brand"),
                "lat": s["lat"],
                "lng": s["lng"],
                "price": round(price, 2),
                "price_source": s.get("price_source", "listed"),
                "blend_used": best_for_pump["blend"],
                "actual_mileage": round(best_for_pump["actual_m"], 2),
                "distance_km": round(dist_km, 2),
                "detour_km": round(detour_km, 2),
                "useful_km": round(best_for_pump["useful_km"], 2),
                "effective_cost_per_km": round(best_for_pump["raw_cpk"], 3),
                "blend_confidence": bc,
            },
        })

    candidates.sort(key=lambda c: (c["raw_cpk"], c["raw_dist"]))
    best_id = candidates[0]["item"]["id"] if candidates else None
    cheapest = min(candidates, key=lambda c: (c["raw_price"], c["raw_dist"])) if candidates else None
    cheapest_sticker_id = cheapest["item"]["id"] if cheapest else None
    saving = 0.0
    if candidates and cheapest is not None:
        saving = round(max(0.0, (cheapest["raw_cpk"] - candidates[0]["raw_cpk"]) * 100.0), 2)

    return {
        "vehicle_id": vehicle["id"],
        "vehicle_name": vehicle["name"],
        "max_ethanol_pct": vehicle["max_ethanol_pct"],
        "fill_litres": round(float(fill_litres), 2),
        "base_mileage": round(bm, 2),
        "road_factor": ROAD_FACTOR,
        "pumps_considered": len(stations),
        "pumps_skipped_unsuitable": skipped_unsuitable,
        "pumps_skipped_unreachable": skipped_unreachable,
        "best_id": best_id,
        "cheapest_sticker_id": cheapest_sticker_id,
        "saving_vs_cheapest_sticker_per_100km": saving,
        "results": [c["item"] for c in candidates[:limit]],
    }


def with_distance(stations, lat, lng, radius_km=None):
    out = []
    for s in stations:
        d = haversine_km(lat, lng, s["lat"], s["lng"])
        if radius_km is None or d <= radius_km:
            out.append({**s, "distance_km": round(d, 2)})
    return out
