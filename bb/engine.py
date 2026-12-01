"""The RSVP state machine.

Call tick() repeatedly (every ~30 s in live mode, every simulated minute in tests).
Each tick:
  1. sends the initial invitations (first tick only),
  2. reads new replies and interprets them,
  3. sends reminders that are due,
  4. once the window has closed: allocates seats, escalates silent VIPs,
     sends the host the Final headcount, and tells guests their outcome.

All state is saved to disk after every email, so a crash/restart never
double-sends and never loses a reply.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Optional

from . import templates as T
from .allocation import allocate
from .models import (ACCEPTED, ATTENDING, AWAITING_CLARIFICATION, DECLINED, NO_REPLY, OPTED_OUT, PENDING,
                     REFUSED, UNCLEAR_FINAL, WAITLISTED, GuestState, InboundMessage)
from .report import build_final_report
from .store import FileStore
from .themes import dietary_of, theme_spec

log = logging.getLogger(__name__)
MAX_REMINDERS = 2


class RealClock:
    def now(self) -> float:
        return time.time()


class FakeClock:
    def __init__(self, start: float = 1_800_000_000.0):
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, minutes: float = 0, seconds: float = 0):
        self.t += minutes * 60 + seconds


class PolicyViolation(RuntimeError):
    """Raised if code ever tries to break a hard rule (e.g. email a guest who declined)."""


class RSVPEngine:
    def __init__(self, event, guests, mailer, parser, clock=None, state_dir: str | Path = "runs",
                 strict_order: bool = False, store=None, survey_link=None):
        self.event = event
        self.survey_link = survey_link  # guest -> personal survey URL (None: emails carry no link)
        self.guests = list(guests)
        self.by_id = {g.guest_id: g for g in self.guests}
        self.by_email = {g.email.lower(): g for g in self.guests}
        self.mailer = mailer
        self.parser = parser
        self.clock = clock or RealClock()
        self.strict_order = strict_order
        self.store = store or FileStore(Path(state_dir) / event.event_id)
        self.dir = getattr(self.store, "dir", None)  # only for file-based runs
        self.started_at: Optional[float] = None
        self.close_at: Optional[float] = None
        self.closed = False
        self.processed: set = set()
        self.sent_keys: set = set()
        self.sent_log: list = []  # keys in send order (used by the web demo to label emails)
        self.states ={g.guest_id: GuestState(g.guest_id) for g in self.guests}
        self.final_report: Optional[str] = None
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self):
        d = self.store.load()
        if not d:
            return
        self.started_at, self.close_at, self.closed = d["started_at"], d["close_at"], d["closed"]
        self.processed, self.sent_keys = set(d["processed"]), set(d["sent_keys"])
        self.sent_log = d.get("sent_log", [])
        self.final_report = d.get("final_report")
        for gid, sd in d["states"].items():
            if gid in self.states:
                self.states[gid] = GuestState.from_dict(sd)
        log.info("Resumed %s from saved state", self.event.event_id)

    def _save(self):
        d = {
            "event_id": self.event.event_id, "started_at": self.started_at, "close_at": self.close_at,
            "closed": self.closed, "processed": sorted(self.processed), "sent_keys": sorted(self.sent_keys),
            "final_report": self.final_report, "sent_log": self.sent_log,
            "states": {gid: s.to_dict() for gid, s in self.states.items()},
        }
        self.store.save(d)

    def _audit(self, kind: str, **data):
        self.store.append_audit({"t": self.clock.now(), "kind": kind, **data})

    def audit_records(self) -> list:
        return self.store.read_audit()

    def snapshot(self) -> dict:
        """Everything the live dashboard needs, as plain JSON."""
        audit = self.audit_records()
        sent = [a for a in audit if a["kind"] == "sent"]
        return {
            "event": self.event.__dict__, "started_at": self.started_at, "close_at": self.close_at,
            "now": self.clock.now(), "closed": self.closed, "final_report": self.final_report,
            "guests": [{"guest_id": g.guest_id, "name": g.name, "email": g.email, "vip": g.vip,
                        "status": self.states[g.guest_id].status,
                        "final_status": self.states[g.guest_id].final_status,
                        "party_size": self.states[g.guest_id].party_size, "seats": self.states[g.guest_id].seats,
                        "dietary": self.states[g.guest_id].dietary,
                        "reminders": self.states[g.guest_id].reminders_sent,
                        "clarified": self.states[g.guest_id].clarification_sent,
                        "via": self.states[g.guest_id].via, "answers": self.states[g.guest_id].answers,
                        "allergies": self.states[g.guest_id].allergies} for g in self.guests],
            "theme": theme_spec(self.event.theme),
            "emails": [{"t": a["t"], "key": a["key"], "to": a["to"], "subject": a["subject"]} for a in sent],
            "replies": [a for a in audit if a["kind"] == "reply"],
            "ignored": [a for a in audit if a["kind"].startswith("ignored")],
        }

    # ------------------------------------------------------------------ sending (with hard guards)
    def _allowed_recipient(self, to: str) -> bool:
        return to.lower() == self.event.host_email.lower() or to.lower() in self.by_email

    def _send(self, key: str, to: str, subject: str, body: str, thread_id=None, in_reply_to=None):
        if key in self.sent_keys:
            return None  # idempotent: never send the same email twice
        if not subject.startswith(self.event.tag):
            raise PolicyViolation(f"Subject must start with {self.event.tag}: {subject}")
        if not self._allowed_recipient(to):
            # The system only ever talks to guests and the host - never the caterer or anyone else.
            raise PolicyViolation(f"Refusing to email {to}: not a guest or the host")
        info = self.mailer.send(to=to, subject=subject, body=body, thread_id=thread_id, in_reply_to=in_reply_to)
        self.sent_keys.add(key)
        self.sent_log.append(key)
        self._audit("sent", key=key, to=to, subject=subject)
        self._save()
        return info

    def _send_guest(self, key: str, guest, body: str):
        st = self.states[guest.guest_id]
        if st.do_not_contact:
            raise PolicyViolation(f"{guest.guest_id} has declined or opted out; must not be emailed")
        info = self._send(key, guest.email, T.guest_subject(self.event), body,
                          thread_id=st.thread_id, in_reply_to=st.last_message_id)
        if info is not None:
            st.thread_id = info.thread_id or st.thread_id
            st.last_message_id = info.rfc_message_id or st.last_message_id
            st.last_contact_at = self.clock.now()
            self._save()
        return info

    def _send_host(self, key: str, subject: str, body: str):
        return self._send(key, self.event.host_email, subject, body)

    # ------------------------------------------------------------------ main loop
    def tick(self) -> bool:
        """Advance the process. Returns True once the window has closed and everything is sent."""
        if self.closed:
            return True
        try:
            if self.started_at is None:
                self._start()
            self._process_replies()
            self._process_surveys()
            now = self.clock.now()
            if now >= self.close_at:
                self._close()
                return True
            self._send_reminders(now)
            return False
        finally:
            self.store.flush()

    def run(self, poll_seconds: int = 30):
        while not self.tick():
            time.sleep(poll_seconds)

    def _start(self):
        self.started_at = self.clock.now()
        self.close_at = self.started_at + self.event.rsvp_window_minutes * 60
        self._save()
        self._audit("start", guests=len(self.guests), close_at=self.close_at)
        for g in self.guests:
            self._send_guest(f"invite:{g.guest_id}", g, T.initial_invite(self.event, g, self.close_at, self._link(g)))

    def _link(self, guest):
        return self.survey_link(guest) if self.survey_link else None

    # ------------------------------------------------------------------ replies
    def _process_replies(self):
        msgs = self.mailer.fetch_new(since=self.started_at, skip=self.processed)
        for m in sorted(msgs, key=lambda m: m.received_at):
            if m.message_id in self.processed:
                continue
            self.processed.add(m.message_id)
            guest = self.by_email.get(m.from_email.lower())
            if guest is None:
                self._audit("ignored_unknown_sender", from_=m.from_email, subject=m.subject)
            elif m.received_at >= self.close_at:
                self._audit("ignored_late_reply", guest=guest.guest_id)
            else:
                self._handle_reply(guest, m)
            self._save()

    def _handle_reply(self, guest, m: InboundMessage):
        st = self.states[guest.guest_id]
        awaiting = st.status == AWAITING_CLARIFICATION
        interp = self.parser.parse(m.body, guest_name=guest.name, event_name=self.event.event_name,
                                   awaiting_clarification=awaiting)
        if st.first_reply_at is None:
            st.first_reply_at = m.received_at
        self._audit("reply", guest=guest.guest_id, intent=interp.intent, party_size=interp.party_size,
                    dietary=interp.dietary, parser=getattr(self.parser, "name", "?"), reasoning=interp.reasoning)

        if interp.intent in ("opt_out", "no"):
            st.via, st.answers, st.allergies = "email", {}, ""
        if interp.intent == "opt_out":
            st.status, st.party_size, st.dietary = OPTED_OUT, 0, []
        elif interp.intent == "no":
            st.status, st.party_size, st.dietary = REFUSED, 0, []
        elif interp.intent == "yes":
            if st.status != ACCEPTED:
                st.accepted_at = m.received_at  # queue position = when they said yes
            changed = (st.party_size, st.dietary) != (interp.party_size, interp.dietary)
            st.status, st.party_size, st.dietary, st.via = ACCEPTED, interp.party_size, interp.dietary, "email"
            if changed:
                self._send_guest(f"ack:{guest.guest_id}:{m.message_id}", guest,
                                 T.acknowledgement(self.event, guest, st.party_size, st.dietary))
        else:  # maybe / unclear
            if st.status == ACCEPTED:
                pass  # an ambiguous follow-up doesn't cancel a clear yes
            elif not st.clarification_sent and not st.do_not_contact:
                st.status = AWAITING_CLARIFICATION
                st.clarification_sent = True
                self._send_guest(f"clarify:{guest.guest_id}", guest,
                                 T.clarification(self.event, guest, interp.clarification_question, self.close_at))
            else:
                st.status = UNCLEAR_FINAL  # still unclear after one clarification -> not attending
        self._save()

    # ------------------------------------------------------------------ survey answers
    def _process_surveys(self):
        """Apply tap-survey answers. They are already structured, so no AI is involved and they are
        never ambiguous; otherwise they follow exactly the same rules as an email reply."""
        pending = getattr(self.store, "pending_surveys", None)
        if pending is None:
            return
        now = self.clock.now()
        for s in pending():
            sid = f"survey:{s['id']}"
            if s.get("t", 0) > now:
                continue  # (simulation) not submitted yet
            if sid not in self.processed:
                self.processed.add(sid)
                guest = self.by_id.get(s.get("guest_id"))
                if guest is None:
                    self._audit("ignored_unknown_survey", guest=s.get("guest_id"))
                elif s["t"] >= self.close_at:
                    self._audit("ignored_late_reply", guest=guest.guest_id, via="survey")
                else:
                    self._handle_survey(guest, s["answers"], s["t"], sid)
                self._save()
            self.store.ack_survey(s["id"])

    def _handle_survey(self, guest, answers: dict, t: float, sid: str):
        st = self.states[guest.guest_id]
        if st.first_reply_at is None:
            st.first_reply_at = t
        yes = answers.get("attending") == "yes"
        dietary = dietary_of(answers) if yes else []
        party = answers.get("party_size", 0) if yes else 0
        self._audit("reply", guest=guest.guest_id, intent="yes" if yes else "no", party_size=party,
                    dietary=dietary, parser="survey", reasoning="Tap survey", answers=answers)
        if not yes:
            st.status, st.party_size, st.dietary, st.answers, st.allergies = REFUSED, 0, [], {}, ""
            st.via = "survey"
            self._save()
            return
        if st.status != ACCEPTED:
            st.accepted_at = t
        allergies = answers.get("allergies", "")
        changed = (st.party_size, st.dietary, st.answers, st.allergies) != (party, dietary, answers, allergies)
        st.status, st.party_size, st.dietary, st.answers, st.allergies = ACCEPTED, party, dietary, answers, allergies
        st.via = "survey"
        if changed:
            self._send_guest(f"ack:{guest.guest_id}:{sid}", guest,
                             T.acknowledgement(self.event, guest, party, dietary, allergies=allergies,
                                               link=self._link(guest)))
        self._save()

    # ------------------------------------------------------------------ reminders
    def _send_reminders(self, now: float):
        gap = self.event.reminder_gap_minutes * 60
        for g in self.guests:
            st = self.states[g.guest_id]
            if st.status != PENDING or st.reminders_sent >= MAX_REMINDERS or st.do_not_contact:
                continue
            if st.last_contact_at is not None and now - st.last_contact_at >= gap:
                n = st.reminders_sent + 1
                if self._send_guest(f"reminder{n}:{g.guest_id}", g,
                                    T.reminder(self.event, g, self.close_at, n, self._link(g))):
                    st.reminders_sent = n
                    self._save()

    # ------------------------------------------------------------------ close
    def _close(self):
        accepted = [(self.states[g.guest_id], g) for g in self.guests if self.states[g.guest_id].status == ACCEPTED]
        alloc = allocate(accepted, self.event.venue_capacity, strict_order=self.strict_order)
        for g in self.guests:
            st = self.states[g.guest_id]
            if st.status == ACCEPTED:
                st.final_status, st.seats = alloc[g.guest_id]
            elif st.status == PENDING:
                st.final_status, st.seats = NO_REPLY, 0
            else:  # REFUSED, OPTED_OUT, UNCLEAR_FINAL, AWAITING_CLARIFICATION (never answered)
                st.final_status, st.seats = DECLINED, 0
        self._save()
        self._audit("closed", allocation={gid: s.final_status for gid, s in self.states.items()})

        # 1. Escalate silent VIPs straight away (separate email per VIP).
        for g in self.guests:
            st = self.states[g.guest_id]
            if g.vip and st.final_status == NO_REPLY:
                self._send_host(f"escalation:{g.guest_id}", T.escalation_subject(self.event, g),
                                T.escalation(self.event, g, st.reminders_sent))
        # 2. One Final headcount email to the host.
        self.final_report = build_final_report(self.event, self.guests, self.states)
        if self.dir:
            (self.dir / "final_headcount.txt").write_text(self.final_report, encoding="utf-8")
        self._send_host("final", T.final_subject(self.event), self.final_report)
        # 3. Tell guests their outcome (waitlisted guests are told clearly).
        for g in self.guests:
            st = self.states[g.guest_id]
            if st.final_status == WAITLISTED:
                self._send_guest(f"waitlist:{g.guest_id}", g, T.waitlist(self.event, g, st.party_size))
            elif st.final_status == ATTENDING:
                self._send_guest(f"confirm:{g.guest_id}", g, T.confirmation(self.event, g, st.seats))
        self.closed = True
        self._save()
        self._audit("done")
