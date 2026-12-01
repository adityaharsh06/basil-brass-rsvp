"""Basil & Brass RSVP system - command line.

  python main.py validate  <workbook.xlsx>
  python main.py run       <workbook.xlsx> [--poll 30] [--parser auto|claude|rules]
  python main.py simulate  <workbook.xlsx> <scenario.json> [--parser rules|claude]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from bb import templates as T
from bb.engine import FakeClock, RealClock, RSVPEngine
from bb.loader import format_errors, load_workbook
from bb.mailer import ConsoleMailer, FakeMailer
from bb.parser import ClaudeParser, RuleParser
from bb.themes import validate_answers

ROOT = Path(__file__).resolve().parent


def load_env():
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass


def pick_parser(choice: str):
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    if choice == "rules" or (choice == "auto" and not has_key):
        logging.info("Reply parser: rule-based")
        return RuleParser()
    logging.info("Reply parser: Claude (%s)", os.environ.get("BB_MODEL", "claude-opus-5-5"))
    return ClaudeParser(model=os.environ.get("BB_MODEL", "claude-opus-5-5"))


def validate_or_report(path: str, mailer) -> "LoadResult":
    res = load_workbook(path)
    if res.ok:
        return res
    body = format_errors(res)
    if res.host_email_hint:
        mailer.send(to=res.host_email_hint, subject=T.validation_subject(res.event_id_hint), body=body)
        print(f"Input rejected. The host ({res.host_email_hint}) has been emailed the problems. No guest was contacted.")
    else:
        print("Input rejected, and there is no valid host email to notify. No guest was contacted.\n")
        print(body)
        (ROOT / "validation_errors.txt").write_text(body, encoding="utf-8")
    return res


def cmd_validate(a):
    res = load_workbook(a.workbook)
    if res.ok:
        e = res.event
        vip = sum(g.vip for g in res.guests)
        print(f"OK: {e.event_id} '{e.event_name}' - {len(res.guests)} guests ({vip} VIP), capacity {e.venue_capacity}, "
              f"reminders every {e.reminder_gap_minutes} min, window {e.rsvp_window_minutes} min, host {e.host_email}")
        return 0
    print(format_errors(res))
    return 2


def cmd_run(a):
    from bb.mailer import GmailMailer
    mailer = GmailMailer.from_files(credentials_file=str(ROOT / "credentials.json"), token_file=str(ROOT / "token.json"))
    res = validate_or_report(a.workbook, mailer)
    if not res.ok:
        return 2
    engine = RSVPEngine(res.event, res.guests, mailer, pick_parser(a.parser), RealClock(),
                        state_dir=ROOT / "runs", strict_order=a.strict_order)
    print(f"Running {res.event.event_id}: {len(res.guests)} guests. Polling every {a.poll}s. Ctrl+C is safe; re-run to resume.")
    engine.run(poll_seconds=a.poll)
    print("\nFinal headcount sent to host:\n")
    print(engine.final_report)
    return 0


def cmd_simulate(a):
    """Run the whole flow offline with a fake clock and scripted guest replies."""
    clock = FakeClock()
    mailer = FakeMailer(clock)
    res = load_workbook(a.workbook)
    if not res.ok:
        # show exactly what the host would receive
        validate_or_report(a.workbook, ConsoleMailer())
        return 2
    scenario = json.loads(Path(a.scenario).read_text(encoding="utf-8"))
    by_id = {g.guest_id: g for g in res.guests}
    state_dir = ROOT / "runs_sim"
    sf = state_dir / res.event.event_id
    for f in ("state.json", "audit_log.jsonl", "final_headcount.txt"):
        (sf / f).unlink(missing_ok=True)
    for f in (sf / "surveys").glob("*.json") if (sf / "surveys").exists() else []:
        f.unlink()
    engine = RSVPEngine(res.event, res.guests, mailer, pick_parser(a.parser), clock, state_dir=state_dir,
                        strict_order=a.strict_order)
    start = clock.now()
    for r in scenario["replies"]:
        if "survey" in r:  # a tap-survey answer instead of an email
            answers = validate_answers(res.event.theme, r["survey"])
            engine.store.add_survey(r["guest_id"], answers, start + r["minute"] * 60)
        else:
            mailer.deliver(by_id[r["guest_id"]].email, r["body"], at=start + r["minute"] * 60)
    minute = 0
    while not engine.tick():
        clock.advance(minutes=1)
        minute += 1
    for e in mailer.outbox:
        t = int((e.at - start) / 60)
        print(f"\n[t+{t:>3} min] To: {e.to}\nSubject: {e.subject}")
        if a.verbose or e.to == res.event.host_email:
            print(e.body)
    print(f"\nSimulation finished at t+{minute} min. {len(mailer.outbox)} emails sent. "
          f"Audit log: {sf / 'audit_log.jsonl'}")
    return 0


def main(argv=None):
    load_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(description="Basil & Brass automated RSVP + headcount")
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate"); v.add_argument("workbook"); v.set_defaults(fn=cmd_validate)
    r = sub.add_parser("run"); r.add_argument("workbook")
    r.add_argument("--poll", type=int, default=30)
    r.add_argument("--parser", choices=["auto", "claude", "rules"], default="auto")
    r.add_argument("--strict-order", action="store_true")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("simulate"); s.add_argument("workbook"); s.add_argument("scenario")
    s.add_argument("--parser", choices=["auto", "claude", "rules"], default="rules")
    s.add_argument("--strict-order", action="store_true")
    s.add_argument("-v", "--verbose", action="store_true", help="print every email body")
    s.set_defaults(fn=cmd_simulate)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
