"""Stored forward returns measured across a corporate action the records did not have yet.

No build ever rewrites a stored return, so loading the missing action fixes the adjusted view
and leaves TECHM's -47 % in all four stores.
"""
from datetime import date

import duckdb
import pytest

from scripts.signal_engine import repair_forward_returns as R

D = [date(2026, 11, 20), date(2026, 11, 27), date(2026, 12, 4), date(2026, 12, 11)]
RAW = {"TECHM": [1800.0, 1813.9, 950.5, 960.0], "INFY": [1500.0, 1510.0, 1520.0, 1530.0]}
TECHM_TRUE = 950.5 / (1813.9 / 2) - 1


@pytest.fixture
def world(tmp_path, monkeypatch):
    eq = duckdb.connect(str(tmp_path / "eq.duckdb"))
    for t in ("equity_bhavcopy", "equity_bhavcopy_adjusted"):
        eq.execute(f"CREATE TABLE {t} (symbol VARCHAR, trade_date DATE, series VARCHAR, close DOUBLE)")
    for s, closes in RAW.items():
        for d, c in zip(D, closes):
            f = 0.5 if s == "TECHM" and d < date(2026, 11, 30) else 1.0
            eq.execute("INSERT INTO equity_bhavcopy VALUES (?, ?, 'EQ', ?)", [s, d, c])
            eq.execute("INSERT INTO equity_bhavcopy_adjusted VALUES (?, ?, 'EQ', ?)", [s, d, c * f])
    eq.close()
    stores = {}
    for name in ("weekly", "ts"):
        db = tmp_path / f"{name}.duckdb"
        con = duckdb.connect(str(db))
        con.execute("CREATE TABLE signals (formation_date DATE, underlying VARCHAR, z DOUBLE, fwd_ret_1m DOUBLE, "
                    "PRIMARY KEY (formation_date, underlying))")
        for s, c in RAW.items():
            for i in range(3 if name == "weekly" else 2):   # ts holds no row for the last formations
                con.execute("INSERT INTO signals VALUES (?, ?, 1.5, ?)", [D[i], s, c[i + 1] / c[i] - 1])
        if name == "weekly":
            con.execute("INSERT INTO signals VALUES (?, 'TECHM', 1.5, NULL)", [D[3]])
        # A difference with no corporate action in it: another defect, not this tool's to change.
        con.execute("UPDATE signals SET fwd_ret_1m = 0.5 WHERE underlying = 'INFY' AND formation_date = ?", [D[0]])
        con.close()
        stores[name] = (db, tmp_path / "weekly.duckdb")
    monkeypatch.setattr(R, "EQ_DB", tmp_path / "eq.duckdb")
    monkeypatch.setattr(R, "STORES", stores)
    monkeypatch.setattr(R, "BASELINES", tmp_path / "baselines")
    return tmp_path


def _rows(db):
    con = duckdb.connect(str(db), read_only=True)
    try:
        return {(d, u): (z, r) for d, u, z, r in con.execute("SELECT * FROM signals").fetchall()}
    finally:
        con.close()


def test_the_dry_run_names_the_wrong_rows_and_writes_nothing(world, capsys):
    before = {n: (world / f"{n}.duckdb").read_bytes() for n in R.STORES}
    assert R.main(["--since", "2026-09-01"]) == 1
    out = capsys.readouterr().out
    assert out.count("TECHM") == 2 and "INFY" not in out
    assert before == {n: (world / f"{n}.duckdb").read_bytes() for n in R.STORES}
    assert not (world / "baselines").exists()


def test_apply_changes_only_the_returns_that_cross_the_action(world):
    before = {n: _rows(world / f"{n}.duckdb") for n in R.STORES}
    assert R.main(["--since", "2026-09-01", "--apply"]) == 0
    for n in R.STORES:
        after = _rows(world / f"{n}.duckdb")
        assert {k for k in after if after[k] != before[n][k]} == {(D[1], "TECHM")}
        assert after[(D[1], "TECHM")] == (1.5, pytest.approx(TECHM_TRUE))
    assert R.main(["--since", "2026-09-01"]) == 0


def test_apply_keeps_a_copy_of_each_store_it_changes(world):
    before = {n: _rows(world / f"{n}.duckdb") for n in R.STORES}
    R.main(["--since", "2026-09-01", "--apply"])
    copies = {p.name: _rows(p) for p in (world / "baselines").rglob("*.duckdb")}
    assert copies == {f"{n}_{n}.duckdb": before[n] for n in R.STORES}


def test_rows_before_since_are_left_alone(world):
    assert R.main(["--since", "2026-12-01", "--apply"]) == 0
    assert _rows(world / "ts.duckdb")[(D[1], "TECHM")][1] == pytest.approx(950.5 / 1813.9 - 1)
