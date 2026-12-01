"""Generate sample workbooks (one valid demo + one per validation failure)."""
from pathlib import Path

import openpyxl

HERE = Path(__file__).parent
GUEST_HDR = ["guest_id", "name", "email", "vip"]
EVENT_HDR = ["event_id", "event_name", "venue_capacity", "host_email", "reminder_gap_minutes", "rsvp_window_minutes"]

DEMO_GUESTS = [
    ("G001", "Neha Joshi", "neha.joshi@example.com", "Yes"),
    ("G002", "Rahul Mehta", "rahul.mehta@example.com", "No"),
    ("G003", "Priya Nair", "priya.nair@example.com", "No"),
    ("G004", "Arjun Kapoor", "arjun.kapoor@example.com", "Yes"),
    ("G005", "Sneha Kulkarni", "sneha.k@example.com", "No"),
    ("G006", "Vikram Rao", "vikram.rao@example.com", "No"),
    ("G007", "Ananya Iyer", "ananya.iyer@example.com", "Yes"),
    ("G008", "Karan Shah", "karan.shah@example.com", "No"),
    ("G009", "Meera Desai", "meera.desai@example.com", "No"),
    ("G010", "Rohan Patil", "rohan.patil@example.com", "No"),
    ("G011", "Isha Banerjee", "isha.b@example.com", "No"),
    ("G012", "Dev Malhotra", "dev.malhotra@example.com", "No"),
]
DEMO_EVENT = ("EV-01", "Annual Client Dinner", 10, "host@example.com", 15, 45, "Formal dinner")


def write(name, guests=DEMO_GUESTS, event=DEMO_EVENT, sheets=("Guests", "Event"), guest_hdr=GUEST_HDR):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    if "Guests" in sheets:
        ws = wb.create_sheet("Guests"); ws.append(guest_hdr)
        for g in guests:
            ws.append(list(g))
    if "Event" in sheets:
        # optional 7th value = theme (picks the tap-survey questions)
        ws = wb.create_sheet("Event"); ws.append(EVENT_HDR + (["theme"] if event and len(event) > 6 else []))
        if event:
            ws.append(list(event))
    wb.save(HERE / name)


if __name__ == "__main__":
    write("demo_event.xlsx")
    # Live demo: replace the emails with real inboxes you can reply from (not the sending Gmail account).
    # 3 seats, reminders every 2 min, RSVPs close after 6 min, birthday-party survey.
    write("live_demo_event.xlsx",
          guests=[("G001", "Guest One (VIP)", "replace-with-real-inbox-1@example.com", "Yes"),
                  ("G002", "Guest Two", "replace-with-real-inbox-2@example.com", "No"),
                  ("G003", "Guest Three", "replace-with-real-inbox-3@example.com", "No")],
          event=("LIVE-01", "Live Demo Party", 3, "replace-with-host-inbox@example.com", 2, 6, "Birthday party"))
    write("bad_missing_sheet.xlsx", sheets=("Guests",))
    write("bad_empty_guests.xlsx", guests=[])
    write("bad_guest_no_email.xlsx", guests=DEMO_GUESTS[:2] + [("G003", "Priya Nair", "", "No")])
    write("bad_no_host_email.xlsx", event=("EV-01", "Annual Client Dinner", 10, "", 15, 45))
    write("bad_many_problems.xlsx",
          guests=[("G001", "A", "a@example.com", "Yes"), ("G001", "B", "not-an-email", "Maybe"),
                  ("G003", "C", "a@example.com", "No")],
          event=("EV-02", "Offsite", 0, "host@example.com", 60, 45))
    print("Sample workbooks written to", HERE)
