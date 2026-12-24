"""The corporate-action records must follow the price store, and say so when they do not.

The nightly pipeline re-parsed a hand-fed archive, so the records stopped at 2026-09-11 while
every run reported OK. TECHM's 1:1 bonus (2026-11-30) then went into four stores as a -47 %
forward return.
"""
from datetime import date, timedelta

import duckdb
import pytest
import requests

from scripts.csmp import check_corporate_actions as chk
from scripts.csmp import download_corporate_actions as dl
from scripts.csmp import ingest_corporate_actions as ing

HEAD = '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE"'
BONUS = ("TECHM", "Bonus 1:1", "30-Nov-2026")
SPLIT = ("BOSCHLTD", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", "23-Dec-2026")
BONUS_3_1 = ("BOSCHLTD", "Bonus 3:1", "23-Dec-2026")
DEMERGER = ("HEGAM", "Demerger", "07-Sep-2026")
DIVIDEND = ("GAIL", "Interim Dividend - Rs 5 Per Share", "22-Dec-2026")


def _list(*rows):
    body = HEAD + "".join(f'\n"{s}","{s} Ltd","EQ","{p}","10","{d}","{d}"' for s, p, d in rows)
    return b"\xef\xbb\xbf" + body.encode()


def _file(raw, start, end, *rows):
    p = raw / f"CF-CA-equities-{start}-to-{end}.csv"
    p.write_bytes(_list(*rows))
    return p


@pytest.fixture
def raw(tmp_path, monkeypatch):
    d = tmp_path / "raw"
    d.mkdir()
    monkeypatch.setattr(dl, "RAW_DIR", d)
    monkeypatch.setattr(ing, "RAW_DIR", d)
    return d


def _nse(monkeypatch, *rows, seen=None):
    def fetch(frm, to):
        if seen is not None:
            seen.append((frm, to))
        return _list(*rows)
    monkeypatch.setattr(dl, "fetch", fetch)


def _names(raw):
    return sorted(p.name for p in raw.glob("*.csv"))


# ── download: keep one open file, re-fetched whole ───────────────────────────

def test_refresh_refetches_the_newest_files_whole_range_up_to_today(raw, monkeypatch):
    _file(raw, "01-01-2026", "10-07-2026", DEMERGER)
    _file(raw, "11-07-2026", "12-09-2026", DEMERGER)
    seen = []
    _nse(monkeypatch, DEMERGER, BONUS, seen=seen)

    dl.refresh(date(2026, 12, 24))

    assert seen == [(date(2026, 7, 11), date(2026, 12, 24))]
    assert _names(raw) == ["CF-CA-equities-01-01-2026-to-10-07-2026.csv",
                           "CF-CA-equities-11-07-2026-to-24-12-2026.csv"]
    assert not (raw / "superseded").exists()    # every old row is in the new list


def test_refresh_keeps_the_old_file_aside_when_nse_no_longer_lists_a_row(raw, monkeypatch, capsys):
    old = _file(raw, "11-07-2026", "12-09-2026", ("HEG", "Demerger", "07-Sep-2026"))
    _nse(monkeypatch, DEMERGER)

    dl.refresh(date(2026, 12, 24))

    assert _names(raw) == ["CF-CA-equities-11-07-2026-to-24-12-2026.csv"]
    assert (raw / "superseded" / old.name).exists()
    assert "HEG" in capsys.readouterr().out


def test_refresh_again_the_same_day_picks_up_late_additions(raw, monkeypatch):
    f = _file(raw, "11-07-2026", "24-12-2026", DEMERGER)
    _nse(monkeypatch, DEMERGER, BONUS)
    dl.refresh(date(2026, 12, 24))
    assert f.read_bytes() == _list(DEMERGER, BONUS)


def test_refresh_opens_a_new_overlapping_file_before_nses_range_limit(raw, monkeypatch):
    _file(raw, "11-07-2026", "20-05-2027", BONUS)
    _nse(monkeypatch, BONUS)
    dl.refresh(date(2027, 5, 21))
    start = date(2027, 5, 21) - timedelta(days=dl.LATE_ROW_DAYS)
    assert _names(raw) == ["CF-CA-equities-11-07-2026-to-20-05-2027.csv",
                           f"CF-CA-equities-{start:%d-%m-%Y}-to-21-05-2027.csv"]


def test_refresh_leaves_no_uncovered_day_after_a_long_gap(raw, monkeypatch):
    _file(raw, "01-01-2026", "10-07-2026", DEMERGER)
    seen = []
    _nse(monkeypatch, BONUS, seen=seen)
    dl.refresh(date(2026, 12, 24))
    assert seen[0][0] <= date(2026, 7, 11)


def test_a_failed_fetch_raises_and_leaves_the_archive_alone(raw, monkeypatch):
    f = _file(raw, "11-07-2026", "12-09-2026", DEMERGER)

    def down(frm, to):
        raise requests.ConnectionError("nse down")
    monkeypatch.setattr(dl, "fetch", down)
    with pytest.raises(requests.RequestException):
        dl.refresh(date(2026, 12, 24))
    assert _names(raw) == [f.name] and f.read_bytes() == _list(DEMERGER)


@pytest.mark.parametrize("today", [date(2026, 12, 24), date(2027, 5, 21)], ids=["same file", "new file"])
def test_refresh_refuses_an_empty_list(raw, monkeypatch, today):
    """Written, it would mark the days as covered."""
    f = _file(raw, "11-07-2026", "12-09-2026", DEMERGER)
    _nse(monkeypatch)
    with pytest.raises(RuntimeError, match="no corporate action"):
        dl.refresh(today)
    assert _names(raw) == [f.name]


# ── parse: the newest file answers for the dates it covers ──────────────────

def test_a_moved_ex_date_is_not_loaded_twice_from_overlapping_files(raw):
    _file(raw, "11-07-2026", "20-12-2026", ("TECHM", "Bonus 1:1", "10-Dec-2026"), DEMERGER)
    _file(raw, "01-12-2026", "24-12-2026", ("TECHM", "Bonus 1:1", "17-Dec-2026"))
    _, factors, _ = ing.parse_nse_cf_ca()
    assert [(f["symbol"], f["ex_date"]) for f in factors] == [("TECHM", date(2026, 12, 17))]


# ── ingest and check, on a small store ───────────────────────────────────────

PRICES = {  # name: (close on the first day, open and close on the second)
    ("TECHM", date(2026, 11, 27), date(2026, 11, 30)): (1813.9, 911.0, 950.5),
    ("BOSCHLTD", date(2026, 12, 22), date(2026, 12, 23)): (54735.0, 2815.0, 3270.0),
    ("HEG", date(2026, 9, 4), date(2026, 9, 7)): (728.25, 260.0, 272.2),
    ("POLICYBZR", date(2026, 9, 23), date(2026, 9, 24)): (1886.3, 1697.7, 1207.2),
    ("SOMEETF", date(2026, 12, 21), date(2026, 12, 22)): (100.0, 10.0, 10.0),
}


@pytest.fixture
def stores(tmp_path, monkeypatch):
    eq, fut = tmp_path / "eq.duckdb", tmp_path / "fut.duckdb"
    con = duckdb.connect(str(eq))
    con.execute("CREATE TABLE equity_bhavcopy (trade_date DATE, symbol VARCHAR, series VARCHAR, open DOUBLE, "
                "high DOUBLE, low DOUBLE, close DOUBLE, prev_close DOUBLE, volume BIGINT, turnover DOUBLE, "
                "deliv_qty BIGINT, deliv_pct DOUBLE)")
    con.execute("CREATE TABLE trading_calendar (trade_date DATE, n_symbols INT)")
    con.execute("CREATE TABLE symbol_changes (old_symbol VARCHAR, new_symbol VARCHAR, effective_dt DATE)")
    con.execute("INSERT INTO symbol_changes VALUES ('HEG', 'HEGAM', '2026-10-01')")
    con.execute("CREATE TABLE symbol_entity_intervals (symbol VARCHAR, valid_from DATE, valid_to DATE, entity VARCHAR)")
    for (s, d0, d1), (c0, o1, c1) in PRICES.items():
        con.execute("INSERT INTO equity_bhavcopy VALUES (?, ?, 'EQ', ?, ?, ?, ?, ?, 1, 1, 1, 1)", [d0, s, c0, c0, c0, c0, c0])
        con.execute("INSERT INTO equity_bhavcopy VALUES (?, ?, 'EQ', ?, ?, ?, ?, ?, 1, 1, 1, 1)", [d1, s, o1, o1, o1, c1, c0])
        con.execute("INSERT INTO symbol_entity_intervals VALUES (?, '2010-01-01', '9999-12-31', ?)", [s, s])
    con.execute("INSERT INTO trading_calendar SELECT DISTINCT trade_date, 2000 FROM equity_bhavcopy")
    con.close()
    con = duckdb.connect(str(fut))
    con.execute("CREATE TABLE futures_bhavcopy (underlying VARCHAR, trade_date DATE, inst_type VARCHAR)")
    con.executemany("INSERT INTO futures_bhavcopy VALUES (?, ?, 'FUTSTK')",
                    [(s, d1) for s, _, d1 in PRICES if s != "SOMEETF"])
    con.close()
    # The real module data (gold ETFs, one feed re-key, two relistings) needs the real store.
    for name in ("ETF_SPLITS", "FACTOR_OVERRIDES", "RELISTING_FACTORS"):
        monkeypatch.setattr(ing, name, [])
    monkeypatch.setattr(ing, "ingest_etf_splits", lambda con: 0)
    monkeypatch.setattr(ing, "DB_PATH", eq)
    return eq, fut


def _check(stores, raw):
    return chk.check(*stores, raw, since=date(2026, 9, 1))


def test_todays_defect_is_reported_as_stale_and_names_the_unadjusted_fo_names(stores, raw):
    _file(raw, "11-07-2026", "12-09-2026", DEMERGER, ("SOMEETF", "Bonus 1:1", "01-Sep-2026"))
    ing.main()
    r = _check(stores, raw)
    assert r.covered_to == date(2026, 9, 12) and r.last_session == date(2026, 12, 23) and r.is_stale
    assert [(g.symbol, g.trade_date) for g in r.blocking] == [("TECHM", date(2026, 11, 30)),
                                                              ("BOSCHLTD", date(2026, 12, 23))]


def test_the_loaded_list_clears_the_check_and_adjusts_the_prices(stores, raw):
    _file(raw, "11-07-2026", "23-12-2026", DEMERGER, BONUS, SPLIT, BONUS_3_1, DIVIDEND)
    ing.main()
    r = _check(stores, raw)
    assert not r.is_stale and r.blocking == []
    assert [g.symbol for g in r.no_factor] == ["HEG"]     # listed under its later name, no ratio in the feed
    assert [g.symbol for g in r.other] == ["SOMEETF"]     # not an F&O name: reported, never blocks
    con = duckdb.connect(str(stores[0]), read_only=True)
    adj = dict(con.execute("SELECT symbol, close FROM equity_bhavcopy_adjusted "
                           "WHERE trade_date IN ('2026-11-27', '2026-12-22') AND symbol <> 'SOMEETF'").fetchall())
    con.close()
    assert adj == {"TECHM": pytest.approx(906.95), "BOSCHLTD": pytest.approx(2736.75)}


def test_half_of_a_combined_action_does_not_explain_the_move(stores, raw):
    _file(raw, "11-07-2026", "23-12-2026", DEMERGER, BONUS, SPLIT)
    ing.main()
    assert [g.symbol for g in _check(stores, raw).blocking] == ["BOSCHLTD"]


def test_a_listed_split_the_parser_could_not_read_still_blocks(stores, raw):
    _file(raw, "11-07-2026", "23-12-2026", DEMERGER, BONUS, ("BOSCHLTD", "Face Value Split", "23-Dec-2026"))
    ing.main()
    assert [g.symbol for g in _check(stores, raw).blocking] == ["BOSCHLTD"]


def test_a_committed_scope_exclusion_acknowledges_a_move(stores, raw, monkeypatch):
    monkeypatch.setattr(ing, "SCOPE_EXCLUSIONS", [("BOSCHLTD", date(2026, 12, 23), "disputed_ratio")])
    _file(raw, "11-07-2026", "23-12-2026", DEMERGER, BONUS)
    ing.main()
    r = _check(stores, raw)
    assert r.blocking == [] and [g.symbol for g in r.no_factor] == ["HEG", "BOSCHLTD"]


def test_a_fall_after_a_normal_open_is_a_market_move(stores, raw):
    _file(raw, "11-07-2026", "23-12-2026", DEMERGER, BONUS, SPLIT, BONUS_3_1)
    ing.main()
    r = _check(stores, raw)
    assert "POLICYBZR" not in [g.symbol for g in r.blocking + r.no_factor + r.other]


def test_an_fo_name_missing_from_the_adjusted_view_is_named(stores, raw):
    _file(raw, "11-07-2026", "23-12-2026", DEMERGER, BONUS, SPLIT, BONUS_3_1)
    ing.main()
    con = duckdb.connect(str(stores[0]))
    con.execute("DELETE FROM symbol_entity_intervals WHERE symbol = 'POLICYBZR'")
    con.close()
    assert _check(stores, raw).not_in_view == ["POLICYBZR"]


def test_a_check_with_no_stores_or_archive_is_an_error_not_a_pass(tmp_path):
    with pytest.raises((FileNotFoundError, duckdb.Error)):
        chk.check(tmp_path / "eq.duckdb", tmp_path / "fut.duckdb", tmp_path, since=date(2026, 9, 1))


def test_a_halted_ingest_leaves_the_records_as_they_were(stores, raw, monkeypatch):
    f = _file(raw, "11-07-2026", "23-12-2026", DEMERGER, BONUS)
    ing.main()

    def halt(con):
        raise AssertionError("ORPHAN FACTORS")
    monkeypatch.setattr(ing, "assert_no_orphan_factors", halt)
    f.write_bytes(_list(DEMERGER, SPLIT))
    with pytest.raises(AssertionError):
        ing.main()
    con = duckdb.connect(str(stores[0]), read_only=True)
    rows = con.execute("SELECT symbol FROM adjustment_factors").fetchall()
    con.close()
    assert rows == [("TECHM",)]


@pytest.mark.parametrize("late", [("POLICYBZR", "Bonus 1:4", "23-Dec-2026"), ("TECHM", "Bonus 1:4", "30-Nov-2026")],
                         ids=["new action", "changed ratio"])
def test_a_fetched_list_that_never_loaded_fails_though_no_price_shows_it(stores, raw, late):
    """The fetch works and the load halts: the archive is current, the tables are not."""
    f = _file(raw, "11-07-2026", "23-12-2026", DEMERGER, BONUS, SPLIT, BONUS_3_1)
    ing.main()
    assert chk.report(_check(stores, raw)) == 0
    f.write_bytes(_list(DEMERGER, *(r for r in (BONUS, SPLIT, BONUS_3_1) if r[0] != late[0]), late))
    r = _check(stores, raw)
    assert not r.is_stale and r.blocking == [] and [n[0] for n in r.not_loaded] == [late[0]]
    assert chk.report(r) == 1
