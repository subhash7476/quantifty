"""Compaction's live-writer check reads the pollers' locks by identity, not bare PID."""
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from scripts.ops import compact_duckdb_stores as compact


@pytest.fixture
def lock(tmp_path, monkeypatch):
    # The live stack on the ops machine runs the real pollers: blank the
    # command-line scan so only the lock decides.
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=""))
    path = tmp_path / "wall_poller.pid"
    monkeypatch.setattr(compact, "PID_FILES", (path,))
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield path, proc
    proc.kill()
    proc.wait()


def test_a_lock_whose_pid_now_belongs_to_another_process_is_no_live_writer(lock):
    path, other = lock
    path.write_text(str(other.pid), encoding="utf-8")
    before = time.time() - 3600                     # written before that process existed
    os.utime(path, (before, before))
    assert compact.live_writers() == []


def test_a_lock_held_by_the_process_that_wrote_it_is_a_live_writer(lock):
    path, holder = lock
    path.write_text(str(holder.pid), encoding="utf-8")
    assert compact.live_writers() == [f"wall_poller.pid (pid {holder.pid})"]
