"""fo_equity_keys maps a renamed F&O name through the Upstox master.

NSE renamed ICICIPRULI to ICICILIFE on 2026-10-23 with the ISIN unchanged. The
EQUITY_L-derived instrument_master still carried the old symbol, so the name got
no 1m key, no bars were fetched and the TS Basis Daily build failed.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.cas.fo_1m_coverage import fo_equity_keys  # noqa: E402

D = date(2026, 10, 23)


def _stores(tmp_path, master_rows):
    fut = tmp_path / "fut.duckdb"
    with duckdb.connect(str(fut)) as c:
        c.execute("CREATE TABLE futures_bhavcopy (underlying VARCHAR, trade_date DATE, inst_type VARCHAR)")
        c.executemany("INSERT INTO futures_bhavcopy VALUES (?, ?, ?)",
                      [("ICICILIFE", D, "FUTSTK"), ("HDFCBANK", D, "FUTSTK"), ("NEWCO", D, "FUTSTK")])
    eq = tmp_path / "eq.duckdb"
    with duckdb.connect(str(eq)) as c:
        c.execute("CREATE TABLE instrument_master (symbol VARCHAR, series VARCHAR, isin VARCHAR)")
        c.executemany("INSERT INTO instrument_master VALUES (?, ?, ?)",
                      [("ICICIPRULI", "EQ", "INE726G01019"), ("HDFCBANK", "EQ", "INE040A01034")])
    master = tmp_path / "upstox.duckdb"
    with duckdb.connect(str(master)) as c:
        c.execute("CREATE TABLE instruments (tradingsymbol VARCHAR, instrument_type VARCHAR, "
                  "isin VARCHAR, snapshot_date VARCHAR)")
        if master_rows:
            c.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?)", master_rows)
    con = duckdb.connect()
    con.execute(f"ATTACH '{fut}' AS fut (READ_ONLY)")
    con.execute(f"ATTACH '{eq}' AS eq (READ_ONLY)")
    return con, master


def test_renamed_name_falls_back_to_the_latest_upstox_snapshot(tmp_path):
    con, master = _stores(tmp_path, [
        ("ICICIPRULI", "EQ", "INE726G01019", "2026-10-23"),   # master lagged the rename that day
        ("ICICILIFE", "EQ", "INE726G01019", "2026-10-26"),
        ("ICICILIFE FUT 27 OCT 26", "FUT", None, "2026-10-26"),
    ])
    keys, unmapped = fo_equity_keys(con, D, master_db=master)
    assert keys == {"ICICILIFE": "NSE_EQ|INE726G01019", "HDFCBANK": "NSE_EQ|INE040A01034"}
    assert unmapped == ["NEWCO"]


def test_instrument_master_wins_over_a_later_upstox_snapshot(tmp_path):
    con, master = _stores(tmp_path, [("HDFCBANK", "EQ", "INE000000000", "2026-10-26")])
    keys, _ = fo_equity_keys(con, D, master_db=master)
    assert keys["HDFCBANK"] == "NSE_EQ|INE040A01034"


def test_a_split_that_reissues_the_isin_maps_each_session_to_its_own_key(tmp_path):
    # BOSCHLTD's face-value split went ex on 2026-12-23 under a new ISIN. instrument_master
    # kept the old one, which no longer trades; the bars of earlier sessions are keyed to it.
    con, master = _stores(tmp_path, [
        ("HDFCBANK", "EQ", "INE040A01034", "2026-10-22"),
        ("HDFCBANK", "EQ", "INE040A01042", "2026-10-23"),
        ("HDFCBANK", "EQ", "INE040A01042", "2026-10-26"),
    ])
    with duckdb.connect(str(tmp_path / "fut2.duckdb")) as c:
        c.execute("CREATE TABLE futures_bhavcopy (underlying VARCHAR, trade_date DATE, inst_type VARCHAR)")
        c.executemany("INSERT INTO futures_bhavcopy VALUES ('HDFCBANK', ?, 'FUTSTK')",
                      [(date(2026, 10, 22),), (D,)])
    con.execute("DETACH fut")
    con.execute(f"ATTACH '{tmp_path / 'fut2.duckdb'}' AS fut (READ_ONLY)")
    assert fo_equity_keys(con, date(2026, 10, 22), master_db=master)[0] == {"HDFCBANK": "NSE_EQ|INE040A01034"}
    assert fo_equity_keys(con, D, master_db=master)[0] == {"HDFCBANK": "NSE_EQ|INE040A01042"}
    # A fetch can only ask for the ISIN that trades today, whatever the session.
    assert fo_equity_keys(con, date(2026, 10, 22), master_db=master, as_of=date.max)[0] == {
        "HDFCBANK": "NSE_EQ|INE040A01042"}

    # A pre-split session fetched late is stored under the new ISIN only.
    from scripts.cas.fo_1m_coverage import load_continuous_closes
    with duckdb.connect(str(tmp_path / "2026-10-22.duckdb")) as c:
        c.execute("CREATE TABLE candles (symbol VARCHAR, timestamp TIMESTAMP, open DOUBLE, "
                  "high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)")
        c.execute("INSERT INTO candles VALUES ('NSE_EQ|INE040A01042', '2026-10-22 15:14:00', 9, 9, 9, 9, 5)")
    load_continuous_closes(con, [date(2026, 10, 22)], tmp_path, master_db=master)
    assert con.execute("SELECT underlying, close FROM cont_close").fetchall() == [("HDFCBANK", 9.0)]


def test_missing_upstox_master_leaves_names_unmapped(tmp_path):
    con, _ = _stores(tmp_path, [])
    keys, unmapped = fo_equity_keys(con, D, master_db=tmp_path / "absent.duckdb")
    assert keys == {"HDFCBANK": "NSE_EQ|INE040A01034"}
    assert unmapped == ["ICICILIFE", "NEWCO"]


def test_the_2026_muhurat_continuous_close_is_the_last_bar_before_the_auction(tmp_path):
    """On 2026-11-08 Category I continuous trading stopped at 15:15 and the 15:29
    bar is the auction print, which is the official close, not the continuous one."""
    from datetime import datetime

    from scripts.cas.fo_1m_coverage import load_continuous_closes

    muhurat = date(2026, 11, 8)
    fut = tmp_path / "fut.duckdb"
    with duckdb.connect(str(fut)) as c:
        c.execute("CREATE TABLE futures_bhavcopy (underlying VARCHAR, trade_date DATE, inst_type VARCHAR)")
        c.execute("INSERT INTO futures_bhavcopy VALUES ('MOTHERSON', ?, 'FUTSTK')", [muhurat])
    eq = tmp_path / "eq.duckdb"
    with duckdb.connect(str(eq)) as c:
        c.execute("CREATE TABLE instrument_master (symbol VARCHAR, series VARCHAR, isin VARCHAR)")
        c.execute("INSERT INTO instrument_master VALUES ('MOTHERSON', 'EQ', 'INE775A01035')")
    candles = tmp_path / "1m"
    candles.mkdir()
    with duckdb.connect(str(candles / f"{muhurat}.duckdb")) as c:
        c.execute("CREATE TABLE candles (symbol VARCHAR, timestamp TIMESTAMP, open DOUBLE, "
                  "high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)")
        key = "NSE_EQ|INE775A01035"
        rows = [(key, datetime(2026, 11, 8, 15, 14), 159.3, 38961)]
        rows += [(key, datetime(2026, 11, 8, 15, m), 159.3, 0) for m in range(15, 29)]
        rows.append((key, datetime(2026, 11, 8, 15, 29), 159.4, 31738))
        c.executemany("INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?, ?)",
                      [(k, ts, close, close, close, close, vol) for k, ts, close, vol in rows])
    con = duckdb.connect()
    con.execute(f"ATTACH '{fut}' AS fut (READ_ONLY)")
    con.execute(f"ATTACH '{eq}' AS eq (READ_ONLY)")

    load_continuous_closes(con, [muhurat], candles)

    assert con.execute("SELECT underlying, close, bars FROM cont_close").fetchall() == [
        ("MOTHERSON", 159.3, 16)]
    # The day's range spans every traded bar, the auction print included, as the bhavcopy's does.
    assert con.execute("SELECT day_open, day_high, day_low FROM cont_close").fetchall() == [
        (159.3, 159.4, 159.3)]
