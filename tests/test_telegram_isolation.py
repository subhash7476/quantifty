"""A test run must never be able to reach the real Telegram API."""
import os


def test_telegram_credentials_are_stripped_during_tests():
    assert os.environ.get("TELEGRAM_TOKEN") is None
    assert os.environ.get("TELEGRAM_CHAT_ID") is None


def test_the_notifier_is_inert_without_credentials():
    from core.alerts.telegram_notifier import TelegramNotifier
    assert TelegramNotifier().base_url is None


def test_a_failed_alert_keeps_the_bot_token_out_of_the_log(monkeypatch, caplog):
    import requests
    from core.alerts import telegram_notifier

    def drop(url, **_):
        raise requests.exceptions.ConnectionError(f"Max retries exceeded with url: {url}")

    monkeypatch.setenv("TELEGRAM_TOKEN", "made-up-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(telegram_notifier.requests, "post", drop)
    telegram_notifier.TelegramNotifier()._dispatch("hello")
    assert "ConnectionError" in caplog.text
    assert "made-up-token" not in caplog.text
