"""The wall poller fetches quotes each cycle and persists them with the chain."""
import requests

from core.options_wall.poller import WallPoller
from core.data import options_wall_store as store
from core.data.options_provider import OptionChainRow


class _FakeProvider:
    def get_weekly_expiry(self, sym):
        return "2026-08-18"

    def fetch_option_chain(self, sym, expiry):
        return [OptionChainRow(strike=100.0, option_type="CE", instrument_key="NSE_FO|1",
                               tradingsymbol="T1", expiry=expiry, ltp=5.0,
                               underlying_ltp=100.0)]


def test_poll_cycle_persists_quotes(tmp_path, monkeypatch):
    db = tmp_path / "wall.duckdb"
    monkeypatch.setattr(
        "core.options_wall.poller.UpstoxMarketData",
        lambda: type("M", (), {"fetch_quotes_batch":
            lambda self, keys: {"quotes": {"NSE_FO|1": {"best_bid": 4.9, "best_ask": 5.1}}}})(),
    )
    # keep the executor step out of this unit test
    monkeypatch.setattr(WallPoller, "_executor_step",
                        lambda self, name, sym, rows, expiry: None, raising=False)
    p = WallPoller(heartbeat_path=tmp_path / "hb.json", pid_path=tmp_path / "p.pid",
                   snapshot_db_path=db, results_db_path=tmp_path / "res.duckdb")
    p._poll_cycle(_FakeProvider())
    back = store.latest_snapshot("NSE_INDEX|Nifty 50", "2026-08-18", db_path=db)
    assert back[0].best_bid == 4.9 and back[0].best_ask == 5.1


def _cycles_with_quote_failure(tmp_path, monkeypatch, fake_get, cycles):
    """Run real poll cycles with the HTTP call faked; return quote alerts per cycle."""
    sent = []

    class Spy:
        def send_message(self, text):
            sent.append(text)

    monkeypatch.setattr("core.alerts.telegram_notifier.TelegramNotifier", lambda: Spy())
    monkeypatch.setattr("core.auth.credentials.credentials.get", lambda *a, **k: "t")
    monkeypatch.setattr("core.brokers.upstox_market_data.requests.get", fake_get)
    monkeypatch.setattr("core.options_wall.poller.UNDERLYINGS",
                        {"NIFTY": "NSE_INDEX|Nifty 50"})
    monkeypatch.setattr(WallPoller, "_analytics_for", lambda self, *a: (None, None))
    monkeypatch.setattr(WallPoller, "_executor_step", lambda self, *a: None)
    monkeypatch.setattr(WallPoller, "_scan_persist_step", lambda self, *a: None)
    p = WallPoller(heartbeat_path=tmp_path / "hb.json", pid_path=tmp_path / "p.pid",
                   snapshot_db_path=tmp_path / "s.duckdb",
                   results_db_path=tmp_path / "r.duckdb")
    counts = []
    for _ in range(cycles):
        p._poll_cycle(_FakeProvider())
        counts.append(sum("quotes failing" in t for t in sent))
    return counts


def test_a_quote_network_timeout_alerts_only_after_ten_in_a_row(tmp_path, monkeypatch):
    def timeout(*a, **k):
        raise requests.ReadTimeout("Read timed out. (read timeout=5)")

    counts = _cycles_with_quote_failure(tmp_path, monkeypatch, timeout, 11)

    assert counts == [0] * 9 + [1, 1]


def test_a_quote_http_error_still_alerts_on_the_first_cycle(tmp_path, monkeypatch):
    def unauthorised(*a, **k):
        return type("R", (), {"status_code": 401})()

    counts = _cycles_with_quote_failure(tmp_path, monkeypatch, unauthorised, 1)

    assert counts == [1]
