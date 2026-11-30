"""iter157 helper: verify UI-created hotel booking, then delete ONLY records created by iter157 UI tests (by id)."""
import os, requests
API = os.environ["EXPO_PUBLIC_BACKEND_URL"].rstrip("/") + "/api"
t = requests.post(f"{API}/auth/login", json={"email": "demo@cheerplanner.app", "password": "CheerDemo2026!"}, timeout=30).json()["access_token"]
H = {"Authorization": f"Bearer {t}"}
SUMMIT, SPIRIT = "ed65247b-8a37-44ef-9d1e-b15d2ae668a9", "e4cd246c-eef3-4470-885d-804b7ae06925"
HOTEL_ID, PAYMENT_ID = "8ec29897-081f-49d0-a6ac-22b379f6af87", "0338f83a-61aa-45b2-b2d5-3d4b32967301"
sp = requests.get(f"{API}/bookings", params={"competition_id": SPIRIT}, headers=H, timeout=30).json()
hb = next(b for b in sp if b["id"] == HOTEL_ID)
print("HOTEL:", {k: hb.get(k) for k in ("type", "provider", "address", "confirmation", "cost", "check_in", "check_in_time", "check_out", "check_out_time", "notes", "segments")})
su = requests.get(f"{API}/bookings", params={"competition_id": SUMMIT}, headers=H, timeout=30).json()
sw = [b["id"] for b in su if b.get("notes") == "TEST_ edited notes UI"]
print("SW UI bookings:", sw)
if os.environ.get("DO_DELETE") == "1":
    for bid in [HOTEL_ID] + sw:
        print("del booking", bid, requests.delete(f"{API}/bookings/{bid}", headers=H, timeout=30).status_code)
    print("del payment", requests.delete(f"{API}/payments/{PAYMENT_ID}", headers=H, timeout=30).status_code)
    exps = requests.get(f"{API}/expenses", headers=H, timeout=30).json()
    for e in exps:
        if "TEST_ Rhinestone" in (e.get("note") or ""):
            print("del expense", e["id"], requests.delete(f"{API}/expenses/{e['id']}", headers=H, timeout=30).status_code)
    for did in [l for f in ("/tmp/hc_ids.txt", "/tmp/reg_ids.txt") if os.path.exists(f) for l in open(f).read().split()]:
        r = requests.delete(f"{API}/inbox/drafts/{did}", headers=H, timeout=30)
        print("del draft", did, r.status_code)
    # Verify the seeded Bow expense no longer shows the $25 test payment
    for e in requests.get(f"{API}/expenses", headers=H, timeout=30).json():
        if (e.get("category") or "").lower() == "bow":
            print("BOW expense:", {k: e.get(k) for k in ("id", "amount", "paid", "amount_paid", "balance", "status", "note")})
