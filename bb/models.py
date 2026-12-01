"""Core data types shared across the system."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

# Final statuses that appear in the host's report (exactly as the brief specifies).
ATTENDING = "ATTENDING"
DECLINED = "DECLINED"
WAITLISTED = "WAITLISTED"
NO_REPLY = "NO_REPLY"

# Internal working states while the RSVP window is open.
PENDING = "PENDING"            # emailed, no reply yet
ACCEPTED = "ACCEPTED"          # said yes (seat not yet allocated - happens at close)
REFUSED = "REFUSED"            # said no
OPTED_OUT = "OPTED_OUT"        # asked not to be contacted
AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"  # sent the one clarifying email
UNCLEAR_FINAL = "UNCLEAR_FINAL"  # still unclear after clarification -> not attending

# States in which we must never email the guest again.
DO_NOT_CONTACT_STATES = {REFUSED, OPTED_OUT}


@dataclass(frozen=True)
class Guest:
    guest_id: str
    name: str
    email: str
    vip: bool
    row: int  # spreadsheet row, for error messages


@dataclass(frozen=True)
class Event:
    event_id: str
    event_name: str
    venue_capacity: int
    host_email: str
    reminder_gap_minutes: int
    rsvp_window_minutes: int
    theme: str = "general"   # optional workbook column; picks the survey questions (see themes.py)

    @property
    def tag(self) -> str:
        """Subject prefix every email must start with, e.g. [EV-01]."""
        return f"[{self.event_id}]"


@dataclass
class GuestState:
    guest_id: str
    status: str = PENDING
    party_size: int = 0                 # guest + plus-ones (0 until they accept)
    dietary: list = field(default_factory=list)
    reminders_sent: int = 0
    clarification_sent: bool = False
    last_contact_at: Optional[float] = None   # epoch secs of last email we sent
    first_reply_at: Optional[float] = None
    accepted_at: Optional[float] = None       # used for "order they replied" queueing
    thread_id: Optional[str] = None           # Gmail thread, so all mail stays in one thread
    last_message_id: Optional[str] = None     # RFC Message-ID for In-Reply-To
    final_status: Optional[str] = None
    seats: int = 0
    via: str = ""                             # "email" or "survey": how the latest answer arrived
    answers: dict = field(default_factory=dict)  # tap answers from the survey (theme questions)
    allergies: str = ""                       # the survey's one free-text field

    @property
    def do_not_contact(self) -> bool:
        return self.status in DO_NOT_CONTACT_STATES

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "GuestState":
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class InboundMessage:
    message_id: str
    from_email: str
    subject: str
    body: str
    received_at: float
    thread_id: Optional[str] = None
