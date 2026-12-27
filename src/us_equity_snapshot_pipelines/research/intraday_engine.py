"""Pure, single-session Nasdaq decisions. All timestamps are New York local time.

The single writer must reserve each new order durably before submission,
recheck permission, and reconcile terminal outcomes (including late fills)
before clearing reservations. Replaying identical inputs repeats the same
intent. A broker snapshot alone cannot replace missing durable evidence.

Only an intent with a limit is a new order. An exit without one keeps the
flattening requirement visible while blocked or already covered. Persist
start_closing as a session lock and exit as pending until confirmed flat.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Literal, NamedTuple

if __package__:
    from .intraday_noise_area import CHECKS, Session, decisions, session
else:  # Standalone stdlib-only research path used by the study.
    from intraday_noise_area import CHECKS, Session, decisions, session

FUNDS = {1: "TQQQ", -1: "SQQQ", 0: None}
WINDOW = timedelta(seconds=60)


class Quote(NamedTuple):
    at: datetime
    bid_cents: int
    ask_cents: int


@dataclass(frozen=True)
class Market:
    """QQQ minute zero starts at 09:30. The through timestamp certifies feed
    coverage including genuine gaps. The previous close includes dropped days.
    History contains only prior sessions. Supply only real-time ETF quotes.
    """

    now: datetime
    close: time
    bars: dict[int, dict]
    through: datetime
    previous: float
    history: tuple[Session, ...]
    quotes: dict[str, Quote]

    def quote(self, fund: str) -> Quote | None:
        book = self.quotes.get(fund)
        if book and self.now - WINDOW <= book.at <= self.now and 0 < book.bid_cents <= book.ask_cents:
            return book
        return None


class Working(NamedTuple):
    key: str
    fund: str
    side: Literal["buy", "sell"]
    remaining: int
    covers_close: bool = False  # Explicit proof, excluding stops and pending cancels.


@dataclass(frozen=True)
class Evidence:
    """Include prepared and timed-out attempts. Record entry_check even on rejection.
    At flat confirmation record the sold fund and current check in last_exit
    to prevent same-direction reentry after a delayed exit.
    """

    unresolved: bool
    locked: bool
    entry_check: datetime | None = None
    exit_pending: bool = False
    last_exit: tuple[str, datetime] | None = None


@dataclass(frozen=True)
class Account:
    """Set current only for a fresh, consistent position and all executable
    orders, including protection and pending cancels. Cash is net of reserves.
    """

    fund: str | None
    shares: int
    orders: tuple[Working, ...]
    current: bool
    evidence: Evidence | None  # None on a broker-only restart.
    open_allowed: bool
    settled_cents: int
    cap_cents: int
    loss_cents: int
    loss_limit_cents: int


class Limit(NamedTuple):
    shares: int
    cents: int


class Intent(NamedTuple):
    action: Literal["enter_long", "enter_short", "exit", "cancel", "start_closing", "nothing", "needs_review"]
    fund: str | None = None
    limit: Limit | None = None
    cancel_key: str | None = None


class Decision(NamedTuple):
    intents: list[Intent]
    reason: str
    check: datetime | None = None


def signal(market: Market, check: datetime) -> str | None:
    # Never condition a morning decision on the final bar count or 15:59.
    # The study can retrospectively exclude a day we already traded.
    stop = (check.hour * 60 + check.minute) - 570
    prefix = {m: row for m, row in market.bars.items() if 0 <= m < stop}
    history = [day for day in market.history if day.full and day.opening is not None]
    targets = decisions(session(prefix), market.previous, history) if prefix else []
    return FUNDS[dict(targets).get(check.time(), 0)]


def closing_reason(market: Market, allowed: bool, loss: int, limit: int, locked: bool) -> str | None:
    close = datetime.combine(market.now.date(), market.close, market.now.tzinfo)
    if market.close < time(16):
        return "early_close"
    if market.now >= close - timedelta(minutes=2):
        return "session_end"
    if not allowed:
        return "close_only"
    if loss >= limit:
        return "loss_limit"
    if locked:
        return "locked"
    return None


def _entry(market: Market, account: Account, evidence: Evidence, check: datetime, target: str | None) -> Decision:
    if account.orders or account.fund:
        return Decision([], "hold")
    if not target:
        return Decision([], "no_signal")
    if (evidence.entry_check and evidence.entry_check >= check) or evidence.last_exit == (target, check):
        return Decision([], "already_used")
    book = market.quote(target)
    if not book:
        return Decision([], "no_entry_quote")
    shares = min(account.settled_cents, account.cap_cents) // book.ask_cents
    if shares < 1:
        return Decision([], "insufficient_cash_or_cap")
    action = "enter_long" if target == "TQQQ" else "enter_short"
    return Decision([Intent(action, target, Limit(shares, book.ask_cents))], "signal")


def _blocker(account: Account, sells: list[Working], reserved: int) -> str | None:
    if not account.current or account.evidence is None:
        return "missing_evidence"
    if account.shares < 0 or account.fund not in FUNDS.values() or (account.shares == 0) != (account.fund is None):
        return "invalid_position"
    if reserved > account.shares or any(order.fund != account.fund or order.remaining <= 0 for order in sells):
        return "conflicting_sells"
    if account.evidence.unresolved:
        return "unresolved"
    return None


def _drain(
    market: Market, account: Account, reason: str, blocked: str | None, buys: list[Working], available: int
) -> Decision:
    intents = [Intent("cancel", o.fund, cancel_key=o.key) for o in buys]
    if account.fund:
        limit = None
        if not blocked and not buys and available > 0:
            book = market.quote(account.fund)
            if book:
                limit = Limit(available, book.bid_cents)
            else:
                reason = "no_exit_quote"
                intents.append(Intent("needs_review"))
        intents.append(Intent("exit", account.fund, limit))
    return Decision(intents, reason)


def _plan(
    market: Market,
    account: Account,
    check: datetime | None,
    closing: str | None,
    blocked: str | None,
    buys: list[Working],
    available: int,
) -> Decision:
    evidence = account.evidence
    if closing:
        return _drain(market, account, closing, blocked, buys, available)
    if evidence and evidence.exit_pending:
        return _drain(market, account, "pending_exit", blocked, buys, available)

    ready = check is not None and check <= market.through <= market.now
    target = signal(market, check) if ready else None
    if ready and account.fund and target != account.fund:
        return _drain(market, account, "signal_exit", blocked, buys, available)

    if not ready:
        reason = "awaiting_data"
    elif blocked:
        reason = blocked
    elif market.now - check > WINDOW:
        reason = "hold" if account.fund else "late_check"
    elif any(o.fund != target for o in buys):
        reason = "cancel_entry"
    else:
        return _entry(market, account, evidence, check, target)
    cancels = [Intent("cancel", o.fund, cancel_key=o.key) for o in buys]
    return Decision(cancels, reason)


def _review(now: datetime, close: datetime, account: Account, blocked: str | None) -> str | None:
    # A protective stop reserves shares but cannot prove a timed exit.
    if now >= close and (blocked or account.orders or account.fund):
        return "close_unconfirmed"
    if now >= close - timedelta(minutes=10):
        covered = sum(o.remaining for o in account.orders if o.side == "sell" and o.covers_close)
        if blocked or covered != account.shares or any(o.side == "buy" for o in account.orders):
            return "exit_proof_missing"
    return blocked


def latest_check(now: datetime) -> datetime | None:
    latest = next((t for t in reversed(CHECKS) if t <= now.time()), None)
    return datetime.combine(now.date(), latest, now.tzinfo) if latest else None


def step(market: Market, account: Account) -> Decision:
    """Recompute from facts on every call, including between scheduled checks."""
    now = market.now
    close = datetime.combine(now.date(), market.close, now.tzinfo)
    check = latest_check(now)
    closing = closing_reason(
        market, account.open_allowed, account.loss_cents, account.loss_limit_cents,
        bool(account.evidence and account.evidence.locked),
    )
    buys = [o for o in account.orders if o.side == "buy"]
    sells = [o for o in account.orders if o.side == "sell"]
    reserved = sum(o.remaining for o in sells)
    blocked = _blocker(account, sells, reserved)
    result = _plan(market, account, check, closing, blocked, buys, account.shares - reserved)
    review = _review(now, close, account, blocked)
    intents = []
    if closing and not (account.evidence and account.evidence.locked):
        intents.append(Intent("start_closing"))
    intents.extend(result.intents)
    if review and Intent("needs_review") not in intents:
        intents.append(Intent("needs_review"))
    return Decision(intents or [Intent("nothing")], review or result.reason, check)
