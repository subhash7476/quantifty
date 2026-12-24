# Corporate-action records stopped at 2026-09-11: cause, fix, and repair steps

**2026-12-24.** The code fix is in this change. **No live store has been touched.** §5 is for the operator.

## 1. What happened

`corporate_actions` and `adjustment_factors` in `equity_bhavcopy.duckdb` end at ex-date 2026-09-11. `equity_bhavcopy_adjusted`
therefore passes every later split and bonus through unadjusted: 23 factors for 22 names, among them TECHM
(1:1 bonus, 2026-11-30) and BOSCHLTD (5-for-1 split and 3:1 bonus, 2026-12-23).

- **Cause.** `download_all_data.py` ran only the loader, `ingest_corporate_actions.py`, which parses files in
  `corporate_actions_raw/`. `download_corporate_actions.py`, which fetches those files, was run by hand on 2026-09-12 and
  never since. Each night the loader re-read the same files and reported OK.
- **Why nobody saw it.** Nothing compared the records with the price store. This is the second time: the archive also
  stopped on 2026-07-10.
- **Why it lasts.** The builds store a forward return once and never revisit it. Loading the records corrects the view, not the
  stored returns.

## 2. What changed

| Piece | Behaviour |
|---|---|
| `download_corporate_actions.py --refresh` | Runs nightly before the load. Re-fetches the newest file's whole range up to today, because NSE adds and renames rows late. Starts a new file, overlapping by 90 days, once a file spans 300 days. An empty or bad reply fails and leaves the archive as it was. If the new list lacks a row of the old one, the old file is kept in `superseded/`. |
| `ingest_corporate_actions.py` | Rebuilds in one transaction, so a halt keeps the previous records. Where files overlap, the newest answers, so a moved ex-date is not loaded twice. |
| `check_corporate_actions.py` (new) | Fails the nightly job if the archive ends before the last session, if a split or bonus in the archive never reached `adjustment_factors` (the load halted), or if an F&O name opened below 0.7x or above 1.5x its last close with no matching factor. |
| `refresh_all_strategies.py` | Builds nothing while such an F&O move is unexplained. The next run after the records load catches up. |
| `repair_forward_returns.py` (new) | Finds stored returns that miss a corporate action. Dry run by default, and nightly after the refresh. `--apply` copies each store, then rewrites only those rows. |

A failed step gives `download_all_data.py` a non-zero exit, which `run_if_session.py` sends to Telegram.

**Limits of the check**
- The build gate sits in `refresh_all_strategies.py`, which the nightly job, the EOD worker and the dashboard button use. A build script run directly, or through the old `ts_basis_daily_forward_runner.py`, skips it.
- A 1:3 or smaller bonus moves the open too little for the price test. Only an up-to-date, loaded archive covers those.
- A demerger has no ratio in NSE's list. It is reported and stays unadjusted.
- If a move is real but NSE will never list it, add it to `SCOPE_EXCLUSIONS` in `ingest_corporate_actions.py`. Until then the
  refresh stays blocked.

## 3. Rehearsal on store copies (2026-12-24)

- **Before:** the check fails on the live records. It reports them stale and names TECHM and BOSCHLTD as the only
  unexplained F&O moves.
- **Load:** 23 factors and 23 events added, none removed or changed. Prices, entity intervals and universe membership are
  identical. The load took 26 s and the check passed afterwards.
- **BOSCHLTD:** its return from 12-22 to 12-23 reads +19.5 % from the adjusted view, not −94 %. That is the exchange's own close: 3,270,
  against an average traded price of 3,042 and a futures close of 2,915. The gap probably comes from the closing auction. It is not a missing action.
- **Repair:** one row changed in each of the four stores below, and nothing else in them. A second dry run found nothing.

Every stored forward return was also recomputed from the refreshed view (about 717,000 rows, back to 2016). The only other
differences come from the 2026-11-08 Muhurat formation, which moved the neighbouring dates: 214 daily rows of 11-06 and 199 `ts_basis`
rows of 10-30. That is a separate, known issue (`MUHURAT_2026_CAS_CLOSE_2026-12-18.md`), and the tool leaves those rows alone.

## 4. Stored outputs affected

**Repaired by §5**

| Store | Formation → next | TECHM stored | Correct |
|---|---|--:|--:|
| `carry/signals.duckdb` (monthly) | 2026-10-30 → 11-30 | −46.92 % | +6.15 % |
| `carry/weekly_signals.duckdb` | 2026-11-27 → 12-04 | −49.62 % | +0.77 % |
| `ts_basis/ts_signals.duckdb` (copied from weekly carry) | 2026-11-27 → 12-04 | −49.62 % | +0.77 % |
| `ts_basis_daily/ts_signals.duckdb` | 2026-11-27 → 11-30 | −47.60 % | +4.80 % |

BOSCHLTD is not stored wrongly yet: its first return across 12-23 is still to be written.

**Affected, and not repaired by loading the records**

| Output | Problem |
|---|---|
| Carry monthly, TECHM, 2026-11-30 | `neutralize.py` takes beta from raw closes, so the bonus counts as a −48 % day. The stored beta is 0.093; adjusted closes give 0.599. It feeds `z_carry_neut` (that date's whole cross-section is fitted together) and `carry/facts.duckdb`, where TECHM is in quintile 1. BOSCHLTD will be hit at the 12-31 formation, and both for the following 252 sessions. |
| Carry monthly from 2026-07-31 and weekly from 07-31 | Dividends come from BSE files fetched once, on 2026-07-10. The last ex-date is 07-31, so `div_adj_basis` equals `raw_ann_basis` for every name since. `z_carry`, `z_carry_neut` and the published facts carry no dividend adjustment. `ts_basis` and `ts_basis_daily` use the raw basis and are not affected. |
| ICICILIFE (was ICICIPRULI until 2026-10-23) | `symbol_entity_intervals` was last built in September, so the adjusted view drops the new name. Its forward returns are NULL in both carry stores and in the daily store, and `ts_basis` has no rows for it. In all, 144 symbols are missing. If one of them gets a split or bonus, the loader halts; the old records stay and the job fails. |
| TS Basis Daily combo paper book | `book_returns` divides raw futures closes. The book went into 12-23 short about Rs 1.3 lakh of BOSCHLTD (55,450 → 2,915), so the next formation will book a false gain of about Rs 1.25 lakh. It held no TECHM on 11-30. |
| VEDL demerger, 2026-04-30 | −59 % (monthly), −62 % (weekly, `ts_basis`), −65 % (daily). No ratio exists in the source. |

**Not affected:** `ts_signals_monthly.duckdb` (ends 2026-05-29), `carry/production.duckdb` (replays to 2022 plus the frozen
snapshot), and the ivol, lag, skew and trend stores (last built in July). POLICYBZR's −36 % on 2026-09-24 is a real fall:
it opened at 0.90x.

## 5. Operator steps

Run after 15:50 and before 22:00. **Copy first, then pull:** once the code is on `F:\Nifty`, the next scheduled download (22:00, or the
09:15 catch-up) loads the records by itself. It never rewrites stored returns.

**Do not pull `main` into `F:\Nifty` until this change is merged.** `main` already has PR 72, the TS Basis Daily price-basis
fix, and `F:\Nifty` does not (it was at `91ad871` on 2026-12-24). PR 72 lets the daily build run again. On today's records, without the check added
here, it would store about −94 % for BOSCHLTD on 2026-12-22.

**Decide about the combo paper book before step 2.** The stalled daily build is what keeps the false BOSCHLTD gain of about Rs 1.25 lakh (§4) out
of the book. Once the build catches up, the combo runner books 2026-12-23 at its next start. If the build catches up tonight, that is
Monday 2026-12-28 at 09:10 (12-25 is a holiday). Choose one:
- Merge a fix for `book_returns` first (recommended).
- Start the orchestrator with `NIFTY_PROFILE=trading` until the fix is in. This also leaves out the EOD worker.
- Accept the entry and correct the book afterwards.

1. Copy the equity store and the raw archive (about 880 MB):

```powershell
New-Item -ItemType Directory F:\Nifty\data\_baselines\ca_records_2026-12-24; Copy-Item F:\Nifty\data\market_data\equity_bhavcopy.duckdb, F:\Nifty\data\market_data\corporate_actions_raw F:\Nifty\data\_baselines\ca_records_2026-12-24 -Recurse
```

2. Pull the merged code:

```powershell
git -C F:\Nifty pull --ff-only
```

3. Fetch the list, load it, check it. The check must end with `OK`:

```powershell
python F:\Nifty\scripts\csmp\download_corporate_actions.py --refresh
```

```powershell
python F:\Nifty\scripts\csmp\ingest_corporate_actions.py
```

```powershell
python F:\Nifty\scripts\csmp\check_corporate_actions.py
```

4. List the wrong returns. Expect the four TECHM rows of §4. Then rewrite them (each store is copied to `data\_baselines\fwd_ret_ca_*` first):

```powershell
python F:\Nifty\scripts\signal_engine\repair_forward_returns.py --since 2026-09-12
```

```powershell
python F:\Nifty\scripts\signal_engine\repair_forward_returns.py --since 2026-09-12 --apply
```

**To undo:** copy the baseline files back.

If the 22:00 job later fails at `fwd-returns-check`, an action reached NSE's list after its return was stored: repeat step 4.
If it fails at `corp-actions-check`, read the names it prints. NSE was unreachable, or the action is not on its list.

The full TS Basis Daily rebuild still pending from `MUHURAT_2026_CAS_CLOSE_2026-12-18.md` §B recomputes every daily return from the
view. Run it after step 3, never before. It would also correct the daily TECHM row; the other three stores still need step 4.
