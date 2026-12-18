"""Tests for the Options-Wall chain poller's one-cycle fetch+append.

The poller is the sole writer of the snapshot store; this pins that a cycle
appends both indices and writes a heartbeat, using a stubbed provider and a temp
store (no network, no token).
"""
import os
import subprocess
import sys
import time
from pathlib import Path

from core.data import options_wall_store as store
from core.data.options_provider import OptionChainRow
from core.options_wall.poller import WallPoller


class _FakeProvider:
    def __init__(self, rows_by_sym):
        self._rows = rows_by_sym

    def get_weekly_expiry(self, sym):
        return "2026-08-18"

    def fetch_option_chain(self, sym, expiry):
        return self._rows.get(sym, [])


def _row(strike, otype):
    return OptionChainRow(
        strike=strike, option_type=otype, instrument_key=f"K{strike}{otype}",
        tradingsymbol=f"K{strike}{otype}", expiry="2026-08-18", ltp=5.0,
    )


def test_poll_cycle_appends_and_heartbeats(tmp_path):
    db = tmp_path / "wall.duckdb"
    heartbeat = tmp_path / "heartbeat.json"
    pid = tmp_path / "poller.pid"
    rows = [_row(100.0, "CE"), _row(100.0, "PE")]
    provider = _FakeProvider({
        "NSE_INDEX|Nifty 50": rows,
        "NSE_INDEX|Nifty Bank": rows,
    })

    # results_db_path MUST be pinned to a temp file: _poll_cycle writes
    # scan_results / session_regime / baseline / trades, and without this it
    # defaults to the live WALL_RESULTS_DB — running the suite would pollute the
    # production dashboard with this synthetic spot=100 chain.
    poller = WallPoller(heartbeat_path=heartbeat, pid_path=pid, snapshot_db_path=db,
                        results_db_path=tmp_path / "results.duckdb")
    poller._poll_cycle(provider)

    assert len(store.latest_snapshot("NSE_INDEX|Nifty 50", "2026-08-18", db_path=db)) == 2
    assert len(store.latest_snapshot("NSE_INDEX|Nifty Bank", "2026-08-18", db_path=db)) == 2
    assert heartbeat.exists()


def test_poll_cycle_captures_the_oi_baseline_once_per_session(tmp_path):
    """The 09:15 OI baseline must come from the poller's first cycle of the day,
    not from whenever the dashboard first asks for a scan."""
    from datetime import date
    from core.options_wall import persistence

    db = tmp_path / "wall.duckdb"
    results = tmp_path / "results.duckdb"
    rows = [_row(100.0, "CE"), _row(100.0, "PE")]
    rows[0].oi = 1000
    provider = _FakeProvider({"NSE_INDEX|Nifty 50": rows, "NSE_INDEX|Nifty Bank": rows})

    poller = WallPoller(heartbeat_path=tmp_path / "hb.json", pid_path=tmp_path / "p.pid",
                        snapshot_db_path=db, results_db_path=results)
    poller._poll_cycle(provider)
    base = persistence.get_oi_baseline("NSE_INDEX|Nifty 50", date.today(), db_path=results)
    assert base[(100.0, "CE")] == 1000

    rows[0].oi = 5000
    poller._poll_cycle(provider)
    base = persistence.get_oi_baseline("NSE_INDEX|Nifty 50", date.today(), db_path=results)
    assert base[(100.0, "CE")] == 1000          # first cycle of the session wins


def test_acquire_lock_reclaims_a_lock_held_by_an_exited_process(tmp_path):
    """A dead poller whose process object lingers (`p` still holds a handle) must
    read as dead, or every respawn refuses the stale lock (2026-09-11, PID 11296)."""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    pid = tmp_path / "p.pid"
    pid.write_text(str(p.pid), encoding="utf-8")
    poller = WallPoller(heartbeat_path=tmp_path / "hb.json", pid_path=pid,
                        results_db_path=tmp_path / "results.duckdb")
    assert poller._acquire_lock() is True


def _sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def test_acquire_lock_reclaims_a_lock_whose_pid_now_belongs_to_another_process(tmp_path):
    """2026-12-01: an unclean reboot left the lock naming PID 2340, which an
    unrelated process got after the boot. The orchestrator read the lock as stale
    (pidfile.lock_alive) and respawned the poller every 20 s; the poller's own
    bare liveness test read it as held and refused, for eight sessions."""
    other = _sleeper()
    try:
        lock = tmp_path / "p.pid"
        lock.write_text(str(other.pid), encoding="utf-8")
        before = time.time() - 3600                 # written before that process existed
        os.utime(lock, (before, before))
        poller = WallPoller(heartbeat_path=tmp_path / "hb.json", pid_path=lock,
                            results_db_path=tmp_path / "results.duckdb")
        assert poller._acquire_lock() is True
        assert lock.read_text(encoding="utf-8") == str(os.getpid())
    finally:
        other.kill()
        other.wait()


def test_acquire_lock_refuses_while_the_process_that_wrote_the_lock_runs(tmp_path):
    holder = _sleeper()
    try:
        lock = tmp_path / "p.pid"
        lock.write_text(str(holder.pid), encoding="utf-8")   # written after it started
        poller = WallPoller(heartbeat_path=tmp_path / "hb.json", pid_path=lock,
                            results_db_path=tmp_path / "results.duckdb")
        assert poller._acquire_lock() is False
    finally:
        holder.kill()
        holder.wait()
