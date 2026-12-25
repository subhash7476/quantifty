# Nightly download check: design

**Date:** 2026-12-25. **Asked for by:** the operator, as fix 2 of
`docs/reports/ops_data/ORCHESTRATOR_STOP_2026-12-23_AND_DOWNLOAD_AUDIT.md`.

## Why

A download step prints `OK` when its script ends without an error, also when the source had
nothing for the day. On 2026-09-28 the futures and stock-options files were not out yet and on
2026-11-12 the SPAN file was not; both nights ended with exit 0 and no message. On 2026-12-21
Upstox dropped the calls of 16 names, the job moved on, and the TS Basis Daily build then refused
to run because 9 F&O names had no price. Five morning catch-ups failed without anyone being told.

The operator wants one message every night, good or bad, so that silence means trouble.

## What it does

1. **One day per run.** The run settles at its start which session it is about: today's from 21:00
   (`eod_decision.GRACE_HOUR`), otherwise the session before. That covers the 22:00 run, the 09:10
   catch-up and a 22:00 run that Windows starts late, on the morning of the next trading day.
2. **The check reads the stores**; that a step ended without an error proves nothing. (A step that
   did fail is reported as well.) For that day it looks for: equity prices, delivery percentages,
   stock futures, index futures, stock options, daily index prices (Nifty 50, Nifty Bank, India VIX),
   VIX history, 1-minute bars of every name the job asks for, the SPAN file and the TS Basis Daily
   signals.
   - A store counts as short below **half** of the rows of the last day it holds before. Since 2023 no
     store has ever dropped below 0.71 of that (stock options after an expiry; the others 0.92 or more).
   - A name counts as in when it traded in the last 15 minutes of continuous trading. A split
     changes the share code, so both the code of that day and today's are accepted.
   - A store that cannot be read is reported as a problem. It never stops the builds.
3. **Second try, before the builds.** If something is missing or a download step failed, the 22:00
   run waits 10 minutes and downloads once more. Only then are the signals built.
   Before that, the fetcher itself makes a dropped Upstox call up to three times, two seconds
   apart: the drops of 21 and 22 December lasted one to five seconds each.
   The marking of carry-forward bars reaches one week further back than the fetch. It can fail for a
   passing reason (on 17 November another program had a 1-minute file open), and the next pass starts
   a day later: without the extra week its success could hide a day that stayed unmarked. A file in
   use now fails this step only. Before, it could end the whole run, builds included.
4. **One message** at the end of the 22:00 run, `DOWNLOAD OK` or `DOWNLOAD PROBLEM`, with what is
   missing and which step failed. The run's exit code is 0, 3 (problem, message delivered) or 1
   (problem, message not delivered, or a crash). `run_if_session.py` sends its general alert for
   any code but 0 and 3, so there is never a second message.
5. **Weekday holidays** get one line ("not a trading day"). Weekends stay silent, unless there is a
   special session: that is a normal night.
6. **The morning catch-up** speaks only when the day before had a gap (filled, or still there), when
   one of its steps failed, or when it stopped with an error. It makes no second try. It cannot build
   signals (`--download-only`), and says so when they are missing.
7. **The Telegram token stays out of the logs.** A failed send used to log the full address.

A normal night ends around 22:06 (22:13 at the latest so far). Worked out from 50 past nights, one
with a second try ends around 22:20 and by 22:28 at the latest.
**No message by 22:45 on a weekday means something is wrong.**

## Approaches considered

| Way | For | Against |
|---|---|---|
| **Check inside the job, between downloads and builds, and once more at the end** (chosen) | A repaired gap still reaches that night's signals. One place knows the steps, the day and the result. | `_main` grows a little. |
| A separate task at 22:30 that only looks | No change to the job. | Finds the gap after the signals were built or refused. Needs one more scheduled task on the PC. |
| Make every download script exit non-zero when the day is absent | Each step's `OK` becomes true. | Six scripts, each with its own rules for holidays and late files, and backfills over old dates would fail. |
| Rerun only the steps that miss data | A few minutes shorter. | The steps lean on each other (SPAN reads the equity calendar, the VIX history reads the index files, the CAS marks need futures and must follow every 1-minute fetch). A full second pass takes about 4 minutes and is always in the right order. |

## Calls made by the builder

- **Closing price.** When the last 1-minute price of an F&O stock or index is not the official
  close, the message carries a note. It is no failure and is not tried again: it happened on 5 of
  63 nights and no later download ever filled it.
- **Missing names.** The message shows ten and counts the rest. Indices come first: on 21 December
  Nifty 50 was the tenth of twelve names in alphabetical order.
- **Nifty 200 list.** The list file still holds BOSCHLTD's code from before its split. The job now
  asks for the code in the instrument master and uses the file's own code only for a name the
  master does not know.
- **`--notify` marks an unattended run.** Only with it does the job send messages, and only then
  does the 22:00 run wait for its second try. A run by hand prints the same report on the
  screen, sends nothing and doesn't wait.

## Not covered

- A night without internet, such as 30 November. No message can get out, so silence is the signal. The
  next morning catch-up with a connection says what it filled.
- Weekly and monthly signals (Carry, TS Basis). They are not dated daily; a failed build is named.
  `refresh_all_strategies.py` used to ignore the result of three of its steps (Carry neutralising and
  facts, TS Basis facts) and now fails with them.
- Index options (`options_bhavcopy.duckdb`). They stopped on 2026-09-11 and are not part of the job.
- A 22:00 run that Windows starts late on a weekend or holiday. `run_if_session.py` skips it as
  before; the next 09:10 start fetches the missed day and says so.
- The error text of a failed step. It still goes only to the console (a separate fix in the audit).
