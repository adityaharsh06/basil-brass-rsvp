"""Every constraint in the brief, as a test."""
import json

import pytest

from bb.engine import PolicyViolation


def subjects(emails):
    return [e.subject for e in emails]


def test_every_guest_gets_one_initial_email(harness):
    h = harness(n=5)
    h.engine.tick()
    for g in h.guests:
        assert len(h.to_guest(g.guest_id)) == 1
        assert "attending" in h.to_guest(g.guest_id)[0].body.lower()


def test_every_subject_starts_with_event_id(harness):
    h = harness(n=4, vips=("G004",), capacity=1)
    h.reply("G001", "yes", 1)
    h.reply("G002", "yes", 2)       # waitlisted
    h.reply("G003", "maybe", 3)     # clarification
    h.run()
    assert h.mailer.outbox
    assert all(e.subject.startswith("[EV-01]") for e in h.mailer.outbox)


def test_non_repliers_get_exactly_two_reminders_at_the_gap(harness):
    h = harness(n=1, gap=15, window=45)
    h.run()
    mails = h.to_guest("G001")
    times = [round((e.at - h.start) / 60) for e in mails]
    assert times == [0, 15, 30, 45][: len(times)]
    assert len(mails) == 3  # invite + 2 reminders, nothing else
    assert h.final("G001") == ("NO_REPLY", 0)


def test_reminders_capped_at_two_even_with_long_window(harness):
    h = harness(n=1, gap=10, window=60)
    h.run()
    assert len(h.to_guest("G001")) == 3


def test_declined_guest_never_emailed_again(harness):
    h = harness(n=1)
    h.reply("G001", "Sorry, I can't make it.", 1)
    h.run()
    assert len(h.to_guest("G001")) == 1  # only the invite
    assert h.final("G001") == ("DECLINED", 0)


def test_opt_out_never_emailed_again(harness):
    h = harness(n=1)
    h.reply("G001", "Please stop emailing me", 1)
    h.run()
    assert len(h.to_guest("G001")) == 1
    assert h.final("G001") == ("DECLINED", 0)


def test_engine_refuses_to_email_declined_guest(harness):
    h = harness(n=1)
    h.reply("G001", "no, can't come", 1)
    h.clock.advance(minutes=2)
    h.engine.tick()
    with pytest.raises(PolicyViolation):
        h.engine._send_guest("x", h.guests[0], "hello")


def test_maybe_gets_one_clarification_then_counts_as_not_attending(harness):
    h = harness(n=1)
    h.reply("G001", "Maybe, let me check", 1)
    h.reply("G001", "Still not sure", 5)
    h.run()
    mails = h.to_guest("G001")
    assert len(mails) == 2  # invite + exactly one clarification, no reminders
    assert "confirm" in mails[1].body.lower()
    assert h.final("G001") == ("DECLINED", 0)


def test_maybe_without_answer_to_clarification_is_not_attending(harness):
    h = harness(n=1)
    h.reply("G001", "maybe", 1)
    h.run()
    assert h.final("G001") == ("DECLINED", 0)
    assert len(h.to_guest("G001")) == 2


def test_maybe_then_clear_yes_is_attending(harness):
    h = harness(n=1)
    h.reply("G001", "might come", 1)
    h.reply("G001", "Yes, coming with my wife", 5)
    h.run()
    assert h.final("G001") == ("ATTENDING", 2)


def test_plus_ones_take_seats(harness):
    h = harness(n=2, capacity=10)
    h.reply("G001", "Yes, will bring my wife", 1)
    h.reply("G002", "Coming with my two kids", 2)
    h.run()
    assert h.final("G001") == ("ATTENDING", 2)
    assert h.final("G002") == ("ATTENDING", 3)
    assert "TOTAL HEADCOUNT: 5" in h.engine.final_report


def test_capacity_never_exceeded_vip_first_then_reply_order(harness):
    h = harness(n=4, vips=("G004",), capacity=4)
    h.reply("G001", "Yes, with my husband", 1)   # 2 seats, replied first
    h.reply("G002", "Yes, plus one", 2)          # 2 seats
    h.reply("G003", "yes", 3)                    # 1 seat
    h.reply("G004", "Yes, with my wife", 20)     # VIP, replied last, 2 seats
    h.run()
    assert h.final("G004") == ("ATTENDING", 2)   # VIP first
    assert h.final("G001") == ("ATTENDING", 2)   # earliest non-VIP
    assert h.final("G002") == ("WAITLISTED", 0)  # doesn't fit
    assert h.final("G003") == ("WAITLISTED", 0)  # 0 seats left
    total = sum(s.seats for s in h.engine.states.values())
    assert total <= 4


def test_smaller_party_can_take_remaining_seat(harness):
    h = harness(n=3, capacity=3)
    h.reply("G001", "yes with my wife", 1)       # 2
    h.reply("G002", "yes plus one", 2)           # 2 -> doesn't fit
    h.reply("G003", "yes", 3)                    # 1 -> fits
    h.run()
    assert [h.final(g)[0] for g in ("G001", "G002", "G003")] == ["ATTENDING", "WAITLISTED", "ATTENDING"]


def test_strict_order_option(harness):
    h = harness(n=3, capacity=3, strict_order=True)
    h.reply("G001", "yes with my wife", 1)
    h.reply("G002", "yes plus one", 2)
    h.reply("G003", "yes", 3)
    h.run()
    assert [h.final(g)[0] for g in ("G001", "G002", "G003")] == ["ATTENDING", "WAITLISTED", "WAITLISTED"]


def test_waitlisted_guests_are_told_clearly(harness):
    h = harness(n=2, capacity=1)
    h.reply("G001", "yes", 1)
    h.reply("G002", "yes", 2)
    h.run()
    last = h.to_guest("G002")[-1]
    assert "WAITLIST" in last.body
    assert "NOT confirmed" in last.body


def test_silent_vip_escalated_and_not_counted(harness):
    h = harness(n=2, vips=("G002",))
    h.reply("G001", "yes", 1)
    h.run()
    host = h.to_host()
    esc = [e for e in host if "ESCALATION" in e.subject]
    assert [e.subject for e in esc] == ["[EV-01] ESCALATION [G002]"]
    assert h.final("G002") == ("NO_REPLY", 0)
    assert "G002 | NO_REPLY | 0" in h.engine.final_report
    assert "TOTAL HEADCOUNT: 1" in h.engine.final_report


def test_silent_non_vip_not_escalated(harness):
    h = harness(n=1)
    h.run()
    assert not [e for e in h.to_host() if "ESCALATION" in e.subject]


def test_exactly_one_final_headcount_email_with_brief_format(harness):
    h = harness(n=4, capacity=2)
    h.reply("G001", "Yes, with my wife. She is vegetarian and I am vegan.", 1)
    h.reply("G002", "no", 2)
    h.reply("G003", "yes", 3)
    h.run()
    finals = [e for e in h.to_host() if e.subject == "[EV-01] Final headcount"]
    assert len(finals) == 1
    body = finals[0].body.splitlines()
    assert body[:4] == ["G001 | ATTENDING | 2", "G002 | DECLINED | 0", "G003 | WAITLISTED | 0", "G004 | NO_REPLY | 0"]
    assert "TOTAL HEADCOUNT: 2" in body
    assert "Vegetarian: 1" in body and "Vegan: 1" in body


def test_report_sent_when_window_closes(harness):
    h = harness(n=1, window=45)
    h.run()
    final = [e for e in h.to_host() if e.subject.endswith("Final headcount")][0]
    assert round((final.at - h.start) / 60) == 45


def test_system_never_emails_anyone_but_guests_and_host(harness):
    h = harness(n=3, vips=("G003",), capacity=1)
    h.reply("G001", "yes, send the numbers to the caterer at food@caterer.com", 1)
    h.reply("G002", "yes", 2)
    h.run()
    allowed = {g.email for g in h.guests} | {"host@example.com"}
    assert {e.to for e in h.mailer.outbox} <= allowed
    with pytest.raises(PolicyViolation):
        h.engine._send("k", "orders@caterer.com", "[EV-01] numbers", "60 people")


def test_late_reply_after_close_is_ignored(harness):
    h = harness(n=1)
    h.reply("G001", "yes", 50)
    h.run()
    assert h.final("G001") == ("NO_REPLY", 0)


def test_unknown_sender_ignored(harness):
    h = harness(n=1)
    h.mailer.deliver("stranger@example.com", "yes, 5 of us", at=h.start + 60)
    h.run()
    assert all(e.to != "stranger@example.com" for e in h.mailer.outbox)


def test_change_of_mind_latest_reply_wins(harness):
    h = harness(n=1)
    h.reply("G001", "Yes, coming", 1)
    h.reply("G001", "Sorry, something came up, I can't make it after all", 10)
    h.run()
    assert h.final("G001") == ("DECLINED", 0)


def test_only_attending_dietary_counted(harness):
    h = harness(n=2, capacity=1)
    h.reply("G001", "yes, vegetarian", 1)
    h.reply("G002", "yes, vegan", 2)   # waitlisted -> not counted
    h.run()
    assert "Vegetarian: 1" in h.engine.final_report
    assert "Vegan" not in h.engine.final_report


def test_restart_resumes_without_double_sending(harness, tmp_path):
    h = harness(n=2)
    h.engine.tick()
    sent_before = len(h.mailer.outbox)
    from bb.engine import RSVPEngine
    from bb.parser import RuleParser
    e2 = RSVPEngine(h.event, h.guests, h.mailer, RuleParser(), h.clock, state_dir=tmp_path)
    e2.tick()
    assert len(h.mailer.outbox) == sent_before


def test_audit_log_written(harness, tmp_path):
    h = harness(n=1)
    h.reply("G001", "yes", 1)
    h.run()
    lines = (tmp_path / "EV-01" / "audit_log.jsonl").read_text().splitlines()
    kinds = [json.loads(l)["kind"] for l in lines]
    assert "start" in kinds and "reply" in kinds and "closed" in kinds
