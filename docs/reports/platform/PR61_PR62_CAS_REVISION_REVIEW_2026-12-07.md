# Review — PR #61 + #62: revised CAS timetable from 2026-12-07

Reviewed 2026-12-07 (~11:45 IST, the effective date). #62 is stacked on #61; reviewed as the combined end state
(`origin/cas-timings-upstox-correction`). Values checked against Upstox's 2026-12-03 announcement (cited in #62).

## Verdict

**Merge #62 into #61, then #61 — but not before fixing F1, and not before tonight's 22:00 DownloadAll unless F2 is handled.**
The values in #62 are right, and #62 is a real correctness fix over #61 (see F3). The era mechanism is sound:
`session_windows` resolves the latest era ≤ date, `SPECIAL_SESSIONS` still wins, and all pre-12-07 dates resolve unchanged.

## Values vs Upstox announcement

| Item | #61 | #62 (final) | Upstox page | |
|---|---|---|---|---|
| CAS window | 15:31–15:40 | 15:30–15:40 | 3:30–3:40 PM | ✅ #62 |
| Market+limit entry | ≤15:36 | ≤15:36 | 3:31–3:36 | ✅ |
| CAS-stock continuous end | 15:30 | 15:30 | 3:30 PM | ✅ |
| Derivatives close | 15:45 | 15:45 | 3:45 PM **except expiring index contracts on expiry day: 3:30 PM** | ⚠️ F1 |
| MIS square-off | 15:15 | 15:20 | 3:20 PM (CAS & non-CAS) | ✅ #62 |
| Expiry settlement | — | — | VWAP 15:00–15:30, no longer the CAS close | not modelled |

## Findings

**F1 — HIGH: expiring index F&O closes 15:30 on expiry day, but the schedule says 15:45 every day.**
The `derivatives` segment is one window per date. From 12-07, expiring index contracts stop at 15:30 on their
expiry day (Nifty Tuesday). Every consumer that bounds an exit by `session_window("derivatives", d)` now believes
it can trade an expiring weekly until 15:45: `core/options_wall/paper_executor.py:_squareoff_time` resolves the
default `squareoff="15:35"` to 15:35 — five minutes after an expiring contract has stopped trading. The PR note
("strategy hard exits like 15:35 remain inside the extended derivatives session") is false on expiry day for
expiring index contracts. NiftyShield uses `expiry_days_min = 2`, so it never holds the expiring contract on
expiry day and is probably unaffected; Options Wall needs checking. Fix options: a contract-aware close helper
(e.g. `derivatives_close(on, expiring_index: bool)`), or at minimum document the exception in
`session_schedule.py` and cap Options Wall's square-off at 15:25 on expiry day for expiring contracts. Related:
expiry settlement is now the 15:00–15:30 VWAP rather than the CAS close — anything that models settlement at the
auction close needs the date key too.

**F2 — HIGH (likely, verify tonight): the nightly CAS marker will probably fail every night from 12-07.**
`scripts/cas/mark_synthetic_bars.run()` raises `no carry-forward bars marked` for any session with an auction
window and zero synthetic bars. Under the new era the marker looks for zero-volume carry-forward bars in
[15:30, 15:40) — but the 1m store has **no bars after 15:29** (checked 2026-12-04: last stamp 15:29), and with
continuous trading running to 15:30 the 15:15–15:27 halt that produced carry-forward bars is gone. So 12-07
will very likely have nothing to mark → `RuntimeError` → `download_all_data._mark_cas_synthetic` returns False →
`all_ok = False` → DownloadAll exits non-zero and Telegram-alerts, every night, since each run's `mark_since`
lookback includes 12-07. Fix: make the "must have marks" assertion era-aware (skip it for `session >= CAS_REVISED`
unless bars exist inside the auction window), with a test. If merged unfixed before 22:00, expect tonight's alert.
Not merging today doesn't avoid the problem: the old era would then mark 15:15–15:34 on 12-07 as auction minutes
when they are real continuous trading.

**F3 — fixed by #62 (good): #61's 15:31 auction start leaves the 15:30 bar unmarked.**
`db_tick_aggregator._is_cas_carry_forward` and `mark_file` use the auction window's start; `mark_file`'s anchor
is `start - 1`. With 15:31, the 15:30 bar (first auction minute in a start-labelled store) would never be flagged
and would itself become the anchor. #62's 15:30 is both the exchange session and the correct marker boundary.
Another reason not to merge #61 on its own.

**F4 — MEDIUM: no tests for the new era.** Neither PR touches `tests/`. The "58 + 43 passed" are the existing
suites, which prove the old eras did not move but assert nothing about 12-07. Add: `session_window` for all four
segments on 2026-12-07 and 2026-12-04; `latest_intraday_exit(2026-12-07) == 15:20`; `is_order_type_permitted("MARKET")`
at 15:35 (allowed) and 15:36 (refused) on 12-07; SL refused at 15:30 on 12-07 but allowed at 15:20 (continuous now).

**F5 — MEDIUM: the source citation in `session_schedule.py` still says "exchange circular cited by Geojit".**
#62 corrected the values against Upstox but left the comment naming Geojit. The primary source is the SEBI
circular *Review of certain aspects of the Closing Auction Session, market timings and settlement methodology for
derivatives contracts* (Oct 2026), linked from the Upstox page. Cite it (and Upstox for the 15:20 square-off).

**F6 — LOW: knock-on behaviour worth stating in the PR, all automatic via `session_window`:**
- `daily_bhavcopy.session_close_stamp` labels daily bars 15:40 from 12-07 (was 15:35).
- `fo_1m_coverage.load_continuous_closes` (TS Basis Daily spot) moves its cutoff from 15:15 to 15:30 — correct
  for the new continuous close, but it is a construct change for TS Basis Daily formations from 12-07.
- `prune_post_close_bars.cash_close` becomes 15:40.
- `intraday_fees.py` re-exports the old `MIS_SQUAREOFF` (15:12); any caller using it directly instead of
  `latest_intraday_exit()` will keep 15:12 after 12-07.

**F7 — LOW: docs not updated.** CLAUDE.md's Data Layout CAS paragraph (continuous ends 15:15, derivatives to 15:40)
and `docs/reports/CAS_ADAPTATION_REGISTER.md` describe only the Aug-2026 era.

## Not a concern
- Era resolution and `SPECIAL_SESSIONS` precedence: correct.
- Live processes: merged code takes effect at the next orchestrator start (tomorrow 09:10); today's running stack keeps the old era.

## Resolution (2026-12-07, commit a3a04ac on `cas-timings-upstox-correction`, PR #62)
- **F1 fixed:** `session_schedule.derivatives_close(on, expiring_index)` returns 15:30 for an index contract on
  its own expiry day from 2026-12-07; Options Wall's `_squareoff_time(on, expiry)` uses it, so a DTE-0 fly squares
  off at 15:28 instead of 15:35. Correction to F1 above: Options Wall reaches this only through DTE-0 flies
  (`min_dte = 0`), because its time stop otherwise fires the session before expiry. The rule is applied to SENSEX
  (BSE) expiries too — the safe side, since the Upstox page covers NSE only.
- **F2 fixed:** the marker's "left unmarked" guard now fires only when the auction window holds zero-volume
  `NSE_EQ` bars. Old-era sessions are unchanged (they always have them).
- **F4 fixed:** revised-era tests added (session windows, 15:36 market cutoff, 15:20 square-off, expiring-index
  close, DTE-0 square-off, marker with/without auction bars). 238 passed in the affected suites; the 10 failures
  in the wider directories are identical on main.
- **F5 fixed:** source comment cites the SEBI circular and Upstox.
- Open: F6 (state the knock-on changes in the PR), F7 (CLAUDE.md / CAS register), expiry settlement on the VWAP.
