# Re-marking MOTHERSON and CHOLAFIN carry-forward bars: dry-run plan

**Date:** 2026-12-18. **Status:** **applied 2026-12-18 at 19:44–19:45**, from `F:\Nifty` at `0863ab1` (#65 and #66
merged), copy-first. It flagged 1,279 bars, verified. See [Applied 2026-12-18](#applied-2026-12-18). The procedure below
is kept as it was run.

## Summary

- **The marker's ticker map picked a debt ISIN at random for two names.** `cat1_isin_symbols()` in
  `scripts/cas/mark_synthetic_bars.py` built its map with `dict(SELECT DISTINCT tradingsymbol, isin FROM instruments …)`.
  That query ran over every row of the instrument master: 89 daily snapshots and every NSE series, debt included.
- **Two Category I tickers carry a second, debt (D1) ISIN.** On a D1 pick the marker found no bars under that key,
  so the name's carry-forward bars stayed `is_synthetic = FALSE`.
- **Today 1,251 bars on 79 of the 95 post-CAS sessions (2026-08-03 → 12-17) are unmarked.** The post-condition in
  `run()` cannot see this, because it fires only when a whole file has no marks.
- **The fix reads `instrument_type = 'EQ'` rows only.** With it, all 95 sessions resolve with 0 unmapped tickers,
  and every other Category I ticker already has exactly one ISIN in the master.
- **The history needs the one-off below.** Once `F:\Nifty` has the fix, each nightly run marks its own trailing
  window correctly. Sessions outside that window keep their gaps until the one-off runs.

## Applied 2026-12-18

Run from `F:\Nifty` on `main` at `0863ab1` (#65, then #66) between 19:41 and 19:46. The stack was down, all three
`\Nifty\` tasks were idle, and no Python process was running.

| Step | Result |
|---|---|
| 1. Baseline | `data/_baselines/cas_remark_eq_isin_2026-12-18`: 95 files (08-03 → 12-17), 825 MB, byte-identical to the live files |
| 2. Rehearsal | `{'sessions': 95, 'bars_flagged': 1279}`: the table's 1,251 plus 28 on 11-08 |
| 3. Apply | `{'sessions': 95, 'bars_flagged': 1279}`, exit 0, no new `.pre_cas_mark` (95 before and after) |
| 4. Verify | 95 sessions compared, live against the rehearsal: no mismatches |

A row-level diff of the live store against the baseline agrees:
- 1,279 bars went from FALSE to TRUE over 80 sessions: the table's 79 plus 11-08.
  - MOTHERSON: 864 (850 + 14).
  - CHOLAFIN: 415 (401 + 14).
- No other name changed, no flag went from TRUE to FALSE, no OHLCV value changed, and no row appeared or vanished.

The rehearsal copy is deleted. Keep the baseline until the next run check has read the store.

## The two names

| Ticker | EQ ISIN (the store key) | D1 ISIN | D1 rows in the master |
|---|---|---|---|
| MOTHERSON | `INE775A01035` | `INE775A08105` | snapshots 2026-06-08 → 12-18 (all 89) |
| CHOLAFIN | `INE121A01024` | `INE121A08PJ0` | snapshots 2026-06-08 → 09-22 (30) |

`SELECT DISTINCT` returns rows in hash order, not insertion order, so the dict kept whichever ISIN came back last.
Every nightly run re-marks its trailing ~7 calendar days, and each session keeps the pick of the last run that
touched it. That is why the gaps are scattered:
- MOTHERSON is unmarked on 66 sessions;
- CHOLAFIN on 30;
- 17 sessions miss both.

## Scope is wider than the run check reported

The 2026-12-18 run check read copies of 11-26 → 12-17 only:
- It listed MOTHERSON on 12-04 and 12-07 → 12-17, and CHOLAFIN on 11-26 and 12-09.
- Inside that window it missed MOTHERSON on 12-02, and CHOLAFIN on 11-27, 11-30, 12-02 and 12-03.
- 08-03 → 11-25 was outside it.

Each name's carry-forward run is 13–14 bars a session in the 2026-08-03 era (15:15 → 15:27/28) and 8–9 from
2026-12-07 (15:30 → 15:37/38). Two cases differ:
- **12-08 has 10.** Its auction print never reached the store, so all ten bars to 15:39 are flat.
- **MOTHERSON on 10-16** includes a flat 15:29 bar after the print. The 15:28 print was struck at the 15:14 price,
  so the bar after it matches the anchor.

The table is what the committed fix flags, per session ("now" is the store as copied on 2026-12-18 16:15).

| Session | Flagged now | + MOTHERSON | + CHOLAFIN | + Total | Flagged after |
|---|--:|--:|--:|--:|--:|
| 2026-08-03 | 2,898 | 14 |  | 14 | 2,912 |
| 2026-08-06 | 2,731 | 13 |  | 13 | 2,744 |
| 2026-08-19 | 2,898 | 14 |  | 14 | 2,912 |
| 2026-08-21 | 2,898 |  | 14 | 14 | 2,912 |
| 2026-08-24 | 2,898 | 14 |  | 14 | 2,912 |
| 2026-08-25 | 2,703 | 13 |  | 13 | 2,716 |
| 2026-08-26 | 2,729 | 13 |  | 13 | 2,742 |
| 2026-08-27 | 2,741 | 13 |  | 13 | 2,754 |
| 2026-08-28 | 2,912 | 14 | 14 | 28 | 2,940 |
| 2026-08-31 | 2,912 | 14 | 14 | 28 | 2,940 |
| 2026-09-01 | 2,926 | 14 |  | 14 | 2,940 |
| 2026-09-02 | 2,926 | 14 |  | 14 | 2,940 |
| 2026-09-03 | 2,736 | 13 |  | 13 | 2,749 |
| 2026-09-04 | 2,727 | 13 | 13 | 26 | 2,753 |
| 2026-09-09 | 2,731 |  | 13 | 13 | 2,744 |
| 2026-09-10 | 2,926 | 14 |  | 14 | 2,940 |
| 2026-09-11 | 2,926 | 14 |  | 14 | 2,940 |
| 2026-09-16 | 2,926 | 14 |  | 14 | 2,940 |
| 2026-09-17 | 2,734 | 13 |  | 13 | 2,747 |
| 2026-09-18 | 2,720 | 13 |  | 13 | 2,733 |
| 2026-09-21 | 2,741 | 13 |  | 13 | 2,754 |
| 2026-09-22 | 2,737 | 13 |  | 13 | 2,750 |
| 2026-09-23 | 2,926 | 14 |  | 14 | 2,940 |
| 2026-09-24 | 2,725 | 13 | 13 | 26 | 2,751 |
| 2026-09-25 | 2,731 | 13 |  | 13 | 2,744 |
| 2026-09-28 | 2,926 |  | 14 | 14 | 2,940 |
| 2026-09-29 | 2,926 | 14 |  | 14 | 2,940 |
| 2026-09-30 | 2,767 | 13 |  | 13 | 2,780 |
| 2026-10-01 | 2,954 | 14 | 14 | 28 | 2,982 |
| 2026-10-05 | 2,968 | 14 |  | 14 | 2,982 |
| 2026-10-06 | 2,968 | 14 |  | 14 | 2,982 |
| 2026-10-07 | 2,968 | 14 |  | 14 | 2,982 |
| 2026-10-08 | 2,768 | 13 |  | 13 | 2,781 |
| 2026-10-09 | 2,968 | 14 |  | 14 | 2,982 |
| 2026-10-12 | 2,954 | 14 | 14 | 28 | 2,982 |
| 2026-10-13 | 2,773 |  | 13 | 13 | 2,786 |
| 2026-10-14 | 2,968 |  | 14 | 14 | 2,982 |
| 2026-10-15 | 2,771 |  | 13 | 13 | 2,784 |
| 2026-10-16 | 2,768 | 14 |  | 14 | 2,782 |
| 2026-10-19 | 2,968 | 14 |  | 14 | 2,982 |
| 2026-10-21 | 2,954 | 14 | 14 | 28 | 2,982 |
| 2026-10-22 | 2,753 | 13 | 13 | 26 | 2,779 |
| 2026-10-23 | 2,756 | 13 | 13 | 26 | 2,782 |
| 2026-10-26 | 2,768 | 13 |  | 13 | 2,781 |
| 2026-10-27 | 2,766 | 13 |  | 13 | 2,779 |
| 2026-10-28 | 2,836 | 13 |  | 13 | 2,849 |
| 2026-10-29 | 3,038 | 14 |  | 14 | 3,052 |
| 2026-10-30 | 2,831 |  | 13 | 13 | 2,844 |
| 2026-11-02 | 3,038 | 14 |  | 14 | 3,052 |
| 2026-11-03 | 3,038 | 14 |  | 14 | 3,052 |
| 2026-11-04 | 3,024 | 14 | 14 | 28 | 3,052 |
| 2026-11-05 | 2,837 | 13 |  | 13 | 2,850 |
| 2026-11-06 | 3,024 | 14 | 14 | 28 | 3,052 |
| 2026-11-09 | 2,834 | 13 |  | 13 | 2,847 |
| 2026-11-11 | 3,024 | 14 | 14 | 28 | 3,052 |
| 2026-11-12 | 3,024 | 14 | 14 | 28 | 3,052 |
| 2026-11-13 | 2,830 | 13 | 13 | 26 | 2,856 |
| 2026-11-16 | 3,038 | 14 |  | 14 | 3,052 |
| 2026-11-17 | 2,841 | 13 |  | 13 | 2,854 |
| 2026-11-18 | 2,821 | 13 | 13 | 26 | 2,847 |
| 2026-11-19 | 2,837 |  | 13 | 13 | 2,850 |
| 2026-11-20 | 2,835 | 13 |  | 13 | 2,848 |
| 2026-11-23 | 3,038 |  | 14 | 14 | 3,052 |
| 2026-11-25 | 3,038 | 14 |  | 14 | 3,052 |
| 2026-11-26 | 2,839 |  | 13 | 13 | 2,852 |
| 2026-11-27 | 3,038 |  | 14 | 14 | 3,052 |
| 2026-11-30 | 3,038 |  | 14 | 14 | 3,052 |
| 2026-12-02 | 2,822 | 13 | 13 | 26 | 2,848 |
| 2026-12-03 | 3,038 |  | 14 | 14 | 3,052 |
| 2026-12-04 | 2,837 | 13 |  | 13 | 2,850 |
| 2026-12-07 | 1,736 | 8 |  | 8 | 1,744 |
| 2026-12-08 | 2,170 | 10 |  | 10 | 2,180 |
| 2026-12-09 | 1,728 | 8 | 8 | 16 | 1,744 |
| 2026-12-10 | 1,953 | 9 |  | 9 | 1,962 |
| 2026-12-11 | 1,953 | 9 |  | 9 | 1,962 |
| 2026-12-14 | 1,736 | 8 |  | 8 | 1,744 |
| 2026-12-15 | 1,953 | 9 |  | 9 | 1,962 |
| 2026-12-16 | 1,953 | 9 |  | 9 | 1,962 |
| 2026-12-17 | 1,953 | 9 |  | 9 | 1,962 |
| **79 sessions** | | **850** | **401** | **1,251** | |

The other 16 post-CAS sessions change by 0: 08-04, 08-05, 08-07, 08-10, 08-11, 08-12, 08-13, 08-14, 08-17, 08-18,
08-20, 09-07, 09-08, 09-15, 11-08 and 12-01.

### Left out by design: 2026-11-08

The Diwali Muhurat session has no auction window in `session_schedule.SPECIAL_SESSIONS`: `_special()` sets
`cash_auction` to `()`. So `run()` skips it, and MOTHERSON's and CHOLAFIN's 14 flat bars each (28) stay unmarked.
The other names' 3,024 marks that day come from a run on 11-16. That was before `6d55274` (11-18) registered the
session, while the era schedule still applied.

The bars show a closing auction that day: Category I names sit flat from 15:15 to 15:28 and print at 15:29. The
special-session entry does not model it, which also affects any reader of `cash_cat1` on 11-08.

**PR #66 models it.** It gives 11-08 an auction window of 15:15–15:35. If #66 is merged and pulled before this plan
runs, the plan covers 11-08 as well. Step 2 then prints `{'sessions': 95, 'bars_flagged': 1279}`: the 1,251 above
plus those 28 bars. That takes 11-08 from 3,024 flagged bars to 3,052, and no other session changes. Checked on
2026-12-18 by running this branch's marker on a copy of the 11-08 file under each schedule: 0 bars under the
current one, 28 under #66's, and 0 on a second run.

## Evidence

Read-only throughout. After the 15:50 stop on 2026-12-18 these were copied to a scratch directory, and no live
store was opened:
- the 95 post-CAS session files;
- `data/cas/cas_category.duckdb`;
- `data/instruments/nse_fo_instruments.duckdb`.

What was checked on the copies:
- **The committed fix.** `run(apply=True)`, with `NATIVE_1M_DIR`, `MASTER_DB` and `CATEGORY_DB` pointed at the
  copies, returned `{'sessions': 95, 'bars_flagged': 1251}`. A second run flagged 0. The unmapped-ticker,
  empty-list and left-unmarked guards passed on all 95 sessions.
- **A before/after diff of every file.**
  - Row counts are identical.
  - No column other than `is_synthetic` changed.
  - No bar went from TRUE to FALSE.
  - Every changed row belongs to MOTHERSON or CHOLAFIN.
- **An independent read-only query.** It counts unflagged bars that are flat, zero-volume, inside the auction
  window and equal to the anchor close, and finds the same 1,251 bars on the same sessions.
- **The procedure below, run as written** on a replica of the repo layout (the copies plus the fixed `scripts/`
  and `core/`):
  - the apply flagged 1,251 bars and wrote no new `.pre_cas_mark`;
  - the verify step found no mismatches;
  - run against the untouched baseline instead, the same comparison flagged all 79 sessions, so it does catch a
    store that has not been re-marked.

## Who read the fabricated bars

On these sessions, any read of MOTHERSON or CHOLAFIN that filtered `is_synthetic = FALSE` kept 8–14 carry-forward
bars as real trades. The flag's readers, as `CAS_SYNTHETIC_MARKS_RESET_2026-10-26.md` lists them:
- `core/analytics/day_features.py`;
- `scripts/analog_path/`;
- `scripts/isd/` (census C3, contiguity gate);
- the PTMS certificate obligations.

TS Basis Daily is unaffected: its continuous close filters `volume > 0`.

## Procedure (operator)

**Preconditions**

1. **The marker fix is merged, and `F:\Nifty` (on `main`) is pulled.** Pull outside 09:10–15:50. Until the pull,
   each nightly run picks at random again for its trailing window.
2. **Run the steps in one sitting, with nothing else holding a 1m file.**
   - Stay outside 09:10–15:50, and away from the 22:00 DownloadAll and the morning catch-up.
   - Leave no Python process with a 1m file open: DuckDB on Windows refuses a write while another process has
     the file open.
   - A Saturday or Sunday fits, or a weekday between 16:00 and 21:30.

Run every step from `F:\Nifty` in one Git Bash window: steps 2–4 reuse `$B` and `$R`.

**1. Baseline.** Every post-CAS file already has a `.pre_cas_mark`, but that copy predates the file's *first* mark,
and `run()` never refreshes an existing one. Without this step the apply writes with no copy of the current state.
The copy is about 825 MB on F: (95 files on 2026-12-18).

```bash
B=data/_baselines/cas_remark_eq_isin_$(date +%F)
mkdir -p "$B"
for f in data/market_data/nse/candles/1m/2026-*.duckdb; do
  [[ $(basename "$f") < 2026-08-03 ]] || cp -p "$f" "$B/"
done
ls "$B" | wc -l
```

The count is one file per post-CAS session: 95 through 12-17, plus any session since.

**2. Rehearse on a copy of the baseline.** This runs the committed marker on a scratch copy and leaves the live
store alone. It reads the master and the category table read-only. The scratch copy takes about 1.65 GB in the
temp directory on C:, because the marker also writes its own `.pre_cas_mark` beside each copied file.

```bash
R=$(mktemp -d)
cp -p "$B"/*.duckdb "$R/"
python - "$R" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, ".")
import scripts.cas.mark_synthetic_bars as m
m.NATIVE_1M_DIR = Path(sys.argv[1])
print(m.run(apply=True))
PY
```

The printed `bars_flagged` is the number step 3 must reproduce. It is 1,251 if nothing has touched these files
since 2026-12-18, or 1,279 if #66 is merged too (see 2026-11-08 above). It moves only with the nightly windows:
- A session the nightly re-marked on the fixed code is already done, which lowers it.
- A session after 12-17 that a nightly marked on the old code can add to it.
- 12-09 and earlier sit outside every nightly window from 2026-12-18 on, so the table's rows for them hold exactly.

**3. Apply.** The committed code, on the live store:

```bash
python scripts/cas/mark_synthetic_bars.py --apply --since 2026-08-03
```

- It must print the same `bars_flagged` as step 2.
- It writes no new `.pre_cas_mark`, because every file already has one. That is why step 1 exists.
- If it stops on a DuckDB lock error, close the process holding the file and run it again. Marking is idempotent.

**4. Verify, read-only.** Each session's flagged count on the live store must equal the rehearsal copy's.

```bash
python - "$R" <<'PY'
import sys
from pathlib import Path
import duckdb

def flagged(path):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute("SELECT count(*) FROM candles WHERE is_synthetic").fetchone()[0]
    finally:
        con.close()

live = Path("data/market_data/nse/candles/1m")
bad = [(p.stem, flagged(live / p.name), flagged(p))
       for p in sorted(Path(sys.argv[1]).glob("*.duckdb"))
       if flagged(live / p.name) != flagged(p)]
print("sessions compared:", len(list(Path(sys.argv[1]).glob("*.duckdb"))), "| mismatches:", bad or "none")
PY
```

Expect `mismatches: none`. Then delete the scratch copy with `rm -rf "$R"`. Keep `$B` until the next run check has
read the store.

**Rollback**, only if step 4 fails: with the stack down and nothing holding the files, copy `"$B"/*.duckdb` back
into `data/market_data/nse/candles/1m/`.

## Not covered

- **2026-11-08**, unless PR #66 is merged first. See above.
- **A Category I split.** 31 EQ tickers carry two EQ ISINs across the master's snapshots (face-value changes), and
  none of them is Category I today. A Category I name that changes ISIN would bring back a random pick between its
  old and new EQ ISIN. Not fixed here.
- **A per-name post-condition.** `run()` still checks marks per file, so one name left unmarked passes silently. A
  check for unmarked carry-forward runs per symbol would have caught this defect in August. Not built here.
