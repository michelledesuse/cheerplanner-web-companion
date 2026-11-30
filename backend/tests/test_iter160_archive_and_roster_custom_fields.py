"""iter160: Athlete + roster archive (keep/exclude balance), restore, and roster
import template/commit with user custom roster columns.
All test data prefixed ZZTEST and deleted by id at teardown.
"""
import io
import os
import csv
import json
import pytest
import requests

BASE_URL = os.environ.get("EXPO_PUBLIC_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
EMAIL, PASSWORD = "demo@cheerplanner.app", "CheerDemo2026!"
S = {"athletes": [], "expenses": [], "payments": [], "roster": [], "columns": [], "trackers": []}


@pytest.fixture(scope="module")
def h():
    r = requests.post(f"{API}/auth/login", json={"email": EMAIL, "password": PASSWORD}, timeout=30)
    if r.status_code != 200:
        pytest.skip(f"login failed {r.status_code}")
    hd = {"Authorization": f"Bearer {r.json()['access_token']}", "Content-Type": "application/json"}
    yield hd
    for i in S["payments"]:
        requests.delete(f"{API}/payments/{i}", headers=hd, timeout=20)
    for i in S["expenses"]:
        requests.delete(f"{API}/expenses/{i}", headers=hd, timeout=20)
    for i in S["athletes"]:
        requests.delete(f"{API}/athletes/{i}", headers=hd, timeout=20)
    for i in S["trackers"]:
        requests.delete(f"{API}/team/payments/{i}", headers=hd, timeout=20)
    for i in S["roster"]:
        requests.delete(f"{API}/roster/{i}", headers=hd, timeout=20)
    for i in S["columns"]:
        requests.delete(f"{API}/roster/columns/{i}", headers=hd, timeout=20)


def dash(h):
    r = requests.get(f"{API}/dashboard", headers=h, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()


def ids(h, path, **params):
    r = requests.get(f"{API}{path}", headers=h, params=params, timeout=30)
    assert r.status_code == 200, r.text
    return [x["id"] for x in r.json()]


# ---------------- Family athlete archive ----------------
class TestAthleteArchive:
    def test_setup(self, h):
        r = requests.post(f"{API}/athletes", json={"name": "ZZTEST Archive Kid"}, headers=h, timeout=20)
        assert r.status_code == 200, r.text
        S["aid"] = r.json()["id"]; S["athletes"].append(S["aid"])
        r = requests.post(f"{API}/expenses", json={"athlete_id": S["aid"], "category": "Tuition", "amount": 123.45,
                                                   "incurred_on": "2026-11-01", "due_date": "2026-11-20", "note": "ZZTEST"},
                          headers=h, timeout=20)
        assert r.status_code == 200, r.text
        body = r.json()
        S["eid"] = (body[0] if isinstance(body, list) else body)["id"]; S["expenses"].append(S["eid"])
        r = requests.post(f"{API}/payments", json={"athlete_id": S["aid"], "amount": 20, "paid_on": "2026-11-02",
                                                   "note": "ZZTEST"}, headers=h, timeout=20)
        assert r.status_code == 200, r.text
        S["pid"] = r.json()["id"]; S["payments"].append(S["pid"])
        S["d0"] = dash(h)

    def test_archive_exclude_balance(self, h):
        r = requests.post(f"{API}/athletes/{S['aid']}/archive", json={"keep_balance": False}, headers=h, timeout=20)
        assert r.status_code == 200, r.text
        assert r.json().get("archived") is True and r.json().get("archive_keep_balance") is False
        assert S["aid"] not in ids(h, "/athletes")
        assert S["aid"] in ids(h, "/athletes", archived="only")
        assert S["aid"] in ids(h, "/athletes", archived="all")
        assert S["aid"] not in ids(h, "/athletes", archived="billable")
        assert S["eid"] not in ids(h, "/expenses")
        assert S["eid"] in ids(h, "/expenses", athlete_id=S["aid"])
        assert S["pid"] not in ids(h, "/payments")
        assert S["pid"] in ids(h, "/payments", athlete_id=S["aid"])
        d1 = dash(h)
        d0 = S["d0"]
        assert d1["athletes_count"] == d0["athletes_count"] - 1
        assert round(d0["total_expenses_ytd"] - d1["total_expenses_ytd"], 2) == 123.45
        assert round(d0["unpaid_expense_balance"] - d1["unpaid_expense_balance"], 2) in (103.45, 123.45)
        rem = requests.get(f"{API}/reminders", headers=h, timeout=30)
        assert rem.status_code == 200
        assert S["eid"] not in rem.text

    def test_restore(self, h):
        r = requests.post(f"{API}/athletes/{S['aid']}/restore", headers=h, timeout=20)
        assert r.status_code == 200, r.text
        assert r.json().get("archived") is False
        assert S["aid"] in ids(h, "/athletes")
        assert S["eid"] in ids(h, "/expenses")
        assert S["pid"] in ids(h, "/payments")
        d = dash(h)
        assert d["athletes_count"] == S["d0"]["athletes_count"]
        assert d["total_expenses_ytd"] == S["d0"]["total_expenses_ytd"]
        assert d["unpaid_expense_balance"] == S["d0"]["unpaid_expense_balance"]

    def test_archive_keep_balance(self, h):
        r = requests.post(f"{API}/athletes/{S['aid']}/archive", json={"keep_balance": True}, headers=h, timeout=20)
        assert r.status_code == 200, r.text
        assert S["aid"] not in ids(h, "/athletes")
        assert S["aid"] in ids(h, "/athletes", archived="billable")
        assert S["eid"] in ids(h, "/expenses")
        assert S["pid"] in ids(h, "/payments")
        d = dash(h)
        assert d["athletes_count"] == S["d0"]["athletes_count"] - 1
        assert d["total_expenses_ytd"] == S["d0"]["total_expenses_ytd"]
        assert d["unpaid_expense_balance"] == S["d0"]["unpaid_expense_balance"]

    def test_archive_404(self, h):
        r = requests.post(f"{API}/athletes/nope-xyz/archive", json={"keep_balance": True}, headers=h, timeout=20)
        assert r.status_code == 404
        r = requests.post(f"{API}/athletes/nope-xyz/restore", headers=h, timeout=20)
        assert r.status_code == 404


# ---------------- Roster archive ----------------
class TestRosterArchive:
    def test_setup(self, h):
        r = requests.post(f"{API}/roster", json={"first_name": "ZZTEST", "last_name": "Rosterkid", "role": "athlete",
                                                 "parent_phone": "+15555550142"}, headers=h, timeout=20)
        assert r.status_code == 200, r.text
        S["rid"] = r.json()["id"]; S["roster"].append(S["rid"])
        r = requests.post(f"{API}/team/payments", json={"name": "ZZTEST Tracker", "amount": 50}, headers=h, timeout=20)
        assert r.status_code == 200, r.text
        S["tid"] = r.json()["id"]; S["trackers"].append(S["tid"])
        r = requests.get(f"{API}/team/payments/{S['tid']}", headers=h, timeout=20)
        S["total0"] = r.json()["summary"]["member_total"]
        chat = requests.get(f"{API}/team/chat/athletes", headers=h, timeout=20)
        assert chat.status_code == 200, chat.text
        assert S["rid"] in [a["roster_id"] for a in chat.json()["athletes"]]
        b = requests.post(f"{API}/team/broadcast/send", json={"message": "hi", "dry_run": True, "base_url": BASE_URL,
                          "recipients": {"mode": "members", "member_ids": [S["rid"]]}}, headers=h, timeout=20)
        assert b.status_code == 200, b.text
        assert b.json()["recipient_count"] == 1

    def test_archive_exclude(self, h):
        r = requests.post(f"{API}/roster/{S['rid']}/archive", json={"keep_balance": False}, headers=h, timeout=20)
        assert r.status_code == 200, r.text
        assert r.json().get("archived") is True
        assert S["rid"] not in ids(h, "/roster")
        assert S["rid"] in ids(h, "/roster", archived="only")
        assert S["rid"] in ids(h, "/roster", archived="all")
        assert S["rid"] not in ids(h, "/roster", archived="billable")
        chat = requests.get(f"{API}/team/chat/athletes", headers=h, timeout=20)
        assert S["rid"] not in [a["roster_id"] for a in chat.json()["athletes"]]
        b = requests.post(f"{API}/team/broadcast/send", json={"message": "hi", "dry_run": True, "base_url": BASE_URL,
                          "recipients": {"mode": "members", "member_ids": [S["rid"]]}}, headers=h, timeout=20)
        assert b.json()["recipient_count"] == 0 and b.json()["no_phone_count"] == 0
        t = requests.get(f"{API}/team/payments/{S['tid']}", headers=h, timeout=20).json()
        assert t["summary"]["member_total"] == S["total0"] - 1
        lst = requests.get(f"{API}/team/payments", headers=h, timeout=20).json()
        row = next(x for x in lst if x["id"] == S["tid"])
        assert row["summary"]["member_total"] == S["total0"] - 1

    def test_restore_then_keep_balance(self, h):
        r = requests.post(f"{API}/roster/{S['rid']}/restore", headers=h, timeout=20)
        assert r.status_code == 200, r.text
        assert S["rid"] in ids(h, "/roster")
        r = requests.post(f"{API}/roster/{S['rid']}/archive", json={"keep_balance": True}, headers=h, timeout=20)
        assert r.status_code == 200
        assert S["rid"] not in ids(h, "/roster")
        assert S["rid"] in ids(h, "/roster", archived="billable")
        t = requests.get(f"{API}/team/payments/{S['tid']}", headers=h, timeout=20).json()
        assert t["summary"]["member_total"] == S["total0"]

    def test_chat_link_toggle(self, h):
        # Roster archive flips athlete_chat_links.chat_enabled; only verifiable if a link exists — check via mongo
        from pymongo import MongoClient
        from dotenv import dotenv_values
        env = dotenv_values("/app/backend/.env")
        db = MongoClient(env["MONGO_URL"])[env["DB_NAME"]]
        db.athlete_chat_links.insert_one({"roster_id": S["rid"], "household_id": "ZZTEST_hh", "chat_enabled": True,
                                          "id": "ZZTEST_link_" + S["rid"]})
        try:
            requests.post(f"{API}/roster/{S['rid']}/restore", headers=h, timeout=20)
            requests.post(f"{API}/roster/{S['rid']}/archive", json={"keep_balance": True}, headers=h, timeout=20)
            l = db.athlete_chat_links.find_one({"id": "ZZTEST_link_" + S["rid"]})
            assert l["chat_enabled"] is False and l.get("disabled_by_archive") is True
            requests.post(f"{API}/roster/{S['rid']}/restore", headers=h, timeout=20)
            l = db.athlete_chat_links.find_one({"id": "ZZTEST_link_" + S["rid"]})
            assert l["chat_enabled"] is True and "disabled_by_archive" not in l
        finally:
            db.athlete_chat_links.delete_one({"id": "ZZTEST_link_" + S["rid"]})


# ---------------- Templates + import with custom columns ----------------
class TestRosterTemplateCustom:
    def test_create_column(self, h):
        r = requests.post(f"{API}/roster/columns", json={"label": "ZZTEST Shirt Name"}, headers=h, timeout=20)
        assert r.status_code == 200, r.text
        S["cid"] = r.json()["id"]; S["columns"].append(S["cid"])

    def test_template_csv_xlsx(self, h):
        r = requests.get(f"{API}/import/template/roster", params={"fmt": "csv"}, headers=h, timeout=20)
        assert r.status_code == 200
        header = next(csv.reader(io.StringIO(r.text)))
        assert header[-1] == "ZZTEST Shirt Name", header
        r = requests.get(f"{API}/import/template/roster", params={"fmt": "xlsx"}, headers=h, timeout=20)
        assert r.status_code == 200
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(r.content))
        heads = [c.value for c in wb.worksheets[0][1]]
        assert "ZZTEST Shirt Name" in heads, heads

    def test_import_preview_commit(self, h):
        r = requests.get(f"{API}/import/template/roster", params={"fmt": "csv"}, headers=h, timeout=20)
        header = next(csv.reader(io.StringIO(r.text)))
        row = {k: "" for k in header}
        lower = {k.lower(): k for k in header}
        name_key = lower.get("name") or lower.get("athlete name") or lower.get("full name")
        if name_key:
            row[name_key] = "ZZTEST Importkid"
        else:
            row[lower.get("first name", header[0])] = "ZZTEST"
            if "last name" in lower:
                row[lower["last name"]] = "Importkid"
        if "role" in lower:
            row[lower["role"]] = "athlete"
        row["ZZTEST Shirt Name"] = "SPARKLE"
        buf = io.StringIO(); w = csv.DictWriter(buf, fieldnames=header); w.writeheader(); w.writerow(row)
        hd = {"Authorization": h["Authorization"]}
        p = requests.post(f"{API}/import/preview", headers=hd, data={"kind": "roster"},
                          files={"file": ("r.csv", buf.getvalue().encode(), "text/csv")}, timeout=30)
        assert p.status_code == 200, p.text
        rows = p.json().get("rows") or []
        assert rows and (rows[0].get("custom_raw") or {}).get("ZZTEST Shirt Name") == "SPARKLE", json.dumps(p.json())[:800]
        c = requests.post(f"{API}/import/commit", headers=h, json={"kind": "roster", "rows": rows}, timeout=30)
        assert c.status_code == 200, c.text
        r = requests.get(f"{API}/roster", headers=h, params={"archived": "all"}, timeout=20)
        mem = [m for m in r.json() if "Importkid" in (m.get("name") or "")]
        S["roster"].extend(m["id"] for m in mem)
        assert mem, "imported member not found"
        assert (mem[0].get("custom") or {}).get(S["cid"]) == "SPARKLE", mem[0].get("custom")
