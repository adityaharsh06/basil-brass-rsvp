import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bb.engine import FakeClock, RSVPEngine  # noqa: E402
from bb.mailer import FakeMailer  # noqa: E402
from bb.models import Event, Guest  # noqa: E402
from bb.parser import RuleParser  # noqa: E402

HOST = "host@example.com"


def make_event(capacity=10, gap=15, window=45, event_id="EV-01"):
    return Event(event_id, "Annual Client Dinner", capacity, HOST, gap, window)


def make_guests(n=4, vips=()):
    return [Guest(f"G{i:03d}", f"Guest {i}", f"g{i}@example.com", f"G{i:03d}" in vips, i + 1)
            for i in range(1, n + 1)]


class Harness:
    def __init__(self, tmp_path, capacity=10, n=4, vips=(), gap=15, window=45, parser=None, strict_order=False):
        self.clock = FakeClock()
        self.mailer = FakeMailer(self.clock)
        self.event = make_event(capacity, gap, window)
        self.guests = make_guests(n, vips)
        self.start = self.clock.now()
        self.engine = RSVPEngine(self.event, self.guests, self.mailer, parser or RuleParser(), self.clock,
                                 state_dir=tmp_path, strict_order=strict_order)

    def reply(self, gid, body, minute):
        g = next(g for g in self.guests if g.guest_id == gid)
        self.mailer.deliver(g.email, body, at=self.start + minute * 60)

    def run(self):
        while not self.engine.tick():
            self.clock.advance(minutes=1)

    def to_guest(self, gid):
        g = next(g for g in self.guests if g.guest_id == gid)
        return self.mailer.to(g.email)

    def to_host(self):
        return self.mailer.to(HOST)

    def final(self, gid):
        s = self.engine.states[gid]
        return s.final_status, s.seats


@pytest.fixture
def harness(tmp_path):
    return lambda **kw: Harness(tmp_path, **kw)
