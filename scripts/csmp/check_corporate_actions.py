"""Do the corporate-action records keep up with the price store? Exit 1 if not.

`equity_bhavcopy_adjusted` is only as good as `adjustment_factors`. When the raw archive
stopped at 2026-09-12 the ingest kept reporting OK, the view passed later splits and
bonuses through unadjusted, and the strategy builds stored the false returns.

Three tests fail the check:
  stale       the CF-CA archive ends before the last session in the store
  not loaded  a split or bonus in the archive is not in `adjustment_factors` (the load halted)
  blocking    an F&O name opened at under 0.7x or over 1.5x its last close and no factor
              explains it. The open, not the close: a stock can lose a third of its value
              during a session (POLICYBZR, 2026-09-24), but does not open there.

Reported without failing: demergers and the like, for which the feed gives no ratio; moves listed
in the ingest's SCOPE_EXCLUSIONS (add one there to acknowledge it); moves of names outside F&O
(mostly ETF unit splits, which this feed does not carry); and F&O names the adjusted view drops
because `symbol_entity_intervals` predates them.

A bonus of 1:3 or smaller moves the open too little for the price test. Only an up-to-date
and loaded archive covers those.

Usage:
    python scripts/csmp/check_corporate_actions.py [--since YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.csmp.download_corporate_actions import archived_ranges  # noqa: E402
from scripts.csmp.ingest_corporate_actions import (  # noqa: E402
    EVIDENCE_MAX_GAP_DAYS, EVIDENCE_TOLERANCE, build_rename_backmap, parse_nse_cf_ca, resolve_symbol_at_ex_date)

EQ_DB = ROOT / "data" / "market_data" / "equity_bhavcopy.duckdb"
FUT_DB = ROOT / "data" / "market_data" / "futures_bhavcopy.duckdb"
RAW_DIR = ROOT / "data" / "market_data" / "corporate_actions_raw"

LOOKBACK_DAYS = 365
OPEN_LO, OPEN_HI = 0.7, 1.5
MIN_PRICE = 5.0     # below this the tick size alone makes such ratios
# Actions that move the price and carry no ratio in this feed. A split or bonus is never
# here, so one the parser could not read stays blocking.
NO_RATIO = re.compile(r"(?i)DEMERG|SPIN|ARRANGEMENT|AMALGAM|CAPITAL\s+REDUCTION|\bRIGHTS\b")


class Gap(NamedTuple):
    symbol: str
    trade_date: date
    prev_date: date
    prev_close: float
    open_ratio: float


class Result(NamedTuple):
    covered_to: date
    last_session: date
    not_loaded: list[tuple[str, date, str]]
    blocking: list[Gap]
    no_factor: list[Gap]
    other: list[Gap]
    not_in_view: list[str]

    @property
    def is_stale(self) -> bool:
        return self.covered_to < self.last_session


def _unexplained_gaps(con, since: date) -> list[Gap]:
    return [Gap(*r) for r in con.execute(f"""
        WITH px AS (
            SELECT symbol, trade_date, open, close FROM equity_bhavcopy
            WHERE series IN ('EQ', 'BE') AND trade_date >= ?::DATE - {EVIDENCE_MAX_GAP_DAYS}
            QUALIFY ROW_NUMBER() OVER (PARTITION BY symbol, trade_date
                ORDER BY CASE series WHEN 'EQ' THEN 0 ELSE 1 END) = 1
        ),
        moves AS (
            SELECT symbol, trade_date, LAG(trade_date) OVER w AS prev_date,
                   LAG(close) OVER w AS prev_close, open / LAG(close) OVER w AS r
            FROM px WINDOW w AS (PARTITION BY symbol ORDER BY trade_date)
        ),
        factors AS (
            SELECT symbol, ex_date, EXP(SUM(LN(factor))) AS f
            FROM adjustment_factors GROUP BY symbol, ex_date
        )
        SELECT m.symbol, m.trade_date, m.prev_date, m.prev_close, m.r FROM moves m
        WHERE m.trade_date >= ? AND m.trade_date - m.prev_date <= {EVIDENCE_MAX_GAP_DAYS}
          AND m.prev_close >= {MIN_PRICE} AND (m.r < {OPEN_LO} OR m.r > {OPEN_HI})
          AND m.symbol NOT LIKE '%-RE%'     -- rights entitlements
          AND NOT EXISTS (SELECT 1 FROM factors f WHERE f.symbol = m.symbol
                          AND f.ex_date > m.prev_date AND f.ex_date <= m.trade_date
                          AND ABS(f.f - m.r) / m.r <= {EVIDENCE_TOLERANCE})
        ORDER BY m.trade_date, m.symbol
    """, [since, since]).fetchall()]


def _listed_without_ratio(con, raw_dir: Path, since: date) -> set[tuple[str, date]]:
    """(symbol in force, ex-date) of the listed actions that carry no ratio."""
    back, traded, out = build_rename_backmap(con), {}, set()
    for _, end, path in archived_ranges(raw_dir):
        if end < since:
            continue
        for row in csv.DictReader(io.StringIO(path.read_bytes().decode("utf-8-sig"))):
            if not NO_RATIO.search(row["PURPOSE"]):
                continue
            try:
                ex_date = datetime.strptime(row["EX-DATE"].strip(), "%d-%b-%Y").date()
            except ValueError:      # "-": no ex-date announced yet
                continue
            out.add((resolve_symbol_at_ex_date(con, row["SYMBOL"].strip().upper(), ex_date, back, traded), ex_date))
    return out


def _listed_not_loaded(con, raw_dir: Path, since: date) -> list[tuple[str, date, str]]:
    """Splits and bonuses the archive lists that the table lacks, or holds at another ratio."""
    back, traded, listed = build_rename_backmap(con), {}, {}
    for f in parse_nse_cf_ca(raw_dir)[1]:
        if f["ex_date"] >= since:
            symbol = resolve_symbol_at_ex_date(con, f["symbol"], f["ex_date"], back, traded)
            listed.setdefault((symbol, f["ex_date"], f["action_type"]), f["factor"])   # first wins, as in the load
    loaded = {(s, d, t): x for s, d, t, x in con.execute(
        "SELECT symbol, ex_date, action_type, factor FROM adjustment_factors WHERE ex_date >= ?", [since]).fetchall()}
    return sorted(k for k, x in listed.items() if abs(loaded.get(k, 0.0) - x) > 1e-9)


def check(eq_db: Path, fut_db: Path, raw_dir: Path, since: date) -> Result:
    ranges = archived_ranges(raw_dir)
    if not ranges:
        raise FileNotFoundError(f"no CF-CA file in {raw_dir}")
    con = duckdb.connect(str(eq_db), read_only=True)
    try:
        con.execute("SET memory_limit='1GB'")
        con.execute(f"ATTACH '{fut_db}' AS fut (READ_ONLY)")
        last_session = con.execute("SELECT MAX(trade_date) FROM equity_bhavcopy").fetchone()[0]
        fo_names = {r[0] for r in con.execute(
            "SELECT DISTINCT underlying FROM fut.futures_bhavcopy "
            "WHERE inst_type = 'FUTSTK' AND trade_date >= ?", [since]).fetchall()}
        not_in_view = [r[0] for r in con.execute("""
            SELECT DISTINCT f.underlying FROM fut.futures_bhavcopy f
            JOIN equity_bhavcopy e ON e.symbol = f.underlying AND e.trade_date = f.trade_date
            WHERE f.inst_type = 'FUTSTK' AND f.trade_date >= ?
              AND NOT EXISTS (SELECT 1 FROM symbol_entity_intervals i WHERE i.symbol = f.underlying
                              AND f.trade_date >= i.valid_from AND f.trade_date < i.valid_to)
            ORDER BY 1""", [since]).fetchall()]
        not_loaded = _listed_not_loaded(con, raw_dir, since)
        gaps = _unexplained_gaps(con, since)
        listed = _listed_without_ratio(con, raw_dir, since) if gaps else set()
        listed |= set(con.execute("SELECT symbol, move_date FROM ca_scope_exclusions").fetchall())
    finally:
        con.close()

    no_factor = [g for g in gaps if any(s == g.symbol and g.prev_date < d <= g.trade_date for s, d in listed)]
    rest = [g for g in gaps if g not in no_factor]
    return Result(max(to for _, to, _ in ranges), last_session, not_loaded,
                  [g for g in rest if g.symbol in fo_names], no_factor,
                  [g for g in rest if g.symbol not in fo_names], not_in_view)


def report(r: Result) -> int:
    print(f"CF-CA archive covers to {r.covered_to}; last session in the store {r.last_session}"
          + (" — STALE" if r.is_stale else ""))
    print(f"Listed splits and bonuses not in adjustment_factors: {len(r.not_loaded)}")
    for symbol, ex_date, action in r.not_loaded:
        print(f"    {symbol:<12} {ex_date}  {action}")
    for title, gaps in (("BLOCKING: F&O names repriced with no matching factor", r.blocking),
                        ("Listed without a ratio or acknowledged, left unadjusted", r.no_factor),
                        ("Other names repriced with no matching factor", r.other)):
        print(f"{title}: {len(gaps)}")
        for g in gaps:
            print(f"    {g.symbol:<12} {g.trade_date}  open = {g.open_ratio:.4f} x close of {g.prev_date} "
                  f"({g.prev_close:,.2f})")
    print(f"F&O names missing from the adjusted view (rebuild with build_universe.py): "
          f"{', '.join(r.not_in_view) or 'none'}")
    failed = r.is_stale or bool(r.not_loaded) or bool(r.blocking)
    print("FAILED: the corporate-action records are behind the price store" if failed else "OK")
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", type=date.fromisoformat, default=date.today() - timedelta(days=LOOKBACK_DAYS))
    return report(check(EQ_DB, FUT_DB, RAW_DIR, ap.parse_args().since))


if __name__ == "__main__":
    raise SystemExit(main())
