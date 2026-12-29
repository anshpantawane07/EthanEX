"""Tests for Features A (blend confidence + price outliers), B (safe top-up), and C (trip-cost ranking).
Run from the repo root:  python -m pytest -q
"""
import math
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["ETHANEX_DB"] = os.path.join(tempfile.mkdtemp(), "patent_test.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from fastapi.testclient import TestClient
import db
import main
import services as S

NOW = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
V = {v["id"]: v for v in main.VEHICLES}


def _rep(blend, avail, age_hours=0.0, price=None, client_id=None):
    t = (NOW - timedelta(hours=age_hours)).replace(microsecond=0).isoformat()
    r = {"blend": blend, "available": avail, "price_per_litre": price, "created_at": t}
    if client_id is not None:
        r["client_id"] = client_id
    return r


def _station(sid="s1", lat=18.5204, lng=73.8567, blends=("E20",), price=104.0,
             verified=False, assumed=True):
    return {
        "id": sid, "name": f"Station {sid}", "brand": "IOCL",
        "lat": lat, "lng": lng, "available_blends": list(blends),
        "primary_blend": blends[0], "price_per_litre": price,
        "price_source": "estimate", "last_verified": "Not verified yet",
        "verified_reports_count": 0, "blends_verified": verified, "blends_assumed": assumed,
    }


# ---------- Feature A: Blend confidence & price-outlier guard ----------
def test_confidence_priors():
    s_assumed = _station(blends=["E20"], verified=False, assumed=True)
    c = S.blend_confidence(s_assumed, [], now=NOW)
    assert c["E20"]["score"] == 0.60 and c["E20"]["label"] == "Medium"
    assert c["E20"]["reporters"] == 0 and c["E20"]["basis"] == "assumed"
    assert c["E0"]["score"] == 0.10 and c["E0"]["label"] == "Low" and c["E0"]["basis"] == "none"

    s_ver = _station(blends=["E20"], verified=True, assumed=False)
    cv = S.blend_confidence(s_ver, [], now=NOW)
    assert cv["E20"]["score"] == 0.90 and cv["E20"]["label"] == "High" and cv["E20"]["basis"] == "verified"


def test_confidence_fresh_report_new_blend():
    st = _station(blends=["E20"], verified=False, assumed=True)
    # Exact formula (CONF_VOTE_WEIGHT=2.3): prior=0.10 -> logit=-2.1972; +2.3 -> +0.1028 -> sigmoid ≈ 0.5257 (Medium)
    c1 = S.blend_confidence(st, [_rep("E0", True, age_hours=0, client_id="u1")], now=NOW)
    expected_1 = 1 / (1 + math.exp(-(math.log(0.10 / 0.90) + 2.3)))
    assert abs(c1["E0"]["score"] - expected_1) < 1e-3
    assert c1["E0"]["score"] >= 0.50 and c1["E0"]["label"] == "Medium"
    assert c1["E0"]["reporters"] == 1 and c1["E0"]["basis"] == "reports"

    # Two independent fresh reports push unlisted E0 to High (>= 0.80)
    c2 = S.blend_confidence(st, [
        _rep("E0", True, age_hours=0, client_id="u1"),
        _rep("E0", True, age_hours=0, client_id="u2"),
    ], now=NOW)
    assert c2["E0"]["score"] >= 0.80 and c2["E0"]["label"] == "High" and c2["E0"]["reporters"] == 2

    # One fresh report on assumed listed E20 (0.60) pushes it above 0.80 (High)
    c_listed = S.blend_confidence(st, [_rep("E20", True, age_hours=0, client_id="u1")], now=NOW)
    assert c_listed["E20"]["score"] > 0.80 and c_listed["E20"]["label"] == "High"


def test_confidence_repeat_reporter_counts_once():
    st = _station(blends=["E20"], verified=False, assumed=True)
    once = S.blend_confidence(st, [_rep("E0", True, age_hours=0, client_id="same")], now=NOW)
    thrice = S.blend_confidence(st, [
        _rep("E0", True, age_hours=0, client_id="same"),
        _rep("E0", True, age_hours=1, client_id="same"),
        _rep("E0", True, age_hours=2, client_id="same"),
    ], now=NOW)
    assert thrice["E0"]["reporters"] == 1
    assert thrice["E0"]["score"] == once["E0"]["score"]

    # Anonymous reports (no client_id) count separately
    anon = S.blend_confidence(st, [
        _rep("E0", True, age_hours=0, client_id=None),
        _rep("E0", True, age_hours=0, client_id=None),
    ], now=NOW)
    assert anon["E0"]["reporters"] == 2 and anon["E0"]["score"] > once["E0"]["score"]


def test_confidence_time_decay_and_7day_cutoff():
    st = _station(blends=["E20"], verified=False, assumed=True)
    base_logit = math.log(0.60 / 0.40)
    fresh = S.blend_confidence(st, [_rep("E20", True, age_hours=0, client_id="u1")], now=NOW)["E20"]["score"]
    d3 = S.blend_confidence(st, [_rep("E20", True, age_hours=72, client_id="u1")], now=NOW)["E20"]["score"]
    delta_fresh = math.log(fresh / (1 - fresh)) - base_logit
    delta_3d = math.log(d3 / (1 - d3)) - base_logit
    assert abs(delta_3d - delta_fresh * 0.5) < 0.02

    # 7+ days old ignored completely
    old = S.blend_confidence(st, [_rep("E20", False, age_hours=24 * 7 + 1, client_id="u1")], now=NOW)["E20"]
    assert old["score"] == 0.60 and old["reporters"] == 0 and old["basis"] == "assumed"


def test_confidence_logit_clamp():
    st = _station(blends=["E20"], verified=True, assumed=False)
    many_yes = [_rep("E20", True, age_hours=0, client_id=f"u{i}") for i in range(20)]
    many_no = [_rep("E20", False, age_hours=0, client_id=f"d{i}") for i in range(20)]
    hi = S.blend_confidence(st, many_yes, now=NOW)["E20"]["score"]
    lo = S.blend_confidence(st, many_no, now=NOW)["E20"]["score"]
    assert hi == round(1 / (1 + math.exp(-6.0)), 4) and hi < 1.0
    assert lo == round(1 / (1 + math.exp(6.0)), 4) and lo > 0.0


def test_price_outlier_filter():
    stations = [_station(sid=f"p{i}", price=104.0) for i in range(10)]
    med, mad = S.price_stats(stations)
    assert med == 104.0 and mad == 0.0
    assert S.is_price_outlier(250.0, med, mad) is True
    assert S.is_price_outlier(106.0, med, mad) is False

    # Rs 250 ignored; price remains 104.0 and ignored_price_reports == 1
    out_bad = S.apply_reports(stations[0], [_rep("E20", True, age_hours=1, price=250.0, client_id="x")],
                              now=NOW, price_median=med, price_mad=mad)
    assert out_bad["price_per_litre"] == 104.0 and out_bad["ignored_price_reports"] == 1

    # Rs 106 accepted
    out_ok = S.apply_reports(stations[0], [_rep("E20", True, age_hours=1, price=106.0, client_id="y")],
                             now=NOW, price_median=med, price_mad=mad)
    assert out_ok["price_per_litre"] == 106.0 and out_ok["ignored_price_reports"] == 0


def test_db_with_client_and_api_never_leaks_client_id():
    p = os.path.join(tempfile.mkdtemp(), "c.db")
    db.init_db(p)
    db.add_report(p, "s1", "E20", True, 105.0, "secret-client-xyz")
    assert "client_id" not in db.list_reports(p, "s1")[0]
    assert db.list_reports(p, "s1", with_client=True)[0]["client_id"] == "secret-client-xyz"

    # API test
    c = TestClient(main.app)
    sid = main.STATIONS[0]["id"]
    c.post(f"/api/stations/{sid}/reports",
           json={"blend": "E20", "available": True, "price_per_litre": 105.0, "client_id": "secret-api-id"})
    all_st = c.get("/api/stations").text
    one_st = c.get(f"/api/stations/{sid}").text
    reps = c.get(f"/api/stations/{sid}/reports").text
    assert "secret-api-id" not in all_st and "client_id" not in all_st
    assert "secret-api-id" not in one_st and "client_id" not in one_st
    assert "secret-api-id" not in reps and "client_id" not in reps
    assert "blend_confidence" in c.get(f"/api/stations/{sid}").json()
    assert "ignored_price_reports" in c.get(f"/api/stations/{sid}").json()


# ---------- Feature B: Safe top-up calculator ----------
def test_safe_topup_hand_checked_cases():
    e10_veh = V["honda-activa-bs6p1"]      # max_ethanol_pct = 10
    e20_veh = V["hyundai-creta-bs6p2"]     # max_ethanol_pct = 20

    # V1=4 L at E10, E_max=10 -> adding E20 gives 0 L safe
    r1 = S.safe_topup(e10_veh, v_current=4, e_current=10, capacity=12)
    assert r1["blends"]["E20"]["max_safe_litres"] == 0.0
    assert r1["blends"]["E20"]["limited_by"] == "ethanol limit"
    assert r1["blends"]["E10"]["max_safe_litres"] == 8.0
    assert r1["blends"]["E10"]["limited_by"] == "tank space"

    # V1=6 L at 0%, E_max=10, Ef=20, cap=12 -> V2 = 6*(10-0)/(20-10) = 6.0
    r2 = S.safe_topup(e10_veh, v_current=6, e_current=0, capacity=12)
    assert r2["blends"]["E20"]["max_safe_litres"] == 6.0
    assert S.dilution(6, 0, r2["blends"]["E20"]["max_safe_litres"], 20)["resulting_ethanol_pct"] == 10.0

    # Ethanol-limited strictly below free space: V1=3 L at 0%, E_max=10, cap=12 -> V2=3.0 L < 9 free
    r3 = S.safe_topup(e10_veh, v_current=3, e_current=0, capacity=12)
    assert r3["blends"]["E20"]["max_safe_litres"] == 3.0
    assert r3["blends"]["E20"]["limited_by"] == "ethanol limit"
    assert r3["blends"]["E20"]["safe_if_filled"] is False
    assert S.dilution(3, 0, 3.0, 20)["resulting_ethanol_pct"] <= 10.0

    # E20-rated vehicle fills all free space on every blend
    r4 = S.safe_topup(e20_veh, v_current=5, e_current=10, capacity=45)
    for b in ("E0", "E10", "E20"):
        assert r4["blends"][b]["max_safe_litres"] == 40.0
        assert r4["blends"][b]["limited_by"] == "tank space"
        assert r4["blends"][b]["safe_if_filled"] is True

    # Over-limit tank: V1=4 L at E20, E_max=10, cap=12 -> E0 correction = 4*(20-10)/(10-0) = 4.0 L
    r5 = S.safe_topup(e10_veh, v_current=4, e_current=20, capacity=12)
    assert r5["already_over_limit"] is True
    assert r5["blends"]["E20"]["max_safe_litres"] == 0.0
    assert r5["blends"]["E0"]["litres_to_correct"] == 4.0
    assert r5["litres_to_correct"]["E0"] == 4.0
    assert S.dilution(4, 20, 4.0, 0)["resulting_ethanol_pct"] <= 10.0

    # Not enough room to correct: V1=10 L at E20, cap=12 -> need 10 L E0 > 2 L free
    r6 = S.safe_topup(e10_veh, v_current=10, e_current=20, capacity=12)
    assert r6["litres_to_correct"]["E0"] is None


def test_safe_topup_api_status_codes():
    c = TestClient(main.app)
    ok = c.post("/api/safe-topup", json={"vehicle_id": "honda-activa-bs6p1", "v_current": 6, "e_current": 0, "tank_capacity": 12})
    assert ok.status_code == 200 and ok.json()["blends"]["E20"]["max_safe_litres"] == 6.0
    assert c.post("/api/safe-topup", json={"vehicle_id": "honda-activa-bs6p1", "v_current": 15, "e_current": 0, "tank_capacity": 12}).status_code == 400
    assert c.post("/api/safe-topup", json={"vehicle_id": "unknown-xyz", "v_current": 2, "e_current": 10, "tank_capacity": 12}).status_code == 404
    assert c.post("/api/safe-topup", json={"vehicle_id": "honda-activa-bs6p1", "v_current": "bad", "e_current": 10, "tank_capacity": 12}).status_code == 422


# ---------- Feature C: True trip-cost pump ranking ----------
def test_rank_pumps_logic():
    veh = V["hyundai-creta-bs6p2"]     # max E20, base mileage ~16-18 km/L
    user_lat, user_lng = 18.5204, 73.8567

    # Same price: closer beats farther
    near = _station("near", lat=18.525, lng=73.8567, blends=["E20"], price=104.0)
    far = _station("far", lat=18.560, lng=73.8567, blends=["E20"], price=104.0)
    r_same = S.rank_pumps([far, near], veh, user_lat, user_lng, fill_litres=5, base_mileage=16)
    assert r_same["best_id"] == "near"

    # Cheaper pump ~15 km away loses to slightly dearer nearby pump for 5 L fill
    cheap_far = _station("cheap_far", lat=18.655, lng=73.8567, blends=["E20"], price=100.0)  # ~15 km north
    dearer_near = _station("dearer_near", lat=18.525, lng=73.8567, blends=["E20"], price=105.0)
    r_det = S.rank_pumps([cheap_far, dearer_near], veh, user_lat, user_lng, fill_litres=5, base_mileage=16)
    assert r_det["best_id"] == "dearer_near"
    assert r_det["cheapest_sticker_id"] == "cheap_far"
    assert r_det["saving_vs_cheapest_sticker_per_100km"] > 0

    # E10-rated vehicle with all-E20 pumps -> empty list & skipped == count
    e10_veh = V["honda-activa-bs6p1"]
    r_none = S.rank_pumps([near, far], e10_veh, user_lat, user_lng, fill_litres=5)
    assert r_none["results"] == [] and r_none["pumps_skipped_unsuitable"] == 2

    # Unreachable pump (useful_km <= 0) dropped
    very_far = _station("very_far", lat=19.5204, lng=73.8567, blends=["E20"], price=90.0)
    r_drop = S.rank_pumps([very_far, near], veh, user_lat, user_lng, fill_litres=1, base_mileage=16)
    assert [x["id"] for x in r_drop["results"]] == ["near"]
    assert r_drop["pumps_skipped_unreachable"] == 1


def test_anonymous_report_rate_limited():
    c = TestClient(main.app)
    sid = main.STATIONS[1]["id"]
    r1 = c.post(f"/api/stations/{sid}/reports", json={"blend": "E10", "available": False},
                headers={"user-agent": "spam-bot-1"})
    r2 = c.post(f"/api/stations/{sid}/reports", json={"blend": "E10", "available": False},
                headers={"user-agent": "spam-bot-1"})
    assert r1.status_code == 201 and r2.status_code == 429


def test_rank_pumps_api_status_codes():
    c = TestClient(main.app)
    ok = c.post("/api/rank-pumps", json={"vehicle_id": "hyundai-creta-bs6p2", "lat": 18.5204, "lng": 73.8567, "fill_litres": 5, "limit": 5})
    assert ok.status_code == 200
    body = ok.json()
    assert len(body["results"]) == 5 and body["best_id"] == body["results"][0]["id"]
    assert "blend_confidence" in body["results"][0]
    assert c.post("/api/rank-pumps", json={"vehicle_id": "nope", "lat": 18.5, "lng": 73.8, "fill_litres": 5}).status_code == 404
    assert c.post("/api/rank-pumps", json={"vehicle_id": "hyundai-creta-bs6p2", "lat": 18.5, "lng": 73.8, "fill_litres": -2}).status_code == 422
