"""Find, and with --apply rewrite, stored forward returns that miss a corporate action.

The strategy builds fill `fwd_ret_1m` once, from `equity_bhavcopy_adjusted`, and never revisit
it. When an action reaches `adjustment_factors` after its formation was filled, the view is
right from then on and the stored return stays wrong.

A row is taken only if a corporate action lies between its formation and the next one (the
view scales the two dates differently) and its stored return differs from the view's. Any
other difference has another cause and is left alone, as are NULLs: the builds own those.

Run order: load the records first (`download_corporate_actions.py --refresh`, then
`ingest_corporate_actions.py`), then this. `download_all_data.py` runs the dry run after
every refresh, so a late record fails the nightly job until the rows are repaired.

Usage:
    python scripts/signal_engine/repair_forward_returns.py                # dry run, exit 1 if any
    python scripts/signal_engine/repair_forward_returns.py --apply        # copies each store first
    python scripts/signal_engine/repair_forward_returns.py --since 2026-09-12
"""
from __future__ import annotations

import argparse
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
EQ_DB = ROOT / "data" / "market_data" / "equity_bhavcopy.duckdb"
SIG = ROOT / "data" / "signal_engine"
BASELINES = ROOT / "data" / "_baselines"
CARRY_M = SIG / "carry" / "signals.duckdb"
CARRY_W = SIG / "carry" / "weekly_signals.duckdb"
DAILY = SIG / "ts_basis_daily" / "ts_signals.duckdb"
# label -> (store, store whose formation dates its returns are measured between)
STORES = {
    "carry-monthly": (CARRY_M, CARRY_M),
    "carry-weekly": (CARRY_W, CARRY_W),
    "ts-basis": (SIG / "ts_basis" / "ts_signals.duckdb", CARRY_W),
    "ts-basis-daily": (DAILY, DAILY),
}
# The frozen TRAIN / HOLDOUT / SEALED panels end long before this window.
LOOKBACK_DAYS = 120
TOLERANCE = 1e-9


def _load_prices(con, since: date) -> None:
    con.execute("SET memory_limit='1GB'")   # the adjusted view must spill, not fail (2026-09-29)
    con.execute(f"ATTACH '{EQ_DB}' AS eq (READ_ONLY)")
    con.execute("""
        CREATE TEMP TABLE px AS
        SELECT a.symbol, a.trade_date, a.close, a.close / r.close AS scale
        FROM eq.equity_bhavcopy_adjusted a
        JOIN eq.equity_bhavcopy r USING (symbol, trade_date, series)
        WHERE a.series = 'EQ' AND a.trade_date >= ? AND a.close > 0
    """, [since])


def wrong_rows(con, db: Path, link_db: Path, since: date) -> list[tuple]:
    """(formation_date, underlying, next_date, stored, correct) for each row to rewrite."""
    con.execute(f"ATTACH '{db}' AS s (READ_ONLY)")
    if link_db != db:
        con.execute(f"ATTACH '{link_db}' AS l (READ_ONLY)")
    try:
        return con.execute(f"""
            WITH links AS (
                SELECT formation_date, LEAD(formation_date) OVER (ORDER BY formation_date) AS nxt
                FROM (SELECT DISTINCT formation_date FROM {'s' if link_db == db else 'l'}.signals)
            )
            SELECT g.formation_date, g.underlying, k.nxt, g.fwd_ret_1m, b.close / a.close - 1
            FROM s.signals g
            JOIN links k USING (formation_date)
            JOIN px a ON a.symbol = g.underlying AND a.trade_date = g.formation_date
            JOIN px b ON b.symbol = g.underlying AND b.trade_date = k.nxt
            WHERE g.formation_date >= ? AND g.fwd_ret_1m IS NOT NULL
              AND ABS(a.scale / b.scale - 1) > {TOLERANCE}
              AND ABS(g.fwd_ret_1m - (b.close / a.close - 1)) > {TOLERANCE}
            ORDER BY 1, 2
        """, [since]).fetchall()
    finally:
        con.execute("DETACH s")
        if link_db != db:
            con.execute("DETACH l")


def _rewrite(label: str, db: Path, rows: list[tuple], baseline_dir: Path) -> None:
    baseline_dir.mkdir(parents=True, exist_ok=True)
    copy = baseline_dir / f"{label}_{db.name}"
    shutil.copy2(db, copy)
    if copy.stat().st_size != db.stat().st_size:
        raise RuntimeError(f"baseline copy of {db} is incomplete: {copy}")
    con = duckdb.connect(str(db))
    try:
        con.execute("BEGIN")
        for formation, name, _, _, correct in rows:
            n = con.execute("UPDATE signals SET fwd_ret_1m = ? WHERE formation_date = ? AND underlying = ?",
                            [correct, formation, name]).fetchone()[0]
            if n != 1:
                raise RuntimeError(f"{label}: {formation} {name} matched {n} rows — nothing written")
        con.execute("COMMIT")
    finally:
        con.close()
    print(f"  [{label}] rewrote {len(rows)} rows; baseline {copy}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="rewrite the rows (each store is copied first)")
    ap.add_argument("--since", type=date.fromisoformat, default=date.today() - timedelta(days=LOOKBACK_DAYS))
    a = ap.parse_args(argv)

    con = duckdb.connect()
    try:
        _load_prices(con, a.since)
        found = {label: wrong_rows(con, db, links, a.since) for label, (db, links) in STORES.items()}
    finally:
        con.close()

    for label, rows in found.items():
        print(f"  [{label}] {len(rows)} forward returns miss a corporate action (formations since {a.since})")
        for formation, name, nxt, stored, correct in rows:
            print(f"      {formation} -> {nxt}  {name:<12} stored {stored:+.4%}  correct {correct:+.4%}")
    if not any(found.values()):
        return 0
    if not a.apply:
        print("  Nothing written. Rewrite with: python scripts/signal_engine/repair_forward_returns.py --apply")
        return 1
    baseline_dir = BASELINES / f"fwd_ret_ca_{datetime.now():%Y%m%d_%H%M%S}"
    for label, rows in found.items():
        if rows:
            _rewrite(label, STORES[label][0], rows, baseline_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
