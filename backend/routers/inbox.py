"""Smart Inbox.

Team members can forward a booking/receipt email, paste text, or drop a
screenshot into an in-app inbox. An LLM auto-detects whether it's a travel
booking or an expense and extracts the fields into a *draft* that the user
reviews and confirms before it becomes a real expense / booking.
"""
import base64
import json
import os
import re
import secrets
import time
from datetime import date, timedelta
from typing import List, Optional

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException, Request

from core.db import db
from core.models import (
    InboxParseRequest, InboxDraft, InboxConfirmRequest, InboxConfirmAllRequest,
    EXPENSE_CATEGORIES,
)
from core.security import get_current_user
from core.helpers import _build_paid_map, _household_user_ids
from routers.expenses import create_expense
from routers.bookings import create_booking
from core.flights import flight_segments, sorted_segments, merge_flight
from routers.payments import create_payment

load_dotenv()

router = APIRouter(prefix="/api")

# openai/gpt-5.4 is vision-capable and reliable for structured extraction.
_PROVIDER = "openai"
_MODEL = "gpt-5.4"

_SYSTEM = (
    "You extract structured data from travel booking confirmations, expense "
    "receipts, payment confirmations, and COMPETITION INFO emails (event packets, "
    "schedules, \"what you need to know\" emails from the gym or event producer) for a "
    "cheerleading team planner. Given "
    "text and/or an image, pull out "
    "EVERY distinct travel booking (flight, hotel, rental car), EVERY expense "
    "(receipt, charge, invoice), EVERY payment confirmation AND EVERY competition's "
    "day-of details you can find. Think "
    "like TripIt: a single itinerary "
    "email often contains MULTIPLE items — e.g. a flight AND a hotel AND a rental car — "
    "and each must become its own item. Capture as much detail as possible; never "
    "leave a field blank if the information is present anywhere in the text or image. "
    "Return STRICT JSON only — no prose, no markdown code fences.\n\n"
    "Schema:\n"
    "{\n"
    '  "items": [\n'
    "    {\n"
    '      "kind": "expense" | "booking" | "payment" | "competition",\n'
    '      "summary": "short one-line human summary",\n'
    '      "expense": {"category": string, "amount": number, "vendor": string, '
    '"incurred_on": "YYYY-MM-DD", "due_date": "YYYY-MM-DD or null", '
    '"person": "name of the athlete/person this charge is for, if the receipt names one", '
    '"note": string} or null,\n'
    '      "payment": {"amount": number, '
    '"method": "Venmo"|"Zelle"|"PayPal"|"CashApp"|"Card"|"Cash"|"Check"|"Bank"|"Other", '
    '"person": "name of the athlete/person this payment is for, if named", '
    '"paid_on": "YYYY-MM-DD", "payee": "who was paid (gym / team / vendor)", '
    '"note": string} or null,\n'
    '      "booking": {"type": "flight"|"hotel"|"car", "provider": string, '
    '"address": string, "confirmation": string, "cost": number, "amount_paid": number, '
    '"balance_due_date": "YYYY-MM-DD", '
    '"check_in": "YYYY-MM-DD", "check_in_time": "HH:MM", '
    '"check_out": "YYYY-MM-DD", "check_out_time": "HH:MM", "cancel_by": "YYYY-MM-DD", '
    '"pickup_at": "YYYY-MM-DDTHH:MM", "pickup_location": string, '
    '"dropoff_at": "YYYY-MM-DDTHH:MM", "dropoff_location": string, '
    '"flight_number": string, "depart_airport": "IATA", "arrive_airport": "IATA", '
    '"depart_time": "YYYY-MM-DDTHH:MM", "arrive_time": "YYYY-MM-DDTHH:MM", '
    '"outbound_cost": number, "return_airline": string, "return_confirmation": string, '
    '"return_flight_number": string, '
    '"return_depart_airport": "IATA", "return_arrive_airport": "IATA", '
    '"return_depart_time": "YYYY-MM-DDTHH:MM", "return_arrive_time": "YYYY-MM-DDTHH:MM", '
    '"return_cost": number, '
    '"segments": [{"direction": "outbound"|"return", "airline": string, "confirmation": string, '
    '"flight_number": string, "depart_airport": "IATA", "depart_time": "YYYY-MM-DDTHH:MM", '
    '"arrive_airport": "IATA", "arrive_time": "YYYY-MM-DDTHH:MM", "passengers": [string]}], '
    '"fare": {"outbound": {"passengers": number, "base_fare": number, "taxes_fees": number, '
    '"bag_fees": number, "seat_fees": number, "amount_paid": number, "paid_on": "YYYY-MM-DD"}, '
    '"return": {same keys}}, '
    '"notes": string} or null,\n'
    '      "competition": {"name": "event name", "event_date": "YYYY-MM-DD", '
    '"end_date": "YYYY-MM-DD or null", "location": "venue name", "address": string, '
    '"performance_time": "HH:MM 24h - when OUR team performs / takes the mat", '
    '"meet_time": "HH:MM 24h - meet / check-in / report time", '
    '"meeting_location": "where the team meets (e.g. Hall B entrance)", '
    '"what_to_wear": "uniform / dress code / hair / makeup / bow instructions", '
    '"spectator_fee": number, "parking_fee": number, '
    '"teams_to_watch": [{"name": string, "date": "YYYY-MM-DD", "performance_time": "HH:MM", "location": string}], '
    '"day_details": "every OTHER competition-specific detail as short bullet lines: warm-up '
    'time, awards time, wristbands/passes, spectator rules, parking instructions, schedule, '
    'what to bring, coach contact"} or null\n'
    "    }\n"
    "  ]\n"
    "}\n\n"
    "Rules:\n"
    "- Create a SEPARATE item for each distinct booking/expense/payment. If an "
    "itinerary has a "
    "flight, a hotel, and a car, return THREE booking items. Never merge a hotel and a "
    "car (or two different hotels) into one item.\n"
    "- A PAYMENT item is a confirmation that money was SENT or RECEIVED — e.g. a "
    "Venmo/Zelle/PayPal/CashApp receipt, a credit-card payment receipt, or wording like "
    "\"you paid\", \"payment received\", \"thanks for your payment\", \"payment successful\". "
    "Use the \"payment\" object for these and set kind=\"payment\". Put the method "
    "(Venmo/Zelle/Card/etc.) in \"method\".\n"
    "- An EXPENSE is a charge, bill, fee, or invoice that is OWED (not yet a record of a "
    "payment made). Use the \"expense\" object for these.\n"
    "- Combine a round-trip flight (outbound + return legs) into ONE flight item, using "
    "the return_* fields for the return leg. Separate one-way flights are separate items.\n"
    "- For FLIGHTS also fill \"segments\": one entry per individual flight (every connection, "
    "outbound and return) in time order, each with its passengers' names. Fill \"fare\" per "
    "direction: base_fare and taxes_fees are PER PASSENGER, bag_fees and seat_fees are totals, "
    "amount_paid is what was charged. If only a single total price is shown, put it in the "
    "outbound base_fare with passengers=1 (or split per direction if the email splits it).\n"
    "- ALWAYS put travel details into their dedicated fields, never only in notes: "
    "FLIGHT -> provider=airline, confirmation, flight_number, depart/arrive airports (IATA), "
    "depart/arrive times, cost (+ segments). HOTEL -> provider=hotel name, address, "
    "check_in/check_in_time, check_out/check_out_time, confirmation, cost. CAR -> "
    "provider=rental company, pickup_location/pickup_at, dropoff_location/dropoff_at, "
    "confirmation, cost. cost = the trip's grand total.\n"
    "- \"notes\" is ONLY for leftovers that fit no field (seat, room type, loyalty number, "
    "fare class, number of nights, bag allowance, taxes/fees breakdown, card used). Do NOT "
    "repeat anything already in a field (airline, flight numbers, airports, times, dates, "
    "confirmation, address, cost, passenger names already in segments). Keep it short; use "
    "null if nothing is left over.\n"
    "- The payment shown INSIDE a booking/itinerary confirmation belongs on the booking "
    "(amount_paid / fare amount_paid) - do NOT also create a separate payment item for it.\n"
    "- A COMPETITION item is an informational email/screenshot about an upcoming "
    "competition day (schedule, performance/warm-up times, where to meet, what to wear, "
    "spectator admission, parking, teams to watch). Return ONE competition item per event, "
    "using the \"competition\" object, kind=\"competition\". Spectator admission and "
    "parking costs go in spectator_fee / parking_fee (per person / per car amounts) - do NOT "
    "also create expense items for them. Times are 24h HH:MM. Put anything without a "
    "dedicated field into day_details as bullet lines starting with \"• \".\n"
    "- Use null for any field you truly cannot find. Dates in ISO format. Amounts are "
    "plain numbers without currency symbols.\n"
    "- For an expense, choose the closest category from this list, defaulting to "
    "\"Misc\": " + ", ".join(EXPENSE_CATEGORIES) + ".\n"
    "- If you find nothing usable, return {\"items\": []}.\n"
    "Return ONLY the JSON object."
)


def _strip_html(s: str) -> str:
    """Turn an HTML email body into readable plain text for the LLM."""
    if not s or "<" not in s:
        return s or ""
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|tr|li|h[1-6]|table)>", "\n", s)
    s = re.sub(r"(?i)</td>", "\t", s)
    s = re.sub(r"<[^>]+>", " ", s)
    # Decode the handful of entities that actually show up in itineraries.
    import html as _html
    s = _html.unescape(s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return s.strip()


def _extract_json(raw: str) -> dict:
    """Best-effort parse of the model's JSON reply (tolerates code fences)."""
    s = (raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?", "", s).strip()
        s = re.sub(r"```$", "", s).strip()
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
    return {"kind": "unknown", "summary": "", "expense": None, "booking": None}


async def _parse_with_llm(text: Optional[str], image_base64: Optional[str]) -> List[dict]:
    """Return a list of normalized item dicts: {kind, summary, expense, booking}."""
    api_key = os.environ.get("EMERGENT_LLM_KEY", "")
    if not api_key:
        raise HTTPException(status_code=500, detail="AI is not configured")

    from emergentintegrations.llm.chat import LlmChat, UserMessage, ImageContent

    llm = LlmChat(
        api_key=api_key,
        session_id=f"inbox-{secrets.token_hex(6)}",
        system_message=_SYSTEM,
    ).with_model(_PROVIDER, _MODEL)

    prompt = (
        "Extract every booking, expense, payment and competition detail from the following. "
        f"Today is {date.today().isoformat()} ({date.today().strftime('%A')}) - use it to resolve "
        "relative dates like 'next Saturday'."
    )
    if text:
        prompt += "\n\n---\n" + text[:16000]

    file_contents = []
    if image_base64:
        b64 = image_base64
        if b64.startswith("data:"):
            b64 = b64.split(",", 1)[-1]
        file_contents = [ImageContent(image_base64=b64)]

    msg = UserMessage(text=prompt, file_contents=file_contents or None)
    reply = await llm.send_message(msg)
    parsed = _extract_json(reply if isinstance(reply, str) else str(reply))
    return _items_from_parsed(parsed)


def _items_from_parsed(parsed: dict) -> List[dict]:
    """Normalize the model output into a list of {kind, summary, expense, booking}.
    Tolerates both the new {"items": [...]} shape and a legacy single object."""
    if not isinstance(parsed, dict):
        return []
    raw_items = parsed.get("items")
    if not isinstance(raw_items, list):
        # Legacy single-object reply.
        raw_items = [parsed] if parsed.get("kind") in ("expense", "booking") else []
    out: List[dict] = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        kind = it.get("kind")
        if kind not in ("expense", "booking", "payment", "competition"):
            # Infer from which payload is present.
            if it.get("competition"):
                kind = "competition"
            elif it.get("booking"):
                kind = "booking"
            elif it.get("payment"):
                kind = "payment"
            elif it.get("expense"):
                kind = "expense"
            else:
                continue
        payload = it.get(kind) or {}
        if not isinstance(payload, dict) or not any(v not in (None, "", 0) for v in payload.values()):
            continue
        out.append({
            "kind": kind,
            "summary": it.get("summary") or "",
            "expense": it.get("expense") if kind == "expense" else None,
            "booking": it.get("booking") if kind == "booking" else None,
            "payment": it.get("payment") if kind == "payment" else None,
            "competition": it.get("competition") if kind == "competition" else None,
        })
    return out


def _summary_fallback(kind: str, parsed: dict) -> str:
    if parsed.get("summary"):
        return str(parsed["summary"])[:140]
    if kind == "expense" and parsed.get("expense"):
        e = parsed["expense"]
        return f"{e.get('vendor') or e.get('category') or 'Expense'} ${e.get('amount') or ''}".strip()
    if kind == "payment" and parsed.get("payment"):
        p = parsed["payment"]
        who = p.get("payee") or p.get("method") or "Payment"
        return f"Paid ${p.get('amount') or ''} · {who}".strip()
    if kind == "competition" and parsed.get("competition"):
        c = parsed["competition"]
        return f"Competition day · {c.get('name') or 'details'}".strip()
    if kind == "booking" and parsed.get("booking"):
        b = parsed["booking"]
        return f"{b.get('type', 'Booking').title()} — {b.get('provider') or ''}".strip(" —")
    return "Couldn't read this one"


_KINDS = ("expense", "booking", "payment", "competition")


async def _store_drafts(user_id: str, source: str, raw_text: str, items: List[dict]) -> List[InboxDraft]:
    drafts: List[InboxDraft] = []
    comps = None
    for item in items:
        kind = item.get("kind") if item.get("kind") in _KINDS else "unknown"
        data = dict(item.get(kind) or {}) if kind in _KINDS else {}
        if kind == "competition":
            if comps is None:
                comps = await db.competitions.find(
                    {"user_id": {"$in": await _household_user_ids(user_id)}},
                    {"_id": 0, "id": 1, "name": 1, "event_date": 1, "end_date": 1},
                ).to_list(500)
            data["matched_competition_id"] = match_competition_info(data, comps)
        draft = InboxDraft(
            user_id=user_id,
            kind=kind,
            source=source,
            summary=_summary_fallback(kind, item),
            raw_excerpt=(raw_text or "")[:500],
            data=data or {},
        )
        drafts.append(draft)
    if drafts:
        await db.inbox_drafts.insert_many([d.model_dump() for d in drafts])
    return drafts


async def _store_unreadable(user_id: str, source: str, raw_text: str) -> InboxDraft:
    """When the model finds nothing, keep a single 'unknown' draft so the forward
    isn't silently dropped and the user can set it manually."""
    draft = InboxDraft(
        user_id=user_id, kind="unknown", source=source,
        summary="Couldn't read this one — open to set it manually",
        raw_excerpt=(raw_text or "")[:500], data={},
    )
    await db.inbox_drafts.insert_one(draft.model_dump())
    return draft


# --------------------------------------------------------------------------- #
# Smart matching: athlete (receipts) + competition (trips) + duplicate guard   #
# --------------------------------------------------------------------------- #
def _norm(s: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def match_athlete(data: dict, athletes: List[dict]) -> Optional[str]:
    """Best-effort: attach a receipt to the athlete it names.
    Matches the parsed `person` (preferred) and then the note against each
    athlete's full name or first name."""
    hay = _norm(" ".join([x for x in [data.get("person"), data.get("note")] if x]))
    if not hay:
        return None
    first_hit = None
    for a in athletes:
        an = _norm(a.get("name"))
        if not an:
            continue
        if an in hay:                       # full name present → confident match
            return a["id"]
        first = an.split(" ")[0]
        if len(first) >= 3 and re.search(r"\b" + re.escape(first) + r"\b", hay):
            first_hit = first_hit or a["id"]
    return first_hit


def match_payment_expense(athlete_id: Optional[str], amount, expenses: List[dict], paid_map: dict) -> Optional[str]:
    """Pick the open expense a payment should be applied to (and thus auto-mark
    paid): same athlete, unpaid balance, closest to the payment amount. Prefers
    an exact balance match, then exact original amount, then the nearest balance."""
    if not athlete_id:
        return None
    try:
        amt = float(amount)
    except Exception:
        return None
    cands = []
    for e in expenses:
        if e.get("athlete_id") != athlete_id:
            continue
        bal = round(float(e.get("amount") or 0) - float(paid_map.get(e["id"], 0.0)), 2)
        if bal > 0.009:
            cands.append((e, bal))
    if not cands:
        return None
    for e, bal in cands:
        if abs(bal - amt) < 0.01:
            return e["id"]
    for e, bal in cands:
        if abs(float(e.get("amount") or 0) - amt) < 0.01:
            return e["id"]
    cands.sort(key=lambda t: abs(t[1] - amt))
    return cands[0][0]["id"]


def _trip_date(data: dict) -> Optional[date]:
    for k in ("depart_time", "check_in", "pickup_at"):
        v = data.get(k)
        if v:
            try:
                return date.fromisoformat(str(v)[:10])
            except Exception:
                continue
    return None


def match_competition(data: dict, comps: List[dict], window_days: int = 3) -> Optional[str]:
    """Pick the competition whose dates line up with the trip (overlapping, or
    within `window_days` of the event start/end)."""
    bd = _trip_date(data)
    if not bd:
        return None
    best = None
    best_diff = 10 ** 9
    for c in comps:
        ev = c.get("event_date")
        if not ev:
            continue
        try:
            start = date.fromisoformat(str(ev)[:10])
            end = date.fromisoformat(str(c.get("end_date") or ev)[:10])
        except Exception:
            continue
        if start - timedelta(days=window_days) <= bd <= end + timedelta(days=window_days):
            diff = 0 if start <= bd <= end else min(abs((bd - start).days), abs((bd - end).days))
            if diff < best_diff:
                best, best_diff = c["id"], diff
    return best


_STOP = {"the", "a", "of", "at", "and", "cheer", "dance", "championship", "championships",
         "competition", "classic", "invitational", "2024", "2025", "2026", "2027"}


def match_competition_info(data: dict, comps: List[dict], window_days: int = 3) -> Optional[str]:
    """Match a competition-info email to an existing competition by NAME and DATE.
    Date within the window + any name overlap wins; a strong name match
    (>= 60% of tokens) with no date also counts."""
    words = set(_norm(data.get("name")).split()) - _STOP
    try:
        ev = date.fromisoformat(str(data.get("event_date") or "")[:10])
    except Exception:
        ev = None
    best, best_score = None, 0.0
    for c in comps:
        cw = set(_norm(c.get("name")).split()) - _STOP
        overlap = (len(words & cw) / max(len(words | cw), 1)) if words and cw else 0.0
        date_ok = False
        if ev and c.get("event_date"):
            try:
                start = date.fromisoformat(str(c["event_date"])[:10])
                end = date.fromisoformat(str(c.get("end_date") or c["event_date"])[:10])
                date_ok = start - timedelta(days=window_days) <= ev <= end + timedelta(days=window_days)
            except Exception:
                pass
        if date_ok and (overlap > 0 or not words):
            score = 1.0 + overlap
        elif overlap >= 0.6 and not ev:
            score = overlap
        else:
            continue
        if score > best_score:
            best, best_score = c["id"], score
    return best


_COMP_SCALARS = ("event_time", "meet_time", "meeting_location", "what_to_wear",
                 "spectator_fee", "parking_fee", "location", "address")


def _merge_teams(existing: list, incoming: list) -> list:
    out = list(existing or [])
    seen = {_norm(t.get("name")) for t in out}
    for t in incoming or []:
        if isinstance(t, dict) and t.get("name") and _norm(t["name"]) not in seen:
            out.append({k: t.get(k) for k in ("name", "date", "location", "performance_time")})
            seen.add(_norm(t["name"]))
    return out


async def apply_competition_details(data: dict, competition_id: Optional[str], current_user) -> dict:
    """Write reviewed competition-day details onto an existing competition (only
    the fields the email provided), or create a new competition from them."""
    from core.models import CompetitionCreate
    from routers.competitions import create_competition
    data = dict(data or {})
    if data.get("performance_time") and not data.get("event_time"):
        data["event_time"] = data["performance_time"]
    for k in ("spectator_fee", "parking_fee"):
        try:
            data[k] = float(data[k]) if data.get(k) not in (None, "") else None
        except Exception:
            data[k] = None
    teams = [t for t in (data.get("teams_to_watch") or []) if isinstance(t, dict) and t.get("name")]
    if competition_id:
        member_ids = await _household_user_ids(current_user["id"])
        comp = await db.competitions.find_one({"id": competition_id, "user_id": {"$in": member_ids}}, {"_id": 0})
        if not comp:
            raise HTTPException(status_code=404, detail="Competition not found")
        updates = {k: data[k] for k in _COMP_SCALARS if data.get(k) not in (None, "")}
        # Never overwrite a venue/address the user already set (emails often name a hall).
        for k in ("location", "address"):
            if comp.get(k):
                updates.pop(k, None)
        details = (data.get("day_details") or "").strip()
        if details:
            old = (comp.get("day_details") or "").strip()
            updates["day_details"] = details if not old or details in old else f"{old}\n{details}"
        if teams:
            updates["teams_to_watch"] = _merge_teams(comp.get("teams_to_watch") or [], teams)
        if updates:
            await db.competitions.update_one({"id": competition_id}, {"$set": updates})
        return {"id": competition_id, "created": False, "updated_fields": list(updates.keys())}
    if not data.get("name") or not data.get("event_date"):
        raise HTTPException(status_code=400, detail="A new competition needs a name and date")
    fields = {k: v for k, v in data.items() if k in CompetitionCreate.model_fields and v not in (None, "")}
    fields["teams_to_watch"] = [{k: t.get(k) for k in ("name", "date", "location", "performance_time")} for t in teams]
    comp = await create_competition(CompetitionCreate(**fields), current_user)
    return {"id": comp.id, "created": True}


def is_duplicate_booking(data: dict, existing: List[dict]) -> bool:
    """True if `data` looks like a booking already on the competition:
    same type AND (same confirmation, or same provider on the same primary date)."""
    typ = data.get("type")
    conf = (data.get("confirmation") or "").strip().lower()
    prov = _norm(data.get("provider"))
    bd = _trip_date(data)
    for b in existing:
        if b.get("type") != typ:
            continue
        bconf = (b.get("confirmation") or "").strip().lower()
        if conf and bconf and conf == bconf:
            return True
        if prov and _norm(b.get("provider")) == prov:
            if not bd or _trip_date(b) == bd:
                return True
    return False


def _duplicate_flight_id(data: dict, existing: List[dict]) -> Optional[str]:
    """Id of the existing flight card this import matches (same confirmation,
    a shared flight number + date, or same airline on the same date)."""
    flights = [b for b in existing if b.get("type") == "flight"]
    confs = {(s.get("confirmation") or "").strip().lower() for s in flight_segments(data)} | {(data.get("confirmation") or "").strip().lower()}
    confs.discard("")
    keys = {((s.get("flight_number") or "").replace(" ", "").upper(), str(s.get("depart_time") or "")[:10])
            for s in flight_segments(data) if s.get("flight_number")}
    for b in flights:
        bconfs = {(s.get("confirmation") or "").strip().lower() for s in flight_segments(b)} | {(b.get("confirmation") or "").strip().lower()}
        if confs & (bconfs - {""}):
            return b["id"]
        bkeys = {((s.get("flight_number") or "").replace(" ", "").upper(), str(s.get("depart_time") or "")[:10])
                 for s in flight_segments(b) if s.get("flight_number")}
        if keys & bkeys:
            return b["id"]
    return next((b["id"] for b in flights if is_duplicate_booking(data, [b])), None)


async def _merge_into_flight(booking_id: str, incoming: dict, current_user) -> dict:
    existing = await db.bookings.find_one(
        {"id": booking_id, "user_id": {"$in": await _household_user_ids(current_user["id"])}}, {"_id": 0})
    if not existing or existing.get("type") != "flight":
        raise HTTPException(status_code=404, detail="Flight card not found")
    updates = merge_flight(existing, incoming)
    await db.bookings.update_one({"id": booking_id}, {"$set": updates})
    return {**existing, **updates, "merged": True}                                     #
# --------------------------------------------------------------------------- #
@router.post("/inbox/parse", response_model=List[InboxDraft])
async def parse_inbox(payload: InboxParseRequest, current_user=Depends(get_current_user)):
    if not payload.text and not payload.image_base64:
        raise HTTPException(status_code=400, detail="Paste some text or add a screenshot")
    items = await _parse_with_llm(payload.text, payload.image_base64)
    source = payload.source or "paste"
    raw = payload.text or ""
    if not items:
        return [await _store_unreadable(current_user["id"], source, raw)]
    return await _store_drafts(current_user["id"], source, raw, items)


@router.get("/inbox/drafts", response_model=List[InboxDraft])
async def list_drafts(current_user=Depends(get_current_user)):
    docs = await db.inbox_drafts.find(
        {"user_id": current_user["id"], "status": "pending"}, {"_id": 0}
    ).sort("created_at", -1).to_list(200)
    return [InboxDraft(**d) for d in docs]


@router.post("/inbox/drafts/{draft_id}/confirm")
async def confirm_draft(draft_id: str, payload: InboxConfirmRequest, current_user=Depends(get_current_user)):
    draft = await db.inbox_drafts.find_one(
        {"id": draft_id, "user_id": current_user["id"]}, {"_id": 0}
    )
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")

    if payload.kind == "expense":
        if not payload.expense:
            raise HTTPException(status_code=400, detail="Missing expense details")
        result = await create_expense(payload.expense, current_user)
    elif payload.kind == "booking":
        if not payload.booking:
            raise HTTPException(status_code=400, detail="Missing booking details")
        if payload.merge_booking_id:
            result = await _merge_into_flight(payload.merge_booking_id, payload.booking.model_dump(), current_user)
        else:
            result = await create_booking(payload.booking, current_user)
    elif payload.kind == "payment":
        if not payload.payment:
            raise HTTPException(status_code=400, detail="Missing payment details")
        result = await create_payment(payload.payment, current_user)
    elif payload.kind == "competition":
        result = await apply_competition_details(
            payload.competition or draft.get("data") or {}, payload.competition_id, current_user)
    else:
        raise HTTPException(status_code=400, detail="Choose expense, payment, booking, or competition")

    await db.inbox_drafts.update_one({"id": draft_id}, {"$set": {"status": "confirmed"}})
    return {"ok": True, "kind": payload.kind, "created": result}


@router.get("/inbox/drafts/{draft_id}/dup-check")
async def dup_check(draft_id: str, competition_id: str, current_user=Depends(get_current_user)):
    """Does this booking draft look like one already on the given competition?"""
    draft = await db.inbox_drafts.find_one(
        {"id": draft_id, "user_id": current_user["id"]}, {"_id": 0}
    )
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")
    if draft.get("kind") != "booking":
        return {"duplicate": False, "flights": []}
    existing = await db.bookings.find(
        {"user_id": {"$in": await _household_user_ids(current_user["id"])}, "competition_id": competition_id}, {"_id": 0}
    ).to_list(500)
    data = draft.get("data") or {}
    flights = []
    if (data.get("type") or "flight") == "flight":
        dup_id = _duplicate_flight_id(data, existing)
        for b in existing:
            if b.get("type") != "flight":
                continue
            segs = sorted_segments(b)
            route = " → ".join(x for x in [segs[0].get("depart_airport"), segs[0].get("arrive_airport")] if x) if segs else ""
            flights.append({"id": b["id"], "label": " · ".join(x for x in [b.get("provider") or "Flight", route] if x),
                            "match": b["id"] == dup_id})
        flights.sort(key=lambda f: not f["match"])
    return {"duplicate": is_duplicate_booking(data, existing), "flights": flights}


@router.post("/inbox/drafts/confirm-all")
async def confirm_all_drafts(payload: InboxConfirmAllRequest, current_user=Depends(get_current_user)):
    """Add every pending draft in one tap.

    Expense drafts auto-attach to the athlete named on the receipt when we can
    match one; otherwise they use the chosen athlete. Booking drafts auto-attach
    to the competition whose dates line up with the trip; otherwise they use the
    chosen competition. Bookings that already exist on their competition are
    skipped as duplicates. Anything still missing what it needs is left behind
    and reported as skipped."""
    from core.models import ExpenseCreate, BookingCreate, PaymentCreate

    uid = current_user["id"]
    drafts = await db.inbox_drafts.find(
        {"user_id": uid, "status": "pending"}, {"_id": 0}
    ).sort("created_at", 1).to_list(200)

    athletes = await db.athletes.find({"user_id": uid}, {"_id": 0, "id": 1, "name": 1}).to_list(500)
    comps = await db.competitions.find(
        {"user_id": uid}, {"_id": 0, "id": 1, "name": 1, "event_date": 1, "end_date": 1}
    ).to_list(500)
    # For auto-mark-paid: match payment drafts to an open expense.
    has_payment = any(d.get("kind") == "payment" for d in drafts)
    expenses: list = []
    paid_map: dict = {}
    if has_payment:
        expenses = await db.expenses.find(
            {"user_id": uid}, {"_id": 0, "id": 1, "athlete_id": 1, "amount": 1}
        ).to_list(2000)
        paid_map = await _build_paid_map(uid)
    # Lazy cache of existing bookings per competition (for the duplicate guard).
    existing_cache: dict[str, list] = {}

    async def _existing(comp_id: str) -> list:
        if comp_id not in existing_cache:
            existing_cache[comp_id] = await db.bookings.find(
                {"user_id": {"$in": await _household_user_ids(uid)}, "competition_id": comp_id}, {"_id": 0}
            ).to_list(500)
        return existing_cache[comp_id]

    created = 0
    skipped: List[str] = []
    duplicates: List[str] = []
    for d in drafts:
        data = d.get("data") or {}
        try:
            if d.get("kind") == "expense":
                amount = data.get("amount")
                athlete_id = match_athlete(data, athletes) or payload.athlete_id
                if not athlete_id or amount in (None, "", 0):
                    skipped.append(d.get("summary") or "Expense")
                    continue
                exp = ExpenseCreate(
                    athlete_id=athlete_id,
                    category=data.get("category") or "Misc",
                    amount=float(amount),
                    incurred_on=data.get("incurred_on") or date.today().isoformat(),
                    due_date=data.get("due_date") or None,
                    note=" — ".join([x for x in [data.get("vendor"), data.get("note")] if x]) or None,
                )
                await create_expense(exp, current_user)
            elif d.get("kind") == "payment":
                amount = data.get("amount")
                athlete_id = match_athlete(data, athletes) or payload.athlete_id
                if not athlete_id or amount in (None, "", 0):
                    skipped.append(d.get("summary") or "Payment")
                    continue
                matched_exp = match_payment_expense(athlete_id, amount, expenses, paid_map)
                pay = PaymentCreate(
                    athlete_id=athlete_id,
                    amount=float(amount),
                    paid_on=data.get("paid_on") or date.today().isoformat(),
                    method=data.get("method") or None,
                    note=" — ".join([x for x in [data.get("payee"), data.get("note")] if x]) or None,
                    applied_expense_ids=[matched_exp] if matched_exp else [],
                )
                await create_payment(pay, current_user)
                if matched_exp:
                    # Reflect the new paid amount for subsequent payment matches.
                    paid_map[matched_exp] = paid_map.get(matched_exp, 0.0) + float(amount)
            elif d.get("kind") == "competition":
                comp_id = data.get("matched_competition_id") or match_competition_info(data, comps)
                if not comp_id and not (data.get("name") and data.get("event_date")):
                    skipped.append(d.get("summary") or "Competition")
                    continue
                await apply_competition_details(data, comp_id, current_user)
            elif d.get("kind") == "booking":
                comp_id = match_competition(data, comps) or payload.competition_id
                if not comp_id:
                    skipped.append(d.get("summary") or "Travel")
                    continue
                if (data.get("type") or "flight") == "flight":
                    dup_id = _duplicate_flight_id(data, await _existing(comp_id))
                    if dup_id:
                        # Same trip already has this flight card — fill it in
                        # (airfare, paid, missing legs) instead of skipping.
                        merged = await _merge_into_flight(dup_id, data, current_user)
                        existing_cache[comp_id] = [merged if b.get("id") == dup_id else b for b in existing_cache[comp_id]]
                        await db.inbox_drafts.update_one({"id": d["id"]}, {"$set": {"status": "confirmed"}})
                        created += 1
                        continue
                if is_duplicate_booking(data, await _existing(comp_id)):
                    duplicates.append(d.get("summary") or "Travel")
                    await db.inbox_drafts.update_one({"id": d["id"]}, {"$set": {"status": "dismissed"}})
                    continue
                booking_data = {k: v for k, v in data.items() if k in BookingCreate.model_fields}
                booking_data["competition_id"] = comp_id
                booking_data["type"] = data.get("type") or "flight"
                bk = BookingCreate(**booking_data)
                result = await create_booking(bk, current_user)
                existing_cache.setdefault(comp_id, []).append(
                    result.model_dump() if hasattr(result, "model_dump") else dict(result)
                )
            else:
                skipped.append(d.get("summary") or "Unknown item")
                continue
            await db.inbox_drafts.update_one({"id": d["id"]}, {"$set": {"status": "confirmed"}})
            created += 1
        except Exception:
            skipped.append(d.get("summary") or "Item")

    return {"ok": True, "created": created, "skipped": skipped, "duplicates": duplicates}


@router.delete("/inbox/drafts/{draft_id}")
async def dismiss_draft(draft_id: str, current_user=Depends(get_current_user)):
    res = await db.inbox_drafts.delete_one({"id": draft_id, "user_id": current_user["id"]})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Draft not found")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Email forwarding: a unique address per user + SendGrid Inbound Parse webhook #
# --------------------------------------------------------------------------- #
@router.get("/inbox/address")
async def inbox_address(current_user=Depends(get_current_user)):
    domain = os.environ.get("INBOUND_EMAIL_DOMAIN", "").strip()
    token = current_user.get("inbox_token")
    if not token:
        token = secrets.token_hex(8)
        await db.users.update_one({"id": current_user["id"]}, {"$set": {"inbox_token": token}})
    address = f"add+{token}@{domain}" if domain else None
    return {"address": address, "configured": bool(domain)}


def _verify_sendgrid_signature(raw_body: bytes, signature: str, timestamp: str) -> bool:
    """Verify SendGrid Inbound Parse webhook signature (ECDSA over timestamp+body).

    Only enforced when SENDGRID_PARSE_PUBLIC_KEY is configured; otherwise (dev /
    not-yet-set-up) we accept the request so the in-app flow keeps working.
    """
    pub_b64 = os.environ.get("SENDGRID_PARSE_PUBLIC_KEY", "").strip()
    if not pub_b64:
        return True  # verification not configured yet
    if not signature or not timestamp:
        return False
    try:
        if abs(time.time() - int(timestamp)) > 300:  # reject stale (>5 min)
            return False
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        public_key = serialization.load_der_public_key(base64.b64decode(pub_b64))
        public_key.verify(
            base64.b64decode(signature),
            timestamp.encode() + raw_body,
            ec.ECDSA(hashes.SHA256()),
        )
        return True
    except Exception:
        return False


@router.post("/inbox/inbound-email")
async def inbound_email(request: Request):
    """SendGrid Inbound Parse posts a multipart form here. We verify the webhook
    signature, resolve the user from the plus-token in the recipient address,
    then draft the email."""
    raw_body = await request.body()  # cached so request.form() can still parse
    sig = request.headers.get("X-Twilio-Email-Event-Webhook-Signature", "")
    ts = request.headers.get("X-Twilio-Email-Event-Webhook-Timestamp", "")
    if not _verify_sendgrid_signature(raw_body, sig, ts):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    form = await request.form()
    to = str(form.get("to", "") or form.get("envelope", ""))
    m = re.search(r"add\+([a-f0-9]+)@", to)
    if not m:
        raise HTTPException(status_code=400, detail="Unrecognized recipient")
    token = m.group(1)
    user = await db.users.find_one({"inbox_token": token}, {"_id": 0, "id": 1})
    if not user:
        raise HTTPException(status_code=404, detail="Unknown inbox")

    subject = str(form.get("subject", "") or "")
    text_body = str(form.get("text", "") or "")
    if not text_body:
        text_body = _strip_html(str(form.get("html", "") or ""))
    raw = (subject + "\n\n" + text_body).strip()
    items = await _parse_with_llm(raw, None)
    if items:
        await _store_drafts(user["id"], "email", raw, items)
    else:
        await _store_unreadable(user["id"], "email", raw)
    return {"ok": True}
