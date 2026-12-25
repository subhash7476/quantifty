"""Does every nightly store hold the day? Read from the stores, not from exit codes.

A download step prints OK when its script ends without an error, also when the source had
nothing for the day: on 2026-09-28 the futures and stock-options files were not out yet and
the night ended with exit 0. `download_all_data.py` calls this after the downloads and again
at the end, and `format_report` is the Telegram message of the night.

Read-only. By hand:
  python scripts/ops/download_check.py                     # the newest day that should be in
  python scripts/ops/download_check.py --date 2026-12-21

Not covered: weekly and monthly signals, which have no entry for most days, and index options
(options_bhavcopy.duckdb), which the nightly job does not download.
"""
from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable, Optional, Sequence

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import duckdb  # noqa: E402

from core.market.session_schedule import session_window  # noqa: E402
from core.market.trading_calendar import is_session, previous_session  # noqa: E402
from core.scheduler.eod_decision import GRACE_HOUR  # noqa: E402
from core.scheduler.eod_telegram import truncate  # noqa: E402
from scripts.cas.fo_1m_coverage import fo_equity_keys, upstox_isins  # noqa: E402

DATA = ROOT / "data"

DAILY_INDICES = ("Nifty 50", "Nifty Bank", "India VIX")
ONE_MINUTE_INDICES = {
    "Nifty 50": "NSE_INDEX|Nifty 50",
    "Nifty Bank": "NSE_INDEX|Nifty Bank",
    "India VIX": "NSE_INDEX|India VIX",
    "Sensex": "BSE_INDEX|SENSEX",   # Options-Wall Sensex realized-vol; lands in bse/candles/1m/
}

# A name is in when it traded this close to the end of continuous trading.
LAST_TRADE_WITHIN = timedelta(minutes=15)
NAMES_SHOWN = 10


@dataclass(frozen=True)
class Check:
    store: str
    ok: bool
    detail: str       # what is in, or what is missing
    note: str = ""    # worth knowing, but nothing a new download would change


def expected_session(now: datetime) -> date:
    """The newest session whose files should be out: today's from GRACE_HOUR, else the last one.

    Windows starts a missed 22:00 run the next morning; that run is about the day before.
    """
    if now.hour >= GRACE_HOUR and is_session(now.date()):
        return now.date()
    return previous_session(now.date())


def _open(db: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(db), read_only=True)
    con.execute("SET memory_limit='500MB'")
    return con


def _rows(store: str, db: Path, table: str, day: date, column: str = "trade_date",
          where: str = "TRUE", unit: str = "rows") -> Check:
    """Rows for the day. Fewer than half of the last day held before it is a cut file: since 2023
    no store fell below 0.71 of it (stock options after an expiry; every other one 0.92 or more)."""
    con = _open(db)
    try:
        held = dict(con.execute(
            f"SELECT {column}, COUNT(*) FROM {table} WHERE {column} BETWEEN ? AND ? AND {where} GROUP BY 1",
            [day - timedelta(days=14), day]).fetchall())
        newest = con.execute(f"SELECT MAX({column}) FROM {table} WHERE {where}").fetchone()[0]
    finally:
        con.close()
    if day not in held:
        return Check(store, False, "nothing for this day, newest is "
                                   + (f"{newest.day} {newest:%b}" if newest else "none"))
    rows = held.pop(day)
    before = max(held, default=None)
    if before and rows < held[before] / 2:
        return Check(store, False, f"only {rows:,} {unit}, {held[before]:,} on {before.day} {before:%b}")
    return Check(store, True, f"{rows:,} {unit}")


def _index_closes(day: date, market: Path) -> dict[str, float]:
    path = market / "nse" / "candles" / "1d" / f"{day}.duckdb"
    if not path.exists():
        return {}
    con = _open(path)
    try:
        return dict(con.execute("SELECT symbol, close FROM candles WHERE close > 0").fetchall())
    finally:
        con.close()


def _index_prices(store: str, day: date, market: Path) -> Check:
    closes = _index_closes(day, market)
    absent = [name for name in DAILY_INDICES if f"NSE_INDEX|{name}" not in closes]
    return Check(store, not absent, f"no {', '.join(absent)}" if absent else ", ".join(DAILY_INDICES))


def _span(store: str, day: date, data: Path) -> Check:
    there = (data / "span" / f"nse_fo_span_{day}.parquet").exists()
    return Check(store, there, "in" if there else "no file for this day")


def _shares(day: date, data: Path) -> tuple[dict[str, list[str]], dict[str, float]]:
    """({name: store keys its bars may be under, that day's first}, {F&O name: official close}).

    The names are the ones the job asks for: every F&O stock, and the Nifty 200 as far as they
    traded, so a merged company leaves the check by itself. A split reissues the share code and
    Upstox then serves earlier days under the new one, so the code of that day and today's count.
    """
    market, master = data / "market_data", data / "instruments" / "nse_fo_instruments.duckdb"
    con = duckdb.connect()
    try:
        con.execute("SET memory_limit='500MB'")
        con.execute(f"ATTACH '{market / 'futures_bhavcopy.duckdb'}' AS fut (READ_ONLY)")
        con.execute(f"ATTACH '{market / 'equity_bhavcopy.duckdb'}' AS eq (READ_ONLY)")
        futures_day = con.execute(
            "SELECT MAX(trade_date) FROM fut.futures_bhavcopy WHERE inst_type = 'FUTSTK' AND trade_date <= ?",
            [day]).fetchone()[0]
        then, uncoded = fo_equity_keys(con, futures_day, master, as_of=day)
        now, _ = fo_equity_keys(con, futures_day, master, as_of=date.max)
        traded = {name for (name,) in con.execute(
            "SELECT DISTINCT symbol FROM eq.equity_bhavcopy WHERE trade_date = "
            "(SELECT MAX(trade_date) FROM eq.equity_bhavcopy WHERE trade_date <= ?)", [day]).fetchall()}
        closes = dict(con.execute(
            "SELECT symbol, close FROM eq.equity_bhavcopy WHERE trade_date = ? AND series = 'EQ'",
            [day]).fetchall())
    finally:
        con.close()
    names = {n: [keys[n] for keys in (then, now) if n in keys] for n in {*then, *now, *uncoded}}
    fo_closes = {n: closes[n] for n in names if n in closes}

    with open(market / "universe_raw" / "nifty200_current.csv", newline="", encoding="utf-8") as f:
        listed = {row["Symbol"]: row["ISIN Code"] for row in csv.DictReader(f)}
    codes = (upstox_isins(master, list(listed), as_of=day), upstox_isins(master, list(listed)), listed)
    for name in (listed.keys() & traded) - names.keys():
        names[name] = [f"NSE_EQ|{isins[name]}" for isins in codes if name in isins]
    return names, fo_closes


def _last_prices(path: Path, end: time) -> dict[str, float]:
    """{key: price of the day's last bar} for the keys that traded shortly before `end`.

    An index has volume 0 on every bar, so there every bar counts as traded.
    """
    if not path.exists():
        return {}
    con = _open(path)
    try:
        return dict(con.execute("""
            SELECT symbol, arg_max(close, timestamp) FROM candles GROUP BY symbol
            HAVING bool_or((volume > 0 OR symbol LIKE '%INDEX|%') AND CAST(timestamp AS TIME) >= ?
                           AND CAST(timestamp AS TIME) < ?)
        """, [(datetime.combine(date.min, end) - LAST_TRADE_WITHIN).time(), end]).fetchall())
    finally:
        con.close()


def _without(names: list[str]) -> str:
    more = len(names) - NAMES_SHOWN
    return ", ".join(names[:NAMES_SHOWN]) + (f" and {more} more" if more > 0 else "")


def _closing_note(prices: dict[str, float], fo_closes: dict[str, float], day: date, market: Path) -> str:
    """Which names lack the closing print (2026-12-08: every stock). No later download brought
    one back, so this is a note. Outside F&O the official close is an average of the last half
    hour and never the last trade."""
    daily = _index_closes(day, market)
    official = {**fo_closes, **{n: daily[k] for n in DAILY_INDICES[:2]
                                if (k := ONE_MINUTE_INDICES[n]) in daily}}
    off = [n for n, close in official.items() if n in prices and round(prices[n] - close, 2)]
    who = [n for n in DAILY_INDICES if n in off]
    if stocks := len(off) - len(who):
        who.append(f"{stocks} F&O stock{'s' if stocks > 1 else ''}")
    return f"the last 1-minute price is not the official close for {', '.join(who)}" if who else ""


def _one_minute(store: str, day: date, data: Path) -> Check:
    market = data / "market_data"
    end = session_window("cash_cat1", day)[1]
    names, fo_closes = _shares(day, data)
    names.update({name: [key] for name, key in ONE_MINUTE_INDICES.items()})
    last = {key: price for exchange in ("nse", "bse")
            for key, price in _last_prices(market / exchange / "candles" / "1m" / f"{day}.duckdb", end).items()}
    held = {name: [last[key] for key in keys if key in last] for name, keys in names.items()}
    prices = {name: found[0] for name, found in held.items() if found}
    if not prices:
        return Check(store, False, f"none of {len(names)} names")
    missing = sorted(names.keys() - prices.keys(), key=lambda name: (name not in ONE_MINUTE_INDICES, name))
    detail = f"{len(prices)} of {len(names)} names"
    return Check(store, not missing, f"{detail}, without {_without(missing)}" if missing else detail,
                 _closing_note(prices, fo_closes, day, market))


def _look(store: str, check: Callable[..., Check], *args, **kwargs) -> Check:
    try:
        return check(store, *args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - reported as a problem; the builds must still run
        print(f"  [check] {store}: {type(exc).__name__}: {exc}")
        return Check(store, False, f"could not be checked ({type(exc).__name__})")


def check_downloads(day: date, data: Path = DATA, one_minute: bool = True) -> list[Check]:
    market = data / "market_data"
    equity, futures = market / "equity_bhavcopy.duckdb", market / "futures_bhavcopy.duckdb"
    options = market / "stock_options_bhavcopy.duckdb"
    vix = data / "nifty_shield" / "vix_history.duckdb"
    return [
        _look("Equity prices", _rows, equity, "equity_bhavcopy", day),
        _look("Delivery percentages", _rows, equity, "equity_bhavcopy", day, where="deliv_pct IS NOT NULL"),
        _look("Stock futures", _rows, futures, "futures_bhavcopy", day, where="inst_type = 'FUTSTK'"),
        _look("Index futures", _rows, futures, "futures_bhavcopy", day, where="inst_type = 'FUTIDX'"),
        _look("Stock options", _rows, options, "stock_options_bhavcopy", day),
        _look("Daily index prices", _index_prices, day, market),
        _look("VIX history", _rows, vix, "vix_history", day, column="session_date", unit="value"),
        *([_look("1-minute bars", _one_minute, day, data)] if one_minute else []),
        _look("SPAN margin file", _span, day, data),
    ]


def check_builds(day: date, data: Path = DATA) -> list[Check]:
    """The one build with an entry for every session; a failed weekly or monthly one is named
    as a failed step."""
    facts = data / "signal_engine" / "ts_basis_daily" / "ts_facts.duckdb"
    return [_look("TS Basis Daily signals", _rows, facts, "carry_facts", day,
                  column="formation_date", unit="names")]


def is_complete(downloads: list[Check], builds: list[Check], failed: Sequence[str], morning: bool) -> bool:
    """The morning catch-up only downloads, so signals still to be built are not its failure."""
    return not failed and all(c.ok for c in (downloads if morning else [*downloads, *builds]))


def format_report(day: date, downloads: list[Check], builds: list[Check], failed: Sequence[str] = (),
                  morning: bool = False, filled: Sequence[str] = ()) -> str:
    """The Telegram message, plain text: first what is wrong, then the rest."""
    ok = is_complete(downloads, builds, failed, morning)
    missing = [c for c in (downloads if morning else [*downloads, *builds]) if not c.ok]
    held = [c for c in [*downloads, *builds] if c.ok]

    title = (f"{'MORNING ' if morning else ''}DOWNLOAD {'OK' if ok else 'PROBLEM'}: "
             f"{day:%a} {day.day} {day:%b %Y}")
    trouble = ["Missing:", *(f"- {c.store}: {c.detail}" for c in missing)] if missing else []
    if failed:
        trouble.append(f"Failed steps: {', '.join(failed)}")

    rest = [f"Filled now: {', '.join(filled)}"] if filled else []
    if not ok:
        rest.append(f"All in: {', '.join(c.store for c in held) or 'nothing'}")
    elif not morning:
        rest += [f"{c.store}: {c.detail}" for c in held]
    if any(not c.ok for c in downloads):
        rest.append(f"Downloads are tried again {'in the 22:00 run' if morning else 'at the next 09:10 start'}.")
    if any(not c.ok for c in builds):
        rest.append("That day's signals are not built yet; the 22:00 run builds them." if morning
                    else "Signals are tried again in the next 22:00 run.")

    notes = [f"Note: {c.note}" for c in downloads if c.note]
    return truncate("\n\n".join("\n".join(block) for block in ([title], trouble, rest, notes) if block))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Does every nightly store hold the day? Read-only.")
    parser.add_argument("--date", type=date.fromisoformat,
                        help="session to check (default: the newest one whose files should be out)")
    day = parser.parse_args(argv).date or expected_session(datetime.now())
    downloads, builds = check_downloads(day), check_builds(day)
    print(format_report(day, downloads, builds))
    return 0 if is_complete(downloads, builds, (), morning=False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
