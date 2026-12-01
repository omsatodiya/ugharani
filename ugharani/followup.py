"""The follow-up desk: the owner's rules, customer contacts, the call log, and who to call today.

This is the job of the person a trader pays to chase payments: call when a bill
falls due, call again every few days, wait while a promise is still good, and
leave big amounts and disputes to the owner.
"""

import json
import sqlite3
from datetime import date, datetime, time, timedelta

from ugharani import clock, reminders

# Every setting is stored as text; TYPES says how to read it back.
DEFAULTS = {
    "business_name": "Genius Polyplast",
    "business_name_spoken": "જીનિયસ પોલીપ્લાસ્ટ",  # how the agent says it (Timbre reads Gujarati script best)
    "business_place": "ગોંડલ, રાજકોટ",
    "products": "PVC, CPVC અને UPVC પાઇપ ફિટિંગ્સ, બ્રાસ ફિટિંગ્સ અને વાલ્વ",
    "agent_name": "કાવ્યા",         # who the agent says it is
    "owner_name": "શેઠ",             # how the agent refers to the owner
    "disclose_ai": "1",             # her intro says she is the business's automatic assistant
    "remind_after_days": "0",       # first call this many days after the due date
    "repeat_every_days": "3",       # then again after this many days without payment
    "handover_amount": "200000",    # dues at or above this go to the owner after the call
    "tone": "gentle",               # gentle | firm
    "auto_calls": "1",              # master switch for automatic calls
    # What the agent may agree to on her own; anything more, the owner calls back.
    "promise_days": "7",            # a date for the whole payment at most this many days ahead
    "split_days": "15",             # part payments, if the last part comes within this many days
    # When automatic calls go out (the owner's "call now" works any time).
    "call_hours": "10:00-13:00,16:00-19:30",
    "call_on_sunday": "0",
    "holidays": "",                 # YYYY-MM-DD, comma separated: festival days, no calls
}
TYPES = {"remind_after_days": int, "repeat_every_days": int, "handover_amount": int, "auto_calls": bool,
         "promise_days": int, "split_days": int, "call_on_sunday": bool, "disclose_ai": bool}
TONES = {"gentle", "firm"}
OUTCOMES = {"promised", "paid", "dispute", "callback", "handover", "refused", "unclear"}


# ---------- settings ----------

def get_settings(conn: sqlite3.Connection) -> dict:
    stored = dict(conn.execute("SELECT key, value FROM settings").fetchall())
    out = {}
    for key, default in DEFAULTS.items():
        raw = stored.get(key, default)
        kind = TYPES.get(key, str)
        out[key] = raw == "1" if kind is bool else kind(raw)
    return out


def update_settings(conn: sqlite3.Connection, changes: dict) -> dict:
    """Validate and save the owner's changes; unknown keys are rejected."""
    merged = {**get_settings(conn), **changes}
    if int(merged["split_days"]) < int(merged["promise_days"]):
        raise ValueError("split_days can't be less than promise_days")
    for key, value in changes.items():
        if key not in DEFAULTS:
            raise ValueError(f"unknown setting {key!r}")
        kind = TYPES.get(key, str)
        if kind is bool:
            text = "1" if value in (True, 1, "1", "true") else "0"
        elif kind is int:
            if int(value) < 0:
                raise ValueError(f"{key} can't be negative")
            text = str(int(value))
        else:
            text = str(value).strip()
            if not text and key != "holidays":
                raise ValueError(f"{key} can't be empty")
            if key == "tone" and text not in TONES:
                raise ValueError(f"tone must be one of {sorted(TONES)}")
            if key == "call_hours":
                _hours(text)  # (raises if malformed)
            if key == "holidays":
                text = ",".join(date.fromisoformat(d.strip()).isoformat() for d in text.split(",") if d.strip())
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, text))
    conn.commit()
    return get_settings(conn)


def _hours(text: str) -> list[tuple[time, time]]:
    """'10:00-13:00,16:00-19:30' -> [(10:00, 13:00), (16:00, 19:30)]."""
    spans = []
    for part in text.split(","):
        try:
            start, end = (time.fromisoformat(t.strip()) for t in part.split("-"))
        except ValueError:
            raise ValueError(f"call_hours: {part.strip()!r} is not like 10:00-13:00") from None
        if start >= end:
            raise ValueError(f"call_hours: {part.strip()!r} ends before it starts")
        spans.append((start, end))
    return spans


def calling_time(rules: dict, now: datetime) -> bool:
    """May an automatic call go out now? Not outside the call hours, on Sundays or festival days."""
    if now.weekday() == 6 and not rules["call_on_sunday"]:
        return False
    if now.date().isoformat() in rules["holidays"].split(","):
        return False
    return any(start <= now.time() < end for start, end in _hours(rules["call_hours"]))


# ---------- customers ----------

def upsert_customer(conn: sqlite3.Connection, name: str, phone: str | None = None,
                    deals_with: str | None = None, auto_call: bool | None = None,
                    firm: str | None = None, city: str | None = None) -> None:
    conn.execute("INSERT OR IGNORE INTO customers (name) VALUES (?)", (name,))
    for column, value in (("phone", phone), ("deals_with", deals_with), ("firm", firm), ("city", city)):
        if value is not None:
            conn.execute(f"UPDATE customers SET {column} = ? WHERE name = ?", (value.strip() or None, name))
    if auto_call is not None:
        conn.execute("UPDATE customers SET auto_call = ? WHERE name = ?", (int(auto_call), name))
    conn.commit()


def customers(conn: sqlite3.Connection) -> list[dict]:
    """Everyone in the ledger or the contact list, with balance, contact and last call."""
    contacts = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM customers")}
    owed = {b["buyer"]: b for b in reminders.balances(conn)}
    bills: dict[str, list[dict]] = {}
    for credit in reminders.open_credits(conn):  # oldest first
        bills.setdefault(credit.buyer, []).append({"amount": credit.amount, "due_date": credit.due_date.isoformat()})
    out = []
    for name in dict.fromkeys([*owed, *contacts]):
        c = contacts.get(name, {})
        b = owed.get(name, {})
        last = last_call(conn, name)
        out.append({
            "name": name,
            "firm": c.get("firm"),
            "city": c.get("city"),
            "phone": c.get("phone"),
            "deals_with": c.get("deals_with"),
            "auto_call": bool(c.get("auto_call", 1)),
            "balance": b.get("balance", 0),
            "earliest_due": b.get("earliest_due"),
            "bills": bills.get(name, []),  # open bills (what is still unpaid of each), oldest first
            "last_call": last,
        })
    return out


# ---------- calls ----------

def _call(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    call = dict(row)
    call["transcript"] = json.loads(call["transcript"]) if call["transcript"] else []
    call["flags"] = json.loads(call["flags"]) if call.get("flags") else []
    call["audit"] = json.loads(call["audit"]) if call.get("audit") else []
    call["timings"] = json.loads(call["timings"]) if call.get("timings") else []
    return call


def start_call(conn: sqlite3.Connection, customer: str, amount_due: int, trigger: str = "manual",
               when: datetime | None = None) -> int:
    # Local time, not SQLite's UTC default: "called today" must mean the trader's today.
    when = when or clock.now()
    cur = conn.execute("INSERT INTO calls (customer, trigger, amount_due, created_at) VALUES (?, ?, ?, ?)",
                       (customer, trigger, amount_due, when.isoformat(timespec="seconds")))
    conn.commit()
    return cur.lastrowid


def get_call(conn: sqlite3.Connection, call_id: int) -> dict | None:
    return _call(conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone())


def last_call(conn: sqlite3.Connection, customer: str, before: int | None = None) -> dict | None:
    """The customer's latest call, or the latest one before call id `before`."""
    return _call(conn.execute("SELECT * FROM calls WHERE customer = ? AND id < ? ORDER BY id DESC LIMIT 1",
                              (customer, before if before is not None else 2**62)).fetchone())


def list_calls(conn: sqlite3.Connection, limit: int = 50, timed: bool = False) -> list[dict]:
    """Newest first; `timed`: only calls with saved answer timings (live.TurnTiming)."""
    where = "WHERE timings IS NOT NULL AND timings != '[]' " if timed else ""
    return [_call(r) for r in conn.execute(f"SELECT * FROM calls {where}ORDER BY id DESC LIMIT ?", (limit,))]


def set_status(conn: sqlite3.Connection, call_id: int, status: str) -> None:
    ended = status in ("completed", "missed", "declined", "failed")
    conn.execute("UPDATE calls SET status = ?, ended_at = CASE WHEN ? THEN ? ELSE ended_at END WHERE id = ?",
                 (status, ended, clock.now().isoformat(timespec="seconds"), call_id))
    conn.commit()


def end_live_call(conn: sqlite3.Connection, call_id: int, transcript: list[dict], ok: bool = True,
                  flags: list[str] | None = None, timings: list[dict] | None = None) -> None:
    """The line dropped or someone hung up: keep what was said, anything the checker stopped,
    and how long each answer took. Notes are added after (finish_call)."""
    conn.execute("UPDATE calls SET status = ?, transcript = ?, flags = ?, timings = ?, ended_at = ? "
                 "WHERE id = ? AND status = 'in_progress'",
                 ("completed" if ok else "failed", json.dumps(transcript, ensure_ascii=False),
                  json.dumps(flags or [], ensure_ascii=False), json.dumps(timings or []),
                  clock.now().isoformat(timespec="seconds"), call_id))
    conn.commit()


def finish_call(conn: sqlite3.Connection, call_id: int, *, transcript: list[dict], outcome: str,
                summary: str, promised_amount: int | None = None, promised_date: date | None = None,
                recording: str | None = None, owner_action: str | None = None,
                payment_mode: str | None = None) -> None:
    """Store what the call achieved: the agent's notes in 'the sheet'."""
    if outcome not in OUTCOMES:
        raise ValueError(f"unknown outcome {outcome!r}")
    conn.execute(
        """UPDATE calls SET status = 'completed', outcome = ?, summary = ?, transcript = ?,
               promised_amount = ?, promised_date = ?, recording = ?, owner_action = ?, payment_mode = ?,
               ended_at = COALESCE(ended_at, ?) WHERE id = ?""",
        (outcome, summary, json.dumps(transcript, ensure_ascii=False), promised_amount,
         promised_date.isoformat() if promised_date else None, recording, owner_action, payment_mode,
         clock.now().isoformat(timespec="seconds"), call_id),
    )
    conn.commit()


def set_audit(conn: sqlite3.Connection, call_id: int, found: list[str]) -> None:
    """What the after-call check found she said (guard.audit): the owner may need to call."""
    conn.execute("UPDATE calls SET audit = ? WHERE id = ?", (json.dumps(found, ensure_ascii=False), call_id))
    conn.commit()


# ---------- who to call ----------

def _call_day(call: dict) -> date:
    return date.fromisoformat(call["created_at"][:10])


def to_call(conn: sqlite3.Connection, today: date) -> list[dict]:
    """Customers the agent should call today, most overdue first, each with the reason.

    - first call `remind_after_days` after the oldest unpaid due date
    - while a promise is still in the future, wait; once it passes unpaid, call
    - a call that didn't get through, or asked to be called later, is tried again the next day
    - otherwise call again every `repeat_every_days`
    - never: auto calls off (globally or for this customer), or the owner took it over
    """
    rules = get_settings(conn)
    if not rules["auto_calls"]:
        return []
    out = []
    for c in customers(conn):
        if c["balance"] <= 0 or not c["earliest_due"] or not c["auto_call"]:
            continue
        due = date.fromisoformat(c["earliest_due"])
        if today < due + timedelta(days=rules["remind_after_days"]):
            continue
        last = c["last_call"]
        reason = "overdue" if due < today else "due_today"
        if last:
            if last["status"] in ("ringing", "in_progress") or last["outcome"] in ("handover", "dispute"):
                continue  # already on the phone, or the owner's to handle now
            if last["status"] in ("missed", "declined", "failed"):
                if (today - _call_day(last)).days < 1:
                    continue
                reason = "retry"  # didn't get through: try again the next day
            elif last["outcome"] == "callback":
                if (today - _call_day(last)).days < 1:
                    continue
                reason = "callback"  # asked to be called later: the next day, not in a few days
            elif last["promised_date"]:
                promised = date.fromisoformat(last["promised_date"])
                if today <= promised:
                    continue
                reason = "promise_missed"
            elif (today - _call_day(last)).days < rules["repeat_every_days"]:
                continue
        out.append({"customer": c["name"], "phone": c["phone"], "amount": c["balance"],
                    "due_date": c["earliest_due"], "reason": reason})
    return sorted(out, key=lambda x: x["due_date"])
