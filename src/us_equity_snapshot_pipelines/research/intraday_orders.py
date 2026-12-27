"""One writer, one dedicated account. All times are New York local, amounts in cents.

Persist each returned journal before proceeding. Only a successful unique
write_attempt grants a single, non-recoverable dispatch right. Call step
again immediately with fresh facts and just_written set to that journal.
Never reconstruct this right on restart. Unknown outcomes stay reserved.
An independent reader calls step without that right and consumes only alarm.
"""

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import NamedTuple

if __package__:
    from .intraday_engine import WINDOW, Market, closing_reason, latest_check, signal
else:
    from intraday_engine import WINDOW, Market, closing_reason, latest_check, signal


class Contract(NamedTuple):
    con_id: int
    last_trade: date
    root: str = "MNQ"
    exchange: str = "CME"
    multiplier: int = 2
    tick_cents: int = 25
    currency: str = "USD"


@dataclass(frozen=True)
class Controls:
    portfolio: int
    settled: int  # Net of other reservations, before this IOC. Never credit unsettled proceeds.
    equity: int
    daily_limit: int
    sleeve_loss: int
    budget: int
    permit: bool
    lease: bool
    session: bool
    live_quotes: bool
    sleeve_pct: int = 5
    futures: bool = False
    table: tuple[Contract, ...] = ()
    qualified: Contract | None = None
    collateral: int = 0  # Proven, in addition to cash
    overnight: int = 0  # Per contract


class Order(NamedTuple):
    check: datetime  # Stable identity is (check, entry or exit).
    symbol: str
    quantity: int  # Signed original quantity
    limit: int | None = None  # IOC entry only
    at: datetime | None = None  # Timed market exit only


class Working(NamedTuple):
    order: Order  # Original terms, including the original schedule
    remaining: int
    active: bool = False


class Fill(NamedTuple):
    execution: str
    check: datetime
    symbol: str
    exit: bool
    quantity: int


@dataclass(frozen=True)
class Broker:
    """Complete account and accepted orders, plus reports for the reserved pair.
    Map broker identities to (check, leg) and flag unknown orders, changed
    terms and pending cancels as conflicts. Final requires verified IOC termination.
    """
    current: bool
    symbol: str | None = None
    position: int = 0
    orders: tuple[Working, ...] = ()
    reports: tuple[Fill, ...] = ()
    final: tuple[datetime, int] | None = None
    conflict: bool = False
    rejected: bool = False  # Exit placement or activation
    halted: bool = False


@dataclass(frozen=True)
class Journal:
    day: date
    baseline: int
    locked: bool = False
    ended: bool = False  # Carry across days until Owner reset
    review: bool = False
    skipped: frozenset[datetime] = frozenset()  # Distinct checks skipped for size
    last_check: datetime | None = None
    last_exit: tuple[datetime | None, str] | None = None
    entry: Order | None = None
    since: datetime | None = None
    attempt: str = ""
    fills: frozenset[Fill] = frozenset()
    final: int | None = None
    covered: bool = False
    active: bool = False
    closing: bool = False


class Step(NamedTuple):
    state: str
    action: str
    reason: str
    journal: Journal | None
    order: Order | None = None
    activate_check: datetime | None = None  # Only the identity of the existing exit
    alarm: str | None = None

    @property
    def stopped(self):
        return self.state == "flat" and self.journal.locked


def _contract(c, today):
    eligible = [x for x in c.table if x.last_trade.month in (3, 6, 9, 12)
                and x.last_trade >= today + timedelta(days=8)]
    nearest = min(eligible, key=lambda x: x.last_trade, default=None)
    if nearest and nearest.con_id > 0 and c.qualified == nearest == Contract(nearest.con_id, nearest.last_trade):
        return f"MNQ:{nearest.con_id}"
    return None


def _size(c, book, short):
    if not 0 < c.sleeve_pct <= 10:
        return 0
    sleeve = c.portfolio * c.sleeve_pct // 100
    if not c.futures:  # Both leveraged funds are bought long.
        return max(0, min(sleeve, c.settled) // book.ask_cents)
    if c.overnight <= 0 or book.bid_cents % 25 or book.ask_cents % 25:
        return 0
    notional = 2 * book.ask_cents
    # Simultaneous 20% stress and overnight margin. Larger losses are possible.
    feasible = (c.settled + c.collateral) // (c.overnight + (notional + 4) // 5)
    return (-1 if short else 1) * max(0, min(3 * sleeve // notional, feasible))


def _entry(m, c, j, check, target):
    if not target or j.locked or not check or m.now - check > WINDOW:
        return None, "no_entry"
    if (j.last_check and j.last_check >= check) or j.last_exit == (check, target):
        return None, "used_check"
    symbol = _contract(c, m.now.date()) if c.futures else target
    if not symbol:
        return None, "contract_mismatch"
    book = m.quote(symbol)
    if not book or not c.live_quotes:
        return None, "no_entry_quote"
    qty = _size(c, book, target == "SQQQ")
    if not qty:
        return None, "zero_size"
    return Order(check, symbol, qty, book.ask_cents if qty > 0 else book.bid_cents), "signal"


def _totals(j, b):
    entry = j.entry
    fills = j.fills.union(b.reports)
    if len({f.execution for f in fills}) != len(fills):
        return None
    entered = exited = 0
    for f in fills:
        if not f.execution or (f.check, f.symbol) != (entry.check, entry.symbol):
            return None
        if type(f.quantity) is not int or f.quantity * entry.quantity * (-1 if f.exit else 1) <= 0:
            return None
        if f.exit:
            exited += f.quantity
        else:
            entered += f.quantity
    if abs(exited) > abs(entered) or abs(entered) > abs(entry.quantity) or entered + exited != b.position:
        return None
    if b.final is not None:
        if b.final != (entry.check, entered) or j.final not in (None, entered):
            return None
        j = replace(j, final=entered)
    return replace(j, fills=fills), entered, exited


def _review(j, reason="contradiction"):
    return Step("review", "needs_review", reason, replace(j, review=True) if j else None, alarm=reason)


def _direction(order):
    return "SQQQ" if order.quantity < 0 or order.symbol == "SQQQ" else "TQQQ"


def _finish(j, check, filled):
    last = (check, _direction(j.entry)) if filled else j.last_exit
    cleared = replace(j, entry=None, attempt="", since=None, final=None, fills=frozenset(),
                      covered=False, active=False, closing=False, last_check=j.entry.check, last_exit=last)
    return Step("flat", "wait", "confirmed_flat", cleared)


def _protect(j, b, close, touch, dispatch):
    order = Order(j.entry.check, j.entry.symbol, -j.final, at=close - timedelta(minutes=2))
    if not b.orders:
        return _place(j, b, order, touch, dispatch)
    working = b.orders[0]
    if j.attempt == "send_ioc" or working.order != order or working.remaining != -b.position:
        return _review(j, "wrong_exit")
    if working.active:
        return Step("exiting", "wait", "market_active", replace(j, covered=True, active=True))
    if j.active or b.position != j.final:
        return _review(j)
    j = replace(j, covered=True)
    if touch and j.closing:
        if j.attempt != "activate_now":
            return Step("covered", "write_attempt", "close", replace(j, attempt="activate_now"))
        if dispatch:
            return Step("covered", "activate_now", "close", j, activate_check=order.check)
    if j.attempt == "activate_now":
        return Step("exiting", "wait", "activation_unconfirmed", j)
    return Step("covered", "wait", "timed", j)


def _place(j, b, order, touch, dispatch):
    if j.covered or j.attempt == "activate_now" or b.position != j.final:
        return _review(j, "exit_missing")
    if not touch:
        return Step("uncovered", "wait", "cannot_place", j)
    if j.attempt == "send_ioc":
        return Step("uncovered", "write_attempt", "protect", replace(j, attempt="place_timed_exit"))
    if dispatch:
        return Step("uncovered", "place_timed_exit", "protect", j, order)
    return Step("uncovered", "wait", "exit_unconfirmed", j)


def _reconcile(j, b, check, now, close, touch, dispatch):
    totals = _totals(j, b)
    if not totals or b.symbol != (j.entry.symbol if b.position else None):
        return _review(j)
    j, entered, exited = totals
    if j.final is None:
        return _in_flight(j, b, entered, exited)
    if j.final != entered or (exited and j.attempt == "send_ioc"):
        return _review(j)
    if j.attempt == "place_timed_exit" and now < close - timedelta(minutes=2):
        if exited or (b.orders and b.orders[0].active):
            return _review(j, "unexpected_activation")
    if not b.position:
        return _review(j) if b.orders else _finish(j, check, entered)
    return _protect(j, b, close, touch, dispatch)


def _in_flight(j, b, entered, exited):
    if exited or j.attempt != "send_ioc" or j.covered:
        return _review(j)
    if b.orders and b.orders[0] != Working(j.entry, j.entry.quantity - entered, True):
        return _review(j)
    return Step("entry_sent", "wait", "await_final", j)


def _plan(m, c, j, b, close, dispatch):
    check = latest_check(m.now)
    ready = check and check <= m.through <= m.now
    target = signal(m, check) if ready and not (j.locked or j.closing) else None
    # Both deadlines apply again at dispatch, including after a durable write.
    touch = c.lease and c.session and m.now < close - timedelta(minutes=5)
    admit = touch and not b.halted and m.now <= close - timedelta(minutes=30)
    if j.entry and not (dispatch and j.attempt == "send_ioc"):
        if j.locked or (ready and target != _direction(j.entry)):
            j = replace(j, closing=True)
        return _reconcile(j, b, check, m.now, close, touch, dispatch)
    return _flat(m, c, j, b, check, target, admit)


def _flat(m, c, j, b, check, target, admit):
    if any((b.position, b.symbol, b.orders, b.final, b.reports, j.fills, j.final is not None)):
        return _review(j)
    order, reason = _entry(m, c, j, check, target) if admit else (None, "entry_closed")
    if j.entry:
        if order != j.entry:
            return _finish(j, check, False)
        return Step("entry_sent", "send_ioc", reason, j, order)
    if reason == "zero_size":
        j = replace(j, skipped=j.skipped | {check})
    if order:
        prepared = replace(j, entry=order, since=m.now, attempt="send_ioc", skipped=j.skipped - {check})
        return Step("flat", "write_attempt", reason, prepared)
    return Step("flat", "wait", reason, j)


def _alarm(m, c, b, result, close, responding):
    j = result.journal
    if m.now >= close and result.state != "flat":
        return "close_incident"
    uncovered = result.state in ("entry_sent", "uncovered")
    unresolved = uncovered or result.reason == "activation_unconfirmed"
    if m.now >= close - timedelta(minutes=15) and (unresolved or not responding):
        return "pre_close"
    if uncovered and m.now - j.since >= timedelta(seconds=30):
        return "uncovered_timeout"
    if not b.position:
        return None
    if m.now >= close - timedelta(minutes=2) and not j.active:
        return "activation_overdue"
    if b.halted or not c.live_quotes or not m.quote(b.symbol):
        return "unresolved_exposure"
    return None


def _consistent(j, now):
    if not j.entry:
        return not any((j.since, j.attempt, j.covered, j.active, j.closing))
    if not j.since or not j.entry.check <= j.since <= now or j.entry.check.date() != j.day:
        return False
    if j.entry.symbol in ("TQQQ", "SQQQ") and j.entry.quantity <= 0:
        return False
    if j.attempt == "send_ioc":
        return not j.covered and not j.active
    if j.attempt == "place_timed_exit":
        return bool(j.final)
    return j.attempt == "activate_now" and j.covered and j.closing and bool(j.final)


def step(m: Market, c: Controls, j: Journal | None, b: Broker, *,
         just_written: Journal | None = None, responding: bool = True) -> Step:
    close = datetime.combine(m.now.date(), m.close, m.now.tzinfo)
    if not j or j.day != m.now.date() or m.close > time(16):
        return _review(j, "missing_session")
    dispatch = just_written == j
    ended = j.ended or c.sleeve_loss >= c.budget
    reason = closing_reason(m, c.permit, j.baseline - c.equity, c.daily_limit, j.locked or ended)
    j = replace(j, locked=bool(reason), ended=ended)
    if any((j.review, b.conflict, b.rejected, len(b.orders) > 1)) or not _consistent(j, m.now):
        return _review(j, "exit_rejected" if b.rejected else "contradiction")
    if not b.current:
        return Step("review", "alarm", "broker_unavailable", j, alarm="broker_unavailable")
    result = _plan(m, c, j, b, close, dispatch)
    alarm = result.alarm or _alarm(m, c, b, result, close, responding)
    if alarm and result.action == "wait":
        return result._replace(action="alarm", alarm=alarm)
    return result._replace(alarm=alarm)
