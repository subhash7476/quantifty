"""The purge refuses only while the wall poller really holds its lock."""
import os
import subprocess
import sys
import time

from scripts.options_wall import purge_synthetic_rows as purge


def test_a_lock_whose_pid_now_belongs_to_another_process_is_no_running_poller(
        tmp_path, monkeypatch):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        lock = tmp_path / "wall_poller.pid"
        lock.write_text(str(other.pid), encoding="utf-8")
        before = time.time() - 3600                 # written before that process existed
        os.utime(lock, (before, before))
        monkeypatch.setattr(purge, "PID_PATH", lock)
        assert purge._poller_alive() is False
    finally:
        other.kill()
        other.wait()
