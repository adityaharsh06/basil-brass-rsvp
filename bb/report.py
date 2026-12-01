"""The host's Final headcount email body."""
from __future__ import annotations

from collections import Counter

from .models import ATTENDING
from .themes import summary_counts


def build_final_report(event, guests: list, states: dict) -> str:
    lines = []
    total = 0
    diet = Counter()
    for g in guests:  # sheet order
        s = states[g.guest_id]
        lines.append(f"{g.guest_id} | {s.final_status} | {s.seats}")
        if s.final_status == ATTENDING:
            total += s.seats
            diet.update(s.dietary)
    lines.append("")
    lines.append(f"TOTAL HEADCOUNT: {total}")
    lines.append("")
    lines.append("DIETARY REQUIREMENTS:")
    if diet:
        for label, n in sorted(diet.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"{label}: {n}")
    else:
        lines.append("None")
    # Extra sections from the tap survey, after the brief's required format (attending guests only).
    attending = [(g, states[g.guest_id]) for g in guests if states[g.guest_id].final_status == ATTENDING]
    allergies = [(g, s.allergies) for g, s in attending if s.allergies]
    if allergies:
        lines += ["", "ALLERGIES (check with the kitchen):"]
        lines += [f"{g.guest_id} {g.name}: {a}" for g, a in allergies]
    counts = summary_counts(getattr(event, "theme", "general"), [s.answers for _, s in attending if s.answers])
    if counts:
        lines += ["", "GUEST CHOICES (from the RSVP survey):"]
        lines += [f"{label}: " + ", ".join(f"{opt} {n}" for opt, n in opts) for label, opts in counts]
    return "\n".join(lines) + "\n"


def headcount_total(states: dict) -> int:
    return sum(s.seats for s in states.values() if s.final_status == ATTENDING)
