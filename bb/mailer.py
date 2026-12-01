"""Email transport.

GmailMailer  - real Gmail API (OAuth desktop flow; send + read).
FakeMailer   - in-memory outbox/inbox for tests and the offline simulation.
"""
from __future__ import annotations

import base64
import html
import logging
import os
import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Optional

from .models import InboundMessage

log = logging.getLogger(__name__)


@dataclass
class SentInfo:
    message_id: str
    thread_id: Optional[str] = None
    rfc_message_id: Optional[str] = None


@dataclass
class SentEmail:
    to: str
    subject: str
    body: str
    thread_id: Optional[str]
    at: float


# ---------------------------------------------------------------------------
class FakeMailer:
    def __init__(self, clock):
        self.clock = clock
        self.outbox: list[SentEmail] = []
        self.inbox: list[InboundMessage] = []
        self._n = 0

    def send(self, to, subject, body, thread_id=None, in_reply_to=None) -> SentInfo:
        self._n += 1
        tid = thread_id or f"thread-{to}"
        self.outbox.append(SentEmail(to, subject, body, tid, self.clock.now()))
        return SentInfo(message_id=f"out-{self._n}", thread_id=tid, rfc_message_id=f"<out-{self._n}@fake>")

    def deliver(self, from_email: str, body: str, subject: str = "Re: RSVP", at: Optional[float] = None):
        """Simulate a guest reply arriving."""
        self._n += 1
        self.inbox.append(InboundMessage(f"in-{self._n}", from_email, subject, body,
                                         at if at is not None else self.clock.now()))

    def fetch_new(self, since=None, skip=()) -> list[InboundMessage]:
        return [m for m in self.inbox if m.received_at <= self.clock.now() and m.message_id not in skip]

    # helpers for tests
    def to(self, addr: str) -> list[SentEmail]:
        return [e for e in self.outbox if e.to.lower() == addr.lower()]


# ---------------------------------------------------------------------------
# compose = send + drafts (the hosted app keeps its state in a draft); readonly = read replies.
SCOPES = ["https://www.googleapis.com/auth/gmail.compose", "https://www.googleapis.com/auth/gmail.readonly"]
TOKEN_URI = "https://oauth2.googleapis.com/token"


class GmailMailer:
    """Sends and reads mail through the Gmail API for the signed-in account.

    Local CLI: GmailMailer.from_files() - OAuth "Desktop app" client in credentials.json, browser
    sign-in on first run, token cached in token.json.
    Hosted app: GmailMailer.from_env() - GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN
    environment variables (create them with scripts/get_gmail_token.py).
    """

    def __init__(self, creds):
        from googleapiclient.discovery import build
        self.service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self.me = self.service.users().getProfile(userId="me").execute()["emailAddress"].lower()
        self._sent_ids: set = set()

    @classmethod
    def from_files(cls, credentials_file: str = "credentials.json", token_file: str = "token.json"):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds = None
        if Path(token_file).exists():
            creds = Credentials.from_authorized_user_file(token_file, SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not Path(credentials_file).exists():
                    raise FileNotFoundError(
                        f"{credentials_file} not found. Download an OAuth Desktop client from Google Cloud Console.")
                flow = InstalledAppFlow.from_client_secrets_file(credentials_file, SCOPES)
                creds = flow.run_local_server(port=0)
            Path(token_file).write_text(creds.to_json())
        return cls(creds)

    @staticmethod
    def env_configured() -> bool:
        return all(os.environ.get(k) for k in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN"))

    @classmethod
    def from_env(cls):
        from google.oauth2.credentials import Credentials
        creds = Credentials(token=None, refresh_token=os.environ["GMAIL_REFRESH_TOKEN"], token_uri=TOKEN_URI,
                            client_id=os.environ["GMAIL_CLIENT_ID"], client_secret=os.environ["GMAIL_CLIENT_SECRET"],
                            scopes=SCOPES)
        return cls(creds)

    def send(self, to, subject, body, thread_id=None, in_reply_to=None) -> SentInfo:
        msg = EmailMessage()
        msg["To"] = to
        msg["From"] = self.me
        msg["Subject"] = subject
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        msg.set_content(body)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        payload = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
        sent = self.service.users().messages().send(userId="me", body=payload).execute()
        self._sent_ids.add(sent["id"])
        rfc_id = None
        try:
            meta = self.service.users().messages().get(
                userId="me", id=sent["id"], format="metadata", metadataHeaders=["Message-ID"]).execute()
            for h in meta.get("payload", {}).get("headers", []):
                if h["name"].lower() == "message-id":
                    rfc_id = h["value"]
        except Exception as e:  # threading header is nice-to-have
            log.debug("Could not read Message-ID: %s", e)
        return SentInfo(message_id=sent["id"], thread_id=sent.get("threadId"), rfc_message_id=rfc_id)

    def fetch_new(self, since=None, skip=()) -> list[InboundMessage]:
        q = "-in:sent -in:drafts -in:chats"
        if since:
            q += f" after:{int(since) - 60}"  # small overlap; engine de-duplicates by message id
        out, token = [], None
        while True:
            resp = self.service.users().messages().list(userId="me", q=q, pageToken=token, maxResults=100).execute()
            for ref in resp.get("messages", []):
                if ref["id"] in self._sent_ids or ref["id"] in skip:
                    continue
                m = self.service.users().messages().get(userId="me", id=ref["id"], format="full").execute()
                headers = {h["name"].lower(): h["value"] for h in m.get("payload", {}).get("headers", [])}
                sender = parseaddr(headers.get("from", ""))[1].lower()
                if sender == self.me:
                    continue
                out.append(InboundMessage(
                    message_id=m["id"], from_email=sender, subject=headers.get("subject", ""),
                    body=_extract_text(m.get("payload", {})), received_at=int(m["internalDate"]) / 1000,
                    thread_id=m.get("threadId")))
            token = resp.get("nextPageToken")
            if not token:
                break
        return out


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _extract_text(payload: dict) -> str:
    """Prefer text/plain; fall back to stripped text/html."""
    plain, htm = [], []

    def walk(p):
        mt = p.get("mimeType", "")
        data = p.get("body", {}).get("data")
        if data and mt == "text/plain":
            plain.append(_decode(data))
        elif data and mt == "text/html":
            htm.append(_decode(data))
        for c in p.get("parts", []) or []:
            walk(c)

    walk(payload)
    if plain:
        return "\n".join(plain)
    if htm:
        text = re.sub(r"<(br|/p|/div)[^>]*>", "\n", "\n".join(htm), flags=re.I)
        text = re.sub(r"<blockquote.*?</blockquote>", "", text, flags=re.I | re.S)
        return html.unescape(re.sub(r"<[^>]+>", "", text))
    return ""


class ConsoleMailer:
    """Prints emails instead of sending them - used for validation-error reports when Gmail isn't set up."""

    def send(self, to, subject, body, thread_id=None, in_reply_to=None) -> SentInfo:
        print(f"\n--- EMAIL to {to} ---\nSubject: {subject}\n\n{body}")
        return SentInfo(message_id="console")

    def fetch_new(self, since=None, skip=()):
        return []
