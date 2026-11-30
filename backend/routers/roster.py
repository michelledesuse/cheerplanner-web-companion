from typing import List

from fastapi import APIRouter, Depends, HTTPException

from core.db import db
from core.models import (
    RosterMember,
    RosterMemberCreate,
    RosterMemberUpdate,
    RosterImportPayload,
    RosterBulkDeletePayload,
    RosterReviewPayload,
    RosterColumn,
    RosterColumnCreate,
    RosterColumnUpdate,
    ArchivePayload,
    utcnow_iso,
)
from core.security import get_current_user, require_team_access
from core.helpers import _team_hub_scope_user_ids as _household_user_ids, _hub_owner_id, roster_season_query, ACTIVE_ONLY
from core.gating import assert_premium, assert_under_count

router = APIRouter(prefix="/api", dependencies=[Depends(require_team_access)])


def _split_name(full: str) -> tuple:
    parts = (full or "").strip().split()
    if not parts:
        return None, None
    if len(parts) == 1:
        return parts[0], None
    return parts[0], " ".join(parts[1:])


@router.get("/roster", response_model=List[RosterMember])
async def list_roster(team_id: str | None = None, season_id: str | None = None, archived: str = "active", current_user=Depends(get_current_user)):
    """`archived`: active (default) | billable | only | all."""
    member_ids = await _household_user_ids(current_user["id"])
    query: dict = await roster_season_query(member_ids, season_id, archived)
    docs = await db.roster.find(query, {"_id": 0}).to_list(1000)
    # Migrate legacy single team_id -> team_ids list for older documents.
    for d in docs:
        if not d.get("team_ids"):
            d["team_ids"] = [d["team_id"]] if d.get("team_id") else []
    if team_id:
        if team_id == "none":
            docs = [d for d in docs if not d.get("team_ids")]
        else:
            docs = [d for d in docs if team_id in (d.get("team_ids") or [])]
    docs.sort(key=lambda d: ((d.get("last_name") or d.get("name") or "").lower(), (d.get("first_name") or "").lower()))
    return [RosterMember(**d) for d in docs]


@router.post("/roster", response_model=RosterMember)
async def create_roster_member(payload: RosterMemberCreate, current_user=Depends(get_current_user)):
    data = payload.model_dump(exclude_none=True)
    derived = f"{(payload.first_name or '').strip()} {(payload.last_name or '').strip()}".strip()
    name = (payload.name or derived or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    # Free tier roster caps: 36 athletes + 4 personnel (coach/rep/staff).
    member_ids = await _household_user_ids(current_user["id"])
    role = (payload.role or "parent")
    if role == "athlete":
        cnt = await db.roster.count_documents({"user_id": {"$in": member_ids}, "role": "athlete", **ACTIVE_ONLY})
        await assert_under_count(current_user["id"], "team_hub_athletes", cnt)
    elif role in ("coach", "team_rep", "staff"):
        cnt = await db.roster.count_documents(
            {"user_id": {"$in": member_ids}, "role": {"$in": ["coach", "team_rep", "staff"]}, **ACTIVE_ONLY}
        )
        await assert_under_count(current_user["id"], "team_hub_personnel", cnt)
    data.pop("name", None)
    member = RosterMember(user_id=await _hub_owner_id(current_user["id"]), name=name, **data)
    await db.roster.insert_one(member.model_dump())
    return member


@router.patch("/roster/{member_id}", response_model=RosterMember)
async def update_roster_member(member_id: str, payload: RosterMemberUpdate, current_user=Depends(get_current_user)):
    updates = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    member_ids = await _household_user_ids(current_user["id"])
    existing = await db.roster.find_one({"id": member_id, "user_id": {"$in": member_ids}}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Roster member not found")
    # Keep the display name in sync when first/last change and no explicit name given.
    if ("first_name" in updates or "last_name" in updates) and "name" not in updates:
        fn = updates.get("first_name", existing.get("first_name") or "")
        ln = updates.get("last_name", existing.get("last_name") or "")
        derived = f"{(fn or '').strip()} {(ln or '').strip()}".strip()
        if derived:
            updates["name"] = derived
    await db.roster.update_one({"id": member_id, "user_id": {"$in": member_ids}}, {"$set": updates})
    doc = await db.roster.find_one({"id": member_id}, {"_id": 0})
    return RosterMember(**doc)


@router.post("/roster/{member_id}/archive", response_model=RosterMember)
async def archive_roster_member(member_id: str, payload: ArchivePayload, current_user=Depends(get_current_user)):
    """Hide a roster member from the roster, attendance, sign-ups, forms, sizes,
    paperwork, texts and chat — history is kept. keep_balance decides whether
    they still show (as Archived) on payment trackers they owe on."""
    member_ids = await _household_user_ids(current_user["id"])
    res = await db.roster.update_one(
        {"id": member_id, "user_id": {"$in": member_ids}},
        {"$set": {"archived": True, "archived_at": utcnow_iso(), "archive_keep_balance": bool(payload.keep_balance)}},
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Roster member not found")
    # Remove from team chat; remember it was on so Restore can turn it back on.
    await db.athlete_chat_links.update_many(
        {"roster_id": member_id, "chat_enabled": True},
        {"$set": {"chat_enabled": False, "disabled_by_archive": True}},
    )
    return RosterMember(**await db.roster.find_one({"id": member_id}, {"_id": 0}))


@router.post("/roster/{member_id}/restore", response_model=RosterMember)
async def restore_roster_member(member_id: str, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    existing = await db.roster.find_one({"id": member_id, "user_id": {"$in": member_ids}}, {"_id": 0, "role": 1})
    if not existing:
        raise HTTPException(status_code=404, detail="Roster member not found")
    # Restoring re-uses a roster slot — respect the free-tier caps.
    role = existing.get("role")
    if role == "athlete":
        cnt = await db.roster.count_documents({"user_id": {"$in": member_ids}, "role": "athlete", **ACTIVE_ONLY})
        await assert_under_count(current_user["id"], "team_hub_athletes", cnt)
    elif role in ("coach", "team_rep", "staff"):
        cnt = await db.roster.count_documents(
            {"user_id": {"$in": member_ids}, "role": {"$in": ["coach", "team_rep", "staff"]}, **ACTIVE_ONLY}
        )
        await assert_under_count(current_user["id"], "team_hub_personnel", cnt)
    await db.roster.update_one(
        {"id": member_id},
        {"$set": {"archived": False, "archived_at": None, "archive_keep_balance": True}},
    )
    await db.athlete_chat_links.update_many(
        {"roster_id": member_id, "disabled_by_archive": True},
        {"$set": {"chat_enabled": True}, "$unset": {"disabled_by_archive": ""}},
    )
    return RosterMember(**await db.roster.find_one({"id": member_id}, {"_id": 0}))


@router.delete("/roster/{member_id}")
async def delete_roster_member(member_id: str, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    res = await db.roster.delete_one({"id": member_id, "user_id": {"$in": member_ids}})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Roster member not found")
    return {"deleted": True}


@router.post("/roster/bulk-delete")
async def bulk_delete_roster(payload: RosterBulkDeletePayload, current_user=Depends(get_current_user)):
    if not payload.ids:
        raise HTTPException(status_code=400, detail="No members selected")
    member_ids = await _household_user_ids(current_user["id"])
    res = await db.roster.delete_many({"id": {"$in": payload.ids}, "user_id": {"$in": member_ids}})
    return {"deleted": res.deleted_count}


@router.post("/roster/mark-reviewed")
async def mark_roster_reviewed(payload: RosterReviewPayload, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    q: dict = {"user_id": {"$in": member_ids}, "pending_review": True}
    if payload.ids:
        q["id"] = {"$in": payload.ids}
    res = await db.roster.update_many(q, {"$set": {"pending_review": False}})
    return {"cleared": res.modified_count}


@router.get("/roster/import-candidates")
async def roster_import_candidates(current_user=Depends(get_current_user)):
    """People we can pull into the roster in one tap: household athletes and
    household members (users). Excludes anyone already imported (by linked_id)."""
    member_ids = await _household_user_ids(current_user["id"])
    existing = await db.roster.find(
        {"user_id": {"$in": member_ids}, "linked_id": {"$ne": None}},
        {"_id": 0, "linked_id": 1},
    ).to_list(1000)
    linked = {d["linked_id"] for d in existing if d.get("linked_id")}

    athletes = []
    async for a in db.athletes.find({"user_id": {"$in": member_ids}}, {"_id": 0, "id": 1, "name": 1, "role": 1, "team_ids": 1}):
        if a["id"] in linked:
            continue
        team_ids = a.get("team_ids") or []
        athletes.append({
            "id": a["id"],
            "name": a.get("name"),
            "role": a.get("role") or "athlete",
            "team_id": team_ids[0] if team_ids else None,
        })

    members = []
    h = await db.households.find_one({"member_user_ids": current_user["id"]}, {"_id": 0})
    hu_ids = (h or {}).get("member_user_ids", [current_user["id"]])
    async for u in db.users.find({"id": {"$in": hu_ids}}, {"_id": 0, "id": 1, "name": 1, "email": 1}):
        if u["id"] in linked:
            continue
        members.append({"id": u["id"], "name": u.get("name") or (u.get("email") or "").split("@")[0], "email": u.get("email")})

    return {"athletes": athletes, "members": members}


@router.post("/roster/import", response_model=List[RosterMember])
async def roster_import(payload: RosterImportPayload, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    # Guard against duplicates.
    existing = await db.roster.find(
        {"user_id": {"$in": member_ids}, "linked_id": {"$ne": None}},
        {"_id": 0, "linked_id": 1},
    ).to_list(1000)
    linked = {d["linked_id"] for d in existing if d.get("linked_id")}

    created: List[RosterMember] = []
    hub_owner = await _hub_owner_id(current_user["id"])

    if payload.athlete_ids:
        async for a in db.athletes.find(
            {"user_id": {"$in": member_ids}, "id": {"$in": payload.athlete_ids}}, {"_id": 0}
        ):
            if a["id"] in linked:
                continue
            role = a.get("role") if a.get("role") in ("athlete", "coach", "team_rep", "staff") else "athlete"
            team_ids = a.get("team_ids") or []
            fn, ln = _split_name(a.get("name") or "Athlete")
            m = RosterMember(
                user_id=hub_owner, name=a.get("name") or "Athlete", role=role,
                first_name=fn, last_name=ln,
                team_ids=team_ids, source="athlete", linked_id=a["id"],
            )
            created.append(m)

    if payload.member_user_ids:
        async for u in db.users.find(
            {"id": {"$in": payload.member_user_ids}}, {"_id": 0, "id": 1, "name": 1, "email": 1}
        ):
            if u["id"] in linked:
                continue
            uname = u.get("name") or (u.get("email") or "Member").split("@")[0]
            fn, ln = _split_name(uname)
            m = RosterMember(
                user_id=hub_owner,
                name=uname,
                first_name=fn, last_name=ln,
                role="parent", email=u.get("email"), source="household", linked_id=u["id"],
            )
            created.append(m)

    if created:
        await db.roster.insert_many([m.model_dump() for m in created])
    return created


# ============================================================
# Custom roster columns (household-scoped)
# ============================================================
@router.get("/roster/columns", response_model=List[RosterColumn])
async def list_roster_columns(current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    docs = await db.roster_columns.find({"user_id": {"$in": member_ids}}, {"_id": 0}).to_list(1000)
    docs.sort(key=lambda d: (d.get("order", 0), d.get("created_at") or ""))
    return [RosterColumn(**d) for d in docs]


@router.post("/roster/columns", response_model=RosterColumn)
async def create_roster_column(payload: RosterColumnCreate, current_user=Depends(get_current_user)):
    await assert_premium(current_user["id"], "roster_custom_columns")
    label = (payload.label or "").strip()
    if not label:
        raise HTTPException(status_code=400, detail="Column name is required")
    member_ids = await _household_user_ids(current_user["id"])
    existing = await db.roster_columns.find({"user_id": {"$in": member_ids}}, {"_id": 0, "order": 1}).to_list(1000)
    order = max([c.get("order", 0) for c in existing], default=-1) + 1
    col = RosterColumn(user_id=await _hub_owner_id(current_user["id"]), label=label, order=order)
    await db.roster_columns.insert_one(col.model_dump())
    return col


@router.patch("/roster/columns/{column_id}", response_model=RosterColumn)
async def rename_roster_column(column_id: str, payload: RosterColumnUpdate, current_user=Depends(get_current_user)):
    label = (payload.label or "").strip()
    if not label:
        raise HTTPException(status_code=400, detail="Column name is required")
    member_ids = await _household_user_ids(current_user["id"])
    res = await db.roster_columns.update_one(
        {"id": column_id, "user_id": {"$in": member_ids}}, {"$set": {"label": label}}
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Column not found")
    doc = await db.roster_columns.find_one({"id": column_id}, {"_id": 0})
    return RosterColumn(**doc)


@router.delete("/roster/columns/{column_id}")
async def delete_roster_column(column_id: str, current_user=Depends(get_current_user)):
    member_ids = await _household_user_ids(current_user["id"])
    res = await db.roster_columns.delete_one({"id": column_id, "user_id": {"$in": member_ids}})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Column not found")
    # Drop the column's values from every member for cleanliness.
    await db.roster.update_many(
        {"user_id": {"$in": member_ids}}, {"$unset": {f"custom.{column_id}": ""}}
    )
    return {"deleted": True}
