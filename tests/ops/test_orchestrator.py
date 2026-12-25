import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
import pytest

from scripts.ops import orchestrator as orch
from scripts.ops import pidfile


class _FakePopen:
    def __init__(self, argv, **kw):
        self.argv = argv
        self.kw = kw
        self.pid = 4321
        self._alive = True

    def poll(self):
        return None if self._alive else 0


def test_spawn_owned_writes_pid_file(tmp_path):
    pidp = tmp_path / "flask.pid"
    spec = orch.ChildSpec(name="flask", argv=["python", "x"], pid_path=pidp)
    captured = {}

    def fake_popen(argv, **kw):
        captured["argv"], captured["kw"] = argv, kw
        return _FakePopen(argv, **kw)

    proc = orch.spawn(spec, popen=fake_popen)
    assert captured["argv"] == ["python", "x"]
    assert pidfile.read_pid(pidp) == proc.pid


def test_child_alive_owned_reads_pid_file(tmp_path):
    pidp = tmp_path / "flask.pid"
    spec = orch.ChildSpec(name="flask", argv=[], pid_path=pidp)
    assert orch.child_alive(spec) is False
    pidfile.write_pid(pidp, os.getpid())
    assert orch.child_alive(spec) is True


def test_child_alive_native_lock_reads_lock_file(tmp_path):
    lock = tmp_path / "chain_poller.pid"
    spec = orch.ChildSpec(name="poller", argv=[], native_lock=lock)
    pidfile.write_pid(lock, os.getpid())
    assert orch.child_alive(spec) is True


def test_session_child_spawns_in_new_group():
    spec = orch.CHILDREN["session"]
    assert spec.new_group is True
    assert "session.py" in " ".join(spec.argv)
    assert "--no-record" not in spec.argv        # recording must stay ON (F-B1)


# --------------------------------------------------------------------------- #
# Task 6 — start state machine (injected Deps; no processes/network/clock)
# --------------------------------------------------------------------------- #
from datetime import datetime


def _deps(**over):
    calls = {"spawned": [], "catchup": 0, "login": 0, "adopted": [], "events": []}

    def spawn(spec, **kw):
        calls["spawned"].append(spec.name)
        calls["events"].append(spec.name)
        return _FakePopen(spec.argv)

    base = dict(
        spawn=spawn,
        child_alive=lambda spec: spec.name == "eod",   # eod already up (adopt)
        token_fresh=lambda: True,
        open_login=lambda: calls.__setitem__("login", calls["login"] + 1),
        preflight=lambda: "GO",
        marks_warm=lambda: True,
        vix_warm=lambda: True,
        dispatch_catchup=lambda: calls.__setitem__("catchup", calls["catchup"] + 1),
        refresh_master=lambda: calls["events"].append("refresh_master"),
        stop_present=lambda: False,
        market_open=lambda: True,
        # The session's gate is the DERIVATIVES segment, not cash — cash closes
        # at 15:15 post-CAS while the F&O session runs to 15:40.
        derivatives_open=lambda: True,
        sleep=lambda s: None,
        now=lambda: datetime(2026, 8, 11, 9, 30),
        adopt=lambda spec: calls["adopted"].append(spec.name),
    )
    base.update(over)
    d = orch.Deps(**base)
    return d, calls


def test_happy_path_starts_in_dependency_order():
    deps, calls = _deps()
    assert orch.start_sequence(deps) == "started"
    # flask before ingestor/poller before session; eod adopted, not re-spawned.
    order = calls["spawned"]
    assert order.index("flask") < order.index("ingestor") < order.index("session")
    assert "poller" in order and order.index("poller") < order.index("session")
    assert "eod" not in order                     # already alive → adopted
    assert calls["catchup"] == 1                  # background catch-up dispatched


def test_blocks_when_preflight_no_go():
    deps, calls = _deps(preflight=lambda: "NO-GO")
    assert orch.start_sequence(deps).startswith("blocked:")
    assert "session" not in calls["spawned"]      # never start the session on NO-GO


def test_token_gate_opens_login_then_waits():
    seq = iter([False, False, True])              # fresh on 3rd poll
    deps, calls = _deps(token_fresh=lambda: next(seq))
    assert orch.start_sequence(deps) == "started"
    assert calls["login"] == 1                    # login opened exactly once


def test_warmup_timeout_when_marks_never_warm():
    deps, calls = _deps(marks_warm=lambda: False)
    assert orch.start_sequence(deps, warmup_timeout_s=0.0) == "timeout:warmup"


def test_warmup_supervises_crashed_children():
    """2026-08-21: a child that dies during warm-up (the ingestor at startup)
    must be revived by the supervise hook, or the feed it owns can never warm
    and the sequence always times out."""
    supervised = []
    deps, calls = _deps(vix_warm=lambda: False,
                        supervise=lambda: supervised.append(1))
    assert orch.start_sequence(deps, warmup_timeout_s=0.0) == "timeout:warmup"
    assert supervised, "supervise must run inside the warm-up wait"


def test_final_gate_supervises_crashed_children():
    supervised = []
    deps, calls = _deps(preflight=lambda: "NO-GO", vix_warm=lambda: False,
                        supervise=lambda: supervised.append(1))
    assert orch.start_sequence(deps, warmup_timeout_s=0.0) == "timeout:warmup"
    assert supervised, "supervise must run inside the final-gate wait"
    assert "session" not in calls["spawned"]


def test_refuses_on_stop_file_before_any_spawn():
    deps, calls = _deps(stop_present=lambda: True)
    assert orch.start_sequence(deps) == "blocked:stop"
    assert calls["spawned"] == []                 # refuse before Flask, no spawns


def test_parks_until_derivatives_open_then_starts():
    opens = iter([False, False, True])            # opens on the 3rd poll
    deps, calls = _deps(derivatives_open=lambda: next(opens))
    assert orch.start_sequence(deps) == "started"
    assert "session" in calls["spawned"]


def test_session_is_gated_on_derivatives_not_cash():
    """2026-09-08: the park read the CASH clock, which closes at 15:15 post-CAS
    while the F&O session runs to 15:40. Between those the orchestrator parked
    and silently refused to start the session — so its own 15:35 exit could
    never fire, and a restart in that window brought up every child EXCEPT the
    one the stack exists to run."""
    deps, calls = _deps(market_open=lambda: False,      # cash shut at 15:15
                        derivatives_open=lambda: True)  # F&O open until 15:40
    assert orch.start_sequence(deps) == "started"
    assert "session" in calls["spawned"]


def test_park_does_not_end_on_the_cash_close():
    """The mirror case: cash open, derivatives shut, is not a real market state
    (derivatives hours are a superset) — but the gate must follow derivatives
    even so, or it inherits the same bug in the other direction."""
    deps, calls = _deps(market_open=lambda: True,
                        derivatives_open=lambda: False)
    assert orch.start_sequence(deps) == "timeout:market_open"
    assert "session" not in calls["spawned"]


def test_adopted_children_are_registered_for_supervision():
    """`eod` is already alive, so it is adopted rather than spawned. It must
    still become supervised — an adopted child was previously invisible to the
    supervisor and could die unnoticed."""
    deps, calls = _deps()
    assert orch.start_sequence(deps) == "started"
    assert "eod" not in calls["spawned"]
    assert "eod" in calls["adopted"]


# --------------------------------------------------------------------------- #
# F2 (ops shakedown 2026-08-10): warm-up park must be symmetric — wait on VIX /
# ingestor warmth too, and the final preflight gate must retry/park on "still
# warming" rather than hard-shutting-down the stack.
# --------------------------------------------------------------------------- #
def test_warmup_waits_for_vix_too():
    warms = iter([False, False, True])            # VIX warms on the 3rd poll
    deps, calls = _deps(vix_warm=lambda: next(warms))
    assert orch.start_sequence(deps) == "started"
    assert "session" in calls["spawned"]


def test_final_gate_retries_while_warming_not_shutdown():
    # VIX is cold when the gate first runs (preflight NO-GO) but warms up; the
    # sequence must park/retry, NOT return blocked and let _cmd_start tear down.
    state = {"n": 0}

    def vix_warm():
        state["n"] += 1
        return state["n"] >= 3

    deps, calls = _deps(preflight=lambda: "GO" if vix_warm() else "NO-GO",
                        vix_warm=vix_warm)
    assert orch.start_sequence(deps) == "started"
    assert "session" in calls["spawned"]


def test_final_gate_halts_on_genuine_block():
    # Warm marks+VIX but preflight still NO-GO → the block is genuine (token/STOP),
    # so the sequence must halt, not loop forever.
    deps, calls = _deps(preflight=lambda: "NO-GO")
    assert orch.start_sequence(deps) == "blocked:preflight"
    assert "session" not in calls["spawned"]


def test_final_gate_warming_times_out():
    deps, calls = _deps(preflight=lambda: "NO-GO", vix_warm=lambda: False)
    assert orch.start_sequence(deps, warmup_timeout_s=0.0) == "timeout:warmup"
    assert "session" not in calls["spawned"]


# --------------------------------------------------------------------------- #
# Task 7 — supervise loop, cooperative stop, CLI
# --------------------------------------------------------------------------- #
import signal


def test_stop_child_session_signals_group_and_waits():
    spec = orch.CHILDREN["session"]
    proc = _FakePopen(spec.argv)
    proc.pid = 777
    sent = {}

    def killer(pid, sig):
        sent["pid"], sent["sig"] = pid, sig
        proc._alive = False

    waited = {"n": 0}
    proc.wait = lambda timeout=None: waited.__setitem__("n", waited["n"] + 1)
    orch.stop_child(spec, proc, killer=killer)
    assert sent["pid"] == 777
    # Windows → CTRL_BREAK, POSIX → SIGTERM; both are cooperative, never kill.
    expected = signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM
    assert sent["sig"] == expected
    assert waited["n"] >= 1


def test_supervisor_restarts_crashed_owned_child():
    started = {"ingestor": _FakePopen([])}
    started["ingestor"]._alive = False            # crashed
    respawns = []
    sup = orch.Supervisor(
        started=started,
        spawn=lambda spec: respawns.append(spec.name) or _FakePopen([]),
        child_alive=lambda spec: False,           # pid file also dead
    )
    sup.tick()
    assert "ingestor" in respawns


def test_supervisor_shutdown_leaves_adopted_children():
    # only started children are torn down; eod (adopted, not in `started`) is left.
    stops = []
    sup = orch.Supervisor(
        started={"session": _FakePopen([])},
        spawn=lambda spec: _FakePopen([]),
        child_alive=lambda spec: True,
        stopper=lambda spec, proc: stops.append(spec.name),
    )
    sup.shutdown()
    assert stops == ["session"]                   # session only; eod untouched


# --------------------------------------------------------------------------- #
# Catch-up download: at most one dispatch per calendar day
# --------------------------------------------------------------------------- #
def test_catchup_due_when_no_stamp(tmp_path):
    assert orch._catchup_due(stamp_path=tmp_path / "absent.json",
                             now=datetime(2026, 9, 3, 9, 20)) is True


def test_catchup_not_due_after_todays_stamp(tmp_path):
    stamp = tmp_path / "last_catchup.json"
    orch._record_catchup(stamp_path=stamp, now=datetime(2026, 9, 3, 9, 20))
    assert orch._catchup_due(stamp_path=stamp,
                            now=datetime(2026, 9, 3, 14, 55)) is False


def test_catchup_due_again_the_next_day(tmp_path):
    stamp = tmp_path / "last_catchup.json"
    orch._record_catchup(stamp_path=stamp, now=datetime(2026, 9, 3, 9, 20))
    assert orch._catchup_due(stamp_path=stamp,
                            now=datetime(2026, 9, 4, 9, 20)) is True


def test_catchup_due_when_stamp_is_corrupt(tmp_path):
    stamp = tmp_path / "last_catchup.json"
    stamp.write_text("not json", encoding="utf-8")
    assert orch._catchup_due(stamp_path=stamp,
                             now=datetime(2026, 9, 3, 9, 20)) is True


def test_dispatch_catchup_spawns_once_per_day(tmp_path, monkeypatch):
    stamp = tmp_path / "last_catchup.json"
    spawned = []
    monkeypatch.setattr(orch.subprocess, "Popen",
                        lambda argv, **kw: spawned.append(argv) or _FakePopen(argv))
    orch._dispatch_catchup(stamp_path=stamp, log_dir=tmp_path)
    orch._dispatch_catchup(stamp_path=stamp, log_dir=tmp_path)
    orch._dispatch_catchup(stamp_path=stamp, log_dir=tmp_path)
    assert len(spawned) == 1
    assert "download_all_data.py" in spawned[0][1]


def test_dispatch_catchup_is_download_only(tmp_path, monkeypatch):
    # The full build ran out of memory beside the live stack on 2026-09-29; the
    # 22:00 DownloadAll task owns the builds, the morning catch-up only downloads.
    spawned = []
    monkeypatch.setattr(orch.subprocess, "Popen",
                        lambda argv, **kw: spawned.append(argv) or _FakePopen(argv))
    orch._dispatch_catchup(stamp_path=tmp_path / "s.json", log_dir=tmp_path)
    # --notify: a gap from the night before, filled or not, reaches Telegram.
    assert spawned[0][2:] == ["--download-only", "--notify"]


def test_dispatch_catchup_captures_output_to_a_dated_log(tmp_path, monkeypatch):
    # The detached catch-up used to discard its output, so a failed refresh left no trace.
    seen = {}
    monkeypatch.setattr(orch.subprocess, "Popen",
                        lambda argv, **kw: seen.update(kw) or _FakePopen(argv))
    orch._dispatch_catchup(stamp_path=tmp_path / "last_catchup.json", log_dir=tmp_path / "logs")
    log = Path(seen["stdout"].name)
    assert log.parent == tmp_path / "logs" and log.name.startswith("catchup_")
    assert seen["stderr"] is orch.subprocess.STDOUT
    assert seen["env"]["PYTHONIOENCODING"] == "utf-8"


# --------------------------------------------------------------------------- #
# Wall poller adopted as a supervised, natively-locked child
# --------------------------------------------------------------------------- #
def test_wall_poller_is_a_native_locked_child():
    spec = orch.CHILDREN["wall_poller"]
    assert spec.native_lock is not None and spec.pid_path is None
    assert "options_wall_poller.py" in spec.argv[-1]


def test_happy_path_ensures_wall_poller():
    deps, calls = _deps()
    assert orch.start_sequence(deps) == "started"
    assert "wall_poller" in calls["spawned"]


@pytest.fixture(autouse=True)
def _no_live_stop_request(monkeypatch, tmp_path):
    # supervise_until_day_end, _cmd_start and _cmd_stop read and write
    # data/ops/stop_request by default; keep every test off the real one.
    monkeypatch.setattr(orch, "STOP_REQUEST", tmp_path / "stop_request")


@pytest.fixture
def stop_env(monkeypatch, tmp_path):
    """`stop` against fake locks: every child lock names a live pid, a child
    reads dead once stopped, no orchestrator is running, and no real lock file
    is ever released."""
    stops = []
    monkeypatch.setattr(orch, "ORCH_LOCK", tmp_path / "orchestrator.pid")
    monkeypatch.setattr(orch, "stop_child", lambda spec, proc, **k: stops.append(spec.name))
    monkeypatch.setattr(orch.pidfile, "read_pid", lambda p: 999)
    monkeypatch.setattr(orch.pidfile, "lock_alive", lambda p: Path(p) != orch.ORCH_LOCK)
    monkeypatch.setattr(orch.pidfile, "pid_alive", lambda pid: False)
    monkeypatch.setattr(orch.pidfile, "release_lock", lambda path, pid=None: None)
    monkeypatch.setattr(orch, "_published_pid", lambda spec: None)
    monkeypatch.setattr(orch, "child_alive", lambda spec: spec.name not in stops)
    return stops


@pytest.fixture
def released(stop_env, monkeypatch):
    calls = []
    monkeypatch.setattr(orch.pidfile, "release_lock",
                        lambda path, pid=None: calls.append((Path(path).name, pid)))
    return calls


def _instant():
    """sleep/clock for stop's waits: no real sleeping, time moves 1 s per read."""
    ticks = iter(range(10_000))
    return dict(sleep=lambda s: None, clock=lambda: next(ticks))


def test_stop_ends_both_pollers_and_the_pidfile_children(stop_env, capsys):
    assert orch._cmd_stop() == 0
    assert sorted(stop_env) == ["flask", "ingestor", "poller", "session", "wall_poller"]
    assert stop_env[0] == "session"            # longest finalize first
    out = capsys.readouterr().out
    assert "left running: eod, ts_combo" in out
    assert "still running after stop" not in out


def test_stop_never_kills_a_recycled_pid(stop_env, monkeypatch):
    monkeypatch.setattr(orch.pidfile, "lock_alive", lambda p: False)
    orch._cmd_stop()
    assert stop_env == []


def test_stop_child_releases_a_native_lock_once_the_child_is_dead(monkeypatch, tmp_path):
    # Covers every shutdown path (a stop request, 15:50, Ctrl+C, the sweep): a
    # dead child's lock goes, so its recycled pid is never read as the child.
    lock = tmp_path / "wall_poller.pid"
    pidfile.write_pid(lock, 4321)
    spec = orch.ChildSpec(name="wall_poller", argv=[], native_lock=lock)
    monkeypatch.setattr(orch.pidfile, "pid_alive", lambda pid: False)

    orch.stop_child(spec, _StoppablePopen([]))   # pid 4321

    assert not lock.exists()


def test_a_native_lock_is_kept_while_its_child_is_still_alive(monkeypatch, tmp_path):
    lock = tmp_path / "wall_poller.pid"
    pidfile.write_pid(lock, 4321)
    spec = orch.ChildSpec(name="wall_poller", argv=[], native_lock=lock)
    monkeypatch.setattr(orch.pidfile, "pid_alive", lambda pid: True)
    ticks = iter(range(0, 1000))

    orch._release_native_lock_when_dead(spec, 4321, sleep=lambda s: None,
                                        clock=lambda: next(ticks))

    assert lock.exists()


def test_a_published_pid_created_after_the_last_status_write_is_not_trusted(
        monkeypatch, tmp_path):
    status = tmp_path / "status.json"
    status.write_text("{}", encoding="utf-8")
    spec = orch.ChildSpec(name="ingestor", argv=[], status_path=status)
    written = status.stat().st_mtime
    monkeypatch.setattr(orch.pidfile, "process_started_at", lambda pid: written + 60)
    assert orch._started_before_status(spec, 4242) is False
    monkeypatch.setattr(orch.pidfile, "process_started_at", lambda pid: written - 3600)
    assert orch._started_before_status(spec, 4242) is True


def test_a_child_that_survives_the_kill_keeps_its_lock_and_is_named(
        stop_env, released, monkeypatch, capsys):
    monkeypatch.setattr(orch.pidfile, "pid_alive", lambda pid: True)
    monkeypatch.setattr(orch, "child_alive", lambda spec: True)
    assert orch._cmd_stop(**_instant()) == 1
    assert released == []
    assert ("still running after stop: session, flask, ingestor, poller, wall_poller"
            in capsys.readouterr().out)


@pytest.mark.parametrize("fresh, expected", [(True, 4242), (False, 999)])
def test_stop_prefers_the_pid_the_ingestor_publishes_while_its_status_is_fresh(
        stop_env, monkeypatch, fresh, expected):
    monkeypatch.setattr(orch, "_started_before_status", lambda spec, pid: True)
    # The pidfile (999) can name a dead duplicate while the real ingestor
    # publishes its own pid; a stale status means that pid may be recycled.
    pids = {}
    monkeypatch.setattr(orch, "stop_child",
                        lambda spec, proc, **k: pids.__setitem__(spec.name, proc.pid))
    monkeypatch.setattr(orch, "_published_pid",
                        lambda spec: 4242 if spec.name == "ingestor" else None)
    monkeypatch.setattr(orch, "_status_fresh", lambda spec: fresh)
    monkeypatch.setattr(orch.pidfile, "pid_alive", lambda pid: pid == 4242)
    orch._cmd_stop(**_instant())
    assert pids["ingestor"] == expected


def test_stop_asks_a_running_orchestrator_first_and_waits_for_it(stop_env, monkeypatch):
    order = []
    monkeypatch.setattr(orch.pidfile, "lock_alive", lambda p: True)
    monkeypatch.setattr(orch, "_stop_running_orchestrator",
                        lambda wait_s, **k: order.append(("orchestrator", wait_s)) or True)
    monkeypatch.setattr(orch, "stop_child",
                        lambda spec, proc, **k: order.append(spec.name))
    assert orch._cmd_stop() == 0
    assert order[0] == ("orchestrator", orch.STOP_WAIT_S)
    assert "poller" in order[1:]


def test_stop_touches_nothing_while_an_orchestrator_is_still_running(stop_env, monkeypatch):
    orch.STOP_REQUEST.write_text("x", encoding="utf-8")
    monkeypatch.setattr(orch.pidfile, "lock_alive", lambda p: True)
    monkeypatch.setattr(orch, "_stop_running_orchestrator", lambda wait_s, **k: False)
    assert orch._cmd_stop() == 1
    assert stop_env == []
    assert orch.STOP_REQUEST.exists()          # it still stops at its next check


def test_stop_request_is_written_and_the_wait_ends_when_the_orchestrator_exits(
        stop_env, monkeypatch):
    polls = {"n": 0}

    def lock_alive(p):
        polls["n"] += 1
        return polls["n"] <= 2                 # exits after two polls

    monkeypatch.setattr(orch.pidfile, "lock_alive", lock_alive)
    killed = []
    monkeypatch.setattr(orch._RemoteProc, "kill", lambda self: killed.append(self.pid))

    assert orch._stop_running_orchestrator(60.0, **_instant()) is True

    assert orch.STOP_REQUEST.exists()
    assert killed == []


def test_an_orchestrator_that_ignores_the_request_is_killed_after_the_wait(
        stop_env, monkeypatch):
    killed = []
    monkeypatch.setattr(orch.pidfile, "lock_alive", lambda p: not killed)
    monkeypatch.setattr(orch._RemoteProc, "kill", lambda self: killed.append(self.pid))

    assert orch._stop_running_orchestrator(60.0, **_instant()) is True

    assert killed == [999]


def test_an_orchestrator_that_survives_the_kill_is_reported(stop_env, monkeypatch, capsys):
    monkeypatch.setattr(orch.pidfile, "lock_alive", lambda p: True)
    monkeypatch.setattr(orch._RemoteProc, "kill", lambda self: None)

    assert orch._stop_running_orchestrator(60.0, **_instant()) is False

    assert "still running after the kill" in capsys.readouterr().out


def test_a_new_orchestrator_that_started_during_the_wait_is_never_killed(
        stop_env, monkeypatch, capsys):
    reads = {"n": 0}

    def read_pid(p):
        reads["n"] += 1
        return 999 if reads["n"] <= 2 else 1000    # 999 exits, 1000 takes the lock

    monkeypatch.setattr(orch.pidfile, "read_pid", read_pid)
    monkeypatch.setattr(orch.pidfile, "lock_alive", lambda p: True)
    killed = []
    monkeypatch.setattr(orch._RemoteProc, "kill", lambda self: killed.append(self.pid))

    assert orch._stop_running_orchestrator(60.0, **_instant()) is False

    assert killed == []
    assert "new orchestrator (pid 1000)" in capsys.readouterr().out


def test_stop_clears_its_request_when_done(stop_env):
    orch.STOP_REQUEST.write_text("x", encoding="utf-8")
    orch._cmd_stop()
    assert not orch.STOP_REQUEST.exists()


class _StoppablePopen(_FakePopen):
    def terminate(self):
        self._alive = False


def _status(path: Path, age_s: float, pid: int = None) -> Path:
    hb = datetime.now() - timedelta(seconds=age_s)
    payload = {"last_heartbeat": hb.isoformat()}
    if pid is not None:
        payload["pid"] = pid
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _dead_pid() -> int:
    import subprocess
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_stop_child_removes_the_child_pid_file(tmp_path):
    """A stopped child must not leave a pidfile the next start can adopt.

    release_lock defaulted to os.getpid(), which never equals the child's pid,
    so the file always survived (2026-09-08: adopted a recycled PID, then one
    still exiting).
    """
    pidp = tmp_path / "market_ingestor.pid"
    spec = orch.ChildSpec(name="ingestor", argv=[], pid_path=pidp)
    proc = _StoppablePopen([])
    pidfile.write_pid(pidp, proc.pid)

    orch.stop_child(spec, proc)

    assert pidp.exists() is False
    assert orch.child_alive(spec) is False


def test_stop_child_leaves_a_pid_file_owned_by_someone_else(tmp_path):
    """Only the stopped child's own lock is dropped — never another holder's."""
    pidp = tmp_path / "market_ingestor.pid"
    spec = orch.ChildSpec(name="ingestor", argv=[], pid_path=pidp)
    pidfile.write_pid(pidp, os.getpid())          # a different, live holder

    orch.stop_child(spec, _StoppablePopen([]))    # pid 4321

    assert pidp.exists() is True


def test_stop_child_actually_stops_a_remote_proc(tmp_path):
    """`stop` and adopted children stop through _RemoteProc, which had no
    terminate(): the AttributeError was swallowed, the pidfile deleted, and the
    process left running for the next start to duplicate (2026-09-23)."""
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    pidp = tmp_path / "flask.pid"
    spec = orch.ChildSpec(name="flask", argv=[], pid_path=pidp)
    pidfile.write_pid(pidp, child.pid)
    try:
        orch.stop_child(spec, orch._RemoteProc(child.pid))
        assert child.wait(timeout=10) is not None
        assert pidp.exists() is False
    finally:
        child.kill()


def test_remote_proc_wait_raises_when_the_process_outlives_the_timeout():
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            orch._RemoteProc(child.pid).wait(timeout=0.3)
    finally:
        child.kill()


def test_stop_child_kills_a_remote_session_that_ignores_the_group_signal(tmp_path):
    """A remote session handle's wait never raised, so a session that ignored
    the signal kept running while its pidfile was deleted."""
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    pidp = tmp_path / "session.pid"
    spec = orch.ChildSpec(name="session", argv=[], pid_path=pidp, new_group=True)
    pidfile.write_pid(pidp, child.pid)
    try:
        orch.stop_child(spec, orch._RemoteProc(child.pid),
                        killer=lambda pid, sig: None, term_wait_s=0.5)
        assert child.wait(timeout=10) is not None
        assert pidp.exists() is False
    finally:
        child.kill()


def test_stop_child_keeps_the_pid_file_when_terminate_fails(tmp_path):
    """A child that could not be stopped is still running; dropping its pidfile
    hides it from the next start."""
    class _Unstoppable(_FakePopen):
        def terminate(self):
            raise OSError("access denied")

    pidp = tmp_path / "flask.pid"
    spec = orch.ChildSpec(name="flask", argv=[], pid_path=pidp)
    proc = _Unstoppable([])
    pidfile.write_pid(pidp, proc.pid)

    orch.stop_child(spec, proc)

    assert pidp.exists() is True


def test_child_alive_false_when_published_heartbeat_is_stale(tmp_path):
    """A live PID is not a live child: 19336 was recycled by conhost while the
    ingestor's own status file sat 17 h stale."""
    pidp = tmp_path / "market_ingestor.pid"
    spec = orch.ChildSpec(name="ingestor", argv=[], pid_path=pidp,
                          status_path=_status(tmp_path / "s.json", 17 * 3600))
    pidfile.write_pid(pidp, os.getpid())          # PID genuinely alive
    assert orch.child_alive(spec) is False


def test_child_alive_true_when_published_heartbeat_is_fresh(tmp_path):
    pidp = tmp_path / "market_ingestor.pid"
    spec = orch.ChildSpec(name="ingestor", argv=[], pid_path=pidp,
                          status_path=_status(tmp_path / "s.json", 5.0))
    pidfile.write_pid(pidp, os.getpid())
    assert orch.child_alive(spec) is True


def test_child_alive_falls_back_to_pid_when_status_file_absent(tmp_path):
    """Never spawn a second single-writer because a status file is missing."""
    pidp = tmp_path / "market_ingestor.pid"
    spec = orch.ChildSpec(name="ingestor", argv=[], pid_path=pidp,
                          status_path=tmp_path / "absent.json")
    pidfile.write_pid(pidp, os.getpid())
    assert orch.child_alive(spec) is True


def test_child_alive_trusts_the_published_pid_over_a_clobbered_pidfile(tmp_path):
    """2026-09-09 and 2026-09-15: one false negative made the supervisor spawn a
    duplicate ingestor, spawn() overwrote the pidfile with its PID, the duplicate
    died on the port-5555 bind, and the pidfile named a dead process forever —
    a respawn every ~20 s beside a healthy incumbent. The status file is written
    by the child about itself and never by the supervisor."""
    pidp = tmp_path / "market_ingestor.pid"
    pidfile.write_pid(pidp, _dead_pid())          # clobbered by a doomed duplicate
    spec = orch.ChildSpec(name="ingestor", argv=[], pid_path=pidp,
                          status_path=_status(tmp_path / "s.json", 1.0, pid=os.getpid()))
    assert orch.child_alive(spec) is True


def test_child_alive_false_when_the_published_pid_was_recycled_after_the_last_status_write(
        tmp_path, monkeypatch):
    """ts_combo is natively locked but read through the pid it publishes. A
    process created after the child's last status write is not the child: the
    rule pidfile.lock_alive applies to locks, and _sweep_pid already applies."""
    status = _status(tmp_path / "status.json", 5.0, pid=os.getpid())
    spec = orch.ChildSpec(name="ts_combo", argv=[], native_lock=tmp_path / "combo.pid",
                          status_path=status, status_max_age_s=300.0)
    written = status.stat().st_mtime
    monkeypatch.setattr(orch.pidfile, "process_started_at", lambda pid: written + 60)
    assert orch.child_alive(spec) is False


def test_child_alive_false_when_the_published_pid_is_dead(tmp_path):
    """The mirror: a fresh heartbeat from a child that has since exited is dead,
    even if the pidfile's PID was recycled by another live process."""
    pidp = tmp_path / "market_ingestor.pid"
    pidfile.write_pid(pidp, os.getpid())
    spec = orch.ChildSpec(name="ingestor", argv=[], pid_path=pidp,
                          status_path=_status(tmp_path / "s.json", 1.0, pid=_dead_pid()))
    assert orch.child_alive(spec) is False


# --------------------------------------------------------------------------- #
# Supervision gap (2026-09-08): the session stopped mid-window and was never
# revived, while the supervise loop ran on reporting nothing wrong.
# --------------------------------------------------------------------------- #

class _DeadProc:
    """A child that exited cleanly — poll() is 0, not None."""
    pid = 4321

    def poll(self):
        return 0


def _supervisor(alive, **kw):
    spawned = []

    def spawn(spec):
        spawned.append(spec.name)
        return _FakePopen(spec.argv)

    started = kw.pop("started")
    sup = orch.Supervisor(started=started, spawn=spawn,
                          child_alive=lambda spec: alive.get(spec.name, False),
                          stopper=lambda spec, proc: None, **kw)
    return sup, spawned


def test_adopted_child_that_dies_is_restarted():
    """The 2026-09-08 hole: tick() iterated only children this process SPAWNED,
    so an adopted session could exit and never be revived."""
    started = {}
    sup, spawned = _supervisor({"session": True}, started=started,
                               spawn_grace_s=0.0)
    sup.adopt(orch.CHILDREN["session"])          # adopted: registered, no handle
    assert "session" in started

    sup.tick()
    assert spawned == []                          # alive -> untouched

    sup2, spawned2 = _supervisor({"session": False}, started=started,
                                 spawn_grace_s=0.0)
    sup2.tick()
    assert spawned2 == ["session"]                # gone -> revived


def test_cleanly_exited_child_is_restarted():
    """A clean exit leaves poll() == 0. The old test was
    `proc_dead and not child_alive`, which needed a proc handle to notice —
    liveness now comes from the child's own lock, which covers both."""
    started = {"session": _DeadProc()}
    sup, spawned = _supervisor({"session": False}, started=started,
                               spawn_grace_s=0.0)
    sup.tick()
    assert spawned == ["session"]


def test_spawn_grace_prevents_a_respawn_storm():
    """Liveness is read from a lock the child writes at startup, so a freshly
    spawned child reads as dead until it does. Without a grace window the
    supervisor would respawn it every tick."""
    started = {}
    sup, spawned = _supervisor({"session": False}, started=started,
                               spawn_grace_s=300.0)
    sup.adopt(orch.CHILDREN["session"])
    sup.tick()
    assert spawned == ["session"]                 # first revival
    sup.tick()
    sup.tick()
    assert spawned == ["session"]                 # still inside the grace window


# --------------------------------------------------------------------------- #
# Restart storm (2026-12-01 → 12-11): the wall poller was restarted every ~20 s,
# about 1,000 times a session for eight sessions, and nothing reached the operator.
# --------------------------------------------------------------------------- #

def _storm(alive, **kw):
    alerts = []
    sup, spawned = _supervisor(alive, started={"wall_poller": None},
                               spawn_grace_s=0.0, alert=alerts.append, **kw)
    return sup, spawned, alerts


def test_a_restart_storm_alerts_once_at_the_threshold():
    sup, spawned, alerts = _storm({"wall_poller": False})
    for _ in range(orch.RESTART_ALERT_AFTER - 1):
        sup.tick()
    assert alerts == []
    sup.tick()
    assert len(alerts) == 1
    assert f"wall_poller restarted {orch.RESTART_ALERT_AFTER} times in a row" in alerts[0]
    for _ in range(20):
        sup.tick()
    assert len(alerts) == 1                           # once per storm, not every tick
    assert len(spawned) == orch.RESTART_ALERT_AFTER + 20   # the restarts go on


def test_a_child_seen_alive_ends_the_streak_and_a_new_storm_alerts_again():
    alive = {"wall_poller": False}
    sup, _, alerts = _storm(alive)
    for _ in range(orch.RESTART_ALERT_AFTER - 1):
        sup.tick()
    alive["wall_poller"] = True
    sup.tick()                                        # it came up: the streak ends
    alive["wall_poller"] = False
    for _ in range(orch.RESTART_ALERT_AFTER - 1):
        sup.tick()
    assert alerts == []                               # never N in a row
    sup.tick()
    assert len(alerts) == 1


def test_the_alert_goes_out_even_when_the_respawn_itself_fails():
    """12-10: respawns failed with WinError 8 / 1450 (out of memory). A raising
    spawn aborts the tick, so the alert cannot wait until after it."""
    alerts = []

    def failing_spawn(spec):
        raise OSError(1450, "Insufficient system resources exist")

    sup = orch.Supervisor(started={"wall_poller": None}, spawn=failing_spawn,
                          child_alive=lambda spec: False, stopper=lambda spec, proc: None,
                          spawn_grace_s=0.0, alert=alerts.append)
    for _ in range(orch.RESTART_ALERT_AFTER):
        with pytest.raises(OSError):
            sup.tick()
    assert len(alerts) == 1


def test_a_failed_alert_does_not_stop_the_restart():
    def broken(text):
        raise RuntimeError("telegram unreachable")

    sup, spawned = _supervisor({"wall_poller": False}, started={"wall_poller": None},
                               spawn_grace_s=0.0, alert=broken)
    for _ in range(orch.RESTART_ALERT_AFTER):
        sup.tick()
    assert len(spawned) == orch.RESTART_ALERT_AFTER


def test_the_default_alert_is_the_eod_telegram_sender(monkeypatch):
    from core.scheduler import eod_telegram
    sent = []
    monkeypatch.setattr(eod_telegram, "send_sync", sent.append)
    sup, _ = _supervisor({"wall_poller": False}, started={"wall_poller": None},
                         spawn_grace_s=0.0)
    for _ in range(orch.RESTART_ALERT_AFTER):
        sup.tick()
    assert len(sent) == 1


def test_first_tick_does_not_respawn_children_the_start_sequence_just_spawned():
    """2026-10-14: eod and wall_poller (natively locked, lock written seconds
    after start) were spawned by the start sequence and respawned by the very
    first tick as "not alive". The duplicate refused the lock and exited, the
    handle kept pointing at it, and the original outlived the 15:50 shutdown
    with the console window attached."""
    started, spawned = {}, []

    def live_spawn(spec, **kw):
        spawned.append(spec.name)
        proc = _FakePopen(spec.argv)
        started[spec.name] = proc
        return proc

    deps, _ = _deps(spawn=live_spawn, child_alive=lambda spec: False)  # locks not written yet
    sup = orch.Supervisor(started=started, spawn=live_spawn,
                          child_alive=lambda spec: False,
                          stopper=lambda spec, proc: None)
    orch._wire_supervisor(deps, sup)

    assert orch.start_sequence(deps) == "started"
    sup.tick()

    assert sorted(spawned) == sorted(set(spawned))          # nobody spawned twice
    assert {"eod", "wall_poller"} <= set(spawned)


def test_shutdown_skips_an_adopted_child_with_no_handle():
    """An adopted, natively-locked child has no pidfile and so no handle;
    shutdown must skip it rather than raise on None."""
    stopped = []
    started = {"poller": None, "session": _DeadProc()}
    sup = orch.Supervisor(started=started, spawn=lambda spec: None,
                          child_alive=lambda spec: True,
                          stopper=lambda spec, proc: stopped.append(spec.name))
    sup.shutdown()
    assert stopped == ["session"]


# --------------------------------------------------------------------------- #
# Instrument-master refresh (2026-09-15): run_refresh had no caller, and the
# OAuth-callback backstop is skipped by a surviving token or a CLI login, so
# snapshots stopped at 2026-09-08 while four sessions ran.
# --------------------------------------------------------------------------- #
def test_master_refreshed_before_any_child_spawns():
    """The chain poller resolves expiries from the master, and Flask's OAuth
    callback writes it — refresh before either exists."""
    deps, calls = _deps()
    assert orch.start_sequence(deps) == "started"
    events = calls["events"]
    assert events[0] == "refresh_master"
    assert events.count("refresh_master") == 1
    assert events.index("refresh_master") < events.index("flask") < events.index("poller")


def test_stop_file_refuses_before_master_refresh():
    deps, calls = _deps(stop_present=lambda: True)
    assert orch.start_sequence(deps) == "blocked:stop"
    assert calls["events"] == []


def _master(tmp_path, mtime: datetime) -> Path:
    db = tmp_path / "nse_fo_instruments.duckdb"
    db.write_bytes(b"")
    os.utime(db, (mtime.timestamp(), mtime.timestamp()))
    return db


def test_refresh_master_runs_when_master_is_from_a_previous_day(tmp_path):
    db = _master(tmp_path, datetime(2026, 9, 8, 9, 27))
    seen = []
    orch._refresh_master(db_path=db, run=lambda db_path: seen.append(db_path) or 0,
                         now=datetime(2026, 9, 15, 9, 10))
    assert seen == [db]


def test_refresh_master_runs_when_master_is_absent(tmp_path):
    seen = []
    orch._refresh_master(db_path=tmp_path / "absent.duckdb",
                         run=lambda db_path: seen.append(db_path) or 0,
                         now=datetime(2026, 9, 15, 9, 10))
    assert len(seen) == 1


def test_refresh_master_skips_when_already_refreshed_today(tmp_path):
    """A mid-session restart must not rewrite the store under live readers."""
    db = _master(tmp_path, datetime(2026, 9, 15, 9, 5))
    seen = []
    orch._refresh_master(db_path=db, run=lambda db_path: seen.append(db_path) or 0,
                         now=datetime(2026, 9, 15, 11, 40))
    assert seen == []


def test_refresh_master_failure_is_non_blocking(tmp_path, caplog):
    db = _master(tmp_path, datetime(2026, 9, 8, 9, 27))

    def boom(db_path):
        raise OSError("database is locked")

    orch._refresh_master(db_path=db, run=boom, now=datetime(2026, 9, 15, 9, 10))
    orch._refresh_master(db_path=db, run=lambda db_path: 3, now=datetime(2026, 9, 15, 9, 10))
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("database is locked" in w for w in warnings)
    assert any("exit 3" in w for w in warnings)


def test_refresh_master_survives_a_broken_import(tmp_path, monkeypatch, caplog):
    """The refresh module pulls in duckdb/pyarrow; a broken install must cost one
    refresh, not raise out of start_sequence before Flask exists."""
    import scripts
    # `from scripts import x` reads the package attribute first, which an earlier
    # test's import leaves behind — clear both so the import really fails.
    monkeypatch.setitem(sys.modules, "scripts.fetch_instrument_master", None)
    monkeypatch.delattr(scripts, "fetch_instrument_master", raising=False)
    orch._refresh_master(db_path=tmp_path / "absent.duckdb", now=datetime(2026, 9, 15, 9, 10))
    assert any(r.levelname == "WARNING" for r in caplog.records)


def test_child_alive_false_when_native_lock_pid_was_recycled(tmp_path):
    """A stale poller lock whose PID now belongs to another process (msedge,
    2026-09-21) must read dead so the poller is spawned, not adopted."""
    lock = tmp_path / "chain_poller.pid"
    spec = orch.ChildSpec(name="poller", argv=[], native_lock=lock)
    pidfile.write_pid(lock, os.getpid())
    t = time.time() - 30 * 86400
    os.utime(lock, (t, t))
    assert orch.child_alive(spec) is False


# --------------------------------------------------------------------------- #
# TS Basis Daily combo paper book — supervised, EOD-driven, ungated
# --------------------------------------------------------------------------- #
def test_ts_combo_is_a_native_locked_child_with_heartbeat():
    spec = orch.CHILDREN["ts_combo"]
    assert spec.native_lock is not None and spec.pid_path is None
    assert spec.status_path is not None and spec.status_max_age_s >= 120
    assert "ts_basis_daily_combo_forward.py" in spec.argv[-1]


def test_ts_combo_starts_before_the_token_gate():
    deps, calls = _deps(token_fresh=lambda: False)
    assert orch.start_sequence(deps, token_timeout_s=0.0) == "timeout:token"
    assert calls["spawned"][:2] == ["flask", "ts_combo"]


def test_ts_combo_not_spawned_when_stop_file_present():
    deps, calls = _deps(stop_present=lambda: True)
    orch.start_sequence(deps)
    assert "ts_combo" not in calls["spawned"]


def test_stop_skips_ts_combo_and_eod(stop_env):
    orch._cmd_stop()
    assert "ts_combo" not in stop_env and "eod" not in stop_env


# --------------------------------------------------------------------------- #
# Phone approval — the token wait always reports its outcome for cleanup
# --------------------------------------------------------------------------- #
def test_token_wait_done_reports_success_after_login():
    fresh = iter([False, False, True])
    done = []
    deps, calls = _deps(token_fresh=lambda: next(fresh), token_wait_done=done.append)
    assert orch.start_sequence(deps) == "started"
    assert calls["login"] == 1 and done == [True]


def test_token_wait_done_reports_timeout():
    done = []
    deps, _ = _deps(token_fresh=lambda: False, token_wait_done=done.append)
    assert orch.start_sequence(deps, token_timeout_s=0.0) == "timeout:token"
    assert done == [False]


def test_token_wait_done_runs_on_interrupt():
    done = []

    def interrupted(_):
        raise KeyboardInterrupt

    deps, _ = _deps(token_fresh=lambda: False, sleep=interrupted,
                    token_wait_done=done.append)
    with pytest.raises(KeyboardInterrupt):
        orch.start_sequence(deps)
    assert done == [False]


def test_token_wait_alerts_every_interval_until_the_token_arrives():
    waits = []
    ticks = {"n": 0}

    def fresh():
        ticks["n"] += 1
        return ticks["n"] > 1000

    deps, _ = _deps(token_fresh=fresh, token_waiting=waits.append,
                    sleep=lambda s: None)
    assert orch.start_sequence(deps, token_timeout_s=10 ** 6) == "started"
    assert waits == [600.0, 1200.0, 1800.0]


def test_cmd_start_exits_nonzero_when_interrupted_before_the_stack_is_up(monkeypatch):
    monkeypatch.setattr(orch.pidfile, "acquire_lock", lambda p: True)
    monkeypatch.setattr(orch.pidfile, "release_lock", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_disable_quickedit", lambda: True)
    monkeypatch.setattr(orch.Supervisor, "shutdown", lambda self: None)

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    deps, _ = _deps()
    monkeypatch.setattr(orch, "_live_deps", lambda started: deps)
    monkeypatch.setattr(orch, "start_sequence", interrupted)
    assert orch._cmd_start(dry_run=False) == 1


def test_cmd_start_exits_zero_when_interrupted_after_the_stack_is_up(monkeypatch):
    monkeypatch.setattr(orch.pidfile, "acquire_lock", lambda p: True)
    monkeypatch.setattr(orch.pidfile, "release_lock", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_disable_quickedit", lambda: True)
    monkeypatch.setattr(orch.Supervisor, "shutdown", lambda self: None)
    deps, _ = _deps()
    monkeypatch.setattr(orch, "_live_deps", lambda started: deps)
    monkeypatch.setattr(orch, "start_sequence", lambda d, **k: "started")

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(orch, "supervise_until_day_end", interrupted)
    assert orch._cmd_start(dry_run=False) == 0


def test_token_wait_done_not_called_when_token_already_fresh():
    done = []
    deps, calls = _deps(token_wait_done=done.append)
    orch.start_sequence(deps)
    assert calls["login"] == 0 and done == []


def test_cmd_start_allows_a_long_wait_for_phone_approval():
    assert orch.TOKEN_TIMEOUT_S >= 2 * 3600


def test_quickedit_off_clears_quickedit_and_sets_extended_flags():
    # 0x1F7 is a typical cmd.exe input mode with QuickEdit (0x40) on.
    mode = orch._quickedit_off(0x1F7)
    assert mode & 0x40 == 0
    assert mode & 0x80
    assert mode & 0x1 and mode & 0x20   # other input flags untouched


def test_disable_quickedit_is_noop_without_a_console(monkeypatch):
    monkeypatch.setattr(orch.os, "name", "posix")
    assert orch._disable_quickedit() is False


def _token_after(polls):
    n = {"i": 0}

    def fresh():
        n["i"] += 1
        return n["i"] > polls
    return fresh


def _browser_deps(phone_ok, polls):
    browser = []
    deps, calls = _deps(token_fresh=_token_after(polls),
                        open_login=lambda: phone_ok,
                        open_browser=lambda: browser.append(1))
    return deps, browser


def test_phone_approval_skips_browser_when_token_arrives_in_time():
    deps, browser = _browser_deps(phone_ok=True, polls=10)
    assert orch.start_sequence(deps, poll_s=2.0) == "started"
    assert browser == []


def test_browser_opens_once_after_ten_minutes_without_approval():
    deps, browser = _browser_deps(phone_ok=True, polls=400)   # ~13 min at 2 s
    assert orch.start_sequence(deps, poll_s=2.0,
                               token_timeout_s=orch.TOKEN_TIMEOUT_S) == "started"
    assert browser == [1]


def test_browser_opens_at_once_when_phone_approval_unavailable():
    deps, browser = _browser_deps(phone_ok=False, polls=2)
    assert orch.start_sequence(deps, poll_s=2.0) == "started"
    assert browser == [1]


# --- end-of-day stop -------------------------------------------------------
# Until 2026-10-07 the supervise loop only ended on Ctrl+C. On 10-06 nobody
# pressed it, the 10-07 09:10 scheduled start was refused (MultipleInstances=
# IgnoreNew), and the day-old stack ran with an expired token and a latched
# kill switch.

from datetime import date


def test_day_over_flips_at_the_cutoff_on_the_start_date():
    d = date(2026, 10, 6)
    assert not orch.day_over(d, datetime(2026, 10, 6, 15, 49, 59))
    assert orch.day_over(d, datetime(2026, 10, 6, 15, 50))


def test_day_over_after_a_date_rollover():
    assert orch.day_over(date(2026, 10, 6), datetime(2026, 10, 7, 9, 10))


class _FakeSup:
    def __init__(self):
        self.ticks = 0
        self.shutdowns = 0

    def tick(self):
        self.ticks += 1

    def shutdown(self):
        self.shutdowns += 1


def test_supervise_ticks_until_day_end_then_shuts_down_once():
    sup = _FakeSup()
    clock = iter([datetime(2026, 10, 6, 15, 48), datetime(2026, 10, 6, 15, 49),
                  datetime(2026, 10, 6, 15, 50)])
    orch.supervise_until_day_end(sup, date(2026, 10, 6),
                                 now=lambda: next(clock), sleep=lambda s: None)
    assert (sup.ticks, sup.shutdowns) == (2, 1)


def test_a_stop_request_ends_supervision_and_shuts_down_once():
    sup = _FakeSup()
    requested = iter([False, False, True])
    orch.supervise_until_day_end(sup, date(2026, 10, 6),
                                 now=lambda: datetime(2026, 10, 6, 11, 0),
                                 sleep=lambda s: None, stop_requested=lambda: next(requested))
    assert (sup.ticks, sup.shutdowns) == (2, 1)


def test_supervise_reads_the_stop_request_file_by_default():
    # Production passes no stop_requested; the default must read STOP_REQUEST.
    orch.STOP_REQUEST.write_text("x", encoding="utf-8")
    sup = _FakeSup()
    clock = iter([datetime(2026, 10, 6, 11, 0), datetime(2026, 10, 6, 15, 50)])
    orch.supervise_until_day_end(sup, date(2026, 10, 6),
                                 now=lambda: next(clock), sleep=lambda s: None)
    assert (sup.ticks, sup.shutdowns) == (0, 1)


def test_supervise_shuts_down_immediately_when_already_past_day_end():
    sup = _FakeSup()
    orch.supervise_until_day_end(sup, date(2026, 10, 6),
                                 now=lambda: datetime(2026, 10, 7, 9, 10),
                                 sleep=lambda s: None)
    assert (sup.ticks, sup.shutdowns) == (0, 1)


class _FlakySup(_FakeSup):
    def tick(self):
        super().tick()
        if self.ticks == 1:
            raise OSError("respawn failed")


def test_supervise_survives_a_failed_tick_and_still_shuts_down():
    sup = _FlakySup()
    clock = iter([datetime(2026, 10, 6, 15, 48), datetime(2026, 10, 6, 15, 49),
                  datetime(2026, 10, 6, 15, 50)])
    orch.supervise_until_day_end(sup, date(2026, 10, 6),
                                 now=lambda: next(clock), sleep=lambda s: None)
    assert (sup.ticks, sup.shutdowns) == (2, 1)


def test_shutdown_stops_each_child_once_even_if_called_twice():
    stopped = []
    sup = orch.Supervisor(started={"flask": object(), "session": object()},
                          stopper=lambda spec, proc: stopped.append(spec.name))
    sup.shutdown()
    sup.shutdown()
    assert sorted(stopped) == ["flask", "session"]


def test_cmd_start_supervises_to_day_end_and_releases_the_lock(monkeypatch):
    calls = {"released": 0}
    monkeypatch.setattr(orch.pidfile, "acquire_lock", lambda p: True)
    monkeypatch.setattr(orch.pidfile, "release_lock",
                        lambda *a, **k: calls.__setitem__("released", calls["released"] + 1))
    monkeypatch.setattr(orch, "_disable_quickedit", lambda: True)

    class _Deps:
        now = staticmethod(lambda: datetime(2026, 10, 6, 9, 15))
        supervise = adopt = None
        spawn = staticmethod(lambda spec: None)
        sleep = staticmethod(lambda s: None)

    monkeypatch.setattr(orch, "_live_deps", lambda started: _Deps())
    monkeypatch.setattr(orch, "start_sequence", lambda deps, **k: "started")
    seen = {}
    monkeypatch.setattr(orch, "supervise_until_day_end",
                        lambda sup, started_on: seen.update(started_on=started_on))

    assert orch._cmd_start(dry_run=False) == 0
    assert seen["started_on"] == date(2026, 10, 6)
    assert calls["released"] == 1


def test_cmd_start_releases_the_lock_when_supervision_raises(monkeypatch):
    released = []
    monkeypatch.setattr(orch.pidfile, "acquire_lock", lambda p: True)
    monkeypatch.setattr(orch.pidfile, "release_lock", lambda *a, **k: released.append(1))
    monkeypatch.setattr(orch, "_disable_quickedit", lambda: True)

    class _Deps:
        now = staticmethod(lambda: datetime(2026, 10, 6, 9, 15))
        supervise = adopt = None
        spawn = staticmethod(lambda spec: None)
        sleep = staticmethod(lambda s: None)

    monkeypatch.setattr(orch, "_live_deps", lambda started: _Deps())
    monkeypatch.setattr(orch, "start_sequence", lambda deps, **k: "started")

    def _boom(sup, started_on):
        raise RuntimeError("boom")

    monkeypatch.setattr(orch, "supervise_until_day_end", _boom)
    with pytest.raises(RuntimeError):
        orch._cmd_start(dry_run=False)
    assert released == [1]


# --------------------------------------------------------------------------- #
# Profiles — "trading" runs only what the paper/live trading path needs
# --------------------------------------------------------------------------- #
def test_full_profile_leaves_deps_untouched():
    deps, _ = _deps()
    catchup = deps.dispatch_catchup
    orch._apply_profile(deps, "full")
    assert deps.dispatch_catchup is catchup
    assert all(deps.enabled(name) for name in orch.CHILDREN)


def test_trading_profile_never_starts_the_research_children():
    deps, calls = _deps(child_alive=lambda spec: False)
    orch._apply_profile(deps, "trading")
    assert orch.start_sequence(deps) == "started"
    assert "ts_combo" not in calls["spawned"]
    assert "eod" not in calls["spawned"]
    assert {"flask", "ingestor", "poller", "session", "wall_poller"} <= set(calls["spawned"])


def test_trading_profile_catchup_is_the_seed_refresh_not_bhavcopy(tmp_path, monkeypatch):
    spawned = []
    monkeypatch.setattr(orch.subprocess, "Popen",
                        lambda argv, **kw: spawned.append(argv) or _FakePopen(argv))
    monkeypatch.setattr(orch, "CATCHUP_STAMP", tmp_path / "s.json")
    monkeypatch.setattr(orch, "CATCHUP_LOG_DIR", tmp_path)
    deps, _ = _deps()
    orch._apply_profile(deps, "trading")
    deps.dispatch_catchup()
    assert len(spawned) == 1
    assert spawned[0][-2:] == [str(orch.ROOT / "scripts" / "bootstrap.py"), "seed"]


@pytest.fixture(autouse=True)
def _no_repo_dotenv(monkeypatch):
    # _resolve_profile loads the repo's .env; on the ops machine that would put the
    # live TELEGRAM_TOKEN back into os.environ for the rest of the test session.
    monkeypatch.setattr(orch, "load_dotenv", lambda *a, **k: False)


def test_resolve_profile_cli_beats_env(monkeypatch):
    monkeypatch.setenv("NIFTY_PROFILE", "trading")
    assert orch._resolve_profile("full") == "full"
    assert orch._resolve_profile(None) == "trading"


def test_resolve_profile_defaults_to_full(monkeypatch):
    monkeypatch.delenv("NIFTY_PROFILE", raising=False)
    assert orch._resolve_profile(None) == "full"


def test_resolve_profile_rejects_unknown(monkeypatch):
    monkeypatch.setenv("NIFTY_PROFILE", "yolo")
    with pytest.raises(SystemExit):
        orch._resolve_profile(None)


def test_cmd_start_clears_a_stale_stop_request(monkeypatch):
    orch.STOP_REQUEST.write_text("left by an interrupted stop", encoding="utf-8")
    monkeypatch.setattr(orch.pidfile, "acquire_lock", lambda p: True)
    monkeypatch.setattr(orch.pidfile, "release_lock", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_disable_quickedit", lambda: True)

    class _Deps:
        now = staticmethod(lambda: datetime(2026, 10, 6, 9, 15))
        supervise = adopt = None
        spawn = staticmethod(lambda spec: None)
        sleep = staticmethod(lambda s: None)

    monkeypatch.setattr(orch, "_live_deps", lambda started: _Deps())
    seen = {}
    monkeypatch.setattr(orch, "start_sequence",
                        lambda deps, **k: seen.update(request=orch.STOP_REQUEST.exists()) or "x")

    orch._cmd_start(dry_run=False)

    assert seen["request"] is False


def test_a_refused_second_start_leaves_the_running_orchestrators_request(monkeypatch):
    orch.STOP_REQUEST.write_text("x", encoding="utf-8")
    monkeypatch.setattr(orch.pidfile, "acquire_lock", lambda p: False)

    assert orch._cmd_start(dry_run=False) == 1

    assert orch.STOP_REQUEST.exists()


def test_a_stop_request_during_the_start_sequence_ends_the_start(monkeypatch):
    monkeypatch.setattr(orch.pidfile, "acquire_lock", lambda p: True)
    monkeypatch.setattr(orch.pidfile, "release_lock", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_disable_quickedit", lambda: True)
    done, shutdowns = [], []

    def stop_arrives(seconds):              # `stop` runs while the token wait polls
        orch.STOP_REQUEST.write_text("x", encoding="utf-8")

    deps, calls = _deps(token_fresh=lambda: False, sleep=stop_arrives,
                        token_wait_done=done.append)
    monkeypatch.setattr(orch, "_live_deps", lambda started: deps)
    monkeypatch.setattr(orch.Supervisor, "shutdown", lambda self: shutdowns.append(1))
    monkeypatch.setattr(orch, "supervise_until_day_end",
                        lambda *a, **k: pytest.fail("supervised after a stop request"))

    assert orch._cmd_start(dry_run=False) == 0

    assert shutdowns == [1]
    assert done == [False]                  # the token-wait cleanup still ran
    assert "ingestor" not in calls["spawned"]
