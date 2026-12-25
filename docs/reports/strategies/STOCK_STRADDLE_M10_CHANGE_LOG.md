# STOCK-STRADDLE-M10 — Post-Freeze Change Log

The pre-registration (`STOCK_STRADDLE_M10_PRE_REGISTRATION.md`, FROZEN 2026-09-28, SHA-256
`03672fd0ce4e90f30081a4d55d57303319120e0e9cad92dc9a03a5e6068c918b`) reserves §12 for
mechanical fixes to the capture tool. Appending to §12 would change the frozen file's digest, so
the entries live here instead. **No entry may alter a rule in the pre-registration.**

| # | Date | File | Change | Rule affected |
|---|---|---|---|---|
| M1 | 2026-09-28 | `straddle_cycle_capture.py` | `--immediate` and a manual `--role entry\|exit` now refuse to run without `--dry-run` (exit 2). Only the calendar-driven scheduled run can write production `entry`/`exit` rows. Before this, a manual non-dry run could give a cycle a second entry capture the pre-registration does not define. | None. Protects §5 and §8 |
| E1 | 2026-09-28 | `straddle_cycle_evaluate.py` (new) | The offline scorer implementing §3 (U1–U5), §4, §6, §7, §8, §1 and §9 from the capture store. It reads no forward P&L to choose anything. | None. Implements the frozen rules |
| M2 | 2026-12-18 | `straddle_cycle_capture.py` | T-10 and T-1 count regular sessions only: `is_session`, and not in `session_schedule.SPECIAL_SESSIONS`. Both `sessions_before` and `cycle_role` use it. Before this, every session in the calendar counted, so registering the 2026-11-08 Muhurat moved T-10 of the 2026-11-23 expiry from 11-06 to 11-08. | None. Restores §2 and D10 |
| E2 | 2026-12-18 | `straddle_cycle_evaluate.py` | The scorer counts sessions as M2 does. It also refuses a cycle whose entry or exit capture is dated only on days other than T-10 or T-1. Before this, it recorded such an entry as void and priced such an exit on the §6 fallback. | None. Protects §8 and §6 |
| E3 | 2026-12-19 | `straddle_cycle_evaluate.py` | When a split or bonus falls inside a hold, the exit price is put on the entry's share basis before it is compared. The §6 bhavcopy fallback finds each contract under its exit-day symbol and strike. Before this, the price drop from the split counted as profit. | None. Applies §6's per-share formula to a contract the exchange has re-denominated. **Approved by the operator on 2026-12-19** |
| M3 | 2026-12-19 | `download_corporate_actions.py`, `straddle_cycle_capture.py` | NSE's corporate-action reply is kept as sent and stored as ok only if it is a whole list, with no rows, one or many. A lost ban file or corporate-action list reaches the operator by Telegram at once. Before this, a list with one row, or a short reply that was not the list, was stored as "none announced" without the reply, and a failed fetch was only printed to the log. | None. Restores §5's "stored as raw bytes" and serves D5's fallback |
| E4 | 2026-12-19 | `straddle_cycle_evaluate.py` | The cycle row's `ca_source` says "none announced" only for a stored list with a header and no rows. A stored body of 0 bytes is labelled unverifiable. Before this, 0 bytes read as "none announced". | None. Serves D5's disclosure |
| M4 | 2026-12-19 | none (`core/market/session_schedule.py`) | Since 2026-12-07 the passes run five minutes later: 15:25, 15:35, **15:40 (primary)** and 15:43. NSE's revised timetable moved the derivatives close from 15:40 to 15:45, and the tool counts back from that close. The tool itself did not change. | None. D2 sets the passes in minutes before the derivatives close |
| M5 | 2026-12-25 | none (`core/market/nse_holidays.py`, `core/market/trading_calendar.py`) | The calendar covers 2027, from NSE/CMTR/78111 (2026-12-22). Cycle 4 expires Mon **2027-01-25**, because 01-26 is a holiday: entry **2027-01-11**, exit **2027-01-22**. Without it, scheduled runs stop with `OutsideCoverage` from 2026-12-29, when they look ahead to that expiry; no capture is due on 12-29 to 12-31. NSE's list also confirms the Friday 2027-10-29 Muhurat. No cycle holds across it. | None. §2 requires it before cycle 4 |

## E1 — how the scorer reads the rules

These are readings of the frozen text, written down before any cycle is scored.

1. **Per-rule exclusion counts** attribute each name to the *first* rule it fails, in the U1–U5 table order.
   - Example: in the ban period a name's options stop trading, so it usually fails U2 (no traded ATM pair) before U4 is reached.
   - It is excluded either way. Only the attribution in the report changes.
2. **D5 and combined purposes** (amended 2026-09-28, before any live CA list was captured).
   - NSE often puts several actions in one `PURPOSE`, e.g. "Bonus 1:1/ Dividend- Rs 5 Per Share" or "Annual General Meeting / Dividend - Re 0.60/- Per Share / Bonus 1 : 1". The register holds at least 15 such rows.
   - The scorer drops the `/-` rupee suffixes and any `(…)` notes, then splits the purpose into components on `/` and "and".
   - A component naming a general meeting is **neutral**. A dividend component contributes its amount, read as `Rs` or `Re`; "NIL Dividend" counts as 0.
   - **Any other component is a price-adjusting action and excludes the name, whatever the size of an accompanying dividend.** This follows D5's "any purpose other than a dividend".
   - A dividend whose amount cannot be read (a bare "Dividend" or "Special Dividend") excludes the name. An unsized dividend cannot be shown to be under 2 %.
   - Several dividend amounts, such as a final and a special dividend, are summed.
   - Swept over all 40 distinct dividend purposes in `corporate_actions`: none was misread as adjusting. The 7 without a readable amount were a bare "Dividend", "Final Dividend", "Interim Dividend", "Special Dividend", preference-share and mutual-fund dividends (neither can match a FUTSTK symbol), and "NIL Dividend", which is now read as 0.
3. **D5 symbol match** is on NSE `SYMBOL`, for any series.
   - The capture's universe is FUTSTK symbols, so a gold-bond or debt series can never match.
4. **§6 exit fallback reference** = the maximum of two values:
   - the highest LTP captured for that key in any exit pass that day, whether on time or not;
   - the T-1 bhavcopy close, or the settle if the leg did not trade.
   - If neither exists, the scorer **refuses to score** the cycle rather than guess. The cycle is then scored once the T-1 bhavcopy is ingested.
5. **§8 void** is tested on the entry capture's on-time passes only. A pass that started late counts as not taken.
6. **§9** is evaluated in expiry order from counted cycle 6 onward. The first trigger ends the test.
   - The §1 confirmation uses the first 36 counted cycles only.

## Smoke read (entry side only, dry capture, not a cycle)

Evaluating the 2026-09-28 dry-run capture as if it were an entry, for the 2026-10-27 expiry:
- universe 210; **203 eligible**;
- U2 excluded 2: MANAPPURAM and SAIL, both in the ban period;
- U3 excluded 3: ATHERENERG, MAHABANK and SAGILITY, recent F&O entrants short of 40 of 60 returns;
- U4 excluded 2: KAYNES and LICHSGFIN;
- U5 excluded 0.

This checks the mechanics only. No return was computed, and the dry capture is not a cycle.

## M2 / E2 — the 2026-11-08 Muhurat and the November cycle

**The defect.** §2 and D10 count regular sessions only. They name the Sunday 2026-11-08 Muhurat as one that does not count,
and §2 pins cycle 2 (expiry 2026-11-23) to entry 2026-11-06 and exit 2026-11-20. The code counted
`trading_calendar.is_session`, which is also True for a special session. The two agreed until commit `6d55274` registered
11-08 in the calendar on 2026-11-18. From then on the code put T-10 of that expiry on 11-08. T-1 did not move.

**What the November cycle used,** read on 2026-12-18 from a copy of `capture.duckdb`:

| | Entry | Exit |
|---|---|---|
| Date | **Fri 2026-11-06** | **Fri 2026-11-20** |
| Passes | 4, each started within 0.1 s of plan | 4, each within 0.1 s |
| Futures quoted | 218 of 218 on every pass | 218 of 218 on every pass |
| Artifacts | Ban file stamped 06-NOV-2026; corporate-action list of 29 rows, ex-dates 11-09 to 11-20 | none needed |

- These are the dates §2 pins. The store holds nothing dated 11-07 to 11-09.
- The entry was right because it ran 12 days before the calendar changed.
- One held name was adjusted during the hold. ONGC's strikes fell by Rs 8 on 2026-11-12, for an interim dividend that was
  not on the entry list, so under D5 it stays in the book. Its keys and lot did not change, so its entry and exit prices
  compare per share. No other contract held in cycle 1 or 2 changed strike or lot between entry and exit.
- **No recorded result is wrong.** There is no `cycles.duckdb` beside the capture store and no trace of a scorer run
  elsewhere, so no cycle has been scored yet, cycle 1 included.

**What the old scorer would have written.** Run on copies, it looked for the entry on 11-08, found no passes, and recorded
the cycle as **VOID, "entry capture futures coverage 0%"**, with exit status 0. The cycle would have left the count, and
under §8 the window would have grown by one. With the change, the same copies score on 11-06 and 11-20: universe 218,
207 eligible (U2 1, U3 10, U4 0, U5 0), no leg on the fallback. That was a check on copies, not the cycle's recorded
score, so its return is left out here.

**Order of work.** The rule came from the frozen text, and the fix was committed (`dc66c08`) before any November return was
computed.

**How the code now reads D10:**

1. A regular session is a date where `is_session` is True and which is not in `session_schedule.SPECIAL_SESSIONS`.
2. This covers a Muhurat on a weekday, which a weekend rule would miss. For the 2025-10-28 expiry, T-10 is 10-10; counting
   the Tuesday 10-21 Muhurat would give 10-13.
3. A weekend session on the standard schedule, such as the Saturday 2025-02-01 Budget session, **is** counted: it is in
   `is_session` and not in `SPECIAL_SESSIONS`. None is known for the rest of the window. 1 February falls on a Monday, a
   Tuesday and a Thursday in 2027, 2028 and 2029.
4. U3's 20-day and 60-day windows still use every futures-bhavcopy date, 11-08 included, because §3 defines them "as in
   `build_stock_straddles.py`".

**Other cycles:**

- **Cycles 1 and 3 are unchanged,** and so is the 2026-12-28 exit capture. From 2026-10-01 to 2026-12-31 the old and new
  counts differ only on 11-06 and 11-08.
- **October 2028 has the same exposure.** The Muhurat is expected on Tuesday 2028-10-17, inside the hold of the 2028-10-31
  expiry whatever holidays NSE declares. With no holiday in that hold, the old count would put T-10 on the Muhurat itself.
- **October 2027 does not.** Friday 2027-10-29 falls between the October expiry and the November entry.
- Both dates come from panchang calendars. NSE has published neither year.

**Obligations that follow:**

- Put a Muhurat in `SPECIAL_SESSIONS` before the T-10 of the cycle that contains it. One that is missing there counts as a
  normal session if it falls on a weekday, or if it was added to `ADDITIONAL_SESSIONS` alone. The capture then runs on the
  wrong day.
- If the scorer refuses a cycle under E2, its message gives the captured date and the calendar's date. Settle which is right
  and log it here. If the capture is the wrong one, the cycle is void under §8; the scorer does not record that by itself.

**Left as it is.** If a special session ever fell directly before an entry day, the scorer would stop at U3 with
"futures_bhavcopy ends …; U3 needs T-11 = …". That is a refusal, not a wrong score, and no known cycle has that layout.

## E3 — a split, bonus or dividend inside a hold

**Written down on 2026-12-19, before any exit price of cycle 3 exists.** That exit capture runs on 2026-12-28. The operator
approved the reading on 2026-12-19, as it stood at commit `e16a28b`.

**What is coming.** BOSCHLTD is in cycle 3's book (entry 2026-12-14). On 2026-12-23 it splits 5-for-1 and issues 3 bonus shares
for each one held, so one share becomes 20.

- Both resolutions passed in the postal ballot that closed on 2026-12-17: the split with 99.99 % of the votes, the bonus with
  98.67 % (Bosch's filing to NSE that evening).
- NSE/FAOP/78078 (2026-12-18) sets the contract terms: adjustment factor 5 × 4 = **20**, effective 2026-12-23. The December
  lot goes from 25 to **500**.
- The corporate-action list stored at entry has no rows, so D5 keeps the name in the book. That list may have been lost: see M3.

**The defect.** §6 compares an entry bid and an exit ask, both per share. The contract keeps its key through the split, so the
exit is still quoted, but per new share. The ask would look 95 % cheaper with nothing earned.

**The reading.** The position is one contract from entry to exit. NSE Clearing carries it across as one contract at the adjusted
lot (its circular for the TECHM bonus, NCL/CMPT/77593). So the price to buy it back, per share sold at entry, is:

> quoted exit price × (lot on the exit day ÷ lot at entry)

This is applied only when the shares themselves were divided:

| Change during the hold | Strikes of the name | Lot | Exit price used |
|---|---|---|---|
| Split or bonus | all divided by one factor | multiplied by that factor | quoted × factor |
| Dividend adjustment | all lower by one rupee amount | same | as quoted |
| Split or bonus, and a dividend | divided by the factor, with one rupee amount left over | multiplied by that factor | quoted × factor |
| Lot revision | same | changed | as quoted |
| Anything else | | | none: the scorer stops |

1. **Where the terms come from.** Entry strike and lot are in the capture store. Exit-day strike and lot come from the instrument
   master's snapshot dated the exit day. The store cannot give them: its exit rows repeat the entry's strike and lot. An older
   snapshot will not do, even if the exit pass used one. Taken before the adjustment, it would show no change, and the split would
   count as profit again.
2. **Every strike captured for the name at entry is compared**, not only the one sold. One strike alone cannot show whether it
   was divided or reduced.
3. **Rounding.** The exchange rounds strikes to the nearest tick and lots to the nearest whole share. After undoing the factor,
   the name's strikes must line up to within 1 % of the range they cover, plus one tick.
4. **The scorer stops, and writes nothing,** if the master has no snapshot dated the exit day, if a contract that was sold is not
   in it, or if strikes and lot changed in any other way. Examples are a lot revision in the same hold as a split or a dividend,
   and a changed strike on a name with only one strike captured. The case then needs a reading of its own in this log.
5. **Fees do not change.** 25 shares at 20 times the price is the same turnover as 500 shares at the price, and it is one order.
6. **What is stored.** The name's row stays per share as sold at entry: `ce_ask` and `pe_ask` are the quoted prices × the factor,
   and the new column `share_factor` holds the factor. The scorer also prints a line for every name in the book that was adjusted.

**The §6 fallback** (1.10 × the higher of the last price and the T-1 bhavcopy mark) follows the same basis:

- The bhavcopy mark is looked up under the contract's exit-day symbol and strike, then multiplied by the factor.
- On a split name, a last price counts only from a pass that saw the contract trade that day. An untraded contract can still
  show a price from before the split. If that is the only last price there is, the scorer stops.

**GAIL** is the other adjusted name in cycle 3: a Rs 5 dividend, ex-date 2026-12-22 (NSE/FAOP/78038, NCL/CMPT/78057). Every
strike falls by Rs 5; lots and positions stay. Its exit prices are used as quoted.

**Checked on store copies, 2026-12-19.** No live store was opened or written.

- **Cycles 1 and 2 score the same before and after the change:** every cell of all 431 name rows, and both cycle rows. Every
  factor is 1 and no leg used the fallback. ONGC is the only adjusted name in either book. The returns were compared, not read.
- **Every stock contract change in the master since 2026-08-03 gets the factor it should.** TECHM's 1:1 bonus gives 2. Six
  dividend adjustments and seven lot revisions give 1. None is refused.
- **New terms never show a day early.** Five adjustments have a master snapshot on the session before the ex-date (INFY,
  COALINDIA, PETRONET, ONGC, TECHM). Each time it still has the old terms, and the ex-date's snapshot has the new ones. So an
  ex-date on the expiry day, after the exit, leaves the exit price alone.
- **Cycle 3 in rehearsal,** with entry-day quotes standing in for the exit and the published terms for BOSCHLTD and GAIL. The old
  scorer books BOSCHLTD at +95 % of premium. The new one books −1.9 % before fees, which is the bid-ask spread. No other row
  differs.
- **The old fallback lookup was wrong before any split.** By entry strike it would have found a different, newly listed contract
  for 36 of the 38 ONGC contracts held in cycle 2, and nothing for ICICIPRULI's 36 in cycle 1, which became ICICILIFE on
  2026-10-23.

**For cycle 3:**

- **On 2026-12-28, see that the master has that day's snapshot.** The capture names the one it used in its first line, in
  `data/ops/logs/straddle_capture_2026-12-28.log`: `exit 2026-12-28 expiry 2026-12-29 master 2026-12-28`. If it names an earlier
  date, run `python scripts/fetch_instrument_master.py` in `F:\Nifty` the same day, once the stack has stopped at 15:50. The
  snapshot cannot be made later, and without it the scorer stops.
- **Score it without `--ca-file`.** A list fetched after 09:15 on 2026-12-15 is too late for D5 (see M3), and the scorer cannot tell
  when a file was fetched.
- **Check the lines the scorer prints for adjusted names.** BOSCHLTD should show strike 57500 -> 2875, lot 25 -> 500 and x20; GAIL
  strike 200 -> 195, the same lot and "as quoted".

## M3 / E4 — a corporate-action list that may have been lost

**The defect.** NSE puts a newline before each row of the list and none at the end. `download_corporate_actions.fetch` took any
reply with fewer than two newlines for a list without rows, before looking at what it was. So a list with one row, or a short
reply that was not the list, passed as an empty one. The capture then stored it as ok, with no body and its own note, "no rows -
none announced".

**Now:**

| NSE's reply | Stored | Telegram |
|---|---|---|
| A whole list, with no rows, one or many | ok, the reply as sent | nothing |
| Anything else: nothing, a web page, a cut-off list, an HTTP error | not ok, the error, and the reply if there was one | at once, and in the closing summary |

- D5's "stored ok/empty" is read as: ok, with a list that has no rows. Its header is kept, because §5 asks for raw bytes.
- The scorer reads only rows stored as ok, so a kept bad reply never acts as a list.
- The alert gives D5's command and its deadline, 09:15 on T-9. The file it writes goes to the scorer with `--ca-file`,
  which stops on a file that is not a whole list.
- A lost ban file is in the same alert, with D6's dated archive. That has no deadline.
- The exit status is unchanged: §5 lists what makes it non-zero, and a lost list is not on that list.

**Cycle 3's list cannot be verified.** On 2026-12-14 the capture stored 0 bytes, ok, "no rows - none announced". An empty list, a
list with one row and a bad reply would all have left exactly that. The row stays as it was stored.

- **D5's fallback was missed.** It had to run before 09:15 on 2026-12-15, and nothing said the list was in doubt. A list fetched
  later does not count, so cycle 3 carries no corporate-action exclusion. This entry is the disclosure D5 asks for, and the
  scorer writes `ca_source` "unverifiable (0 bytes: …)" in the cycle row.
- **What turns on it is BOSCHLTD.** Bosch filed the 2026-12-23 record date with NSE on 2026-11-27, 17 days before the entry. Had
  the split been on the list, D5 would have excluded the name.
- **It was probably not there, but that cannot be shown.** NSE's list fills in late. At entry it held 4 of the 32 actions it shows
  today for cycle 1's hold, and 29 of 110 for cycle 2's. One of the splits it lacked was JSWDULUX, filed 20 days before the entry
  and only 10 days from its ex-date.
- GAIL's dividend was filed on 2026-12-16, after the entry.

## M4 — the passes follow the derivatives close

**Logged on 2026-12-19, before any exit price of cycle 3 exists.**

D2 takes the quotes 20, 10, 5 and 2 minutes before the derivatives close. The clock times beside it in the frozen text are those
of the timetable at the freeze. NSE revised that timetable from 2026-12-07, so the same rule now gives later times:

| | Until 2026-12-04 | From 2026-12-07 | Cash market at that moment |
|---|---|---|---|
| Closing auction | 15:15–15:35 | 15:30–15:40 | |
| Derivatives close | 15:40 | 15:45 | |
| c-20 | 15:20 | 15:25 | was in the auction, now still trading |
| c-10 | 15:30 | 15:35 | in the auction, as before |
| **c-5 (primary)** | 15:35 | **15:40** | auction just over, as before |
| c-2 | 15:38 | 15:43 | closed, as before |

- **D2's reason for the primary pass still holds:** the cash auction has ended and five minutes of F&O trading remain. So does
  D4's: there is no T-10 bhavcopy at 15:40 either.
- **No cycle mixes the two timetables.** Cycle 2 ended on 2026-11-20. Cycle 3 entered on 2026-12-14 and exits on 2026-12-28, both
  on the new one.
- **The first capture on the new timetable ran on time** (2026-12-14). At the primary pass 96.5 % of the option rows had a quote on
  both sides, against 99.9 % at cycle 2's entry. All 218 names still had a two-sided pair within 5 % of the future.
- **If NSE moves the close again,** `session_schedule` must have it before the next capture day. The tool has no other source.
