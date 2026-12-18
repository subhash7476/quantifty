import itertools
from datetime import date, datetime

import duckdb
import pytest

import scripts.cas.mark_synthetic_bars as marker
from scripts.cas.mark_synthetic_bars import mark_file

SYM = "NSE_EQ|INE002A01018"


def _make_file(tmp_path, session, bars):
    path = tmp_path / f"{session.isoformat()}.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE candles (symbol VARCHAR, instrument_key VARCHAR, "
        "timeframe VARCHAR, timestamp TIMESTAMP, open DOUBLE, high DOUBLE, "
        "low DOUBLE, close DOUBLE, volume BIGINT, is_synthetic BOOLEAN)"
    )
    con.executemany(
        "INSERT INTO candles VALUES (?, '', '1m', ?, ?, ?, ?, ?, ?, FALSE)", bars
    )
    con.close()
    return path


def test_flat_zero_volume_bars_in_the_auction_window_are_marked(tmp_path):
    session = date(2026, 8, 24)
    bars = [
        (SYM, datetime(2026, 8, 24, 15, 14), 1305.0, 1305.1, 1302.9, 1304.1, 68944),
        (SYM, datetime(2026, 8, 24, 15, 15), 1304.1, 1304.1, 1304.1, 1304.1, 0),
        (SYM, datetime(2026, 8, 24, 15, 16), 1304.1, 1304.1, 1304.1, 1304.1, 0),
        (SYM, datetime(2026, 8, 24, 15, 29), 1309.8, 1309.8, 1309.8, 1309.8, 377584),
    ]
    path = _make_file(tmp_path, session, bars)

    assert mark_file(path, session, {SYM}) == 2

    con = duckdb.connect(str(path), read_only=True)
    flagged = con.execute(
        "SELECT timestamp FROM candles WHERE is_synthetic ORDER BY timestamp"
    ).fetchall()
    con.close()
    assert [t[0].minute for t in flagged] == [15, 16]


def test_the_auction_print_is_never_marked(tmp_path):
    session = date(2026, 8, 24)
    bars = [
        (SYM, datetime(2026, 8, 24, 15, 14), 1305.0, 1305.1, 1302.9, 1304.1, 68944),
        (SYM, datetime(2026, 8, 24, 15, 29), 1309.8, 1309.8, 1309.8, 1309.8, 377584),
    ]
    path = _make_file(tmp_path, session, bars)

    assert mark_file(path, session, {SYM}) == 0


def test_pre_cas_sessions_are_untouched(tmp_path):
    session = date(2026, 7, 29)
    bars = [
        (SYM, datetime(2026, 7, 29, 15, 14), 1042.6, 1042.6, 1042.4, 1042.6, 2383),
        (SYM, datetime(2026, 7, 29, 15, 15), 1042.6, 1042.6, 1042.6, 1042.6, 0),
    ]
    path = _make_file(tmp_path, session, bars)

    assert mark_file(path, session, {SYM}) == 0


def test_category_two_symbols_are_not_marked(tmp_path):
    session = date(2026, 8, 24)
    bars = [
        (SYM, datetime(2026, 8, 24, 15, 14), 100.0, 100.0, 100.0, 100.0, 500),
        (SYM, datetime(2026, 8, 24, 15, 20), 100.0, 100.0, 100.0, 100.0, 0),
    ]
    path = _make_file(tmp_path, session, bars)

    assert mark_file(path, session, cat1_symbols=set()) == 0


def test_index_symbols_are_rejected_even_if_passed_in(tmp_path):
    # NSE_INDEX volume is always 0, so the equity predicate would mark the
    # index's real closing value as fabricated. The guard rejects them.
    idx = "NSE_INDEX|Nifty 50"
    session = date(2026, 8, 4)
    bars = [
        (idx, datetime(2026, 8, 4, 15, 14), 24462.9, 24466.1, 24451.1, 24463.45, 0),
        (idx, datetime(2026, 8, 4, 15, 20), 24463.45, 24463.45, 24463.45, 24463.45, 0),
        (idx, datetime(2026, 8, 4, 15, 29), 24614.9, 24614.9, 24614.9, 24614.9, 0),
    ]
    path = _make_file(tmp_path, session, bars)

    assert mark_file(path, session, {idx}) == 0


# --- run(): snapshot safety and date scoping -------------------------------

_AUCTION_BARS = [
    (SYM, datetime(2026, 8, 24, 15, 14), 1305.0, 1305.1, 1302.9, 1304.1, 68944),
    (SYM, datetime(2026, 8, 24, 15, 15), 1304.1, 1304.1, 1304.1, 1304.1, 0),
    (SYM, datetime(2026, 8, 24, 15, 29), 1309.8, 1309.8, 1309.8, 1309.8, 377584),
]


def _synthetic_count(path):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute("SELECT count(*) FROM candles WHERE is_synthetic").fetchone()[0]
    finally:
        con.close()


def _store(tmp_path, monkeypatch, sessions):
    for session in sessions:
        bars = [(s, ts.replace(year=session.year, month=session.month, day=session.day),
                 o, h, lo, c, v) for s, ts, o, h, lo, c, v in _AUCTION_BARS]
        _make_file(tmp_path, session, bars)
    monkeypatch.setattr(marker, "NATIVE_1M_DIR", tmp_path)
    monkeypatch.setattr(marker, "cat1_isin_symbols", lambda session: {SYM})


def test_a_rerun_never_overwrites_the_first_snapshot(tmp_path, monkeypatch):
    """The snapshot's whole value is that it predates the FIRST mark."""
    session = date(2026, 8, 24)
    _store(tmp_path, monkeypatch, [session])
    path = tmp_path / f"{session.isoformat()}.duckdb"
    snapshot = path.with_suffix(".duckdb.pre_cas_mark")

    assert marker.run(apply=True)["bars_flagged"] == 1
    assert _synthetic_count(path) == 1
    assert _synthetic_count(snapshot) == 0

    marker.run(apply=True)

    assert _synthetic_count(snapshot) == 0


def test_since_limits_which_sessions_are_touched(tmp_path, monkeypatch):
    early, late = date(2026, 8, 24), date(2026, 8, 31)
    _store(tmp_path, monkeypatch, [early, late])

    result = marker.run(apply=True, since=late)

    assert result["sessions"] == 1
    assert _synthetic_count(tmp_path / f"{late.isoformat()}.duckdb") == 1
    assert _synthetic_count(tmp_path / f"{early.isoformat()}.duckdb") == 0
    assert not (tmp_path / f"{early.isoformat()}.duckdb.pre_cas_mark").exists()


# --- run(): post-condition and ticker mapping ------------------------------

def test_run_raises_when_a_post_cas_session_is_left_unmarked(tmp_path, monkeypatch):
    """mark_file() returns a delta, so 0 cannot tell 'already marked' from
    'nothing matched'. run() asserts the absolute count instead."""
    good, bad = date(2026, 8, 24), date(2026, 8, 25)
    _store(tmp_path, monkeypatch, [good])
    _make_file(tmp_path, bad, [  # no 15:14 anchor, so nothing can match
        (SYM, datetime(2026, 8, 25, 15, 15), 1304.1, 1304.1, 1304.1, 1304.1, 0),
    ])

    with pytest.raises(RuntimeError, match="2026-08-25"):
        marker.run(apply=True)

    assert _synthetic_count(tmp_path / f"{good.isoformat()}.duckdb") == 1


def _category_and_master(tmp_path, monkeypatch, category, master):
    cat = duckdb.connect(str(tmp_path / "cat.duckdb"))
    cat.execute("CREATE TABLE cas_category (symbol VARCHAR, effective_from DATE, effective_to DATE)")
    cat.executemany("INSERT INTO cas_category VALUES (?, ?, ?)", category)
    cat.close()
    m = duckdb.connect(str(tmp_path / "master.duckdb"))
    m.execute("CREATE TABLE instruments (tradingsymbol VARCHAR, isin VARCHAR, "
              "instrument_type VARCHAR)")
    m.executemany("INSERT INTO instruments VALUES (?, ?, ?)",
                  [row if len(row) == 3 else (*row, "EQ") for row in master])
    m.close()
    monkeypatch.setattr(marker, "CATEGORY_DB", tmp_path / "cat.duckdb")
    monkeypatch.setattr(marker, "MASTER_DB", tmp_path / "master.duckdb")


def test_cat1_symbols_resolve_through_the_master(tmp_path, monkeypatch):
    on = date(2026, 10, 23)
    _category_and_master(tmp_path, monkeypatch,
                         [("RELIANCE", on, on), ("ICICILIFE", on, on)],
                         [("RELIANCE", "INE002A01018"), ("ICICILIFE", "INE726G01019")])

    assert marker.cat1_isin_symbols(on) == {"NSE_EQ|INE002A01018", "NSE_EQ|INE726G01019"}


def test_a_cat1_ticker_missing_from_the_master_is_an_error(tmp_path, monkeypatch):
    """A rename the master has not caught up with (ICICIPRULI -> ICICILIFE,
    2026-10-23) would otherwise leave that name's bars silently unmarked."""
    on = date(2026, 10, 23)
    _category_and_master(tmp_path, monkeypatch,
                         [("RELIANCE", on, on), ("ICICILIFE", on, on)],
                         [("RELIANCE", "INE002A01018")])

    with pytest.raises(RuntimeError, match="ICICILIFE"):
        marker.cat1_isin_symbols(on)


def test_a_ticker_with_an_eq_and_a_d1_isin_maps_to_the_eq_one(tmp_path, monkeypatch):
    """MOTHERSON and CHOLAFIN also carry a debt (D1) ISIN in the master. When
    SELECT DISTINCT returned the D1 row last, the name mapped to it and that
    session's carry-forward bars went unmarked: 1,251 bars on 79 of 95 post-CAS
    sessions (docs/reports/ops_data/CAS_REMARK_EQ_ISIN_PLAN_2026-12-18.md).
    DISTINCT returns rows in hash order, not insertion order, so every row
    order is tried."""
    on = date(2026, 12, 17)
    rows = [("MOTHERSON", "INE775A01035", "EQ"), ("MOTHERSON", "INE775A08105", "D1"),
            ("CHOLAFIN", "INE121A01024", "EQ"), ("CHOLAFIN", "INE121A08PJ0", "D1")]
    for i, order in enumerate(itertools.permutations(rows)):
        run_dir = tmp_path / str(i)
        run_dir.mkdir()
        _category_and_master(run_dir, monkeypatch,
                             [("MOTHERSON", on, on), ("CHOLAFIN", on, on)], list(order))

        assert marker.cat1_isin_symbols(on) == {
            "NSE_EQ|INE775A01035", "NSE_EQ|INE121A01024"}, order


def test_a_revised_era_session_with_no_auction_bars_is_not_an_error(tmp_path, monkeypatch):
    """From 2026-12-07 the auction sits at 15:30-15:40, after the continuous
    close. A session whose store holds no bar in that window has nothing to
    mark, and nothing to mark is not a failure."""
    session = date(2026, 12, 7)
    _make_file(tmp_path, session, [
        (SYM, datetime(2026, 12, 7, 15, 28), 1305.0, 1305.1, 1302.9, 1304.1, 6894),
        (SYM, datetime(2026, 12, 7, 15, 29), 1304.1, 1304.5, 1304.0, 1304.2, 377584),
    ])
    monkeypatch.setattr(marker, "NATIVE_1M_DIR", tmp_path)
    monkeypatch.setattr(marker, "cat1_isin_symbols", lambda s: {SYM})

    assert marker.run(apply=True) == {"sessions": 1, "bars_flagged": 0}


def test_revised_era_carry_forward_bars_are_marked_from_1530(tmp_path):
    """The revised-era store carries the auction tail: flat zero-volume bars
    from 15:30, then the print at 15:38/39. The 15:30 bar is the first
    carry-forward bar and 15:29 is the anchor."""
    session = date(2026, 12, 7)
    path = _make_file(tmp_path, session, [
        (SYM, datetime(2026, 12, 7, 15, 29), 1304.1, 1304.5, 1304.0, 1304.2, 377584),
        (SYM, datetime(2026, 12, 7, 15, 30), 1304.2, 1304.2, 1304.2, 1304.2, 0),
        (SYM, datetime(2026, 12, 7, 15, 31), 1304.2, 1304.2, 1304.2, 1304.2, 0),
    ])

    assert mark_file(path, session, {SYM}) == 2


def test_the_2026_muhurat_carry_forward_bars_are_marked(tmp_path):
    """MOTHERSON on 2026-11-08: flat at the 15:14 close, zero volume, from 15:15
    to 15:28, then the auction print at 15:29. The special session runs 14:20 on,
    so 15:14 is its last continuous minute, as on any 2026-08-03-era day."""
    session = date(2026, 11, 8)
    bars = [(SYM, datetime(2026, 11, 8, 14, 20), 159.5, 159.8, 159.2, 159.6, 120411),
            (SYM, datetime(2026, 11, 8, 15, 14), 159.03, 159.3, 159.03, 159.3, 38961)]
    bars += [(SYM, datetime(2026, 11, 8, 15, m), 159.3, 159.3, 159.3, 159.3, 0)
             for m in range(15, 29)]
    bars.append((SYM, datetime(2026, 11, 8, 15, 29), 159.4, 159.4, 159.4, 159.4, 31738))
    path = _make_file(tmp_path, session, bars)

    assert mark_file(path, session, {SYM}) == 14

    con = duckdb.connect(str(path), read_only=True)
    flagged = [r[0].minute for r in con.execute(
        "SELECT timestamp FROM candles WHERE is_synthetic ORDER BY timestamp").fetchall()]
    con.close()
    assert flagged == list(range(15, 29))
