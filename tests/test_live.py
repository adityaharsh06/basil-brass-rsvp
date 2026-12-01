"""Live mode end to end against an in-memory fake of the Gmail API (send, read, drafts)."""
import base64
import email
import email.policy
import io

import openpyxl
import pytest

import api.index as web
from bb.engine import FakeClock
from bb.mailer import GmailMailer

ME = "sender@gmail.com"
HOST = "host@example.com"


class _X:
    def __init__(self, f):
        self.f = f

    def execute(self):
        return self.f()


class FakeGmail:
    def __init__(self, clock):
        self.clock = clock
        self.msgs = {}     # id -> dict
        self.draft_store = {}  # id -> raw
        self.n = 0

    def _id(self):
        self.n += 1
        return f"m{self.n}"

    # resource tree
    def users(self):
        return self

    def getProfile(self, userId):
        return _X(lambda: {"emailAddress": ME})

    def messages(self):
        return _Messages(self)

    # test helpers
    def deliver(self, sender, body, subject="Re: RSVP"):
        mid = self._id()
        self.msgs[mid] = {"from": sender, "to": ME, "subject": subject, "body": body, "sent": False,
                          "threadId": "t-" + mid, "ts": self.clock.now()}

    def sent(self, to=None):
        return [m for m in self.msgs.values() if m["sent"] and (to is None or m["to"] == to)]


class _Messages:
    def __init__(self, g):
        self.g = g

    def send(self, userId, body):
        def run():
            msg = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]), policy=email.policy.default)
            mid = self.g._id()
            self.g.msgs[mid] = {"from": ME, "to": msg["To"], "subject": msg["Subject"], "body": msg.get_content(),
                                "sent": True, "threadId": body.get("threadId") or "t-" + mid, "ts": self.g.clock.now()}
            return {"id": mid, "threadId": self.g.msgs[mid]["threadId"]}
        return _X(run)

    def list(self, userId, q="", pageToken=None, maxResults=100):
        return _X(lambda: {"messages": [{"id": i} for i, m in self.g.msgs.items() if not m["sent"]]})

    def get(self, userId, id, format="full", metadataHeaders=None):
        m = self.g.msgs[id]
        headers = [{"name": "From", "value": m["from"]}, {"name": "Subject", "value": m["subject"]},
                   {"name": "Message-ID", "value": f"<{id}@fake>"}]
        data = base64.urlsafe_b64encode(m["body"].encode()).decode()
        return _X(lambda: {"id": id, "threadId": m["threadId"], "internalDate": str(int(m["ts"] * 1000)),
                           "payload": {"mimeType": "text/plain", "headers": headers, "body": {"data": data}}})

    def drafts(self):
        return _Drafts(self.g)


class _Drafts:
    def __init__(self, g):
        self.g = g

    def list(self, userId, q="", pageToken=None):
        return _X(lambda: {"drafts": [{"id": i} for i in self.g.draft_store]})

    def get(self, userId, id, format="raw"):
        return _X(lambda: {"id": id, "message": {"raw": self.g.draft_store[id]}})

    def create(self, userId, body):
        def run():
            did = "d" + self.g._id()
            self.g.draft_store[did] = body["message"]["raw"]
            return {"id": did}
        return _X(run)

    def update(self, userId, id, body):
        def run():
            self.g.draft_store[id] = body["message"]["raw"]
            return {"id": id}
        return _X(run)

    def delete(self, userId, id):
        return _X(lambda: self.g.draft_store.pop(id))


FakeGmail.drafts = lambda self: _Drafts(self)


def workbook(guests, event=("LIVE-01", "Demo Dinner", 3, HOST, 1, 3)):
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    ws = wb.create_sheet("Guests"); ws.append(["guest_id", "name", "email", "vip"])
    for g in guests:
        ws.append(list(g))
    ws = wb.create_sheet("Event")
    ws.append(["event_id", "event_name", "venue_capacity", "host_email", "reminder_gap_minutes", "rsvp_window_minutes"])
    ws.append(list(event))
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    return buf


@pytest.fixture
def live(monkeypatch):
    clock = FakeClock()
    gmail = FakeGmail(clock)
    mailer = GmailMailer.__new__(GmailMailer)
    mailer.service, mailer.me, mailer._sent_ids = gmail, ME, set()
    monkeypatch.setenv("APP_PASSCODE", "letmein")
    for k in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setattr(web, "_mailer", lambda: mailer)
    monkeypatch.setattr(web, "RealClock", lambda: clock)
    client = web.app.test_client()
    return client, gmail, clock


H = {"X-Passcode": "letmein"}
GUESTS = [("G001", "Asha", "asha@example.com", "No"), ("G002", "Vik", "vik@example.com", "Yes"),
          ("G003", "Ria", "ria@example.com", "No")]


def start(client, guests=GUESTS, **kw):
    return client.post("/api/live/start", headers=H, content_type="multipart/form-data",
                       data={"workbook": (workbook(guests, **kw), "e.xlsx"), **{k: v for k, v in kw.items() if k == "replace"}})


def tick(client):
    return client.post("/api/live/tick", headers=H, json={"event_id": "LIVE-01"}).get_json()


def test_config_reports_live_available(live):
    client, _, _ = live
    assert client.get("/api/config").get_json()["live_available"] is True


def test_wrong_passcode_rejected(live):
    client, gmail, _ = live
    r = client.post("/api/live/tick", headers={"X-Passcode": "nope"}, json={"event_id": "LIVE-01"})
    assert r.status_code == 401 and not gmail.sent()


def test_full_live_run(live):
    client, gmail, clock = live
    j = start(client).get_json()
    assert j["ok"] and j["sender"] == ME
    assert len(gmail.sent()) == 3 and all(m["subject"].startswith("[LIVE-01]") for m in gmail.sent())
    assert len(gmail.draft_store) == 1  # state saved in a draft

    gmail.deliver("asha@example.com", "Yes! Coming with my husband, I'm vegetarian.")
    gmail.deliver("ria@example.com", "maybe, let me check")
    clock.advance(seconds=30)
    j = tick(client)
    st = {g["guest_id"]: g for g in j["guests"]}
    assert st["G001"]["status"] == "ACCEPTED" and st["G001"]["party_size"] == 2
    assert st["G003"]["status"] == "AWAITING_CLARIFICATION"
    assert len(gmail.sent("ria@example.com")) == 2  # invite + clarification

    clock.advance(minutes=1)
    tick(client)  # reminder to the silent VIP only
    assert len(gmail.sent("vik@example.com")) == 2
    assert len(gmail.sent("ria@example.com")) == 2  # no reminder while clarifying

    clock.advance(minutes=2)
    j = tick(client)
    assert j["closed"]
    host = gmail.sent(HOST)
    assert [m["subject"] for m in host] == ["[LIVE-01] ESCALATION [G002]", "[LIVE-01] Final headcount"]
    assert host[1]["body"].startswith("G001 | ATTENDING | 2\nG002 | NO_REPLY | 0\nG003 | DECLINED | 0")
    assert "Vegetarian: 1" in host[1]["body"]

    # state survives across requests: another tick sends nothing more
    n = len(gmail.sent())
    assert tick(client)["closed"] and len(gmail.sent()) == n


def test_invalid_workbook_emails_host_only(live):
    client, gmail, _ = live
    r = start(client, guests=[("G001", "Asha", "", "No")]).get_json()
    assert not r["ok"] and r["host_emailed"] == HOST
    assert [m["to"] for m in gmail.sent()] == [HOST]
    assert "rejected" in gmail.sent()[0]["subject"]


def test_duplicate_start_needs_replace(live):
    client, gmail, _ = live
    start(client)
    r = start(client)
    assert r.status_code == 409
    assert len(gmail.sent()) == 3  # nothing re-sent
    r = client.post("/api/live/start", headers=H, content_type="multipart/form-data",
                    data={"workbook": (workbook(GUESTS), "e.xlsx"), "replace": "true"})
    assert r.get_json()["ok"] and len(gmail.draft_store) == 1


def test_events_list_and_reset(live):
    client, gmail, _ = live
    start(client)
    assert client.get("/api/live/events", headers=H).get_json()["events"] == ["LIVE-01"]
    assert client.post("/api/live/reset", headers=H, json={"event_id": "LIVE-01"}).get_json()["ok"]
    assert gmail.draft_store == {}


def test_live_disabled_without_passcode(live, monkeypatch):
    client, gmail, _ = live
    monkeypatch.delenv("APP_PASSCODE")
    r = start(client)
    assert r.status_code == 503 and not gmail.sent()
