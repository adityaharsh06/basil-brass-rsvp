"""Web front-end (deployed on Vercel).

Serverless functions can't run a 45-minute Gmail polling loop, so the hosted app
exposes the same engine in simulation mode: upload a workbook, see validation,
script guest replies, and watch every email + the Final headcount the system
would produce. The live Gmail run is `python main.py run <file>` (see README).
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import sys
import tempfile
from pathlib import Path

from flask import Flask, jsonify, request, send_file

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bb import templates as T  # noqa: E402
from bb.engine import FakeClock, RealClock, RSVPEngine  # noqa: E402
from bb.models import Event, Guest  # noqa: E402
from bb.loader import format_errors, load_workbook  # noqa: E402
from bb.mailer import FakeMailer, GmailMailer  # noqa: E402
from bb.store import STATE_PREFIX, GmailDraftStore, list_state_drafts  # noqa: E402
from bb.parser import ClaudeParser, RuleParser  # noqa: E402

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # 2 MB uploads

DEMO_XLSX = ROOT / "samples" / "demo_event.xlsx"
TEMPLATE_XLSX = ROOT / "samples" / "BasilBrass_Input_Template.xlsx"
DEMO_SCENARIO = ROOT / "samples" / "demo_scenario.json"
MAX_REPLIES = 300


def claude_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def live_available() -> bool:
    # Live mode sends real email, so it is off unless both Gmail credentials and a passcode are set.
    return GmailMailer.env_configured() and bool(os.environ.get("APP_PASSCODE"))


def get_parser(choice: str):
    if choice == "claude" and claude_available():
        return ClaudeParser(model=os.environ.get("BB_MODEL", "claude-opus-5-5"))
    return RuleParser()


def kind_of(key: str) -> str:
    head = key.split(":")[0]
    return {"invite": "Invitation", "reminder1": "Reminder 1", "reminder2": "Reminder 2",
            "clarify": "Clarification", "ack": "Acknowledgement", "escalation": "Escalation",
            "final": "Final headcount", "confirm": "Confirmation", "waitlist": "Waitlist"}.get(head, head)


def _load_uploaded(tmpdir: Path):
    f = request.files.get("workbook")
    if f and f.filename:
        if not f.filename.lower().endswith((".xlsx", ".xlsm")):
            return None, {"ok": False, "errors": ["Please upload an .xlsx Excel file."]}
        p = tmpdir / "upload.xlsx"
        f.save(p)
        return p, None
    return DEMO_XLSX, None


def _rejection(res):
    payload = {"ok": False, "errors": res.errors}
    if res.host_email_hint:
        payload["host_email"] = {"to": res.host_email_hint, "subject": T.validation_subject(res.event_id_hint),
                                 "body": format_errors(res)}
    return payload


@app.get("/")
def index():
    # Never let browsers reuse an old copy: Vercel builds give files a fixed mtime, so
    # ETag/Last-Modified checks would keep serving a stale page after a redeploy.
    resp = send_file(ROOT / "web" / "index.html", etag=False, last_modified=None, max_age=0)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/config")
def config():
    return jsonify({"claude_available": claude_available(), "live_available": live_available(),
                    "scenario": json.loads(DEMO_SCENARIO.read_text(encoding="utf-8"))})


@app.get("/api/demo.xlsx")
def demo_xlsx():
    return send_file(DEMO_XLSX, as_attachment=True, download_name="demo_event.xlsx")


@app.get("/api/template.xlsx")
def template_xlsx():
    return send_file(TEMPLATE_XLSX, as_attachment=True, download_name="BasilBrass_Input_Template.xlsx")


@app.get("/api/live-demo.xlsx")
def live_demo_xlsx():
    return send_file(ROOT / "samples" / "live_demo_event.xlsx", as_attachment=True,
                     download_name="live_demo_event.xlsx")


@app.post("/api/validate")
def validate():
    with tempfile.TemporaryDirectory() as td:
        path, err = _load_uploaded(Path(td))
        if err:
            return jsonify(err)
        res = load_workbook(path)
        if not res.ok:
            return jsonify(_rejection(res))
        e = res.event
        return jsonify({"ok": True, "event": e.__dict__,
                        "guests": [{"guest_id": g.guest_id, "name": g.name, "email": g.email, "vip": g.vip}
                                   for g in res.guests]})


@app.post("/api/simulate")
def simulate():
    try:
        replies = json.loads(request.form.get("replies") or "[]")
        assert isinstance(replies, list)
    except Exception:
        return jsonify({"ok": False, "errors": ["Replies must be a JSON list."]}), 400
    replies = replies[:MAX_REPLIES]
    strict = request.form.get("strict_order") == "true"
    parser = get_parser(request.form.get("parser", "rules"))
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        path, err = _load_uploaded(td)
        if err:
            return jsonify(err)
        res = load_workbook(path)
        if not res.ok:
            return jsonify(_rejection(res))
        clock = FakeClock()
        mailer = FakeMailer(clock)
        engine = RSVPEngine(res.event, res.guests, mailer, parser, clock, state_dir=td / "state",
                            strict_order=strict)
        by_id = {g.guest_id: g for g in res.guests}
        start = clock.now()
        skipped = []
        for r in replies:
            g = by_id.get(str(r.get("guest_id", "")).strip())
            try:
                minute = float(r.get("minute", 0))
            except (TypeError, ValueError):
                minute = -1
            body = str(r.get("body", ""))[:4000]
            if g is None or minute < 0 or not body.strip():
                skipped.append(r)
                continue
            mailer.deliver(g.email, body, at=start + minute * 60)
        while not engine.tick():
            clock.advance(minutes=1)
        email_to_id = {g.email.lower(): g.guest_id for g in res.guests}
        emails = [{"minute": round((e.at - start) / 60), "to": e.to, "guest_id": email_to_id.get(e.to.lower()),
                   "subject": e.subject, "body": e.body, "kind": kind_of(k)}
                  for e, k in zip(mailer.outbox, engine.sent_log)]
        audit = engine.audit_records()
        interpretations = [{"minute": round((a["t"] - start) / 60), "guest_id": a["guest"], "intent": a["intent"],
                            "party_size": a["party_size"], "dietary": a["dietary"], "parser": a["parser"]}
                           for a in audit if a["kind"] == "reply"]
        ignored = [a for a in audit if a["kind"].startswith("ignored")]
        states = [{"guest_id": g.guest_id, "name": g.name, "vip": g.vip,
                   "status": engine.states[g.guest_id].final_status, "seats": engine.states[g.guest_id].seats,
                   "dietary": engine.states[g.guest_id].dietary,
                   "reminders": engine.states[g.guest_id].reminders_sent} for g in res.guests]
        return jsonify({"ok": True, "event": res.event.__dict__, "emails": emails, "final_report": engine.final_report,
                        "states": states, "interpretations": interpretations,
                        "ignored": len(ignored), "skipped": len(skipped), "parser": parser.name})


@app.post("/api/parse")
def parse():
    data = request.get_json(silent=True) or {}
    text = str(data.get("text", ""))[:4000]
    if not text.strip():
        return jsonify({"error": "Enter a reply to interpret."}), 400
    parser = get_parser(data.get("parser", "rules"))
    r = parser.parse(text)
    return jsonify({"parser": parser.name, **r.model_dump()})


# ============================================================================
# LIVE MODE - real Gmail. Same engine; state lives in a Gmail draft per event.
# The browser dashboard calls /api/live/tick every ~20 s while it is open.
# ============================================================================
log = logging.getLogger(__name__)


class LiveError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@app.errorhandler(LiveError)
def _live_error(e):
    return jsonify({"ok": False, "errors": [str(e)]}), e.status


def _require_passcode():
    if not live_available():
        raise LiveError("Live mode is not configured on this deployment (Gmail credentials or APP_PASSCODE missing).", 503)
    given = request.headers.get("X-Passcode", "")
    if not hmac.compare_digest(given.encode(), os.environ["APP_PASSCODE"].encode()):
        raise LiveError("Wrong passcode.", 401)


def _mailer():
    try:
        return GmailMailer.from_env()
    except Exception as e:  # google.auth.exceptions.RefreshError etc.
        log.exception("Gmail auth failed")
        raise LiveError(f"Could not sign in to Gmail ({type(e).__name__}). The refresh token may have expired; "
                        f"run scripts/get_gmail_token.py again and update GMAIL_REFRESH_TOKEN.", 502)


def _live_engine(mailer, store):
    setup = store.setup
    event = Event(**setup["event"])
    guests = [Guest(**g) for g in setup["guests"]]
    return RSVPEngine(event, guests, mailer, get_parser(setup.get("parser", "rules")), RealClock(),
                      store=store, strict_order=setup.get("strict_order", False))


def _snapshot(engine, mailer):
    snap = engine.snapshot()
    snap["sender"] = mailer.me
    snap["parser"] = engine.parser.name
    return snap


@app.post("/api/live/start")
def live_start():
    _require_passcode()
    replace = request.form.get("replace") == "true"
    with tempfile.TemporaryDirectory() as td:
        path, err = _load_uploaded(Path(td))
        if err:
            return jsonify(err)
        if path == DEMO_XLSX and not request.files.get("workbook"):
            raise LiveError("Upload your own workbook for a live run (use real email addresses you can reply from).")
        res = load_workbook(path)
    mailer = _mailer()
    if not res.ok:
        payload = _rejection(res)
        if res.host_email_hint:  # rule: host is told what's wrong, nothing goes to guests
            mailer.send(to=res.host_email_hint, subject=T.validation_subject(res.event_id_hint),
                        body=format_errors(res))
            payload["host_emailed"] = res.host_email_hint
        return jsonify(payload)
    store = GmailDraftStore(mailer.service, res.event.event_id)
    if store.exists:
        if not replace:
            raise LiveError(f"Event {res.event.event_id} already exists. Open it below, or tick 'Restart if it "
                            f"already exists' to start over.", 409)
        store.delete()
        store = GmailDraftStore(mailer.service, res.event.event_id)
    store.set_setup({
        "event": res.event.__dict__,
        "guests": [g.__dict__ for g in res.guests],
        "parser": request.form.get("parser", "rules"),
        "strict_order": request.form.get("strict_order") == "true",
    })
    engine = _live_engine(mailer, store)
    engine.tick()  # sends the invitations
    return jsonify({"ok": True, **_snapshot(engine, mailer)})


@app.post("/api/live/tick")
def live_tick():
    _require_passcode()
    event_id = str((request.get_json(silent=True) or {}).get("event_id", "")).strip()
    mailer = _mailer()
    store = GmailDraftStore(mailer.service, event_id)
    if not store.exists:
        raise LiveError(f"No live event {event_id!r}.", 404)
    engine = _live_engine(mailer, store)
    engine.tick()
    return jsonify({"ok": True, **_snapshot(engine, mailer)})


@app.get("/api/live/events")
def live_events():
    _require_passcode()
    mailer = _mailer()
    ids = sorted(s[len(STATE_PREFIX):].strip() for _, s in list_state_drafts(mailer.service))
    return jsonify({"ok": True, "events": ids, "sender": mailer.me})


@app.post("/api/live/reset")
def live_reset():
    _require_passcode()
    event_id = str((request.get_json(silent=True) or {}).get("event_id", "")).strip()
    mailer = _mailer()
    store = GmailDraftStore(mailer.service, event_id)
    if not store.exists:
        raise LiveError(f"No live event {event_id!r}.", 404)
    store.delete()
    return jsonify({"ok": True})
