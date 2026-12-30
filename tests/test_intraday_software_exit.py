"""Two independent callers, one append-only account and a synthetic Day broker."""

from collections import Counter
from dataclasses import replace
from datetime import time, timedelta
from random import Random

import pytest

from test_intraday_orders import CASH, LONG, OPEN, SHORT, tick
from intraday_orders import DayJournal, DaySnapshot, Fill, Outcome, Report, latest_check, signal, step


class Store:
    def __init__(self):
        self.rows = {0: DayJournal(OPEN.date(), CASH.equity)}
        self.sends = set()

    @property
    def head(self):
        return self.rows[len(self.rows) - 1]

    def create(self, prior, row):
        assert row.sequence == prior.sequence + 1
        if row.sequence in self.rows:
            return False
        assert self.head == prior
        self.rows[row.sequence] = row
        return True


class Exchange:
    def __init__(self):
        self.orders = {}
        self.fills = []
        self.cancels = []
        self.bought = self.sold = 0
        self.settled, self.equity = CASH.settled, CASH.equity
        self.halted = self.lose_reply = self.lose_request = False

    @property
    def position(self):
        return self.bought - self.sold

    @property
    def working(self):
        return tuple(o for o in self.orders.values() if o.status == "working")

    @property
    def latest(self):
        return next(reversed(self.orders.values()))

    def snapshot(self, since, ids):
        report = self.orders.get(ids[0]) if ids else None
        terminal = report if report and report.status != "working" else None
        fills = tuple(f for f in self.fills if f.check == since)
        symbol = self.latest.intent.symbol if self.position else None
        sellable = 0 if any(o.intent.side == "sell" for o in self.working) else self.position
        return DaySnapshot(True, self.settled, self.equity, sellable, symbol, self.position, self.working,
                           terminal, fills[::-1] + fills[:1], halted=self.halted)

    def submit(self, intent):
        assert not self.halted and not self.working and intent.key not in self.orders
        assert intent.validity == "RTH_DAY" and type(intent.shares) is int and intent.shares > 0
        if intent.side == "sell":
            assert intent.kind == "market" and intent.limit is None and intent.shares == self.position
            assert intent.number in (1, 2)
        else:
            assert not self.position and intent.kind == "limit" and intent.limit > 0
        if self.lose_request:
            return Outcome("unknown")
        broker_id = str(len(self.orders) + 1)
        self.orders[intent.key] = Report(intent, broker_id, "working", 0)
        return Outcome("unknown") if self.lose_reply else Outcome("accepted", broker_id)

    def cancel(self, broker_id):
        (order,) = self.working
        assert order.intent.side == "buy" and order.broker_id == broker_id
        self.cancels.append(broker_id)  # Still working until terminal detail arrives.
        return Outcome("unknown") if self.lose_reply else Outcome("accepted", broker_id)

    def end(self, status="cancelled", transient=True):
        (order,) = self.working
        self.orders[order.intent.key] = order._replace(status=status, transient=transient)

    def fill(self, quantity=None):
        (order,) = self.working
        intent = order.intent
        left = intent.shares - order.cumulative
        amount = left if quantity is None else quantity
        assert not self.halted and 0 < amount <= left
        sale = intent.side == "sell"
        if sale:
            self.sold += amount
        else:
            self.bought += amount
            self.settled -= amount * intent.limit
        assert 0 <= self.sold <= self.bought
        self.fills.append(Fill(str(len(self.fills)), intent.check, intent.symbol, sale, -amount if sale else amount))
        self.orders[intent.key] = order._replace(cumulative=order.cumulative + amount)
        if amount == left:
            self.end("filled", False)


class Runner:
    def __init__(self, store, broker, backup):
        self.store, self.broker, self.backup = store, broker, backup
        self.right = self.outcome = None

    def check_repeat(self, head):
        prior = self.store.rows[head.sequence - 1]
        if prior.attempt == head.attempt and prior.intent == head.intent:
            assert head.attempt == "cancel" and head.cancel_at - prior.cancel_at >= timedelta(seconds=10)

    def plan(self, m, c=CASH, responding=True, peer_age=timedelta(0), **facts):
        head = self.store.head
        ids = (head.intent.key,) if head.intent else ()
        snapshot = self.broker.snapshot(head.entry.check if head.entry else m.now, ids)
        right, self.right = self.right, None
        result = step(m, c, head, replace(snapshot, **facts), backup=self.backup,
                      responding=responding, peer_age=peer_age, just_written=right)
        if result.action in ("submit", "cancel"):
            assert right == head and head.attempt == result.action
            self.check_repeat(head)
            assert c.session and c.lease and time(9, 30) <= m.now.time() < m.close
            if result.action == "submit" and head.intent.side == "buy":
                assert not self.backup and responding and c.permit and not head.locked
                assert head.entry.check.time() <= time(15, 30) and m.now - head.entry.check <= timedelta(seconds=60)
        assert not result.journal.covered and not result.journal.active
        return head, result

    def apply(self, prior, result):
        if result.journal != prior and not self.store.create(prior, result.journal):
            return False
        if result.action == "write_attempt":
            self.right = result.journal
        if result.action in ("submit", "cancel"):
            assert self.store.head == result.journal and prior.sequence not in self.store.sends
            self.store.sends.add(prior.sequence)
            if result.action == "submit":
                self.outcome = self.broker.submit(prior.intent)
            else:
                self.outcome = self.broker.cancel(prior.broker_id)
        return True

    def run(self, m, c=CASH, **kwargs):
        prior, result = self.plan(m, c, **kwargs)
        assert self.apply(prior, result)
        return result

    def send(self, m, c=CASH, action="submit", **kwargs):
        assert self.run(m, c, **kwargs).action == "write_attempt"
        result = self.run(m, c, **kwargs)
        assert result.action == action
        return result.journal.intent


def pair():
    store, broker = Store(), Exchange()
    return Runner(store, broker, False), Runner(store, broker, True), broker


def held(m=tick()):
    first, second, broker = pair()
    first.send(m)
    broker.fill()
    assert second.run(m).state == "held"
    return first, second, broker


STOP = replace(CASH, permit=False)


def test_cancel_ack_late_fill_partial_sale_and_reversal():
    first, second, broker = pair()
    buy = first.send(tick())
    assert (buy.symbol, buy.shares, buy.limit) == (LONG, 10, 1000)
    broker.fill(2)
    second.send(tick(), action="cancel")
    assert first.run(tick()).state == "entering"
    broker.fill(3)
    broker.end()
    pending = second.run(tick(), reports=(), position=2, sellable=2)
    assert pending.reason == "await_fills" and pending.journal.final is None
    assert first.run(tick()).state == "held"
    assert second.run(tick()).journal.final == 5
    sale = first.send(tick(60))
    assert sale.shares == 5 and sale.check == buy.check
    broker.fill(3)
    assert second.run(tick(60)).reason == "working"
    broker.fill()
    assert first.run(tick(60), terminal=None).reason == "sale_unconfirmed"
    flat = second.run(tick(60))
    assert flat.reason == "confirmed_flat"
    assert flat.journal.reconciled == (broker.latest, frozenset(broker.fills))
    assert first.run(tick(60), settled=0).reason == "zero_size"
    assert first.send(tick(60), settled=999).symbol == SHORT


@pytest.mark.parametrize("when", [tick(), tick(388)])
def test_stop_or_deadline_during_entry(when):
    first, second, broker = pair()
    first.send(tick())
    broker.fill(1)
    controls = STOP if when.now == tick().now else CASH
    first.send(when, controls, action="cancel")
    assert second.run(when).journal.closing
    broker.fill(2)
    broker.end()
    assert second.send(when).shares == 3
    broker.fill()
    assert first.run(when).stopped


@pytest.mark.parametrize("backup", [False, True])
def test_deadlines_and_no_1555_freeze(backup):
    first, second, broker = held(tick(360))
    actor = second if backup else first
    offset = 15 if backup else 0
    assert actor.run(tick(388, offset - 1)).state == "held"
    assert actor.send(tick(388, offset)).symbol == SHORT
    assert second.run(tick(388, 15)).alarm == "close_incident"
    broker.fill()
    assert first.run(tick(390)).stopped


@pytest.mark.parametrize("point", ["before", "after", "lost_request", "lost_reply"])
def test_sale_crash_and_unknown_outcomes(point):
    first, second, broker = held()
    proposal = first.plan(tick(), STOP)
    if point == "before":
        assert second.send(tick(), STOP) == proposal[1].journal.intent
        return
    assert first.apply(*proposal)
    if point != "after":
        broker.lose_request = point == "lost_request"
        broker.lose_reply = point == "lost_reply"
        assert first.run(tick(), STOP).action == "submit"
        assert first.outcome == Outcome("unknown")
    first.right = None  # Restart after the unique append, even if no call was made.
    for actor in (second, first):
        assert actor.run(tick(30, 30)).alarm == "attempt_timeout"
        assert actor.run(tick(388, 15)).action == "wait"
    if point == "lost_reply":
        assert second.store.head.broker_id == broker.latest.broker_id
        broker.fill()
        assert first.run(tick(389)).stopped
    else:
        assert not broker.working and broker.position == 10


def test_simultaneous_jobs_only_unique_create_wins_and_stale_right_expires():
    first, second, broker = held()
    a, b = first.plan(tick(), STOP), second.plan(tick(), STOP)
    assert a == b
    assert second.apply(*b) and not first.apply(*a)
    assert first.run(tick()).action == "wait"
    assert second.run(tick()).action == "submit"
    assert len(broker.working) == 1 and len(first.store.sends) == 2
    first, second, broker = pair()
    assert first.run(tick()).action == "write_attempt"
    assert second.run(tick(), STOP).journal.locked
    assert first.run(tick()).action == "wait" and not broker.orders


@pytest.mark.parametrize("status", ["expired", "cancelled", "rejected"])
def test_one_replacement_only_for_proven_transient_terminal(status):
    first, second, broker = held()
    original = first.send(tick(), STOP)
    if status != "rejected":
        broker.fill(4)
    broker.end(status)
    assert second.run(tick(), terminal=None).action == "wait"
    replacement = second.send(tick())
    assert replacement == original._replace(number=2, shares=broker.position)
    broker.end(status)
    result = first.run(tick())
    assert result.alarm == "sale_exhausted" and result.journal.review
    assert second.run(tick()).state == "review"


def test_non_transient_rejection_and_wrong_identity_latch_review():
    first, second, broker = held()
    first.send(tick(), STOP)
    broker.end("rejected", False)
    assert second.run(tick()).journal.review
    first, second, broker = held()
    first.send(tick(), STOP)
    assert second.run(tick()).journal.broker_id == broker.latest.broker_id
    broker.end()
    for fake in (broker.latest._replace(broker_id="foreign"),
                 broker.latest._replace(intent=broker.latest.intent._replace(shares=1))):
        assert first.plan(tick(), terminal=fake)[1].journal.review
    assert first.run(tick(), position=1).journal.review
    assert second.run(tick()).state == "review"


@pytest.mark.parametrize("cause", ["permit", "loss", "budget", "heartbeat", "feed"])
def test_early_closing_latches_through_halt_and_missing_quotes(cause):
    first, second, broker = held()
    broker.halted = True
    c = STOP if cause == "permit" else replace(CASH, sleeve_loss=CASH.budget if cause == "budget" else 0)
    if cause == "loss":
        broker.equity -= CASH.daily_limit
    stale = replace(tick(60, 60), through=OPEN, quotes={})
    result = second.run(stale, c, responding=cause != "heartbeat")
    assert result.journal.closing and result.action == "wait" and result.alarm
    assert result.journal.ended == (cause == "budget")
    assert result.journal.locked == (cause != "feed")
    broker.halted = False
    assert first.run(stale, sellable=0).action == "wait"
    assert first.send(stale).shares == 10


def test_carry_reduces_only_unreserved_residual_and_preserves_unknown():
    tomorrow = replace(tick(), now=OPEN + timedelta(days=1))
    first, second, broker = held()
    assert second.run(replace(tomorrow, now=tomorrow.now - timedelta(seconds=1))).action == "wait"
    assert second.send(tomorrow).check == tick().now
    broker.fill()
    assert first.run(tomorrow).stopped
    first, second, broker = held()
    assert first.run(tick(), STOP).action == "write_attempt"
    incident = second.run(tomorrow)
    assert incident.alarm and incident.journal.intent.number == 1 and incident.action == "wait"
    assert not broker.working and broker.position == 10


def test_buy_admission_and_dispatch_recheck():
    first, second, broker = pair()
    assert second.run(tick()).action == "wait"
    assert first.plan(tick(), peer_age=None)[1].stopped
    assert first.run(tick(30, 61)).action == "wait"
    assert first.send(tick(360, 10)).symbol == SHORT
    first, second, broker = pair()
    assert first.run(replace(tick(360), close=time(13))).stopped
    for m, c, facts in [
        (tick(360, 61), CASH, {}), (tick(), STOP, {}), (tick(), CASH, {"settled": 0}),
        (tick(), CASH, {"current": False}), (tick(), CASH, {"responding": False}),
        (tick(), replace(CASH, lease=False), {}), (tick(), replace(CASH, session=False), {}),
        (tick(), CASH, {"halted": True}), (tick(), CASH, {"equity": CASH.equity - CASH.daily_limit}),
    ]:
        first, second, broker = pair()
        assert first.run(tick(360 if m.now.hour == 15 else 30)).action == "write_attempt"
        assert first.run(m, c, **facts).action not in ("submit", "cancel")
        assert not broker.orders
    first, second, broker = pair()
    assert first.send(tick(30, 60)).shares == 10


def test_freshness_and_supervision_boundaries():
    first, second, broker = held()
    assert second.run(replace(tick(60, 59), through=OPEN)).state == "held"
    assert second.send(replace(tick(60, 60), through=OPEN)).shares == 10
    first, second, broker = held()
    assert second.run(tick(), peer_age=timedelta(seconds=29)).state == "held"
    result = second.run(tick(), peer_age=timedelta(seconds=60))
    assert result.alarm == "lost_supervision" and result.journal.locked
    assert second.run(tick()).action == "submit"
    first, second, broker = pair()
    first.send(tick())
    broker.fill(1)
    second.send(tick(), action="cancel")
    first.send(tick(30, 29), action="cancel")
    assert first.run(tick(30, 30)).alarm == "attempt_timeout"
    broker.end()
    assert second.send(tick(30, 31)).shares == 1


@pytest.mark.parametrize("change", [
    {"sellable": 0}, {"halted": True}, {"current": False}, {"conflict": True}, {"position": 4},
])
def test_sale_dispatch_rechecks_reservation(change):
    first, second, broker = held()
    assert first.run(tick(), STOP).action == "write_attempt"
    assert first.run(tick(), **change).action not in ("submit", "cancel")
    assert second.run(tick()).action not in ("submit", "cancel")
    assert not broker.working


def test_unconfirmed_buy_and_immediate_cancel_never_repeat():
    first, second, broker = pair()
    broker.lose_reply = True
    first.send(tick())
    assert first.outcome.status == "unknown"
    a, b = first.plan(tick()), second.plan(tick())
    assert first.apply(*a) and not second.apply(*b)
    broker.fill(1)
    assert first.run(tick()).action == "cancel"
    assert first.outcome.status == "unknown"
    assert second.run(tick()).action == "wait"
    broker.fill()
    assert second.run(tick()).state == "held"
    assert len(broker.cancels) == 1


def test_same_direction_after_close_and_zero_fill_use_the_check():
    first, second, broker = held()
    second.send(replace(tick(90, 60), through=OPEN))
    broker.fill()
    assert first.run(tick(90, 60)).state == "flat"
    assert first.run(tick(90, 60)).reason == "used_check"
    first, second, broker = pair()
    first.send(tick())
    broker.end("rejected")
    assert first.run(tick()).state == "flat"
    assert first.run(tick()).reason == "used_check"


def random_broker(rng, broker, events):
    broker.halted = rng.randrange(22) == 0
    broker.lose_request = rng.randrange(25) == 0
    broker.lose_reply = rng.randrange(9) == 0
    if broker.halted or not broker.working:
        return
    order = broker.latest
    if rng.randrange(6) == 0:
        broker.end(rng.choice(["cancelled", "expired"]))
    elif rng.randrange(3):
        left = order.intent.shares - order.cumulative
        amount = rng.randint(1, left)
        broker.fill(amount)
        events["partial_" + order.intent.side] += int(amount < left)
        events["late"] += int(order.broker_id in broker.cancels)


@pytest.mark.parametrize("seed", [166, 1166, 2166])
def test_two_runners_random_interleavings(seed, monkeypatch):
    rng = Random(seed)
    events = Counter()
    schedules = [[tick(start, sec) for sec in range(0, 40, 5)] +
                 [tick(end, sec) for sec in range(0, 60, 5)] +
                 [tick(388, sec) for sec in (0, 5, 15, 20, 25, 30)]
                 for start, end in ((30, 60), (60, 90), (330, 360))]
    # All replays use the same immutable market ticks.
    targets = {m.now: signal(m, latest_check(m.now)) for schedule in schedules for m in schedule}
    monkeypatch.setattr("intraday_orders.signal", lambda m, check: targets[m.now])
    for _ in range(1000):
        first, second, broker = pair()
        stop = rng.randrange(32)
        for i, m in enumerate(rng.choice(schedules)):
            random_broker(rng, broker, events)
            actor, peer = (first, second) if rng.randrange(2) else (second, first)
            if rng.randrange(12) == 0:
                events["crash"] += int(actor.right is not None)
                actor.right = None
            c = STOP if i >= stop else CASH
            facts = dict(responding=rng.randrange(45) != 0, current=rng.randrange(23) != 0)
            proposal = actor.plan(m, c, **facts)
            if rng.randrange(5) == 0:
                other = peer.plan(m, c, **facts)
                if peer.apply(*other) and peer.store.head != proposal[0]:
                    events["race"] += 1
                    if proposal[1].journal != proposal[0]:
                        assert not actor.apply(*proposal)
                    continue
            assert actor.apply(*proposal)
            if proposal[1].action == "submit":
                events["unknown"] += int(actor.outcome.status == "unknown")
                events["replacement"] += int(proposal[0].intent.number == 2)
            assert broker.bought >= broker.sold and broker.position >= 0
            assert sum(order.intent.side == "sell" for order in broker.working) <= 1
            if actor.store.head.locked and not actor.store.head.entry:
                break
    for kind in ("crash", "race", "unknown", "partial_buy", "partial_sell", "late", "replacement"):
        assert events[kind] > 0


@pytest.mark.parametrize("partial", [True, False])
def test_late_terminal_is_not_a_timeout(partial):
    first, second, broker = pair()
    first.send(tick())
    broker.fill(4 if partial else 10)
    if partial:
        broker.end()
    late = tick(30, 45)
    missing = first.plan(late, reports=(), position=0, sellable=0)[1]
    assert missing.alarm == "attempt_timeout" and missing.journal.locked
    result = second.run(late)
    assert result.state == "held" and not result.alarm and not result.journal.locked


def test_slow_facts_do_not_postpone_a_granted_cancel():
    first, _, broker = pair()
    first.send(tick())
    assert first.run(tick()).action == "write_attempt"
    assert first.run(tick(30, 12)).action == "cancel"
    assert broker.cancels == ["1"]


def test_repeat_cancel_keeps_original_timeout():
    first, second, broker = pair()
    first.send(tick())
    first.send(tick(), action="cancel")
    assert second.run(tick(30, 9)).action == "wait"
    for when in (10, 20):
        second.send(tick(30, when), action="cancel")
    assert broker.cancels == ["1"] * 3
    assert first.run(tick(30, 30)).alarm == "attempt_timeout"


@pytest.mark.parametrize("backup", [False, True])
def test_confirmed_check_survives_missing_bars_for_holding_only(backup):
    first, second, broker = held()
    runner = second if backup else first
    market = replace(tick(60, 61), through=OPEN, bars={})
    confirmed = replace(CASH, confirmed_check=latest_check(market.now))
    result = runner.run(market, confirmed)
    assert result.state == "held" and not result.journal.closing
    assert runner.plan(market, replace(confirmed, permit=False))[1].journal.closing
    assert runner.plan(replace(tick(90, 60), through=OPEN), confirmed)[1].journal.closing
    first, _, broker = pair()
    assert first.run(replace(tick(60, 15), through=OPEN, bars={}), confirmed).action == "wait"
