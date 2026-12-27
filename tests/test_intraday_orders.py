"""Synthetic orders only. The simulated account survives every service restart."""

from collections import Counter
from copy import copy
from dataclasses import replace
from datetime import time, timedelta
from random import Random

import pytest

from test_intraday_engine import (
    HELD, LONG, OPEN, SHORT, Working as LegacyWorking, actions, day, market, orders, reference, step as legacy,
)
from intraday_engine import Quote
from intraday_orders import Broker, Contract, Controls, Fill, Journal, Working, step

CASH = Controls(200000, 100000, 100000, 500, 0, 2000, permit=True, lease=True, session=True, live_quotes=True)
BOOK = Journal(OPEN.date(), CASH.equity)
NEAR = Contract(100, OPEN.date() + timedelta(days=8))
FAR = Contract(200, OPEN.date().replace(month=6, day=20))
MNQ = replace(CASH, futures=True, table=(FAR, NEAR), qualified=NEAR, overnight=3000)
SYMBOL = "MNQ:100"
CALLS = ("send_ioc", "place_timed_exit", "activate_now")


def tick(minute=30, seconds=0):
    m = market(minute, seconds=seconds)
    return replace(m, quotes={**m.quotes, SYMBOL: Quote(m.now, 4975, 5000)})


class Sim:
    def __init__(self, c=CASH):
        self.c, self.j, self.right = c, BOOK, None
        self.entry = self.exit = None
        self.position = self.entered = self.exited = 0
        self.terminal = self.active = self.halted = self.rejected = False
        self.fills = ()
        self.checks = set()
        self.placements = Counter()

    def snapshot(self):
        working = ()
        final = None
        if self.entry and not self.terminal:
            working = (Working(self.entry, self.entry.quantity - self.entered, True),)
        if self.exit and self.position:
            working = (Working(self.exit, -self.position, self.active),)
        if self.j.entry == self.entry and self.terminal:
            final = (self.entry.check, self.entered)
        # Execution callbacks arrive in reverse order, including duplicates.
        reports = self.fills[::-1] + self.fills[:1] if self.j.entry == self.entry else ()
        symbol = self.entry.symbol if self.position else None
        return Broker(True, symbol, self.position, working, reports, final, rejected=self.rejected, halted=self.halted)

    def decide(self, m, restart=False, facts=None):
        right = None if restart else self.right
        before = self.j
        result = step(m, self.c, before, facts or self.snapshot(), just_written=right)
        self.j = result.journal
        self.right = self.j if result.action == "write_attempt" else None
        if result.action in CALLS:
            assert right == before and before.attempt == result.action
            assert self.c.lease and self.c.session and m.now.time() < time(15, 55)
        if result.action == "send_ioc":
            assert_can_enter(self, before, m)
        if result.stopped:
            assert not self.position and not self.j.entry and not self.snapshot().orders
        return result

    def accept(self, result):
        order = result.order
        if result.action == "send_ioc":
            assert order.check not in self.checks and order.limit and not order.at
            self.checks.add(order.check)
            self.entry, self.exit = order, None
            self.active = self.terminal = False
            self.entered = self.exited = 0
            self.fills = ()
        elif result.action == "place_timed_exit":
            assert self.terminal and self.entered == self.position != 0
            assert order.quantity == -self.position and order.symbol == self.entry.symbol
            assert order.check == self.entry.check and order.at.time() == time(15, 58) and not order.limit
            self.placements[order.check] += 1
            assert self.placements[order.check] == 1
            self.exit = order
        elif result.action == "activate_now":
            assert self.exit and result.activate_check == self.exit.check and order is None
            self.active = True

    def fill(self, amount=None):
        if self.halted:
            return
        if self.exit:
            assert self.active
            left = -self.position
        else:
            assert not self.terminal
            left = self.entry.quantity - self.entered
        qty = left if amount is None else (1 if left > 0 else -1) * amount
        assert 0 < abs(qty) <= abs(left)
        if self.exit:
            self.exited += qty
        else:
            self.entered += qty
            self.terminal = self.entered == self.entry.quantity
        self.position += qty
        assert abs(self.exited) <= abs(self.entered)
        self.fills += (Fill(str(len(self.fills)), self.entry.check, self.entry.symbol, bool(self.exit), qty),)

    def advance(self, now, amount=None):
        if self.position and self.exit and (self.active or now >= self.exit.at):
            self.active = True
            self.fill(amount)

    def die(self):
        # Branch at this exact broker state. No further service or journal action.
        alone = copy(self)
        alone.advance(OPEN + timedelta(minutes=390))
        assert alone.position == (self.position if self.halted else 0)

    def submit(self, m, expected):
        assert self.decide(m).action == "write_attempt"
        result = self.decide(m)
        assert result.action == expected
        self.accept(result)
        return result

    def cover(self, m, amount=None):
        self.submit(m, "send_ioc")
        self.fill(amount)
        self.terminal = True
        self.submit(m, "place_timed_exit")
        assert self.decide(m).state == "covered"


class DraftTwo:
    """Only the old long-side transitions needed for the counterexamples."""

    def __init__(self):
        self.position = self.sell = 0
        self.limit = None

    def entry_fill(self, qty):
        self.position += qty
        if not self.sell:
            self.sell = qty

    def activate(self, limit):
        self.limit = limit

    def manual_close(self):
        self.position = 0  # Cancel All has not completed.

    def close(self, bid):
        if self.limit is None or bid >= self.limit:
            self.position -= self.sell
        return self.position


def test_r2_1_early_limit_loses_independent_close():
    # Draft 2 replaces the timed market order. A falling bid never reaches the limit.
    old = DraftTwo()
    old.entry_fill(10)
    old.activate(999)
    assert old.close(900) == 10
    sim = Sim()
    sim.cover(tick())
    assert not step(tick(375), CASH, sim.j, sim.snapshot()).alarm
    sim.c = replace(CASH, equity=99500)
    original = sim.exit
    sim.submit(tick(379), "activate_now")
    assert sim.j.locked and sim.exit == original
    sim.die()
    sim.fill(3)
    assert sim.decide(tick(380)).state == "exiting"
    sim.die()


def test_r2_2_partial_protection_misses_late_fill():
    # Draft 2 protects the first report and leaves six after the timed sell.
    partial, late = 4, 6
    old = DraftTwo()
    old.entry_fill(partial)
    old.entry_fill(late)
    assert old.close(999) == 6
    sim = Sim()
    sim.submit(tick(), "send_ioc")
    sim.fill(partial)
    assert sim.decide(tick()).state == "entry_sent"
    sim.c = replace(CASH, permit=False)
    sim.fill(late)
    for seconds in (29, 30):
        watch = step(tick(30, seconds), sim.c, sim.j, sim.snapshot(), responding=False)
        assert watch.state == "uncovered" and bool(watch.alarm) == (seconds == 30)
    sim.submit(tick(30, 31), "place_timed_exit")
    assert sim.exit.quantity == -10
    sim.submit(tick(30, 32), "activate_now")
    sim.fill()
    assert sim.decide(tick(30, 33)).stopped


def test_r2_3_manual_sell_races_pending_cancel():
    # A pending cancellation in draft 2 still executes after the manual sale.
    old = DraftTwo()
    old.entry_fill(1)
    old.manual_close()
    assert old.close(4975) == -1
    sim = Sim(MNQ)
    sim.cover(tick(), 1)
    sim.c = replace(MNQ, permit=False)
    assert sim.decide(tick(384)).action == "write_attempt"
    request = sim.decide(tick(384, 59))
    assert request.action == "activate_now" and not request.stopped
    sim.advance(tick(388).now)
    sim.accept(request)  # Delayed request refers to the already completed order.
    assert sim.decide(tick(389)).stopped and sim.position == 0


def test_r2_4_legacy_sells_and_buy_to_cover():
    for reserved in (10, 6):
        sell = LegacyWorking("timed", LONG, "sell", reserved, True)
        old = legacy(tick(), replace(HELD, orders=(sell,), open_allowed=False))
        assert "exit" in actions(old)
        assert [i.limit.shares for i in orders(old)] == ([] if reserved == 10 else [4])
        sim = Sim()
        sim.cover(tick())
        facts = sim.snapshot()
        sim.c = replace(CASH, permit=False)
        working = facts.orders[0]._replace(remaining=-reserved)
        new = sim.decide(tick(), facts=replace(facts, orders=(working,)))
        if reserved == 10:
            assert new.action == "write_attempt" and sim.decide(tick()).action == "activate_now"
        else:
            assert new.state == "review" and new.alarm
    buy = LegacyWorking("timed", SYMBOL, "buy", 3, True)
    assert "cancel" in actions(legacy(tick(), replace(HELD, fund=SYMBOL, shares=-3, orders=(buy,), open_allowed=False)))
    sim = Sim(MNQ)
    sim.cover(tick(60))
    assert sim.exit.quantity == 3
    sim.c = replace(MNQ, permit=False, qualified=FAR)
    sim.submit(tick(60), "activate_now")
    sim.fill()
    assert sim.decide(tick(60)).stopped


@pytest.mark.parametrize("direction", [1, -1])
def test_immediate_replay_matches_study(direction):
    bars = day(direction)
    sim = Sim()
    trades = []
    for minute in range(391):
        m = market(minute, bars, 5)
        sim.advance(m.now)
        if sim.exit and sim.exit.at == m.now - timedelta(seconds=5):
            trades.append((m.now.time(), sim.exit.symbol, "exit", m.quote(sim.exit.symbol).bid_cents))
        for _ in range(10):
            result = sim.decide(m)
            sim.accept(result)
            if result.action == "send_ioc":
                sim.fill()
                symbol = sim.entry.symbol
                action = "enter_long" if symbol == LONG else "enter_short"
                trades.append((m.now.time(), symbol, action, sim.entry.limit))
                sim.c = replace(sim.c, settled=sim.c.settled - sim.entered * sim.entry.limit)
            elif result.action == "activate_now":
                sim.fill()
                trades.append((m.now.time(), sim.exit.symbol, "exit", m.quote(sim.exit.symbol).bid_cents))
            elif result.action == "wait" and result.reason != "confirmed_flat":
                break
        else:
            pytest.fail(f"loop did not settle {minute} {result}")
    assert not sim.position and trades == reference(bars)[1]


def test_cash_is_not_replenished_by_sales_and_reversal_needs_fresh_quotes():
    sim = Sim(replace(CASH, settled=2999))
    sim.cover(tick())
    assert sim.position == 2
    sim.c = replace(CASH, settled=999)
    sim.submit(tick(60), "activate_now")
    sim.fill(1)
    assert sim.decide(tick(60)).state == "exiting"
    sim.fill()
    assert sim.decide(tick(60)).reason == "confirmed_flat"
    for seconds in (-61, 1):
        m = tick(60)
        quote = m.quotes[SHORT]._replace(at=m.now + timedelta(seconds=seconds))
        assert sim.decide(replace(m, quotes={SHORT: quote})).reason == "no_entry_quote"
        assert sim.decide(replace(m, through=quote.at)).action == "wait"
    sim.c = replace(CASH, settled=499)
    assert sim.decide(tick(60)).reason == "zero_size"
    assert sim.decide(tick(60)).reason == "zero_size" and len(sim.j.skipped) == 1
    sim.c = replace(CASH, settled=999)
    assert sim.submit(tick(60), "send_ioc").order.quantity == 1
    sim.terminal = True  # IOC rejected, no retry
    assert sim.decide(tick(60)).state == "flat"
    assert sim.decide(tick(60)).reason == "used_check"


def test_sizing_contract_and_loss_locks():
    def size(c, m=tick(60)):
        result = step(m, c, BOOK, Broker(True))
        return result.journal.entry.quantity if result.action == "write_attempt" else 0

    assert size(CASH) == 20 and size(replace(CASH, sleeve_pct=10)) == 40
    assert size(replace(CASH, sleeve_pct=11)) == size(replace(CASH, live_quotes=False)) == 0
    assert size(MNQ) == -3 and size(MNQ, tick()) == 3
    assert size(replace(MNQ, settled=4999)) == 0
    assert size(replace(MNQ, settled=4999, collateral=5001)) == -2
    assert size(replace(MNQ, overnight=0)) == 0
    assert size(replace(MNQ, qualified=FAR)) == 0
    too_close = NEAR._replace(last_trade=NEAR.last_trade - timedelta(days=1))
    assert size(replace(MNQ, table=(too_close, FAR))) == 0
    for invalid in (NEAR._replace(exchange="OTHER"), NEAR._replace(tick_cents=50), NEAR._replace(multiplier=1),
                    NEAR._replace(currency="EUR"), NEAR._replace(root="X")):
        assert size(replace(MNQ, table=(invalid,), qualified=invalid)) == 0
    for limit in (replace(CASH, equity=99500), replace(CASH, sleeve_loss=2000)):
        sim = Sim()
        sim.cover(tick())
        sim.c = limit
        sim.submit(tick(), "activate_now")
        sim.fill()
        sim.c = CASH
        assert sim.decide(tick()).stopped
        assert sim.decide(tick(60)).stopped
        assert sim.j.ended == (limit.sleeve_loss >= limit.budget)
        tomorrow = tick().now + timedelta(days=1)
        rolled = Journal(tomorrow.date(), CASH.equity, ended=sim.j.ended)
        assert step(replace(tick(), now=tomorrow), CASH, rolled, Broker(True)).stopped == rolled.ended


def test_final_authority_check_and_cutoffs():
    for c in (replace(CASH, permit=False), replace(CASH, lease=False), replace(CASH, session=False),
              replace(CASH, equity=99500), replace(CASH, sleeve_loss=2000), replace(CASH, settled=0)):
        sim = Sim()
        assert sim.decide(tick()).action == "write_attempt"
        sim.c = c
        assert sim.decide(tick()).action == "wait" and not sim.j.entry
    assert Sim().decide(replace(tick(), close=time(13))).stopped
    sim = Sim()
    assert sim.decide(tick(360)).action == "write_attempt"
    assert sim.decide(tick(360, 1)).action == "wait"
    assert Sim().decide(tick(360, 1)).action == "wait"
    sim = Sim()
    sim.cover(tick())
    sim.c = replace(CASH, permit=False)
    assert sim.decide(tick(384, 59)).action == "write_attempt"
    assert sim.decide(tick(385)).action == "alarm"
    assert not sim.active
    sim.die()
    uncovered = Sim()
    uncovered.submit(tick(), "send_ioc")
    uncovered.fill()
    assert uncovered.decide(tick(384)).action == "write_attempt"
    assert uncovered.decide(tick(385)).alarm == "pre_close"
    assert not uncovered.exit


def test_restart_and_contradictions_never_replace_protection():
    sim = Sim()
    sim.cover(tick())
    facts = sim.snapshot()
    working = facts.orders[0]
    bad = facts.reports[0]._replace(quantity=9)
    for snapshot in (
        replace(facts, orders=()), replace(facts, orders=(working, working)),
        replace(facts, conflict=True), replace(facts, position=0),
        replace(facts, orders=(working._replace(active=True),)),
        replace(facts, final=(sim.entry.check, 9)), replace(facts, reports=(bad,)),
        replace(facts, orders=(working._replace(order=sim.exit._replace(limit=1)),)),
        replace(facts, orders=(working._replace(order=sim.exit._replace(check=OPEN)),)),
    ):
        result = step(tick(), CASH, sim.j, snapshot)
        assert result.action == "needs_review" and result.alarm and result.order is None
        assert step(tick(), CASH, result.journal, facts).state == "review"
    assert step(tick(), CASH, None, facts).state == "review"
    assert step(tick(), CASH, BOOK, facts).state == "review"
    assert step(tick(), CASH, replace(BOOK, attempt="send_ioc"), Broker(True)).state == "review"
    assert step(tick(), CASH, sim.j, replace(facts, reports=())).state == "covered"


def test_independent_watch_rejection_halt_and_missing_quotes():
    sim = Sim()
    sim.cover(tick())
    assert sim.decide(replace(tick(), quotes={})).alarm == "unresolved_exposure"
    assert step(tick(375), CASH, sim.j, sim.snapshot(), responding=False).alarm == "pre_close"
    assert step(tick(388), CASH, sim.j, sim.snapshot()).alarm == "activation_overdue"
    sim.halted = True
    sim.advance(tick(388).now)
    assert sim.decide(tick(388)).alarm == "unresolved_exposure"
    assert sim.decide(tick(395)).alarm == "close_incident"
    assert not sim.decide(tick(395)).stopped
    sim = Sim()
    sim.cover(tick())
    sim.c = replace(CASH, permit=False)
    sim.decide(tick())
    assert sim.decide(tick()).action == "activate_now"
    sim.rejected = True
    assert sim.decide(tick()).alarm == "exit_rejected"
    sim.die()


@pytest.mark.parametrize("fault", ["stop", "restart"])
@pytest.mark.parametrize("point", range(10))
def test_fault_at_each_step(fault, point):
    sim = Sim()
    for index in range(13):
        m = tick(30 if index < 6 else 60, index)
        if index == point and fault == "stop":
            sim.c = replace(CASH, permit=False)
        result = sim.decide(m, restart=index == point and fault == "restart")
        sim.accept(result)
        fill_after_call(sim, result)
        if sim.position and sim.exit:
            sim.die()
        if result.stopped:
            return
    if fault == "stop":
        pytest.fail("Stop did not drain")
    if sim.j.entry and not sim.exit:
        assert step(tick(61), sim.c, sim.j, sim.snapshot(), responding=False).alarm


def assert_can_enter(sim, before, m):
    assert sim.c.permit and not before.locked and not before.review
    assert m.now.time() <= time(15, 30)
    assert not sim.position and not sim.snapshot().orders
    assert not sim.entry or (sim.terminal and sim.entered == -sim.exited)


def fill_after_call(sim, result):
    if result.action == "send_ioc":
        sim.fill(4)
    elif sim.entry and not sim.terminal:
        sim.fill()  # Late six after Stop or restart
    elif sim.active and sim.position:
        sim.fill(4 if abs(sim.position) == 10 else None)


def random_fill(sim, rng, events):
    if not sim.entry or sim.halted:
        return
    if not sim.terminal:
        if rng.randrange(5) == 0:
            sim.terminal = True
        elif rng.randrange(4):
            left = abs(sim.entry.quantity - sim.entered)
            sim.fill(rng.randint(1, left))
            events["partial"] += int(not sim.terminal)
            events["late"] += int(not sim.c.permit)
    elif sim.active and sim.position:
        sim.fill(rng.randint(1, abs(sim.position)))


def random_call(sim, rng, events, m):
    restart = rng.randrange(14) == 0
    events["restart"] += int(restart and sim.right is not None)
    facts = sim.snapshot()
    fault = rng.randrange(30)
    if fault == 0:
        facts = replace(facts, current=False)
    elif fault == 1:
        m = replace(m, quotes={})
    elif fault == 2:
        facts = replace(facts, conflict=True)
    result = sim.decide(m, restart, facts)
    if result.state == "review":
        assert result.alarm and result.action not in CALLS
    if result.action not in CALLS:
        return
    if result.action == "activate_now" and rng.randrange(5) == 0:
        sim.rejected = True
        events["reject"] += 1
    elif rng.randrange(15) == 0:
        events["lost_request"] += 1
    else:
        sim.accept(result)
        if rng.randrange(5) == 0:
            events["lost_answer"] += 1
            disconnected = replace(sim.snapshot(), current=False)
            assert sim.decide(m, restart=True, facts=disconnected).action == "alarm"


def check_death_and_watch(sim, m, events):
    if sim.position and sim.exit:
        events["covered"] += 1
        sim.die()
    elif sim.j.entry and (not sim.exit or sim.j.entry != sim.entry):
        # The independent reader survives a dead writer, including a lost IOC.
        deadline = sim.j.since + timedelta(seconds=30)
        when = max(deadline, m.now)
        watch = step(replace(m, now=when), sim.c, sim.j, sim.snapshot(), responding=False)
        if not sim.terminal or sim.position or sim.j.entry != sim.entry:
            assert watch.alarm
            events["uncovered"] += 1


@pytest.mark.parametrize("seed", [158, 2158])
def test_random_interleavings(seed):
    rng = Random(seed)
    events = Counter()
    times = [[tick(minute, sec) for minute in (start, start + 30) for sec in range(0, 60, 5)]
             for start in (30, 60, 330)]
    for _ in range(1000):
        sim = Sim(rng.choice((CASH, MNQ)))
        stop = rng.randrange(40)
        for index, m in enumerate(rng.choice(times)):
            if index == stop:
                sim.c = replace(sim.c, permit=False)
            random_fill(sim, rng, events)
            check_death_and_watch(sim, m, events)
            random_call(sim, rng, events, m)
            if sim.exit and sim.position:
                sim.die()
            if sim.j.locked and not sim.j.entry:
                break
        sim.halted = rng.randrange(10) == 0
        if sim.position and sim.exit:
            sim.die()
        sim.advance(tick(388).now)
        if sim.exit and not sim.halted:
            assert sim.position == 0
        assert sim.decide(tick(395), restart=True).action not in CALLS
    for event in ("partial", "late", "reject", "restart", "covered", "uncovered", "lost_request", "lost_answer"):
        assert events[event] > 0


def test_activation_in_transit_during_timed_partial_fill():
    sim = Sim(MNQ)
    sim.cover(tick(60))
    sim.c = replace(MNQ, permit=False)
    assert sim.decide(tick(384)).action == "write_attempt"
    late = sim.decide(tick(384, 59))
    original = sim.exit
    sim.advance(tick(388).now, 1)
    assert sim.position == -2
    sim.accept(late)
    assert sim.exit == original and sim.exit.quantity == 3
    assert sim.decide(tick(388), restart=True).state == "exiting"
    sim.die()
    sim.advance(tick(389).now)
    assert sim.decide(tick(389)).stopped


def test_uncertain_sends_never_replay_on_empty_snapshot():
    sim = Sim()
    assert sim.decide(tick()).action == "write_attempt"
    sent = sim.decide(tick())
    assert sent.action == "send_ioc"
    assert sim.decide(tick(30, 30), restart=True).alarm == "uncovered_timeout"
    sim.accept(sent)
    sim.fill(2)
    sim.terminal = True
    assert sim.decide(tick(30, 31)).action == "write_attempt"
    lost = sim.decide(tick(30, 32))
    assert lost.action == "place_timed_exit" and lost.alarm
    assert sim.decide(tick(60), restart=True).action == "alarm"
    sim.accept(lost)
    sim.submit(tick(60), "activate_now")
    sim.die()
