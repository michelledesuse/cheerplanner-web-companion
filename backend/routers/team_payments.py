from typing import List

from fastapi import APIRouter, Depends, HTTPException

from core.db import db
from core.models import (
    PaymentTracker,
    PaymentTrackerCreate,
    PaymentTrackerUpdate,
    PaymentEntryUpdate,
    PaymentExcludeUpdate,
    TeamPaymentEntry,
    utcnow_iso,
)
from core.security import get_current_user, require_team_access
from core.helpers import (
    _team_hub_scope_user_ids as _household_user_ids,
    _hub_owner_id,
    _blocked_resource_ids,
    season_query,
    roster_season_query,
    active_season_id,
)
from core.sms import send_sms, send_bulk, is_configured, normalize_us_phone, join_links
from core.gating import assert_premium

router = APIRouter(prefix="/api/team", dependencies=[Depends(require_team_access)])


def _summary(tracker: dict, roster_total: int, excluded_in_roster: int = 0) -> dict:
    excluded = set(tracker.get("excluded_member_ids") or [])
    entries = [e for e in (tracker.get("entries") or []) if e.get("member_id") not in excluded]
    # Effective number of people required to pay (roster minus exempt).
    member_total = max(0, roster_total - excluded_in_roster)
    paid_entries = [e for e in entries if e.get("paid")]
    expected = tracker.get("amount")
    collected = 0.0
    for e in paid_entries:
        amt = e.get("amount_paid")
        if amt is None:
            amt = e.get("amount_due") if e.get("amount_due") is not None else (expected or 0)
        collected += float(amt or 0)

    unpaid_count = max(0, member_total - len(paid_entries))
    summary = {
        "paid_count": len(paid_entries),
        "member_total": member_total,
        "excluded_count": excluded_in_roster,
        "collected": round(collected, 2),
        "expected_per_person": expected,
        "unpaid_count": unpaid_count,
    }

    if expected is not None or any(e.get("amount_due") is not None for e in entries):
        exp = float(expected or 0)
        # Per-person shortfall using each member's own amount due when set — for
        # BOTH paid and unpaid entries, plus the tracker default for anyone with
        # no entry yet.
        covered = 0
        outstanding = 0.0
        expected_total = 0.0
        unpaid_entries = [e for e in entries if not e.get("paid")]
        for e in paid_entries:
            due = e.get("amount_due")
            due = float(due) if due is not None else exp
            amt = e.get("amount_paid")
            paid_amt = float(amt if amt is not None else due)
            expected_total += due
            if due <= 0 or paid_amt >= due:
                covered += 1
            else:
                outstanding += (due - paid_amt)
        for e in unpaid_entries:
            due = e.get("amount_due")
            due = float(due) if due is not None else exp
            expected_total += due
            outstanding += max(0.0, due)
        no_entry_count = max(0, member_total - len(entries))
        outstanding += exp * no_entry_count
        expected_total += exp * no_entry_count
        summary["short_count"] = max(0, member_total - covered)
        summary["outstanding"] = round(outstanding, 2)
        summary["expected_total"] = round(expected_total, 2)
    else:
        # No expected amount set — "owing" just means not yet marked paid.
        summary["short_count"] = unpaid_count
        summary["outstanding"] = None
        summary["expected_total"] = None

    return summary


async def _tracker_roster_query(member_ids: List[str], season_id: str | None = None, team_ids: List[str] | None = None) -> dict:
    """Non-parent roster people a tracker applies to — the whole roster, or
    only people on the tracker's team(s) when it's attached to teams."""
    q = await roster_season_query(member_ids, season_id, "billable")
    q["role"] = {"$ne": "parent"}
    if team_ids:
        q["team_ids"] = {"$in": list(team_ids)}
    return q


async def _roster_total(member_ids: List[str], season_id: str | None = None, team_ids: List[str] | None = None) -> int:
    return await db.roster.count_documents(await _tracker_roster_query(member_ids, season_id, team_ids))


async def _excluded_in_roster(member_ids: List[str], excluded_ids: List[str], team_ids: List[str] | None = None) -> int:
    """How many of the exempt ids are still real (non-parent) roster members."""
    if not excluded_ids:
        return 0
    q = {"user_id": {"$in": member_ids}, "role": {"$ne": "parent"}, "id": {"$in": excluded_ids}}
    if team_ids:
        q["team_ids"] = {"$in": list(team_ids)}
    return await db.roster.count_documents(q)


async def _scoped_summary(member_ids: List[str], doc: dict, season_id: str | None) -> dict:
    """Summary for one tracker. Team-attached trackers count only that team's
    people — including only THEIR payment records, so payments left over from
    people who aren't on the team never inflate paid/collected."""
    tids = doc.get("team_ids") or []
    if tids:
        q = await _tracker_roster_query(member_ids, season_id, tids)
        ids = {m["id"] async for m in db.roster.find(q, {"_id": 0, "id": 1})}
        scoped = {**doc, "entries": [e for e in (doc.get("entries") or []) if e.get("member_id") in ids]}
        total = len(ids)
    else:
        scoped = doc
        total = await _roster_total(member_ids, season_id)
    exc = await _excluded_in_roster(member_ids, doc.get("excluded_member_ids") or [], tids)
    return _summary(scoped, total, exc)


async def _valid_team_ids(member_ids: List[str], team_ids: List[str] | None) -> List[str]:
    """Keep only team ids that belong to this hub."""
    if not team_ids:
        return []
    found = await db.teams.find({"id": {"$in": list(team_ids)}, "user_id": {"$in": member_ids}}, {"_id": 0, "id": 1}).to_list(200)
    ok = {t["id"] for t in found}
    return [t for t in dict.fromkeys(team_ids) if t in ok]


@router.get("/payments")
async def list_payment_trackers(event_id: str | None = None, competition_id: str | None = None, season_id: str | None = None, team_id: str | None = None, include_archived: bool = False, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    query: dict = season_query(member_ids, season_id)
    if event_id:
        query["event_ids"] = event_id
    if competition_id:
        query["competition_ids"] = competition_id
    if team_id:
        # That team's trackers plus whole-roster trackers (which include the team).
        query = {"$and": [query, {"$or": [{"team_ids": team_id}, {"team_ids": {"$in": [None, []]}}, {"team_ids": {"$exists": False}}]}]}
    docs = await db.payment_trackers.find(query, {"_id": 0}).to_list(1000)
    blocked = await _blocked_resource_ids(current_user["id"], "payment")
    docs = [d for d in docs if d["id"] not in blocked and (include_archived or not d.get("archived"))]
    docs.sort(key=lambda d: d.get("created_at") or "", reverse=True)
    docs.sort(key=lambda d: d.get("order", 0))
    out = []
    for d in docs:
        out.append({**PaymentTracker(**d).model_dump(), "summary": await _scoped_summary(member_ids, d, season_id)})
    return out


@router.post("/payments", response_model=PaymentTracker)
async def create_payment_tracker(payload: PaymentTrackerCreate, current_user=Depends(get_current_user)):
    await assert_premium(current_user["id"], "team_payments")
    if not (payload.name or "").strip():
        raise HTTPException(status_code=400, detail="Name is required")
    tracker = PaymentTracker(user_id=await _hub_owner_id(current_user["id"]), **payload.model_dump(exclude_none=True))
    tracker.name = payload.name.strip()
    member_ids = await _household_user_ids(current_user["id"])
    tracker.team_ids = await _valid_team_ids(member_ids, tracker.team_ids)
    sid = await active_season_id(member_ids)
    if sid:
        tracker.season_ids = [sid]
    await db.payment_trackers.insert_one(tracker.model_dump())
    return tracker


@router.post("/payments/reorder")
async def reorder_payments(payload: dict, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    for idx, tid in enumerate(payload.get("ids") or []):
        await db.payment_trackers.update_one({"id": tid, "user_id": {"$in": member_ids}}, {"$set": {"order": idx}})
    return {"ok": True}


@router.patch("/payments/{tracker_id}/archive")
async def archive_payment(tracker_id: str, payload: dict, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    res = await db.payment_trackers.update_one({"id": tracker_id, "user_id": {"$in": member_ids}}, {"$set": {"archived": bool(payload.get("archived", True))}})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Tracker not found")
    return {"ok": True}


@router.post("/payments/{tracker_id}/remind")
async def remind_owing(tracker_id: str, current_user=Depends(get_current_user)):
    """Text each person who still owes an INDIVIDUAL reminder via Twilio."""
    await assert_premium(current_user["id"], "mass_sms_reminders")
    if not is_configured():
        raise HTTPException(status_code=400, detail="SMS isn't configured. Add your Twilio number in settings.")
    member_ids = await _household_user_ids(current_user["id"])
    doc = await db.payment_trackers.find_one({"id": tracker_id, "user_id": {"$in": member_ids}}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Tracker not found")

    excluded = set(doc.get("excluded_member_ids") or [])
    expected = doc.get("amount")
    entries = {e.get("member_id"): e for e in (doc.get("entries") or [])}
    tracker_name = doc.get("name") or "team payment"
    links = doc.get("links") or []
    links_txt = (" Pay here: " + join_links(links)) if join_links(links) else ""

    roster = await db.roster.find(
        await _tracker_roster_query(member_ids, (doc.get("season_ids") or [None])[0], doc.get("team_ids") or []),
        {"_id": 0},
    ).to_list(2000)

    recipients, no_phone = [], []
    for m in roster:
        if m["id"] in excluded:
            continue
        e = entries.get(m["id"])
        paid = bool(e and e.get("paid"))
        member_due = None
        if e and e.get("amount_due") is not None:
            member_due = float(e["amount_due"])
        elif expected is not None:
            member_due = float(expected)
        paid_amt = 0.0
        if paid:
            amt = e.get("amount_paid")
            paid_amt = float(amt if amt is not None else (member_due or 0))
        owed = None
        if member_due is not None:
            owed = max(0.0, member_due - paid_amt)
            if owed <= 0:
                continue  # fully covered
        else:
            if paid:
                continue  # marked paid

        # Athlete -> use parent phone; personnel -> own phone.
        phone = (m.get("parent_phone") or m.get("phone")) if m.get("role") == "athlete" else (m.get("phone") or m.get("parent_phone"))
        if not normalize_us_phone(phone):
            no_phone.append(m.get("name"))
            continue

        first = (m.get("first_name") or (m.get("name") or "").split(" ")[0] or "there")
        amount_txt = f" of ${owed:,.2f}" if owed and owed > 0 else ""
        body = f"Hi {first}, friendly reminder about '{tracker_name}': a balance{amount_txt} is still outstanding.{links_txt} Thank you!"
        recipients.append({"name": m.get("name"), "to": phone, "body": body})

    results = await send_bulk(recipients)
    sent = sum(1 for r in results if r)
    failed = [recipients[i]["name"] for i, r in enumerate(results) if not r]
    if sent > 0:
        await db.payment_trackers.update_one({"id": tracker_id}, {"$set": {"last_reminded_at": utcnow_iso()}})
    return {"sent": sent, "no_phone": no_phone, "failed": failed}


@router.get("/payments/{tracker_id}")
async def get_payment_tracker(tracker_id: str, current_user=Depends(get_current_user)):
    if tracker_id in await _blocked_resource_ids(current_user["id"], "payment"):
        raise HTTPException(status_code=403, detail="You don't have access to this tracker")
    member_ids = await _household_user_ids(current_user["id"])
    doc = await db.payment_trackers.find_one({"id": tracker_id, "user_id": {"$in": member_ids}}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Tracker not found")
    sea = (doc.get("season_ids") or [None])[0]
    return {**PaymentTracker(**doc).model_dump(), "summary": await _scoped_summary(member_ids, doc, sea)}


@router.patch("/payments/{tracker_id}", response_model=PaymentTracker)
async def update_payment_tracker(tracker_id: str, payload: PaymentTrackerUpdate, current_user=Depends(get_current_user)):
    list_fields = {"links", "photos", "competition_ids", "event_ids", "team_ids", "season_ids", "excluded_member_ids"}
    # null for a list field would corrupt the doc — treat it as "not sent"
    updates = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if not (v is None and k in list_fields)}
    if "name" in updates and not (updates["name"] or "").strip():
        raise HTTPException(status_code=400, detail="Name cannot be blank")
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    member_ids = await _household_user_ids(current_user["id"])
    if "team_ids" in updates:
        updates["team_ids"] = await _valid_team_ids(member_ids, updates["team_ids"])
    res = await db.payment_trackers.update_one(
        {"id": tracker_id, "user_id": {"$in": member_ids}}, {"$set": updates}
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Tracker not found")
    doc = await db.payment_trackers.find_one({"id": tracker_id}, {"_id": 0})
    return PaymentTracker(**doc)


@router.delete("/payments/{tracker_id}")
async def delete_payment_tracker(tracker_id: str, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    res = await db.payment_trackers.delete_one({"id": tracker_id, "user_id": {"$in": member_ids}})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Tracker not found")
    return {"deleted": True}


@router.post("/payments/{tracker_id}/duplicate")
async def duplicate_payment_tracker(tracker_id: str, current_user=Depends(get_current_user)):
    await assert_premium(current_user["id"], "team_payments")
    member_ids = await _household_user_ids(current_user["id"])
    doc = await db.payment_trackers.find_one({"id": tracker_id, "user_id": {"$in": member_ids}}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Tracker not found")
    # Fresh tracker: keep name/amount/exemptions & per-member amounts due, clear who's paid.
    copy = PaymentTracker(
        user_id=await _hub_owner_id(current_user["id"]),
        name=f"{doc.get('name')} (copy)",
        amount=doc.get("amount"),
        note=doc.get("note"),
        links=list(doc.get("links") or []),
        excluded_member_ids=list(doc.get("excluded_member_ids") or []),
        season_ids=list(doc.get("season_ids") or []),
        team_ids=list(doc.get("team_ids") or []),
        entries=[TeamPaymentEntry(member_id=e["member_id"], amount_due=e.get("amount_due")).model_dump()
                 for e in (doc.get("entries") or []) if e.get("amount_due") is not None],
    )
    await db.payment_trackers.insert_one(copy.model_dump())
    sea = (copy.season_ids or [None])[0]
    return {**copy.model_dump(), "summary": await _scoped_summary(member_ids, copy.model_dump(), sea)}


@router.put("/payments/{tracker_id}/member/{member_id}")
async def set_member_status(tracker_id: str, member_id: str, payload: PaymentEntryUpdate, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    doc = await db.payment_trackers.find_one({"id": tracker_id, "user_id": {"$in": member_ids}}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Tracker not found")
    # ensure member belongs to the household roster
    rm = await db.roster.find_one({"id": member_id, "user_id": {"$in": member_ids}}, {"_id": 0, "id": 1, "team_ids": 1})
    if not rm:
        raise HTTPException(status_code=404, detail="Roster member not found")
    if doc.get("team_ids") and not set(rm.get("team_ids") or []) & set(doc["team_ids"]):
        raise HTTPException(status_code=400, detail="This person isn't on the tracker's team")

    entries = doc.get("entries") or []
    entry = next((e for e in entries if e.get("member_id") == member_id), None)
    if entry is None:
        entry = {"member_id": member_id, "paid": False, "amount_paid": None, "method": None, "note": None, "paid_at": None}
        entries.append(entry)

    data = payload.model_dump(exclude_unset=True)
    if "paid" in data:
        entry["paid"] = bool(data["paid"])
        # Default the paid date to now when marking paid; clear it when unpaid.
        entry["paid_at"] = utcnow_iso() if data["paid"] else None
        if not data["paid"]:
            entry["method"] = None
    if "paid_at" in data and data["paid_at"] is not None:
        entry["paid_at"] = data["paid_at"]
    if "amount_paid" in data:
        entry["amount_paid"] = data["amount_paid"]
    if "amount_due" in data:
        entry["amount_due"] = data["amount_due"]
    if "method" in data:
        entry["method"] = data["method"]
    if "note" in data:
        entry["note"] = data["note"]

    await db.payment_trackers.update_one({"id": tracker_id}, {"$set": {"entries": entries}})
    updated = await db.payment_trackers.find_one({"id": tracker_id}, {"_id": 0})
    sea = (updated.get("season_ids") or [None])[0]
    return {**PaymentTracker(**updated).model_dump(), "summary": await _scoped_summary(member_ids, updated, sea)}


@router.put("/payments/{tracker_id}/member/{member_id}/exclude")
async def set_member_excluded(tracker_id: str, member_id: str, payload: PaymentExcludeUpdate, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    doc = await db.payment_trackers.find_one({"id": tracker_id, "user_id": {"$in": member_ids}}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Tracker not found")
    rm = await db.roster.find_one({"id": member_id, "user_id": {"$in": member_ids}}, {"_id": 0, "id": 1, "team_ids": 1})
    if not rm:
        raise HTTPException(status_code=404, detail="Roster member not found")
    if doc.get("team_ids") and not set(rm.get("team_ids") or []) & set(doc["team_ids"]):
        raise HTTPException(status_code=400, detail="This person isn't on the tracker's team")
    excluded = set(doc.get("excluded_member_ids") or [])
    if payload.excluded:
        excluded.add(member_id)
    else:
        excluded.discard(member_id)
    await db.payment_trackers.update_one({"id": tracker_id}, {"$set": {"excluded_member_ids": list(excluded)}})
    updated = await db.payment_trackers.find_one({"id": tracker_id}, {"_id": 0})
    sea = (updated.get("season_ids") or [None])[0]
    return {**PaymentTracker(**updated).model_dump(), "summary": await _scoped_summary(member_ids, updated, sea)}
