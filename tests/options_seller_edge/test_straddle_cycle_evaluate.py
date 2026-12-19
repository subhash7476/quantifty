"""STOCK-STRADDLE-M10 evaluator: the frozen pre-registration's sections 3, 4, 6, 7, 8 and 9."""
from datetime import date, datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest

from core.execution.options.fees import option_order_fees
from core.market.trading_calendar import is_session
from scripts.research.options_seller_edge import straddle_cycle_capture as cap
from scripts.research.options_seller_edge import straddle_cycle_evaluate as ev

EXP, ENTRY, EXIT = date(2026, 10, 27), date(2026, 10, 12), date(2026, 10, 26)
T11 = date(2026, 10, 9)


def _q(key, und, typ, strike, ltp=None, bid=None, ask=None, vol=10, status="ok", lot=100):
    return dict(instrument_key=key, underlying=und, instrument_type=typ, strike=strike,
                expiry=EXP, lot_size=lot, ltp=ltp, best_bid=bid, best_ask=ask, volume=vol,
                oi=None, feed_ts=None, status=status)


def _chain(und, fut, strikes, bid=5.0, ask=5.2, lot=100):
    rows = [_q(f"F|{und}", und, "FUT", None, ltp=fut, lot=lot)]
    for k in strikes:
        for t in ("CE", "PE"):
            rows.append(_q(f"O|{und}{k}{t}", und, t, float(k), ltp=bid, bid=bid, ask=ask, lot=lot))
    return rows


class Store:
    def __init__(self, path, expiry=EXP):
        self.path, self.expiry = str(path), expiry
        con = duckdb.connect(self.path)
        con.execute(cap.SCHEMA)
        con.close()

    def run(self, role, day, label, rows, late_s=0.0):
        con = duckdb.connect(self.path)
        rid = f"{role}-{day}-{label}"
        planned = datetime.combine(day, datetime.min.time()) + timedelta(hours=15, minutes=35)
        con.execute("insert into capture_runs values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [rid, role, self.expiry, day, label, planned, planned + timedelta(seconds=late_s),
                     planned, day, len(rows), len(rows), 0, None])
        frame = pd.DataFrame([dict(run_id=rid, **r) for r in rows],  # noqa: F841
                             columns=list(cap.QUOTE_COLS))
        con.execute("insert into quotes select * from frame")
        con.close()

    def artifact(self, kind, body, day=ENTRY):
        con = duckdb.connect(self.path)
        con.execute("insert into artifacts values (?,?,?,?,?,?,?)",
                    [day, self.expiry, kind, datetime.now(), body is not None, None, body])
        con.close()


def _sessions_back(last, n):
    out, d = [], last
    while len(out) < n:
        if is_session(d):
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def _futures(path, names_days, last=T11, expiry=EXP):
    """names_days: {underlying: number of consecutive front-future sessions ending at `last`}."""
    con = duckdb.connect(str(path))
    con.execute("create table futures_bhavcopy (underlying varchar, inst_type varchar, "
                "expiry_dt date, trade_date date, close double)")
    rng = np.random.default_rng(0)
    rows = []
    for name, n in names_days.items():
        px = 100.0
        for d in _sessions_back(last, n):
            px *= float(np.exp(rng.normal(0, 0.01)))
            rows.append((name, "FUTSTK", expiry, d, px))
    con.executemany("insert into futures_bhavcopy values (?,?,?,?,?)", rows)
    con.close()


def _opt_bhav(path, rows=()):
    con = duckdb.connect(str(path))
    con.execute("create table stock_options_bhavcopy (underlying varchar, expiry_dt date, "
                "strike double, option_type varchar, close double, settle double, "
                "contracts integer, trade_date date)")
    if rows:
        con.executemany("insert into stock_options_bhavcopy values (?,?,?,?,?,?,?,?)", list(rows))
    con.close()


def _master(path, rows, changes=None, day=EXIT, expiry=EXP):
    """The instrument master's snapshot of `day`: the options in `rows`, same keys, with `changes` applied as
    {underlying: (new strike from old, new lot, new symbol)}. Columns and text dates as in the live table."""
    con = duckdb.connect(str(path))
    con.execute("create table instruments (instrument_key varchar, tradingsymbol varchar, name varchar, "
                "expiry varchar, strike double, instrument_type varchar, lot_size integer, exchange varchar, "
                "isin varchar, tick_size double, snapshot_date varchar)")
    out = {}
    for r in rows:
        und, typ = r["underlying"], r["instrument_type"]
        if typ == "FUT":
            continue
        strike, lot, symbol = (changes or {}).get(und, (float, r["lot_size"], und))
        k = strike(r["strike"])
        out[r["instrument_key"]] = (r["instrument_key"], f"{symbol} {k:g} {typ} {expiry:%d %b %y}".upper(),
                                    f"{und} LIMITED", str(expiry), k, typ, lot, "NSE_FO", None, 0.05, str(day))
    if out:
        con.executemany("insert into instruments values (?,?,?,?,?,?,?,?,?,?,?)", list(out.values()))
    con.close()


def _sql(path, statement):
    con = duckdb.connect(str(path))
    con.execute(statement)
    con.close()


BAN_OK = b"Securities in Ban For Trade Date 12-OCT-2026:\n1,BAN\n"
CA_HDR = '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE"\n'


# ------------------------------------------------------------------ section 4

def test_atm_is_the_nearest_traded_two_sided_strike_tie_to_the_lower():
    q = pd.DataFrame(_chain("A", 102.5, [100, 105]) + _chain("B", 100, [90, 95])
                     + [_q("F|C", "C", "FUT", None, ltp=100)]
                     + [_q("O|C100CE", "C", "CE", 100.0, bid=5, ask=None),   # one-sided
                        _q("O|C100PE", "C", "PE", 100.0, bid=5, ask=5.2)])
    atm = ev.pick_atm(q)
    assert atm.loc["A"].strike == 100.0          # 2.5 each side -> lower strike
    assert "B" not in atm.index                  # nearest is 5 % away: not strictly within
    assert "C" not in atm.index                  # CE has no ask


def test_untraded_strikes_are_not_candidates():
    q = pd.DataFrame(_chain("A", 100, [100]) + _chain("A2", 100, [95]))
    q.loc[q.instrument_key == "O|A100CE", "volume"] = 0
    assert "A" not in ev.pick_atm(q).index


# ------------------------------------------------------------------ sections 3, 6, 7

def _cycle(tmp_path, entry_rows_by_pass, exit_rows_by_pass, names_days=None, ban=BAN_OK, ca=None,
           bhav=(), changes=None):
    s = Store(tmp_path / "cap.duckdb")
    for lb, rows in entry_rows_by_pass.items():
        s.run("entry", ENTRY, lb, rows)
    for lb, rows in exit_rows_by_pass.items():
        s.run("exit", EXIT, lb, rows)
    s.artifact("fo_secban", ban)
    s.artifact("ca_forward", (CA_HDR + (ca or "")).encode())
    _futures(tmp_path / "f.duckdb", names_days or {"A": 70, "B": 70, "BAN": 70})
    _opt_bhav(tmp_path / "o.duckdb", bhav)
    _master(tmp_path / "m.duckdb", sum(entry_rows_by_pass.values(), []), changes)
    return dict(capture_db=s.path, futures_db=str(tmp_path / "f.duckdb"),
                options_bhav_db=str(tmp_path / "o.duckdb"), master_db=str(tmp_path / "m.duckdb"))


def test_a_full_cycle_scores_the_equal_weight_net_on_premium(tmp_path):
    entry = _chain("A", 100, [100], bid=5.0) + _chain("B", 200, [200], bid=10.0) + _chain("BAN", 50, [50])
    exit_ = [_q("O|A100CE", "A", "CE", 100.0, ask=2.0), _q("O|A100PE", "A", "PE", 100.0, ask=1.0),
             _q("O|B200CE", "B", "CE", 200.0, ask=12.0), _q("O|B200PE", "B", "PE", 200.0, ask=1.0)]
    kw = _cycle(tmp_path, {"c-5": entry}, {"c-5": exit_})
    names, info = ev.score_cycle(EXP, **kw)
    got = names.set_index("underlying")
    assert got.loc["BAN"].status == "U4"
    fees_a = sum(option_order_fees(premium=p, quantity=100, side=sd, trade_date=d).total
                 for p, sd, d in ((5, "SELL", ENTRY), (5, "SELL", ENTRY), (2, "BUY", EXIT), (1, "BUY", EXIT)))
    net_a = (10 - 3 - fees_a / 100) / 10
    assert got.loc["A"].net == pytest.approx(net_a)
    assert got.loc["A"].gross == pytest.approx(0.7)
    assert got.loc["B"].gross == pytest.approx((20 - 13) / 20)
    assert info["cycle_net"] == pytest.approx((net_a + got.loc["B"].net) / 2)
    assert info["fallback_legs"] == 0 and not info["void"]


def test_a_name_whose_primary_pass_failed_is_taken_whole_from_the_next_pass(tmp_path):
    bad = [_q("F|A", "A", "FUT", None, status="api_fail")] + _chain("A", 100, [100])[1:]
    kw = _cycle(tmp_path, {"c-5": bad + _chain("B", 200, [200]), "c-2": _chain("A", 104, [105], bid=7.0)},
                {}, names_days={"A": 70, "B": 70})
    names, _ = ev.score_cycle(EXP, entry_only=True, **kw)
    a = names.set_index("underlying").loc["A"]
    assert (a.entry_pass, a.strike, a.ce_bid) == ("c-2", 105.0, 7.0)


def test_a_late_pass_is_unusable(tmp_path):
    s = Store(tmp_path / "cap.duckdb")
    s.run("entry", ENTRY, "c-5", _chain("A", 100, [100]), late_s=61)
    s.run("entry", ENTRY, "c-2", _chain("A", 100, [100]), late_s=5)
    con = duckdb.connect(s.path, read_only=True)
    assert set(ev.usable_passes(con, "entry", EXP, ENTRY)) == {"c-2"}


def test_history_filter_and_its_t11_guard(tmp_path):
    _futures(tmp_path / "f.duckdb", {"OLD": 70, "NEW": 30})
    assert ev.history_pass(str(tmp_path / "f.duckdb"), ENTRY, T11) == {"OLD"}
    _futures(tmp_path / "g.duckdb", {"OLD": 70}, last=date(2026, 10, 8))
    with pytest.raises(RuntimeError, match="T-11"):
        ev.history_pass(str(tmp_path / "g.duckdb"), ENTRY, T11)


def test_ban_file_counts_only_for_the_entry_date():
    assert ev.ban_set(BAN_OK, ENTRY)[0] == {"BAN"}
    other = b"Securities in Ban For Trade Date 13-OCT-2026:\n1,BAN\n"
    names, src = ev.ban_set(other, ENTRY)
    assert names == set() and src.startswith("none")


def test_corporate_action_rule():
    ca = (CA_HDR
          + '"SPL","x","EQ","Face Value Split (Sub-Division)","10","20-Oct-2026","20-Oct-2026"\n'
          + '"DIV1","x","EQ","Dividend - Rs 1 Per Share","10","20-Oct-2026","20-Oct-2026"\n'
          + '"DIV3","x","EQ","Interim Dividend - Rs 3 Per Share","10","20-Oct-2026","20-Oct-2026"\n'
          + '"DIVX","x","EQ","Special Dividend","10","20-Oct-2026","20-Oct-2026"\n'
          + '"LATE","x","EQ","Bonus 1:1","10","28-Oct-2026","28-Oct-2026"\n'
          + '"ONENTRY","x","EQ","Bonus 1:1","10","12-Oct-2026","12-Oct-2026"\n').encode()
    fut = {k: 100.0 for k in ("SPL", "DIV1", "DIV3", "DIVX", "LATE", "ONENTRY")}
    out, _ = ev.ca_excluded(ca, ENTRY, EXIT, fut)
    assert out == {"SPL", "DIV3", "DIVX"}      # 1 % dividend kept; ex-dates outside (entry, exit] ignored
    assert ev.ca_excluded(b"", ENTRY, EXIT, fut)[0] == set()


def test_exit_ask_falls_back_through_passes_then_to_the_marked_up_reference(tmp_path):
    entry = _chain("A", 100, [100], bid=5.0)
    exit_c5 = [_q("O|A100CE", "A", "CE", 100.0, ltp=2.0, ask=None), _q("O|A100PE", "A", "PE", 100.0, ask=1.0)]
    exit_c2 = [_q("O|A100CE", "A", "CE", 100.0, ltp=2.4, ask=None)]
    bhav = [("A", EXP, 100.0, "CE", 2.2, 2.1, 0, EXIT)]         # untraded -> settle 2.1
    kw = _cycle(tmp_path, {"c-5": entry}, {"c-5": exit_c5, "c-2": exit_c2},
                names_days={"A": 70}, bhav=bhav)
    names, info = ev.score_cycle(EXP, **kw)
    a = names.set_index("underlying").loc["A"]
    assert a.ce_exit_src == "fallback" and a.ce_ask == pytest.approx(1.10 * 2.4)
    assert a.pe_exit_src == "c-5" and a.pe_ask == 1.0
    assert info["fallback_legs"] == 1


def test_a_missing_exit_mark_refuses_to_score_rather_than_guess(tmp_path):
    kw = _cycle(tmp_path, {"c-5": _chain("A", 100, [100])}, {}, names_days={"A": 70})
    with pytest.raises(RuntimeError, match="no exit ask"):
        ev.score_cycle(EXP, **kw)


# ------------------------------------------------------------------ section 2: the captured session

EXIT_A = [_q("O|A100CE", "A", "CE", 100.0, ask=2.0), _q("O|A100PE", "A", "PE", 100.0, ask=1.0)]


def test_the_november_cycle_is_scored_on_its_11_06_capture_not_voided_on_the_muhurat(tmp_path):
    nov, entry, exit_ = date(2026, 11, 23), date(2026, 11, 6), date(2026, 11, 20)
    s = Store(tmp_path / "cap.duckdb", nov)
    s.run("entry", entry, "c-5", _chain("A", 100, [100]))
    s.run("exit", exit_, "c-5", EXIT_A)
    _futures(tmp_path / "f.duckdb", {"A": 80}, last=exit_, expiry=nov)   # holds the 11-08 session too
    _opt_bhav(tmp_path / "o.duckdb")
    _master(tmp_path / "m.duckdb", _chain("A", 100, [100]), day=exit_, expiry=nov)
    _, info = ev.score_cycle(nov, capture_db=s.path, futures_db=str(tmp_path / "f.duckdb"),
                             options_bhav_db=str(tmp_path / "o.duckdb"), master_db=str(tmp_path / "m.duckdb"))
    assert info["void_reason"] is None
    assert (info["entry_date"], info["exit_date"]) == (entry, exit_)


def test_an_entry_captured_off_the_calendar_date_refuses_rather_than_voids(tmp_path):
    kw = _cycle(tmp_path, {}, {}, names_days={"A": 70})
    Store(kw["capture_db"]).run("entry", date(2026, 10, 13), "c-5", _chain("A", 100, [100]))
    with pytest.raises(RuntimeError, match="2026-10-13.*2026-10-12"):
        ev.score_cycle(EXP, **kw)


def test_an_exit_captured_off_the_calendar_date_refuses_rather_than_falls_back(tmp_path):
    marks = [("A", EXP, 100.0, t, 2.0, 2.0, 5, EXIT) for t in ("CE", "PE")]
    kw = _cycle(tmp_path, {"c-5": _chain("A", 100, [100])}, {}, names_days={"A": 70}, bhav=marks)
    Store(kw["capture_db"]).run("exit", date(2026, 10, 23), "c-5", EXIT_A)
    with pytest.raises(RuntimeError, match="2026-10-23.*2026-10-26"):
        ev.score_cycle(EXP, **kw)


def test_a_dry_capture_is_scored_on_the_entry_date_it_is_given(tmp_path):
    day = date(2026, 9, 28)                                              # a rehearsal, not a T-10
    s = Store(tmp_path / "cap.duckdb")
    s.run("dry-entry", day, "c-5", _chain("A", 100, [100]))
    _futures(tmp_path / "f.duckdb", {"A": 70}, last=date(2026, 9, 25))
    names, info = ev.score_cycle(EXP, dry=True, entry_only=True, entry_date=day, capture_db=s.path,
                                 futures_db=str(tmp_path / "f.duckdb"))
    assert info["void_reason"] is None
    assert list(names.status) == ["eligible"]


# ------------------------------------------------------------------ change log E3: adjusted contracts

BOSCH = _chain("BOSCHLTD", 57550, [57000, 57500, 58000], bid=1300.0, ask=1350.0, lot=25)
BOSCH_SPLIT = {"BOSCHLTD": (lambda k: k / 20, 500, "BOSCHLTD")}      # NSE/FAOP/78078: 5-for-1 and a 3:1 bonus


def _legs(und, strike, **quote):
    """Both sold legs as an exit pass stores them: under the entry's strike, whatever the exchange changed."""
    return [_q(f"O|{und}{strike}{t}", und, t, float(strike), **quote) for t in ("CE", "PE")]


def _score(tmp_path, entry, exit_by_pass, **kw):
    """Score a cycle of the one name in `entry`: (its row, the cycle's info)."""
    und = entry[0]["underlying"]
    names, info = ev.score_cycle(EXP, **_cycle(tmp_path, {"c-5": entry}, exit_by_pass, {und: 70}, **kw))
    return names.set_index("underlying").loc[und], info


def test_a_split_inside_the_hold_is_not_counted_as_profit(tmp_path):
    exit_ = [_q("O|BOSCHLTD57500CE", "BOSCHLTD", "CE", 57500.0, ask=70.0),
             _q("O|BOSCHLTD57500PE", "BOSCHLTD", "PE", 57500.0, ask=66.0)]
    bosch, _ = _score(tmp_path, BOSCH, {"c-5": exit_}, changes=BOSCH_SPLIT)
    assert bosch.gross == pytest.approx((2600 - 1400 - 1320) / 2600)        # -4.6 %; as quoted it reads +94.8 %
    fees = sum(option_order_fees(premium=p, quantity=n, side=sd, trade_date=d).total for p, n, sd, d in (
        (1300, 25, "SELL", ENTRY), (1300, 25, "SELL", ENTRY),
        (70, 500, "BUY", EXIT), (66, 500, "BUY", EXIT)))                    # the orders really placed
    assert bosch.net == pytest.approx((2600 - 1400 - 1320 - fees / 25) / 2600)
    assert bosch.share_factor == 20


@pytest.mark.parametrize("change", [(lambda k: k - 5, 100, "A"), (float, 50, "A"), (float, 100, "B")],
                         ids=["dividend", "lot revision", "rename"])
def test_any_other_adjustment_leaves_the_exit_price_as_quoted(tmp_path, change):
    a, _ = _score(tmp_path, _chain("A", 100, [95, 100, 105]), {"c-5": _legs("A", 100, ask=1.5)},
                  changes={"A": change})
    assert a.gross == pytest.approx(0.7)                                    # sold at 10, bought back at 3
    assert a.share_factor == 1


@pytest.mark.parametrize("strikes, moved, lot, new_lot, want", [
    ([57000, 57500, 58000], [2850, 2875, 2900], 25, 500, 20),               # split and bonus
    ([1500, 1520, 1540], [1000, 1013.35, 1026.65], 75, 113, 113 / 75),      # 1:2 bonus, strikes and lot rounded
    ([195, 205, 215], [95, 100, 105], 100, 200, 2),                         # 1:1 bonus with a Rs 5 dividend
    ([195, 200, 205], [190, 195, 200], 3550, 3550, 1),                      # dividend
    ([195, 200, 205], [195, 200, 205], 3550, 1775, 1),                      # lot revision
    ([195, 200, 205], [195, 200, 205], 3550, 3550, 1),                      # nothing
    ([57000, 57500, 58000], [2850, 2875, 2900], 25, 300, None),             # split, and the lot revised too
    ([57000, 57500, 58000], [2850, 2875, 2900], 25, 25, None),              # split, and the lot put back
    ([195, 200, 205], [190, 195, 200], 3550, 1775, None),                   # dividend, and the lot revised
    ([195, 200, 205], [195, 200, 102.5], 3550, 3550, None),                 # one strike out of line
    ([200], [195], 3550, 3550, None),                                       # one strike: divided, or reduced?
])
def test_the_share_factor_needs_every_strike_to_agree_with_the_lot(strikes, moved, lot, new_lot, want):
    held = pd.DataFrame(dict(strike=strikes, exit_strike=moved, lot_size=lot, exit_lot=new_lot))
    assert ev.share_factor(held) == (want if want is None else pytest.approx(want))


def test_the_fallback_after_a_split_reads_the_adjusted_contract_on_the_entry_share_basis(tmp_path):
    marks = [("BOSCHLTD", EXP, 2875.0, "CE", 62.0, 1.0, 5, EXIT), ("BOSCHLTD", EXP, 2875.0, "PE", 58.0, 1.0, 5, EXIT)]
    passes = {"c-20": _legs("BOSCHLTD", 57500, ltp=1310.0, vol=0),          # no trade yet: the pre-split price
              "c-5": _legs("BOSCHLTD", 57500, ltp=60.0)}
    bosch, info = _score(tmp_path, BOSCH, passes, changes=BOSCH_SPLIT, bhav=marks)
    assert bosch.ce_ask == pytest.approx(1.10 * 20 * 62)                    # the T-1 close is the higher mark
    assert bosch.pe_ask == pytest.approx(1.10 * 20 * 60)                    # the last price is
    assert info["fallback_legs"] == 2


def test_the_fallback_does_not_price_a_new_contract_listed_at_the_old_strike(tmp_path):
    # ONGC in cycle 2: a Rs 8 dividend moved the held strikes, and new contracts opened where they had been
    marks = [("ONGC", EXP, k, t, close, close, 5, EXIT) for t in ("CE", "PE") for k, close in ((237.0, 3.0), (245.0, 0.9))]
    ongc, _ = _score(tmp_path, _chain("ONGC", 245, [240, 245, 250]), {}, bhav=marks,
                     changes={"ONGC": (lambda k: k - 8, 100, "ONGC")})
    assert (ongc.ce_ask, ongc.pe_ask) == (pytest.approx(1.10 * 3.0), pytest.approx(1.10 * 3.0))


def test_the_fallback_follows_a_renamed_symbol(tmp_path):
    # ICICIPRULI became ICICILIFE on 2026-10-23, inside cycle 1; the bhavcopy knows only the new name
    marks = [("ICICILIFE", EXP, 100.0, t, 2.0, 2.0, 5, EXIT) for t in ("CE", "PE")]
    name, _ = _score(tmp_path, _chain("ICICIPRULI", 100, [95, 100, 105]), {}, bhav=marks,
                     changes={"ICICIPRULI": (float, 100, "ICICILIFE")})
    assert (name.ce_ask, name.pe_ask) == (pytest.approx(1.10 * 2.0), pytest.approx(1.10 * 2.0))


def test_a_last_price_that_may_predate_the_split_stops_the_scorer(tmp_path):
    marks = [("BOSCHLTD", EXP, 2875.0, t, 0.0, 65.0, 0, EXIT) for t in ("CE", "PE")]
    with pytest.raises(RuntimeError, match="BOSCHLTD.*last price"):
        _score(tmp_path, BOSCH, {"c-5": _legs("BOSCHLTD", 57500, ltp=1310.0, vol=0)}, changes=BOSCH_SPLIT, bhav=marks)


def test_an_untraded_last_price_still_counts_on_every_other_name(tmp_path):
    # E1 item 4: the highest last price captured that day, whether or not the leg traded
    marks = [("A", EXP, 100.0, t, 0.0, 2.0, 0, EXIT) for t in ("CE", "PE")]
    a, _ = _score(tmp_path, _chain("A", 100, [95, 100, 105]), {"c-5": _legs("A", 100, ltp=2.5, vol=0)}, bhav=marks)
    assert a.ce_ask == pytest.approx(1.10 * 2.5)


def test_a_change_the_reading_does_not_cover_stops_the_scorer(tmp_path):
    with pytest.raises(RuntimeError, match="BOSCHLTD.*57000 -> 2850.*25 -> 300"):
        _score(tmp_path, BOSCH, {"c-5": _legs("BOSCHLTD", 57500, ask=70.0)},
               changes={"BOSCHLTD": (lambda k: k / 20, 300, "BOSCHLTD")})


def test_a_master_without_the_exit_day_stops_the_scorer(tmp_path):
    kw = _cycle(tmp_path, {"c-5": _chain("A", 100, [100])}, {"c-5": EXIT_A}, {"A": 70})
    _sql(kw["master_db"], "update instruments set snapshot_date = '2026-10-23'")
    with pytest.raises(RuntimeError, match="no 2026-10-26 snapshot"):
        ev.score_cycle(EXP, **kw)


def test_a_sold_contract_missing_from_the_exit_day_master_stops_the_scorer(tmp_path):
    kw = _cycle(tmp_path, {"c-5": _chain("A", 100, [100])}, {"c-5": EXIT_A}, {"A": 70})
    _sql(kw["master_db"], "delete from instruments where instrument_key = 'O|A100PE'")
    with pytest.raises(RuntimeError, match=r"O\|A100PE"):
        ev.score_cycle(EXP, **kw)


def test_an_excluded_name_cannot_stop_the_scorer(tmp_path):
    entry = _chain("A", 100, [100]) + _chain("BAN", 50, [45, 50, 55])       # BAN is out by U4
    kw = _cycle(tmp_path, {"c-5": entry}, {"c-5": EXIT_A}, changes={"BAN": (lambda k: k / 2, 100, "BAN")})
    names, _ = ev.score_cycle(EXP, **kw)
    assert names.set_index("underlying").loc["A"].gross == pytest.approx(0.7)


CYCLE_NAMES_BEFORE_E3 = """create table cycle_names (expiry date, role varchar, underlying varchar, lot_size integer,
    status varchar, entry_pass varchar, strike double, ce_key varchar, pe_key varchar, fut_ltp double, ce_bid double,
    pe_bid double, ce_ask double, pe_ask double, ce_exit_src varchar, pe_exit_src varchar, fees double, gross double,
    net double)"""


def test_main_reports_the_adjustment_and_writes_to_a_store_scored_before_it(tmp_path, capsys):
    kw = _cycle(tmp_path, {"c-5": BOSCH}, {"c-5": _legs("BOSCHLTD", 57500, ask=70.0)}, {"BOSCHLTD": 70},
                changes=BOSCH_SPLIT)
    cycles = str(tmp_path / "cycles.duckdb")
    _sql(cycles, CYCLE_NAMES_BEFORE_E3)
    _sql(cycles, "insert into cycle_names (expiry, role, underlying) values ('2026-09-29', 'live', 'X')")
    rc = ev.main(["--expiry", str(EXP), "--capture-db", kw["capture_db"], "--futures", kw["futures_db"],
                  "--options-bhav", kw["options_bhav_db"], "--master", kw["master_db"], "--cycles-db", cycles])
    line = next(ln for ln in capsys.readouterr().out.splitlines() if "BOSCHLTD" in ln)
    assert rc == 0 and "57500 -> 2875" in line and "25 -> 500" in line and "x20" in line
    con = duckdb.connect(cycles, read_only=True)
    assert con.execute("select underlying, share_factor from cycle_names order by expiry").fetchall() == [
        ("X", None), ("BOSCHLTD", 20.0)]


# ------------------------------------------------------------------ change logs M3 and E4: the stored list

def test_a_reply_kept_from_a_failed_fetch_is_not_read_as_a_list(tmp_path):
    kw = _cycle(tmp_path, {"c-5": _chain("A", 100, [100])}, {"c-5": EXIT_A}, {"A": 70},
                ca='"A","x","EQ","Bonus 1:1","10","20-Oct-2026","20-Oct-2026"\n')
    _sql(kw["capture_db"], "update artifacts set ok = false where kind = 'ca_forward'")
    names, info = ev.score_cycle(EXP, **kw)
    assert names.status.tolist() == ["eligible"] and info["ca_source"] == "none (no CA list)"



def test_a_ca_file_that_is_not_the_list_stops_the_scorer(tmp_path):
    kw = _cycle(tmp_path, {"c-5": _chain("A", 100, [100])}, {"c-5": EXIT_A}, {"A": 70})
    page = tmp_path / "ca_forward.csv"                                      # a block page saved as the list
    page.write_bytes(b"<!DOCTYPE html>\n<html>\n<body>Access Denied</body>\n</html>")
    with pytest.raises(ValueError, match="no list header"):
        ev.score_cycle(EXP, ca_file=str(page), **kw)


def test_the_ca_source_tells_an_empty_list_from_one_that_was_not_kept():
    empty = b"\xef\xbb\xbf" + CA_HDR.strip().encode()                       # NSE's empty reply: the header alone
    assert "none announced" in ev.ca_excluded(empty, ENTRY, EXIT, {})[1]
    out, source = ev.ca_excluded(b"", ENTRY, EXIT, {})                      # what cycle 3's entry stored
    assert out == set() and "none announced" not in source and "0 bytes" in source


# ------------------------------------------------------------------ section 8

def test_a_cycle_with_no_entry_capture_at_all_is_still_void(tmp_path):
    _, info = ev.score_cycle(EXP, **_cycle(tmp_path, {}, {}, names_days={"A": 70}))
    assert info["void"] and "coverage 0%" in info["void_reason"]


def test_entry_capture_below_coverage_voids_the_cycle(tmp_path):
    rows = _chain("A", 100, [100]) + [_q(f"F|Z{i}", f"Z{i}", "FUT", None, status="missing") for i in range(5)]
    kw = _cycle(tmp_path, {"c-5": rows}, {}, names_days={"A": 70})
    names, info = ev.score_cycle(EXP, **kw)
    assert info["void"] and "coverage" in info["void_reason"]


def test_void_and_rescoring_replace_rows(tmp_path):
    names = pd.DataFrame([dict(expiry=EXP, role="live", underlying="A", lot_size=1, status="U2")])
    info = dict(void=True, void_reason="x", ban_source="b", ca_source="c",
                excl={"U2": 1, "U3": 0, "U4": 0, "U5": 0})
    for _ in range(2):
        ev.write_cycle(str(tmp_path / "cy.duckdb"), EXP, "live", names, info, ENTRY, EXIT)
    con = duckdb.connect(str(tmp_path / "cy.duckdb"), read_only=True)
    assert con.execute("select count(*) from cycles").fetchone()[0] == 1
    assert con.execute("select count(*) from cycle_names").fetchone()[0] == 1


# ------------------------------------------------------------------ sections 1 and 9

def test_summary_in_progress_confirmed_and_not_confirmed():
    assert ev.summary([0.05] * 5 + [0.06])["verdict"].startswith("IN PROGRESS")
    rng = np.random.default_rng(1)
    strong = list(0.10 + 0.05 * rng.standard_normal(36))
    assert ev.summary(strong)["verdict"] == "CONFIRMED"
    weak = list(0.00 + 0.20 * rng.standard_normal(36))
    assert ev.summary(weak)["verdict"] in ("NOT CONFIRMED", "FALSIFIED")
    assert ev.summary(strong + [-5.0])["n"] == 36     # only the first 36 counted cycles


def test_falsification_f1_and_f2_only_from_cycle_six():
    s = ev.summary([-0.10, -0.12, -0.09, -0.11, -0.10, -0.11])
    assert s["verdict"] == "FALSIFIED" and s["falsified"].startswith("F1 at cycle 6")
    crash = [0.05, -0.60, 0.05, -0.60, 0.05, 0.02, 0.03]
    s = ev.summary(crash)
    assert s["falsified"].startswith("F2 at cycle 6")
    assert ev.summary([-0.6, -0.6, 0.1, 0.1, 0.1])["falsified"] is None   # before cycle 6


@pytest.mark.parametrize("purpose, adjusting, amounts", [
    ("Dividend - Rs 2.35 Per Share", False, [2.35]),
    ("Interim Dividend - Rs 1.50/- Per Share", False, [1.50]),
    ("Dividend Of Rs.2.50 Per Share", False, [2.50]),
    ("Annual General Meeting/Dividend-Re.1/- Per Share", False, [1.0]),
    ("Annual General Meeting / Dividend - Re 0.60/- Per Share / Bonus 1 : 1", True, [0.60]),
    ("Bonus 1:1/ Dividend- Rs 5 Per Share", True, [5.0]),
    ("Bonus 1:2 And Dividend Rs.8/- Per Share", True, [8.0]),
    ("Interim Dividend Rs 2/- Per Share And Face Value Split From Rs 10/- To Rs 2/-", True, [2.0]),
    ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", True, []),
    ("Final Dividend - Rs 7/- Per Share And Special Dividend - Rs 10/- Per Share", False, [7.0, 10.0]),
    ("Special Dividend", False, [None]),
    ("Annual General Meeting", False, []),
    ("NIL Dividend", False, [0.0]),
    ("Bonus 1:1/Interim Dividend Rs 2/- Per Share (Purpose Revised)", True, [2.0]),
])
def test_purpose_components_split_combined_nse_purposes(purpose, adjusting, amounts):
    assert ev.purpose_components(purpose) == (adjusting, amounts)


def test_a_small_dividend_combined_with_a_bonus_is_still_excluded():
    ca = (CA_HDR + '"BON","x","EQ","Bonus 1:1/ Dividend- Rs 0.5 Per Share","10","20-Oct-2026","20-Oct-2026"\n'
          + '"AGM","x","EQ","Annual General Meeting/Dividend-Re.1/- Per Share","10","20-Oct-2026","20-Oct-2026"\n'
          ).encode()
    assert ev.ca_excluded(ca, ENTRY, EXIT, {"BON": 100.0, "AGM": 100.0})[0] == {"BON"}
