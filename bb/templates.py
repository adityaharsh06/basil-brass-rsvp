"""Every email the system sends. Subjects always start with the event tag, e.g. [EV-01].

All guest emails share ONE subject so Gmail keeps each guest's conversation in a
single thread (Gmail only threads messages whose subjects match). Replies like
"Re: [EV-01] ..." are matched back to the guest by sender address.
"""
from __future__ import annotations

from datetime import datetime


def guest_subject(event) -> str:
    return f"{event.tag} RSVP: {event.event_name}"


def _fmt_time(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%I:%M %p").lstrip("0")


def _survey_block(link: str | None) -> str:
    if not link:
        return ""
    return f"""
>> RSVP in under a minute, just a few taps:
   {link}

"""


def initial_invite(event, guest, close_at: float, link: str | None = None) -> str:
    how = ("Or, if you prefer, simply reply to this email" if link else "Please reply to this email")
    return f"""Dear {guest.name},

You're invited to {event.event_name}. Please let us know by {_fmt_time(close_at)} today.
{_survey_block(link)}
{how} and tell us:

  1. Will you be attending? (yes / no)
  2. Will you be bringing anyone? If so, how many people?
  3. Do you (or anyone with you) have any dietary requirements?

You can just reply in your own words, e.g. "Yes, coming with my wife, she's vegetarian".
If you'd rather not receive emails about this event, reply "stop".

Warm regards,
Basil & Brass Events
"""


def reminder(event, guest, close_at: float, n: int, link: str | None = None) -> str:
    lead = "A quick reminder" if n == 1 else "A final reminder"
    how = "Or just reply with" if link else "Just reply with"
    return f"""Dear {guest.name},

{lead}: we haven't yet heard whether you'll be joining us at {event.event_name}.
RSVPs close at {_fmt_time(close_at)} today.
{_survey_block(link)}
{how}:
  - yes or no,
  - how many people you're bringing (if any), and
  - any dietary requirements.

Warm regards,
Basil & Brass Events
"""


def clarification(event, guest, question: str | None, close_at: float) -> str:
    q = question or "Could you confirm whether you'll be attending, and whether anyone is coming with you?"
    return f"""Dear {guest.name},

Thank you for getting back to us about {event.event_name}. We want to make sure we hold the right number of seats.

{q}

A clear yes or no (plus the number of people and any dietary requirements) before {_fmt_time(close_at)} would be
really helpful. If we don't hear a clear answer, we'll unfortunately have to mark you as not attending.

Warm regards,
Basil & Brass Events
"""


def acknowledgement(event, guest, party_size: int, dietary: list, allergies: str = "", link: str | None = None) -> str:
    who = "just you" if party_size == 1 else f"{party_size} people (you + {party_size - 1})"
    diet = ", ".join(dietary) if dietary else "none noted"
    extra = f"\n  - Allergies: {allergies}" if allergies else ""
    fix = (f"use your RSVP link again ({link}) or reply to this email" if link else "just reply to this email")
    return f"""Dear {guest.name},

Thank you! We've noted your RSVP for {event.event_name}:
  - Seats requested: {who}
  - Dietary requirements: {diet}{extra}

Seating is confirmed when RSVPs close; we'll email you then. If anything above is wrong, {fix}.

Warm regards,
Basil & Brass Events
"""


def confirmation(event, guest, seats: int) -> str:
    return f"""Dear {guest.name},

Good news - your place at {event.event_name} is confirmed for {seats} {'person' if seats == 1 else 'people'}.
We look forward to seeing you.

Warm regards,
Basil & Brass Events
"""


def waitlist(event, guest, party_size: int) -> str:
    return f"""Dear {guest.name},

Thank you for your RSVP to {event.event_name}. Unfortunately the venue is now at full capacity,
so you are on the WAITLIST. Your seat{'s are' if party_size > 1 else ' is'} NOT confirmed.

If a place opens up, the host will contact you directly. We're sorry we couldn't seat you this time.

Warm regards,
Basil & Brass Events
"""


def escalation_subject(event, guest) -> str:
    return f"{event.tag} ESCALATION [{guest.guest_id}]"


def escalation(event, guest, reminders_sent: int) -> str:
    return f"""VIP guest has not replied - your decision is needed.

Event:   {event.event_id} - {event.event_name}
Guest:   {guest.guest_id} - {guest.name} <{guest.email}>
Status:  NO_REPLY after the initial invitation and {reminders_sent} reminder(s).

This guest has NOT been counted in the final headcount. If you want to hold a seat for them,
please add it manually when you send the numbers to the caterer.

- Basil & Brass RSVP system
"""


def final_subject(event) -> str:
    return f"{event.tag} Final headcount"


def validation_subject(event_id_hint: str | None) -> str:
    tag = f"[{event_id_hint}]" if event_id_hint else "[UNKNOWN-EVENT]"
    return f"{tag} Guest list rejected - nothing sent to guests"
