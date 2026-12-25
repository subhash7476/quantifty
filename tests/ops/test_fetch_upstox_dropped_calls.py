"""Upstox drops a few connections on many evenings (16 names on 2026-12-21).

The fetcher logged each one and went on, so one dropped connection cost that name its day.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import scripts.fetch_upstox_historical as F  # noqa: E402

DROPPED = requests.exceptions.ConnectionError("Remote end closed connection without response")
CANDLES = [{"timestamp": "2026-12-21T15:29:00+05:30", "close": 1.0}]


class _Client:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def _answer(self, **_):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    fetch_historical_candles_v3 = fetch_intraday_candles_v3 = _answer


@pytest.fixture(params=["past days", "today"])
def fetch(request, monkeypatch):
    monkeypatch.setattr(F, "logger", logging.getLogger("test"))    # not the job's own log file
    monkeypatch.setattr(F.time, "sleep", lambda seconds: None)
    if request.param == "today":
        return lambda client: F.fetch_symbol_intraday(client, "NSE_EQ|X", "minutes", 1)
    return lambda client: F.fetch_symbol_data(client, "NSE_EQ|X", "minutes", 1, "2026-12-18", "2026-12-21")


def test_a_dropped_call_is_made_again(fetch):
    client = _Client(DROPPED, DROPPED, CANDLES)
    assert fetch(client) == ("NSE_EQ|X", CANDLES)
    assert client.calls == 3


def test_it_gives_up_after_three_tries(fetch):
    client = _Client(DROPPED, DROPPED, DROPPED, CANDLES)
    assert fetch(client) == ("NSE_EQ|X", [])
    assert client.calls == 3


def test_an_answer_that_will_not_change_is_not_asked_for_again(fetch):
    client = _Client(ValueError("Access token expired or invalid"), CANDLES)
    assert fetch(client) == ("NSE_EQ|X", [])
    assert client.calls == 1
