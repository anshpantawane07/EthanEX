"""HTTP tests using FastAPI's TestClient.  Run from the project root:  pytest -q
(needs:  pip install -r requirements-dev.txt)
These tests read whatever is in backend/data, so they work with the sample stations AND your real OpenStreetMap stations."""
import os, sys, tempfile
from pathlib import Path
os.environ["ETHANEX_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")     # throw-away database
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from fastapi.testclient import TestClient
import main

c = TestClient(main.app)
N_ST, N_VE = len(main.STATIONS), len(main.VEHICLES)

def test_health_and_blends():
    h = c.get("/api/health").json()
    assert h["stations"] == N_ST and h["vehicles"] == N_VE
    assert [b["id"] for b in c.get("/api/blends").json()] == ["E0", "E10", "E20", "XP95"]

def test_stations_filters():
    assert len(c.get("/api/stations").json()) == N_ST
    want = sum("E20" in s["available_blends"] for s in main.STATIONS)
    assert len(c.get("/api/stations?blend=E20").json()) == want
    assert len(c.get("/api/stations?blend=e20").json()) == want
    near = c.get("/api/stations?lat=18.5204&lng=73.8567&sort=distance").json()
    assert near[0]["distance_km"] <= near[-1]["distance_km"]
    assert c.get("/api/stations?lat=18.5").status_code == 400
    assert c.get("/api/stations?sort=distance").status_code == 400
    prices = [s["price_per_litre"] for s in c.get("/api/stations?sort=price").json()]
    assert prices == sorted(prices)

def test_station_404():
    assert c.get("/api/stations/nope").status_code == 404

def test_vehicles_filters():
    assert len(c.get("/api/vehicles").json()) == N_VE
    bikes = c.get("/api/vehicles?type=bike").json()
    assert bikes and all(v["type"] == "Two-Wheeler" for v in bikes)
    assert any(v["model"] == "Creta" for v in c.get("/api/vehicles?q=creta").json())
    assert all("Activa" in v["name"] for v in c.get("/api/vehicles?q=activa 2021").json())
    assert c.get("/api/vehicles/hero-splendor-plus-bs4").json()["brand"] == "Hero"
    assert c.get("/api/vehicles/nope").status_code == 404

def test_compatibility():
    r = c.post("/api/check-compatibility", json={"vehicle_id": "hero-splendor-plus-bs4", "target_blend": 20}).json()
    assert r["status"] == "INCOMPATIBLE" and len(r["at_risk_parts"]) == 3 and r["official_note"]
    r2 = c.post("/api/check-compatibility", json={"vehicle_id": "hyundai-creta-bs6p2", "target_blend": 20}).json()
    assert r2["status"] == "SAFE" and r2["official_note"] is None
    assert c.post("/api/check-compatibility", json={"vehicle_id": "x", "target_blend": 20}).status_code == 404
    assert c.post("/api/check-compatibility", json={"vehicle_id": "hero-splendor-plus-bs4", "target_blend": 500}).status_code == 422

def test_calculators():
    r = c.post("/api/calculate-true-cost", json={"pump_price": 105, "base_mileage": 50, "ethanol_pct": 20}).json()
    assert r["actual_mileage"] == 46.7 and r["extra_cost_per_100km_vs_e0"] == 14.84
    d = c.post("/api/calculate-dilution", json={"v_current": 2, "e_current": 10, "v_added": 5, "e_added": 20}).json()
    assert d["resulting_ethanol_pct"] == 17.14
    assert c.post("/api/calculate-dilution", json={"v_current": 0, "e_current": 0, "v_added": 0, "e_added": 0}).status_code == 400
    assert c.post("/api/calculate-true-cost", json={"pump_price": -1, "base_mileage": 50, "ethanol_pct": 20}).status_code == 422

def test_reports_flow():
    st = next(s for s in main.STATIONS if len(s["available_blends"]) < 4); sid = st["id"]   # a pump missing at least one blend
    new_blend = next(b for b in ("E0", "E10", "E20", "XP95") if b not in st["available_blends"])
    before = c.get(f"/api/stations/{sid}").json()
    r = c.post(f"/api/stations/{sid}/reports", json={"blend": new_blend, "available": True, "price_per_litre": 105.5, "client_id": "tester"})
    assert r.status_code == 201
    after = r.json()
    assert new_blend in after["available_blends"] and after["price_per_litre"] == 105.5
    assert after["verified_reports_count"] == before["verified_reports_count"] + 1
    assert c.post(f"/api/stations/{sid}/reports", json={"blend": new_blend, "available": True, "client_id": "tester"}).status_code == 429
    assert c.post(f"/api/stations/{sid}/reports", json={"blend": "E85", "available": True}).status_code == 422
    assert c.post(f"/api/stations/{sid}/reports", json={"blend": "E10", "available": True, "price_per_litre": 5}).status_code == 422
    rows = c.get(f"/api/stations/{sid}/reports").json()
    assert len(rows) == 1 and "client_id" not in rows[0]

def test_frontend_served():
    assert c.get("/app/").status_code == 200
    assert c.get("/", follow_redirects=False).status_code in (302, 307)
