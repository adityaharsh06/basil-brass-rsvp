"""Themed tap survey: answer validation, engine rules, report sections, links and live endpoints."""
import base64
import email
import email.policy
import re

import openpyxl
import pytest

from bb import themes
from bb.models import Event
from conftest import Harness
from test_live import GUESTS, H, ME, live, start, tick, workbook  # noqa: F401 (fixture)


def dinner_yes(n=1, diet="No restrictions", main="Chicken", allergies=""):
    return {"attending": "yes", "party_size": n, "people": [{"diet": diet, "main": main} for _ in range(n)],
            "party": {}, "allergies": allergies}


# ---------------------------------------------------------------- themes / validation
def test_theme_names_resolve_in_any_form():
    assert themes.resolve_theme("Garden party") == "garden_party"
    assert themes.resolve_theme(" FORMAL_DINNER ") == "formal_dinner"
    assert themes.resolve_theme("") == "general"
    assert themes.resolve_theme("Rave") is None


def test_validation_accepts_only_listed_options():
    ok = themes.validate_answers("formal_dinner", dinner_yes(2, "Vegan", "Fish", "  peanuts \n"))
    assert ok["party_size"] == 2 and ok["allergies"] == "peanuts"
    assert themes.validate_answers("formal_dinner", {"attending": "no", "party_size": 9}) == {"attending": "no"}
    bad = [
        {"attending": "maybe"},
        {**dinner_yes(), "party_size": 6},
        {**dinner_yes(2), "people": [{"diet": "No restrictions", "main": "Chicken"}]},  # one person missing
        dinner_yes(main="Pizza"),                       # not on the menu
        dinner_yes(diet="Carnivore"),                   # not a dietary option
    ]
    for b in bad:
        with pytest.raises(themes.AnswerError):
            themes.validate_answers("formal_dinner", b)


def test_party_questions_required():
    a = {"attending": "yes", "party_size": 1, "people": [{"diet": "No restrictions"}], "party": {"music": "Pop"}}
    with pytest.raises(themes.AnswerError):  # cake flavour missing
        themes.validate_answers("birthday", a)
    a["party"]["cake"] = "Eggless"
    assert themes.validate_answers("birthday", a)["party"] == {"music": "Pop", "cake": "Eggless"}


def test_links_are_personal():
    s = b"secret"
    tok = themes.sign(s, "EV-01", "G001")
    assert themes.verify(s, "EV-01", "G001", tok)
    assert not themes.verify(s, "EV-01", "G002", tok)      # forwarded link can't answer for someone else
    assert not themes.verify(b"other", "EV-01", "G001", tok)


def test_loader_reads_optional_theme(tmp_path):
    from bb.loader import load_workbook

    def wb(theme):
        p = tmp_path / f"{theme or 'none'}.xlsx"
        w = openpyxl.Workbook(); w.remove(w.active)
        g = w.create_sheet("Guests"); g.append(["guest_id", "name", "email", "vip"]); g.append(["G001", "A", "a@x.com", "No"])
        e = w.create_sheet("Event")
        hdr = ["event_id", "event_name", "venue_capacity", "host_email", "reminder_gap_minutes", "rsvp_window_minutes"]
        row = ["EV-01", "Dinner", 5, "h@x.com", 5, 20]
        if theme is not None:
            hdr.append("theme"); row.append(theme)
        e.append(hdr); e.append(row); w.save(p)
        return load_workbook(p)
    assert wb(None).event.theme == "general"
    assert wb("Cocktail evening").event.theme == "cocktail"
    r = wb("Rave")
    assert not r.ok and "unknown theme" in r.errors[0]


# ---------------------------------------------------------------- engine rules
class SurveyHarness(Harness):
    def __init__(self, tmp_path, **kw):
        super().__init__(tmp_path, **kw)
        self.event = Event(*[getattr(self.event, f) for f in
                             ("event_id", "event_name", "venue_capacity", "host_email", "reminder_gap_minutes",
                              "rsvp_window_minutes")], "formal_dinner")
        self.engine.event = self.event
        self.engine.survey_link = lambda g: f"https://x.test/rsvp/EV-01/{g.guest_id}?k=abc"

    def survey(self, gid, answers, minute):
        self.engine.store.add_survey(gid, themes.validate_answers("formal_dinner", answers), self.start + minute * 60)


@pytest.fixture
def sh(tmp_path):
    return lambda **kw: SurveyHarness(tmp_path, **kw)


def test_invites_and_reminders_carry_the_personal_link(sh):
    h = sh(n=2)
    h.run()
    for gid in ("G001", "G002"):
        mails = h.to_guest(gid)
        invite, r1, r2 = mails[0], mails[1], mails[2]
        for m in (invite, r1, r2):
            assert f"https://x.test/rsvp/EV-01/{gid}?k=abc" in m.body
        assert "reply to this email" in invite.body  # email replies still work


def test_survey_yes_counts_like_an_email_yes(sh):
    h = sh(n=3, capacity=10)
    h.survey("G001", dinner_yes(2, "Vegetarian", "Paneer tikka", "shellfish"), 3)
    h.run()
    st = h.engine.states["G001"]
    assert h.final("G001") == ("ATTENDING", 2) and st.via == "survey" and st.dietary == ["Vegetarian", "Vegetarian"]
    assert len(h.to_guest("G001")) == 3  # invite, acknowledgement, confirmation; no reminders after answering
    final = next(m for m in h.to_host() if m.subject.endswith("Final headcount")).body
    assert final.startswith("G001 | ATTENDING | 2")
    assert "Vegetarian: 2" in final
    assert "ALLERGIES (check with the kitchen):\nG001 Guest 1: shellfish" in final
    assert "Main course: Paneer tikka 2" in final


def test_survey_no_means_never_emailed_again(sh):
    h = sh(n=2)
    h.survey("G002", {"attending": "no"}, 1)
    h.run()
    assert [m.body for m in h.to_guest("G002")][1:] == []  # only the invitation
    assert h.final("G002") == ("DECLINED", 0)


def test_latest_answer_wins_and_late_survey_is_ignored(sh):
    h = sh(n=1, capacity=10)
    h.survey("G001", dinner_yes(1), 2)
    h.survey("G001", dinner_yes(3, main="Fish"), 10)    # changed their mind: bring two more
    h.survey("G001", {"attending": "no"}, 45)          # at the close of the 45-minute window: too late
    h.run()
    assert h.final("G001") == ("ATTENDING", 3)
    assert any(a["kind"] == "ignored_late_reply" for a in h.engine.audit_records())


def test_survey_respects_capacity_and_vip_priority(sh):
    h = sh(n=2, capacity=2, vips=("G002",))
    h.survey("G001", dinner_yes(2), 1)
    h.survey("G002", dinner_yes(2), 20)   # VIP answers later but is seated first
    h.run()
    assert h.final("G002") == ("ATTENDING", 2) and h.final("G001") == ("WAITLISTED", 0)


# ---------------------------------------------------------------- live endpoints (fake Gmail)
def _link(gmail, to):
    m = next(m for m in gmail.sent(to) if "/rsvp/" in m["body"])
    return re.search(r"(/rsvp/\S+)", m["body"]).group(1)


def _workbook_with_theme(theme="Formal dinner"):
    buf = workbook(GUESTS)
    w = openpyxl.load_workbook(buf)
    e = w["Event"]; e["G1"] = "theme"; e["G2"] = theme
    import io
    out = io.BytesIO(); w.save(out); out.seek(0)
    return out


def _start_themed(client):
    return client.post("/api/live/start", headers=H, content_type="multipart/form-data",
                       data={"workbook": (_workbook_with_theme(), "e.xlsx")}).get_json()


def test_live_survey_end_to_end(live):
    client, gmail, clock = live
    assert _start_themed(client)["ok"]
    path = _link(gmail, "asha@example.com")
    assert path.startswith("/rsvp/LIVE-01/G001?k=")

    page = client.get(path)
    assert page.status_code == 200 and b"Formal dinner" in page.data and b'"guest_name": "Asha"' in page.data
    assert len(gmail.draft_store) == 1  # opening the link records nothing

    token = path.split("k=")[1]
    r = client.post("/api/rsvp/LIVE-01/G001", json={"k": token, "answers": dinner_yes(2, "Vegan", "Fish", "sesame")})
    assert r.get_json()["ok"] and len(gmail.draft_store) == 2  # answer parked in its own draft

    clock.advance(seconds=20)
    j = tick(client)
    g = next(x for x in j["guests"] if x["guest_id"] == "G001")
    assert g["status"] == "ACCEPTED" and g["party_size"] == 2 and g["via"] == "survey" and g["allergies"] == "sesame"
    assert j["theme"]["key"] == "formal_dinner"
    assert len(gmail.draft_store) == 1  # survey draft applied and removed
    assert any("Allergies: sesame" in m["body"] for m in gmail.sent("asha@example.com"))


def test_live_survey_rejects_bad_links_and_answers(live):
    client, gmail, clock = live
    _start_themed(client)
    assert client.get("/rsvp/LIVE-01/G001?k=wrong").status_code == 404
    path = _link(gmail, "vik@example.com")
    token = path.split("k=")[1]
    # Vik's token can't be used to answer for Asha
    assert client.post("/api/rsvp/LIVE-01/G001", json={"k": token, "answers": {"attending": "no"}}).status_code == 404
    r = client.post("/api/rsvp/LIVE-01/G002", json={"k": token, "answers": dinner_yes(main="Pizza")})
    assert r.status_code == 400 and len(gmail.draft_store) == 1


def test_live_survey_closed_after_window(live):
    client, gmail, clock = live
    _start_themed(client)
    path = _link(gmail, "ria@example.com")
    clock.advance(minutes=5)
    tick(client)
    assert b'"closed": true' in client.get(path).data
    r = client.post("/api/rsvp/LIVE-01/G003", json={"k": path.split("k=")[1], "answers": {"attending": "no"}})
    assert r.status_code == 409


def test_preview_page_renders_every_theme(live):
    client, _, _ = live
    for key in themes.THEMES:
        r = client.get(f"/rsvp-preview/{key}")
        assert r.status_code == 200 and themes.THEMES[key]["label"].encode() in r.data
