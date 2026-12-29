# EthanEx: Smart Ethanol Fuel Locator & Compatibility Engine

EDI 1 project, VIT Pune. A web app for India's E10 -> E20 petrol transition:
find pumps by fuel blend, check whether a vehicle can use E20, see the true cost per km, and
simulate what happens to the ethanol percentage when you top up a tank.

> All pump and vehicle data is **sample data for a prototype**. Not for real fuelling decisions.

## Run it (Windows / Mac / Linux)

```
pip install -r requirements.txt
cd backend
python -m uvicorn main:app --reload --port 8000
```

Open http://127.0.0.1:8000/ for the app and http://127.0.0.1:8000/docs for the API explorer.
(On Windows, if `uvicorn` is "not recognised", `python -m uvicorn` / `py -m uvicorn` is the fix.)

Run the tests: `pip install -r requirements-dev.txt` then `python -m pytest -q` from the project root (**35 tests total: 15 logic, 8 API, 12 for the new features** — all passing; CI runs automatically via `.github/workflows/ci.yml`).
Logic-only tests (no server needed): `python tests/test_services.py`.

## Project layout

```
backend/
  main.py        routes, validation, serves the frontend at /app
  services.py    all maths and rules (formulas, compatibility, distance, report merging)
  db.py          SQLite storage for crowd reports (standard library only)
  data/vehicles.json, stations.json   the data (stations.json is rewritten by the OSM script)
scripts/fetch_osm_stations.py   downloads real pumps from OpenStreetMap
frontend/index.html   the whole web app (Tailwind CDN, Leaflet, vanilla JS)
tests/                logic tests + HTTP tests
```

## API

| Method | Route | What it does |
|---|---|---|
| GET | `/api/health` | counts of vehicles, stations, reports |
| GET | `/api/blends` | what E0 (ethanol-free), E10, E20, XP95 mean |
| GET | `/api/stations` | all pumps. Query: `blend`, `lat`+`lng` (adds `distance_km`), `radius_km`, `sort=name\|price\|distance` |
| GET | `/api/stations/{id}` | one pump |
| GET/POST | `/api/stations/{id}/reports` | list / add crowd reports ("E20 is sold here", optional price) |
| GET | `/api/vehicles` | all vehicles. Query: `type=bike\|car`, `q`, `brand`, `min_ethanol` |
| GET | `/api/vehicles/{id}` | one vehicle |
| POST | `/api/check-compatibility` | `{vehicle_id, target_blend}` -> SAFE / CAUTION / INCOMPATIBLE |
| POST | `/api/calculate-true-cost` | `{pump_price, base_mileage, ethanol_pct}` -> mileage, Rs/km, extra cost |
| POST | `/api/calculate-dilution` | `{v_current, e_current, v_added, e_added}` -> resulting ethanol % |
| POST | `/api/safe-topup` | `{vehicle_id, v_current, e_current, tank_capacity}` -> max safe litres per blend + correction |
| POST | `/api/rank-pumps` | `{vehicle_id, lat, lng, fill_litres, base_mileage?, limit}` -> trip-cost ranked pumps |

Errors: 404 unknown id, 400 impossible request (e.g. 0 litres total), 422 invalid input, 429 duplicate report.

## Data fields

Vehicle: `id, name, brand, model, category (Bike|Scooter|Car), type, year, years, emission_norm, fuel_system,
compliance_status, max_ethanol_pct, vulnerable_parts, base_mileage_kmpl, notes`.
Station: `id, name, brand, lat, lng, available_blends, primary_blend, price_per_litre, last_verified,
verified_reports_count` (+ `price_source`, `blends_verified`, `blends_assumed`, `source`, `distance_km` where known).

## The vehicle list (363 entries from 152 popular petrol models)

`backend/data/vehicle_models.csv` holds one row per model (brand, model, category, start year, end year, typical km/L).
`python scripts/build_vehicles.py` expands each model into one entry per emission era and writes `vehicles.json`:

| Era | Model years | Norm | Result for E20 | Max |
|---|---|---|---|---|
| A | up to 2019 | BS4 or older | INCOMPATIBLE (not advised without checks) | E10 |
| B | 2020 - 2022 | BS6 Phase 1 | CAUTION | E10 |
| C | 2023 (April) onwards | BS6 Phase 2 | SAFE | E20 |

This is a **rule-based classification by model year**, not a per-model manufacturer certificate. Years and mileage are
approximate. Electric and diesel-only vehicles are excluded. To add a vehicle, add a row to the CSV and rerun the script.

**Fuel grades in 2026 (as reported; verify before quoting):** India reached 20% blending in 2025-26 and consumers cannot choose between blends at the pump (PIB FAQ, 10 Jul 2026). E10 is no longer offered.
IOCL's XP95 premium petrol is reportedly also 20% ethanol (RTI reply). The only ethanol-free petrol is the 100-octane grades
(IOCL XP100, HPCL Power100, BPCL Speed100), sold at select pumps in select cities including Pune. So the app treats a pump as
suitable for an older (max E10) vehicle only if it sells an ethanol-free or E10 grade, and the map lights up only those pumps.
The `E0` blend means "ethanol-free". The script marks a pump E0 only if OpenStreetMap tags it `fuel:octane_100=yes` or `fuel:e0=yes`;
confirm real ones in `station_overrides.json` (`"available_blends": ["E0", "E20"]`) or through user reports.

**Official position (PIB FAQ, 10 Jul 2026):** India reached 20% blending in 2025-26 and consumers cannot choose between blends at the pump (PIB FAQ, 10 Jul 2026). Older E10-built vehicles need no retrofit, some rubber parts and gaskets may need earlier replacement, and
mileage may drop about 3-5%. The app stays conservative and shows this note next to every warning. Note that the 0.33 factor
gives a 3.3% drop from E10 to E20, consistent with the Ministry's 3-5%.

## Formulas (see `services.py`)

- energy loss = (ethanol% / 100) x 0.33
- actual mileage = base mileage x (1 - energy loss)
- cost per km = pump price / actual mileage
- final ethanol % = (V1 x E1 + V2 x E2) / (V1 + V2)

The 0.33 factor is a worst-case approximation (about 6.6% loss on E20). Published tests report roughly 1-8%.
Replacing it with measured data is a planned improvement.

## Three new features (branch: `patent-features`)

### Feature A: Blend confidence score & price-outlier guard
Attached to every station as `blend_confidence` (`{blend: {score, label, reporters, basis}}`) plus `ignored_price_reports`.
- **Prior**: `0.90` if listed and `blends_verified=true`, `0.60` if listed and assumed, `0.10` if unlisted.
- **Evidence fusion**: one vote per independent `client_id` per blend (newest report within 7 days; anonymous requests without `client_id` are HMAC-fingerprinted by IP+UA for rate limiting). Weight `+2.3` (available) / `-2.3` (not available) × `0.5^(age_days / 3)`, so one fresh eyewitness report pushes an unlisted blend to `Medium` (`≈ 0.53`). Logit clamped to `±6`, passed through `sigmoid`. Labels: `High >= 0.80`, `Medium >= 0.50`, else `Low`.
- **Price outlier check (E10/E20)**: ignores a reported price when `|0.6745 * (x - median) / max(MAD, 2)| > 3.5`, where `median` and `MAD` come from all listed station prices.
- `client_id` is never returned in any API response (`db.list_reports(..., with_client=True)` is internal only).

```bash
curl http://127.0.0.1:8000/api/stations/osm-node-1152599574
```

### Feature B: Safe top-up calculator (`POST /api/safe-topup`)
Inverse dilution bounded by the vehicle's `max_ethanol_pct` (`E_max`) and tank free space:
- `V2 <= V1 * (E_max - E1) / (Ef - E_max)` when `Ef > E_max` (floored to 0.01 L so `dilution()` stays `<= E_max`).
- When already over `E_max`, `litres_to_correct = V1 * (E1 - E_max) / (E_max - Ef)` (or `null` if it does not fit).

```bash
curl -X POST http://127.0.0.1:8000/api/safe-topup \
  -H "Content-Type: application/json" \
  -d '{"vehicle_id":"honda-activa-bs6p1","v_current":6,"e_current":0,"tank_capacity":12}'
```

### Feature C: True trip-cost pump ranking (`POST /api/rank-pumps`)
Ranks suitable pumps by cost per useful km after subtracting round-trip detour distance:
- `detour_km = 2 * 1.3 * haversine_km(user, pump)`
- `M_blend = base_mileage * (1 - (E / 100) * 0.33)`
- `useful_km = fill_litres * M_blend - detour_km`
- `effective_cost_per_km = fill_litres * price / useful_km`

```bash
curl -X POST http://127.0.0.1:8000/api/rank-pumps \
  -H "Content-Type: application/json" \
  -d '{"vehicle_id":"hyundai-creta-bs6p2","lat":18.5204,"lng":73.8567,"fill_litres":5,"limit":5}'
```

**Honest limits**: single `0.33` energy-loss constant (not vehicle-specific; the Cost tab includes a local fill-up calibration log), all listed Pune station prices are currently `Rs 111.90/L` indicative estimates (Dec 2026) so ranking is distance-dominated until real prices are reported, blends are assumed unless verified or reported, the `1.3` road factor is a planning constant (not live routing), and Render's free-tier SQLite resets on redeploy (use Postgres via a hosted DB for persistence). Set `ETHANEX_SECRET` in production for stable HMAC anonymous rate-limiting.

## How crowd reports work

A report says "blend X is / is not sold at pump Y" and may include the price paid. For 7 days the newest
report per blend overrides the listed data. A browser id stops the same person repeating a report within
10 minutes. Reporter ids are never returned by the API. There is no login yet, so reports can be faked
(see the roadmap).

## Switching to real pump data

```
python scripts/fetch_osm_stations.py --base-price 104.8
```

Downloads every petrol pump in the Pune map area from OpenStreetMap and rewrites `backend/data/stations.json`
(your old sample file is kept as `stations.sample.json`). Real: location, name, brand. **Not** in OpenStreetMap:
prices and, in India, mostly ethanol blends. So each pump is marked `price_source: "estimate"` and
`blends_verified: false` unless OSM has `fuel:e10 / fuel:e20 / fuel:octane_95` tags for it. Without tags, E20 is *assumed* (`blends_assumed: true`) because India reached 20% blending in 2025-26 and consumers cannot choose between blends at the pump (PIB FAQ, 10 Jul 2026); change it with `--default-blends`.

Pumps you have checked yourself go in `backend/data/station_overrides.json`, keyed by pump id (shown in the OSM link):

```
{ "osm-node-123456789": { "available_blends": ["E10", "E20"], "price_per_litre": 104.9,
                          "last_verified": "2026-11-27 10:15", "verified_reports_count": 1 } }
```

Run the script again after editing overrides (it re-applies them). If the servers are busy, the script saves finished pieces and resumes on the next run; `python scripts/fetch_osm_stations.py --refresh-blends` re-applies the E20 assumption to an already downloaded file with no internet. Map data (c) OpenStreetMap contributors (ODbL).

## Going online (Render, free)

1. Put the project on GitHub (see the steps your assistant gave you, or `git init`, `git add .`, `git commit`, `git push`).
2. On render.com: New > Blueprint > pick the repo. Render reads `render.yaml` and deploys.
3. Open the `https://ethanex-xxxx.onrender.com` link. Check `/api/health` and `/docs`.

Free-plan limits: the service sleeps after 15 minutes without visitors and takes about a minute to wake up;
local files, including the SQLite reports database, are erased on every restart or redeploy. For a permanent
report history use a hosted database (e.g. PostgreSQL) or a paid plan with a disk.
Optionally set `ETHANEX_ORIGINS` to your site address to restrict CORS (not needed when the site and API share one address).

(Replit also works: upload the folder and press Run.)

## Roadmap

1. Verify blends and prices pump by pump (visit, call, or use reports) and keep them in `station_overrides.json`.
2. Check the vehicle eras against manufacturer E20 statements model by model and refine `vehicle_models.csv`.
3. Check the 0.33 factor against real fill-up logs; consider a per-vehicle factor.
4. Reports: login or phone verification, moderation, and a "stale" warning when no one has reported lately.
5. Move SQLite to PostgreSQL; add backups.
6. In-app routing (OpenRouteService) in place of the Google Maps link; road distance and time.
7. Tighten CORS, add rate limiting, then deploy publicly.
