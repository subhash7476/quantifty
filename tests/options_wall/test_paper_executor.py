"""Paper executor: opens one ATM fly on a farm signal, then manages/closes it."""
from datetime import date, datetime, time

from core.analytics.options_analytics import (
    GEXResult, OIAnalysisResult, OptionsStructuralData, PCRResult,
)
from core.data.options_provider import OptionChainRow
from core.options_wall.paper_executor import _hhmm, PaperConfig, PaperExecutor

_PREMIA = {
    97: (4.0, 0.5), 98: (3.2, 0.8), 99: (2.5, 1.2), 100: (1.8, 1.8),
    101: (1.2, 2.5), 102: (0.8, 3.2), 103: (0.5, 4.0),
}


def _row(strike, ot, ltp, iv=15.0):
    r = OptionChainRow(strike=float(strike), option_type=ot,
                       instrument_key=f"{ot}{strike}", tradingsymbol=f"{ot}{strike}",
                       expiry="2026-08-18", ltp=ltp, iv=iv, underlying_ltp=100.0)
    r.best_bid = ltp - 0.01
    r.best_ask = ltp + 0.01
    return r


def _chain():
    rows = []
    for k, (ce, pe) in _PREMIA.items():
        rows.append(_row(k, "CE", ce))
        rows.append(_row(k, "PE", pe))
    return rows


def _structural(regime="Positive GEX (Stable)", pin=100.0, spot=100.0, expiry="2026-08-18"):
    gex = GEXResult(net_gamma_total=10.0, net_gamma_ce=1.0, net_gamma_pe=1.0,
                    gamma_by_strike={pin: 10.0, 101.0: 1.0}, zero_gamma_level=None,
                    regime=regime)
    return OptionsStructuralData(
        underlying="NSE_INDEX|Nifty 50", underlying_ltp=spot, expiry=expiry,
        timestamp=datetime.now(), pcr=PCRResult(pcr=1.0, total_ce_oi=1, total_pe_oi=1),
        gex=gex, oi_analysis=OIAnalysisResult())


def test_opens_when_farm_signal_and_no_open_position(tmp_path):
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb")
    action = ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), realized_vol=1.0,
                     now=datetime(2026, 8, 14, 10, 0))
    assert action == "open"


def test_does_not_open_outside_entry_window(tmp_path):
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb")
    action = ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), realized_vol=1.0,
                     now=datetime(2026, 8, 14, 15, 20))  # after 15:00
    assert action is None


def test_regime_flip_does_not_close_an_open_position(tmp_path):
    """A GEX sign flip is a no-new-entry condition, not an exit.

    The regime sign is the entry gate read backwards, and it changes state every
    28-93s (2026-09-09 SENSEX: 55 flips, 19 round trips, -Rs2,918 net on +Rs1,125
    gross). Exiting on it costs a full round trip to act on ~2 points of expected
    index movement. TP/SL/time-stop own exits.
    """
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    action = ex.step("NSE_INDEX|Nifty 50", _chain(),
                     _structural(regime="Negative GEX (Volatile)"), 1.0,
                     datetime(2026, 8, 14, 11, 0))
    assert action is None


def test_negative_regime_still_blocks_a_new_entry(tmp_path):
    """The no-new-entry half of the rule is preserved — it lives in the farm screen."""
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb")
    action = ex.step("NSE_INDEX|Nifty 50", _chain(),
                     _structural(regime="Negative GEX (Volatile)"), 1.0,
                     datetime(2026, 8, 14, 10, 0))
    assert action is None


def test_tp_fires_during_a_negative_regime(tmp_path):
    """What the change buys: the regime flip no longer preempts the profit target."""
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    action = ex.step("NSE_INDEX|Nifty 50", _chain_scaled(0.70),
                     _structural(regime="Negative GEX (Volatile)"), 1.0,
                     datetime(2026, 8, 14, 11, 0))
    assert action == "tp"


def test_sl_fires_during_a_negative_regime(tmp_path):
    """The stop is the downside bound once the regime exit is gone."""
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    action = ex.step("NSE_INDEX|Nifty 50", _chain_scaled(1.15),
                     _structural(regime="Negative GEX (Volatile)"), 1.0,
                     datetime(2026, 8, 14, 11, 0))
    assert action == "sl"


def test_time_stop_fires_during_a_negative_regime(tmp_path):
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 17, 10, 0))
    action = ex.step("NSE_INDEX|Nifty 50", _chain(),
                     _structural(regime="Negative GEX (Volatile)"), 1.0,
                     datetime(2026, 8, 17, 15, 35))
    assert action == "time_stop"


def test_time_stop_squares_off(tmp_path):
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 17, 10, 0))
    # expiry 2026-08-18 (Tue) -> DTE 1 on Mon; 15:35 is the squareoff
    action = ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0,
                     datetime(2026, 8, 17, 15, 35))
    assert action == "time_stop"


def test_manual_close_closes_regardless_of_rules(tmp_path):
    from core.options_wall import persistence
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    tid = persistence.open_trades("NSE_INDEX|Nifty 50", db_path=db)[0]["trade_id"]
    # Stable regime, mid-session, no TP/SL — nothing the rules would close on.
    result = ex.manual_close("NSE_INDEX|Nifty 50", tid, _chain(),
                             datetime(2026, 8, 14, 11, 0))
    assert result == "manual"
    assert persistence.open_trades("NSE_INDEX|Nifty 50", db_path=db) == []
    assert persistence.all_trades("NSE_INDEX|Nifty 50", db_path=db)[0]["exit_reason"] == "manual"


def test_manual_close_unknown_trade_returns_none(tmp_path):
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb")
    assert ex.manual_close("NSE_INDEX|Nifty 50", 999, _chain(),
                           datetime(2026, 8, 14, 11, 0)) is None


def test_only_one_open_position_per_index(tmp_path):
    from core.options_wall import persistence as pers
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    # second qualifying signal while one is open -> manage (no exit here) -> None, no new row
    action = ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0,
                     datetime(2026, 8, 14, 10, 30))
    assert action is None
    assert len(pers.open_trades("NSE_INDEX|Nifty 50", db_path=db)) == 1


def test_qty_derived_from_chain_lot_size(tmp_path):
    from core.options_wall import persistence as pers
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)  # lots defaults to 1
    chain = _chain()
    for r in chain:
        r.lot_size = 30  # BankNifty-like lot; must flow through to qty, not hardcoded 75
    ex.step("NSE_INDEX|Nifty Bank", chain, _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    opens = pers.open_trades("NSE_INDEX|Nifty Bank", db_path=db)
    assert len(opens) == 1
    assert opens[0]["qty"] == 30


def _chain_scaled(factor):
    """Same chain with every premium scaled — moves the mark without moving strikes."""
    rows = []
    for k, (ce, pe) in _PREMIA.items():
        rows.append(_row(k, "CE", round(ce * factor, 4)))
        rows.append(_row(k, "PE", round(pe * factor, 4)))
    return rows


def test_tp_fires_at_quarter_of_credit(tmp_path):
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    # 0.70x premia -> mark 136.5 vs credit 195 -> +30% of credit: above 0.25, below 0.50
    action = ex.step("NSE_INDEX|Nifty 50", _chain_scaled(0.70), _structural(), 1.0,
                     datetime(2026, 8, 14, 11, 0))
    assert action == "tp"


def test_tp_does_not_fire_below_threshold(tmp_path):
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    # 0.90x premia -> +10% of credit
    action = ex.step("NSE_INDEX|Nifty 50", _chain_scaled(0.90), _structural(), 1.0,
                     datetime(2026, 8, 14, 11, 0))
    assert action is None


def test_sl_fires_on_fraction_of_max_loss(tmp_path):
    """The stop must be reachable: a fly cannot lose a multiple of its own credit."""
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    # credit 195, max_loss 30. 1.15x premia -> mark 224.25 -> -29.25, past 0.5 x max_loss.
    # The old -2.0 x credit rule needed -390, which this position can never reach.
    action = ex.step("NSE_INDEX|Nifty 50", _chain_scaled(1.15), _structural(), 1.0,
                     datetime(2026, 8, 14, 11, 0))
    assert action == "sl"


def test_sl_does_not_fire_inside_the_band(tmp_path):
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    # 1.05x premia -> -9.75, inside 0.5 x max_loss (-15)
    action = ex.step("NSE_INDEX|Nifty 50", _chain_scaled(1.05), _structural(), 1.0,
                     datetime(2026, 8, 14, 11, 0))
    assert action is None


def test_opens_on_expiry_day_when_min_dte_is_zero(tmp_path):
    """DTE 0 is tradeable at the default floor — the fly's own expiry session."""
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb")
    action = ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), realized_vol=1.0,
                     now=datetime(2026, 8, 18, 10, 0))   # expiry 2026-08-18 -> DTE 0
    assert action == "open"


def test_min_dte_floor_suppresses_the_farm_row_and_the_trade(tmp_path):
    """The floor is enforced once, in the scanner: no farm row => no trade.

    Guards the divergence where the wall rendered a premium_farm candidate the
    executor was structurally forbidden to take (2026-09-08 outage, D1).
    """
    cfg = PaperConfig(wing_pct=0.03, min_dte=1)
    ex = PaperExecutor(cfg, db_path=tmp_path / "r.duckdb")
    now = datetime(2026, 8, 18, 10, 0)                   # DTE 0, below the floor
    farm = [r for r in ex.scanner.scan_chain(_chain(), _structural(), 1.0, now=now)
            if r.screen == "premium_farm"]
    assert farm == []
    assert ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, now) is None


# --- CAS square-off (2026-09-10 auction-window analysis) --------------------

def test_squareoff_default_is_inside_the_derivatives_session():
    """15:15 is the CASH close. Index options are derivatives, open to 15:40.

    Measured 2026-09-04/07/09: quotes stay 100% two-sided through the auction and
    holding past 15:15 captured decay in 9 of 9 index-sessions (median +Rs193 to
    +Rs314 per lot). See OPTIONS_WALL_CAS_AUCTION_WINDOW_ANALYSIS_2026-09-10.md.
    """
    from core.market.session_schedule import session_window
    start, end = session_window("derivatives", date(2026, 9, 10))
    cfg = _hhmm(PaperConfig().squareoff)
    assert cfg == time(15, 35)
    assert start < cfg < end


def test_time_stop_does_not_fire_before_the_squareoff(tmp_path):
    """The old 15:15 exit must no longer close the position."""
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb")
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 17, 10, 0))
    action = ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0,
                     datetime(2026, 8, 17, 15, 15))
    assert action is None


def test_squareoff_is_clamped_inside_the_derivatives_close(tmp_path):
    """A misconfigured square-off past the segment end is pulled back, not honoured.

    Session truth comes from session_schedule (CLAUDE.md); the square-off is a
    strategy parameter the schedule *bounds*, not one that can outrun it. The
    buffer keeps the exit clear of the 15:39-15:40 spread blow-out (0.38% then
    0.96% vs 0.27% mid-auction).
    """
    ex = PaperExecutor(PaperConfig(wing_pct=0.03, squareoff="16:30"),
                       db_path=tmp_path / "r.duckdb")
    assert ex._squareoff_time(date(2026, 9, 10)) == time(15, 38)


def test_squareoff_respects_the_pre_cas_schedule():
    """Before CAS the derivatives segment ended 15:30, so the bound moves with the era."""
    ex = PaperExecutor(PaperConfig(wing_pct=0.03, squareoff="15:35"))
    assert ex._squareoff_time(date(2026, 7, 1)) == time(15, 28)
    assert ex._squareoff_time(date(2026, 9, 10)) == time(15, 35)


def test_expiry_day_exit_survives_to_the_settlement_convergence():
    """DTE-0 resolution happens INSIDE the auction window, not before it.

    2026-09-10 SENSEX trade 31 (short 74,900): gross ran -Rs3,387 at 15:16, then
    the CAS auction repriced it to +Rs1,876 by 15:20:50 (TP) and +Rs5,049 by
    15:32 as both shorts collapsed to 2.88 / 0.12 at settlement. A 15:15 stop
    exits at the worst point of the day, immediately before the convergence the
    whole structure is short. See
    OPTIONS_WALL_CAS_AUCTION_WINDOW_ANALYSIS_2026-09-10.md addendum 2.
    """
    from core.market.session_schedule import session_window
    _, end = session_window("derivatives", date(2026, 9, 10))
    ex = PaperExecutor(PaperConfig(wing_pct=0.03))
    so = ex._squareoff_time(date(2026, 9, 10))
    assert so == time(15, 35)
    assert so > time(15, 30)      # past where the 09-10 convergence completed
    assert so < end               # still inside the derivatives segment


# --- platform kill switch (STOP file) ---------------------------------------

def _stop(tmp_path):
    p = tmp_path / "STOP"
    p.write_text("")
    return p


def test_stop_file_blocks_a_new_entry(tmp_path):
    from core.options_wall import persistence as pers
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db, stop_file=_stop(tmp_path))
    action = ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0,
                     datetime(2026, 8, 14, 10, 0))
    assert action is None
    assert pers.open_trades("NSE_INDEX|Nifty 50", db_path=db) == []


def test_entry_resumes_once_stop_file_is_removed(tmp_path):
    stop = _stop(tmp_path)
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb",
                       stop_file=stop)
    now = datetime(2026, 8, 14, 10, 0)
    assert ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, now) is None
    stop.unlink()
    assert ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, now) == "open"


def test_stop_file_does_not_block_tp_sl_or_time_stop(tmp_path):
    stop = tmp_path / "STOP"
    cases = [(_chain_scaled(0.70), datetime(2026, 8, 14, 11, 0), "tp"),
             (_chain_scaled(1.15), datetime(2026, 8, 14, 11, 0), "sl"),
             (_chain(), datetime(2026, 8, 17, 15, 35), "time_stop")]
    for i, (chain, later, expected) in enumerate(cases):
        db = tmp_path / f"r{i}.duckdb"
        ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db, stop_file=stop)
        open_at = datetime(2026, 8, 17, 10, 0) if expected == "time_stop" \
            else datetime(2026, 8, 14, 10, 0)
        assert ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, open_at) == "open"
        stop.write_text("")
        assert ex.step("NSE_INDEX|Nifty 50", chain, _structural(), 1.0, later) == expected
        stop.unlink()


def test_stop_file_does_not_block_manual_close(tmp_path):
    from core.options_wall import persistence
    stop = tmp_path / "STOP"
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db, stop_file=stop)
    ex.step("NSE_INDEX|Nifty 50", _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 0))
    tid = persistence.open_trades("NSE_INDEX|Nifty 50", db_path=db)[0]["trade_id"]
    stop.write_text("")
    assert ex.manual_close("NSE_INDEX|Nifty 50", tid, _chain(),
                           datetime(2026, 8, 14, 11, 0)) == "manual"


def test_blocked_entry_is_logged_once_per_stop_episode(tmp_path):
    import logging
    from core.options_wall.paper_executor import logger
    records = []

    class _Grab(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = _Grab(level=logging.WARNING)
    logger.addHandler(handler)
    try:
        stop = _stop(tmp_path)
        ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb",
                           stop_file=stop)
        sym = "NSE_INDEX|Nifty 50"
        for minute in (0, 1, 2):
            ex.step(sym, _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, minute))
        stop_msgs = [m for m in records if "STOP" in m]
        assert len(stop_msgs) == 1
        assert sym in stop_msgs[0]

        # A flat step with STOP gone and no fly opened (outside the entry window)
        # must still clear the latch, so a second episode is reported again.
        stop.unlink()
        assert ex.step(sym, _chain(), _structural(), 1.0, datetime(2026, 8, 14, 15, 20)) is None
        stop.write_text("")
        ex.step(sym, _chain(), _structural(), 1.0, datetime(2026, 8, 14, 10, 3))
        assert len([m for m in records if "STOP" in m]) == 2
    finally:
        logger.removeHandler(handler)


def test_default_stop_file_is_the_module_constant_at_the_repo_root(tmp_path, monkeypatch):
    import importlib.util
    import sys
    from core.options_wall import paper_executor as pe

    monkeypatch.chdir(tmp_path)
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=tmp_path / "r.duckdb")
    assert ex.stop_file == pe.STOP_FILE        # the autouse fixture's tmp path is honoured

    spec = importlib.util.spec_from_file_location("_pe_fresh", pe.__file__)
    fresh = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "_pe_fresh", fresh)   # @dataclass resolves its module here
    spec.loader.exec_module(fresh)
    assert fresh.STOP_FILE == fresh.ROOT / "STOP"
    assert (fresh.ROOT / "core" / "options_wall").is_dir()


def test_a_dte0_fly_squares_off_before_the_1530_expiring_index_close():
    """From 2026-12-07 an expiring index contract stops at 15:30 on expiry day,
    so a DTE-0 fly's 15:35 square-off would land after its legs stopped trading."""
    ex = PaperExecutor(PaperConfig(wing_pct=0.03, squareoff="15:35"))
    tue = date(2026, 12, 8)
    assert ex._squareoff_time(tue, expiry=tue) == time(15, 28)
    assert ex._squareoff_time(tue, expiry=date(2026, 12, 15)) == time(15, 35)
    assert ex._squareoff_time(tue) == time(15, 35)
    # The old era let an expiring contract run to 15:40.
    assert ex._squareoff_time(date(2026, 9, 8), expiry=date(2026, 9, 8)) == time(15, 35)


# --- expiry-aware marking (2026-12-14: trades 131 and 133) -------------------

NIFTY = "NSE_INDEX|Nifty 50"
NEXT_EXPIRY = "2026-08-25"   # the weekly after the fixtures' 2026-08-18


def _next_week(chain):
    """The same rows relabelled to the following expiry: the chain the poller
    holds once the fly's own expiry has rolled off."""
    for r in chain:
        r.expiry = NEXT_EXPIRY
    return chain


def _opened(tmp_path, at=datetime(2026, 8, 14, 10, 0)):
    db = tmp_path / "r.duckdb"
    ex = PaperExecutor(PaperConfig(wing_pct=0.03), db_path=db)
    assert ex.step(NIFTY, _chain(), _structural(), 1.0, at) == "open"
    return ex, db


def test_a_fly_is_not_taken_profit_on_another_expirys_chain(tmp_path):
    from core.options_wall import persistence as pers
    ex, db = _opened(tmp_path)
    # 0.70x premia is a take-profit on the fly's own chain
    action = ex.step(NIFTY, _next_week(_chain_scaled(0.70)),
                     _structural(expiry=NEXT_EXPIRY), 1.0, datetime(2026, 8, 14, 11, 0))
    assert action is None
    assert len(pers.open_trades(NIFTY, db_path=db)) == 1


def test_a_fly_is_not_time_stopped_on_another_expirys_chain(tmp_path):
    from core.options_wall import persistence as pers
    ex, db = _opened(tmp_path, datetime(2026, 8, 17, 10, 0))
    action = ex.step(NIFTY, _next_week(_chain()), _structural(expiry=NEXT_EXPIRY), 1.0,
                     datetime(2026, 8, 17, 15, 35))
    assert action is None
    assert len(pers.open_trades(NIFTY, db_path=db)) == 1


def test_a_fly_past_its_expiry_is_closed_unsettled_without_a_mark(tmp_path):
    """2026-12-14: back after eight dead sessions, the poller "time-stopped"
    trades 133 (NIFTY, exp 12-01) and 131 (SENSEX, exp 12-03) at their strikes
    on the 12-15 and 12-17 chains. An expired fly is worth its exchange
    settlement, which no later chain carries and the platform does not model."""
    from core.options_wall import persistence as pers
    ex, db = _opened(tmp_path)
    action = ex.step(NIFTY, _next_week(_chain()), _structural(expiry=NEXT_EXPIRY), 1.0,
                     datetime(2026, 8, 19, 9, 20))
    assert action == "expired_unsettled"
    t = pers.all_trades(NIFTY, db_path=db)[0]
    assert t["exit_reason"] == "expired_unsettled"
    assert t["exit_ts"] == datetime(2026, 8, 18, 15, 40)   # its expiry's derivatives close
    assert [t[k] for k in ("exit_mark", "exit_fees", "gross_pnl", "net_pnl",
                           "return_on_margin", "exit_legs")] == [None] * 6


def test_settling_an_expired_fly_frees_the_index_for_a_new_entry(tmp_path):
    """12-14 was a lost pilot day: the orphans held each index's one-fly slot
    until their 15:35 "time stop", after the entry window had closed."""
    from core.options_wall import persistence as pers
    ex, db = _opened(tmp_path)
    nxt = _structural(expiry=NEXT_EXPIRY)
    assert ex.step(NIFTY, _next_week(_chain()), nxt, 1.0,
                   datetime(2026, 8, 19, 9, 30)) == "expired_unsettled"
    assert ex.step(NIFTY, _next_week(_chain()), nxt, 1.0,
                   datetime(2026, 8, 19, 9, 35)) == "open"
    assert [t["expiry"] for t in pers.open_trades(NIFTY, db_path=db)] == [NEXT_EXPIRY]


def test_manual_close_never_uses_another_expirys_chain(tmp_path):
    from core.options_wall import persistence as pers
    ex, db = _opened(tmp_path)
    tid = pers.open_trades(NIFTY, db_path=db)[0]["trade_id"]
    assert ex.manual_close(NIFTY, tid, _next_week(_chain()),
                           datetime(2026, 8, 14, 11, 0)) is None
    assert len(pers.open_trades(NIFTY, db_path=db)) == 1


def test_manual_close_of_an_expired_fly_closes_it_unsettled(tmp_path):
    from core.options_wall import persistence as pers
    ex, db = _opened(tmp_path)
    tid = pers.open_trades(NIFTY, db_path=db)[0]["trade_id"]
    assert ex.manual_close(NIFTY, tid, _next_week(_chain()),
                           datetime(2026, 8, 19, 10, 0)) == "expired_unsettled"
    assert pers.all_trades(NIFTY, db_path=db)[0]["net_pnl"] is None
