"""Logic tests (no server needed).  Run:  python tests/test_services.py   or   pytest"""
import json, sys, tempfile, os
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
import services as S, db

D = Path(__file__).resolve().parent.parent / "backend" / "data"
VEHICLES = json.load(open(D / "vehicles.json", encoding="utf-8")); STATIONS = json.load(open(D / "stations.json", encoding="utf-8"))
V = {v["id"]: v for v in VEHICLES}

def test_true_cost_worked_example():
    r = S.true_cost(105, 50, 20)
    assert r["actual_mileage"] == 46.7 and r["energy_loss_pct"] == 6.6
    assert round(r["cost_per_km"], 2) == 2.25 and r["extra_cost_per_100km_vs_e0"] == 14.84

def test_e0_has_no_loss():
    r = S.true_cost(100, 40, 0)
    assert r["actual_mileage"] == 40 and r["extra_cost_per_100km_vs_e0"] == 0

def test_dilution():
    assert S.dilution(2, 10, 5, 20)["resulting_ethanol_pct"] == 17.14
    assert S.dilution(0, 0, 10, 20)["resulting_ethanol_pct"] == 20
    try: S.dilution(0, 10, 0, 20); assert False
    except ValueError: pass

def test_compatibility_rules():
    sp = S.compatibility(V["hero-splendor-plus-bs4"], 20)
    assert sp["status"] == "INCOMPATIBLE" and len(sp["at_risk_parts"]) == 3 and sp["official_note"]
    assert S.compatibility(V["hero-splendor-plus-bs4"], 10)["status"] == "SAFE"
    assert S.compatibility(V["honda-activa-bs6p1"], 20)["status"] == "CAUTION"
    cr = S.compatibility(V["hyundai-creta-bs6p2"], 20)
    assert cr["status"] == "SAFE" and cr["official_note"] is None

def test_vehicle_data_complete():
    assert len(VEHICLES) >= 300 and len({v["id"] for v in VEHICLES}) == len(VEHICLES)
    for v in VEHICLES:
        for k in ("id","name","type","year","years","compliance_status","max_ethanol_pct","vulnerable_parts",
                  "base_mileage_kmpl","notes","brand","emission_norm","fuel_system","category"):
            assert k in v, (v["id"], k)
        assert v["compliance_status"] in ("SAFE","CAUTION","INCOMPATIBLE")
        assert 10 <= v["base_mileage_kmpl"] <= 80, v["id"]            # must fit the Cost tab slider
        if v["compliance_status"] == "SAFE": assert v["vulnerable_parts"] == [] and v["max_ethanol_pct"] == 20
        else: assert v["max_ethanol_pct"] == 10 and v["vulnerable_parts"]

def test_vehicle_rules_by_year():
    for v in VEHICLES:
        end = v["years"].split("\u2013")[-1]
        end = 9999 if end == "present" else int(end)
        if v["year"] >= 2023: assert v["compliance_status"] == "SAFE", v["id"]
        if end <= 2019: assert v["compliance_status"] == "INCOMPATIBLE", v["id"]
        if v["year"] >= 2020 and end <= 2022: assert v["compliance_status"] == "CAUTION", v["id"]

def test_filter_vehicles():
    bikes, cars = S.filter_vehicles(VEHICLES, "bike"), S.filter_vehicles(VEHICLES, "car")
    assert len(bikes) + len(cars) == len(VEHICLES) and all(v["type"] == "Two-Wheeler" for v in bikes)
    assert all(v["brand"] == "Royal Enfield" for v in S.filter_vehicles(VEHICLES, q="enfield"))
    assert all(v["compliance_status"] == "SAFE" for v in S.filter_vehicles(VEHICLES, max_ethanol=20))
    assert len(S.filter_vehicles(VEHICLES, brand="tvs")) > 10
    assert S.filter_vehicles(VEHICLES, q="creta 2023")[0]["model"] == "Creta"
    hits = S.filter_vehicles(VEHICLES, q="activa 2021")
    assert hits and all("Activa" in v["name"] and v["emission_norm"] == "BS6 Phase 1" for v in hits)
    assert not S.filter_vehicles(VEHICLES, q="splendor 2005")
    assert all(v["category"] == "Scooter" for v in S.filter_vehicles(VEHICLES, q="scooter"))

def test_haversine():
    assert abs(S.haversine_km(18.5204, 73.8567, 18.5204, 73.8567)) < 1e-9
    assert 1.0 < S.haversine_km(18.5204, 73.8567, 18.5308, 73.8475) < 2.0     # Pune centre -> Shivajinagar
    assert 115 < S.haversine_km(18.5204, 73.8567, 19.0760, 72.8777) < 125      # Pune -> Mumbai ~120 km

# Self-contained stations for the report tests, so they do not depend on which pumps are in stations.json
# (the real OpenStreetMap file lists every pump as E20-only, the old 8-pump sample did not).
def _st(blends, primary, verified="2026-10-26 18:30"):
    return {"id": "t", "name": "Test pump", "brand": "T", "lat": 18.5, "lng": 73.8, "available_blends": list(blends),
            "primary_blend": primary, "price_per_litre": 104.0, "price_source": "listed",
            "last_verified": verified, "verified_reports_count": 3}

def _rep(blend, avail, mins_ago, price=None):
    t = (datetime.now(timezone.utc) - timedelta(minutes=mins_ago)).replace(microsecond=0).isoformat()
    return {"blend": blend, "available": avail, "price_per_litre": price, "created_at": t}

def test_reports_add_blend_and_price():
    st = _st(["E10"], "E10")                            # a pump listed with E10 only
    out = S.apply_reports(st, [_rep("E20", True, 5, 104.9)])
    assert out["available_blends"] == ["E10", "E20"] and out["price_per_litre"] == 104.9
    assert out["price_source"] == "reported" and out["verified_reports_count"] == st["verified_reports_count"] + 1
    assert st["available_blends"] == ["E10"]            # original untouched

def test_blend_info():
    assert [b["id"] for b in S.BLEND_INFO] == ["E0", "E10", "E20", "XP95"]
    assert S.BLEND_ETHANOL_PCT["XP95"] == 20 and S.BLEND_ETHANOL_PCT["E0"] == 0
    assert S.compatibility(V["hero-splendor-plus-bs4"], 20)["alternative_note"]
    assert S.compatibility(V["hyundai-creta-bs6p2"], 20)["alternative_note"] is None

def test_reports_newest_wins_and_primary_fallback():
    st = _st(["E10", "E20", "XP95"], "E20")             # E10,E20,XP95 primary E20
    out = S.apply_reports(st, [_rep("E20", True, 60), _rep("E20", False, 5)])
    assert "E20" not in out["available_blends"] and out["primary_blend"] == "XP95"

def test_old_reports_ignored():
    st = _st(["E10"], "E10")
    out = S.apply_reports(st, [_rep("E20", True, 60 * 24 * 8)])      # 8 days old
    assert out["available_blends"] == ["E10"]

def test_unverified_station_with_report():
    st = {**STATIONS[2], "last_verified": "Not verified yet", "price_source": "estimate"}
    out = S.apply_reports(st, [_rep("E20", True, 5)])
    assert out["price_source"] == "estimate" and out["last_verified"] != "Not verified yet"
    assert S.apply_reports(st, [])["last_verified"] == "Not verified yet"

def test_osm_script():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import fetch_osm_stations as F
    els = json.load(open(Path(__file__).parent / "mock_overpass.json", encoding="utf-8"))["elements"]
    stations, _ = F.build(els, ["E10"], 104.0, {"osm-way-2": {"available_blends": ["E10", "E20"], "price_per_litre": 104.9}})
    by = {s["id"]: s for s in stations}
    assert len(stations) == 4 and "osm-node-3" not in by and "osm-node-5" not in by    # CNG-only + duplicate dropped
    assert by["osm-node-1"]["brand"] == "IOCL" and by["osm-node-1"]["available_blends"] == ["E10", "E20", "XP95"]
    prem = F.element_to_station({"type": "node", "id": 9, "lat": 18.5, "lon": 73.8,
                                 "tags": {"amenity": "fuel", "name": "Premium only tag", "fuel:octane_95": "yes"}}, ["E20"], 104.0)
    assert prem["available_blends"] == ["E20", "XP95"] and prem["blends_assumed"] and not prem["blends_verified"]   # premium is added, E20 still assumed
    e0 = F.element_to_station({"type": "node", "id": 10, "lat": 18.5, "lon": 73.8,
                               "tags": {"amenity": "fuel", "name": "100 octane", "fuel:octane_100": "yes"}}, ["E20"], 104.0)
    assert e0["available_blends"] == ["E0", "E20"] and e0["primary_blend"] == "E0" and e0["blends_assumed"]
    old = [{"id": "a", "source": "OpenStreetMap", "available_blends": ["E10"], "primary_blend": "E10", "blends_verified": False},
           {"id": "b", "source": "OpenStreetMap", "available_blends": ["XP95"], "primary_blend": "XP95", "blends_verified": True},
           {"id": "c", "source": "OpenStreetMap", "available_blends": ["E10", "E20"], "primary_blend": "E20", "blends_verified": True},
           {"id": "d", "available_blends": ["E10"], "primary_blend": "E10"}]
    assert F.refresh_blends(old, ["E20"]) == 2
    assert old[0]["available_blends"] == ["E20"] and old[1]["available_blends"] == ["E20", "XP95"]
    assert old[0]["primary_blend"] == "E20" and old[1]["primary_blend"] == "XP95"
    assert old[2]["available_blends"] == ["E10", "E20"] and old[3]["available_blends"] == ["E10"]
    assert by["osm-node-1"]["blends_verified"] and by["osm-node-1"]["primary_blend"] == "XP95"   # premium is highlighted over E20
    assert by["osm-way-2"]["brand"] == "BPCL" and by["osm-way-2"]["price_per_litre"] == 104.9 and by["osm-way-2"]["blends_verified"]
    assert by["osm-node-4"]["name"] == "Fuel station" and not by["osm-node-4"]["blends_verified"] and by["osm-node-4"]["blends_assumed"]
    st_default, _ = F.build(els, ["E20"], 104.0, {})
    assert [s for s in st_default if s["id"] == "osm-node-4"][0]["available_blends"] == ["E20"]
    assert by["osm-node-6"]["brand"] == "HPCL" and by["osm-node-6"]["price_source"] == "estimate"
    for s in stations:
        S.apply_reports(s, [])                                    # every generated record must work with the API logic

def test_db_roundtrip_and_duplicate_guard():
    p = os.path.join(tempfile.mkdtemp(), "t.db"); db.init_db(p)
    assert db.count_reports(p) == 0
    db.add_report(p, "st-003", "E20", True, 105.5, "abc")
    assert db.recent_duplicate(p, "st-003", "E20", "abc") and not db.recent_duplicate(p, "st-003", "E10", "abc")
    assert not db.recent_duplicate(p, "st-003", "E20", None)
    rows = db.list_reports(p, "st-003"); assert len(rows) == 1 and "client_id" not in rows[0]

if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"): fn(); n += 1; print("ok  ", name)
    print(f"\n{n} tests passed")
