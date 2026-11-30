"""iter160 UI helper: `setup` creates ZZTEST data, `cleanup` deletes it by id."""
import json, os, sys, requests
API = os.environ["EXPO_PUBLIC_BACKEND_URL"].rstrip("/") + "/api"
F = "/tmp/iter160_ui.json"
r = requests.post(f"{API}/auth/login", json={"email": "demo@cheerplanner.app", "password": "CheerDemo2026!"}, timeout=30)
h = {"Authorization": f"Bearer {r.json()['access_token']}"}
if sys.argv[1] == "setup":
    a = requests.post(f"{API}/athletes", json={"name": "ZZTEST UiKid"}, headers=h).json()
    e = requests.post(f"{API}/expenses", json={"athlete_id": a["id"], "category": "Tuition", "amount": 77,
                      "incurred_on": "2026-11-01", "note": "ZZTEST"}, headers=h).json()
    e = e[0] if isinstance(e, list) else e
    m = requests.post(f"{API}/roster", json={"first_name": "ZZTEST", "last_name": "UiRoster", "role": "athlete"}, headers=h).json()
    m2 = requests.post(f"{API}/roster", json={"first_name": "ZZTEST", "last_name": "UiDel", "role": "athlete"}, headers=h).json()
    c = requests.post(f"{API}/roster/columns", json={"label": "ZZTEST Shirt"}, headers=h).json()
    t = requests.post(f"{API}/team/payments", json={"name": "ZZTEST UiTracker", "amount": 25}, headers=h).json()
    d = {"aid": a["id"], "eid": e["id"], "rid": m["id"], "rid2": m2["id"], "cid": c["id"], "tid": t["id"]}
    json.dump(d, open(F, "w")); print(d)
else:
    d = json.load(open(F))
    print(requests.delete(f"{API}/expenses/{d['eid']}", headers=h).status_code,
          requests.delete(f"{API}/athletes/{d['aid']}", headers=h).status_code,
          requests.delete(f"{API}/roster/{d['rid']}", headers=h).status_code,
          requests.delete(f"{API}/roster/{d['rid2']}", headers=h).status_code,
          requests.delete(f"{API}/roster/columns/{d['cid']}", headers=h).status_code,
          requests.delete(f"{API}/team/payments/{d['tid']}", headers=h).status_code)
