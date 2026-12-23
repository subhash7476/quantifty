"""F&O equity names in the per-day 1m store, and their continuous-session closes.

Since CAS (2026-08-03) the official close of an F&O (Category I) stock is the
closing-auction print, struck after continuous trading stops: at 15:15, with
futures trading on to 15:40, and from 2026-12-07 at 15:30, with futures to
15:45. The continuous-session close is the last traded 1m bar before the
cash_cat1 window ends, never the auction print that follows it.

Both helpers expect the futures store attached as `fut` and the equity store as `eq`.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import duckdb  # noqa: E402

from core.market.session_schedule import session_window  # noqa: E402

CANDLES_1M_DIR = ROOT / "data" / "market_data" / "nse" / "candles" / "1m"
UPSTOX_MASTER_DB = ROOT / "data" / "instruments" / "nse_fo_instruments.duckdb"


def _upstox_isins(master_db: Path, symbols: list[str], as_of: date = date.max) -> dict[str, str]:
    """{symbol: isin} for `symbols` from the EQ rows of the last Upstox master snapshot
    taken on or before `as_of`."""
    if not symbols or not Path(master_db).exists():
        return {}
    con = duckdb.connect(str(master_db), read_only=True)
    try:
        return dict(con.execute("""
            SELECT tradingsymbol, any_value(isin) FROM instruments
            WHERE instrument_type = 'EQ' AND isin IS NOT NULL
              AND snapshot_date = (SELECT MAX(snapshot_date) FROM instruments WHERE snapshot_date <= ?)
              AND tradingsymbol IN (SELECT UNNEST(?::VARCHAR[]))
            GROUP BY 1
        """, [as_of.isoformat(), symbols]).fetchall())
    finally:
        con.close()


def fo_equity_keys(con, on: date, master_db: Path = UPSTOX_MASTER_DB,
                   as_of: date | None = None) -> tuple[dict[str, str], list[str]]:
    """({underlying: 'NSE_EQ|<isin>'}, underlyings with no EQ ISIN) for FUTSTK names trading on `on`.

    The Upstox master snapshot in force on `on` comes first: a face-value split reissues
    the ISIN (BOSCHLTD, 2026-12-23), so sessions either side of it have different keys.
    Pass as_of=date.max for the ISIN trading now, the one a fetch must ask for.
    instrument_master fills in; it is refreshed only by build_universe.py, so a renamed
    symbol (ICICIPRULI -> ICICILIFE, 2026-10-23) falls back to the latest snapshot.
    """
    rows = con.execute("""
        SELECT DISTINCT f.underlying, im.isin
        FROM fut.futures_bhavcopy f
        LEFT JOIN eq.instrument_master im ON im.symbol = f.underlying AND im.series = 'EQ'
        WHERE f.inst_type = 'FUTSTK' AND f.trade_date = ?
    """, [on]).fetchall()
    isins = {u: isin for u, isin in rows if isin}
    isins.update(_upstox_isins(master_db, sorted({u for u, _ in rows}), as_of=as_of or on))
    isins.update(_upstox_isins(master_db, sorted({u for u, _ in rows} - set(isins))))
    keys = {u: f"NSE_EQ|{isin}" for u, isin in isins.items()}
    return keys, sorted({u for u, _ in rows} - set(keys))


def load_continuous_closes(con, dates, candles_dir: Path = CANDLES_1M_DIR,
                           master_db: Path = UPSTOX_MASTER_DB) -> None:
    """Temp table cont_close(trade_date, underlying, close, bars, day_open, day_high,
    day_low): last traded bar before the cash_cat1 close (15:15, or 15:30 from 2026-12-07).

    Prices are on the store's own basis: Upstox serves a day fetched after a split or
    bonus already adjusted. `day_open/high/low` cover every traded bar of the day, as the
    bhavcopy's do, so a caller can recover the ratio.

    `bars` counts every 1m row the name has that day, so a name present only as
    zero-volume bars is told apart from one the store never received.
    """
    con.execute("CREATE OR REPLACE TEMP TABLE cont_close "
                "(trade_date DATE, underlying VARCHAR, close DOUBLE, bars BIGINT, "
                "day_open DOUBLE, day_high DOUBLE, day_low DOUBLE)")
    for d in dates:
        path = candles_dir / f"{d}.duckdb"
        if not path.exists():
            continue
        keys, _ = fo_equity_keys(con, d, master_db)
        current, _ = fo_equity_keys(con, d, master_db, as_of=date.max)
        con.execute(f"ATTACH '{path}' AS m1 (READ_ONLY)")
        try:
            # A session fetched after a split is stored under the reissued ISIN only.
            stored = {s for (s,) in con.execute("SELECT DISTINCT symbol FROM m1.candles").fetchall()}
            keys = {u: k if k in stored else current[u] for u, k in keys.items()}
            con.execute("CREATE OR REPLACE TEMP TABLE fo_keys (underlying VARCHAR, symbol VARCHAR)")
            con.executemany("INSERT INTO fo_keys VALUES (?, ?)", list(keys.items()))
            con.execute("""
                INSERT INTO cont_close
                SELECT ?, k.underlying,
                       arg_max(c.close, c.timestamp) FILTER (WHERE c.volume > 0 AND CAST(c.timestamp AS TIME) < ?),
                       COUNT(*),
                       arg_min(c.open, c.timestamp) FILTER (WHERE c.volume > 0),
                       MAX(c.high) FILTER (WHERE c.volume > 0),
                       MIN(c.low) FILTER (WHERE c.volume > 0)
                FROM m1.candles c JOIN fo_keys k ON k.symbol = c.symbol
                GROUP BY k.underlying
            """, [d, session_window("cash_cat1", d)[1]])
        finally:
            con.execute("DETACH m1")
