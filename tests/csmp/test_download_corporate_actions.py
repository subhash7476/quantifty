"""NSE's corporate-action list: an empty list, a one-row list and a reply that is not the list."""
from datetime import date
from types import SimpleNamespace

import pytest
import requests

from scripts.csmp import download_corporate_actions as dl

# As NSE sent them on 2026-12-19: a newline before each row and none at the end.
EMPTY = (b'\xef\xbb\xbf"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE",'
         b'"BOOK CLOSURE START DATE","BOOK CLOSURE END DATE"')
ONE = EMPTY + (b'\n"813GS2045","GOVERNMENT OF INDIA","GS","Interest Payment","100","21-Dec-2026","21-Dec-2026",'
               b'"-","-"')
TWO = ONE + (b'\n"GAIL","GAIL (India) Limited","EQ","Interim Dividend - Rs 5 Per Share","10","22-Dec-2026",'
             b'"22-Dec-2026","-","-"')


def _nse_sends(monkeypatch, body):
    reply = requests.Response()
    reply.status_code, reply._content = 200, body
    monkeypatch.setattr(dl, "_session", lambda: SimpleNamespace(get=lambda url, **kw: reply))


def _run_cli(monkeypatch, raw_dir):
    monkeypatch.setattr(dl, "RAW_DIR", raw_dir)
    monkeypatch.setattr("sys.argv", ["download", "--from", "15-12-2026", "--to", "28-12-2026"])
    dl.main()


@pytest.mark.parametrize("body", [EMPTY, ONE, TWO], ids=["no rows", "one row", "two rows"])
def test_fetch_returns_every_whole_list_as_sent(monkeypatch, body):
    _nse_sends(monkeypatch, body)
    assert dl.fetch(date(2026, 12, 15), date(2026, 12, 28)) == body


@pytest.mark.parametrize("body", [
    b"", b"<!DOCTYPE html>\n<html>\n<body>Access Denied</body>\n</html>", b'{"message": "try again later"}',
    EMPTY[:50], TWO[:TWO.rindex(b"Dividend")], TWO[:TWO.rindex(b',"-"')], TWO[:-1], b"\xff\xfe\x00",
    ONE.replace(b"EX-DATE", b"DATE")],
    ids=["nothing", "web page", "json", "cut in the header", "cut in a field", "cut between fields",
         "cut in the last field", "not text", "another report"])
def test_fetch_refuses_any_other_reply_and_hands_it_over(monkeypatch, body):
    _nse_sends(monkeypatch, body)
    with pytest.raises(requests.RequestException) as e:
        dl.fetch(date(2026, 12, 15), date(2026, 12, 28))
    assert e.value.response.content == body


def test_the_archive_takes_a_one_row_list_and_counts_its_row(monkeypatch, tmp_path, capsys):
    _nse_sends(monkeypatch, ONE)
    _run_cli(monkeypatch, tmp_path)
    assert (tmp_path / "CF-CA-equities-15-12-2026-to-28-12-2026.csv").read_bytes() == ONE
    assert " 1 rows" in capsys.readouterr().out


def test_the_archive_refuses_an_empty_list_which_would_move_its_end_date(monkeypatch, tmp_path):
    _nse_sends(monkeypatch, EMPTY)
    with pytest.raises(SystemExit, match="refusing to write"):
        _run_cli(monkeypatch, tmp_path)
    assert list(tmp_path.iterdir()) == []
