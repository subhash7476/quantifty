"""Download all NSE bhavcopy data required for strategies.

Fetches from NSE public archives. By default runs INCREMENTALLY: each bhavcopy
ingest is started at (latest date already stored − LOOKBACK_DAYS), so a daily
run only visits the last few sessions instead of walking every date since 2016.
The lookback re-checks a small trailing window so a late-published or revised
bhavcopy, or a previously failed partial run, self-heals.

Use --full to force full-history ingest (first-time bootstrap, or to re-probe
stale trading-calendar days — see the unresolved-days notice below).

Usage:
  python scripts/download_all_data.py               # incremental download + build + refresh
  python scripts/download_all_data.py --full        # full-history download (bootstrap / repair)
  python scripts/download_all_data.py --download-only
  python scripts/download_all_data.py --build-only
  python scripts/download_all_data.py --lookback 3  # override trailing re-check window
  python scripts/download_all_data.py --skip-1m     # skip 1m candle refresh (no Upstox token needed)

Pipeline:
  1. Equity bhavcopy     → data/market_data/equity_bhavcopy.duckdb
  2. Futures bhavcopy    → data/market_data/futures_bhavcopy.duckdb
  3. Index history (1d)  → data/market_data/nse/candles/1d/{date}.duckdb
  3b. India VIX history  → data/nifty_shield/vix_history.duckdb (NiftyShield vix_pctile)
  4. Corporate actions   → fetch NSE's list, equity_bhavcopy.duckdb (adds adjusted view), staleness check
  5. Stock options       → data/market_data/stock_options_bhavcopy.duckdb
  6. 1m candles (Nifty200 + F&O stocks + Nifty/BankNifty/IndiaVIX/Sensex) → data/market_data/nse/candles/1m/{date}.duckdb (via fetch_upstox_historical.py)
  6b. CAS marks          → rebuild data/cas/cas_category.duckdb, re-mark is_synthetic on the re-fetched sessions
  7. Build Nifty 50 DB   → data/signal_engine/carry/nifty50.duckdb
  8. Build continuous    → data/signal_engine/trend/continuous.duckdb
  9. Refresh strategies  → carry + ts_basis + ts_basis_daily signals, then a dry-run check of their forward returns
"""
from __future__ import annotations

import csv
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.ops import pidfile

SCRIPTS = ROOT / "scripts"
DATA = ROOT / "data" / "market_data"

# Single-instance lock. Two pipelines running at once (the orchestrator's
# start-of-session catch-up overlapping the EOD chain, or a hand-run overlapping
# either) ingest the same trailing window into the same DuckDB stores
# concurrently and compete for the same Upstox rate limit.
RUN_LOCK = ROOT / "data" / "ops" / "download_all_data.pid"

LOOKBACK_DAYS = 7  # trailing window re-checked each incremental run (self-heals gaps)

EQUITY_DB = DATA / "equity_bhavcopy.duckdb"
FUTURES_DB = DATA / "futures_bhavcopy.duckdb"
STOCK_OPT_DB = DATA / "stock_options_bhavcopy.duckdb"
INDEX_1D_DIR = DATA / "nse" / "candles" / "1d"
CANDLES_1M_DIR = DATA / "nse" / "candles" / "1m"
NIFTY200_CSV = DATA / "universe_raw" / "nifty200_current.csv"

ONE_MIN_INDICES = [
    "NSE_INDEX|Nifty 50",
    "NSE_INDEX|Nifty Bank",
    "NSE_INDEX|India VIX",
    "BSE_INDEX|SENSEX",   # Options-Wall Sensex realized-vol; lands in bse/candles/1m/
]


def _max_trade_date(db_path: Path, table: str):
    """Latest trade_date stored, or None if the DB/table is absent or empty."""
    if not db_path.exists():
        return None
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        names = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if table not in names:
            return None
        return con.execute(f"SELECT MAX(trade_date) FROM {table}").fetchone()[0]
    finally:
        con.close()


def _incremental_start(db_path: Path, table: str, lookback: int):
    """(start_date, is_incremental). None start → let the ingest script use its
    own full-history default (empty/absent store → bootstrap)."""
    latest = _max_trade_date(db_path, table)
    if latest is None:
        return None, False
    return latest - timedelta(days=lookback), True


def _max_index_date():
    """Latest 1d index file date (from filenames), or None."""
    if not INDEX_1D_DIR.exists():
        return None
    stems = [f.stem for f in INDEX_1D_DIR.glob("*.duckdb")]
    return max((date.fromisoformat(s) for s in stems), default=None)


def _max_1m_date():
    """Latest 1m candle file date (from filenames), or None."""
    if not CANDLES_1M_DIR.exists():
        return None
    stems = [f.stem for f in CANDLES_1M_DIR.glob("*.duckdb")]
    try:
        return max((date.fromisoformat(s) for s in stems), default=None)
    except ValueError:
        return None


def _load_nifty200_instrument_keys():
    """Build Nifty200 instrument_keys as NSE_EQ|<ISIN> from the universe CSV.

    Falls back to fo_stocks NSE_EQ keys when the CSV is absent.
    """
    keys: list[str] = []
    if NIFTY200_CSV.exists():
        try:
            with open(NIFTY200_CSV, newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    isin = (row.get("ISIN Code") or row.get("ISIN") or "").strip()
                    if isin:
                        keys.append(f"NSE_EQ|{isin}")
        except Exception as exc:
            print(f"  [1m-candles] WARNING: failed to read {NIFTY200_CSV}: {exc}")
    if not keys:
        # Fallback: fo_stocks NSE_EQ entries (parked 200 equities) — keeps the
        # daily job functional even when the universe CSV is missing.
        try:
            import sqlite3

            cfg = ROOT / "data" / "config" / "config.db"
            if cfg.exists():
                con = sqlite3.connect(f"file:{cfg}?mode=ro", uri=True)
                rows = con.execute(
                    "SELECT instrument_key FROM fo_stocks WHERE instrument_key LIKE 'NSE_EQ|%'"
                ).fetchall()
                keys = [r[0] for r in rows]
                con.close()
        except Exception as exc:
            print(f"  [1m-candles] WARNING: fo_stocks fallback failed: {exc}")
    # Deduplicate, stable order
    return sorted(set(keys))


def _load_fo_equity_keys() -> list[str]:
    """NSE_EQ keys of every FUTSTK underlying on the latest futures date.

    TS Basis Daily prices post-CAS spot off these names' continuous-session 1m bars
    and fails its build on a gap, so the Nifty 200 alone is not enough.
    """
    from scripts.cas.fo_1m_coverage import fo_equity_keys

    if not FUTURES_DB.exists() or not EQUITY_DB.exists():
        return []
    con = duckdb.connect()
    try:
        con.execute(f"ATTACH '{FUTURES_DB}' AS fut (READ_ONLY)")
        con.execute(f"ATTACH '{EQUITY_DB}' AS eq (READ_ONLY)")
        latest = con.execute(
            "SELECT MAX(trade_date) FROM fut.futures_bhavcopy WHERE inst_type = 'FUTSTK'").fetchone()[0]
        if latest is None:
            return []
        keys, unmapped = fo_equity_keys(con, latest)
    finally:
        con.close()
    if unmapped:
        print(f"  [1m-candles] WARNING: {len(unmapped)} FUTSTK names have no EQ ISIN in "
              f"instrument_master and are not fetched: {unmapped}")
    return sorted(keys.values())


def _1m_start(full: bool, lookback: int) -> date:
    """First session the 1m step re-fetches: the store head minus the lookback
    (30 days on --full), or today minus it on an empty store."""
    actual_max = _max_1m_date()
    if actual_max is None:
        start_date = date.today() - timedelta(days=30 if full else lookback)
    else:
        start_date = actual_max - timedelta(days=30 if full else lookback)
    return min(start_date, date.today())


def _mark_cas_synthetic(since: date) -> bool:
    """Rebuild the CAS category table, then re-mark carry-forward bars from `since`.

    The 1m fetcher upserts with is_synthetic = FALSE, so every session it
    re-fetched has lost its marks (CAS_SYNTHETIC_MARKS_RESET_2026-10-26.md).
    The category table is derived from futures_bhavcopy, which step 2 has just
    advanced. The marker refuses a session with no Category I list and one left
    with no marks, and snapshots each file before its first mark.
    """
    from scripts.cas import build_cas_category, mark_synthetic_bars

    print(f"\n  [cas-mark] rebuild cas_category, mark sessions from {since}...")
    try:
        intervals = build_cas_category.build()
        result = mark_synthetic_bars.run(apply=True, since=since)
    except (RuntimeError, duckdb.Error) as exc:
        print(f"  [cas-mark] FAILED: {exc}")
        return False
    print(f"  [cas-mark] OK — {intervals} category intervals; "
          f"{result['bars_flagged']:,} bars newly flagged on {result['sessions']} sessions")
    return True


def _download_1m_candles(full: bool, lookback: int) -> bool:
    """Incrementally refresh 1m candles for Nifty200 + every F&O stock + indices via
    fetch_upstox_historical.py (Upstox V3, 1-minute).

    Window is (latest 1m file − lookback) → today so a daily run only
    touches the trailing few sessions. Upstox caps 1-minute history at
    29 days per request; fetch_upstox_historical handles chunking.
    ON CONFLICT upsert makes re-running the same window idempotent.

    Today's session is fetched via the intraday endpoint
    (fetch_intraday_candles_v3) instead of historical — historical for
    today is unreliable/unavailable until EOD, while intraday is the
    live truth. The fetcher auto-splits [from, yesterday] historical +
    today intraday when --to == today and unit == minutes; --persist-today
    also materialises today's intraday into the per-date historical files
    (nse/candles/1m/{today}.duckdb) so backtests can read today immediately.
    """
    nifty_keys = _load_nifty200_instrument_keys()
    if not nifty_keys:
        print("  [1m-candles] SKIP — no Nifty200 keys resolved (CSV + fo_stocks empty)")
        return True
    fo_keys = _load_fo_equity_keys()
    instrument_keys = sorted(set(nifty_keys + fo_keys + ONE_MIN_INDICES))
    start_date = _1m_start(full, lookback)
    end_date = date.today()
    # Upstox V3 caps 1-minute range at 29 days per call; the fetcher chunks
    # internally, but keep the outer window bounded — daily incremental is
    # 7–30 days; a --full still stays at 30 days by design.
    start_iso = start_date.isoformat()
    end_iso = end_date.isoformat()
    joined = ",".join(instrument_keys)
    print(f"  [1m-candles] Universe: {len(nifty_keys)} Nifty200 + {len(fo_keys)} F&O stocks + "
          f"{len(ONE_MIN_INDICES)} indices = {len(instrument_keys)} keys")
    print(f"  [1m-candles] Window: {start_iso} → {end_iso} (lookback {lookback}d, full={full}) — today via intraday, past via historical")
    args = [
        "--instrument_key", joined,
        "--unit", "minutes",
        "--interval", "1",
        "--from", start_iso,
        "--to", end_iso,
        "--persist-today",
    ]
    # 203 symbols × 2–30 days ≈ 200–1200 Upstox calls (29-day chunks, 8 rps).
    # Historical split is [from, yesterday]; today is fetched via intraday
    # (fetch_intraday_candles_v3) for immediate availability. --persist-today
    # also writes today's intraday into nse/candles/1m/{today}.duckdb.
    # Allow 30 minutes wall time; 5 workers is the fetcher default.
    ok = _run(SCRIPTS / "fetch_upstox_historical.py", args=args,
              label="1m-candles", timeout=1800)
    if not ok:
        print("  [1m-candles] fetch_upstox_historical failed — check Upstox token / rate limits")
    return ok


def _warn_unresolved_calendar(start):
    """Non-silent notice: trading-calendar days marked 'unresolved' that fall
    before the incremental window will not be re-probed this run. --full does."""
    if not EQUITY_DB.exists():
        return
    con = duckdb.connect(str(EQUITY_DB), read_only=True)
    try:
        names = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if "trading_calendar" not in names:
            return
        n, mn = con.execute(
            "SELECT COUNT(*), MIN(trade_date) FROM trading_calendar "
            "WHERE source='unresolved' AND trade_date < ?", [start]).fetchone()
    finally:
        con.close()
    if n:
        print(f"  NOTE: {n} unresolved trading-calendar day(s) before {start} "
              f"(earliest {mn}) are outside the incremental window and will NOT be "
              f"re-probed. Run with --full to re-adjudicate them.")


def _run(script_path, args=None, label="", timeout=None):
    name = script_path.name
    print(f"\n  [{label}] {name}...")
    t0 = time.time()
    cmd = [sys.executable, str(script_path)]
    if args:
        cmd.extend([str(a) for a in args])
    try:
        result = subprocess.run(cmd, cwd=str(ROOT), timeout=timeout)
        elapsed = time.time() - t0
        ok = result.returncode == 0
        status = "OK" if ok else f"FAILED (exit {result.returncode})"
        print(f"  [{label}] {status} ({elapsed:.0f}s)")
        return ok
    except subprocess.TimeoutExpired:
        elapsed = time.time() - t0
        print(f"  [{label}] TIMEOUT after {elapsed:.0f}s")
        return False


def download_data(full: bool, lookback: int):
    """Download bhavcopy. Incremental by default — each ingest is started at
    (latest stored date − lookback). --full lets each script use its own
    full-history default (skipping already-present dates)."""
    all_ok = True
    # End at TODAY, not the ingest scripts' today-1 default, so the current
    # session's EOD bhavcopy (published after market close) is fetched. If run
    # before publication, today simply 404s / is absent — handled gracefully.
    end_iso = date.today().isoformat()

    def _start(db, table):
        if full:
            return None
        start, incr = _incremental_start(db, table, lookback)
        return start if incr else None

    # 1. Equity bhavcopy (argparse: --start / --end; default full start: 2010-01-01)
    eq_start = _start(EQUITY_DB, "equity_bhavcopy")
    if eq_start is not None:
        _warn_unresolved_calendar(eq_start)
    eq_args = ["--start", eq_start.isoformat()] if eq_start else []
    eq_args += ["--end", end_iso]
    if not _run(SCRIPTS / "csmp" / "ingest_equity_bhavcopy.py", args=eq_args,
                label="equity-bhavcopy", timeout=1200):
        all_ok = False

    # 2. Futures bhavcopy (positional: start end; default full start: 2016-02-11)
    fut_start = _start(FUTURES_DB, "futures_bhavcopy")
    fut_args = [fut_start.isoformat(), end_iso] if fut_start else None
    if not _run(SCRIPTS / "sfb" / "ingest_futures_bhavcopy_v2.py", args=fut_args,
                label="futures-bhavcopy", timeout=1200):
        all_ok = False

    # 3. Index history for Nifty 50 (--since narrows the floor→today file scan)
    idx_max = None if full else _max_index_date()
    idx_args = ["--since", (idx_max - timedelta(days=lookback)).isoformat()] if idx_max else None
    if not _run(SCRIPTS / "ingest_index_history.py", args=idx_args,
                label="index-history", timeout=1200):
        all_ok = False

    # 3b. NiftyShield's India VIX history cache, topped up from the 1d store just
    # written. The live 13:00 fact ranks the 13:00 VIX against the trailing 756
    # sessions in this cache, and nothing else refreshes it (it froze at
    # 2026-09-07 while the EOD chain that was meant to run it was disabled).
    # Here, not in build_derived(), so the --download-only morning catch-up
    # also refreshes it before 13:00. Incremental: only missing dates are added.
    if not _run(SCRIPTS / "daytype" / "vix_percentile.py",
                label="vix-history", timeout=600):
        all_ok = False

    # 4. Corporate actions: fetch NSE's list, load it (whole panel, always full), then check
    # the records against the price store. The load alone re-parsed a hand-fed archive and
    # said OK for three months after it stopped (2026-09-12).
    if not _run(SCRIPTS / "csmp" / "download_corporate_actions.py", args=["--refresh"],
                label="corp-actions-download", timeout=300):
        all_ok = False
    if not _run(SCRIPTS / "csmp" / "ingest_corporate_actions.py",
                label="corp-actions", timeout=600):
        all_ok = False
    if not _run(SCRIPTS / "csmp" / "check_corporate_actions.py",
                label="corp-actions-check", timeout=300):
        all_ok = False

    # 5. Stock options bhavcopy (positional: start end; default full start: 2016-02-11)
    opt_start = _start(STOCK_OPT_DB, "stock_options_bhavcopy")
    opt_args = [opt_start.isoformat(), end_iso] if opt_start else None
    if not _run(SCRIPTS / "sfb" / "ingest_stock_options_bhavcopy.py", args=opt_args,
                label="stock-options", timeout=1200):
        all_ok = False

    # 6. 1m candles for Nifty200 + Nifty/BankNifty/IndiaVIX via Upstox V3
    # Skip only when --skip-1m is explicitly passed; this step needs a valid
    # Upstox token — failure is non-fatal for the rest of the pipeline.
    if "--skip-1m" not in sys.argv:
        # Taken before the fetch, which advances the store head.
        mark_since = _1m_start(full, lookback)
        if not _download_1m_candles(full, lookback):
            all_ok = False
        # 6b. Even after a failed fetch: a partial upsert has still reset the
        # is_synthetic marks on the rows it wrote.
        if not _mark_cas_synthetic(mark_since):
            all_ok = False
    else:
        print("\n  [1m-candles] SKIP (--skip-1m)")

    # 7. NSE SPAN settlement files -> data/span. A resumable backfill over the
    # lookback, so a missed night heals itself; already-archived dates are
    # skipped. NiftyShield sizes on NseMarginEngine and refuses to start
    # without the expected snapshot (AUDIT_2026-09-25 R4).
    span_args = ["--backfill", "--start",
                 (date.today() - timedelta(days=lookback)).isoformat()]
    if not _run(SCRIPTS / "fetch_span_params.py", args=span_args,
                label="span", timeout=600):
        all_ok = False

    return all_ok


def build_derived():
    """Build derived datasets."""
    all_ok = True

    if not _run(SCRIPTS / "signal_engine" / "carry" / "build_index_db.py",
                label="build-nifty50", timeout=300):
        all_ok = False

    if not _run(SCRIPTS / "signal_engine" / "trend" / "build_continuous.py",
                label="build-continuous", timeout=600):
        all_ok = False

    return all_ok


def refresh_strategies():
    refreshed = _run(SCRIPTS / "refresh_all_strategies.py",
                     label="refresh-strategies", timeout=3600)
    # Dry run: fails while a stored return misses an action whose record arrived late.
    checked = _run(SCRIPTS / "signal_engine" / "repair_forward_returns.py",
                   label="fwd-returns-check", timeout=300)
    return refreshed and checked


def main():
    if not pidfile.acquire_lock(RUN_LOCK):
        print(f"another download_all_data.py is already running "
              f"(PID {pidfile.read_pid(RUN_LOCK)}) — refusing to start a second "
              f"pipeline against the same stores")
        return 1
    try:
        return _main()
    finally:
        pidfile.release_lock(RUN_LOCK)


def _main():
    download_only = "--download-only" in sys.argv
    build_only = "--build-only" in sys.argv
    full = "--full" in sys.argv
    lookback = LOOKBACK_DAYS
    for i, a in enumerate(sys.argv):
        if a == "--lookback" and i + 1 < len(sys.argv):
            lookback = int(sys.argv[i + 1])

    print(f"Download all data — {date.today().isoformat()}")
    print(f"  Mode:     {'FULL history' if full else f'incremental (lookback {lookback}d)'}")
    print(f"  Download: {'yes' if not build_only else 'no'}")
    print(f"  Build:    {'yes' if not download_only else 'no'}")
    print()

    all_ok = True

    if not build_only:
        print("=" * 60)
        print("  STEP 1: Download bhavcopy from NSE archives")
        print("=" * 60)
        if not download_data(full, lookback):
            all_ok = False
            print("\n  WARNING: Some downloads failed. Continuing...")

    if not download_only:
        print("\n" + "=" * 60)
        print("  STEP 2: Build derived datasets")
        print("=" * 60)
        if not build_derived():
            all_ok = False

        print("\n" + "=" * 60)
        print("  STEP 3: Refresh strategy signals")
        print("=" * 60)
        if not refresh_strategies():
            all_ok = False

    print(f"\n{'='*60}")
    print(f"  {'ALL DONE' if all_ok else 'DONE WITH ERRORS'}")
    print(f"{'='*60}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
