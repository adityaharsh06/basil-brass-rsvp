"""The host's Final headcount email body."""
from __future__ import annotations

from collections import Counter

from .models import ATTENDING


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
    return "\n".join(lines) + "\n"


def headcount_total(states: dict) -> int:
    return sum(s.seats for s in states.values() if s.final_status == ATTENDING)
