"""NiftyShield ops orchestrator — foreground supervisor for the PAPER window.

Manages Flask, market_ingestor, chain_poller, the PAPER session, and the EOD
worker; starts them in dependency order behind a preflight gate; restarts crashed
children; stops them cleanly. See the design spec for the full contract.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Callable, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv

from core.database.utils.market_hours import MarketHours
from scripts.ops import pidfile

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
OPS_DIR = ROOT / "data" / "ops"

_CREATE_NEW_PROCESS_GROUP = 0x00000200  # Windows creationflag
_ENABLE_QUICK_EDIT_MODE = 0x0040
_ENABLE_EXTENDED_FLAGS = 0x0080
_STD_INPUT_HANDLE = -10


def _quickedit_off(mode: int) -> int:
    return (mode & ~_ENABLE_QUICK_EDIT_MODE) | _ENABLE_EXTENDED_FLAGS


def _disable_quickedit() -> bool:
    """Turn off QuickEdit on the console every child inherits.

    A click in the window starts a selection that blocks every process writing
    to it; on 2026-09-29 it froze the whole stack mid-start for five minutes.
    """
    if os.name != "nt":
        return False
    import ctypes
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(_STD_INPUT_HANDLE)
    mode = ctypes.c_uint32()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False   # no console (redirected stdin): nothing to freeze
    return bool(kernel32.SetConsoleMode(handle, _quickedit_off(mode.value)))


@dataclass(frozen=True)
class ChildSpec:
    name: str
    argv: List[str]
    pid_path: Optional[Path] = None      # orchestrator-owned liveness
    native_lock: Optional[Path] = None   # child writes its own lock
    new_group: bool = False              # spawn in a new process group (session)
    status_path: Optional[Path] = None   # child-published heartbeat, asserted below
    status_max_age_s: float = 120.0      # closed-market cadence is ~60 s


def _status_fresh(spec: ChildSpec) -> bool:
    """Assert a child's published heartbeat, when it publishes one.

    A live PID is not a live child: 19336 was recycled by conhost while the
    ingestor's own status file sat 17 h stale, and the orchestrator adopted it
    (2026-09-08). Absent/unreadable status falls back to PID liveness — never
    spawn a second single-writer on a missing file.
    """
    if spec.status_path is None or not spec.status_path.exists():
        return True
    try:
        payload = json.loads(spec.status_path.read_text(encoding="utf-8"))
        hb = datetime.fromisoformat(payload["last_heartbeat"])
    except (OSError, ValueError, KeyError):
        return True
    return (datetime.now() - hb).total_seconds() <= spec.status_max_age_s


def _published_pid(spec: ChildSpec) -> Optional[int]:
    """The pid a child publishes about itself in its status file, if any.

    spawn() overwrites the pidfile with every new PID — including a duplicate that
    dies on the port-5555 bind — so one false negative left the pidfile naming a
    dead process and the supervisor respawning beside a healthy ingestor forever
    (2026-09-09, 2026-09-15). The supervisor never writes the status file.
    """
    if spec.status_path is None:
        return None
    try:
        return int(json.loads(spec.status_path.read_text(encoding="utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def child_alive(spec: ChildSpec) -> bool:
    lock = spec.native_lock or spec.pid_path
    pid = _published_pid(spec)
    if pid is None:
        return lock is not None and pidfile.lock_alive(lock) and _status_fresh(spec)
    return (pidfile.pid_alive(pid) and _status_fresh(spec)
            and _started_before_status(spec, pid))


def spawn(spec: ChildSpec, *, popen: Callable = subprocess.Popen):
    creationflags = _CREATE_NEW_PROCESS_GROUP if (spec.new_group and os.name == "nt") else 0
    kwargs = {"cwd": str(ROOT), "creationflags": creationflags} if os.name == "nt" \
        else {"cwd": str(ROOT), "start_new_session": spec.new_group}
    proc = popen(spec.argv, **kwargs)
    if spec.pid_path is not None:
        pidfile.write_pid(spec.pid_path, proc.pid)
    return proc


CHILDREN = {
    "flask": ChildSpec(
        "flask", [PY, str(ROOT / "scripts" / "run_flask.py")],
        pid_path=OPS_DIR / "flask.pid"),
    "ingestor": ChildSpec(
        "ingestor", [PY, str(ROOT / "scripts" / "market_ingestor.py")],
        pid_path=OPS_DIR / "market_ingestor.pid",
        status_path=ROOT / "logs" / "market_ingestor_status.json"),
    "poller": ChildSpec(
        "poller", [PY, str(ROOT / "scripts" / "nifty_shield_paper" / "chain_poller.py")],
        native_lock=ROOT / "data" / "options" / "chain_poller.pid"),
    "session": ChildSpec(
        "session",
        [PY, str(ROOT / "scripts" / "nifty_shield_paper" / "session.py"),
         "--data-root", str(ROOT / "data" / "nifty_shield")],
        pid_path=OPS_DIR / "session.pid", new_group=True),
    "eod": ChildSpec(
        "eod", [PY, str(ROOT / "scripts" / "schedule_worker.py")],
        native_lock=ROOT / "data" / "_eod_worker.lock"),
    # Options-Wall pilot poller — its own PID lock, independent of the NiftyShield
    # session. Supervised (crash-restart) but never gates the production start
    # sequence; `stop` ends it like the chain poller (see STOPPABLE_NATIVE).
    "wall_poller": ChildSpec(
        "wall_poller", [PY, str(ROOT / "scripts" / "options_wall_poller.py")],
        native_lock=ROOT / "data" / "options" / "wall_poller.pid"),
    # TS Basis Daily combo forward-PAPER book. EOD-driven: it trades each new
    # formation once the facts refresh has settled, so it needs no token, feed
    # or market hours and never gates the production path. Its status file
    # carries pid + last_heartbeat (60 s poll; a catch-up cycle can take longer).
    "ts_combo": ChildSpec(
        "ts_combo", [PY, str(ROOT / "scripts" / "ts_basis_daily_combo_forward.py")],
        native_lock=ROOT / "data" / "paper" / "ts_daily_combo" / "combo_runner.pid",
        status_path=ROOT / "data" / "paper" / "ts_daily_combo" / "status.json",
        status_max_age_s=300.0),
}


@dataclass
class Deps:
    spawn: Callable
    child_alive: Callable
    token_fresh: Callable[[], bool]
    # Requests phone approval; True when the request went out.
    open_login: Callable[[], bool]
    preflight: Callable[[], str]
    marks_warm: Callable[[], bool]
    vix_warm: Callable[[], bool]
    dispatch_catchup: Callable[[], None]
    refresh_master: Callable[[], None]
    stop_present: Callable[[], bool]
    market_open: Callable[[], bool]
    # The session trades F&O, which runs to 15:40 post-CAS, while `market_open`
    # is the CASH segment and closes at 15:15. Parking the session on the cash
    # clock made its own 15:35 exit unreachable and silently refused to start it
    # after 15:15 (2026-09-08). Only the session's gate moves — flask, the
    # ingestor and the poller start before the park and are untouched.
    derivatives_open: Callable[[], bool]
    sleep: Callable[[float], None]
    now: Callable[[], datetime]
    # Diagnostic only: human string naming the currently-failing BLOCK checks
    # (e.g. "marks_warm: ...; live_vix: ..."). Logged in the warm-up loops so a
    # timeout:warmup names the cold feed instead of failing silently.
    gate_status: Callable[[], str] = lambda: ""
    # Register an already-running child for supervision (no proc handle).
    adopt: Callable = lambda spec: None
    # Restart-crashed-children hook, run inside the warm-up/final-gate waits:
    # start_sequence blocks up to warmup_timeout_s, and a child that dies
    # during that window (e.g. the ingestor at startup, 2026-08-21) must be
    # revived or the feed it owns can never warm up.
    supervise: Callable[[], None] = lambda: None
    # Called once after a token wait with whether a fresh token arrived, on every
    # exit path, so the phone-approval tunnel never outlives the wait.
    token_wait_done: Callable[[bool], None] = lambda ok: None
    # Called every TOKEN_ALERT_EVERY_S of an unanswered token wait with the seconds
    # waited, so a missed approval reaches the operator instead of idling silently.
    token_waiting: Callable[[float], None] = lambda waited_s: None
    # Browser login fallback. Opened at once when phone approval is unavailable,
    # else only after BROWSER_FALLBACK_S without a token: a login completed after
    # the phone approval issues a second token and revokes the approved one.
    open_browser: Callable[[], None] = lambda: None
    # Profile gate (see PROFILES): a child this returns False for is never started.
    enabled: Callable[[str], bool] = lambda name: True


def _ensure(deps: Deps, name: str) -> None:
    """Adopt a living child; else spawn it. Either way it becomes supervised."""
    if not deps.enabled(name):
        return
    spec = CHILDREN[name]
    if not deps.child_alive(spec):
        deps.spawn(spec)
    else:
        # An ADOPTED child was invisible to the supervisor, which iterated only
        # what this process spawned. So a session inherited from a previous
        # orchestrator could exit and never be revived, while the supervise loop
        # ran on reporting nothing wrong (2026-09-08). Register it with no proc
        # handle; liveness comes from its lock, which works for both kinds.
        deps.adopt(spec)


def start_sequence(deps: Deps, *, token_timeout_s: float = 600.0,
                   warmup_timeout_s: float = 120.0, park_timeout_s: float = 21600.0,
                   poll_s: float = 2.0, park_poll_s: float = 30.0) -> str:
    # 1. STOP-file refusal BEFORE any spawn (design §5.1 step 1 / §6) — never
    #    silently clear an operator kill switch.
    if deps.stop_present():
        return "blocked:stop"

    # 1b. Instrument master (non-blocking on failure). Before Flask, whose OAuth
    #     callback also writes the store, and before the poller, which resolves
    #     expiries from it. Needs no token — the source is a public CDN file.
    deps.refresh_master()

    # 2. Flask (needed for the OAuth handshake).
    _ensure(deps, "flask")

    # 2b. TS Basis Daily combo paper book — EOD-driven, independent of the token
    #     and feed gates below, so a morning without a login still keeps it running.
    _ensure(deps, "ts_combo")

    # 3. Token gate — request phone approval, fall back to the browser login,
    #    then block-poll until fresh.
    if not deps.token_fresh():
        fresh = False
        try:
            browser_opened = not deps.open_login()
            if browser_opened:
                deps.open_browser()
            waited = 0.0
            next_alert = TOKEN_ALERT_EVERY_S
            while not deps.token_fresh():
                if waited >= token_timeout_s:
                    return "timeout:token"
                if waited >= next_alert:
                    deps.token_waiting(waited)
                    next_alert += TOKEN_ALERT_EVERY_S
                if not browser_opened and waited >= BROWSER_FALLBACK_S:
                    deps.open_browser()
                    browser_opened = True
                deps.sleep(poll_s)
                waited += poll_s
            fresh = True
        finally:
            deps.token_wait_done(fresh)

    # 4. Live feed + marks.
    _ensure(deps, "ingestor")
    _ensure(deps, "poller")

    # 5a. Park until the SESSION's market is open — pre-open the poller idles, so
    #     marks CANNOT be warm (design §5.1 step 5: PARK until market-open +
    #     warm-up). The gate is the DERIVATIVES segment (09:15-15:40 post-CAS),
    #     not cash (09:15-15:15): everything past this point exists to run an F&O
    #     session, and gating it on the cash clock made the window unstartable
    #     for the last 25 minutes of its own trading day. Derivatives hours are a
    #     superset of cash hours, so this never parks when cash is open.
    #     This wait can be long (command run pre-open); the safety cap only
    #     guards a broken clock, it is not a normal exit.
    waited = 0.0
    while not deps.derivatives_open():
        if waited >= park_timeout_s:
            return "timeout:market_open"
        # Parked is a state an operator must be able to SEE. A silent multi-hour
        # park looks identical to a hung start.
        if waited % 300 == 0:
            _logger.info("parked — derivatives segment closed (waited ~%.0fs); "
                         "the session starts when it opens", waited)
        deps.sleep(park_poll_s)
        waited += park_poll_s

    # 5b. Warm-up — once open, wait bounded for marks AND VIX/ingestor to flow
    #     before the runner constructs (F2: the park must be symmetric — a valid-
    #     but-empty marks cache prices nothing, and a cold VIX feed skips the
    #     13:00 fact). A single cold feed holds the whole sequence.
    waited = 0.0
    while True:
        marks_ok, vix_ok = deps.marks_warm(), deps.vix_warm()
        if marks_ok and vix_ok:
            break
        deps.supervise()                        # revive a crashed ingestor now
        if waited >= warmup_timeout_s:
            _logger.warning("warm-up timeout (feed cold) after ~%ss counted — "
                            "marks_warm=%s vix_warm=%s | %s",
                            waited, marks_ok, vix_ok, deps.gate_status())
            return "timeout:warmup"
        _logger.info("warm-up waiting — marks_warm=%s vix_warm=%s | %s",
                     marks_ok, vix_ok, deps.gate_status())
        deps.sleep(poll_s)
        waited += poll_s

    # 6. Background catch-up (non-blocking; never gates the session).
    deps.dispatch_catchup()

    # 7. Final preflight gate — F2: a NO-GO that is only "still warming" (marks
    #     or VIX went cold again after the park) is retried/parked; only a NO-GO
    #     while the stack IS warm is a genuine block (token/STOP) that halts.
    waited = 0.0
    while deps.preflight() != "GO":
        deps.supervise()                        # revive a crashed child now
        if deps.marks_warm() and deps.vix_warm():
            _logger.warning("preflight blocked while feeds warm — %s", deps.gate_status())
            return "blocked:preflight"
        if waited >= warmup_timeout_s:
            _logger.warning("warm-up timeout (final gate) after ~%ss counted — %s",
                            waited, deps.gate_status())
            return "timeout:warmup"
        _logger.info("final gate waiting (feeds re-cooling) — %s", deps.gate_status())
        deps.sleep(poll_s)
        waited += poll_s

    # 8. Start the session (recording ON via CHILDREN["session"]).
    _ensure(deps, "session")

    # 9. Ensure the EOD worker.
    _ensure(deps, "eod")

    # 10. Ensure the Options-Wall pilot poller (independent; last, so it never
    #     gates the production path).
    _ensure(deps, "wall_poller")
    return "started"


_logger = logging.getLogger("ops_orchestrator")
ORCH_LOCK = OPS_DIR / "orchestrator.pid"
# Phone approval can take a while when the 09:10 request finds you away from the
# phone; the market opens 09:15 and the feed gates park until then anyway.
TOKEN_TIMEOUT_S = 3 * 3600
BROWSER_FALLBACK_S = 10 * 60
TOKEN_ALERT_EVERY_S = 10 * 60
SESSION_FINALIZE_BUDGET_S = 90.0
# The session's own 15:35 time exit plus its finalize budget, with margin.
SESSION_DAY_END = dtime(15, 50)
# `stop` from a second console asks a running orchestrator to shut down through
# this file. A cross-console CTRL_BREAK never reaches the session, so the
# orchestrator, which shares the session's console, has to stop it.
STOP_REQUEST = OPS_DIR / "stop_request"
STOP_WAIT_S = SESSION_FINALIZE_BUDGET_S + 30.0
# taskkill returns before Windows has torn the process down.
KILL_RECHECK_S = 5.0
# Natively locked children that the sweep in `_cmd_stop` also ends. A running
# orchestrator's own shutdown already stops every child it started, eod and
# ts_combo included, as at 15:50. The sweep only finds what is left: children it
# adopted rather than started, or everything when no orchestrator was running or
# it had to be killed. The sweep leaves eod and ts_combo running: either may be
# mid-way through a store write.
STOPPABLE_NATIVE = ("poller", "wall_poller")


class _StopRequested(Exception):
    """`stop` asked while the start sequence was still waiting."""


def _stop_requested() -> bool:
    return STOP_REQUEST.exists()


def _stop_aware(sleep: Callable[[float], None]) -> Callable[[float], None]:
    """Wrap the start sequence's sleep so a stop request ends the start.

    Every wait in start_sequence (token up to 3 h, park up to 6 h, warm-up)
    sleeps through deps.sleep, and none of them read the request.
    """
    def _sleep(seconds: float) -> None:
        if _stop_requested():
            raise _StopRequested
        sleep(seconds)
        if _stop_requested():
            raise _StopRequested
    return _sleep


def _clear_stop_request() -> None:
    try:
        STOP_REQUEST.unlink()
    except FileNotFoundError:
        pass


def day_over(started_on: date, now: datetime) -> bool:
    """True once the trading day this orchestrator started on has ended.

    The supervisor used to run until Ctrl+C. When nobody pressed it (2026-10-06),
    the next 09:10 scheduled start was refused as a second instance and the
    day-old stack ran on an expired token with a latched kill switch (2026-10-07).
    A date rollover also counts, so a stack that outlives its day still stops.
    """
    return now >= datetime.combine(started_on, SESSION_DAY_END)


def supervise_until_day_end(sup, started_on: date, *, now: Callable[[], datetime] = datetime.now,
                            sleep: Callable[[float], None] = time.sleep,
                            poll_s: float = 5.0,
                            stop_requested: Callable[[], bool] = _stop_requested) -> None:
    """Supervise until the day ends or `orchestrator.py stop` asks, then shut down."""
    while not day_over(started_on, now()):
        if stop_requested():
            _logger.info("stop requested — stopping the stack")
            break
        try:
            sup.tick()
        except Exception:  # noqa: BLE001 — one failed respawn must not orphan the stack
            _logger.exception("supervise tick failed — continuing")
        sleep(poll_s)
    else:
        _logger.info("trading day over — stopping the stack")
    sup.shutdown()


def stop_child(spec: ChildSpec, proc, *, killer=os.kill, term_wait_s: float = SESSION_FINALIZE_BUDGET_S) -> None:
    """Stop one child. The session gets a cooperative group signal + bounded wait
    (its SIGBREAK/SIGTERM handler calls driver.stop() → clean finalize); other
    children get a normal terminate()."""
    if spec.new_group:
        sig = signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM
        signaled = True
        try:
            killer(proc.pid, sig)
        except Exception as exc:  # noqa: BLE001
            signaled = False
            _logger.warning("signalling %s failed: %s", spec.name, exc)
        if not signaled:
            # A failed signal (e.g. CTRL_BREAK_EVENT cross-console on Windows —
            # the stop command runs in a different console than the session) can
            # never trigger a clean stop, so skip the graceful wait and kill now.
            try:
                proc.kill()
            except Exception:
                pass
        else:
            try:
                proc.wait(timeout=term_wait_s)
            except Exception:
                _logger.error("%s did not exit within %ss — escalating to kill",
                              spec.name, term_wait_s)
                try:
                    proc.kill()
                except Exception:
                    pass
    else:
        try:
            proc.terminate()
        except Exception as exc:  # noqa: BLE001
            # Still running: keep its pidfile so the next start adopts it
            # rather than spawning a duplicate beside it.
            _logger.warning("terminating %s failed: %s", spec.name, exc)
            return
    if spec.pid_path is not None:
        pidfile.release_lock(spec.pid_path, getattr(proc, "pid", None))
    elif spec.native_lock is not None:
        _release_native_lock_when_dead(spec, getattr(proc, "pid", None))


def _release_native_lock_when_dead(spec: ChildSpec, pid: Optional[int], *,
                                   sleep: Callable[[float], None] = time.sleep,
                                   clock: Callable[[], float] = time.monotonic) -> None:
    """Remove a natively locked child's lock once its process is gone.

    A terminated child never removes its own lock. Every holder's check now reads
    a recycled pid as stale (pidfile.lock_alive), but that rests on the clock, so
    a dead child's lock is still removed. release_lock only unlinks a lock naming
    `pid`.
    """
    if pid is None:
        return
    if not _wait_while(lambda: pidfile.pid_alive(pid), KILL_RECHECK_S,
                       sleep=sleep, clock=clock, step_s=0.2):
        pidfile.release_lock(spec.native_lock, pid)


# Restarts in a row with no tick between them that found the child alive. The
# wall poller was restarted ~1,000 times a session from 2026-12-01 to 12-11 and
# nothing reached the operator; one alert per streak, never one per restart.
RESTART_ALERT_AFTER = 5


def _send_alert(text: str) -> None:
    from core.scheduler.eod_telegram import send_sync
    send_sync(text)


class Supervisor:
    def __init__(self, *, started: dict, spawn=spawn, child_alive=child_alive,
                 stopper=stop_child, backoff_cap_s: float = 30.0,
                 spawn_grace_s: float = 20.0,
                 alert: Callable[[str], None] = _send_alert):
        self._started = started
        self._spawn = spawn
        self._child_alive = child_alive
        self._stopper = stopper
        self._backoff_cap = backoff_cap_s
        self._fails: dict = {}
        self._alert = alert
        self._streak: dict = {}
        # Liveness is now read from the lock rather than a proc handle, so a
        # child that has not yet written its lock would read as dead and be
        # respawned in a loop. Hold off for one grace window after spawning.
        self._spawn_grace_s = spawn_grace_s
        self._spawned_at: dict = {}

    def adopt(self, spec: ChildSpec) -> None:
        """Supervise a child this process did not spawn.

        Resolve a handle from its pidfile where it has one, so shutdown can
        actually stop it — registering it with a bare None would supervise it
        but leave it running on Ctrl+C.
        """
        if spec.name in self._started:
            return
        pid = pidfile.read_pid(spec.pid_path) if spec.pid_path else None
        self._started[spec.name] = _RemoteProc(pid) if pid else None

    def note_spawn(self, name: str) -> None:
        """Start the grace window for a child spawned outside `tick`.

        Natively locked children (eod, wall_poller) write their lock seconds
        after launch. Only `tick` stamped a spawn time, so the first tick after
        the start sequence read them as dead and spawned a second copy: the
        copy refused the lock and exited, the handle kept pointing at it, and
        the original ran on past the 15:50 shutdown (2026-10-14).
        """
        self._spawned_at[name] = time.monotonic()

    def tick(self) -> None:
        for name in list(self._started):
            spec = CHILDREN[name]
            if self._child_alive(spec):
                self._streak.pop(name, None)
                continue
            # Liveness is the child's LOCK, not our proc handle: an adopted child
            # has no handle, and a child that exits CLEANLY leaves poll() == 0,
            # which the old `proc_dead and not alive` test still required a
            # handle to see. Both are dead the same way and must be revived the
            # same way.
            if self._in_spawn_grace(name):
                continue        # just spawned; its lock may not be written yet
            self._fails[name] = self._fails.get(name, 0) + 1
            self._streak[name] = self._streak.get(name, 0) + 1
            _logger.error("child %s is not alive — restart #%d", name,
                          self._fails[name])
            if self._streak[name] == RESTART_ALERT_AFTER:
                self._alert_storm(name)     # before the spawn: it can raise (12-10)
            self._started[name] = self._spawn(spec)
            self._spawned_at[name] = time.monotonic()

    def _alert_storm(self, name: str) -> None:
        text = (f"ORCHESTRATOR: {name} restarted {self._streak[name]} times in a row "
                f"without coming up. The restarts continue; check its log.")
        try:
            self._alert(text)
        except Exception:  # noqa: BLE001 — a failed alert must not stop the restart
            _logger.exception("restart alert for %s failed", name)

    def _in_spawn_grace(self, name: str) -> bool:
        at = self._spawned_at.get(name)
        return at is not None and (time.monotonic() - at) < self._spawn_grace_s

    def shutdown(self) -> None:
        # Session first (longest finalize), then the rest. `_started` now also
        # holds adopted children; those carry a _RemoteProc built from their
        # pidfile, or None when they are natively locked and own no pidfile.
        for name in sorted(self._started, key=lambda n: 0 if n == "session" else 1):
            proc = self._started.pop(name)
            if proc is None:
                continue                  # nothing to signal (adopted, no pidfile)
            self._stopper(CHILDREN[name], proc)


CATCHUP_STAMP = OPS_DIR / "last_catchup.json"
CATCHUP_LOG_DIR = ROOT / "logs"


def _catchup_due(*, stamp_path: Path = CATCHUP_STAMP,
                 now: Optional[datetime] = None) -> bool:
    """True when no catch-up download has been dispatched today.

    The catch-up is a whole-pipeline bhavcopy/1m re-walk that costs hundreds of
    Upstox calls; firing it on every orchestrator start meant a restart mid-session
    re-ran it against the same stores while the live pollers competed for the same
    rate limit. The 22:00 DownloadAll scheduled task is the run that picks up
    today's bhavcopy and does the derived builds; this one only downloads.
    """
    today = (now or datetime.now()).date().isoformat()
    try:
        return json.loads(Path(stamp_path).read_text(encoding="utf-8")).get("date") != today
    except (OSError, ValueError, AttributeError):
        return True


def _record_catchup(*, stamp_path: Path = CATCHUP_STAMP,
                    now: Optional[datetime] = None) -> None:
    """Stamp the dispatch. Records *dispatched*, not *succeeded* — the ingests
    self-heal on their trailing lookback window and EOD re-runs nightly."""
    at = now or datetime.now()
    stamp_path = Path(stamp_path)
    stamp_path.parent.mkdir(parents=True, exist_ok=True)
    stamp_path.write_text(
        json.dumps({"date": at.date().isoformat(), "dispatched_at": at.isoformat()}),
        encoding="utf-8")


def _dispatch_catchup(*, stamp_path: Path = CATCHUP_STAMP, log_dir: Path = CATCHUP_LOG_DIR,
                      argv: Optional[List[str]] = None) -> None:
    """Fire download_all_data as a detached background one-shot; never blocks.

    At most once per calendar day (`_catchup_due`). Output goes to a dated log —
    a detached child's console output is otherwise lost, failures included.
    `--download-only`: the derived builds ran out of memory beside the live stack
    on 2026-09-29, so they stay with the 22:00 run. `--notify`: it reports a gap it
    filled or could not fill to Telegram, because nothing here reads its exit code."""
    if not _catchup_due(stamp_path=stamp_path):
        _logger.info("catch-up download already dispatched today — skipping")
        return
    argv = argv or [PY, str(ROOT / "scripts" / "download_all_data.py"), "--download-only", "--notify"]
    flags = _CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    kw = {"cwd": str(ROOT), "stderr": subprocess.STDOUT,
          "env": {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}}
    if os.name == "nt":
        kw["creationflags"] = flags
    else:
        kw["start_new_session"] = True
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"catchup_{datetime.now():%Y%m%d_%H%M%S}.log"
        with open(log_path, "ab") as log:
            subprocess.Popen(argv, stdout=log, **kw)
        _record_catchup(stamp_path=stamp_path)
        _logger.info("background catch-up download dispatched — output: %s", log_path)
    except Exception as exc:  # noqa: BLE001
        _logger.warning("catch-up dispatch failed (non-blocking): %s", exc)


def _refresh_master(*, db_path: Optional[Path] = None, run: Optional[Callable] = None,
                    now: Optional[datetime] = None) -> None:
    """Publish today's instrument-master snapshot before anything reads the store.

    `run_refresh` had no caller, and the OAuth-callback backstop is skipped by a
    surviving token or a CLI login — snapshots stopped at 2026-09-08 while four
    sessions ran. Once per day, so a mid-session restart does not rewrite the store
    under live readers; never fatal, since every failed run keeps the prior snapshot.
    """
    try:
        # The import (duckdb/pyarrow) and the stat are inside the guard too — a broken
        # install must cost one refresh, not the whole window start.
        from scripts import fetch_instrument_master as fim
        db_path = Path(db_path or fim.DB_PATH)
        today = (now or datetime.now()).date()
        if db_path.exists() and datetime.fromtimestamp(db_path.stat().st_mtime).date() == today:
            _logger.info("instrument master already refreshed today — skipping")
            return
        rc = (run or fim.run_refresh)(db_path=db_path)
    except Exception as exc:  # noqa: BLE001 — a failed refresh must never block the window
        _logger.warning("instrument-master refresh failed (non-blocking, prior snapshot kept): %s", exc)
        return
    if rc != fim.EXIT_OK:
        _logger.warning("instrument-master refresh refused with exit %s "
                        "(non-blocking, prior snapshot kept)", rc)
    else:
        _logger.info("instrument-master refresh done")


def _live_deps(started: dict) -> Deps:
    from scripts.ops import preflight
    from core.auth.credentials import credentials

    def _spawn(spec):
        proc = spawn(spec)
        started[spec.name] = proc
        return proc

    def _token_fresh() -> bool:
        credentials._load()
        return credentials.has_upstox_token and not credentials.is_token_expired

    approval: dict = {}

    def _open_login():
        from dotenv import load_dotenv
        from core.scheduler.eod_telegram import send_sync
        from scripts.ops.token_approval import PhoneApproval
        load_dotenv(ROOT / ".env")
        credentials._load()
        phone = PhoneApproval.from_env(os.environ, credentials.get_all(), notify=send_sync)
        if phone is not None and phone.start():
            approval["phone"] = phone
            print("\n>>> Upstox approval requested — tap Approve in the Upstox app "
                  f"or WhatsApp. The browser login opens only if no token arrives "
                  f"within {BROWSER_FALLBACK_S // 60} min.")
            return True
        return False

    def _open_browser():
        url = "http://127.0.0.1:5000/ops/login/upstox"
        print(f"\n>>> Upstox token required. Opening {url}\n"
              f">>> Complete the browser login; the orchestrator will continue "
              f"automatically.\n")
        try:
            webbrowser.open(url)
        except Exception:
            pass

    def _token_wait_done(ok: bool) -> None:
        phone = approval.pop("phone", None)
        if phone is not None:
            phone.stop()
        if not ok:
            from core.scheduler.eod_telegram import send_sync
            send_sync("Upstox token not received — orchestrator start abandoned.")

    def _token_waiting(waited_s: float) -> None:
        from core.scheduler.eod_telegram import send_sync
        send_sync(f"Upstox token still not received after {int(waited_s // 60)} min — "
                  "approve the request in the Upstox app, or complete the login at "
                  "http://127.0.0.1:5000/ops/login/upstox. The trading stack is not running.")

    def _marks_warm() -> bool:
        ctx = preflight.build_context()
        return preflight.check_marks(ctx).ok

    def _vix_warm() -> bool:
        ctx = preflight.build_context()
        return preflight.check_vix(ctx).ok

    def _gate_status() -> str:
        """Failing BLOCK-check details for the warm-up log (diagnostic only)."""
        try:
            ctx = preflight.build_context()
            cold = [f"{r.name}: {r.detail}"
                    for r in preflight.run_preflight(ctx)
                    if r.tier == "block" and not r.ok]
            return "; ".join(cold) if cold else "all BLOCK checks GO"
        except Exception as exc:  # noqa: BLE001 — never let logging break the gate
            return f"gate_status unavailable: {exc}"

    return Deps(
        spawn=_spawn, child_alive=child_alive, token_fresh=_token_fresh,
        open_login=_open_login,
        open_browser=_open_browser,
        preflight=lambda: preflight.verdict(preflight.run_preflight(preflight.build_context())),
        marks_warm=_marks_warm, vix_warm=_vix_warm,
        dispatch_catchup=_dispatch_catchup,
        refresh_master=_refresh_master,
        stop_present=lambda: (ROOT / "STOP").exists(),
        market_open=lambda: MarketHours.is_market_open(),
        derivatives_open=lambda: MarketHours.is_derivatives_open(),
        sleep=time.sleep, now=datetime.now,
        gate_status=_gate_status,
        token_wait_done=_token_wait_done,
        token_waiting=_token_waiting,
    )


# "full" is the operator's research stack. "trading" is what a fresh clone needs:
# no bhavcopy store, so the TS-combo book and the EOD build worker are not started,
# and the morning catch-up is the Upstox seed refresh instead of the bhavcopy walk.
PROFILES = ("full", "trading")
TRADING_SKIP = frozenset({"ts_combo", "eod"})


def _resolve_profile(cli: Optional[str]) -> str:
    """CLI flag, else NIFTY_PROFILE from the environment or .env, else "full"."""
    load_dotenv(ROOT / ".env")
    profile = cli or os.environ.get("NIFTY_PROFILE") or "full"
    if profile not in PROFILES:
        raise SystemExit(f"unknown profile {profile!r} — expected one of {PROFILES}")
    return profile


def _apply_profile(deps: Deps, profile: str) -> None:
    if profile != "trading":
        return
    deps.enabled = lambda name: name not in TRADING_SKIP
    deps.dispatch_catchup = lambda: _dispatch_catchup(
        stamp_path=CATCHUP_STAMP, log_dir=CATCHUP_LOG_DIR,
        argv=[PY, str(ROOT / "scripts" / "bootstrap.py"), "seed"])


def _wire_supervisor(deps: Deps, sup: Supervisor) -> None:
    spawn_child = deps.spawn

    def _spawn(spec):
        proc = spawn_child(spec)
        sup.note_spawn(spec.name)
        return proc

    deps.spawn = _spawn
    deps.supervise = sup.tick
    deps.adopt = sup.adopt


def _cmd_start(dry_run: bool, profile: str = "full") -> int:
    if dry_run:
        print(f"DRY-RUN start plan (dependency order, profile={profile}):")
        for name in ["flask", "ts_combo", "ingestor", "poller", "session", "eod", "wall_poller"]:
            spec = CHILDREN[name]
            if profile == "trading" and name in TRADING_SKIP:
                print(f"  {name:9} -> skipped (trading profile)")
                continue
            print(f"  {name:9} -> {' '.join(spec.argv)}"
                  + (" [new group]" if spec.new_group else ""))
        return 0
    if not pidfile.acquire_lock(ORCH_LOCK):
        print(f"another orchestrator is running (see {ORCH_LOCK})")
        return 1
    # Left by a `stop` interrupted before it cleared its request, or written
    # between our acquire and here. Only cleared once we hold the lock, so a
    # refused second start never deletes a live orchestrator's pending request.
    _clear_stop_request()
    if not _disable_quickedit():
        _logger.warning("could not disable console QuickEdit — a click in this "
                        "window pauses every child until Esc")
    started: dict = {}
    sup = Supervisor(started=started)
    deps = _live_deps(started)
    _apply_profile(deps, profile)
    _logger.info("profile: %s", profile)
    _wire_supervisor(deps, sup)
    deps.sleep = _stop_aware(deps.sleep)
    # An interrupt before the stack is up means the day never ran: exit non-zero so
    # run_if_session alerts (2026-11-16: stopped at the token gate, exit 0, silent).
    stack_up = False
    try:
        outcome = start_sequence(deps, token_timeout_s=TOKEN_TIMEOUT_S)
        print(f"start sequence: {outcome}")
        if outcome != "started":
            sup.shutdown()
            return 1
        stack_up = True
        _logger.info("supervising until %s — Ctrl+C to stop sooner",
                     SESSION_DAY_END.strftime("%H:%M"))
        supervise_until_day_end(sup, deps.now().date())
        return 0
    except _StopRequested:
        print("start sequence: stop requested — shutting down")
        sup.shutdown()
        return 0
    except KeyboardInterrupt:
        print("\nshutting down...")
        sup.shutdown()
        return 0 if stack_up else 1
    finally:
        pidfile.release_lock(ORCH_LOCK)


def _cmd_status() -> int:
    from scripts.ops import preflight
    print("children:")
    for name, spec in CHILDREN.items():
        print(f"  {name:9} alive={child_alive(spec)}")
    ctx = preflight.build_context()
    results = preflight.run_preflight(ctx)
    print(f"preflight verdict: {preflight.verdict(results)}")
    return 0


def _orchestrator_holds_lock(pid: Optional[int]) -> bool:
    return pidfile.read_pid(ORCH_LOCK) == pid and pidfile.lock_alive(ORCH_LOCK)


def _wait_while(alive: Callable[[], bool], wait_s: float, *, sleep: Callable[[float], None],
                clock: Callable[[], float], step_s: float) -> bool:
    """Poll until `alive()` is False or `wait_s` passes; True if still alive."""
    deadline = clock() + wait_s
    while alive() and clock() < deadline:
        sleep(step_s)
    return alive()


def _stop_running_orchestrator(wait_s: float, *, sleep: Callable[[float], None] = time.sleep,
                               clock: Callable[[], float] = time.monotonic) -> bool:
    """Ask a running orchestrator to shut down and wait for it.

    Killing its children from here used to leave it running, and its next
    supervise tick respawned them. It shares the session's console, so its
    shutdown gives a session it started the clean group signal this console
    cannot. False when it is still running, or a new orchestrator now holds the
    lock: either way its children are not ours to stop.
    """
    pid = pidfile.read_pid(ORCH_LOCK)
    STOP_REQUEST.parent.mkdir(parents=True, exist_ok=True)
    STOP_REQUEST.write_text(datetime.now().isoformat(), encoding="utf-8")
    print(f"asked the running orchestrator (pid {pid}) to stop; waiting up to "
          f"{wait_s:.0f}s while it stops its children")
    held = _wait_while(lambda: _orchestrator_holds_lock(pid), wait_s,
                       sleep=sleep, clock=clock, step_s=1.0)
    if not held:
        if pidfile.lock_alive(ORCH_LOCK):
            print(f"a new orchestrator (pid {pidfile.read_pid(ORCH_LOCK)}) started while "
                  f"this stop waited; leaving it and its children alone (run stop "
                  f"again to stop it)")
            return False
        return True
    # Hung, or blocked somewhere that never sleeps through the stop-aware wrapper.
    print("it did not stop in time; killing it, then stopping its children here")
    _RemoteProc(pid).kill()
    if _wait_while(lambda: _orchestrator_holds_lock(pid), KILL_RECHECK_S,
                   sleep=sleep, clock=clock, step_s=0.5):
        print(f"WARNING: the orchestrator (pid {pid}) is still running after the kill. "
              f"Nothing else was stopped and the stop request was left in place. "
              f"End it by hand (Task Manager or Stop-Process), then run stop again.")
        return False
    return True


def _started_before_status(spec: ChildSpec, pid: int) -> bool:
    """The process at `pid` existed when the child last wrote its status file.

    A child that published its pid and heartbeat and then exited leaves a fresh
    status naming a dead pid that Windows may hand to anything; a process
    created after the last status write is not the child (pidfile.lock_alive's
    rule, applied to the status file)."""
    started = pidfile.process_started_at(pid)
    if started is None:
        return True
    try:
        written = spec.status_path.stat().st_mtime
    except OSError:
        return False
    return started <= written + pidfile._START_TOLERANCE_S


def _sweep_pid(spec: ChildSpec, lock: Path) -> Optional[int]:
    """The pid to stop for `spec`, or None when nothing live holds it.

    The ingestor's pidfile can name a dead duplicate while the real ingestor
    publishes its own pid (see _published_pid), so trust that first.
    """
    pid = _published_pid(spec)
    if (pid is not None and pidfile.pid_alive(pid) and _status_fresh(spec)
            and _started_before_status(spec, pid)):
        return pid
    pid = pidfile.read_pid(lock)
    return pid if pid and pidfile.lock_alive(lock) else None   # never taskkill a recycled PID


def _cmd_stop(*, wait_s: float = STOP_WAIT_S, sleep: Callable[[float], None] = time.sleep,
              clock: Callable[[], float] = time.monotonic) -> int:
    """Stop the orchestrator, then any child still running.

    Returns 1, touching nothing else, when the orchestrator could not be
    stopped. eod and ts_combo are left running (see STOPPABLE_NATIVE) and are
    named.
    """
    if pidfile.lock_alive(ORCH_LOCK) and not _stop_running_orchestrator(
            wait_s, sleep=sleep, clock=clock):
        return 1
    swept = []
    for name in sorted(CHILDREN, key=lambda n: 0 if n == "session" else 1):
        spec = CHILDREN[name]
        lock = spec.pid_path or (spec.native_lock if name in STOPPABLE_NATIVE else None)
        if lock is None:
            continue
        pid = _sweep_pid(spec, lock)
        if pid is None:
            continue
        stop_child(spec, _RemoteProc(pid))
        swept.append((spec, pid))
    _wait_while(lambda: any(pidfile.pid_alive(pid) for _, pid in swept), KILL_RECHECK_S,
                sleep=sleep, clock=clock, step_s=0.5)
    _clear_stop_request()
    print(f"stopped {len(swept)} child(ren) still running")
    # By pid, not child_alive: stop_child has already dropped a pidfile child's
    # pidfile even when its kill failed, so child_alive cannot see a survivor.
    alive = [s.name for s, pid in swept if pidfile.pid_alive(pid)]
    if alive:
        print(f"still running after stop: {', '.join(alive)}")
    left = [n for n in CHILDREN
            if CHILDREN[n].pid_path is None and n not in STOPPABLE_NATIVE
            and child_alive(CHILDREN[n])]
    if left:
        print(f"left running: {', '.join(left)} (may be mid-write; stop them by hand if needed)")
    return 1 if alive else 0


class _RemoteProc:
    """Minimal proc handle for `stop` from a second console (pid only)."""
    def __init__(self, pid: int):
        self.pid = pid

    def poll(self):
        return None if pidfile.pid_alive(self.pid) else 0

    def wait(self, timeout=None):
        end = time.time() + (timeout or 0)
        while pidfile.pid_alive(self.pid) and time.time() < end:
            time.sleep(0.2)
        # Raise like Popen.wait, so stop_child escalates to kill instead of
        # dropping the pidfile of a session that is still running.
        if timeout is not None and pidfile.pid_alive(self.pid):
            raise subprocess.TimeoutExpired(f"pid {self.pid}", timeout)

    def kill(self):
        if os.name == "nt":
            os.system(f"taskkill /F /PID {self.pid} >nul 2>&1")
        else:
            try:
                os.kill(self.pid, signal.SIGKILL)
            except OSError:
                pass

    terminate = kill     # Popen.terminate is TerminateProcess on Windows too


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="NiftyShield ops orchestrator")
    parser.add_argument("command", nargs="?", default="start",
                        choices=["start", "status", "stop"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--profile", choices=PROFILES, default=None,
                        help="full (default) or trading; overrides NIFTY_PROFILE")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if args.command == "start":
        return _cmd_start(args.dry_run, _resolve_profile(args.profile))
    if args.command == "status":
        return _cmd_status()
    return _cmd_stop()


if __name__ == "__main__":
    raise SystemExit(main())
