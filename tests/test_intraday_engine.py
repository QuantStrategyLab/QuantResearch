"""Synthetic replay and broker event interleavings for the pure decision loop."""

from collections import Counter
from dataclasses import replace
from datetime import datetime, time, timedelta
from random import Random
from types import SimpleNamespace

import pytest

from scripts import run_intraday_study as study
from intraday_engine import Account, Evidence, Intent, Limit, Market, Quote, Working, step

OPEN = datetime(2025, 3, 12, 9, 30, tzinfo=study.NEW_YORK)
LONG, SHORT = "TQQQ", "SQQQ"
FLAT = Account(None, 0, (), True, Evidence(False, False), True, 100000, 10000, 0, 500)
HELD = replace(FLAT, fund=LONG, shares=10)


def bar(price):
    return dict(o=price, h=price, l=price, c=price, v=1)


def day(direction=1):
    bars = dict.fromkeys(range(390), bar(100))
    for i, move in enumerate([4, -4, 4, 0, 0, -4, -4, 4, 4, 0, -4, -4]):
        bars[29 + i * 30] = bar(100 + move * direction)
    return bars


HISTORY = (study.session(dict.fromkeys(range(390), bar(100))),) * 14
BARS = day()


def market(elapsed=30, bars=BARS, seconds=0):
    now = OPEN + timedelta(minutes=elapsed, seconds=seconds)
    quotes = {LONG: Quote(now, 999, 1000), SHORT: Quote(now, 498, 500)}
    prefix = {m: b for m, b in bars.items() if m < elapsed}
    return Market(now, time(16), prefix, now, 100, HISTORY, quotes)


def orders(decision):
    return [i for i in decision.intents if i.limit]


def actions(decision):
    return [i.action for i in decision.intents]


def replay(bars, *, missing_final=False):
    account = FLAT
    trades = []
    for minute in range(391):
        tick = market(minute, bars, 5)
        if missing_final and minute >= 388:
            tick = replace(tick, quotes={})
        for _ in range(3):  # sell, confirm flat, buy, then hold
            decision = step(tick, account)
            if not orders(decision):
                break
            (intent,) = orders(decision)
            trades.append((tick.now.time(), intent.fund, intent.action, intent.limit.cents))
            if intent.action == "exit":
                assert intent.limit.shares == account.shares
                evidence = replace(account.evidence, last_exit=(account.fund, decision.check))
                account = replace(account, fund=None, shares=0, evidence=evidence)
            else:
                assert account.shares == 0
                evidence = replace(account.evidence, entry_check=decision.check)
                cost = intent.limit.shares * intent.limit.cents
                account = replace(
                    account,
                    fund=intent.fund,
                    shares=intent.limit.shares,
                    settled_cents=account.settled_cents - cost,
                    evidence=evidence,
                )
        else:
            pytest.fail("repeated order after immediate fill")
    return trades, account, decision


def reference(bars, *, missing_final=False):
    today = OPEN.date()
    sessions = {today - timedelta(days=i): item for i, item in enumerate(HISTORY, 1)}
    sessions[today] = study.session(bars)
    _, category, targets, _ = list(study.evaluate(sessions, {d: s.full for d, s in sessions.items()}))[-1]
    trades = []
    counts = Counter()

    def quote(symbol, instant):
        if missing_final and instant.time() >= time(15, 58):
            return None
        bid, ask = (9.99, 10) if symbol == LONG else (4.98, 5)
        return SimpleNamespace(at=instant.time(), bid=bid, ask=ask)

    reader = SimpleNamespace(last_quote=quote, last_usable_bid=lambda *_: None)
    fills = study.fills(reader, study.PAIRS["NASDAQ"][1], today, targets, 5, counts)
    for fill in fills:
        position = fill.position
        action = "enter_long" if position.direction == 1 else "enter_short"
        trades.append((position.instant.time(), position.symbol, action, round(100 * position.quote.ask)))
        if fill.exit_quote:
            trades.append((fill.exit_quote.at, position.symbol, "exit", round(100 * fill.bid)))
    return category, trades, counts


def test_minute_replay_and_count_retrospective_drops():
    counts = Counter()
    for direction in (1, -1):
        full = day(direction)
        # Include the exact 360-bar boundary, one below it and a missing final minute.
        gaps = list(range(360, 389))
        for omitted in ([], gaps, [*gaps, 1], [*gaps, 1, 2], [389], range(5)):
            bars = {m: b for m, b in full.items() if m not in omitted}
            category, expected, _ = reference(bars)
            actual, account, _ = replay(bars)
            assert account.shares == 0
            if category == "incomplete_qqq":
                assert actual and not expected
                counts["retrospective_drop"] += 1
            else:
                assert actual == expected
                counts[category] += 1
                if category == "used":
                    assert actual[-1][0] == time(15, 58, 5)
                    assert actual[1][0] == actual[2][0]  # reversal
    assert counts == dict(used=6, missing_open=2, retrospective_drop=4)


def test_no_simulated_penalty_fill_after_close():
    _, expected, counts = reference(BARS, missing_final=True)
    actual, account, decision = replay(BARS, missing_final=True)
    assert actual == expected and counts["penalized_exits"] == 1
    assert account.shares > 0 and decision.reason == "close_unconfirmed"
    assert "needs_review" in actions(decision) and "exit" in actions(decision)
    assert not orders(decision)


def test_prefix_and_data_freshness():
    tick = market()
    expected = step(tick, FLAT)
    assert orders(expected) == [Intent("enter_long", LONG, Limit(10, 1000))]
    assert step(replace(tick, bars={**BARS, 30: {}, 389: {}}), FLAT) == expected
    assert not orders(step(market(29, seconds=59), FLAT))
    assert not orders(step(replace(tick, history=HISTORY[:-1]), FLAT))
    noisy = study.session({**BARS, 29: bar(105)})
    assert not orders(step(replace(tick, history=(noisy,) * 14), FLAT))
    assert step(replace(tick, history=(noisy, *HISTORY)), FLAT) == expected
    assert not orders(step(replace(tick, previous=104), FLAT))
    for seconds in (-61, 1):
        at = tick.now + timedelta(seconds=seconds)
        stale = replace(tick, quotes={LONG: Quote(at, 999, 1000)})
        assert not orders(step(stale, FLAT))
        assert not orders(step(replace(tick, through=at), FLAT))
        stopped = step(stale, replace(HELD, open_allowed=False))
        assert not orders(stopped) and "exit" in actions(stopped)
    assert orders(step(market(31), FLAT))
    assert step(market(31, seconds=1), FLAT).reason == "late_check"
    assert orders(step(market(61, seconds=1), HELD)) == [Intent("exit", LONG, Limit(10, 999))]


def test_settled_cash_and_reversal_require_flat_proof():
    assert orders(step(market(), replace(FLAT, settled_cents=2999)))[0].limit == Limit(2, 1000)
    assert not orders(step(market(), replace(FLAT, cap_cents=999)))
    tick = market(60)
    assert orders(step(tick, HELD)) == [Intent("exit", LONG, Limit(10, 999))]
    for account in (
        replace(FLAT, current=False),
        replace(FLAT, evidence=None),
        replace(FLAT, evidence=Evidence(True, False)),
        replace(FLAT, orders=(Working("pending", LONG, "sell", 1),)),
        replace(FLAT, evidence=Evidence(False, False, exit_pending=True)),
    ):
        assert not orders(step(tick, account))
    assert orders(step(tick, FLAT)) == [Intent("enter_short", SHORT, Limit(20, 500))]
    assert not orders(step(tick, replace(FLAT, settled_cents=0)))
    assert not orders(step(tick, replace(FLAT, evidence=Evidence(False, False, entry_check=tick.now))))


def test_pending_exit_survives_return_to_same_signal():
    missing = step(replace(market(60), quotes={}), HELD)
    assert "exit" in actions(missing) and not orders(missing)
    pending = replace(HELD, evidence=Evidence(False, False, exit_pending=True))
    sold = step(market(90), pending)
    assert orders(sold) == [Intent("exit", LONG, Limit(10, 999))]
    flat = replace(FLAT, evidence=Evidence(False, False, last_exit=(LONG, sold.check)))
    assert not orders(step(market(90), flat))


def test_stop_cancels_then_drains_late_fills_and_respects_pending_sells():
    tick = market()
    buy = Working("entry", LONG, "buy", 6)
    partial = replace(HELD, shares=4, orders=(buy,), open_allowed=False)
    stop = step(tick, partial)
    assert Intent("cancel", LONG, cancel_key="entry") in stop.intents
    assert "start_closing" in actions(stop) and not orders(stop)
    late = replace(HELD, evidence=Evidence(True, True))
    assert not orders(step(tick, late))
    sells = (Working("protect", LONG, "sell", 5), Working("canceling", LONG, "sell", 3))
    reconciled = replace(HELD, evidence=Evidence(False, True), orders=sells)
    assert orders(step(tick, reconciled)) == [Intent("exit", LONG, Limit(2, 999))]
    assert not orders(step(tick, replace(reconciled, shares=8)))
    for shares in (7, -1):
        conflict = step(tick, replace(reconciled, shares=shares))
        assert "needs_review" in actions(conflict) and not orders(conflict)


def test_deadlines_proof_and_locks():
    for account in (
        replace(FLAT, open_allowed=False),
        replace(FLAT, loss_cents=500),
        replace(FLAT, evidence=Evidence(False, True)),
    ):
        assert not orders(step(market(), account))
        held = replace(account, fund=LONG, shares=1)
        assert orders(step(market(), held)) == [Intent("exit", LONG, Limit(1, 999))]
    assert "start_closing" in actions(step(market(), replace(FLAT, loss_cents=500)))
    early = replace(market(), close=time(13))
    assert step(early, FLAT).reason == "early_close" and not orders(step(early, FLAT))
    assert step(replace(market(200), close=time(13)), HELD).reason == "exit_proof_missing"
    held = replace(HELD, fund=SHORT)
    assert step(market(379, seconds=59), held).reason == "hold"
    for account in (
        held,
        replace(FLAT, current=False),
        replace(FLAT, evidence=Evidence(True, False)),
        replace(held, orders=(Working("partial", SHORT, "sell", 9, covers_close=True),)),
    ):
        result = step(market(380), account)
        assert result.reason == "exit_proof_missing" and "needs_review" in actions(result)
    covered = replace(held, orders=(Working("full", SHORT, "sell", 10, covers_close=True),))
    protective = replace(held, orders=(Working("stop", SHORT, "sell", 10, covers_close=False),))
    assert step(market(380), protective).reason == "exit_proof_missing"
    assert not orders(step(market(388), protective))
    for account in (FLAT, covered):
        assert "needs_review" not in actions(step(market(380), account))
    assert "start_closing" not in actions(step(market(387, seconds=59), held))
    assert "start_closing" in actions(step(market(388), held))
    assert orders(step(market(388), held)) == [Intent("exit", SHORT, Limit(10, 498))]
    assert not orders(step(market(388), covered))
    assert step(market(390), covered).reason == "close_unconfirmed"


def broker_event(rng, tick, account, attempt, closing, events):
    if attempt and rng.random() < 0.6:
        if rng.random() < 0.2:
            events["rejected"] += 1
        else:
            account = replace(account, orders=(attempt,))
        attempt = None
        account = replace(account, evidence=replace(account.evidence, unresolved=False))
    if account.orders and rng.random() < 0.65:
        (order,) = account.orders
        filled = rng.randint(1, order.remaining)
        if filled < order.remaining:
            events["partial"] += 1
        if order.side == "buy" and closing:
            events["late"] += 1
        shares = account.shares + (filled if order.side == "buy" else -filled)
        assert shares >= 0
        remaining = order.remaining - filled
        evidence = account.evidence
        if not shares:
            evidence = replace(evidence, exit_pending=False, last_exit=(order.fund, step(tick, account).check))
        account = replace(
            account,
            shares=shares,
            fund=order.fund if shares else None,
            orders=(order._replace(remaining=remaining),) if remaining else (),
            evidence=evidence,
        )

    return account, attempt


def inject_fault(rng, tick, account, events):
    fault = rng.randrange(8)
    snapshot = account
    if fault == 0:  # restarted with broker facts alone
        snapshot = replace(account, evidence=None)
        events["restart"] += 1
    elif fault == 1:
        snapshot = replace(account, current=False)
    elif fault == 2:
        tick = replace(tick, quotes={})
    elif fault == 3:
        tick = replace(tick, through=OPEN)
    return tick, snapshot, fault


def check_decision(tick, snapshot, account, attempt, closing, fault):
    result = step(tick, snapshot)
    assert step(tick, snapshot) == result
    assert len(orders(result)) <= 1
    if attempt or fault in (0, 1, 2):
        assert not orders(result)
    if closing and account.shares:
        assert "exit" in actions(result)
    if closing:
        assert not any(a.startswith("enter") for a in actions(result))
    return result


def record_attempt(result, account, attempt, closing, fault):
    for intent in orders(result):
        assert attempt is None and intent.limit.shares > 0
        if intent.action == "exit":
            working = sum(o.remaining for o in account.orders if o.side == "sell")
            assert intent.fund == account.fund and intent.limit.shares <= account.shares - working
            side = "sell"
        else:
            assert not closing and not account.evidence.locked and fault != 3
            assert not account.shares and not account.orders
            assert account.evidence.entry_check != result.check
            account = replace(account, evidence=replace(account.evidence, entry_check=result.check))
            side = "buy"
        attempt = Working("working", intent.fund, side, intent.limit.shares)
        account = replace(account, evidence=replace(account.evidence, unresolved=True))
    return account, attempt


def test_random_broker_interleavings():
    rng = Random(150)
    events = Counter()
    for _ in range(100):
        account = FLAT
        attempt = None
        stop = rng.choice([30, 60, 90, 388])
        for minute in (30, 60, 90, 380, 388, 390):
            for second in range(0, 60, 5):
                tick = market(minute, seconds=second)
                if minute == stop and second == 15:
                    account = replace(account, open_allowed=False)
                closing = not account.open_allowed or minute >= 388
                account, attempt = broker_event(rng, tick, account, attempt, closing, events)
                tick, snapshot, fault = inject_fault(rng, tick, account, events)
                result = check_decision(tick, snapshot, account, attempt, closing, fault)
                if "start_closing" in actions(result):
                    account = replace(account, evidence=replace(account.evidence, locked=True))
                if "exit" in actions(result):
                    account = replace(account, evidence=replace(account.evidence, exit_pending=True))
                if "cancel" in actions(result) and rng.random() < 0.3:
                    assert account.orders[0].side == "buy"
                    account = replace(account, orders=())
                    events["cancelled"] += 1
                account, attempt = record_attempt(result, account, attempt, closing, fault)
                if attempt:
                    assert not orders(step(tick, account))
    assert set(events) == {"partial", "late", "rejected", "restart", "cancelled"}
