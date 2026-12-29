"""
EthanEx backend - FastAPI server
================================
Run from the project root or the backend folder:

    pip install -r requirements.txt
    cd backend
    python -m uvicorn main:app --reload --port 8000

Then open
    http://127.0.0.1:8000/       the web app (served from ../frontend)
    http://127.0.0.1:8000/docs   interactive API documentation

Files:  main.py (routes)  services.py (maths + rules)  db.py (SQLite reports)
        data/vehicles.json, data/stations.json (sample data)
"""

import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import db
import services

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR.parent / "frontend"
DB_PATH = os.environ.get("ETHANEX_DB", str(DATA_DIR / "ethanex.db"))

# ---------------------------------------------------------------------------
# 1. App + CORS
# ---------------------------------------------------------------------------
app = FastAPI(
    title="EthanEx API",
    description="Smart Ethanol Fuel Locator & Compatibility Engine (sample data, not for real fuelling decisions)",
    version="2.0.0",
)

# While developing, any origin may call the API. When you deploy, set ETHANEX_ORIGINS to
# your site's address, e.g. "https://ethanex.yourname.repl.co", so other sites cannot use it.
_origins = [o.strip() for o in os.environ.get("ETHANEX_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])

# ---------------------------------------------------------------------------
# 2. Load the JSON data once + create the reports database
# ---------------------------------------------------------------------------
def load_json(filename: str) -> list:
    with open(DATA_DIR / filename, "r", encoding="utf-8") as f:
        return json.load(f)


# TIP: to add a vehicle or station, edit the JSON files and restart. No code changes needed.
VEHICLES: list = load_json("vehicles.json")
STATIONS: list = load_json("stations.json")
PRICE_MEDIAN, PRICE_MAD = services.price_stats(STATIONS)
db.init_db(DB_PATH)

Blend = Literal["E0", "E10", "E20", "XP95"]

# ---------------------------------------------------------------------------
# 3. Request models (Pydantic validates input; bad input gives HTTP 422)
# ---------------------------------------------------------------------------
class CompatibilityRequest(BaseModel):
    vehicle_id: str
    target_blend: float = Field(..., ge=0, le=100, description="Ethanol % e.g. 20 for E20")


class TrueCostRequest(BaseModel):
    pump_price: float = Field(..., gt=0, description="Price in Rs per litre")
    base_mileage: float = Field(..., gt=0, description="Mileage in km/L on plain petrol")
    ethanol_pct: float = Field(..., ge=0, le=100, description="Ethanol % of the fuel")


class DilutionRequest(BaseModel):
    v_current: float = Field(..., ge=0, description="Litres already in the tank")
    e_current: float = Field(..., ge=0, le=100, description="Ethanol % already in the tank")
    v_added: float = Field(..., ge=0, description="Litres being added")
    e_added: float = Field(..., ge=0, le=100, description="Ethanol % of the new fuel")


class ReportRequest(BaseModel):
    blend: Blend
    available: bool = Field(..., description="True = 'I saw this blend sold here', False = 'not sold here'")
    price_per_litre: Optional[float] = Field(None, ge=services.PRICE_MIN, le=services.PRICE_MAX)
    client_id: Optional[str] = Field(None, max_length=64, description="Random id kept by the browser, to stop spam")


class SafeTopupRequest(BaseModel):
    vehicle_id: str
    v_current: float = Field(..., description="Litres currently in the tank")
    e_current: float = Field(..., ge=0, le=100, description="Ethanol % of current fuel")
    tank_capacity: float = Field(..., gt=0, description="Total tank capacity in litres")


class RankPumpsRequest(BaseModel):
    vehicle_id: str
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    fill_litres: float = Field(5.0, gt=0, le=200)
    base_mileage: Optional[float] = Field(None, gt=0, le=200)
    limit: int = Field(10, ge=1, le=100)


# ---------------------------------------------------------------------------
# 4. Helpers
# ---------------------------------------------------------------------------
def _find(items: list, item_id: str, label: str) -> dict:
    found = next((x for x in items if x["id"] == item_id), None)
    if found is None:
        raise HTTPException(status_code=404, detail=f"{label} not found")
    return found


def _all_merged() -> list:
    """Every station merged with its reports, using ONE database query (important with hundreds of pumps)."""
    by_station: dict = {}
    for r in db.list_reports(DB_PATH, None, 20000, with_client=True):
        by_station.setdefault(r["station_id"], []).append(r)
    return [services.apply_reports(s, by_station.get(s["id"], []),
                                   price_median=PRICE_MEDIAN, price_mad=PRICE_MAD) for s in STATIONS]


def _merged_station(base: dict) -> dict:
    """Listed sample data + the crowd reports saved in the database."""
    return services.apply_reports(base, db.list_reports(DB_PATH, base["id"], with_client=True),
                                  price_median=PRICE_MEDIAN, price_mad=PRICE_MAD)


# ---------------------------------------------------------------------------
# 5. Routes
# ---------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
def root():
    if FRONTEND_DIR.exists():
        return RedirectResponse(url="/app/")
    return {"status": "ok", "message": "EthanEx API is running. See /docs"}


@app.get("/api/health")
def health():
    return {"status": "ok", "vehicles": len(VEHICLES), "stations": len(STATIONS),
            "reports": db.count_reports(DB_PATH)}


@app.get("/api/blends")
def get_blends():
    """What E10, E20 and XP95 mean (used for tooltips)."""
    return services.BLEND_INFO


# ----- stations -----
@app.get("/api/stations")
def get_stations(
    blend: Optional[str] = Query(None, description="E0, E10, E20 or XP95"),
    lat: Optional[float] = Query(None, ge=-90, le=90, description="Your latitude (adds distance_km)"),
    lng: Optional[float] = Query(None, ge=-180, le=180, description="Your longitude"),
    radius_km: Optional[float] = Query(None, gt=0, le=500, description="Only stations within this distance"),
    sort: Literal["name", "price", "distance"] = "name",
):
    """All stations, merged with crowd reports. Optional blend filter, distance and sorting."""
    if (lat is None) != (lng is None):
        raise HTTPException(status_code=400, detail="Give both lat and lng, or neither")
    if sort == "distance" and lat is None:
        raise HTTPException(status_code=400, detail="sort=distance needs lat and lng")
    if radius_km is not None and lat is None:
        raise HTTPException(status_code=400, detail="radius_km needs lat and lng")

    stations = _all_merged()
    if blend is not None:
        wanted = blend.upper()
        stations = [s for s in stations if wanted in s["available_blends"]]
    if lat is not None:
        stations = services.with_distance(stations, lat, lng, radius_km)
    key = {"name": lambda s: s["name"], "price": lambda s: s["price_per_litre"],
           "distance": lambda s: s["distance_km"]}[sort]
    return sorted(stations, key=key)


@app.get("/api/stations/{station_id}")
def get_station(station_id: str):
    return _merged_station(_find(STATIONS, station_id, "Station"))


@app.get("/api/stations/{station_id}/reports")
def get_station_reports(station_id: str, limit: int = Query(20, ge=1, le=200)):
    """Latest crowd reports for one station (reporter ids are never returned)."""
    _find(STATIONS, station_id, "Station")
    return db.list_reports(DB_PATH, station_id, limit)


_HMAC_KEY = os.environ.get("ETHANEX_SECRET", os.urandom(32).hex()).encode("utf-8")


def _effective_client_id(req_client_id: Optional[str], request: Request) -> Optional[str]:
    """Use caller's client_id when present; fall back to HMAC(IP|UA) to rate-limit anonymous spam."""
    if req_client_id and req_client_id.strip():
        return req_client_id.strip()
    host = request.client.host if request.client else ""
    ua = request.headers.get("user-agent", "")
    if not host and not ua:
        return None
    digest = hmac.new(_HMAC_KEY, f"{host}|{ua}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"anon-{digest}"


@app.post("/api/stations/{station_id}/reports", status_code=201)
def post_station_report(station_id: str, req: ReportRequest, request: Request):
    """Crowd verification: 'E20 is / is not sold at this pump', optionally with the price you paid."""
    station = _find(STATIONS, station_id, "Station")
    eff_client_id = _effective_client_id(req.client_id, request)
    if db.recent_duplicate(DB_PATH, station_id, req.blend, eff_client_id):
        raise HTTPException(status_code=429, detail="You already reported this blend here a few minutes ago")
    db.add_report(DB_PATH, station_id, req.blend, req.available, req.price_per_litre, eff_client_id)
    return _merged_station(station)


# ----- vehicles -----
@app.get("/api/vehicles")
def get_vehicles(
    type: Optional[str] = Query(None, description="bike, car, Two-Wheeler or Four-Wheeler"),
    q: Optional[str] = Query(None, description="Search words in name, brand or year"),
    brand: Optional[str] = None,
    min_ethanol: Optional[float] = Query(None, ge=0, le=100, description="Only vehicles rated for at least this E%"),
):
    return services.filter_vehicles(VEHICLES, type, q, brand, min_ethanol)


@app.get("/api/vehicles/{vehicle_id}")
def get_vehicle(vehicle_id: str):
    return _find(VEHICLES, vehicle_id, "Vehicle")


@app.post("/api/check-compatibility")
def check_compatibility(req: CompatibilityRequest):
    return services.compatibility(_find(VEHICLES, req.vehicle_id, "Vehicle"), req.target_blend)


# ----- calculators -----
@app.post("/api/calculate-true-cost")
def calculate_true_cost(req: TrueCostRequest):
    return services.true_cost(req.pump_price, req.base_mileage, req.ethanol_pct)


@app.post("/api/calculate-dilution")
def calculate_dilution(req: DilutionRequest):
    try:
        return services.dilution(req.v_current, req.e_current, req.v_added, req.e_added)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.post("/api/safe-topup")
def safe_topup(req: SafeTopupRequest):
    vehicle = _find(VEHICLES, req.vehicle_id, "Vehicle")
    try:
        return services.safe_topup(vehicle, req.v_current, req.e_current, req.tank_capacity)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.post("/api/rank-pumps")
def rank_pumps(req: RankPumpsRequest):
    vehicle = _find(VEHICLES, req.vehicle_id, "Vehicle")
    try:
        return services.rank_pumps(_all_merged(), vehicle, req.lat, req.lng,
                                   req.fill_litres, req.base_mileage, req.limit)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


# ---------------------------------------------------------------------------
# 6. Serve the web app from the same server (so one link runs everything)
# ---------------------------------------------------------------------------
if FRONTEND_DIR.exists():
    app.mount("/app", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
