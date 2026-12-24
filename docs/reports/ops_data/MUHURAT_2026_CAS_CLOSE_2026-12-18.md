# 2026-11-08 Diwali Muhurat: the schedule now closes it through the auction

**Date:** 2026-12-18. **Status:** `core/market/session_schedule.py` fixed and tested. No store was written.
Two stored outputs need an operator step, described below.

Merging writes nothing by itself. The nightly re-mark reaches back 7 days (30 with `--full`), and 11-08 is outside
that window.

## Summary

- **The 11-08 entry described a session that did not happen.** `6d55274` (2026-11-18) registered it with
  `_special()`, the pre-CAS shape: every segment 14:20–15:30, and no auction.
- **The session closed through the Closing Auction Session.** It used the 2026-08-03 timetable from a 14:20 open,
  as both the bars and NSE/CMTR/76941 show:

  | Segment | Was | Now |
  |---|---|---|
  | `cash_cat1` | 14:20–15:30 | 14:20–15:15 |
  | `cash_cat2` | 14:20–15:30 | 14:20–15:30 (unchanged) |
  | `cash_auction` | none | 15:15–15:35 |
  | `derivatives` | 14:20–15:30 | 14:20–15:40 |

- **No other date moved.** `session_windows` was compared, main against this branch, for all four segments on every
  date from 2023-01-01 to 2027-12-31 (7,304 cells):
  - 3 cells differ, all on 11-08;
  - `derivatives_close` differs only on 11-08, 15:30 → 15:40 with either flag.
- **Two stored outputs read 11-08 through the old windows and need an operator step:**
  - The 1m store's `is_synthetic` on 11-08: 28 carry-forward bars are unmarked.
  - TS Basis Daily: the 11-08 formation priced 170 of 218 names at the auction print, not the continuous close.

  No other stored output needs a rebuild.
- **Until this change is on `main` in `F:\Nifty`, do not run `scripts/cas/clear_false_synthetic.py --apply`.**
  Under the old windows it reads all 3,024 correct marks on 11-08 as false, and would clear them.

## What the session was

### The bars

The bars were read from copies of the store taken on 2026-12-18 at 18:12, with the stack down. No live store was
opened. `2026-11-08.duckdb` holds 236 symbols (233 `NSE_EQ`, 3 `NSE_INDEX`), with 70 bars each from 14:20 to 15:29:
16,520 bars in all.

- **Category I: 218 names.** All are in the file, and each maps through exactly one EQ ISIN.
  - All 218 last trade at 15:14.
  - From 15:15 to 15:28, every one sits flat at its 15:14 close with zero volume. That is 3,052 bars, with no
    exception.
  - All 218 print at 15:29, with volume.
  - The 15:29 print equals the bhavcopy close for all 217 names that join it. The last bar before 15:15 equals it
    for only 48.
- **Category II: 15 names.**
  - They trade on with volume to 15:29: 224 of their 225 bars from 15:15 onward have volume.
  - Their 15:29 bar equals the bhavcopy close for none of the 15, because those closes are 30-minute VWAPs.
- **Indices.** Volume is 0 on every bar, as always.
  - Nifty 50 holds at its 15:14 close, 25,023.70, from 15:15 to 15:28. It closes at 15:29 on its 1d close,
    24,986.40.
  - Nifty Bank holds at 58,923.65 and closes at 58,850.65, which is its 1d close.
  - India VIX keeps moving through 15:29, because options traded through the cash halt.

MOTHERSON (`NSE_EQ|INE775A01035`) shows the pattern:
- 15:14 closes at 159.30, on 38,961 shares;
- 15:15 to 15:28 sit flat at 159.30 with no volume;
- 15:29 prints 159.40 on 31,738 shares, which is the bhavcopy close.

### The circulars

**Cash market.** NSE/CMTR/76941 (Ref 149/2026, 19 October 2026,
<https://nsearchives.nseindia.com/content/circulars/CMTR76941.pdf>) sets the session's capital-market timetable.
It was read in full.

| Phase | Time |
|---|---|
| Pre-open order entry | 14:05–14:15 (limit orders only from 14:10) |
| Pre-open matching and buffer | 14:15–14:20 |
| Normal market open | 14:20 |
| Normal market close, CAS securities | 15:15 |
| Reference price and transition to CAS | 15:15–15:20 |
| CAS order entry | 15:20–15:30 (limit orders only from 15:25; random close in the last 2 minutes) |
| CAS matching and trade confirmation | 15:30–15:35 |
| Normal market close, non-CAS securities | 15:30 |

**F&O.** NSE/FAOP/76940 (same date, <https://nsearchives.nseindia.com/content/circulars/FAOP76940.pdf>) would not
render here. The F&O normal market of 14:20–15:40 comes from secondary reports of that circular:
- <https://www.potoosresearch.in/news/muhurat-trading-2026-diwali/>
- <https://blinkmoney.in/news/muhurat-trading-2026-on-8-november-nse-timings-settlement-and-the-10-november-holiday>

The store cannot check that close either: `futures_candles` holds 7 rows, all from June.

### How the windows were set

- **`cash_cat1` ends at 15:15.** That is the circular's close for CAS securities, and 15:14 is the last continuous
  minute in the bars.
- **`cash_auction` is 15:15–15:35**, the same window the 2026-08-03 era uses.
  - It opens at the continuous close, so the marker anchors on 15:14.
  - It ends where the circular's matching ends. The store stops at 15:29, so no bar attests to 15:35.
- **`cash_cat2` stays 14:20–15:30.**
- **`derivatives` is 14:20–15:40.** This rests on the secondhand source above.

## The change

**The schedule.**
- `_special_cas(opens, auction, cat2_close, derivatives_close)` now sits beside `_special()` in
  `core/market/session_schedule.py`. It describes a one-block special session that closes through the auction.
- Category I's window ends where the auction opens. The marker relies on this, because it anchors on the minute
  before the auction.
- `_special()` is unchanged and still describes the pre-CAS sessions.
- 2026-11-08 now uses `_special_cas()`.
- The comment block above `SPECIAL_SESSIONS` now carries the 11-08 bar counts and both circulars. It says "no bar
  attests to the closing session" for the pre-CAS sessions only.

**Tests: 12 new cases.** Nine failed on main for the expected reason. The other three are regression guards that pass
on both: Category II on 11-08, and the sessions on 11-06 and 11-09.

| File | What it checks |
|---|---|
| `tests/market/test_session_schedule.py` | The four 11-08 windows. Category I halts at 15:15 while Category II and derivatives trade on. 11-06 and 11-09 still follow the era. A guard: every special session from `CAS_EFFECTIVE` on has an auction that starts where Category I stops. |
| `tests/cas/test_mark_synthetic.py` | MOTHERSON's 11-08 bars: 14 marked, 15:15 → 15:28. |
| `tests/cas/test_fo_1m_coverage.py` | The continuous close is the 15:14 bar (159.30), not the 159.40 print. |
| `tests/database/ingestors/test_aggregator_synthetic.py` | A flat zero-volume bar at 15:20 is carry-forward; the 15:29 print is not. |
| `tests/database/providers/test_daily_bhavcopy_close_stamp.py` | The daily bar is stamped 15:35. |

## Readers: what changes on 11-08

These are code paths only. None of them writes a store when this change merges.

| Reader | Before, on 11-08 | After |
|---|---|---|
| `scripts/cas/mark_synthetic_bars.py` (`mark_file`, `run`) | Skips the day, because there is no auction | Marks the flat, zero-volume bars from 15:15 that match the 15:14 close |
| `db_tick_aggregator.is_carry_forward`, as used by `scripts/cas/clear_false_synthetic.py` | Every 11-08 mark reads as false: 3,024 rows, 216 names | No 11-08 mark reads as false |
| `scripts/cas/fo_1m_coverage.load_continuous_closes` (TS Basis Daily's post-CAS spot) | The last traded bar before 15:30, which is the auction print | The last traded bar before 15:15; 170 of 218 closes change |
| `daily_bhavcopy.session_close_stamp` | Stamps the daily bar 15:30 | Stamps it 15:35, as on every session of the 2026-08-03 era. The value is the official close either way. |
| `cas_rules.is_order_type_permitted` (no callers outside tests) | Allows every order type | From 15:15 to 15:35, refuses SL, SL-M, IOC, iceberg and disclosed orders. From 15:25, refuses market orders, as the circular's limit-only phase does. |
| `scripts/cas/prune_post_close_bars.py` | Treats 15:30 as the cash close | Treats 15:35 as the cash close. The store ends at 15:29, so nothing is pruned either way. |

These readers behave the same on 11-08 before and after. Each reads only `cash_cat2`, a window start, membership of
`SPECIAL_SESSIONS`, `CAS_EFFECTIVE`, or today's window:
- `prune_misdated_bars.py`, `isd/census_1m_labeling.py` and `bar_labeling.py`;
- `options_wall/paper_executor.py`, `gex_xs_5d/run_stage.py`, `jev_nms_1/eligibility.py` and `vwap_rev/common.py`;
- `research/nifty_shield_diag/afternoon_variance.py` and `options_seller_edge/straddle_cycle_capture.py`;
- the 1m backfill and ingest scripts, except `backfill_n100_1m.py`, which marks the sessions it backfills through
  `mark_file` (the marker row above);
- `MarketHours`, which never treats a Sunday as a trading day;
- `cas_rules.latest_intraday_exit`.

`session_schedule.py` is not in E008's `EXECUTION_GLOBS`, so no re-pin is needed.

## Stored outputs

| Output | Did it read 11-08 through the old windows? | What it needs |
|---|---|---|
| 1m `2026-11-08.duckdb`, `is_synthetic` | Yes: 28 bars are unmarked (detail below the table). | A re-mark: operator step A |
| TS Basis Daily `ts_signals.duckdb` | Yes: the 11-08 formation, built after 11-18, priced spot at the 15:29 print for 170 of 218 names. The other 48 have a 15:14 close equal to the print. Its annualized basis is off by 0.023 at the median and 0.227 at most. | A full rebuild: operator step B |
| TS Basis Daily `ts_facts.duckdb` | Yes, through the signals it is built from. | Republished by step B |
| TS combo paper book, `combo_paper.duckdb` | Indirectly. It never traded 11-08: `combo_daily` goes from 11-06 to 11-09. Its decisions from 11-18 on used z-scores whose lookback held the mispriced 11-08 basis. | Nothing. It is a forward record, and restating it is the operator's call. |
| Carry: `production.duckdb`, signals, facts | No. Carry uses bhavcopy prices, and `production.duckdb` has no 11-08 rows. | Nothing |
| ISD census, PTMS | No: they read `cash_cat2`. | Nothing |
| E008, Options Wall, GEX-XS-5D, the straddle capture | No. They have no Sunday session, skip or exclude special sessions, or read only today's window. | Nothing |

**How the 28 bars came to be unmarked:**
1. The file's 3,024 marks were written on 2026-11-16, before `6d55274`, while 11-08 still resolved through the era
   table. Those marks are correct.
2. On 11-16, the ISIN-map defect that [PR #65](https://github.com/subhash7476/quantifty/pull/65) fixes left
   MOTHERSON's and CHOLAFIN's 28 bars unmarked.
3. Since 11-18, the marker has skipped the day, so the 28 bars stay unmarked.

These 28 bars carry the exposure PR #65 describes for its 79 sessions, on one more session: a reader that filters on
`is_synthetic = FALSE` kept them as trades. The re-mark fixes the flag.

### TS Basis Daily: size of the correction

These figures were recomputed on copies, holding every other input fixed.

- **11-08.** 166 z-scores change, by up to 4.15. 38 of them cross |z| = 0.7, the combo's conviction threshold.
- **The 27 formations after 11-08, through 12-17.**
  - 4,539 z-scores move, by at most 0.147, and 3 of them cross 0.7.
  - On liquid names, a raw-z quintile proxy changes 124 cells across 13 formations.
- **A second difference, which predates this change; the same rebuild clears it.**
  - The stored raw z for 11-09, 11-11, 11-12, 11-13, 11-16 and 11-17 does not match a sequential recompute. That is
    1,295 cells, up to 0.49 apart on 11-16.
  - Those formations were built before 11-08's data existed. `--incremental` computes z for new dates only, so 11-08
    was never in their lookback.
  - From 11-18 on, stored and recomputed z agree to rounding.

## Operator steps

The conditions are the same as for PR #65's procedure:
- Run every step from `F:\Nifty`, on `main` and pulled, in one Git Bash window.
- Stay outside 09:10–15:50, and away from the 22:00 DownloadAll and the morning catch-up.
- Leave no Python process holding a store open.

### A. Re-mark 2026-11-08 (28 bars)

The path depends on [PR #65](https://github.com/subhash7476/quantifty/pull/65), the EQ-only marker, which was still
open on 2026-12-18. Pick the path that matches the state of `main` when you run it.

**1. #65 is merged and its one-off has not run yet.** This is the simplest path. Run #65's procedure as written:
`docs/reports/ops_data/CAS_REMARK_EQ_ISIN_PLAN_2026-12-18.md`.
- Its baseline already copies 11-08, and its rehearsal and apply now reach that day.
- Expect `bars_flagged` to be 28 higher than it would otherwise be: 1,279 instead of 1,251, if nothing has drifted.
- Expect 11-08 to go from 3,024 flagged bars to 3,052.
- Its "Left out by design: 2026-11-08" section no longer applies.

**2. #65's one-off has already run.** Re-mark the one file:

```bash
B=data/_baselines/muhurat_2026_remark_$(date +%F)
mkdir -p "$B"
cp -p data/market_data/nse/candles/1m/2026-11-08.duckdb "$B/"
R=$(mktemp -d)
cp -p "$B/2026-11-08.duckdb" "$R/"
mark1108() {
python - "$1" <<'PY'
import sys
from datetime import date
from pathlib import Path
sys.path.insert(0, ".")
import scripts.cas.mark_synthetic_bars as m
d = date(2026, 11, 8)
print(m.mark_file(Path(sys.argv[1]), d, m.cat1_isin_symbols(d)))
PY
}
mark1108 "$R/2026-11-08.duckdb"                            # rehearsal: prints 28
mark1108 data/market_data/nse/candles/1m/2026-11-08.duckdb  # apply: prints 28
```

Then verify, read-only:

```bash
python - <<'PY'
import duckdb
con = duckdb.connect("data/market_data/nse/candles/1m/2026-11-08.duckdb", read_only=True)
print(con.execute("SELECT count(*) FROM candles WHERE is_synthetic").fetchone()[0])
print(con.execute("""
    SELECT symbol, count(*), min(timestamp)::TIME, max(timestamp)::TIME FROM candles
    WHERE is_synthetic AND symbol IN ('NSE_EQ|INE775A01035', 'NSE_EQ|INE121A01024')
    GROUP BY 1 ORDER BY 1""").fetchall())
con.close()
PY
```

- Expect `3052`, then 14 rows each for CHOLAFIN (`INE121A01024`) and MOTHERSON (`INE775A01035`), 15:15 → 15:28.
- `mark_file` writes no `.pre_cas_mark`. The existing one, from 2026-11-09 and holding no marks, is left as it is.
- **Rollback:** with the stack down, copy `$B/2026-11-08.duckdb` back.

**3. This change is merged and #65 is not.** Leave 11-08 alone. Main's marker maps MOTHERSON and CHOLAFIN to their
EQ or their debt ISIN at random. On copies with this schedule, one run marked CHOLAFIN's 14 bars and another marked
MOTHERSON's.

### B. Rebuild TS Basis Daily

> **Do not run this from a checkout without the split fix (2026-12-23).** A full rebuild re-reads every post-CAS 1m
> file, and Upstox serves days fetched after a split or bonus already adjusted. Rehearsed on copies on 2026-12-23, the
> rebuild moved TECHM's basis for 11-20, 11-23, 11-25, 11-26 and 11-27 from about 0.05 to about 10 (1:1 bonus, ex
> 11-30), and its z on 11-20 from 0.12 to 102. The build now recovers the ratio from the day's own open, high and low.
> BOSCHLTD (ex 12-23) also changed ISIN, so its sessions are now looked up under the ISIN in force on each date.

```bash
cp -p data/signal_engine/ts_basis_daily/ts_facts.duckdb \
  data/_baselines/ts_basis_daily_facts_pre_muhurat_$(date +%F).duckdb
python scripts/refresh_all_strategies.py --force --skip-carry --skip-ts-basis
```

**What the command does:**
1. `--force` runs `build_ts_basis_daily.py` without `--incremental`. That builds beside the store, copies the old
   store to `data/_baselines/ts_basis_daily_signals_<timestamp>.duckdb`, then replaces it.
2. `publish_facts.py` and `apply_recovery_filter.py` follow, as they do every night.
3. `publish_facts.py` replaces the facts file without taking a baseline of its own. That is why the copy comes first.

**When and with what effect:**
- Run it with the stack down, because the builds ran out of memory beside the live stack on 2026-09-29.
- The combo book's next cycle trades only formations after the last one it processed, so its history is untouched.
  Later formations read the corrected lookback.

**Why it should not wait.** `--incremental` computes each new formation's z from the stored `raw_ann_basis` and never
recomputes 11-08's. The mispriced value therefore stays inside the 252-row lookback of every new formation for about a
year, not only in the 27 formations measured here.

**What had not been rehearsed on 12-18** (it was on 12-23, see the note above). The expected changes below come from a sequential recompute of z from the stored
inputs, not from a run of the build. That recompute agrees with the stored z, within 1e-9, on 493,496 of the 494,791
stored cells across the whole history. The other 1,295 are the cells on the six formations described above.
- A full build re-checks every post-CAS date, which `--incremental` never revisits. It stops on a name that has no
  continuous-session bar, and if it stops, the old store stays in place.
- On the 2026-12-18 copies, every FUTSTK name on all 95 post-CAS dates maps to a 1m key. A rename since a date was
  built will therefore not stop it.

**Check, read-only, against the baseline the build wrote:**

```bash
python - "$(ls -t data/_baselines/ts_basis_daily_signals_*.duckdb | head -1)" <<'PY'
import sys
import duckdb
con = duckdb.connect()
con.execute(f"ATTACH '{sys.argv[1]}' AS old (READ_ONLY)")
con.execute("ATTACH 'data/signal_engine/ts_basis_daily/ts_signals.duckdb' AS new (READ_ONLY)")
print("rows old/new:", con.execute("SELECT (SELECT count(*) FROM old.signals), (SELECT count(*) FROM new.signals)").fetchone())
for row in con.execute("""
    SELECT formation_date,
           count(*) FILTER (WHERE abs(o.raw_ann_basis - n.raw_ann_basis) > 1e-12) AS basis_moved,
           count(*) FILTER (WHERE abs(o.raw_z - n.raw_z) > 1e-9) AS z_moved,
           round(max(abs(o.raw_z - n.raw_z)), 3) AS max_dz
    FROM old.signals o JOIN new.signals n USING (formation_date, underlying)
    GROUP BY 1 HAVING basis_moved > 0 OR z_moved > 0 ORDER BY 1""").fetchall():
    print(row)
PY
```

- **Basis:** expect it to move on 2026-11-08, for 170 names. Names whose bars were re-fetched after a split or bonus
  (TECHM 11-20 → 11-27, BOSCHLTD from about 12-16) may also move by price rounding only.
- **z:** on the copies, stored against a sequential recompute with the corrected basis:

  | Formations | Cells that move | Largest move |
  |---|---|---|
  | 11-08 | 166 | 4.15 |
  | 11-09 → 11-17 (6) | all 1,295 | 0.49 |
  | 11-18 → 12-17 (21) | 3,528 | 0.11 |
  | Before 11-08 | none | — |

  Formations built after 12-17 also hold 11-08 in their lookback, so expect them to move by similarly small amounts.
- **Any other row:** a full rebuild recomputes every formation from today's inputs. A changed row elsewhere means an
  input changed after that formation was built. Look at it before relying on the new store.

### Interim: `clear_false_synthetic.py`

Until this change is on `main` in `F:\Nifty`, do not run `scripts/cas/clear_false_synthetic.py --apply`.
- Its default `--from 2023-01-02` includes 11-08.
- Under the old windows, `is_carry_forward()` rejects every mark on 11-08. On a copy, `false_marks()` returned 3,024
  rows on 216 names, from 15:15 to 15:28: every correct mark that day.
- With this change it returns 0.
- The script takes a baseline before it clears, so a clear could be undone. But nothing would prompt anyone to undo
  it.
- No scheduled job runs the script: the nightly chain calls the marker, never this script.
- The warning lapses once this change is on `main` and `F:\Nifty` is pulled.

## How this was checked

Every check ran on copies in a scratch directory, taken with the stack down. No live store was opened.

- **The bars:** the counts above, per minute and per Category, against `cas_category`, the instrument master's EQ
  rows, and the equity and 1d bhavcopy.
- **The schedule diff:** main's module and this branch's, loaded side by side and compared on every date from
  2023-01-01 to 2027-12-31.
- **`clear_false_synthetic.false_marks()`** on the 11-08 copy under each schedule: 3,024, then 0.
- **The marker, on a fresh copy each run.**
  - PR #65's `mark_synthetic_bars.py`, `run(apply=True, since=2026-11-08)`, with this schedule:
    - 28 bars flagged, MOTHERSON and CHOLAFIN only, 15:15 → 15:28;
    - no bar went from TRUE to FALSE;
    - a second run flagged 0.
  - PR #65's marker with main's schedule: 0 bars flagged.
  - Main's marker with this schedule: 14 bars of one name or the other, varying by run.
- **`load_continuous_closes()`** on the copies under each schedule, for 218 names:
  - main's windows give the 15:29 print for all 218;
  - the new windows give the last traded bar before 15:15 for all 218;
  - 170 of the closes differ.
- **TS Basis Daily:** the stored formations, compared with a sequential recompute from the stored inputs, with and
  without the corrected 11-08 basis.
- **Name mapping for a full TS rebuild:** `fo_equity_keys()` over all 95 post-CAS FUTSTK dates on the copies left no
  name unmapped.

## Not covered

- **The derivatives close is secondhand.** If NSE/FAOP/76940 gives another time, only `derivatives` on 11-08
  changes, and no stored output reads it.
- **CLAUDE.md's Muhurat list,** in the CAS paragraph, still shows only the three pre-CAS sessions. PR #65 rewrites
  that paragraph, so add 2026-11-08 there once #65 is merged, to avoid a conflict.
- **The next Muhurat.**
  - `_special_cas()` can express either CAS timetable. From 2026-12-07, Category I trades until the auction opens at
    15:30.
  - Take the next session's times from its circulars and register it before it happens.
  - The guard test fails on a post-CAS entry that has no auction.
