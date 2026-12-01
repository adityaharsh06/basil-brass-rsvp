"""Where the engine keeps its state between ticks.

FileStore       - local JSON files (CLI runs, tests, simulation).
GmailDraftStore - one Gmail draft per event holding the state as JSON. Used by the hosted
                  (serverless) app, which has no disk that survives between requests.
                  Keeping state inside the same mailbox means no extra database to set up,
                  and it stays private to the account that sends the invitations.
"""
from __future__ import annotations

import base64
import email
import email.policy
import json
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

STATE_PREFIX = "[BB-STATE]"
SURVEY_PREFIX = "[BB-SURVEY]"
MAX_AUDIT = 2000


class FileStore:
    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self.log_file = self.dir / "audit_log.jsonl"

    def load(self) -> Optional[dict]:
        if not self.state_file.exists():
            return None
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def save(self, d: dict):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    def append_audit(self, rec: dict):
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def read_audit(self) -> list:
        if not self.log_file.exists():
            return []
        return [json.loads(line) for line in self.log_file.read_text(encoding="utf-8").splitlines() if line]

    # -- survey inbox: one small JSON file per submitted survey
    def add_survey(self, guest_id: str, answers: dict, t: float) -> str:
        sid = uuid.uuid4().hex[:12]
        d = self.dir / "surveys"
        d.mkdir(exist_ok=True)
        (d / f"{sid}.json").write_text(json.dumps({"id": sid, "guest_id": guest_id, "answers": answers, "t": t}),
                                       encoding="utf-8")
        return sid

    def pending_surveys(self) -> list:
        d = self.dir / "surveys"
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.json"))] if d.exists() else []

    def ack_survey(self, sid: str):
        (self.dir / "surveys" / f"{sid}.json").unlink(missing_ok=True)

    def flush(self):
        pass


class GmailDraftStore:
    """State for one event stored as the body of a Gmail draft titled '[BB-STATE] <event_id>'.

    Writes are buffered and flushed once at the end of each tick, which keeps a tick to a
    few API calls instead of one per email.
    """

    def __init__(self, service, event_id: str):
        self.service = service
        self.event_id = event_id
        self.subject = f"{STATE_PREFIX} {event_id}"
        self.draft_id: Optional[str] = None
        self.payload = {"setup": None, "state": None, "audit": []}
        self.dirty = False
        self._acked: list = []
        self._read()

    # -- Gmail plumbing
    def _read(self):
        d = find_state_draft(self.service, self.subject)
        if d:
            self.draft_id, self.payload = d

    def _write(self):
        msg = EmailMessage()
        msg["Subject"] = self.subject
        msg.set_content(json.dumps(self.payload, ensure_ascii=False))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        drafts = self.service.users().drafts()
        if self.draft_id:
            drafts.update(userId="me", id=self.draft_id, body={"message": {"raw": raw}}).execute()
        else:
            self.draft_id = drafts.create(userId="me", body={"message": {"raw": raw}}).execute()["id"]

    # -- store interface used by the engine
    @property
    def exists(self) -> bool:
        return self.draft_id is not None

    @property
    def setup(self) -> Optional[dict]:
        return self.payload.get("setup")

    def set_setup(self, setup: dict):
        self.payload = {"setup": setup, "state": None, "audit": []}
        self.dirty = True

    def load(self) -> Optional[dict]:
        return self.payload.get("state")

    def save(self, d: dict):
        self.payload["state"] = d
        self.dirty = True

    def append_audit(self, rec: dict):
        self.payload.setdefault("audit", []).append(rec)
        self.payload["audit"] = self.payload["audit"][-MAX_AUDIT:]
        self.dirty = True

    def read_audit(self) -> list:
        return list(self.payload.get("audit", []))

    # -- survey inbox. Each submitted survey is its own small draft, so a guest submitting
    # never touches (or races with) the state draft. The next tick reads, applies, then deletes them.
    @property
    def survey_prefix(self) -> str:
        return f"{SURVEY_PREFIX} {self.event_id} "

    def add_survey(self, guest_id: str, answers: dict, t: float) -> str:
        msg = EmailMessage()
        msg["Subject"] = self.survey_prefix + guest_id
        msg.set_content(json.dumps({"guest_id": guest_id, "answers": answers, "t": t}, ensure_ascii=False))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        return self.service.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()["id"]

    def pending_surveys(self) -> list:
        out, token = [], None
        while True:
            resp = self.service.users().drafts().list(userId="me", q='subject:"BB-SURVEY"', pageToken=token).execute()
            for d in resp.get("drafts", []):
                subject, body = _draft_payload(self.service, d["id"])
                if subject and subject.startswith(self.survey_prefix):
                    try:
                        out.append({"id": d["id"], **json.loads(body)})
                    except ValueError:
                        pass
            token = resp.get("nextPageToken")
            if not token:
                return sorted(out, key=lambda s: s.get("t", 0))

    def ack_survey(self, sid: str):
        self._acked.append(sid)  # deleted only after the state recording it has been written

    def flush(self):
        if self.dirty:
            self._write()
            self.dirty = False
        while self._acked:
            sid = self._acked.pop()
            try:
                self.service.users().drafts().delete(userId="me", id=sid).execute()
            except Exception:  # already gone; the id is in `processed`, so it is skipped next time anyway
                pass

    def delete(self):
        for s in self.pending_surveys():
            self.ack_survey(s["id"])
        self.dirty = False
        self.flush()
        if self.draft_id:
            self.service.users().drafts().delete(userId="me", id=self.draft_id).execute()
            self.draft_id = None


def _draft_payload(service, draft_id: str):
    d = service.users().drafts().get(userId="me", id=draft_id, format="raw").execute()
    msg = email.message_from_bytes(base64.urlsafe_b64decode(d["message"]["raw"]),
                                   policy=email.policy.default)
    return msg["Subject"], msg.get_content()


def list_state_drafts(service) -> list:
    """[(draft_id, subject)] for every BB-STATE draft in the mailbox."""
    out, token = [], None
    while True:
        resp = service.users().drafts().list(userId="me", q="subject:BB-STATE", pageToken=token).execute()
        for d in resp.get("drafts", []):
            subject, _ = _draft_payload(service, d["id"])
            if subject and subject.startswith(STATE_PREFIX):
                out.append((d["id"], subject))
        token = resp.get("nextPageToken")
        if not token:
            return out


def find_state_draft(service, subject: str):
    for draft_id, s in list_state_drafts(service):
        if s == subject:
            _, body = _draft_payload(service, draft_id)
            return draft_id, json.loads(body)
    return None
