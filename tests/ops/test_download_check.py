"""The nightly check reads the stores for one session; a step's exit code proves nothing.

On 2026-09-28 every step said OK although the futures and stock-options files were not out
yet (ORCHESTRATOR_STOP_2026-12-23_AND_DOWNLOAD_AUDIT.md).
"""
from __future__ import annotations

import shutil
import sys
from datetime import date, datetime
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.ops import download_check as C  # noqa: E402

DAY = date(2026, 12, 23)       # Wednesday, BOSCHLTD's first day under its new share code
BEFORE = date(2026, 12, 22)

RELIANCE, BOSCH_OLD, BOSCH, MRF = ("NSE_EQ|INE002A01018", "NSE_EQ|INE323A01026",
                                   "NSE_EQ|INE323A01034", "NSE_EQ|INE883A01011")
NIFTY, BANK, VIX, SENSEX = ("NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank",
                            "NSE_INDEX|India VIX", "BSE_INDEX|SENSEX")


def _db(path: Path, *statements: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    for statement in statements:
        con.execute(statement)
    con.close()


def _bars(path: Path, last: dict) -> None:
    """One bar at 09:15, one at 15:29 and the closing print at 15:38 per key: {key: close}."""
    _db(path, "CREATE TABLE candles (symbol VARCHAR, timestamp TIMESTAMP, close DOUBLE, volume BIGINT)",
        *[f"INSERT INTO candles VALUES ('{key}', '{DAY} {clock}', {price}, {0 if 'INDEX' in key else 10})"
          for key, close in last.items()
          for clock, price in (("09:15", close - 5), ("15:29", close - 1), ("15:38", close))])


@pytest.fixture(scope="module")
def complete(tmp_path_factory):
    """A `data` folder in which every store holds DAY. Built once, copied per test."""
    root = tmp_path_factory.mktemp("complete") / "data"
    market = root / "market_data"
    days = f"(VALUES (DATE '{BEFORE}'), (DATE '{DAY}')) d(day)"
    names = "(VALUES ('RELIANCE', 1500.5), ('BOSCHLTD', 3600.0), ('MRF', 150000.0)) n(name, close)"
    _db(market / "equity_bhavcopy.duckdb",
        f"CREATE TABLE equity_bhavcopy AS SELECT day AS trade_date, name AS symbol, 'EQ' AS series, "
        f"close::DOUBLE AS close, 50.0 AS deliv_pct FROM {days}, {names}",
        "CREATE TABLE instrument_master (symbol VARCHAR, series VARCHAR, isin VARCHAR)")
    _db(market / "futures_bhavcopy.duckdb",
        f"CREATE TABLE futures_bhavcopy AS SELECT day AS trade_date, u AS underlying, t AS inst_type "
        f"FROM {days}, (VALUES ('RELIANCE', 'FUTSTK'), ('BOSCHLTD', 'FUTSTK'), ('NIFTY', 'FUTIDX')) f(u, t)")
    _db(market / "stock_options_bhavcopy.duckdb",
        f"CREATE TABLE stock_options_bhavcopy AS SELECT day AS trade_date, i AS strike FROM {days}, range(4) r(i)")
    _db(market / "nse" / "candles" / "1d" / f"{DAY}.duckdb",
        f"CREATE TABLE candles AS SELECT symbol, close::DOUBLE AS close FROM "
        f"(VALUES ('{NIFTY}', 26000.0), ('{BANK}', 59000.0), ('{VIX}', 12.5)) v(symbol, close)")
    _db(root / "nifty_shield" / "vix_history.duckdb",
        f"CREATE TABLE vix_history AS SELECT day AS session_date, 12.5 AS vix_close FROM {days}")
    _db(root / "instruments" / "nse_fo_instruments.duckdb",
        "CREATE TABLE instruments (tradingsymbol VARCHAR, isin VARCHAR, instrument_type VARCHAR, snapshot_date VARCHAR)",
        *[f"INSERT INTO instruments VALUES ('{name}', '{key[7:]}', 'EQ', '{day}')"
          for day, bosch in ((BEFORE, BOSCH_OLD), (DAY, BOSCH))
          for name, key in (("RELIANCE", RELIANCE), ("BOSCHLTD", bosch), ("MRF", MRF))])
    listed = market / "universe_raw" / "nifty200_current.csv"
    listed.parent.mkdir(parents=True)
    listed.write_text("Symbol,ISIN Code\nRELIANCE,INE002A01018\nBOSCHLTD,INE323A01026\n"
                      "MRF,INE883A01011\nMERGEDCO,INE000X01010\n", encoding="utf-8")
    _bars(market / "nse" / "candles" / "1m" / f"{DAY}.duckdb",
          {RELIANCE: 1500.5, BOSCH: 3600.0, MRF: 149990.0, NIFTY: 26000.0, BANK: 59000.0, VIX: 12.5})
    _bars(market / "bse" / "candles" / "1m" / f"{DAY}.duckdb", {SENSEX: 85000.0})
    (root / "span").mkdir()
    (root / "span" / f"nse_fo_span_{DAY}.parquet").write_bytes(b"x")
    _db(root / "signal_engine" / "ts_basis_daily" / "ts_facts.duckdb",
        f"CREATE TABLE carry_facts AS SELECT day AS formation_date, u AS underlying "
        f"FROM {days}, (VALUES ('RELIANCE'), ('BOSCHLTD')) f(u)")
    return root


@pytest.fixture()
def data(complete, tmp_path):
    return shutil.copytree(complete, tmp_path / "data")


def _missing(data: Path) -> dict[str, str]:
    checks = C.check_downloads(DAY, data) + C.check_builds(DAY, data)
    return {c.store: c.detail for c in checks if not c.ok}


def test_a_night_without_internet_names_every_store(data):
    """2026-11-30: nothing arrived. Each store says so itself; none of the checks may break."""
    after = date(2026, 12, 24)
    checks = C.check_downloads(after, data) + C.check_builds(after, data)
    assert [c.store for c in checks if c.ok or "could not be checked" in c.detail] == []


# --- which day a run is about -------------------------------------------------

@pytest.mark.parametrize("now, day", [
    (datetime(2026, 12, 23, 22, 0), date(2026, 12, 23)),    # the nightly run
    (datetime(2026, 12, 23, 9, 11), date(2026, 12, 22)),    # the morning catch-up
    (datetime(2026, 12, 23, 20, 59), date(2026, 12, 22)),   # today's files are not all out
    (datetime(2026, 12, 28, 9, 11), date(2026, 12, 24)),    # Monday after the Christmas holiday
    (datetime(2026, 12, 25, 22, 0), date(2026, 12, 24)),    # a run by hand on the holiday
    (datetime(2027, 1, 1, 22, 0), date(2027, 1, 1)),        # the first night of the next year
    (datetime(2027, 1, 27, 9, 11), date(2027, 1, 25)),      # the morning after Republic Day
])
def test_a_run_is_about_the_newest_day_whose_files_should_be_out(now, day):
    assert C.expected_session(now) == day


# --- the stores ---------------------------------------------------------------

def test_a_complete_day_has_nothing_missing(data):
    checks = C.check_downloads(DAY, data) + C.check_builds(DAY, data)
    assert [c.store for c in checks if not c.ok] == []
    assert [c.note for c in checks if c.note] == []
    assert {c.store: c.detail for c in checks}["1-minute bars"] == "7 of 7 names"
    assert len(checks) == 10


@pytest.mark.parametrize("db, table, column, stores", [
    ("market_data/equity_bhavcopy", "equity_bhavcopy", "trade_date", {"Equity prices", "Delivery percentages"}),
    ("market_data/futures_bhavcopy", "futures_bhavcopy", "trade_date", {"Stock futures", "Index futures"}),
    ("market_data/stock_options_bhavcopy", "stock_options_bhavcopy", "trade_date", {"Stock options"}),
    ("nifty_shield/vix_history", "vix_history", "session_date", {"VIX history"}),
    ("signal_engine/ts_basis_daily/ts_facts", "carry_facts", "formation_date", {"TS Basis Daily signals"}),
])
def test_a_store_without_the_day_is_named_with_the_newest_day_it_has(data, db, table, column, stores):
    _db(data / f"{db}.duckdb", f"DELETE FROM {table} WHERE {column} = DATE '{DAY}'")
    missing = _missing(data)
    assert set(missing) == stores
    assert all("22 Dec" in detail for detail in missing.values())


def test_prices_without_delivery_percentages_are_noticed(data):
    _db(data / "market_data/equity_bhavcopy.duckdb",
        f"UPDATE equity_bhavcopy SET deliv_pct = NULL WHERE trade_date = DATE '{DAY}'")
    assert set(_missing(data)) == {"Delivery percentages"}


def test_a_day_with_less_than_half_the_rows_of_the_day_before_is_short(data):
    _db(data / "market_data/stock_options_bhavcopy.duckdb",
        f"DELETE FROM stock_options_bhavcopy WHERE trade_date = DATE '{DAY}' AND strike > 0")
    assert _missing(data) == {"Stock options": "only 1 rows, 4 on 22 Dec"}


def test_a_cut_day_is_noticed_when_the_day_before_is_absent_too(data):
    _db(data / "market_data/stock_options_bhavcopy.duckdb",
        f"UPDATE stock_options_bhavcopy SET trade_date = DATE '2026-12-18' WHERE trade_date = DATE '{BEFORE}'",
        f"DELETE FROM stock_options_bhavcopy WHERE trade_date = DATE '{DAY}' AND strike > 0")
    assert _missing(data) == {"Stock options": "only 1 rows, 4 on 18 Dec"}


def test_one_unreadable_store_is_a_problem_and_the_others_are_still_checked(data, capsys):
    (data / "market_data/futures_bhavcopy.duckdb").write_bytes(b"not a database")
    missing = _missing(data)
    assert {"Stock futures", "Index futures"} <= set(missing)
    assert all(d.startswith("could not be checked") for d in missing.values())
    assert "Stock options" not in missing and "Equity prices" not in missing
    assert "futures_bhavcopy.duckdb" in capsys.readouterr().out     # the reason is in the run's log


def test_daily_index_file(data):
    path = data / "market_data/nse/candles/1d" / f"{DAY}.duckdb"
    _db(path, f"DELETE FROM candles WHERE symbol = '{VIX}'")
    assert _missing(data) == {"Daily index prices": "no India VIX"}
    path.unlink()
    assert _missing(data) == {"Daily index prices": "no Nifty 50, Nifty Bank, India VIX"}


def test_span_file(data):
    (data / "span" / f"nse_fo_span_{DAY}.parquet").unlink()
    assert set(_missing(data)) == {"SPAN margin file"}


# --- 1-minute bars ------------------------------------------------------------

def _one_minute(data: Path) -> C.Check:
    return next(c for c in C.check_downloads(DAY, data) if c.store == "1-minute bars")


def _edit_bars(data: Path, statement: str, exchange: str = "nse") -> None:
    _db(data / "market_data" / exchange / "candles" / "1m" / f"{DAY}.duckdb", statement)


def test_names_whose_download_failed_are_listed(data):
    _edit_bars(data, f"DELETE FROM candles WHERE symbol IN ('{RELIANCE}', '{MRF}')")
    assert _one_minute(data).detail == "5 of 7 names, without MRF, RELIANCE"


def test_a_name_whose_bars_stop_early_counts_as_missing(data):
    _edit_bars(data, f"DELETE FROM candles WHERE symbol = '{RELIANCE}' AND timestamp > '{DAY} 14:00'")
    assert _one_minute(data).detail == "6 of 7 names, without RELIANCE"


def test_carried_forward_bars_without_trades_are_no_price(data):
    _edit_bars(data, f"UPDATE candles SET volume = 0 WHERE symbol = '{RELIANCE}' AND timestamp > '{DAY} 14:00'")
    assert _one_minute(data).detail == "6 of 7 names, without RELIANCE"


def test_indices_are_checked_too_and_sensex_in_its_own_folder(data):
    _edit_bars(data, f"DELETE FROM candles WHERE symbol = '{BANK}'")
    _edit_bars(data, "DELETE FROM candles", exchange="bse")
    assert _one_minute(data).detail == "5 of 7 names, without Nifty Bank, Sensex"


def test_no_file_for_the_day_means_no_name_at_all(data):
    for exchange in ("nse", "bse"):
        (data / "market_data" / exchange / "candles/1m" / f"{DAY}.duckdb").unlink()
    assert _one_minute(data) == C.Check("1-minute bars", False, "none of 7 names")


def test_a_missing_index_is_named_first_because_a_long_list_is_cut(data):
    """2026-12-21: Nifty 50 was the tenth of twelve names, and the message shows ten."""
    _edit_bars(data, f"DELETE FROM candles WHERE symbol IN ('{MRF}', '{NIFTY}')")
    assert _one_minute(data).detail == "5 of 7 names, without Nifty 50, MRF"


def test_a_long_list_of_names_is_cut(data):
    text = C._without([f"NAME{i:02}" for i in range(16)])
    assert text.count("NAME") == 10 and text.endswith("and 6 more")


def test_a_day_refetched_after_a_split_is_found_under_the_code_of_today(data):
    # 22 December fetched again on the 23rd: Upstox serves it under the new code only.
    _bars(data / "market_data/nse/candles/1m" / f"{BEFORE}.duckdb",
          {RELIANCE: 1.0, BOSCH: 1.0, MRF: 1.0, NIFTY: 1.0, BANK: 1.0, VIX: 1.0})
    _bars(data / "market_data/bse/candles/1m" / f"{BEFORE}.duckdb", {SENSEX: 1.0})
    checks = {c.store: c for c in C.check_downloads(BEFORE, data)}
    assert checks["1-minute bars"].ok


def test_a_day_held_under_both_codes_is_compared_on_the_price_basis_of_that_day(data):
    # After BOSCHLTD's 1:20 split Upstox served 22 December again, under the new code and divided.
    _bars(data / "market_data/nse/candles/1m" / f"{BEFORE}.duckdb",
          {RELIANCE: 1500.5, BOSCH_OLD: 3600.0, BOSCH: 180.0, MRF: 1.0, NIFTY: 1.0, BANK: 1.0, VIX: 1.0})
    _bars(data / "market_data/bse/candles/1m" / f"{BEFORE}.duckdb", {SENSEX: 1.0})
    checks = {c.store: c for c in C.check_downloads(BEFORE, data)}
    assert checks["1-minute bars"].ok and checks["1-minute bars"].note == ""


def test_the_names_come_from_the_newest_futures_day_when_todays_file_is_late(data):
    _db(data / "market_data/futures_bhavcopy.duckdb",
        f"DELETE FROM futures_bhavcopy WHERE trade_date = DATE '{DAY}'")
    assert _one_minute(data).ok


def test_bars_can_be_left_out(data):
    (data / "market_data/nse/candles/1m" / f"{DAY}.duckdb").unlink()
    assert all(c.ok for c in C.check_downloads(DAY, data, one_minute=False))


def test_a_last_price_that_is_not_the_official_close_is_a_note_not_a_failure(data):
    # MRF is outside F&O: its official close is an average, so it never equals the last trade.
    _edit_bars(data, f"UPDATE candles SET close = close - 1 WHERE symbol IN ('{RELIANCE}', '{NIFTY}') "
                     f"AND timestamp > '{DAY} 15:30'")
    check = _one_minute(data)
    assert check.ok
    assert check.note == "the last 1-minute price is not the official close for Nifty 50, 1 F&O stock"


# --- the message --------------------------------------------------------------

GOOD = [C.Check("Equity prices", True, "2,954 rows"),
        C.Check("1-minute bars", True, "238 of 238 names")]
SIGNALS = [C.Check("TS Basis Daily signals", True, "215 names")]
GAP = C.Check("1-minute bars", False, "222 of 238 names, without ABB, ACC")
NO_SIGNALS = [C.Check("TS Basis Daily signals", False, "nothing for this day, newest is 18 Dec")]
MONDAY = date(2026, 12, 21)


def test_message_of_a_good_night_lists_every_store():
    assert C.format_report(MONDAY, GOOD, SIGNALS) == (
        "DOWNLOAD OK: Mon 21 Dec 2026\n\n"
        "Equity prices: 2,954 rows\n"
        "1-minute bars: 238 of 238 names\n"
        "TS Basis Daily signals: 215 names")


def test_message_of_a_bad_night_starts_with_what_is_missing():
    text = C.format_report(MONDAY, [GOOD[0], GAP], NO_SIGNALS, failed=["refresh-strategies"])
    assert text == (
        "DOWNLOAD PROBLEM: Mon 21 Dec 2026\n\n"
        "Missing:\n"
        "- 1-minute bars: 222 of 238 names, without ABB, ACC\n"
        "- TS Basis Daily signals: nothing for this day, newest is 18 Dec\n"
        "Failed steps: refresh-strategies\n\n"
        "All in: Equity prices\n"
        "Downloads are tried again at the next 09:10 start.\n"
        "Signals are tried again in the next 22:00 run.")


def test_a_failed_step_alone_is_a_problem():
    text = C.format_report(MONDAY, GOOD, SIGNALS, failed=["fwd-returns-check"])
    assert text.startswith("DOWNLOAD PROBLEM: Mon 21 Dec 2026\n\nFailed steps: fwd-returns-check\n")


def test_notes_are_shown_on_a_good_night_too():
    noted = [C.Check("1-minute bars", True, "238 of 238 names", note="a note")]
    assert C.format_report(MONDAY, noted, SIGNALS).endswith("\n\nNote: a note")


def test_morning_message_says_what_was_filled_and_that_signals_are_built_at_night():
    text = C.format_report(MONDAY, GOOD, NO_SIGNALS, morning=True, filled=["1-minute bars"])
    assert text == (
        "MORNING DOWNLOAD OK: Mon 21 Dec 2026\n\n"
        "Filled now: 1-minute bars\n"
        "That day's signals are not built yet; the 22:00 run builds them.")


def test_morning_message_when_the_gap_is_still_there():
    text = C.format_report(MONDAY, [GOOD[0], GAP], NO_SIGNALS, morning=True)
    assert text.startswith("MORNING DOWNLOAD PROBLEM: Mon 21 Dec 2026\n\nMissing:\n- 1-minute bars: 222")
    assert "TS Basis Daily signals: nothing" not in text      # not the catch-up's job
