"""iter157: Smart Inbox travel import -> structured booking fields (flight/hotel/car).
Uses real LLM (gpt-5.4) -> long timeouts. Cleans up drafts/bookings it creates (by id).
"""
import os
import pathlib
import pytest
import requests

BASE_URL = os.environ.get("EXPO_PUBLIC_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
FIX = pathlib.Path(__file__).parent / "fixtures"
EMAIL, PASSWORD = "demo@cheerplanner.app", "CheerDemo2026!"
STATE = {"drafts": [], "bookings": []}


@pytest.fixture(scope="module")
def h():
    r = requests.post(f"{API}/auth/login", json={"email": EMAIL, "password": PASSWORD}, timeout=30)
    if r.status_code != 200:
        pytest.skip(f"login failed {r.status_code}")
    hd = {"Authorization": f"Bearer {r.json()['access_token']}", "Content-Type": "application/json"}
    yield hd
    for bid in STATE["bookings"]:
        requests.delete(f"{API}/bookings/{bid}", headers=hd, timeout=20)
    for did in STATE["drafts"]:
        requests.delete(f"{API}/inbox/drafts/{did}", headers=hd, timeout=20)


def _parse(h, name):
    text = (FIX / name).read_text()
    r = requests.post(f"{API}/inbox/parse", json={"text": text, "source": "paste"}, headers=h, timeout=180)
    assert r.status_code == 200, r.text
    drafts = r.json()
    STATE["drafts"].extend(d["id"] for d in drafts)
    return drafts


@pytest.fixture(scope="module")
def sw(h):
    return _parse(h, "southwest_itinerary.txt")


@pytest.fixture(scope="module")
def hc(h):
    return _parse(h, "hotel_car_itinerary.txt")


# --- Southwest flight parse ---
class TestSouthwestParse:
    def test_single_booking_no_payment(self, sw):
        kinds = [(d["kind"], (d.get("data") or {}).get("type")) for d in sw]
        print("SW drafts:", kinds)
        assert len(sw) == 1, kinds
        assert sw[0]["kind"] == "booking" and sw[0]["data"]["type"] == "flight"

    def test_top_fields(self, sw):
        d = sw[0]["data"]
        print("SW data:", {k: d.get(k) for k in ("provider", "confirmation", "cost", "notes", "fare")})
        assert "southwest" in (d.get("provider") or "").lower()
        assert d.get("confirmation") == "8KQ2ZP"
        assert abs(float(d.get("cost") or 0) - 524.7) < 0.01

    def test_segments(self, sw):
        segs = sw[0]["data"].get("segments") or []
        print("SW segs:", segs)
        assert len(segs) == 2
        o = next(s for s in segs if s["direction"] == "outbound")
        r = next(s for s in segs if s["direction"] == "return")
        assert "1427" in o["flight_number"] and o["depart_airport"] == "BWI" and o["arrive_airport"] == "MCO"
        assert o["depart_time"].startswith("2026-02-20T06:05") and o["arrive_time"].startswith("2026-02-20T08:30")
        assert "2210" in r["flight_number"] and r["depart_airport"] == "MCO" and r["arrive_airport"] == "BWI"
        assert r["depart_time"].startswith("2026-02-23T16:40") and r["arrive_time"].startswith("2026-02-23T18:55")

    def test_notes_leftovers_only(self, sw):
        notes = (sw[0]["data"].get("notes") or "")
        print("SW notes:", notes)
        for bad in ("1427", "2210", "06:05", "16:40", "8KQ2ZP"):
            assert bad not in notes, f"notes repeat structured value {bad}"


# --- Hotel + car parse ---
class TestHotelCarParse:
    def test_two_bookings(self, hc):
        kinds = sorted((d.get("data") or {}).get("type") for d in hc if d["kind"] == "booking")
        print("HC drafts:", [(d["kind"], (d.get("data") or {}).get("type")) for d in hc])
        assert kinds == ["car", "hotel"]
        assert len(hc) == 2

    def test_hotel_fields(self, hc):
        d = next(x["data"] for x in hc if x["data"].get("type") == "hotel")
        print("Hotel:", d)
        assert "marriott" in d["provider"].lower() and "orlando" in d["provider"].lower()
        assert d.get("address")
        assert str(d.get("check_in")).startswith("2026-02-20") and str(d.get("check_in_time")).startswith("16:00")
        assert str(d.get("check_out")).startswith("2026-02-23") and str(d.get("check_out_time")).startswith("11:00")
        assert d.get("confirmation") == "84412907"
        assert abs(float(d["cost"]) - 689.40) < 0.01

    def test_car_fields(self, hc):
        d = next(x["data"] for x in hc if x["data"].get("type") == "car")
        print("Car:", d)
        assert "enterprise" in d["provider"].lower()
        assert "MCO" in (d.get("pickup_location") or "").upper() or "orlando" in (d.get("pickup_location") or "").lower()
        assert d.get("dropoff_location")
        assert str(d.get("pickup_at")).startswith("2026-02-20T09:00")
        assert str(d.get("dropoff_at")).startswith("2026-02-23T14:00")
        assert d.get("confirmation") == "1188042773"
        assert abs(float(d["cost"]) - 214.37) < 0.01


# --- Confirm flight with edited segments -> persisted booking ---
class TestConfirmFlight:
    def test_confirm_and_get(self, h, sw):
        comps = requests.get(f"{API}/competitions", headers=h, timeout=30).json()
        assert comps, "no competitions"
        cid = comps[0]["id"]
        draft = sw[0]
        b = dict(draft["data"])
        b.pop("vendor", None)
        segs = [dict(s) for s in b["segments"]]
        o = next(s for s in segs if s["direction"] == "outbound")
        o["flight_number"] = "9999"
        b.update(competition_id=cid, segments=segs, notes="TEST_ edited notes", confirmation="8KQ2ZP")
        r = requests.post(f"{API}/inbox/drafts/{draft['id']}/confirm",
                          json={"kind": "booking", "booking": b}, headers=h, timeout=60)
        assert r.status_code == 200, r.text
        bid = r.json()["created"]["id"]
        STATE["bookings"].append(bid)
        lst = requests.get(f"{API}/bookings", params={"competition_id": cid}, headers=h, timeout=30).json()
        bk = next(x for x in lst if x["id"] == bid)
        print("Saved:", {k: bk.get(k) for k in ("flight_number", "depart_airport", "arrive_airport", "depart_time",
                                                 "return_flight_number", "return_depart_airport", "return_arrive_airport",
                                                 "return_depart_time", "confirmation", "cost", "notes")})
        assert bk["flight_number"] == "9999"
        assert bk["depart_airport"] == "BWI" and bk["arrive_airport"] == "MCO"
        assert bk["depart_time"].startswith("2026-02-20T06:05")
        assert "2210" in bk["return_flight_number"]
        assert bk["return_depart_airport"] == "MCO" and bk["return_arrive_airport"] == "BWI"
        assert bk["return_depart_time"].startswith("2026-02-23T16:40")
        assert bk["confirmation"] == "8KQ2ZP"
        assert abs(float(bk["cost"]) - 524.7) < 0.01
        assert bk["notes"] == "TEST_ edited notes"
        assert len(bk["segments"]) == 2
