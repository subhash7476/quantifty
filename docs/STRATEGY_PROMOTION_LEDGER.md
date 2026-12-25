# Strategy Promotion Ledger

**Governing document:** `docs/reports/MM12_5_STRATEGY_PROMOTION_PIPELINE_ARCHITECTURE.md` §9.1
**Purpose:** append-only, repository-committed record of every promotion, demotion, suspension, and retirement transition. Promotions without a ledger entry do not exist (§1.6). Entries are never edited or deleted — supersede with a correcting entry.

**Rules:**
1. Append-only — new entries are added to the bottom, never inserted or edited.
2. Every transition (up, down, or sideways) requires an entry.
3. The ledger is the index; evidence lives in the dossier (`docs/strategies/<strategy_id>/`).
4. An entry is complete only when all fields are populated.
5. A correcting entry (e.g., correcting a date in a prior entry) supersedes the erroneous entry — it does not edit it.

## Entry format

```
date · strategy_id · (code_ref, config_hash) · contract version · from-state → to-state
· evidence links (committed paths) · platform commit · grantor role(s) · note
```

| Field | Description |
|---|---|
| `date` | ISO date of the transition (YYYY-MM-DD) |
| `strategy_id` | The strategy identifier carried on every emitted signal |
| `code_ref` | Commit hash of the strategy package used for certification |
| `config_hash` | SHA-256 hex digest of the `build_signal_source(config)` dict |
| `contract version` | `STRATEGY_CONTRACT_VERSION` at the time of the transition |
| `from-state → to-state` | The two promotion states (DEVELOPMENT, CONFORMANT, PAPER VALIDATED, LIVE CANDIDATE, LIVE APPROVED, SUSPENDED, RETIRED) |
| `evidence links` | Comma-separated relative paths to evidence documents (dossier files, reports) |
| `platform commit` | Commit hash of the platform at the time of the transition |
| `grantor role(s)` | Technical Lead, Account Owner, or both (for dual sign-off). Automatic/demotion entries record "automatic" or "operator" |
| `note` | Free-text: rationale, findings, links to investigation reports, or pointer to superseding entry |

---

## Exhibits

### Exhibit 1 — Reference Strategy (born-retired, permanently PAPER-confined)

Per ADR-020, the reference strategy `reference_heartbeat_v1` is a permanently PAPER-confined,
non-alpha canary. It is born-retired from the promotion ladder — it holds CONFORMANT status
(verified through the MM12.2 conformance suite and MM12.4 guard-wrap proof) but is never
promotable to LIVE CANDIDATE or LIVE APPROVED. This exhibit records its fixed status as a
standing reference for the ledger format and auditability.

**Reference strategy identity triple:**
- `strategy_id`: `reference_heartbeat_v1`
- `code_ref`: `e5e44d4` (reference_strategies/heartbeat/ initial commit)
- `config_hash`: `sha256:47de...` (default config: `{"entry_period_bars": 60, "holding_period_bars": 15, "sl_distance_pct": 0.01, "risk_r": 500.0}`)
- `STRATEGY_CONTRACT_VERSION`: `1.0`

---

## Entries

### E001 — Reference strategy registration (born-retired)

```
2026-07-02 · reference_heartbeat_v1 · (e5e44d4, sha256:47de...) · 1.0 · null → DEVELOPMENT
· — · — · automatic · Reference strategy identity reserved at ledger creation. Per ADR-020: permanently PAPER-confined, never promotable beyond CONFORMANT.
```

### E002 — Reference strategy CONFORMANT certification

```
2026-07-02 · reference_heartbeat_v1 · (e5e44d4, sha256:47de...) · 1.0 · DEVELOPMENT → CONFORMANT
· docs/strategies/reference_heartbeat_v1/datasheet.md (v1), docs/reports/MM12_4_IMPLEMENTATION_REPORT.md, tests/runtime/test_heartbeat_strategy.py (4 conformance tests), tests/runtime/test_signal_source_conformance.py (full suite) · 2b3c050 · Technical Lead · HeartbeatSignalSource passes MM12.2 Layers 1+2 conformance unmodified. GuardedSignalSource wrap also passes conformance. Zero guard rejections. Permanent PAPER confinement per ADR-020; this is the terminal promotion state for this strategy_id.
```

### E003 — Fault fixtures registration (born-retired, non-promotable)

```
2026-07-02 · fault_drill · (e5e44d4, sha256:e3b0c...) · 1.0 · null → DEVELOPMENT
· — · — · automatic · Fault fixture strategy identity reserved at ledger creation. AlwaysRaisesSource and BadMetadataSource are throwaway guard-proof fixtures per ADR-020 §3. Never promotable; no CONFORMANT certification sought or granted.
```

### E004 — nifty_shield_v1 Stage 0 identity reservation (first external strategy)

```
2026-08-07 · nifty_shield_v1 · (unpinned@Stage1, unpinned@Stage1) · 1.0 · null → DEVELOPMENT
· docs/reports/NIFTY_SHIELD_ADOPTION_ASSESSMENT.md · 48e455a · operator · First external strategy on the ladder. Identity reserved for the NiftyShield port — a regime-adaptive weekly Nifty options premium seller — from the retired D:\BOT\root platform. Routed through the MM12.5 promotion pipeline (safety), NOT the research/RFA track (assessment §2); RFA recorded Not Applicable with reasons (§2.1). code_ref and config_hash are unpinned at Stage 0 and pinned at the Stage 1 submission (§4.0). The bundled strategy fails Stage 1 CONFORMANT as-copied (illegal core.* imports, forbidden execution/broker handles, side-effects in on_bar — assessment §4) and will be re-expressed as a dumb SignalSource; the copy-in path is void. Stage 0 grants nothing (§4.0). Binding on downstream work: the OSC-preserved unread index-options window (2016→2022) must not be backtested (assessment §3); the DayType model identity hole (§5.1) and sweep_filter (§5.4) are excluded from this identity. Per §5.2, this strategy_id is never reused if abandoned.
```

### E005 — nifty_shield_v1 Stage 1 CONFORMANT grant (first external strategy certified)

```
2026-08-08 · nifty_shield_v1 · (ebfb7ec, c5b722ff204d4e434f5cbffb1674136738a79693a3ced17bf07e46676d5336c6) · 1.0 · DEVELOPMENT → CONFORMANT
· docs/strategies/nifty_shield_v1/datasheet.md (v1, frozen), docs/reports/NIFTY_SHIELD_STAGE1_CONFORMANCE_REPORT.md, docs/reports/NIFTY_SHIELD_DECOMPOSITION_SPEC.md, docs/reports/DAYTYPE_FACTS_IMPLEMENTATION_REPORT.md, tests/strategies/test_nifty_shield_v1_conformance.py (7 conformance tests), tests/execution/test_nifty_shield_execution.py (15 execution tests) · 5594470 · Technical Lead · This is a SAFETY/CONTRACT grant, not an alpha grant — the conformance corpus is Nifty-50 index 1m bars + regime/VIX facts; no option marks, no P&L, no backtest is graded. The certified artifact is the re-expressed dumb SignalSource per NIFTY_SHIELD_DECOMPOSITION_SPEC.md (D1–D5); the bundled copy-in path is void (E004). Evidence: MM12.2 Layer 1+2 conformance PASS raw AND guard-wrapped; replay-twice byte-identical 16-signal stream; on_bar p99 0.0022 ms; §7a max-DD Rs 30,000 single / Rs 150,000 5-day streak (backtest DD excluded); margin ceiling 25%, NseMarginEngine wired (D4). config_hash reproduces exactly from strategies/nifty_shield_v1/config.py; frozen disposition — iv_default retained-inert, cost_per_lot_rs dropped, undefined_risk_stress_pts (200) retained. Prohibitions honoured: OSC index-options window 2016-02-11→2022-12-31 UNTOUCHED, no P&L presented as validation, sweep_filter excluded from the identity. STANDING PROVENANCE CAVEAT (operator-directed, carried forward): the DayType regime models are NOT trained on F:\Nifty data — they are the retired D:\BOT\root v2.0-train_thru2025 models, reused as-is; a retrain-on-F:\Nifty pass is deferred; the caveat rides each fact row via the trained_on column. LOW-2 (sizing min_lots=1 floor) is accepted as a conscious Stage-2 capital-plan note, NOT a code change. Stage 2 (PAPER VALIDATED, E006) is blocked on one prerequisite: the DayType live 13:00 publisher wired to a live bar feed — and, coupled to it, the RegimeFactsReader read-timing (it snapshots the whole facts table at on_start, when today's 13:00 fact does not yet exist) must move to a per-bar/at-13:00 read for live. Grant confers no LIVE authority.
```

### E006 — nifty_shield_v1 Stage-2-prerequisite re-certification (same identity, new code_ref)

```
2026-08-08 · nifty_shield_v1 · (89fcdd6, c5b722ff204d4e434f5cbffb1674136738a79693a3ced17bf07e46676d5336c6) · 1.0 · CONFORMANT → CONFORMANT
· docs/reports/NIFTY_SHIELD_STAGE2_PREREQ_HAND_BACK.md, docs/reports/NIFTY_SHIELD_STAGE2_PREREQ_IMPLEMENTATION_PROMPT.md, docs/strategies/nifty_shield_v1/datasheet.md (§1 code_ref bumped), tests/runtime/test_driver_publish_hook.py, tests/runtime/test_publish_hook_live_dry_run.py, tests/daytype/test_daytype_facts.py, tests/strategies/test_nifty_shield_v1_lazy_facts.py · 89fcdd6 · operator · Re-certification of the SAME identity at a new code_ref — same strategy_id + same config_hash (c5b722ff…536c, UNCHANGED, reproduces from config.py) + new code_ref (89fcdd6). Per MM12.5 §5.2 a re-cert is never a new strategy_id. This takes the E006 slot for the re-cert (superseding the E005 note's projection of E006 as the PAPER VALIDATED grant); PAPER VALIDATED now lands at E007. WHY: the Stage-2 blocker named in E005 — the DayType live 13:00 publisher wired to a live bar feed, coupled to moving RegimeFactsReader off its on_start whole-table snapshot to a per-bar/at-13:00 read — is now built (DS2-1 lazy re-queryable reader + source gate; DS2-2 additive strategy-agnostic LoopDriver publish seam, publish_hook + publish_checkpoint_time, fires once per session at/after the 13:00 tick before on_bar; DS2-3 intraday vix_at_checkpoint column, live rows carry the 13:00 India-VIX 1m close with vix_close NULL; DS2-4 NULL-VIX/thin-feed session skip). DS2-1 ACCEPTANCE GATE HOLDS: over the unchanged frozen corpus, replay-twice byte-identical 16-signal stream, guard-wrapped Layer 1+2 conformance PASS raw AND guarded, on_bar p99 within the 0.05 s budget, 431 strategy/daytype/runtime tests PASS (full suite 1599 PASS, one pre-existing unrelated main failure test_g1_closure_guard). Because config_hash, the 16-signal stream, and conformance all hold, the read-timing change is a PROVABLE OFFLINE NO-OP. DS2-2 driver seam reviewed CLEAN (additive-only; both new params default None → loop byte-for-byte unchanged, 418 runtime+strategy tests green untouched; correctly layered — no strategy knowledge in the driver; broad except logged not swallowed). STANDING SEMANTICS NOTE (config_hash cannot detect, DS2-3): the certified VIX gates (skip 20.0 / reduce 16.0 / iron_fly 14.0) now act on a 13:00 VIX in LIVE rows — a live-only behavior NEVER exercised in conformance, to be observed in E006-successor PAPER, explicitly NOT claimed equivalent to Stage-1 EOD-VIX gating. The E005 STANDING PROVENANCE CAVEAT rides forward unchanged: the DayType regime models are the retired D:\BOT\root v2.0-train_thru2025 models reused as-is (not retrained on F:\Nifty), the caveat carried on each fact row's trained_on column; retrain deferred. Prohibitions honoured: OSC index-options window 2016-02-11→2022-12-31 UNTOUCHED; no P&L presented as validation; frozen corpus NOT regenerated (no vix_at_checkpoint backfilled); no frozen platform component modified. Grant confers NO PAPER VALIDATED and NO LIVE authority — it only re-pins CONFORMANT to 89fcdd6 so PAPER round-trip counting (datasheet §10) accumulates against ONE code_ref. PAPER validation (E007) begins after this entry.
```

### E007 — nifty_shield_v1 retrained-model production swap (re-cert — same identity, new code_ref)

> **GRANTED by operator 2026-08-11.** Numbering per the E006 precedent: a re-cert consumes the
> next numeric slot (E007), so the PAPER VALIDATED grant shifts down to **E008**. Load-bearing
> checks verified at grant: `config_hash` reproduces exactly from `config.py` (`c5b722ff…536c`,
> MATCH) and `model_hash` reproduces (`bd0d6826…54be7`, MATCH). **`code_ref` is `fe87363`, NOT
> the retrain commit `d2410be`:** `d2410be` committed the retrained model but left three trailing
> files stale — a clean checkout was **test-red** (`test_regime_fact_version_reflects_metadata`
> asserted the old `dt-v2.0-train_thru2025`) and its `publish_facts.py:TRAINED_ON` still named the
> `D:\BOT` vintage, contradicting this entry's provenance claim. `fe87363` is the completion commit
> (`TRAINED_ON` → F:\Nifty string, version pins corrected) that makes the retrain green and
> self-consistent; the certified `day_type_facts.duckdb` was republished from it (`produced_by =
> offline@fe87363`). A CONFORMANT `code_ref` must be the commit carrying the certified GREEN
> artifact, not merely the branch head — the E006 "branch head" only served because it happened to
> be that commit. Granted on-branch; no merge-commit substitution.

```
2026-08-11 · nifty_shield_v1 · (fe87363, c5b722ff204d4e434f5cbffb1674136738a79693a3ced17bf07e46676d5336c6) · 1.0 · CONFORMANT → CONFORMANT
· docs/reports/NIFTY_SHIELD_PHASE6_RECERT_IMPLEMENTATION_PROMPT.md, docs/reports/NIFTY_SHIELD_DAYTYPE_PARITY_REPORT.md, docs/reports/NIFTY_SHIELD_13PM_RETRAIN_FIX_IMPLEMENTATION_PROMPT.md, docs/reports/NIFTY_SHIELD_E007_COMPLETION_COMMIT_PROMPT.md, docs/strategies/nifty_shield_v1/datasheet.md (§1 code_ref bumped), scripts/daytype/parity_check_13pm.py, scripts/daytype/publish_facts.py, tests/daytype/test_daytype_facts.py, tests/strategies/test_nifty_shield_v1_lazy_facts.py · fe87363 · operator · Re-certification of the SAME identity at a new code_ref — same strategy_id + same config_hash (c5b722ff…536c, UNCHANGED, reproduces from config.py — verified at grant) + new code_ref (fe87363, the completion commit; see the DEFECT note in the blockquote — the earlier-drafted d2410be was test-red and provenance-stale, so it is NOT the code_ref). Per MM12.5 §5.2 a re-cert is never a new strategy_id. This takes the E007 slot for the re-cert (superseding the E006 note's projection of E007 as the PAPER VALIDATED grant); PAPER VALIDATED now lands at E008. WHAT CHANGES: the DayType 13pm production model is swapped from the D:\BOT vintage (known 13%-flip train/serve skew) to the honest retrained v2.0-train_thru2023 artifact — 38 features (3 engine-unavailable orphans dropped so trained == served), engine↔CSV feature parity PASS (30/30 sampled 2024–2025 sessions within 1e-6), deployed 2025 holdout accuracy 69.8%, Train 66.2%/Val 70.7%/Holdout 70.6%. STANDING PROVENANCE CAVEAT (E005/E006 "models NOT trained on F:\Nifty data") is now RESOLVED: TRAINED_ON = "F:\Nifty reference 1m 2012-2023 + DuckDB store; retrained v2.0-train_thru2023" rides every fact row. day_type_facts.duckdb republished: 840 rows, model_hash bd0d6826…54be7, regime_fact_version dt-v2.0-train_thru2023. ACCEPTANCE GATE HOLDS: config_hash unchanged, conformance corpus untouched (frozen fixture), conformance + execution + DS2 driver/facts suites PASS (full suite 2055 PASS, two pre-existing unrelated failures: test_live_publisher_not_ready_without_data [live buffer present in tree] and test_g1_closure_guard). NO alpha, NO PAPER VALIDATED, NO LIVE authority conferred — this only swaps the model input and re-pins CONFORMANT. The retrain's 2026 sealed read was INCONCLUSIVE (no promotion implied); promotion to capital is gated by the sealed verdict, not this re-cert.
```

---

## Open entries (reserved for future use)

*E004 consumed 2026-08-07, E005 consumed 2026-08-08, E006 consumed 2026-08-08, E007 consumed 2026-08-11 (GRANTED — see Entries above). The following slots remain reserved for `nifty_shield_v1`'s onward promotion path (or, if it is abandoned, the next external strategy's — a retired id is never reused, §5.2):*

- E008 — (first external strategy Stage 2 PAPER VALIDATED grant)
  - **E008 window restart — declared 2026-09-26, before the new window's first session**
    (`NIFTY_SHIELD_PAPER_BOOK_AUDIT_2026-09-25.md` F4/R3). This is a note, not a grant.
    - **Why the 18 prior trips don't count.** The trips 2026-08-19 → 09-25 ran under three exit
      and sizing regimes. R2 (drawdown gate on the MTM book, cash restored on restart), R4
      (ADR-025 basket sizing) and R5 (exit-evaluation journaling) change execution again, so
      those 18 trips are history, not window.
    - **What counts.** The window counts from **`WINDOW_START = 2026-09-28`**, on the execution
      identity **`FROZEN_EXECUTION_HASH = 616011bc…44435`**. That is a SHA-256 over the 16
      execution files in `scripts/nifty_shield_paper/identity.py`, CRLF-normalised.
    - **Strategy identity is unchanged:** `config_hash c5b722ff…536c`, frozen package untouched.
    - **How it is enforced.** Each session's recorder stamps `meta.json.execution_hash`.
      `assemble_report` excludes sessions `before-window-start` or `off-identity`, and
      `tests/nifty_shield_paper/test_window_identity.py` fails on any unfrozen execution change.
    - **Changing any of those files** is a new identity: re-pin both constants before the next
      session and add a note here.
    - **Re-pinned 2026-09-26 (before any window session)** for R7, the fee-feasibility shadow
      gate. It is observe-only (journals `ENTRY_DIAGNOSTIC rule=fee_feasibility`) and changes no
      trade. New hash `e0e0236d…61a8e5`; `WINDOW_START` unchanged at 2026-09-28.
    - **Re-pinned 2026-09-26 (before any window session)** for the kill-switch EXIT bypass.
      `core/execution/handler.py` `process_signal` now lets EXIT signals through the
      kill-switch latch and the STOP-file gate; entries stay blocked (§D8). Before, a trip
      while a position was open stranded it. Trip sources: STOP file, broker auth error,
      broker-error threshold, drawdown, stale feed. For NiftyShield that included the 15:35
      hard exit, leaving a short structure open overnight. Tests:
      `tests/execution/test_kill_switch_exit_bypass.py`. New hash `d66838c9…5ed0e6` (was
      `e0e0236d…61a8e5`, the only difference being `handler.py`); `WINDOW_START` unchanged at
      2026-09-28, still the first untraded session. Strategy identity unchanged
      (`config_hash c5b722ff…536c`).
    - **Window RESET 2026-10-07 (declared before the new window's first session, 2026-10-08)**
      — a note, not a grant. Three execution changes (two in `core/execution/handler.py`, one in `core/execution/options/nifty_shield_handler.py`):
      (1) a stale-data kill-switch trip is now **releasable** — `activate_kill_switch(...,
      releasable=True)` from the watchdog, `release_kill_switch()` on the first bar after the
      feed recovers; every other trip (drawdown, day loss, broker, STOP file, daily limit)
      stays latched until restart, including one that lands while a stale trip is active.
      Trigger: 2026-10-06 11:54, an Upstox API outage (11:49–11:55) latched the switch for the
      rest of the day and the 13:01 entry was rejected by every gate. The driver journals the
      release as `KILL_SWITCH_RELEASED` (WARNING). (2) The dead MAE/MFE exit-diagnostics path
      is removed — it selected columns `trade_context` never had, so every exit logged `Exit
      diagnostics failed: no such column: intended_entry` and stored `mae_mfe=None`. (3) In LIVE,
      `_enter_structure` skips and journals (`ENTRY_SKIPPED`, CRITICAL, `reason=option marks stale`)
      when the chain-cache snapshot is older than `MARKS_MAX_AGE_S` (60 s) — the same limit that
      already holds exits — because the watchdog releases a stale-data trip on the first bar back
      while the chain poller may still be catching up. REPLAY passes no limit.
      Tests: `tests/execution/test_kill_switch_release.py`,
      `tests/execution/test_exit_has_no_dead_diagnostics.py`,
      `tests/execution/test_nifty_shield_paper_execution.py` (entry marks freshness),
      `tests/runtime/test_driver_watchdog.py`. `core/execution/watchdog.py` joins `EXECUTION_GLOBS` in the same re-pin — its `releasable=True` trip and release call decide whether a stale trip ever clears. New hash `b33f5c3f…78fa` (was `d66838c9…5ed0e6`);
      `WINDOW_START` moves 2026-09-28 → **2026-10-08**. The six sessions banked under
      `d66838c9` (09-28, 09-29, 09-30, 10-01, 10-05, 10-06) stay on disk but are excluded as
      `before-window-start`/`off-identity`. Strategy identity unchanged (`config_hash c5b722ff…536c`).
    - **VIX-history refresh restored — declared 2026-10-09 (before the session of 2026-10-12)**
      — a note, not a grant, and not a re-pin.
      - **The defect.** The Choppy structure gate (straddle / iron fly / strangle at 36.8 / 59.0)
        ranks the 13:00 India VIX against the trailing `vix_pctile_lookback_sessions = 756`
        sessions (frozen config) in `data/nifty_shield/vix_history.duckdb`. That cache had no
        refresher: its documented caller was the EOD chain, which never listed it and has been
        disabled since 2026-09-11. It froze at 2026-09-07, so every live `vix_pctile` from
        09-08 on was ranked against a window ending 09-07.
      - **The fix.** `scripts/daytype/vix_percentile.py` runs as `download_all_data.py` step 3b
        (PR #44), on the 22:00 `DownloadAll` and the morning catch-up. It restores the declared
        trailing window; it is a return to declared behaviour, not a parameter change. The first
        session ranked on the refreshed cache is **2026-10-12**.
      - **Measured effect.** Across all 22 live sessions 09-08 → 10-09: max |Δ `vix_pctile`|
        0.53 pp, **zero** structure changes.
      - **Window sessions on the stale window.** Both were trend days, so the percentile never
        entered their structure choice, and both stay in the window:
        - 10-08 BearTrend: 73.81 stale vs 73.81 fresh.
        - 10-09 BullTrend: 69.05 stale vs 68.78 fresh.
      - **Replay.** A replay re-ranks against the cache present at replay time, because session
        packages record no VIX history. Replays of 10-08/10-09 will therefore show these small
        `vix_pctile` deltas, with unchanged signals. Replay parity is reported, not gating.
      - **Identity.** No `EXECUTION_GLOBS` file is touched. Hash `b33f5c3f…78fa` and
        `WINDOW_START 2026-10-08` are unchanged; strategy identity is unchanged
        (`config_hash c5b722ff…536c`).
      - Report: `docs/reports/NIFTY_SHIELD_VIX_HISTORY_STALE_2026-10-09.md`.
    - **Window RESET 2026-10-13 (declared before the new window's first session, 2026-10-14)**
      — a note, not a grant. One execution change, `strategies/nifty_shield_v1/structures.py`
      `nearest_expiry()`.
      - **The defect.** The weekly expiry was a pure Tuesday calculation. 2026-10-20 (Dussehra)
        is an NSE holiday, so the Nifty weekly expired Mon 2026-10-19 and the instrument master
        lists no `20 OCT 26` contract. On 2026-10-12 and 2026-10-13 the 13:00 entry (bear call
        spread, bull put spread) struck `NIFTY20OCT26…` legs, found no marks and was journaled
        `ENTRY_SKIPPED` (`missing option marks (E7-4, no synthetic fallback)`). It would have
        repeated on 10-14, 10-15, 10-16 and in the weeks of 2026-11-10 and 2026-11-24 (also
        Tuesday holidays).
      - **The fix.** The expiry is the weekday date, or the last session before it when that is a
        holiday; `min_days` is tested on the moved date and rolls a week if the move leaves it
        short. With no holidays it is the old rule on every date of 2026 (tested). The strategy
        package may import only `core.events` / `core.runtime.signal_source`, so it carries
        `exchange_holidays.py`, a copy of `core.market.nse_holidays.NSE_HOLIDAYS` guarded by an
        equality test — **adding a year to the calendar means editing both and re-pinning**.
      - **Not in the hash, same change set.** `chain_poller.py` looked up its second expiry at
        near + 7 days, which jumps past a shifted weekly (10-12: cached 10-13 + 10-27, not
        10-19); it now takes the next listed expiry after near. Without it the fix would still
        skip on the Mon/Tue before each shifted week (11-02/03, 11-16/17).
      - **Config unchanged.** `DEFAULT_CONFIG` is untouched: `config_hash c5b722ff…536c`.
      - New hash `101bae72…4791` (was `b33f5c3f…78fa`); `WINDOW_START` moves 2026-10-08 →
        **2026-10-14**. The 10-08 and 10-09 sessions (two SPREADs, +₹645 / +₹808) stay on disk
        but are excluded as `before-window-start`/`off-identity`; 10-12 and 10-13 traded nothing.
        Valid only if the change is on `main` in `F:\Nifty` before the 09:10 start — the recorder
        stamps the hash at session start; if it merges later, move `WINDOW_START` to the next day.
      - Tests: `tests/strategies/test_nifty_shield_v1_expiry.py`,
        `tests/nifty_shield_paper/test_chain_poller.py`. Run check:
        `docs/reports/platform/ORCHESTRATOR_RUN_2026-10-13.md`.
    - **Window RESET 2026-10-18 (declared before the new window's first session, 2026-10-19)**
      — a note, not a grant. Approved by the operator on 2026-10-18, to close the open items
      from the README audit (`docs/reports/platform/README_AUDIT_2026-10-17.md`) and the
      PR #45/#47 review that can only be fixed in hashed files.
      - **`core/execution/handler.py`:**
        - **L2.** `process_signal` used to log any `place_order` exception other than an auth
          or unavailable error and return the order as placed. `_on_placement_failure` now
          classifies every failure. An auth error latches at once, as before, and closes
          the never-sent order as `REJECTED`. An ambiguous
          placement (`BrokerAmbiguousPlacementError`) latches at once instead of counting
          toward `broker_error_threshold`, so the next leg of a structure cannot go out on
          top of it, and the order stays open in the ledger. A definite refusal or a 429 is
          counted as before and closes the order as `REJECTED`. Anything else is treated as
          ambiguous. Only `place_order` sits in the `try`; a failed paper fill after
          placement is logged and the order still returned, as before. The ledger close is
          written last, and a failed write is logged, so it never holds back the journal
          entry or the kill switch.
        - **Group legs.** `process_group_signal` used to log a failed leg and send the rest.
          It now stops at the failed leg; if earlier legs went out, it raises a critical
          alert and latches the switch. It has no production caller.
        - **Rejects.** `record_order_ended` closes an order the broker rejected or cancelled.
          The driver calls it for each order the fill poll reports ended. The status is
          persisted (`orders.ended_status`, written before memory changes) and re-applied
          by `_replay_state`, so a restart no longer treats the order as working. A fully
          filled order is never reopened. A failed ledger write in the driver is journaled
          and never ends the loop.
        - **`trades` rows.** `_record_trade_row` keeps one row per position. A later entry
          chunk of the same order grows the row (quantity, VWAP entry, fees). A reducing
          fill adds its P&L and fee. The flattening fill closes the row at the VWAP of all
          its exit fills. A flip closes the row and opens one for the remainder, splitting
          the fill's fee between them by quantity. A late entry chunk whose row another
          order already closed opens its own row (`signal_id#fill_id`). Before, a
          second entry chunk failed the unique `signal_id`, and a partial exit became a new
          "entry" that the final exit closed in place of the real one.
      - **`core/execution/options/nifty_shield_handler.py` (N1).** Structure size used the
        configured `lot_size` (65) unchecked. Each entry now checks it against the
        instrument master, with one resolver per structure. When the master resolves any
        leg to a different lot (an NSE lot revision), the entry is skipped
        (`ENTRY_SKIPPED`, CRITICAL, plus an alert),
        because the certified config also carries the lot in `max_position_size`
        (`nifty_shield_gates.py`) and the risk declaration. A revision is therefore a
        config change and a re-pin. A replay of expired contracts, which the master does
        not carry, uses the config. The master's NIFTY lot is 65 today, so live sizing is
        unchanged.
      - **`nifty_shield_handler.py`, leg routing.** NiftyShield routes each leg itself. A leg
        that fails at the broker now stops the remaining legs (`ENTRY_SKIPPED`, CRITICAL);
        if earlier legs went out, the structure is broken, so it alerts and latches the
        switch. A gate rejection is not a placement failure and keeps the old path, and
        `PaperBroker` never raises, so paper routing is unchanged.
      - **Not in the hash, same change set:** `core/runtime/driver.py` (calls
        `record_order_ended`), `core/execution/order_tracker.py`,
        `core/execution/persistence/{execution_store,order_repository}.py` (the
        `ended_status` column), `core/database/writers.py` (`add_entry_fill`,
        `add_exit_fill`, `close_trade`, replacing the unused `update_trade_exit`), and the
        two `trades` readers: the /nifty_shield/ leg position (`flask_app/blueprints/
        nifty_shield.py`) and `scripts/nifty_shield_paper/recover_session.py`, which now
        handle a row that was partly exited in chunks.
      - **Paper behaviour.** Paper fills are single and whole, `PaperBroker` never raises,
        and the master's lot equals the config. Replays of 10-14, 10-15 and 10-16, each from a
        fresh copy of the data root (empty execution store) on this change (`bd8b336`) and on
        `main` (`075d614`), gave identical results: signals, `trades` rows, guards and fact
        checks. 10-15 and 10-16 each wrote two `trades` rows on both trees; 10-14 wrote none on
        either. Both trees fail against the live recordings in the same known, non-gating way:
        the 13:00/13:01 timestamp offset and the refreshed VIX history.
      - **Config unchanged.** `strategies/nifty_shield_v1/` is untouched:
        `config_hash 8374e922…ca10`. (Earlier E008 notes cite `c5b722ff…536c`, which stopped
        reproducing when the config changed on 2026-09-15,
        `NIFTY_SHIELD_REMEDIATION_2026-09-08.md` item 6; the value above is computed from the
        code.)
      - New hash `7a1bc61f…8bb1` (was `101bae72…4791`); `WINDOW_START` moves 2026-10-14 →
        **2026-10-19**. The 10-14, 10-15 and 10-16 sessions (three two-leg spreads) stay on
        disk but are excluded as `before-window-start`/`off-identity`. Valid only if the
        change is on `main` in `F:\Nifty` before the 09:10 start on 2026-10-19; if it merges
        later, `WINDOW_START` moves to the next session, 2026-10-21 (10-20 is a holiday).
      - Tests: `tests/execution/test_e008_live_ledger.py`,
        `tests/runtime/test_driver_fill_poll.py`,
        `tests/brokers/test_upstox_live_order_path.py`.
    - **Window CLOSED and a new one declared 2026-12-25 (before the new window's first session,
      2027-01-01)** — a note, not a grant. The operator decided on 2026-12-25 to keep the closed
      window as the E008 evidence. One execution file changes,
      `strategies/nifty_shield_v1/exchange_holidays.py`.
      - **The change.** Nine rows: NSE's weekday holidays for 2027 (NSE/CMTR/78111 and
        NSE/FAOP/78112, both dated 2026-12-22). No rule or threshold changes.
      - **What it does.** 2027-01-26 (Republic Day) is a Tuesday, so that week's Nifty contracts
        expire on Mon 2027-01-25. Without the rows, the five sessions from 2027-01-18 to 01-22
        would look for a 26 January contract, which is not listed. The expiry is the same on every
        other session from 2026-10-19 to 2027-12-31. The 2026-12-24 session replays identically
        on the old and the new code.
      - **The closed window** began on 2026-10-19 on `7a1bc61f…8bb1` and ends with the last
        session recorded on that hash before the pull. By 2026-12-24 it held 41 counting
        sessions and 41 round trips (20 and 30 are needed). Six more sessions do not count:
        11-25, 11-27 and 12-23 had no trade; 11-08 (the Sunday Muhurat) and 11-16 (no Upstox
        token) were not run; 12-10 traded, a gain of Rs 1,619 after fees, but the session was
        killed at 15:50 before it could write its evidence package.
      - **Still needed for the grant:** a replay, the kill-switch drill, the full test suite at
        the window's commit, and the report. `assemble_report.py` on the new pins excludes the
        closed window, so run it from a checkout of `85f64ee`, which still has the old pins,
        with `--data-root` on the live store. It also needs a fix first: it crashes on the
        `ENTRY_MARGIN` row of 2026-09-07 14:32, which has no session. On copies, the replay
        and the drill of 12-24 both passed.
      - **Config unchanged:** `config_hash 8374e922…ca10`.
      - New hash `1125ed97…3a39` (was `7a1bc61f…8bb1`); `WINDOW_START` moves 2026-10-19 →
        **2027-01-01**. Valid only if the change is on `main` in `F:\Nifty` before the 09:10 start
        on 2027-01-01; if it merges later, `WINDOW_START` moves to the next session. A session run
        on the new hash before 2027-01-01 counts in neither window.
      - Tests: `tests/strategies/test_nifty_shield_v1_expiry.py`. Report:
        `docs/reports/ops_data/NSE_HOLIDAYS_2027_2026-12-25.md`.
- E009 — (first external strategy Stage 3 LIVE CANDIDATE grant)
- E010 — (first external strategy Stage 4 LIVE APPROVED grant)
- E011+ — (suspension, incident, audit, cap-raise entries)

---

## Cross-reference

- Evidence format and dossier conventions: `docs/reports/MM12_5_STRATEGY_PROMOTION_PIPELINE_ARCHITECTURE.md` §9.2
- Grant authority definitions: `docs/reports/MM12_5_STRATEGY_PROMOTION_PIPELINE_ARCHITECTURE.md` §8
- Automatic revocation triggers: `docs/reports/MM12_5_STRATEGY_PROMOTION_PIPELINE_ARCHITECTURE.md` §7.6
- Suspension and re-entry fork: `docs/reports/MM12_5_STRATEGY_PROMOTION_PIPELINE_ARCHITECTURE.md` §3.1, §5.1
- ADR-021 (promotion is evidence-gated, ledgered, revocable)
- ADR-022 (automatic revocation triggers and suspension fork)
- ADR-020 (reference strategy permanently PAPER-confined)
