# Orchestrator stop of 23 December 2026, and audit of the downloads and their Telegram messages

**Investigated:** 2026-12-25 (market holiday). **Status:** findings only. No code, live store or setting was changed.

## Short answers

1. **The orchestrator did not crash on 23 December. Its window was closed, very likely by someone at the PC.**
   At 11:51 all its programs ended one after another, and the PC went off two minutes later.
   The stack was started again at 12:28.
2. **It cost that day's paper trade, but only because of a bug in the 13:00 decision.** After the restart one
   Bank Nifty minute (12:27) was missing. The code drops the 13:00 bar when that happens, so no decision was made.
3. **The downloads are working today.** All 63 sessions from 24 September to 24 December are complete in every
   store that the nightly job fills. The exceptions are missing closing prints, listed in section 3.
4. **The download messages cannot be relied on.** A step can print `OK` with no data. A good night, and a night
   on which the job never ran, send nothing.
5. **Both scheduled jobs stop on 2027-01-01** unless the 2027 holidays are added. Four sessions are left before that
   (28 to 31 December).

**Correction.** On 25 December I first said that the 23 December run "ended with a Windows memory access error".
The error is real, but it is a side effect of closing the window, not the cause.

---

## 1. The stop on 23 December

### Timeline (IST)

| Time | What the records show |
|---|---|
| 09:10:01 | Orchestrator starts. Phone approval arrives 09:31:27, the stack is up at 09:31:40. |
| 11:50:50 | The PC is unlocked. |
| 11:51:02 to 11:51:25 | The programs end one by one, newest first: wall poller, EOD worker, then session, chain poller and ingestor, then TS combo, Flask and the orchestrator. The orchestrator is last, so it restarts the first six (`restart #1`) before it ends too. |
| 11:51:28.565 | The restarted chain poller and wall poller both log `shutdown signal received (2)`, 1 ms apart. That is Ctrl+C. The same line appears on 25 and 27 November, when the stack was stopped by hand. |
| 11:53:24 | Last event before the PC goes off. It looks like a sign-out. |
| about 12:25 | The PC starts again. Its hardware clock reads 1 January 2016, so mains power had been off. |
| 12:28:17 to 12:28:24 | The whole stack is running again. There is no scheduled start for this in `scheduled_runs.log`, so it was started by hand. |
| 15:50 | Normal stop. |

### Why the cause is a closed window

I started harmless stand-in programs in the same arrangement as the orchestrator and sent their window a close message.

| | Test | 23 December |
|---|---|---|
| Order in which programs ended | Reverse of the start order | Reverse of the start order. The session, chain poller and ingestor were found stopped in the same 5-second check, so the order among those three is not recorded |
| Exit code | `0xC0000005` for all but the session stand-in | `0xC0000005` crash reports for seven programs |
| Session (the only one that handles Ctrl+Break) | Ends with `0xC000013A`, which leaves no crash report | No crash report |
| Restarted programs | Stay alive and keep the window open | Both restarted pollers ran until Ctrl+C at 11:51:28 |

- In the test the programs ended within 0.1 s. On 23 December they were about 3 s apart. That gap is Windows
  writing a crash report for each one: every crash was logged 0.2 to 0.3 s after the previous report was finished.
- A sign-out or shutdown does not fit. The restarted programs came up normally from 11:51:07 to 11:51:17 and worked
  until Ctrl+C, two minutes before the sign-out marker.
- Ruled out: blue screen (none recorded), low memory (no warning that day), and a power cut on its own (the
  programs ended two minutes before the PC went off).

**Not proven:** who did it, and that the PC was shut down on purpose. The shutdown request itself is not in the
Windows log. The Ctrl+C part did not show up in my test, so it rests on the real logs above.

### What it cost

- **37 minutes of live collection** (11:51 to 12:28). The 1-minute prices were refilled by that night's download.
  The option-chain snapshots for those minutes cannot be recovered.
- **The paper trade.** The decision code failed 31 times from 13:01 to 13:31 with `no 13pm checkpoint produced`.
- **The morning part of the session record.** The saved package covers 12:28 onwards only (202 bars, not about 395).
  The evidence report (`assemble_report.py`) counts neither this session, which has no trade, nor 10 December, which
  has no package at all (run check of 18 December, section 6). Without them 41 sessions and 41 round trips count in
  the E008 paper window up to 24 December; it needs 20 and 30.
- **No Telegram message was sent.** The wrapper sends one only after the orchestrator returns, and it was ended too.

### The bug behind the lost trade

`scripts/daytype/publish_facts.py:113-117` lines Nifty and Bank Nifty up **by row number** and cuts both to the shorter one:

```python
n = min(len(nf), len(bn), TARGET_BAR + 1)
nf = nf.head(n)
bn = bn.head(n)
```

Nifty had 226 bars up to 13:00 and Bank Nifty 225. The cut removed Nifty's 13:00 bar, and that bar is what triggers
the decision.

| Input (copies of the 23 December bars) | Result |
|---|---|
| As the live code ran it | No decision |
| Both cut to the minutes they share | BullTrend, 0.55 |
| The downloaded file, which has 12:27 | BullTrend, 0.55 |

With India VIX at 13.08 (limit 20) the strategy **would have signalled** a bull put spread. Whether the order would
have passed the later credit and margin checks is not known.

- Bank Nifty had fewer bars than Nifty on 2 of 75 saved sessions, and the decision failed on both. The two differ: on
  23 December one minute was missing, on 31 August about half the morning (117 bars against 226). So a fix needs a
  limit on how many minutes may be missing.
- 12:27 was probably missing because the refill runs once, at 12:28:18, and Upstox had not yet published that minute
  for Bank Nifty. The refill left no log lines, so this is an inference.
- Since 2 November the paper trade was missed on 4 of 37 regular sessions: 16 November (token never approved), 25 and
  27 November (stack stopped by hand before 13:00), and 23 December.

### The PC itself

Windows recorded ten unclean restarts in 110 days. On seven of them the hardware clock had reset, which means the
PC had no mains power and its clock battery is dead. Three fell in the middle of a session: 26 November 14:46, 1 December about 13:12, and 23 December.
On 10 September, 1 October, 21 December and 23 December the log looks like a normal shutdown followed by the mains being
switched off, not like a power cut. Only someone who was there can say which it was. I saw no battery backup.

---

## 2. The Telegram messages about downloads

I can send Telegram messages but not read them, so this list is rebuilt from the code and the run records.

### What you should have received from the scheduled download

61 runs since 25 September: 55 ended normally and sent nothing, 6 ended with errors. Each of the six should have sent
`SCHEDULED download <date> finished with exit 1 — see ...`:

| Sent | What went wrong | Was data missing? | Now |
|---|---|---|---|
| 29 Sep 22:10 | The Carry and TS Basis builds ran out of memory | No | Fixed (PR #34) |
| 23 Oct 22:05 | ICICIPRULI was renamed ICICILIFE, so it had no 1-minute bars and TS Basis Daily refused to build | One name | Fixed (PR #53) |
| 30 Nov 22:07 | **No internet. Nothing was downloaded.** | Everything for 30 Nov | Filled on 1 Dec, 12:01 to 12:05 |
| 21 Dec 22:06 | Upstox dropped connections. 16 of 238 names failed; nine F&O stocks had no bars for the day, so TS Basis Daily refused to build | 12 names for 21 Dec | Filled on 22 Dec |
| 23 Dec 22:05 | BOSCHLTD got a new code after its split, so it had no bars under the old one | No | Fixed (PR #72) |
| 24 Dec 22:05 | The new return check found TECHM's uncorrected bonus | No | Repaired 25 Dec |

- So two of the six were real download failures (30 November and 21 December). The others were later build or check steps.
- **The 30 November message almost certainly never arrived.** Name lookups were still failing at 22:07:13, and the message went
  out at 22:07:28. The network reconnected on 1 December at 11:44.
- Whether any message was delivered is not recorded anywhere. Please compare this list with your phone.
- I confirmed the 21 December cause by removing the failed names from a copy of that day's file. The
  build's own rule then reports 360ONE, ATHERENERG, BHARATFORG, BPCL, CHOLAFIN, HINDPETRO, INDHOTEL, M&M and TIINDIA.

### Messages that stopped

`DATA DOWNLOADED`, `TS BASIS DAILY — |z| = 3 SIGNALS`, `BOOK SUPPRESSED` and `CHAIN FAILED` come only from the EOD worker.
Its automation has been **switched off since 11 September**. It ran five times in all, each by hand (31 July, 3 and
6 August, 11 and 16 September). Switching it on would not bring the messages back: it works from 20:00 to 23:30,
and the orchestrator now stops it at 15:50.

---

## 3. Is the data there?

Checked on copies, for all 63 sessions from 24 September to 24 December (including the 8 November special session).

| Store | Result |
|---|---|
| Equity prices and delivery % | 63 of 63 sessions, normal row counts, no duplicates |
| Stock and index futures | 63 of 63 |
| Stock options | 63 of 63 |
| 1-minute bars, NSE | 63 of 63. Every F&O stock (210 to 218 names) has a usable price on every session |
| 1-minute bars, Nifty, Bank Nifty, India VIX, Sensex | 63 of 63 |
| Daily index file, VIX history, SPAN | 63 of 63 |
| Carry weekly, TS Basis Daily | Up to 24 December, no formation missing |
| Carry monthly, TS Basis weekly | 30 November and 11 December. Both are normal lags |

The last 1-minute bar equals NSE's official close for every F&O stock on 57 sessions. On five more, one name differs,
as expected: TECHM's 1-minute prices are adjusted for its bonus.

### Exceptions

| Sessions | What is missing |
|---|---|
| 8 December | The closing-auction print for almost all stocks (208 of 218). The last bar is a median 28 bp from the official close. Already in `CLAUDE.md`. |
| 14 December | The closing print for Nifty (18 bp off) and Bank Nifty (24 bp). Already in `CLAUDE.md`. |
| **23 November, 30 November, 3 December** | **The same for the two indices, not recorded before.** Nifty / Bank Nifty differ by 7 / 4 bp, 68 / 107 bp and 14 / 18 bp. |
| After 11 September | Index options (`options_bhavcopy.duckdb`). They are not part of the nightly job. Only research scripts use them. |

The daily index file has the right close on these days, because the shares moved by the same amount in the closing auction.
On 30 November, the largest gap, the 14 bank shares rose 1.06 % on average against 1.05 % for Bank Nifty (ICICI Bank 2.9 %,
SBI 1.7 %). Only code that takes the last 1-minute bar as the close is affected.

### Nights that missed data

| Night | Missing until | Reported as |
|---|---|---|
| 28 Sep | Futures and stock options, next morning | Success (the job ran at 20:00, probably before NSE published; it now runs at 22:00) |
| 23 Oct | 1-minute bars of one share (ICICILIFE), filled by hand on 26 Oct | Exit 1, because a build refused to run |
| 8 Nov | Futures, stock options and daily index, 18 Nov 12:38 (not a scheduled time, so by hand) | Skipped, "not a trading session" (calendar fixed on 18 Nov) |
| 12 Nov | SPAN, next morning | Success |
| 30 Nov | Everything, 1 Dec around noon | Exit 1, but only because SPAN failed |
| 21 Dec | 1-minute bars of 11 shares and Nifty 50, 22 Dec | Exit 1, because a build refused to run. The 1-minute step itself said `OK` |

Five morning catch-up downloads also ended with errors and told nobody: 18 and 29 September, 1 October, 9 and
17 November. Each was put right later.

Since 23 December every 1-minute run also logs one failed name. It is BOSCHLTD's old code, which is still in the Nifty 200 list
of 12 September (`data/market_data/universe_raw/nifty200_current.csv`). It is harmless, because the new code is fetched too.

---

## 4. Why failures stay hidden

1. **`OK` means "the script did not crash".** On 30 November equity, futures, index, VIX, stock options and 1-minute
   bars all printed `OK` with no data for that day. The 1-minute fetcher logged 476 failed calls, 0 of 238 names, and exited 0
   (`scripts/fetch_upstox_historical.py`). It does not try a failed name again. If SPAN had not failed too, that night would have looked like a success.
2. **Silence has three meanings:** all is well, the job never ran, or the message could not be sent.
3. **The nightly log does not hold the reason for a failure.** The steps run as separate programs, and their output
   does not reach `data/ops/logs/download_<date>.log`.
4. **The morning catch-up's result is never read.**
5. **One program ending sends nothing, and neither does the orchestrator being closed or killed.** A message goes out only when
   one program is restarted five times in a row, or when the orchestrator ends by itself with an error.
6. **After a restart of the PC nothing starts the stack again** until 09:10 the next day.

**Security.** When a Telegram message cannot be sent, the log line includes the full request address, and with it the bot token
(`core/scheduler/eod_telegram.py:41`; `core/alerts/telegram_notifier.py:40` has the same flaw). The token is in 17 lines of `data/ops/logs/orchestrator_2026-12-01.log`. It is
not in any other log checked, nor in the tracked files on `main`, and git ignores that folder.

---

## 5. Suggested fixes

Built after this report: fix 2, which the operator chose, and with it the code part of fix 4, because the nightly message uses the
same sender. The Nifty 200 list no longer needs to be updated, because the job now looks up each name's current code. Design:
`docs/superpowers/specs/2026-12-25-nightly-download-check-design.md`. The other fixes are open.

| # | Fix | Why |
|---|---|---|
| 1 | Line Nifty and Bank Nifty up by time in the 13:00 decision, with a limit on missing minutes, and ask Upstox again for the last minutes after a restart | One missing minute cancels the day's trade. Read the note below first |
| 2 | At the end of the nightly job, check that every store holds today's data. Retry failed names. Send one message every night, good or bad | Makes `OK` true and makes silence mean trouble. Update the Nifty 200 list first, or it will report BOSCHLTD's old code every night |
| 3 | A small check every few minutes in market hours that restarts the stack if it is not running and sends a message | Covers a closed window, a PC restart and a killed program |
| 4 | Remove the token from the log line. **You:** replace the bot token through BotFather and update `.env` | The token is in clear text in one log |
| 5 | Copy each step's own output into the nightly log | The reason for a failure can then be read the next day |
| 6 | Add the 2027 holidays before 1 January. This includes the strategy's own copy, which is inside the E008 hash | Both jobs stop otherwise |
| 7 | **You:** a new clock battery for the PC, and a small UPS if the power cuts were real | The PC was without mains power seven times in 110 days |

**About fix 1.** It changes what the strategy sees in the middle of the E008 paper window. The pinned hash does not cover
`scripts/daytype/`, so nothing would flag the change, and it should get a ledger entry. The same function builds the historical
facts (`publish_facts.py:207`), which must not change on days without gaps. The earlier decision to postpone DayType repairs until
the N200 regime model is validated names three other defects, not this one.

Until fix 3 is in place: minimise the orchestrator window, and never close it during market hours.

---

## 6. Limits of this audit

- Not examined: why the orchestrator runs of 28 September, 7 October and 8 October have no end record.
- Message delivery could not be checked (see section 2).
- Prices were checked for completeness, against the official close and for repeated days, not value by value.
- Tonight's download is skipped because of the holiday. The next runs are on Monday 28 December: 09:10 orchestrator, 15:15 straddle
  exit capture (its log must say `master 2026-12-28`), 22:00 download. The 22:00 run is the first scheduled one that can show that
  the 24 December error is gone.
- The straddle job is expected to fail on 29, 30 and 31 December because the 2027 holidays are missing. That is not a new fault.
