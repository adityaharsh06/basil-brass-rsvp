import openpyxl
import pytest

from bb.loader import load_workbook

GH = ["guest_id", "name", "email", "vip"]
EH = ["event_id", "event_name", "venue_capacity", "host_email", "reminder_gap_minutes", "rsvp_window_minutes"]
EV = ["EV-01", "Dinner", 60, "host@example.com", 15, 45]


def book(tmp_path, guests=(("G001", "Neha", "neha@example.com", "Yes"),), event=EV, sheets=("Guests", "Event")):
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    if "Guests" in sheets:
        ws = wb.create_sheet("Guests"); ws.append(GH)
        for g in guests:
            ws.append(list(g))
    if "Event" in sheets:
        ws = wb.create_sheet("Event"); ws.append(EH)
        if event:
            ws.append(list(event))
    p = tmp_path / "t.xlsx"; wb.save(p)
    return load_workbook(p)


def test_template_file_is_valid():
    from pathlib import Path
    p = Path(__file__).resolve().parents[1] / "samples" / "BasilBrass_Input_Template.xlsx"
    if not p.exists():
        pytest.skip("template not copied")
    r = load_workbook(p)
    assert r.ok, r.errors
    assert r.event.event_id == "EV-01" and r.event.venue_capacity == 60
    assert r.guests[0].vip is True


def test_valid(tmp_path):
    r = book(tmp_path)
    assert r.ok and len(r.guests) == 1


def test_missing_sheet(tmp_path):
    r = book(tmp_path, sheets=("Guests",))
    assert not r.ok and any("Missing sheet 'Event'" in e for e in r.errors)


def test_empty_guest_list(tmp_path):
    r = book(tmp_path, guests=())
    assert not r.ok and any("empty" in e for e in r.errors)
    assert r.host_email_hint == "host@example.com"  # we can still tell the host


def test_guest_without_email(tmp_path):
    r = book(tmp_path, guests=(("G001", "Neha", "", "Yes"),))
    assert any("no email" in e for e in r.errors)


def test_no_host_email(tmp_path):
    r = book(tmp_path, event=["EV-01", "Dinner", 60, "", 15, 45])
    assert any("host_email" in e for e in r.errors)
    assert r.host_email_hint is None


def test_no_event_row(tmp_path):
    r = book(tmp_path, event=None)
    assert any("no event row" in e for e in r.errors)


@pytest.mark.parametrize("event, needle", [
    (["", "Dinner", 60, "h@example.com", 15, 45], "event_id"),
    (["EV-01", "Dinner", 0, "h@example.com", 15, 45], "venue_capacity"),
    (["EV-01", "Dinner", "sixty", "h@example.com", 15, 45], "venue_capacity"),
    (["EV-01", "Dinner", 60, "not-an-email", 15, 45], "host_email"),
    (["EV-01", "Dinner", 60, "h@example.com", 60, 45], "shorter"),
    (["EV-01", "Dinner", 60, "h@example.com", 15, 300], "two hours"),
])
def test_bad_event_values(tmp_path, event, needle):
    r = book(tmp_path, event=event)
    assert not r.ok and any(needle in e for e in r.errors), r.errors


def test_reports_all_problems_at_once(tmp_path):
    r = book(tmp_path, guests=(("G001", "A", "a@example.com", "Yes"), ("G001", "B", "bad", "Maybe"),
                               ("G003", "C", "A@example.com", "No")))
    joined = " ".join(r.errors)
    assert "duplicate guest_id" in joined and "not a valid email" in joined
    assert "'vip' must be Yes or No" in joined and "used by another guest" in joined


def test_blank_rows_ignored_and_case_insensitive_headers(tmp_path):
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    ws = wb.create_sheet("guests"); ws.append([h.upper() for h in GH])
    ws.append(["G001", "Neha", "neha@example.com", "yes"]); ws.append([None, None, None, None])
    ws = wb.create_sheet("EVENT"); ws.append(EH); ws.append(EV)
    p = tmp_path / "t.xlsx"; wb.save(p)
    assert load_workbook(p).ok


def test_not_an_excel_file(tmp_path):
    p = tmp_path / "x.xlsx"; p.write_text("hello")
    r = load_workbook(p)
    assert not r.ok and "Could not open" in r.errors[0]
