#!/usr/bin/env python3
"""
Fetch REAL petrol pumps (locations, names, brands) from OpenStreetMap and write backend/data/stations.json.

    python scripts/fetch_osm_stations.py                       # Pune, default settings
    python scripts/fetch_osm_stations.py --base-price 104.8    # set the estimated petrol price
    python scripts/fetch_osm_stations.py --input saved.json    # use a saved Overpass response (offline)

What is REAL: position, name, brand (from OpenStreetMap contributors, licence ODbL).
What is NOT real (OpenStreetMap does not have it): ethanol blend availability and prices.
 - Blends: used from OSM tags fuel:e10 / fuel:e20 / fuel:octane_95 when a pump has them (blends_verified = true).
   Otherwise --default-blends is used (default E20) and the pump is marked blends_verified = false, blends_assumed = true.
   Why E20: the Petroleum Ministry (10 July 2026) says E20 is the standard petrol and E10 is not offered alongside it,
   and public-sector pumps were reported to sell E20. It is still an ASSUMPTION for each individual pump.
 - Price: an ESTIMATE (--base-price), marked price_source = "estimate".
Fix individual pumps you have confirmed in backend/data/station_overrides.json (see README).
Uses only the Python standard library.
"""
import argparse, json, re, sys, time, urllib.parse, urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "backend" / "data"
ENDPOINTS = ["https://overpass-api.de/api/interpreter",
             "https://overpass.private.coffee/api/interpreter",
             "https://overpass.kumi.systems/api/interpreter",
             "https://overpass.openstreetmap.fr/api/interpreter"]
CACHE = ROOT / "scripts" / ".osm_cache"      # finished tiles are saved here so a re-run resumes where it stopped
PUNE_BBOX = (18.30, 73.60, 18.80, 74.10)   # south, west, north, east  (same area as the map bounds)
USER_AGENT = "EthanEx-student-project/2.0 (EDI project, VIT Pune)"

BRAND_RULES = [
    ("IOCL", r"indian ?oil|\bioc[l]?\b|indianoil"),
    ("BPCL", r"bharat ?petroleum|\bbpc[l]?\b|bharat petro"),
    ("HPCL", r"hindustan ?petroleum|\bhpc[l]?\b|\bhp\b"),
    ("Shell", r"\bshell\b"),
    ("Nayara", r"nayara|essar"),
    ("Jio-bp", r"jio[- ]?bp|reliance"),
]


def build_query(bbox):
    s, w, n, e = bbox
    return (f'[out:json][timeout:90];(node["amenity"="fuel"]({s},{w},{n},{e});'
            f'way["amenity"="fuel"]({s},{w},{n},{e}););out center tags;')


def _post(query, rounds=3):
    """POST one query to the Overpass mirrors, retrying with waits. Returns parsed JSON with 'elements'."""
    body = urllib.parse.urlencode({"data": query}).encode()
    last = "no attempt made"
    for attempt in range(rounds):
        for url in ENDPOINTS:
            try:
                req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=120) as r:
                    raw = r.read()
                try:
                    data = json.loads(raw)
                except ValueError:       # busy servers often send an HTML/XML error page with status 200
                    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw.decode("utf-8", "ignore"))).strip()
                    raise RuntimeError("server busy / rate-limited: " + (text[:110] or "empty reply"))
                if "elements" not in data:
                    raise RuntimeError("reply had no data: %s" % str(data.get("remark", ""))[:100])
                return data
            except Exception as err:
                last = f"{url}: {err}"
                print(f"  failed: {last}", file=sys.stderr)
        wait = 20 * (attempt + 1)
        if attempt < rounds - 1:
            print(f"  all servers busy, waiting {wait}s and trying again...", file=sys.stderr)
            time.sleep(wait)
    raise SystemExit(
        "Could not download from Overpass (servers busy). Try again in 5-10 minutes, or use the manual method in the README "
        f"(Overpass Turbo export, then --input). Last error: {last}")


def split_bbox(bbox, n):
    s, w, nn, e = bbox
    dy, dx = (nn - s) / n, (e - w) / n
    return [(s + i * dy, w + j * dx, s + (i + 1) * dy, w + (j + 1) * dx) for i in range(n) for j in range(n)]


def fetch(bbox, tiles=2, use_cache=True):
    """Download in tiles x tiles smaller pieces (lighter on the free servers), then merge.
    Each finished piece is cached, so if the servers fail halfway you only repeat the missing pieces."""
    merged = {}
    parts = split_bbox(bbox, tiles)
    CACHE.mkdir(exist_ok=True)
    for k, part in enumerate(parts, 1):
        f = CACHE / ("tile_%d_%s.json" % (tiles, "_".join("%.4f" % x for x in part)))
        if use_cache and f.exists():
            print(f"Part {k}/{len(parts)}: using saved copy", file=sys.stderr)
            data = json.loads(f.read_text(encoding="utf-8"))
        else:
            print(f"Downloading part {k}/{len(parts)} ...", file=sys.stderr)
            data = _post(build_query(part))
            f.write_text(json.dumps(data), encoding="utf-8")
            time.sleep(3)                      # be polite to the free servers
        for el in data["elements"]:
            merged[(el["type"], el["id"])] = el
    return {"elements": list(merged.values())}


def normalise_brand(tags):
    text = " ".join(tags.get(k, "") for k in ("brand", "operator", "name", "brand:en", "name:en")).lower()
    for brand, pattern in BRAND_RULES:
        if re.search(pattern, text):
            return brand
    return tags.get("brand") or tags.get("operator") or "Independent"


def is_petrol_pump(tags):
    """Skip CNG/LPG-only stations."""
    petrol_keys = [k for k in tags if k.startswith("fuel:octane") or k in ("fuel:petrol", "fuel:gasoline", "fuel:diesel", "fuel:e10", "fuel:e20")]
    only_gas = tags.get("fuel:cng") == "yes" or tags.get("fuel:lpg") == "yes"
    return bool(petrol_keys) or not only_gas


def ethanol_blends_from_tags(tags):
    """Only the ethanol tags tell us which regular blend is sold."""
    return [b for b, k in (("E0", "fuel:e0"), ("E10", "fuel:e10"), ("E20", "fuel:e20")) if tags.get(k) == "yes"]


def has_premium_grade(tags):
    """95/98 octane premium (XP95 etc.; reportedly also E20)."""
    return any(tags.get(k) == "yes" for k in ("fuel:octane_95", "fuel:octane_98"))


def has_ethanol_free_grade(tags):
    """100-octane grades (XP100 / Power100 / Speed100) are the ethanol-free ones."""
    return tags.get("fuel:octane_100") == "yes"


def element_to_station(el, default_blends, base_price):
    tags = el.get("tags", {})
    pos = el if "lat" in el else el.get("center")
    if not pos or not is_petrol_pump(tags):
        return None
    brand = normalise_brand(tags)
    tag_blends = ethanol_blends_from_tags(tags)
    blends = list(tag_blends or default_blends)          # regular petrol: from tags, else the assumption
    if has_premium_grade(tags) and "XP95" not in blends:
        blends.append("XP95")                            # premium is an ADDITION, not a replacement
    if has_ethanol_free_grade(tags) and "E0" not in blends:
        blends.append("E0")
    if not blends:
        blends = ["E20"]
    primary = next(b for b in ("E0", "XP95", "E20", "E10") if b in blends)
    name = tags.get("name") or (f"{brand} fuel station" if brand != "Independent" else "Fuel station")
    return {
        "id": f"osm-{el['type']}-{el['id']}",
        "name": name, "brand": brand,
        "lat": round(pos["lat"], 6), "lng": round(pos["lon"], 6),
        "available_blends": sorted(set(blends), key=["E0", "E10", "E20", "XP95"].index),
        "primary_blend": primary,
        "price_per_litre": float(base_price), "price_source": "estimate",
        "last_verified": "Not verified yet", "verified_reports_count": 0,
        "blends_verified": bool(tag_blends),
        "blends_assumed": not tag_blends,
        "source": "OpenStreetMap",
        "osm_url": f"https://www.openstreetmap.org/{el['type']}/{el['id']}",
    }


def apply_overrides(stations, overrides):
    """overrides: {station_id: {field: value}} for pumps you have confirmed yourself."""
    allowed = {"name", "brand", "available_blends", "primary_blend", "price_per_litre",
               "last_verified", "verified_reports_count"}
    n = 0
    for s in stations:
        o = overrides.get(s["id"])
        if not o:
            continue
        for k, v in o.items():
            if k in allowed:
                s[k] = v
        if "available_blends" in o:
            s["blends_verified"] = True
            if "primary_blend" not in o:
                s["primary_blend"] = next(b for b in ("E0", "XP95", "E20", "E10") if b in s["available_blends"])
        if "price_per_litre" in o:
            s["price_source"] = "listed"
        n += 1
    return n


def refresh_blends(stations, default_blends):
    """Offline fix for an EXISTING stations.json made by an older version: apply the E20 assumption without downloading."""
    order = ["E0", "E10", "E20", "XP95"]
    changed = 0
    for s in stations:
        if s.get("source") != "OpenStreetMap":
            continue
        only_premium = s["available_blends"] == ["XP95"]
        if not s.get("blends_verified") or only_premium:   # genuinely tagged or confirmed pumps keep their blends
            keep = {"XP95", "E0"} & set(s["available_blends"])
            s["available_blends"] = sorted(set(default_blends) | keep, key=order.index)
            s["blends_verified"], s["blends_assumed"] = False, True
            changed += 1
        s["primary_blend"] = next(b for b in ("E0", "XP95", "E20", "E10") if b in s["available_blends"])   # highlight colour
    return changed


def build(elements, default_blends, base_price, overrides=None):
    stations = [s for s in (element_to_station(e, default_blends, base_price) for e in elements) if s]
    seen, unique = set(), []
    for s in stations:                         # drop exact duplicates (same spot mapped twice)
        key = (round(s["lat"], 4), round(s["lng"], 4), s["brand"])
        if key not in seen:
            seen.add(key); unique.append(s)
    unique.sort(key=lambda s: (s["brand"], s["name"], s["id"]))
    applied = apply_overrides(unique, overrides or {})
    return unique, applied


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bbox", nargs=4, type=float, metavar=("S", "W", "N", "E"), default=PUNE_BBOX)
    ap.add_argument("--default-blends", default="E20", help="comma list used when OSM has no blend tags (default E20, an assumption)")
    ap.add_argument("--base-price", type=float, default=104.0, help="estimated petrol price Rs/L (check your city's current price)")
    ap.add_argument("--tiles", type=int, default=2, help="download the area in tiles x tiles pieces (default 2 = 4 requests)")
    ap.add_argument("--input", help="read a saved Overpass JSON file instead of calling the internet")
    ap.add_argument("--out", default=str(DATA / "stations.json"))
    ap.add_argument("--dry-run", action="store_true", help="print the summary but do not write files")
    ap.add_argument("--refresh-blends", action="store_true", help="NO internet: re-apply the default blends to the existing stations.json")
    ap.add_argument("--no-cache", action="store_true", help="ignore saved pieces and download everything again")
    a = ap.parse_args()

    if a.refresh_blends:
        path = Path(a.out)
        stations = json.loads(path.read_text(encoding="utf-8"))
        blends = [b.strip().upper() for b in a.default_blends.split(",") if b.strip()]
        n = refresh_blends(stations, blends)
        if n == 0:
            print("Nothing changed: this file has no unverified OpenStreetMap pumps (it may be the 8 sample pumps). Download the pumps instead.")
            return
        path.write_text(json.dumps(stations, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Updated {n} pumps in {path.name}: E20 assumed (not verified). No download needed.")
        return
    data = json.load(open(a.input, encoding="utf-8")) if a.input else fetch(tuple(a.bbox), a.tiles, not a.no_cache)
    ov_path = DATA / "station_overrides.json"
    overrides = json.load(open(ov_path, encoding="utf-8")) if ov_path.exists() else {}
    blends = [b.strip().upper() for b in a.default_blends.split(",") if b.strip()]
    stations, applied = build(data.get("elements", []), blends, a.base_price, overrides)

    print(f"Pumps found: {len(stations)}  (from {len(data.get('elements', []))} OSM elements)")
    print("By brand:", dict(Counter(s['brand'] for s in stations)))
    print(f"Blends verified from OSM tags: {sum(s['blends_verified'] for s in stations)}  |  overrides applied: {applied}")
    if not stations:
        raise SystemExit("No pumps found. Not writing anything.")
    if a.dry_run:
        return
    out = Path(a.out)
    sample = DATA / "stations.sample.json"
    if out.exists() and not sample.exists():
        sample.write_text(out.read_text(encoding="utf-8"), encoding="utf-8")
        print(f"Kept the old sample data as {sample.name}")
    out.write_text(json.dumps(stations, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
