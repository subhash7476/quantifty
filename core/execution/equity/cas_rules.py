"""Order-placement rules imposed by the Closing Auction Session.

Stop-loss, IOC, iceberg, and disclosed-quantity orders are rejected during CAS;
market orders are barred once Order Entry II opens (15:25 in the original CAS
timetable). Separately, broker MIS auto-square-off for Category I cash moved to
~15:12, which is EARLIER than the 15:29 close a naive intraday backtest would
exit at — an execution feasibility limit, not a cost adjustment.

From 2026-12-07 (NSE CAS timetable revision) the auction runs 15:30-15:40:
market/limit order entry is 15:31-15:36, then limit orders only until the
random closure at 15:38-15:40, and Upstox MIS auto-square-off becomes a common
15:20 for CAS and non-CAS stocks alike.
"""
from __future__ import annotations

from datetime import date, datetime, time

from core.market.session_schedule import CAS_EFFECTIVE, CAS_REVISED, session_window

MIS_SQUAREOFF = time(15, 12)
MARKET_ORDER_CUTOFF = time(15, 25)

# Values under the revised CAS timetable, operative CAS_REVISED (2026-12-07).
MIS_SQUAREOFF_REVISED = time(15, 20)
MARKET_ORDER_CUTOFF_REVISED = time(15, 36)

_AUCTION_BANNED = frozenset({"SL", "SL-M", "IOC", "ICEBERG", "DISCLOSED"})


def is_order_type_permitted(order_type: str, dt: datetime) -> bool:
    """Whether `order_type` may be sent to the cash segment at `dt`."""
    if dt.date() < CAS_EFFECTIVE:
        return True
    auction = session_window("cash_auction", dt.date())
    if auction is None or not (auction[0] <= dt.time() < auction[1]):
        return True
    normalized = order_type.upper()
    if normalized in _AUCTION_BANNED:
        return False
    if normalized == "MARKET":
        cutoff = MARKET_ORDER_CUTOFF_REVISED if dt.date() >= CAS_REVISED else MARKET_ORDER_CUTOFF
        return dt.time() < cutoff
    return True


def latest_intraday_exit(on: date) -> time:
    """The last moment an MIS intraday cash position can be exited by choice."""
    if on < CAS_EFFECTIVE:
        return session_window("cash_cat1", on)[1]
    if on >= CAS_REVISED:
        return MIS_SQUAREOFF_REVISED
    return MIS_SQUAREOFF
