"""Options-Wall paper executor — opens/marks/closes one ATM iron fly per index.

Reads a chain snapshot each cycle, runs the premium-farm screen, and manages at
most one open iron fly per underlying: open on a qualifying farm signal inside the
entry window; close on take-profit, stop-loss, or the time stop (session before
expiry). A GEX regime flip to Negative blocks new entries — it is not an exit. So does the
platform `STOP` file (repo root); exits are never gated by it. P&L
is computed directly (fly.py + fees.py); no group/broker primitives are reused
(spec 2026-08-14 pilot §12.4 deviation, by design).

A fly is marked, TP/SL-checked and closed only on its own expiry's contracts. One
still open after its expiry (an outage across its time stop) is closed
`expired_unsettled` with no mark or P&L: see `_settle_expired`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Dict, Optional, Tuple

from core.analytics.chain_scanner import ChainScanner, ScanConfig
from core.logging import setup_logger
from core.market import session_schedule
from core.market.session_schedule import derivatives_close, session_window
from core.market.trading_calendar import OutsideCoverage, previous_session
from core.options_wall import persistence as pers
from core.options_wall.fly import (FlyLeg, IronFly, build_iron_fly, exit_fees,
                                   mark_to_close, unrealized_pnl)

logger = setup_logger("options_wall_paper_executor")

_uncovered_warned: set = set()   # expiries already warned about, so the 5 s poll logs once


def time_stop_day(expiry: date) -> date:
    """The day the time stop fires: the last session before expiry (spec §5.4).

    Counting calendar days (DTE <= 1) carried a fly into expiry day whenever the
    day before expiry was a weekend or a holiday, e.g. a Monday expiry after a
    Friday. Weekend and special sessions (Muhurat, special Saturdays) are skipped
    too, by choice: a weekend session is never seen (the poller does not run on
    weekends), an evening one falls outside the stack's hours, and an afternoon
    weekday one is a thin one-hour window. Each moves the stop to the previous
    regular close, one session early, the safe side for an exit. For an expiry past
    the trading calendar's coverage it falls
    back to the last weekday before expiry, so the poller never stops on a missing
    calendar year.
    """
    try:
        day = previous_session(expiry)
        while day.weekday() >= 5 or day in session_schedule.SPECIAL_SESSIONS:
            day = previous_session(day)
        return day
    except OutsideCoverage:
        day = expiry - timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        if expiry not in _uncovered_warned:
            _uncovered_warned.add(expiry)
            logger.warning("expiry %s is outside the trading calendar's coverage; time stop "
                           "uses the last weekday before it, %s (holidays not checked)",
                           expiry, day)
        return day


ROOT = Path(__file__).resolve().parents[2]
STOP_FILE = ROOT / "STOP"   # platform kill switch; the /ops/ kill button writes it


@dataclass
class PaperConfig:
    wing_pct: float = 0.015
    lots: int = 1          # qty = lots × the contract's lot_size (per-index, not hardcoded)
    tp_frac: float = 0.25       # of net credit
    sl_frac: float = 0.5        # of max_loss, NOT of credit: a fly cannot lose a multiple of its own credit
    entry_start: str = "09:30"
    entry_end: str = "15:00"
    squareoff: str = "15:35"    # bounded by the derivatives segment; see _squareoff_time
    min_dte: int = ScanConfig.min_dte   # single default, shared with the scanner


# Keep the exit clear of the derivatives close, where the book thins out: measured
# 2026-09-04/07/09, median ATM relative spread runs 0.27% through the CAS auction,
# 0.38% at 15:39 and 0.96% at 15:40.
EXIT_BUFFER_MIN = 2


def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


EXPIRED_UNSETTLED = "expired_unsettled"


def _mids(chain, expiry) -> Dict[Tuple[float, str], float]:
    """Mid (else ltp) per (strike, type), over the contracts of `expiry` only.

    Keyed by strike and type alone, this priced two expired flies on 2026-12-14
    at their strikes on the 12-15 and 12-17 chains (trades 131 and 133). Both
    sides go through str()[:10]: a trade's expiry comes from the instrument
    master, a row's from the Upstox payload.
    """
    want = str(expiry)[:10]
    out: Dict[Tuple[float, str], float] = {}
    for r in chain:
        if str(r.expiry)[:10] != want:
            continue
        bid = getattr(r, "best_bid", None)
        ask = getattr(r, "best_ask", None)
        if bid and ask and bid > 0 and ask > 0:
            mid = (bid + ask) / 2.0
        else:
            mid = r.ltp if r.ltp and r.ltp > 0 else None
        if mid is not None:
            out[(r.strike, r.option_type)] = mid
    return out


class PaperExecutor:
    def __init__(self, config: Optional[PaperConfig] = None,
                 scan_config: Optional[ScanConfig] = None,
                 db_path: Path = pers.WALL_RESULTS_DB,
                 stop_file: Optional[Path] = None):
        self.cfg = config or PaperConfig()
        self.scanner = ChainScanner(
            scan_config or ScanConfig(wing_pct=self.cfg.wing_pct,
                                      min_dte=self.cfg.min_dte))
        self.db_path = db_path
        self.stop_file = stop_file or STOP_FILE
        self._stop_logged: set = set()
        self._unmarked_logged: set = set()

    def step(self, underlying, chain, structural, realized_vol, now: datetime) -> Optional[str]:
        open_rows = pers.open_trades(underlying, db_path=self.db_path)
        if open_rows:
            return self._manage(open_rows[0], chain, now)

        stopped = self.stop_file.exists()
        if not stopped:
            self._stop_logged.discard(underlying)
        if not (_hhmm(self.cfg.entry_start) <= now.time() <= _hhmm(self.cfg.entry_end)):
            return None
        farm = [r for r in self.scanner.scan_chain(chain, structural, realized_vol,
                                                  now=now)
                if r.screen == "premium_farm"]
        if not farm:
            return None
        lot_size = chain[0].lot_size or 1
        qty = self.cfg.lots * lot_size
        fly = build_iron_fly(chain, structural.underlying_ltp, self.cfg.wing_pct,
                             qty, now.date())
        if fly is None:
            return None
        if stopped:
            # Platform kill switch: entries only. Exits in _manage / manual_close keep running.
            if underlying not in self._stop_logged:
                self._stop_logged.add(underlying)
                logger.warning("%s: STOP file present — skipping paper entry", underlying)
            return None
        pers.open_paper_trade(underlying, structural.expiry, fly, now, db_path=self.db_path)
        return "open"

    def _manage(self, row, chain, now) -> Optional[str]:
        """Exits are owned by TP, SL and the time stop. The GEX regime is not consulted.

        A regime flip gates *entry* (`_farm_screen` requires "Positive"); it is
        deliberately not an exit. The sign of net gamma changes state every 28-93s,
        so exiting on it costs a full round trip (~Rs212, 75% of it flat brokerage)
        to act on ~2 points of expected index movement. See
        docs/reports/strategies/OPTIONS_WALL_SENSEX_CHURN_AUDIT_2026-09-09.md.

        Past its expiry a fly is settled at once, whatever the time of day: it
        cannot be marked, and held to the 15:35 time stop it blocks the index's
        entries for the day (2026-12-14). Otherwise, with no quote of its own
        expiry in the chain, it is held unmarked.
        """
        expiry = date.fromisoformat(row["expiry"])
        if now.date() > expiry:
            return self._settle_expired(row)
        mids = _mids(chain, expiry)
        if not mids:
            self._log_unmarked(row, chain)
            return None
        fly = self._rehydrate(row)
        reason = None
        pnl = unrealized_pnl(fly, mids)
        if pnl is not None and pnl >= self.cfg.tp_frac * row["net_credit"]:
            reason = "tp"
        elif pnl is not None and pnl <= -self.cfg.sl_frac * row["max_loss"]:
            reason = "sl"
        if (reason is None and now.date() >= time_stop_day(expiry)
                and now.time() >= self._squareoff_time(now.date(), expiry)):
            reason = "time_stop"
        if reason is None:
            return None
        return self._close(row, fly, mids, now, reason)

    def manual_close(self, underlying, trade_id, chain, now: datetime) -> Optional[str]:
        """Force-close one open trade at current marks (operator-requested).

        Bypasses the rule checks in `_manage` — a manual exit always closes,
        regardless of TP/SL/regime/time-stop. Returns "manual" on success,
        `expired_unsettled` for a fly past its expiry (settled, never marked), or
        None if the trade isn't open here or any leg of its own expiry is unquoted
        this cycle.
        """
        row = next((t for t in pers.open_trades(underlying, db_path=self.db_path)
                    if t["trade_id"] == trade_id), None)
        if row is None:
            return None
        if now.date() > date.fromisoformat(row["expiry"]):
            return self._settle_expired(row)
        return self._close(row, self._rehydrate(row), _mids(chain, row["expiry"]), now,
                           "manual")

    def _settle_expired(self, row) -> str:
        """Close a fly whose expiry has passed, without marking it.

        Its value was fixed by the exchange's final settlement price. No later
        chain carries that price, and the platform does not model it (since
        2026-12-07 an expiring index contract settles on its 15:00-15:30 VWAP).
        So the exit is recorded at the expiry's derivatives close, as
        `expired_unsettled`, with NULL mark, fees and P&L. The operator restates
        it from the settlement price or excludes it. Only an outage across the
        time stop leaves a fly open past its expiry.
        """
        expiry = date.fromisoformat(row["expiry"])
        exit_ts = datetime.combine(expiry, derivatives_close(expiry, expiring_index=True))
        pers.close_paper_trade(row["trade_id"], exit_ts, exit_mark=None, exit_fees=None,
                               gross_pnl=None, net_pnl=None, exit_reason=EXPIRED_UNSETTLED,
                               db_path=self.db_path)
        logger.error("trade %s (%s, expiry %s) was still open after its expiry: closed as "
                     "%s with no P&L; restate it from the exchange settlement price",
                     row["trade_id"], row["underlying"], row["expiry"], EXPIRED_UNSETTLED)
        return EXPIRED_UNSETTLED

    def _log_unmarked(self, row, chain) -> None:
        """Once per trade: the 5 s cycle would repeat it all day."""
        if row["trade_id"] in self._unmarked_logged:
            return
        self._unmarked_logged.add(row["trade_id"])
        logger.warning("trade %s (expiry %s): no quote of its own expiry in this chain "
                       "(expiries %s); held unmarked, never marked on another expiry",
                       row["trade_id"], row["expiry"],
                       sorted({str(r.expiry)[:10] for r in chain}))

    def _close(self, row, fly, mids, now, reason) -> Optional[str]:
        cost = mark_to_close(fly, mids)
        efees = exit_fees(fly, mids, now.date())
        if cost is None or efees is None:
            return None
        gross = row["net_credit"] - cost
        net = gross - row["entry_fees"] - efees
        max_loss = row["max_loss"]
        rom = net / max_loss if max_loss else None
        exit_legs = json.dumps([
            {"side": l.side, "type": l.option_type, "strike": l.strike,
             "mid": mids.get((l.strike, l.option_type))} for l in fly.legs])
        pers.close_paper_trade(row["trade_id"], now, exit_mark=cost, exit_fees=efees,
                               gross_pnl=gross, net_pnl=net, exit_reason=reason,
                               return_on_margin=rom, exit_legs=exit_legs,
                               db_path=self.db_path)
        return reason

    def _squareoff_time(self, on: date, expiry: Optional[date] = None) -> time:
        """The configured square-off, bounded by the derivatives segment on `on`.

        Session truth comes from `session_schedule`, never a bare constant
        (CLAUDE.md) — but the square-off is a strategy parameter, not a session
        boundary, so the schedule *bounds* it rather than defines it. The era-keyed
        window matters: derivatives closed 15:30 pre-CAS, 15:40 from 2026-08-03 and
        15:45 from 2026-12-07 — except that from 2026-12-07 an index contract on its
        own expiry day (`expiry == on`, a DTE-0 fly) stops at 15:30.
        """
        start, _ = session_window("derivatives", on)
        end = derivatives_close(on, expiring_index=(expiry == on))
        latest = (datetime.combine(on, end) - timedelta(minutes=EXIT_BUFFER_MIN)).time()
        return min(max(_hhmm(self.cfg.squareoff), start), latest)

    def _rehydrate(self, row) -> IronFly:
        legs = [
            FlyLeg("SELL", "CE", row["short_strike"], 0.0),
            FlyLeg("SELL", "PE", row["short_strike"], 0.0),
            FlyLeg("BUY", "CE", row["call_wing"], 0.0),
            FlyLeg("BUY", "PE", row["put_wing"], 0.0),
        ]
        return IronFly(short_strike=row["short_strike"], call_wing=row["call_wing"],
                       put_wing=row["put_wing"], legs=legs, net_credit_per_unit=0.0,
                       qty=row["qty"], net_credit=row["net_credit"],
                       entry_fees=row["entry_fees"], max_loss=row["max_loss"])
