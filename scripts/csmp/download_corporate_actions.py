"""Download the NSE CF-CA equities corporate-action report into the raw CA archive.

The CA ingest (`ingest_corporate_actions.py`) reads pre-downloaded CF-CA CSVs from
`data/market_data/corporate_actions_raw/` but nothing in the repo fetched them — the
archive went stale at 2026-07-10 and 11 unregistered corporate actions reached the
four-arm contract suite as Arm A HALTs before anyone noticed. It went stale again at
2026-09-12, because this script had to be run by hand; `download_all_data.py` now runs
it with --refresh before every CA ingest.

NSE adds rows late, so --refresh asks again for the newest file's whole range rather than
only the days after it.

Files are written with the archive's existing convention and non-overlapping ranges:

    CF-CA-equities-DD-MM-YYYY-to-DD-MM-YYYY.csv

Usage:
    python scripts/csmp/download_corporate_actions.py --from 11-07-2026 --to 12-09-2026
    python scripts/csmp/download_corporate_actions.py            # gap-fill to today
    python scripts/csmp/download_corporate_actions.py --refresh  # nightly: newest file, re-fetched to today
"""
from __future__ import annotations

import argparse
import csv
import io
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT / "data" / "market_data" / "corporate_actions_raw"
API = "https://www.nseindia.com/api/corporates-corporateActions"
FMT = "%d-%m-%Y"
MAX_SPAN_DAYS = 365
OPEN_FILE_DAYS = 300   # --refresh starts a new file past this span, before NSE's limit
LATE_ROW_DAYS = 90     # how far a new file reaches back into the last one, for rows NSE adds late
COLUMNS = {"SYMBOL", "PURPOSE", "EX-DATE"}


def _session():
    s = requests.Session()
    retry = Retry(total=4, backoff_factor=1.5,
                  status_forcelist=[429, 500, 502, 503, 504])
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "text/csv,application/json,*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-actions",
    })
    s.get("https://www.nseindia.com", timeout=20)
    s.get("https://www.nseindia.com/companies-listing/corporate-filings-actions", timeout=20)
    return s


def archived_ranges(raw_dir: Path) -> list[tuple[date, date, Path]]:
    """(from, to, path) of every CF-CA file, the one that ends last first."""
    ranges = []
    for p in raw_dir.glob("CF-CA-equities-*-to-*.csv"):
        try:
            frm, to = p.stem.removeprefix("CF-CA-equities-").split("-to-")
            ranges.append((datetime.strptime(frm, FMT).date(), datetime.strptime(to, FMT).date(), p))
        except ValueError:
            continue
    return sorted(ranges, key=lambda r: (r[1], r[0]), reverse=True)


def _newest_file() -> tuple[date, date, Path]:
    ranges = archived_ranges(RAW_DIR)
    if not ranges:
        sys.exit("No existing CF-CA file to continue from — pass --from explicitly.")
    return ranges[0]


def _latest_archived_end() -> date:
    """Latest to_date already covered by a CF-CA file in the archive."""
    return _newest_file()[1]


def list_rows(body: bytes) -> list[list[str]]:
    """The rows of a CF-CA list, which may be none; ValueError or csv.Error if `body` is not a whole list.

    NSE puts a newline before each row and none at the end, so newlines do not tell an empty list
    from a one-row list or from a reply that is not the list."""
    lines = list(csv.reader(io.StringIO(body.decode("utf-8-sig")), strict=True))
    if not lines or not COLUMNS <= set(lines[0]):
        raise ValueError("no list header")
    if any(len(line) != len(lines[0]) for line in lines):
        raise ValueError("a row is cut off")
    return lines[1:]


def fetch(frm: date, to: date) -> bytes:
    """NSE's list for [frm, to] as sent, also when it has no rows. Any other reply raises a
    RequestException that carries it in `response`."""
    if (to - frm).days > MAX_SPAN_DAYS:
        sys.exit(f"Span {frm}..{to} exceeds {MAX_SPAN_DAYS} days; NSE rejects wide ranges.")
    s = _session()
    r = s.get(API, params={"index": "equities", "from_date": frm.strftime(FMT),
                           "to_date": to.strftime(FMT), "csv": "true"}, timeout=60)
    r.raise_for_status()
    # Raw bytes, never r.text: NSE declares no charset, so requests decodes the UTF-8 BOM
    # as latin-1 and re-encoding yields C3AF C2BB C2BF instead of EFBBBF — a double-encoded
    # BOM that mangles the first column name for every downstream reader.
    body = r.content
    try:
        list_rows(body)
    except (ValueError, csv.Error) as e:
        raise requests.RequestException(f"NSE's reply is not the corporate-action list ({e}): "
                                        f"{len(body)} bytes, {body[:60]!r}", response=r) from e
    return body


def refresh(today: date) -> None:
    """Re-fetch the newest file's range up to `today` and put the new list in its place."""
    frm, end, old = _newest_file()
    if (today - frm).days > OPEN_FILE_DAYS:
        frm, old = min(end + timedelta(days=1), today - timedelta(days=LATE_ROW_DAYS)), None

    body = fetch(frm, today)
    rows = list_rows(body)
    if not rows:    # an empty file would still count as covered
        raise RuntimeError(f"NSE lists no corporate action for {frm} -> {today} — archive left as it was.")

    gone = []
    if old is not None:
        now = {tuple(r) for r in rows}
        gone = [r for r in list_rows(old.read_bytes()) if tuple(r) not in now]
    if gone:
        aside = RAW_DIR / "superseded"
        aside.mkdir(exist_ok=True)
        shutil.copy2(old, aside / old.name)
        print(f"{len(gone)} rows of {old.name} changed or are no longer listed (old file kept in {aside.name}/):")
        for r in gone:
            print(f"    {' | '.join(r)}")

    out = RAW_DIR / f"CF-CA-equities-{frm.strftime(FMT)}-to-{today.strftime(FMT)}.csv"
    part = out.with_suffix(".part")
    part.write_bytes(body)
    part.replace(out)
    if old is not None and old != out:
        old.unlink()
    print(f"Wrote {out.name}: {len(body):,} bytes, {len(rows)} rows ({frm} -> {today})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm",
                    help="DD-MM-YYYY (default: day after the archive's latest end)")
    ap.add_argument("--to", dest="to", help="DD-MM-YYYY (default: today)")
    ap.add_argument("--refresh", action="store_true",
                    help="re-fetch the newest file's whole range to today and replace it")
    a = ap.parse_args()
    if a.refresh:
        if a.frm or a.to:
            ap.error("--refresh takes its range from the archive")
        refresh(date.today())
        return

    frm = datetime.strptime(a.frm, FMT).date() if a.frm else _latest_archived_end() + timedelta(days=1)
    to = datetime.strptime(a.to, FMT).date() if a.to else date.today()
    if frm > to:
        print(f"Archive already covers through {frm - timedelta(days=1)} — nothing to fetch.")
        return

    out = RAW_DIR / f"CF-CA-equities-{frm.strftime(FMT)}-to-{to.strftime(FMT)}.csv"
    if out.exists():
        sys.exit(f"{out.name} already exists — refusing to overwrite.")

    body = fetch(frm, to)
    rows = list_rows(body)
    if not rows:    # an empty file would still count as covered, and NSE adds actions late
        sys.exit(f"NSE lists no corporate action for {frm} -> {to} — refusing to write.")
    out.write_bytes(body)
    print(f"Wrote {out.name}: {len(body):,} bytes, {len(rows)} rows ({frm} -> {to})")


if __name__ == "__main__":
    main()
