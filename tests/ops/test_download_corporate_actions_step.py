"""The nightly download must fetch NSE's corporate actions, load them and check the result.

It only re-parsed files placed by hand, so the records stopped at 2026-09-11 and every run
said OK (docs/reports/ops_data/CORPORATE_ACTION_RECORDS_STALE_2026-12-24.md).
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import scripts.download_all_data as D  # noqa: E402

STEPS = ["corp-actions-download", "corp-actions", "corp-actions-check"]


def _record_runs(monkeypatch, failing_label=None):
    calls = []

    def fake_run(script_path, args=None, label="", timeout=None):
        calls.append((label, Path(script_path), list(args or [])))
        return label != failing_label

    monkeypatch.setattr(D, "_run", fake_run)
    monkeypatch.setattr(D, "_download_1m_candles", lambda full, lookback: True)
    monkeypatch.setattr(D, "_mark_cas_synthetic", lambda since: True)
    monkeypatch.setattr(D, "_incremental_start", lambda db, table, lb: (date(2026, 9, 1), True))
    monkeypatch.setattr(D, "_warn_unresolved_calendar", lambda start: None)
    monkeypatch.setattr(D, "_max_index_date", lambda: date(2026, 9, 25))
    return calls


def test_the_list_is_fetched_loaded_and_checked_after_both_price_ingests(monkeypatch):
    calls = _record_runs(monkeypatch)
    assert D.download_data(full=False, lookback=7)
    labels = [c[0] for c in calls]
    assert [x for x in labels if x in STEPS] == STEPS
    assert labels.index(STEPS[0]) > max(labels.index("equity-bhavcopy"), labels.index("futures-bhavcopy"))
    fetch = calls[labels.index(STEPS[0])]
    assert fetch[1].name == "download_corporate_actions.py" and fetch[2] == ["--refresh"]
    assert all(c[1].exists() for c in calls if c[0] in STEPS)


@pytest.mark.parametrize("step", STEPS)
def test_any_failed_step_fails_the_download_and_the_rest_still_run(monkeypatch, step):
    calls = _record_runs(monkeypatch, failing_label=step)
    assert D.download_data(full=False, lookback=7) is False
    assert set(STEPS) <= {c[0] for c in calls}


@pytest.mark.parametrize("failing", ["refresh-strategies", "fwd-returns-check"])
def test_stored_forward_returns_are_checked_after_every_refresh(monkeypatch, failing):
    calls = _record_runs(monkeypatch, failing_label=failing)
    assert D.refresh_strategies() is False
    assert [c[0] for c in calls] == ["refresh-strategies", "fwd-returns-check"]
    assert calls[1][1].exists() and calls[1][2] == []      # a dry run: never --apply
