"""build_ts_basis_daily — regressions from TS_BASIS_DAILY_SIGNAL_AUDIT_2026-09-11.

F5: ADV was a median over per-contract rows and the join fanned out, so `liquid` was
    an arbitrary pick. F2/F4: the build could only append, never rebuild. F7: forward
    returns of each run's last date were never filled. F3 needs the unclamped z stored.
"""
from __future__ import annotations

import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "signal_engine" / "ts_basis_daily"))

# tests/psb1 caches scripts/psb1/contract_arms.py under the name the build imports.
_cached_arms = sys.modules.pop("contract_arms", None)
import build_ts_basis_daily as B  # noqa: E402
sys.modules.pop("contract_arms")
if _cached_arms is not None:
    sys.modules["contract_arms"] = _cached_arms

EXPIRIES = [date(2026, 6, 30), date(2026, 7, 28), date(2026, 8, 25)]
# name -> (near-contract turnover, next-contract turnover), in lakh
TURNOVER = {"AAA": (300, 300), "BBB": (200, 100), "CCC": (900, 50), "DDD": (600, 10),
            "EEE": (700, 20), "FFF": (800, 30)}


def _sessions(n):
    out, d = [], date(2026, 6, 1)
    while len(out) < n:
        if d.weekday() < 5 and d != date(2026, 6, 26):
            out.append(d)
        d += timedelta(days=1)
    return out


def _write_day(fut, eq, d, day_idx):
    for k, (u, (v_near, v_next)) in enumerate(TURNOVER.items()):
        spot = 100.0 + k + day_idx * 0.1
        basis = 0.004 + 0.003 * math.sin(day_idx * 0.7 + k)
        if u == "FFF" and day_idx == 25:
            basis = 0.2                                   # one spike: raw_z far beyond 3
        eq.execute("INSERT INTO equity_bhavcopy VALUES (?, ?, 'EQ', ?)", [d, u, spot])
        eq.execute("INSERT INTO equity_bhavcopy_adjusted VALUES (?, ?, 'EQ', ?)", [d, u, spot])
        live = [x for x in EXPIRIES if x >= d][:2]
        for x, v in zip(live, (v_near, v_next)):
            fut.execute("INSERT INTO futures_bhavcopy VALUES (?, ?, 'FUTSTK', ?, ?, ?, ?)",
                        [d, u, x, spot * (1 + basis), spot * (1 + basis), v])


@pytest.fixture
def stores(tmp_path, monkeypatch):
    fut = duckdb.connect(str(tmp_path / "fut.duckdb"))
    fut.execute("CREATE TABLE futures_bhavcopy (trade_date DATE, underlying VARCHAR, inst_type VARCHAR, "
                "expiry_dt DATE, close DOUBLE, settle DOUBLE, val_in_lakh DOUBLE)")
    eq = duckdb.connect(str(tmp_path / "eq.duckdb"))
    eq.execute("CREATE TABLE equity_bhavcopy (trade_date DATE, symbol VARCHAR, series VARCHAR, close DOUBLE)")
    eq.execute("CREATE TABLE equity_bhavcopy_adjusted (trade_date DATE, symbol VARCHAR, series VARCHAR, close DOUBLE)")
    eq.execute("CREATE TABLE symbol_entity_intervals (symbol VARCHAR, valid_from DATE, valid_to DATE, entity VARCHAR)")
    for u in TURNOVER:
        eq.execute("INSERT INTO symbol_entity_intervals VALUES (?, DATE '2000-01-01', NULL, ?)", [u, u])
    days = _sessions(30)
    for i, d in enumerate(days[:-1]):
        _write_day(fut, eq, d, i)
    fut.close()
    eq.close()
    monkeypatch.setattr(B, "FUT_DB", tmp_path / "fut.duckdb")
    monkeypatch.setattr(B, "EQ_DB", tmp_path / "eq.duckdb")
    monkeypatch.setattr(B, "OUT_DB", tmp_path / "out" / "ts_signals.duckdb")
    monkeypatch.setattr(B, "BASELINE_DIR", tmp_path / "baselines")

    def add_last_day():
        f = duckdb.connect(str(tmp_path / "fut.duckdb"))
        e = duckdb.connect(str(tmp_path / "eq.duckdb"))
        _write_day(f, e, days[-1], len(days) - 1)
        f.close()
        e.close()

    return {"days": days, "add_last_day": add_last_day, "tmp": tmp_path}


def _run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["build_ts_basis_daily.py", *args])
    return B.main()


def _rows(path):
    con = duckdb.connect(str(path), read_only=True)
    rows = con.execute("SELECT formation_date, underlying, raw_ann_basis, raw_z, z_ts, fwd_ret_1m, liquid "
                       "FROM signals ORDER BY 1, 2").fetchall()
    con.close()
    return rows


def test_liquid_uses_daily_total_turnover_across_contracts(stores, monkeypatch):
    assert _run(monkeypatch) == 0
    con = duckdb.connect(str(B.OUT_DB), read_only=True)
    liq = dict(con.execute("SELECT underlying, BOOL_AND(liquid) FROM signals GROUP BY 1").fetchall())
    con.close()
    assert liq["AAA"] is True        # 300 + 300 per day clears 500; the per-contract median never did
    assert liq["BBB"] is False       # 200 + 100


def test_z_ts_is_raw_z_clamped_and_raw_z_keeps_the_tail(stores, monkeypatch):
    assert _run(monkeypatch) == 0
    rows = [r for r in _rows(B.OUT_DB) if r[3] is not None]
    assert rows
    assert all(r[4] == max(-3.0, min(3.0, r[3])) for r in rows)
    assert max(r[3] for r in rows) > 3.0


def test_names_without_enough_history_have_no_z(stores, monkeypatch):
    # DuckDB's GREATEST/LEAST skip NULLs: clamping a NULL raw_z must not yield ±3.
    assert _run(monkeypatch) == 0
    early = [r for r in _rows(B.OUT_DB) if r[0] <= stores["days"][B.MIN_OBS - 1]]
    assert early and all(r[3] is None and r[4] is None for r in early)


def test_incremental_run_matches_a_full_build(stores, monkeypatch):
    assert _run(monkeypatch) == 0
    stores["add_last_day"]()
    assert _run(monkeypatch, "--incremental") == 0
    incremental = _rows(B.OUT_DB)

    monkeypatch.setattr(B, "OUT_DB", stores["tmp"] / "full" / "ts_signals.duckdb")
    assert _run(monkeypatch) == 0
    assert incremental == _rows(B.OUT_DB)
    prev_last = stores["days"][-2]
    assert all(r[5] is not None for r in incremental if r[0] == prev_last)


def test_full_rebuild_replaces_the_store_and_keeps_a_baseline(stores, monkeypatch):
    assert _run(monkeypatch) == 0
    first = _rows(B.OUT_DB)
    assert _run(monkeypatch) == 0
    assert _rows(B.OUT_DB) == first
    baselines = list((stores["tmp"] / "baselines").glob("ts_basis_daily_signals_*.duckdb"))
    assert len(baselines) == 1 and baselines[0].stat().st_size > 0
    assert _rows(baselines[0]) == first


def test_drops_cells_priced_off_an_expiring_contract_with_no_successor(stores, monkeypatch):
    # F11: a name leaving F&O keeps pricing off its last contract into expiry, where
    # 365 / days_to_expiry turns a few paise of basis into a triple-digit annualized rate.
    fut = duckdb.connect(str(stores["tmp"] / "fut.duckdb"))
    eq = duckdb.connect(str(stores["tmp"] / "eq.duckdb"))
    for d in stores["days"][:-1]:
        if d <= EXPIRIES[0]:
            eq.execute("INSERT INTO equity_bhavcopy VALUES (?, 'GGG', 'EQ', 100.0)", [d])
            fut.execute("INSERT INTO futures_bhavcopy VALUES (?, 'GGG', 'FUTSTK', ?, 100.3, 100.3, 900)",
                        [d, EXPIRIES[0]])
    fut.close()
    eq.close()

    assert _run(monkeypatch) == 0
    by_name = {}
    for r in _rows(B.OUT_DB):
        by_name.setdefault(r[1], set()).add(r[0])
    roll_window = {date(2026, 6, 24), date(2026, 6, 25), date(2026, 6, 29), date(2026, 6, 30)}
    assert date(2026, 6, 23) in by_name["GGG"]
    assert not by_name["GGG"] & roll_window
    assert roll_window <= by_name["AAA"]          # names with a next contract roll and stay


CAS_DAYS = [date(2026, 7, 29), date(2026, 7, 30), date(2026, 7, 31), date(2026, 8, 3), date(2026, 8, 4)]
CAS_EXPIRIES = [date(2026, 8, 25), date(2026, 9, 29)]
CAS_ISIN = {"AAA": "INE000A01011", "BBB": "INE000B01011"}


def _write_1m(path, bars):
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE candles (symbol VARCHAR, timeframe VARCHAR, timestamp TIMESTAMP, "
                "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)")
    con.executemany("INSERT INTO candles VALUES (?, '1m', ?, ?, ?, ?, ?, ?)",
                    [(key, ts, close, close, close, close, vol) for key, ts, close, vol in bars])
    con.close()


@pytest.fixture
def cas_stores(tmp_path, monkeypatch):
    """Spot bhavcopy close 100 (the auction print); continuous trading last printed 99 at 15:14."""
    fut = duckdb.connect(str(tmp_path / "fut.duckdb"))
    fut.execute("CREATE TABLE futures_bhavcopy (trade_date DATE, underlying VARCHAR, inst_type VARCHAR, "
                "expiry_dt DATE, close DOUBLE, settle DOUBLE, val_in_lakh DOUBLE)")
    eq = duckdb.connect(str(tmp_path / "eq.duckdb"))
    eq.execute("CREATE TABLE equity_bhavcopy (trade_date DATE, symbol VARCHAR, series VARCHAR, "
               "open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE)")
    eq.execute("CREATE TABLE equity_bhavcopy_adjusted (trade_date DATE, symbol VARCHAR, series VARCHAR, close DOUBLE)")
    eq.execute("CREATE TABLE symbol_entity_intervals (symbol VARCHAR, valid_from DATE, valid_to DATE, entity VARCHAR)")
    eq.execute("CREATE TABLE instrument_master (symbol VARCHAR, series VARCHAR, isin VARCHAR)")
    (tmp_path / "1m").mkdir()
    for u, isin in CAS_ISIN.items():
        eq.execute("INSERT INTO instrument_master VALUES (?, 'EQ', ?)", [u, isin])
    for d in CAS_DAYS:
        bars = []
        for u, isin in CAS_ISIN.items():
            eq.execute("INSERT INTO equity_bhavcopy VALUES (?, ?, 'EQ', 98.5, 100.0, 98.5, 100.0)", [d, u])
            eq.execute("INSERT INTO equity_bhavcopy_adjusted VALUES (?, ?, 'EQ', 100.0)", [d, u])
            for x in CAS_EXPIRIES:
                fut.execute("INSERT INTO futures_bhavcopy VALUES (?, ?, 'FUTSTK', ?, 101.0, 101.0, 900)", [d, u, x])
            key = f"NSE_EQ|{isin}"
            at = lambda hh, mm: datetime(d.year, d.month, d.day, hh, mm)  # noqa: E731
            bars += [(key, at(15, 13), 98.5, 40), (key, at(15, 14), 99.0, 25),
                     (key, at(15, 20), 99.0, 0), (key, at(15, 29), 100.0, 9000)]
        _write_1m(tmp_path / "1m" / f"{d}.duckdb", bars)
    fut.close()
    eq.close()
    monkeypatch.setattr(B, "FUT_DB", tmp_path / "fut.duckdb")
    monkeypatch.setattr(B, "EQ_DB", tmp_path / "eq.duckdb")
    monkeypatch.setattr(B, "OUT_DB", tmp_path / "out" / "ts_signals.duckdb")
    monkeypatch.setattr(B, "BASELINE_DIR", tmp_path / "baselines")
    monkeypatch.setattr(B, "CANDLES_1M_DIR", tmp_path / "1m")
    return tmp_path


def test_post_cas_basis_uses_the_continuous_session_close(cas_stores, monkeypatch):
    # F10: from CAS on, the bhavcopy close is the auction print, taken after continuous
    # trading stopped at 15:15 while futures kept trading; it mismeasures basis.
    assert _run(monkeypatch) == 0
    basis = {(r[0], r[1]): r[2] for r in _rows(B.OUT_DB)}
    pre, post = date(2026, 7, 31), date(2026, 8, 3)
    assert basis[(pre, "AAA")] == pytest.approx((101.0 - 100.0) / 100.0 * 365 / 25)
    assert basis[(post, "AAA")] == pytest.approx((101.0 - 99.0) / 99.0 * 365 / 22)


def test_post_cas_name_without_a_continuous_bar_fails_the_build(cas_stores, monkeypatch):
    path = cas_stores / "1m" / "2026-08-04.duckdb"
    con = duckdb.connect(str(path))
    con.execute("DELETE FROM candles WHERE symbol = 'NSE_EQ|INE000B01011' AND volume > 0 "
                "AND CAST(timestamp AS TIME) < TIME '15:15'")
    con.close()
    with pytest.raises(RuntimeError, match=r"2026-08-04.*BBB"):
        _run(monkeypatch)
    assert not B.OUT_DB.exists()


def _edit_aaa(root, day, assignment):
    con = duckdb.connect(str(root / "1m" / f"{day}.duckdb"))
    con.execute(f"UPDATE candles SET {assignment} WHERE symbol = 'NSE_EQ|INE000A01011'")
    con.close()


def _adjust_aaa(root, day, ratio):
    """Re-fetch AAA's day the way Upstox serves it after a split: every price over `ratio`."""
    _edit_aaa(root, day, ", ".join(f"{c} = {c} / {ratio}" for c in ("open", "high", "low", "close")))


AS_TRADED_BASIS = (101.0 - 99.0) / 99.0 * 365 / 22        # AAA on 2026-08-03


@pytest.mark.parametrize("ratio", [2.0, 20.0, 1.05])
def test_split_adjusted_1m_bars_are_priced_on_the_as_traded_basis(cas_stores, monkeypatch, ratio):
    # TECHM's 1:1 bonus (ex 2026-11-30): the nightly download re-fetched the week before it
    # already halved, while the futures bhavcopy stays as traded.
    _adjust_aaa(cas_stores, "2026-08-03", ratio)
    assert _run(monkeypatch) == 0
    basis = {(r[0], r[1]): r[2] for r in _rows(B.OUT_DB)}
    assert basis[(date(2026, 8, 3), "AAA")] == pytest.approx(AS_TRADED_BASIS)


def test_incremental_run_over_an_adjusted_day_is_priced_as_traded(cas_stores, monkeypatch):
    # A night that failed is caught up later, when its bars may already be adjusted.
    assert _run(monkeypatch) == 0
    con = duckdb.connect(str(B.OUT_DB))
    con.execute("DELETE FROM signals WHERE formation_date >= DATE '2026-08-03'")
    con.close()
    _adjust_aaa(cas_stores, "2026-08-03", 2.0)
    assert _run(monkeypatch, "--incremental") == 0
    basis = {(r[0], r[1]): r[2] for r in _rows(B.OUT_DB)}
    assert basis[(date(2026, 8, 3), "AAA")] == pytest.approx(AS_TRADED_BASIS)


def test_one_high_missing_from_the_1m_store_leaves_the_close_alone(cas_stores, monkeypatch):
    # 2026-12-08: some names' 1m high or low is off the bhavcopy's by up to 0.8%.
    _edit_aaa(cas_stores, "2026-08-03", "high = LEAST(high, 99.3)")
    assert _run(monkeypatch) == 0
    basis = {(r[0], r[1]): r[2] for r in _rows(B.OUT_DB)}
    assert basis[(date(2026, 8, 3), "AAA")] == AS_TRADED_BASIS


def test_an_auction_print_outside_the_1m_range_does_not_block_an_adjusted_day(cas_stores, monkeypatch):
    # From 2026-12-07 the auction runs after the 1m store ends, so the bhavcopy's high or low
    # can lie beyond any 1m bar. Two agreeing ratios are enough.
    _edit_aaa(cas_stores, "2026-08-03", "open = open / 2, high = high / 2.06, low = low / 2, close = close / 2")
    assert _run(monkeypatch) == 0
    basis = {(r[0], r[1]): r[2] for r in _rows(B.OUT_DB)}
    assert basis[(date(2026, 8, 3), "AAA")] == pytest.approx(AS_TRADED_BASIS)


def test_a_ratio_inside_the_deadband_is_not_treated_as_an_adjustment(cas_stores, monkeypatch):
    _adjust_aaa(cas_stores, "2026-08-03", 1.0005)
    assert _run(monkeypatch) == 0
    basis = {(r[0], r[1]): r[2] for r in _rows(B.OUT_DB)}
    spot = 99.0 / 1.0005
    assert basis[(date(2026, 8, 3), "AAA")] == pytest.approx((101.0 - spot) / spot * 365 / 22, rel=1e-9)


@pytest.mark.parametrize("assignment", [
    "open = open / 1.003, high = high / 1.006",                              # two stray prices, no split
    "open = open / 3, high = high / 2",                                      # no single ratio
    "low = low / 2, close = close / 2",                                      # only part of the day adjusted
])
def test_prices_that_fit_no_single_ratio_fail_the_build(cas_stores, monkeypatch, assignment):
    _edit_aaa(cas_stores, "2026-08-03", assignment)
    with pytest.raises(RuntimeError, match=r"as-traded.*2026-08-03 AAA"):
        _run(monkeypatch)
    assert not B.OUT_DB.exists()


def test_a_bhavcopy_row_without_a_day_range_fails_the_build(cas_stores, monkeypatch):
    con = duckdb.connect(str(B.EQ_DB))
    con.execute("UPDATE equity_bhavcopy SET open = NULL WHERE symbol = 'AAA' AND trade_date = DATE '2026-08-03'")
    con.close()
    with pytest.raises(RuntimeError, match=r"as-traded.*2026-08-03 AAA"):
        _run(monkeypatch)


def test_post_cas_date_without_a_1m_file_fails_the_build(cas_stores, monkeypatch):
    (cas_stores / "1m" / "2026-08-03.duckdb").unlink()
    with pytest.raises(RuntimeError, match=r"2026-08-03.*AAA"):
        _run(monkeypatch)


def test_incremental_refuses_a_store_without_raw_z(stores, monkeypatch):
    B.OUT_DB.parent.mkdir(parents=True)
    con = duckdb.connect(str(B.OUT_DB))
    con.execute("CREATE TABLE signals (formation_date DATE, underlying VARCHAR, raw_ann_basis DOUBLE, "
                "z_ts DOUBLE, fwd_ret_1m DOUBLE, liquid BOOLEAN)")
    con.execute("INSERT INTO signals VALUES (DATE '2026-06-01', 'AAA', 0.1, NULL, NULL, TRUE)")
    con.close()
    with pytest.raises(SystemExit, match="without --incremental"):
        _run(monkeypatch, "--incremental")
    con = duckdb.connect(str(B.OUT_DB), read_only=True)
    assert con.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1
    con.close()
