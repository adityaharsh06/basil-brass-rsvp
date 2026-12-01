"""/api/run is what an automated test script would call: many input shapes, never an HTML crash page."""
import io
import json

import openpyxl
import pytest

import api.index as web

GUEST_HDR = ["guest_id", "name", "email", "vip"]
EVENT_HDR = ["event_id", "event_name", "venue_capacity", "host_email", "reminder_gap_minutes", "rsvp_window_minutes"]
GUESTS = [["G001", "Asha", "asha@example.com", "Yes"], ["G002", "Vik", "vik@example.com", "No"],
          ["G003", "Ria", "ria@example.com", "No"]]
EVENT = ["EV-09", "Test Dinner", 3, "host@example.com", 10, 30]


def xlsx(guests=GUESTS, event=EVENT, replies=None, guest_hdr=GUEST_HDR, event_hdr=EVENT_HDR):
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    g = wb.create_sheet("Guests"); g.append(guest_hdr)
    for r in guests:
        g.append(r)
    e = wb.create_sheet("Event"); e.append(event_hdr); e.append(event)
    if replies is not None:
        r = wb.create_sheet("Replies"); r.append(["minute", "guest_id", "reply"])
        for row in replies:
            r.append(row)
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def client():
    return web.app.test_client()


def post_file(client, data, field="file", name="event.xlsx", **form):
    return client.post("/api/run", data={field: (io.BytesIO(data), name), **form}, content_type="multipart/form-data")


REPLIES = [[2, "G002", "Yes, coming with my wife. She's vegetarian."], [5, "ria@example.com", "Sorry, can't make it."]]


def test_upload_with_replies_sheet(client):
    r = post_file(client, xlsx(replies=REPLIES))
    j = r.get_json()
    assert r.status_code == 200 and j["ok"]
    assert j["final_headcount"].splitlines()[:3] == ["G001 | NO_REPLY | 0", "G002 | ATTENDING | 2", "G003 | DECLINED | 0"]
    assert j["total_headcount"] == 2 and "Vegetarian: 1" in j["final_headcount"]
    assert j["escalations"] == ["[EV-09] ESCALATION [G001]"]
    assert all(e["subject"].startswith("[EV-09]") for e in j["emails"])


@pytest.mark.parametrize("field", ["file", "workbook", "upload", "excel"])
def test_any_upload_field_name(client, field):
    assert post_file(client, xlsx(), field=field).get_json()["ok"]


def test_replies_as_form_json_override_sheet(client):
    replies = json.dumps([{"minute": 1, "guest_id": "G001", "body": "yes, just me"}])
    j = post_file(client, xlsx(replies=REPLIES), replies=replies).get_json()
    assert j["final_headcount"].startswith("G001 | ATTENDING | 1\nG002 | NO_REPLY | 0")


def test_raw_body_upload(client):
    r = client.post("/api/run", data=xlsx(), content_type="application/octet-stream")
    assert r.get_json()["ok"]


def test_json_input(client):
    body = {"event": dict(zip(EVENT_HDR, EVENT)), "guests": [dict(zip(GUEST_HDR, g)) for g in GUESTS],
            "replies": [{"minute": 3, "guest_id": "G001", "reply": "Yes, with my husband"}]}
    j = client.post("/api/run", json=body).get_json()
    assert j["ok"] and j["final_headcount"].startswith("G001 | ATTENDING | 2")


def test_plain_text_format(client):
    r = client.post("/api/run?format=text", data={"file": (io.BytesIO(xlsx(replies=REPLIES)), "e.xlsx")},
                    content_type="multipart/form-data")
    assert r.mimetype == "text/plain" and r.data.decode().startswith("G001 | NO_REPLY | 0")


def test_friendly_header_spellings(client):
    j = post_file(client, xlsx(guest_hdr=["Guest ID", "Name", "Email", "VIP"],
                               event_hdr=[h.replace("_", " ").title() for h in EVENT_HDR])).get_json()
    assert j["ok"]


# ---------------- exceptions: clear error, correct status, app keeps running
def test_no_input(client):
    r = client.post("/api/run")
    assert r.status_code == 400 and "No workbook received" in r.get_json()["errors"][0]


def test_csv_upload_rejected(client):
    r = post_file(client, b"guest_id,name\nG001,A\n", name="guests.csv")
    assert r.status_code == 400 and "CSV" in r.get_json()["errors"][0]


def test_corrupt_xlsx(client):
    r = post_file(client, b"PK\x03\x04 this is not really a workbook")
    assert r.status_code == 400 and "Could not open" in r.get_json()["errors"][0]


def test_invalid_workbook_lists_every_problem_and_host_email(client):
    bad = xlsx(guests=[["G001", "A", "", "Yes"], ["G001", "B", "b@x.com", "Maybe"]], event=["EV-09", "X", 0, "host@example.com", 10, 30])
    j = post_file(client, bad).get_json()
    assert not j["ok"] and len(j["errors"]) >= 4
    assert j["host_email"]["to"] == "host@example.com" and "NO emails" in j["host_email"]["body"]


def test_empty_guest_list(client):
    j = post_file(client, xlsx(guests=[])).get_json()
    assert not j["ok"] and "empty" in j["errors"][0]


def test_bad_replies_json(client):
    r = post_file(client, xlsx(), replies="not json")
    assert r.status_code == 400 and not r.get_json()["ok"]


def test_unknown_guest_reply_is_skipped_with_warning(client):
    j = post_file(client, xlsx(replies=[[1, "G999", "yes"]])).get_json()
    assert j["ok"] and "skipped" in j["warnings"][0]


def test_too_large_upload(client):
    r = post_file(client, b"PK" + b"0" * (3 * 1024 * 1024))
    assert r.status_code == 413 and r.get_json()["ok"] is False


def test_unknown_api_path_and_method(client):
    assert client.get("/api/nope").get_json()["ok"] is False
    assert client.get("/api/simulate").status_code == 405
    assert client.get("/api/run").get_json()["ok"]  # usage help
    assert client.get("/").status_code == 200       # app still fine
