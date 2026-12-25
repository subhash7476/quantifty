"""STOCK-STRADDLE-M10 quote capture: calendar role, universe keying, chunk failures, entry band,
exit re-quote, entry lists, alerts."""
import re
from datetime import date, datetime
from types import SimpleNamespace

import duckdb
import pytest
import requests

from scripts.csmp import download_corporate_actions as dl
from scripts.research.options_seller_edge import straddle_cycle_capture as cap

EXP = date(2026, 10, 27)
STOCKS = {"ABC"} | {f"S{i}" for i in range(cap.MIN_MONTHLY_NAMES)}


def _master(path):
    """Mirrors the real master: `name` is the company name, the symbol leads `tradingsymbol`."""
    con = duckdb.connect(str(path))
    con.execute("""create table instruments (instrument_key varchar, tradingsymbol varchar,
        name varchar, expiry varchar, strike double, instrument_type varchar, lot_size integer,
        snapshot_date varchar)""")
    rows = []
    for i in range(cap.MIN_MONTHLY_NAMES):        # filler names make 10-27 a monthly expiry
        rows.append((f"F|{i}", f"S{i} FUT 27 OCT 26", f"S{i} LTD", str(EXP), None, "FUT", 100))
    rows += [("F|ABC", "ABC FUT 27 OCT 26", "ABC INDUSTRIES LTD", str(EXP), None, "FUT", 500),
             ("F|NIFTY", "NIFTY FUT 27 OCT 26", "NIFTY", str(EXP), None, "FUT", 75),
             ("F|NIFTYFPI", "NIFTYFPI FUT 27 OCT 26", "NIFTYFPI", str(EXP), None, "FUT", 75),
             ("F|ABCW", "ABC FUT 20 OCT 26", "ABC INDUSTRIES LTD", "2026-10-20", None, "FUT", 500)]
    for k in (80, 95, 100, 105, 130):
        for t in ("CE", "PE"):
            rows.append((f"O|ABC{k}{t}", f"ABC {k} {t} 27 OCT 26", "ABC INDUSTRIES LTD", str(EXP),
                         float(k), t, 500))
    rows.append(("O|NIFTY25000CE", "NIFTY 25000 CE 27 OCT 26", "NIFTY", str(EXP), 25000.0, "CE", 75))
    con.executemany("insert into instruments values (?,?,?,?,?,?,?,'2026-09-25')", rows)
    con.close()


def _futures(path):
    con = duckdb.connect(str(path))
    con.execute("create table futures_bhavcopy (underlying varchar, inst_type varchar, trade_date date)")
    con.executemany("insert into futures_bhavcopy values (?, 'FUTSTK', '2026-09-25')",
                    [(u,) for u in STOCKS])
    con.executemany("insert into futures_bhavcopy values (?, 'FUTIDX', '2026-09-25')",
                    [("NIFTY",), ("NIFTYFPI",)])
    con.close()


class _FakeMD:
    """Quotes ABC's future at 100 and every option two-sided; can fail the first N calls."""

    def __init__(self, fail_calls=0):
        self.fail_calls, self.calls = fail_calls, []

    def fetch_quotes_batch(self, keys):
        self.calls.append(list(keys))
        if self.fail_calls:
            self.fail_calls -= 1
            return {"quotes": {}, "error": "Upstox HTTP 429"}
        q = {}
        for k in keys:
            if k == "F|ABC":
                q[k] = {"ltp": 100.0, "best_bid": 99.9, "best_ask": 100.1, "volume": 10}
            elif k == "O|ABC95PE":
                q[k] = {"ltp": 3.0, "best_bid": 2.9, "best_ask": 0, "volume": 5}
            elif k.startswith("O|ABC"):
                q[k] = {"ltp": 3.0, "best_bid": 2.9, "best_ask": 3.1, "volume": 5}
        return {"quotes": q, "error": None}


class _FullMD(_FakeMD):
    """Quotes every key, so no pass fails."""

    def fetch_quotes_batch(self, keys):
        return {"quotes": {k: {"ltp": 100.0, "best_bid": 99.9, "best_ask": 100.1, "volume": 10} for k in keys},
                "error": None}


def _no_sleep(_):
    pass


def _universe(tmp_path):
    _master(tmp_path / "m.duckdb")
    m = duckdb.connect(str(tmp_path / "m.duckdb"), read_only=True)
    return cap.load_universe(m, date(2026, 9, 25), EXP, STOCKS)


def _db(tmp_path):
    con = duckdb.connect(str(tmp_path / "cap.duckdb"))
    con.execute(cap.SCHEMA)
    return con


def _option_keys(con, run):
    return {k for (k,) in con.execute(
        "select instrument_key from quotes where run_id=? and instrument_type<>'FUT'", [run]).fetchall()}


BAND = {f"O|ABC{k}{t}" for k in (95, 100, 105) for t in ("CE", "PE")}   # 80 and 130 lie outside 10%


def test_role_is_entry_on_t10_and_exit_on_t1_of_the_oct_27_expiry():
    assert cap.cycle_role(date(2026, 10, 12), [EXP]) == ("entry", EXP)
    assert cap.cycle_role(date(2026, 10, 26), [EXP]) == ("exit", EXP)
    assert cap.cycle_role(date(2026, 10, 13), [EXP]) is None


def test_nov_expiry_counts_back_over_the_holidays():
    assert cap.sessions_before(date(2026, 11, 23), 10) == date(2026, 11, 6)
    assert cap.sessions_before(date(2026, 11, 23), 1) == date(2026, 11, 20)


@pytest.mark.parametrize("expiry, entry, exit_", [
    (date(2026, 10, 27), date(2026, 10, 12), date(2026, 10, 26)),
    (date(2026, 11, 23), date(2026, 11, 6), date(2026, 11, 20)),
    (date(2026, 12, 29), date(2026, 12, 14), date(2026, 12, 28)),
])
def test_the_calendar_gives_the_dates_pinned_in_pre_registration_section_2(expiry, entry, exit_):
    assert cap.cycle_role(entry, [expiry]) == ("entry", expiry)
    assert cap.cycle_role(exit_, [expiry]) == ("exit", expiry)


def test_the_january_2027_cycle_counts_back_from_the_monday_expiry():
    # Tue 2027-01-26 is Republic Day, so the monthly contracts expire Mon 01-25
    expiry = date(2027, 1, 25)
    assert cap.cycle_role(date(2027, 1, 11), [expiry]) == ("entry", expiry)
    assert cap.cycle_role(date(2027, 1, 22), [expiry]) == ("exit", expiry)


@pytest.mark.parametrize("today", [date(2026, 12, 29), date(2026, 12, 30), date(2026, 12, 31)])
def test_the_last_sessions_of_2026_can_look_ahead_to_the_january_expiry(today):
    assert cap.cycle_role(today, [date(2026, 12, 29), date(2027, 1, 25)]) is None


def test_the_sunday_muhurat_is_not_a_capture_session():
    # 2026-11-08 traded, so is_session is True, but D10 does not count it
    assert cap.cycle_role(date(2026, 11, 8), [date(2026, 11, 23)]) is None


def test_a_weekday_muhurat_is_not_counted_either():
    # Tue 2025-10-21, inside the hold: counting it would put T-10 on 10-13
    assert cap.sessions_before(date(2025, 10, 28), 10) == date(2025, 10, 10)


def test_a_full_hours_weekend_session_is_counted():
    # Sat 2025-02-01 (Union Budget) ran the standard schedule, so it is a regular session
    assert cap.sessions_before(date(2025, 2, 3), 1) == date(2025, 2, 1)


def test_stock_symbols_are_futstk_on_the_previous_session(tmp_path):
    _futures(tmp_path / "f.duckdb")
    assert cap.stock_symbols(str(tmp_path / "f.duckdb"), date(2026, 10, 12)) == STOCKS
    assert cap.stock_symbols(str(tmp_path / "f.duckdb"), date(2026, 9, 25)) == set()


def test_universe_is_keyed_on_the_symbol_and_drops_index_futures(tmp_path):
    futs, opts = _universe(tmp_path)
    assert set(futs.underlying) == STOCKS                  # symbols, not company names
    assert "O|NIFTY25000CE" not in set(opts.instrument_key)


def test_a_chunk_that_keeps_failing_is_api_fail_not_missing():
    quotes, failed, errors = cap.quote_all(_FakeMD(fail_calls=cap.RETRIES), ["F|ABC"], sleep=_no_sleep)
    assert quotes == {} and failed == {"F|ABC"} and len(errors) == cap.RETRIES


def test_a_transient_failure_is_retried():
    quotes, failed, _ = cap.quote_all(_FakeMD(fail_calls=1), ["F|ABC"], sleep=_no_sleep)
    assert "F|ABC" in quotes and not failed


def test_entry_pass_quotes_stock_futures_and_the_strike_band_only(tmp_path):
    futs, opts = _universe(tmp_path)
    con = _db(tmp_path)
    run = cap.run_pass(con, _FakeMD(), "entry", EXP, date(2026, 9, 25), futs, opts, "c-5",
                       datetime(2026, 10, 12, 15, 35), sleep=_no_sleep)
    assert _option_keys(con, run) == BAND
    # zero ask is stored as missing, never as a price of 0
    assert con.execute("select best_ask from quotes where instrument_key='O|ABC95PE'").fetchone()[0] is None
    cov = cap.coverage(con, run)
    assert cov["names_two_sided"] == 1 and cov["one_sided"] == 1 and cov["api_fail"] == 0
    # filler futures have no quote -> missing, not api_fail
    assert cov["missing"] == cap.MIN_MONTHLY_NAMES


def test_exit_pass_requotes_the_entry_keys_not_a_new_band(tmp_path):
    futs, opts = _universe(tmp_path)
    con = _db(tmp_path)
    cap.run_pass(con, _FakeMD(), "entry", EXP, date(2026, 9, 25), futs, opts, "c-5",
                 datetime(2026, 10, 12, 15, 35), sleep=_no_sleep)

    class _Moved(_FakeMD):  # the future has run to 130: a fresh band would pick other strikes
        def fetch_quotes_batch(self, keys):
            res = super().fetch_quotes_batch(keys)
            if "F|ABC" in res["quotes"]:
                res["quotes"]["F|ABC"]["ltp"] = 130.0
            return res

    # a held key that has left the exit-day master is still re-quoted, not silently dropped
    opts = opts[opts.instrument_key != "O|ABC100CE"]
    run = cap.run_pass(con, _Moved(), "exit", EXP, date(2026, 9, 25), futs, opts, "c-5",
                       datetime(2026, 10, 26, 15, 35), sleep=_no_sleep)
    assert _option_keys(con, run) == BAND


def _offline(*_):
    raise OSError("offline")


def _run_main(tmp_path, md, today, extra=(), ca_fetch=lambda frm, to: CA_EMPTY, http_get=_offline):
    _master(tmp_path / "m.duckdb")
    _futures(tmp_path / "f.duckdb")
    (tmp_path / "cred.json").write_text("{}")
    sent = []
    rc = cap.main(["--db", str(tmp_path / "cap.duckdb"), "--master", str(tmp_path / "m.duckdb"),
                   "--futures", str(tmp_path / "f.duckdb"),
                   "--credentials", str(tmp_path / "cred.json"), *extra],
                  md=md, today=today, sleep=_no_sleep, notify=sent.append,
                  passes=lambda d: cap.pass_times(d, immediate=True),
                  artifacts_kw={"http_get": http_get, "ca_fetch": ca_fetch})
    return rc, sent


def test_main_is_a_noop_off_the_capture_sessions(tmp_path):
    md = _FakeMD()
    rc, sent = _run_main(tmp_path, md, date(2026, 10, 13))
    assert rc == 0 and md.calls == [] and sent == []


def test_main_on_entry_day_archives_artifacts_and_fails_loud_on_poor_coverage(tmp_path):
    rc, sent = _run_main(tmp_path, _FakeMD(), date(2026, 10, 12))
    con = duckdb.connect(str(tmp_path / "cap.duckdb"), read_only=True)
    arts = dict(con.execute("select kind, ok from artifacts").fetchall())
    assert arts == {"fo_secban": False, "ca_forward": True}
    assert con.execute("select count(distinct pass_label) from capture_runs").fetchone()[0] == 4
    # only 1 of 101 stock futures is quoted in the fake -> below MIN_FUT_COVERAGE -> alert exit.
    # The lost ban file and the first failed pass alert at once (time to act); the summary follows at the end.
    assert rc == 1 and len(sent) == 3
    assert "fo_secban" in sent[0]
    assert "pass c-20 FAILED" in sent[1] and "check the Upstox token" in sent[1]
    assert "FAILED passes" in sent[2]


def test_main_exits_nonzero_when_every_chunk_fails(tmp_path):
    rc, _ = _run_main(tmp_path, _FakeMD(fail_calls=10 ** 6), date(2026, 10, 12))
    assert rc == 1


# NSE's replies, as sent on 2026-12-19: a newline before each row and none at the end.
CA_EMPTY = (b'\xef\xbb\xbf"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE",'
            b'"BOOK CLOSURE START DATE","BOOK CLOSURE END DATE"')
CA_ONE = CA_EMPTY + (b'\n"813GS2045","GOVERNMENT OF INDIA","GS","Interest Payment","100","21-Dec-2026",'
                     b'"21-Dec-2026","-","-"')
WEB_PAGE = b"<!DOCTYPE html>\n<html>\n<body>Access Denied</body>\n</html>"


def _reply(body, status=200):
    r = requests.Response()
    r.status_code, r._content = status, body
    return r


@pytest.mark.parametrize("body, status, ok", [
    (CA_EMPTY, 200, True), (CA_ONE, 200, True), (b"", 200, False), (WEB_PAGE, 200, False), (WEB_PAGE, 403, False)],
    ids=["no rows", "one row", "nothing", "web page", "refused"])
def test_the_corporate_action_reply_is_stored_as_sent_and_ok_only_if_it_is_the_list(
        tmp_path, monkeypatch, body, status, ok):
    monkeypatch.setattr(dl, "_session", lambda: SimpleNamespace(get=lambda url, **kw: _reply(body, status)))
    con = _db(tmp_path)
    cap.fetch_artifacts(con, date(2026, 10, 12), EXP, date(2026, 10, 26), http_get=_offline)   # the real ca_fetch
    assert con.execute("select ok, error is null, body from artifacts where kind = 'ca_forward'"
                       ).fetchone() == (ok, ok, body)


def test_a_refused_ban_file_keeps_the_reply(tmp_path):
    con = _db(tmp_path)
    cap.fetch_artifacts(con, date(2026, 10, 12), EXP, date(2026, 10, 26),
                        http_get=lambda url: _reply(WEB_PAGE, 403), ca_fetch=lambda frm, to: CA_EMPTY)
    assert con.execute("select ok, body from artifacts where kind = 'fo_secban'").fetchone() == (False, WEB_PAGE)


def _lost_list(frm, to):
    raise requests.RequestException("not the list", response=_reply(WEB_PAGE))


def test_lost_entry_lists_reach_the_operator_at_once_with_what_to_do_by_when(tmp_path):
    rc, sent = _run_main(tmp_path, _FullMD(), date(2026, 10, 12), ca_fetch=_lost_list)
    alert, summary = sent
    assert "not the list" in alert and "before 09:15 on 2026-10-13" in alert      # D5: before the T-9 open
    assert "offline" in alert and "fo_secban_12102026.csv" in alert               # D6: NSE's dated archive
    assert "NOT captured: fo_secban, ca_forward" in summary
    assert rc == 0                                                                # section 5 lists what fails a capture


def test_the_alerts_command_fetches_the_hold_and_writes_a_file_for_the_scorer(tmp_path, monkeypatch):
    _, sent = _run_main(tmp_path, _FullMD(), date(2026, 10, 12), ca_fetch=_lost_list)
    command, path = re.search(r'python -c "(.+)"\n.*--ca-file (\S+)', sent[0]).groups()
    asked = []
    monkeypatch.setattr(dl, "fetch", lambda frm, to: asked.append((frm, to)) or CA_ONE)
    exec(command, {})
    assert asked == [(date(2026, 10, 13), date(2026, 10, 26))]                    # (entry, exit]
    with open(path, "rb") as f:
        assert f.read() == CA_ONE


def test_a_fetch_that_exits_does_not_stop_the_capture(tmp_path):
    def too_long(frm, to):
        raise SystemExit("span too long")
    rc, sent = _run_main(tmp_path, _FullMD(), date(2026, 10, 12), ca_fetch=too_long)
    con = duckdb.connect(str(tmp_path / "cap.duckdb"), read_only=True)
    assert rc == 0 and "span too long" in sent[0]
    assert con.execute("select count(distinct pass_label) from capture_runs").fetchone()[0] == 4


def test_an_entry_with_both_lists_sends_only_the_summary(tmp_path):
    rc, sent = _run_main(tmp_path, _FullMD(), date(2026, 10, 12), http_get=lambda url: _reply(b"Securities in Ban For Trade Date 12-OCT-2026:"))
    assert rc == 0 and len(sent) == 1 and "NOT captured" not in sent[0]


def test_token_is_reread_before_every_pass(tmp_path, monkeypatch):
    import core.auth.credentials as cred
    loads = []
    monkeypatch.setattr(cred, "CredentialManager", lambda path: loads.append(path) or object())
    _run_main(tmp_path, _FakeMD(), date(2026, 10, 12))
    assert loads == [str(tmp_path / "cred.json")] * len(cap.PASS_OFFSETS_MIN)


def test_dry_run_sends_nothing_and_is_tagged(tmp_path):
    rc, sent = _run_main(tmp_path, _FakeMD(), date(2026, 9, 28),
                         ["--dry-run", "--role", "entry", "--expiry", str(EXP)])
    con = duckdb.connect(str(tmp_path / "cap.duckdb"), read_only=True)
    roles = {r for (r,) in con.execute("select distinct role from capture_runs").fetchall()}
    assert sent == [] and roles == {"dry-entry"}


def test_missing_live_stores_fail_with_a_message_not_a_traceback(tmp_path, capsys):
    rc = cap.main(["--db", str(tmp_path / "cap.duckdb"), "--master", str(tmp_path / "nope.duckdb"),
                   "--futures", str(tmp_path / "nope2.duckdb"),
                   "--credentials", str(tmp_path / "cred.json")], md=_FakeMD(),
                  today=date(2026, 10, 12), sleep=_no_sleep, notify=lambda _: None)
    out = capsys.readouterr().out
    assert rc == 2 and "--master" in out and "--futures" in out and "--credentials" in out


def test_manual_role_or_immediate_without_dry_run_is_refused(tmp_path):
    md = _FakeMD()
    for i, extra in enumerate((["--immediate"], ["--role", "entry", "--expiry", str(EXP)])):
        d = tmp_path / str(i)
        d.mkdir()
        rc, sent = _run_main(d, md, date(2026, 10, 12), extra)
        assert rc == 2 and sent == [] and not (d / "cap.duckdb").exists()
    assert md.calls == []
