# Helper for iter158 UI test: setup / inspect / cleanup ZZTEST data for partial payment/fundraiser apply fix
import json
import os
import sys
import requests

BASE = os.environ["EXPO_PUBLIC_BACKEND_URL"].rstrip("/") + "/api"
STATE = "/tmp/iter158_state.json"


def login():
    r = requests.post(f"{BASE}/auth/login", json={"email": "demo@cheerplanner.app", "password": "CheerDemo2026!"})
    r.raise_for_status()
    d = r.json()
    tok = d.get("token") or d.get("access_token")
    return {"Authorization": f"Bearer {tok}"}


def setup():
    h = login()
    ath = requests.get(f"{BASE}/athletes", headers=h).json()
    a = ath[0]
    state = {"athlete_id": a["id"], "athlete_name": a["name"], "athletes": [x["id"] for x in ath], "expenses": [], "fundraisers": []}
    pays_before = [p["id"] for p in requests.get(f"{BASE}/payments", headers=h).json()]
    state["payments_before"] = pays_before
    for note in ["ZZTEST_pay", "ZZTEST_fund", "ZZTEST_fund_b", "ZZTEST_sheet"]:
        r = requests.post(f"{BASE}/expenses", headers=h, json={
            "athlete_id": a["id"], "category": "Other", "amount": 100.0 if note != "ZZTEST_fund_b" else 30.0,
            "note": note, "incurred_on": "2026-11-01"})
        r.raise_for_status()
        d = r.json(); d = d[0] if isinstance(d, list) else d
        state["expenses"].append({"id": d["id"], "note": note})
    r = requests.post(f"{BASE}/fundraisers", headers=h, json={"name": "ZZTEST Fund", "amount_raised": 200.0, "raised_on": "2026-11-01"})
    r.raise_for_status()
    state["fundraisers"].append(r.json()["id"])
    json.dump(state, open(STATE, "w"))
    print(json.dumps(state, indent=1))


def inspect():
    h = login()
    st = json.load(open(STATE))
    exps = {e["id"]: e for e in requests.get(f"{BASE}/expenses", headers=h).json()}
    for e in st["expenses"]:
        x = exps.get(e["id"])
        print(e["note"], "amount", x and x["amount"], "paid_amount", x and x.get("paid_amount"), "balance", x and x.get("balance_due"), "paid", x and x.get("paid"))
    funds = {f["id"]: f for f in requests.get(f"{BASE}/fundraisers", headers=h).json()}
    for fid in st["fundraisers"]:
        f = funds.get(fid)
        print("fund", fid, "raised", f and f.get("amount_raised"), "applied", f and f.get("applied_amount"), "available", f and f.get("available"))
    pays = requests.get(f"{BASE}/payments", headers=h).json()
    new = [p for p in pays if p["id"] not in st["payments_before"]]
    for p in new:
        print("NEW payment", p["id"], p["amount"], p.get("athlete_id"), p.get("applied_expense_ids"), p.get("note"))


def cleanup():
    h = login()
    st = json.load(open(STATE))
    pays = requests.get(f"{BASE}/payments", headers=h).json()
    mine = {e["id"] for e in st["expenses"]}
    for p in pays:
        touched = set(p.get("applied_expense_ids") or []) | {a.get("expense_id") for a in (p.get("allocations") or [])}
        if p["id"] not in st["payments_before"] and (touched & mine or "ZZTEST" in (p.get("note") or "")):
            print("del payment", p["id"], requests.delete(f"{BASE}/payments/{p['id']}", headers=h).status_code)
    for e in st["expenses"]:
        print("del exp", e["id"], requests.delete(f"{BASE}/expenses/{e['id']}", headers=h).status_code)
    for fid in st["fundraisers"]:
        print("del fund", fid, requests.delete(f"{BASE}/fundraisers/{fid}", headers=h).status_code)


if __name__ == "__main__":
    {"setup": setup, "inspect": inspect, "cleanup": cleanup}[sys.argv[1]]()
