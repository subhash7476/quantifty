"""One run of the download job: download, look, try once more, build, tell.

The second try has to come before the builds: on 2026-12-21 sixteen names failed to download
and the TS Basis Daily build refused to run over the gap, so filling it afterwards would have
repaired the prices and not the signals.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import scripts.download_all_data as D  # noqa: E402
from scripts.ops.download_check import Check  # noqa: E402

ALL_IN = [Check("Equity prices", True, "2,954 rows"), Check("1-minute bars", True, "238 of 238 names")]
GAP = [ALL_IN[0], Check("1-minute bars", False, "222 of 238 names, without ABB")]


@pytest.fixture()
def job(monkeypatch):
    """The real `_main` and `_run` around stand-in steps. Set `looks` (what each look at the
    stores finds, the last one repeating) and `codes` (exit codes per step, likewise)."""
    j = SimpleNamespace(events=[], sent=[], looks=[ALL_IN], codes={}, delivered=True, bars_wanted=[])

    def following(values):
        return values.pop(0) if len(values) > 1 else values[0]

    def look(day, one_minute=True):
        assert day == date(2026, 12, 21)
        j.events.append("look")
        j.bars_wanted.append(one_minute)
        return following(j.looks)

    def step(label):
        def run(*_):
            j.events.append(label)
            return D._run(Path(f"{label}.py"), label=label)
        return run

    monkeypatch.setattr(D, "STEP_OK", {})
    monkeypatch.setattr(D.subprocess, "run", lambda cmd, **_: SimpleNamespace(
        returncode=following(j.codes.get(Path(cmd[1]).stem, [0]))))
    monkeypatch.setattr(D, "download_data", step("download"))
    monkeypatch.setattr(D, "build_derived", step("build"))
    monkeypatch.setattr(D, "refresh_strategies", step("signals"))
    monkeypatch.setattr(D.download_check, "expected_session", lambda now: date(2026, 12, 21))
    monkeypatch.setattr(D.download_check, "check_downloads", look)
    monkeypatch.setattr(D.download_check, "check_builds", lambda day: [])
    monkeypatch.setattr(D.time, "sleep", lambda s: j.events.append(f"wait {s}"))
    monkeypatch.setattr(D, "_notify", lambda text: j.sent.append(text) or j.delivered)

    def run(*flags):
        monkeypatch.setattr(sys, "argv", ["download_all_data.py", *flags])
        return D._main()

    j.run = run
    return j


def test_a_good_night_downloads_once_and_sends_one_message(job):
    assert job.run("--notify") == 0
    assert job.events == ["download", "look", "build", "signals", "look"]
    assert len(job.sent) == 1 and job.sent[0].startswith("DOWNLOAD OK: Mon 21 Dec 2026")


def test_a_gap_is_downloaded_again_before_the_signals_are_built(job):
    job.looks = [GAP, ALL_IN]
    assert job.run("--notify") == 0
    assert job.events == ["download", "look", "wait 600", "download", "build", "signals", "look"]
    assert len(job.sent) == 1 and job.sent[0].startswith("DOWNLOAD OK")


def test_a_gap_that_stays_is_reported_once_and_the_builds_still_run(job):
    job.looks = [GAP]
    assert job.run("--notify") == D.EXIT_REPORTED
    assert job.events.count("download") == 2 and "signals" in job.events
    assert len(job.sent) == 1 and "- 1-minute bars: 222 of 238 names" in job.sent[0]


def test_a_failed_download_step_is_run_again_and_forgotten_once_it_works(job):
    job.codes = {"download": [1, 0]}
    assert job.run("--notify") == 0
    assert job.events.count("download") == 2
    assert job.sent[0].startswith("DOWNLOAD OK")


def test_a_failed_build_is_named_and_starts_no_second_download(job):
    job.codes = {"signals": [1]}
    assert job.run("--notify") == D.EXIT_REPORTED
    assert job.events.count("download") == 1
    assert "Failed steps: signals" in job.sent[0]


def test_an_undelivered_problem_leaves_the_general_alert_its_chance(job, capsys):
    job.looks, job.delivered = [GAP], False
    assert job.run("--notify") == 1
    assert "NOT delivered" in capsys.readouterr().out


def test_an_undelivered_good_message_does_not_turn_a_good_night_bad(job, capsys):
    job.delivered = False
    assert job.run("--notify") == 0
    assert "NOT delivered" in capsys.readouterr().out


def test_a_run_by_hand_shows_the_gap_and_neither_waits_nor_sends(job, capsys):
    job.looks = [GAP]
    assert job.run() == 1
    assert job.events == ["download", "build", "signals", "look"]
    assert job.sent == []
    assert "DOWNLOAD PROBLEM" in capsys.readouterr().out


def test_a_build_only_run_downloads_nothing(job):
    assert job.run("--build-only", "--notify") == 0
    assert job.events == ["build", "signals", "look"]


def test_the_morning_catch_up_is_silent_when_nothing_was_missing(job):
    assert job.run("--download-only", "--notify") == 0
    assert job.events == ["look", "download", "look"]
    assert job.sent == []


def test_the_morning_catch_up_tells_what_it_filled(job):
    job.looks = [GAP, ALL_IN]
    assert job.run("--download-only", "--notify") == 0
    assert job.events == ["look", "download", "look"]
    assert len(job.sent) == 1 and job.sent[0].startswith("MORNING DOWNLOAD OK")
    assert "Filled now: 1-minute bars" in job.sent[0]


def test_the_morning_catch_up_tells_what_is_still_missing_without_a_second_try(job):
    job.looks = [GAP]
    assert job.run("--download-only", "--notify") == D.EXIT_REPORTED
    assert job.events == ["look", "download", "look"]
    assert len(job.sent) == 1 and job.sent[0].startswith("MORNING DOWNLOAD PROBLEM")


def test_the_morning_catch_up_tells_of_a_failed_step_even_with_every_store_full(job):
    # Five of them failed in the autumn of 2026 and nobody was told.
    job.codes = {"download": [1]}
    assert job.run("--download-only", "--notify") == D.EXIT_REPORTED
    assert len(job.sent) == 1 and "Failed steps: download" in job.sent[0]


@pytest.mark.parametrize("flags, messages", [(["--download-only", "--notify"], 1),
                                             (["--notify"], 0), (["--download-only"], 0)])
def test_a_crashed_morning_catch_up_is_reported(monkeypatch, tmp_path, flags, messages):
    # Nobody reads its exit code. For the 22:00 run run_if_session.py sends the general alert.
    sent = []

    def crash():
        raise OSError("a store is in use")

    monkeypatch.setattr(D, "RUN_LOCK", tmp_path / "run.pid")
    monkeypatch.setattr(D, "_main", crash)
    monkeypatch.setattr(D, "_notify", lambda text: sent.append(text) or True)
    monkeypatch.setattr(sys, "argv", ["download_all_data.py", *flags])
    with pytest.raises(OSError):
        D.main()
    assert len(sent) == messages
    assert all(text.startswith("MORNING DOWNLOAD PROBLEM") and "OSError" in text for text in sent)
    assert not D.RUN_LOCK.exists()


def test_a_full_history_run_does_not_hide_a_failed_step_behind_a_short_second_try(job):
    job.codes = {"download": [1, 0]}
    assert job.run("--full", "--notify") == D.EXIT_REPORTED
    assert job.events.count("download") == 1
    assert "Failed steps: download" in job.sent[0]


def test_a_run_without_1m_bars_does_not_ask_for_them(job):
    job.run("--skip-1m")
    assert set(job.bars_wanted) == {False}


@pytest.mark.parametrize("answers, delivered, tries", [([True], True, 1), ([False, True], True, 2),
                                                       ([False, False, False], False, 3)])
def test_the_message_is_sent_again_when_the_connection_drops(monkeypatch, answers, delivered, tries):
    from core.scheduler import eod_telegram
    sent = []
    monkeypatch.setattr("dotenv.load_dotenv", lambda path: None)
    monkeypatch.setattr(eod_telegram, "send_sync", lambda text: sent.append(text) or answers[len(sent) - 1])
    monkeypatch.setattr(D.time, "sleep", lambda s: None)
    assert D._notify("hello") is delivered
    assert sent == ["hello"] * tries


def test_a_step_that_runs_out_of_time_counts_as_failed(monkeypatch, tmp_path):
    slow = tmp_path / "slow.py"
    slow.write_text("import time; time.sleep(30)")
    monkeypatch.setattr(D, "STEP_OK", {})
    assert D._run(slow, label="slow", timeout=0.5) is False
    assert D.STEP_OK == {"slow": False}


def test_the_mark_step_is_remembered_like_any_other(monkeypatch):
    from scripts.cas import build_cas_category

    def refuse():
        raise RuntimeError("no Cat-I symbols resolved")

    monkeypatch.setattr(D, "STEP_OK", {})
    monkeypatch.setattr(build_cas_category, "build", refuse)
    assert D._mark_cas_synthetic(date(2026, 12, 21)) is False
    assert D.STEP_OK == {"cas-mark": False}
