"""Populate `is_synthetic` for CAS auction-window carry-forward bars.

Since 2026-08-03 the Upstox feed keeps broadcasting a stale LTP (with
last-traded-quantity 0) through the closing auction for Category I stocks:
15:15-15:35 until 2026-12-04, 15:30-15:40 from 2026-12-07.
DBTickAggregator faithfully bars those ticks, producing O=H=L=C, volume=0 rows
that look exactly like real data. The `is_synthetic` column already exists in
the per-day store and was uniformly FALSE — the flag was lying, not missing.

A bar is synthetic when, on a post-CAS session for a Category I symbol, it sits
in the auction window with zero volume, zero range, and a close identical to the
close of the minute before the window (15:14, or 15:29 from 2026-12-07). The
auction print itself carries the whole auction volume and is never marked.

EQUITIES ONLY. The predicate discriminates on volume == 0, and NSE_INDEX symbols
carry volume 0 on every bar of every session — applying it to an index would mark
that index's real closing value as fabricated (Nifty 50's 24614.90 on 2026-08-04
sits at 15:29 as a flat, zero-volume bar).

Copy-first: --apply snapshots each file before mutating it.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import date
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.market.session_schedule import CAS_EFFECTIVE, session_window  # noqa: E402
NATIVE_1M_DIR = ROOT / "data" / "market_data" / "nse" / "candles" / "1m"
CATEGORY_DB = ROOT / "data" / "cas" / "cas_category.duckdb"
MASTER_DB = ROOT / "data" / "instruments" / "nse_fo_instruments.duckdb"

CAS_MARKABLE_PREFIX = "NSE_EQ|"

# The 15:14 close per symbol is materialised into a temp table first. A
# correlated subquery against the UPDATE's own target table is ambiguous in
# DuckDB; a join against a precomputed anchor is unambiguous and faster.
_ANCHOR_SQL = """
CREATE TEMP TABLE anchor AS
SELECT symbol, close AS anchor_close FROM candles
WHERE hour(timestamp) * 60 + minute(timestamp) = ?
"""

_MARK_SQL = """
UPDATE candles SET is_synthetic = TRUE
WHERE symbol IN (SELECT symbol FROM cat1)
  AND volume = 0
  AND open = high AND high = low AND low = close
  AND (hour(timestamp) * 60 + minute(timestamp)) >= ?
  AND (hour(timestamp) * 60 + minute(timestamp)) < ?
  AND close IN (
      SELECT anchor_close FROM anchor WHERE anchor.symbol = candles.symbol
  )
"""


def mark_file(path: Path, session: date, cat1_symbols: set) -> int:
    """Flag carry-forward bars in one per-day file. Returns rows flagged.

    EQUITIES ONLY — index symbols are filtered out here even if a caller
    passes them in.
    """
    if session < CAS_EFFECTIVE:
        return 0
    cat1_symbols = {s for s in cat1_symbols if s.startswith(CAS_MARKABLE_PREFIX)}
    auction = session_window("cash_auction", session)
    if auction is None or not cat1_symbols:
        return 0

    start_min = auction[0].hour * 60 + auction[0].minute
    end_min = auction[1].hour * 60 + auction[1].minute
    last_continuous_min = start_min - 1

    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE TEMP TABLE cat1 (symbol VARCHAR)")
        con.executemany("INSERT INTO cat1 VALUES (?)", [(s,) for s in cat1_symbols])
        con.execute(_ANCHOR_SQL, [last_continuous_min])
        before = con.execute(
            "SELECT count(*) FROM candles WHERE is_synthetic"
        ).fetchone()[0]
        con.execute(_MARK_SQL, [start_min, end_min])
        after = con.execute(
            "SELECT count(*) FROM candles WHERE is_synthetic"
        ).fetchone()[0]
    finally:
        con.close()
    return after - before


def cat1_isin_symbols(session: date) -> set:
    """Category I membership on `session`, as NSE_EQ|<isin> store symbols."""
    master = duckdb.connect(str(MASTER_DB), read_only=True)
    try:
        # EQ rows only: MOTHERSON and CHOLAFIN also list a debt (D1) ISIN
        # under the same ticker, and the dict keeps whichever row comes last.
        ticker_to_isin = dict(
            master.execute(
                "SELECT DISTINCT tradingsymbol, isin FROM instruments "
                "WHERE instrument_type = 'EQ' AND isin IS NOT NULL AND isin <> ''"
            ).fetchall()
        )
    finally:
        master.close()

    cat = duckdb.connect(str(CATEGORY_DB), read_only=True)
    try:
        tickers = {
            r[0]
            for r in cat.execute(
                "SELECT symbol FROM cas_category "
                "WHERE effective_from <= ? AND effective_to >= ?",
                [session, session],
            ).fetchall()
        }
    finally:
        cat.close()

    isins = {
        isin
        for ticker, isin in ticker_to_isin.items()
        if ticker.replace("-EQ", "") in tickers
    }
    # A Cat-I ticker the master does not know (a rename it has not caught up
    # with, say) would leave that name's bars unmarked without any error.
    unmapped = tickers - {t.replace("-EQ", "") for t in ticker_to_isin}
    if unmapped:
        raise RuntimeError(
            f"Cat-I tickers on {session} have no ISIN in {MASTER_DB.name}: "
            f"{sorted(unmapped)}")
    return {f"{CAS_MARKABLE_PREFIX}{i}" for i in isins}


def run(apply: bool, since: date | None = None) -> dict:
    """Mark every post-CAS session, or only those on/after `since`.

    `since` exists so a newly-ingested tail can be marked without re-entering
    files that were marked in an earlier run.
    """
    floor = CAS_EFFECTIVE if since is None else max(CAS_EFFECTIVE, since)
    total = 0
    touched = 0
    unmarked = []
    for path in sorted(NATIVE_1M_DIR.glob("*.duckdb")):
        session = date.fromisoformat(path.stem)
        if session < floor:
            continue
        symbols = cat1_isin_symbols(session)
        if not symbols:
            raise RuntimeError(
                f"no Cat-I symbols resolved for {session} — build the category "
                f"table first (scripts/cas/build_cas_category.py)")
        if apply:
            # An existing snapshot is never overwritten: its whole value is
            # that it predates the FIRST mark. A re-run (after a backfill
            # re-ingests a marked session, say) would otherwise replace the
            # pre-mark baseline with an already-marked copy, and the original
            # state would be unrecoverable.
            snapshot = path.with_suffix(".duckdb.pre_cas_mark")
            if not snapshot.exists():
                shutil.copy2(path, snapshot)
            total += mark_file(path, session, symbols)
            # mark_file() returns a delta, which is 0 for an already-marked
            # file and for one nothing matched alike, so assert the total, but
            # only where the auction window holds a zero-volume equity bar: a
            # session without one has nothing to mark. That is not the
            # revised era's norm. From 2026-12-07 Category I names trade to
            # 15:29, carry flat zero-volume bars from 15:30, and print the
            # auction at 15:38/39.
            auction = session_window("cash_auction", session)
            if (auction is not None and _synthetic_count(path) == 0
                    and _zero_volume_auction_bars(path, auction) > 0):
                unmarked.append(session.isoformat())
        touched += 1
    if unmarked:
        raise RuntimeError(f"no carry-forward bars marked on {unmarked}")
    return {"sessions": touched, "bars_flagged": total}


def _zero_volume_auction_bars(path: Path, auction) -> int:
    start, end = (t.hour * 60 + t.minute for t in auction)
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute(
            "SELECT count(*) FROM candles WHERE symbol LIKE ? AND volume = 0 "
            "AND hour(timestamp) * 60 + minute(timestamp) >= ? "
            "AND hour(timestamp) * 60 + minute(timestamp) < ?",
            [f"{CAS_MARKABLE_PREFIX}%", start, end]).fetchone()[0]
    finally:
        con.close()


def _synthetic_count(path: Path) -> int:
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute("SELECT count(*) FROM candles WHERE is_synthetic").fetchone()[0]
    finally:
        con.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="mutate the store (snapshots each file first)")
    parser.add_argument("--since", type=date.fromisoformat, default=None,
                        help="only sessions on/after this date (default: all post-CAS)")
    args = parser.parse_args()
    print(run(args.apply, args.since))
