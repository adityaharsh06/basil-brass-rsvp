"""Seat allocation at window close.

Rules from the brief:
  * capacity covers guests AND their plus-ones;
  * VIPs get seats first, then everyone else in the order they replied;
  * whoever doesn't fit is waitlisted.

A party is never split (a guest isn't seated without the person they're bringing).
Each party is checked in priority order; if it doesn't fit in the seats left it is
waitlisted and we keep going, so a later, smaller party can still take a seat that
would otherwise stay empty ("everyone who doesn't fit" is judged party by party).
Set strict_order=True to waitlist everyone after the first party that doesn't fit.
"""
from __future__ import annotations

from .models import ATTENDING, WAITLISTED


def priority_key(state, guest):
    # VIPs first (False sorts before True), then by time they accepted, then sheet order.
    return (not guest.vip, state.accepted_at if state.accepted_at is not None else float("inf"), guest.row)


def allocate(accepted: list, capacity: int, strict_order: bool = False) -> dict:
    """accepted: list of (GuestState, Guest) who said yes.
    Returns {guest_id: (final_status, seats)}."""
    result = {}
    seats_left = capacity
    blocked = False
    for state, guest in sorted(accepted, key=lambda sg: priority_key(*sg)):
        need = max(1, state.party_size)
        if not blocked and need <= seats_left:
            result[guest.guest_id] = (ATTENDING, need)
            seats_left -= need
        else:
            result[guest.guest_id] = (WAITLISTED, 0)
            if strict_order:
                blocked = True
    return result
