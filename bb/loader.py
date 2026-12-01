"""Load the event workbook and validate it before anything is sent.

Rule from the brief: if the file is incomplete or doesn't make sense, the host is
told clearly what's wrong and NOTHING goes out to guests. So we collect every
problem (not just the first) and return them together.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import openpyxl

from .models import Event, Guest
from .themes import resolve_theme, theme_names

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
GUEST_COLUMNS = ["guest_id", "name", "email", "vip"]
EVENT_COLUMNS = [
    "event_id", "event_name", "venue_capacity", "host_email",
    "reminder_gap_minutes", "rsvp_window_minutes",
]
VIP_TRUE = {"yes", "y", "true", "1"}
VIP_FALSE = {"no", "n", "false", "0", ""}
MAX_WINDOW_MINUTES = 120  # owner expects the final headcount within two hours of upload


@dataclass
class LoadResult:
    event: Optional[Event] = None
    guests: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    # Best-effort values so we can still email the host about errors.
    event_id_hint: Optional[str] = None
    host_email_hint: Optional[str] = None

    @property
    def ok(self) -> bool:
        return not self.errors and self.event is not None


def _clean(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _norm_header(h) -> str:
    """'Guest ID', 'guest-id', ' GUEST_ID ' -> 'guest_id' (harmless formatting differences only)."""
    return re.sub(r"[\s\-]+", "_", _clean(h).lower()).strip("_")


def _find_sheet(wb, name: str):
    for ws in wb.worksheets:
        if ws.title.strip().lower() == name.lower():
            return ws
    return None


def _read_table(ws, required: list, sheet_label: str, errors: list, optional: tuple = ()):
    """Return list of (row_number, {col: value}) for non-blank rows (optional columns read if present)."""
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        errors.append(f"Sheet '{sheet_label}' is empty (no header row).")
        return []
    header = [_norm_header(h) for h in rows[0]]
    missing = [c for c in required if c not in header]
    if missing:
        errors.append(f"Sheet '{sheet_label}' is missing column(s): {', '.join(missing)}.")
        return []
    idx = {c: header.index(c) for c in required}
    idx.update({c: header.index(c) for c in optional if c in header})
    out = []
    for n, r in enumerate(rows[1:], start=2):
        values = {c: (r[i] if i < len(r) else None) for c, i in idx.items()}
        if all(_clean(values[c]) == "" for c in required):
            continue  # skip fully blank rows
        out.append((n, values))
    return out


def _positive_int(value, label: str, errors: list) -> Optional[int]:
    s = _clean(value)
    if s == "":
        errors.append(f"Event: '{label}' is missing.")
        return None
    try:
        f = float(s)
    except ValueError:
        errors.append(f"Event: '{label}' must be a whole number, got '{s}'.")
        return None
    if not f.is_integer() or f <= 0:
        errors.append(f"Event: '{label}' must be a positive whole number, got '{s}'.")
        return None
    return int(f)


def load_workbook(path: str | Path) -> LoadResult:
    res = LoadResult()
    path = Path(path)
    if not path.exists():
        res.errors.append(f"File not found: {path}")
        return res
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
    except Exception as e:  # corrupt / not an xlsx
        res.errors.append(f"Could not open the file as an Excel workbook ({type(e).__name__}).")
        return res

    guests_ws = _find_sheet(wb, "Guests")
    event_ws = _find_sheet(wb, "Event")
    if guests_ws is None:
        res.errors.append("Missing sheet 'Guests'.")
    if event_ws is None:
        res.errors.append("Missing sheet 'Event'.")

    # ---------- Event sheet ----------
    event = None
    if event_ws is not None:
        n_hdr = len(res.errors)
        rows = _read_table(event_ws, EVENT_COLUMNS, "Event", res.errors, optional=("theme",))
        if not rows and len(res.errors) == n_hdr:
            res.errors.append("Sheet 'Event' has no event row.")
        elif len(rows) > 1:
            res.errors.append(f"Sheet 'Event' must have exactly one event row, found {len(rows)}.")
        if len(rows) >= 1:
            _, ev = rows[0]
            n_before = len(res.errors)
            event_id = _clean(ev["event_id"])
            event_name = _clean(ev["event_name"])
            host_email = _clean(ev["host_email"])
            res.event_id_hint = event_id or None
            if host_email and EMAIL_RE.match(host_email):
                res.host_email_hint = host_email
            if not event_id:
                res.errors.append("Event: 'event_id' is missing.")
            elif not re.match(r"^[A-Za-z0-9_-]+$", event_id):
                res.errors.append(f"Event: 'event_id' '{event_id}' should only use letters, numbers, '-' or '_'.")
            if not event_name:
                res.errors.append("Event: 'event_name' is missing.")
            if not host_email:
                res.errors.append("Event: 'host_email' is missing.")
            elif not EMAIL_RE.match(host_email):
                res.errors.append(f"Event: 'host_email' '{host_email}' is not a valid email address.")
            cap = _positive_int(ev["venue_capacity"], "venue_capacity", res.errors)
            gap = _positive_int(ev["reminder_gap_minutes"], "reminder_gap_minutes", res.errors)
            win = _positive_int(ev["rsvp_window_minutes"], "rsvp_window_minutes", res.errors)
            if gap and win:
                if gap >= win:
                    res.errors.append(
                        f"Event: reminder_gap_minutes ({gap}) must be shorter than rsvp_window_minutes "
                        f"({win}), otherwise no reminder can ever be sent.")
                if win > MAX_WINDOW_MINUTES:
                    res.errors.append(
                        f"Event: rsvp_window_minutes ({win}) is over {MAX_WINDOW_MINUTES}; the final headcount "
                        f"is expected within two hours of upload.")
            theme_raw = _clean(ev.get("theme"))
            theme = resolve_theme(theme_raw)
            if theme is None:
                res.errors.append(f"Event: unknown theme '{theme_raw}'. Use one of: {theme_names()} "
                                  f"(or leave it blank).")
            if len(res.errors) == n_before:
                event = Event(event_id, event_name, cap, host_email, gap, win, theme)

    # ---------- Guests sheet ----------
    guests = []
    if guests_ws is not None:
        n_hdr = len(res.errors)
        rows = _read_table(guests_ws, GUEST_COLUMNS, "Guests", res.errors)
        header_ok = len(res.errors) == n_hdr
        if header_ok and not rows:
            res.errors.append("Sheet 'Guests' has no guests (the guest list is empty).")
        seen_ids, seen_emails = {}, {}
        for n, g in rows:
            gid = _clean(g["guest_id"])
            name = _clean(g["name"])
            email = _clean(g["email"])
            vip_raw = _clean(g["vip"]).lower()
            where = f"Guests row {n}" + (f" ({gid})" if gid else "")
            row_ok = True
            if not gid:
                res.errors.append(f"{where}: 'guest_id' is missing."); row_ok = False
            elif gid in seen_ids:
                res.errors.append(f"{where}: duplicate guest_id '{gid}' (also on row {seen_ids[gid]})."); row_ok = False
            else:
                seen_ids[gid] = n
            if not email:
                res.errors.append(f"{where}: guest has no email address."); row_ok = False
            elif not EMAIL_RE.match(email):
                res.errors.append(f"{where}: '{email}' is not a valid email address."); row_ok = False
            elif email.lower() in seen_emails:
                res.errors.append(
                    f"{where}: email '{email}' is used by another guest (row {seen_emails[email.lower()]}).")
                row_ok = False
            else:
                seen_emails[email.lower()] = n
            if vip_raw in VIP_TRUE:
                vip = True
            elif vip_raw in VIP_FALSE:
                vip = False
            else:
                res.errors.append(f"{where}: 'vip' must be Yes or No, got '{_clean(g['vip'])}'."); row_ok = False
                vip = False
            if row_ok:
                guests.append(Guest(gid, name or "Guest", email, vip, n))

    if not res.errors:
        res.event = event
        res.guests = guests
    return res


REPLY_COLS = {"minute": ("minute", "minutes", "time", "t", "at_minute", "minutes_after_start"),
              "guest": ("guest_id", "guest", "id", "email", "from", "guest_email"),
              "body": ("reply", "body", "message", "text", "response", "reply_text")}


def load_replies(path: str | Path) -> tuple[list, list]:
    """Optional 'Replies' sheet for offline test runs: one row per guest reply.

    Columns (any of the listed names): minute, guest_id or email, reply.
    Returns (replies, problems). A missing sheet is not an error: it just means no replies.
    """
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
    except Exception:
        return [], []
    ws = _find_sheet(wb, "Replies")
    if ws is None:
        return [], []
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], []
    header = [_norm_header(h) for h in rows[0]]
    idx = {}
    for key, names in REPLY_COLS.items():
        idx[key] = next((header.index(n) for n in names if n in header), None)
    if idx["guest"] is None or idx["body"] is None:
        return [], ["Sheet 'Replies' needs a guest_id (or email) column and a reply column."]
    out, problems = [], []
    for n, r in enumerate(rows[1:], start=2):
        get = lambda k: _clean(r[idx[k]]) if idx[k] is not None and idx[k] < len(r) else ""
        guest, body, minute = get("guest"), get("body"), get("minute") or "0"
        if not guest and not body:
            continue
        try:
            m = float(minute)
        except ValueError:
            problems.append(f"Replies row {n}: minute '{minute}' is not a number; row skipped.")
            continue
        out.append({"minute": m, "guest_id": guest, "body": body})
    return out, problems


def format_errors(res: LoadResult) -> str:
    lines = [
        "The guest list could not be processed, so NO emails have been sent to any guest.",
        "",
        "Please fix the following and upload the file again:",
        "",
    ]
    lines += [f"  {i}. {e}" for i, e in enumerate(res.errors, 1)]
    return "\n".join(lines)
