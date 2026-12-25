"""NSE trading holidays — the single list, importable without the database stack.

Source: https://www.nseindia.com/resources/exchange-communication-holidays
Add each calendar year's list when NSE publishes it; code that needs a future
session count hard-fails on a year with no entries rather than guessing.

2023-2025 entries: extracted from NSE-published circulars; supplied for
incorporation into the repository. Weekday market-closed dates only. Holidays
that fell on a weekend, Diwali Muhurat dates, and the 2024-01-22 special trading
holiday are deliberately not listed here; special sessions and weekend trading
days are a separate mechanism.

Circular provenance (verified against NSE archives 2026-09-18):
2023 annual schedule NSE/CMTR/54757 (2022-12-08), subsequently revised by
NSE/CMTR/57285 (2023-06-27) moving Bakri Id from Jun 28 to Jun 29;
2024 annual schedule NSE/CMTR/59722 (2023-12-12) — the May 20 and Nov 20
2024 election closures (NSE/CMTR/61518, Apr 2024; NSE/CMTR/64960,
2024-11-08) are ad-hoc special closures, not ordinary entries here;
2025 annual schedule NSE/CMTR/65587 (2024-12-13);
2027 annual schedule NSE/CMTR/78111 (2026-12-22), the same table as
NSE/FAOP/78112 (F&O, 2026-12-22), both read 2026-12-25. Its remaining weekday
row, Fri 2027-10-29 (Diwali Laxmi Pujan), is the Muhurat session day and so is
not listed here. NSE had not announced the hours; when it does, add them to
`session_schedule.SPECIAL_SESSIONS`.
"""
from __future__ import annotations

from datetime import date, timedelta

NSE_HOLIDAYS: frozenset[date] = frozenset({
    date(2023, 1, 26),   # Republic Day
    date(2023, 3, 7),    # Holi
    date(2023, 3, 30),   # Shri Ram Navami
    date(2023, 4, 4),    # Shri Mahavir Jayanti
    date(2023, 4, 7),    # Good Friday
    date(2023, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
    date(2023, 5, 1),    # Maharashtra Day
    date(2023, 6, 29),   # Bakri Id (observed Thursday; extraction had 06-28)
    date(2023, 8, 15),   # Independence Day
    date(2023, 9, 19),   # Ganesh Chaturthi
    date(2023, 10, 2),   # Mahatma Gandhi Jayanti
    date(2023, 10, 24),  # Dussehra
    date(2023, 11, 14),  # Diwali-Balipratipada
    date(2023, 11, 27),  # Guru Nanak Jayanti
    date(2023, 12, 25),  # Christmas
    date(2024, 1, 26),   # Republic Day
    date(2024, 3, 8),    # Mahashivratri
    date(2024, 3, 25),   # Holi
    date(2024, 3, 29),   # Good Friday
    date(2024, 4, 11),   # Id-Ul-Fitr (Ramzan Id)
    date(2024, 4, 17),   # Shri Ram Navami
    date(2024, 5, 1),    # Maharashtra Day
    date(2024, 6, 17),   # Bakri Id
    date(2024, 7, 17),   # Muharram
    date(2024, 8, 15),   # Independence Day
    date(2024, 10, 2),   # Mahatma Gandhi Jayanti
    date(2024, 11, 15),  # Guru Nanak Jayanti
    date(2024, 12, 25),  # Christmas
    date(2025, 2, 26),   # Mahashivratri
    date(2025, 3, 14),   # Holi
    date(2025, 3, 31),   # Id-Ul-Fitr (Ramzan Id)
    date(2025, 4, 10),   # Shri Mahavir Jayanti
    date(2025, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
    date(2025, 4, 18),   # Good Friday
    date(2025, 5, 1),    # Maharashtra Day
    date(2025, 8, 15),   # Independence Day
    date(2025, 8, 27),   # Ganesh Chaturthi
    date(2025, 10, 2),   # Mahatma Gandhi Jayanti / Dussehra
    date(2025, 10, 22),  # Diwali-Balipratipada
    date(2025, 11, 5),   # Guru Nanak Jayanti
    date(2025, 12, 25),  # Christmas
    date(2026, 1, 15),   # Municipal Corporation Election - Maharashtra
    date(2026, 1, 26),   # Republic Day
    date(2026, 3, 3),    # Holi
    date(2026, 3, 26),   # Shri Ram Navami
    date(2026, 3, 31),   # Shri Mahavir Jayanti
    date(2026, 4, 3),    # Good Friday
    date(2026, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
    date(2026, 5, 1),    # Maharashtra Day
    date(2026, 5, 28),   # Bakri Id
    date(2026, 6, 26),   # Muharram
    date(2026, 9, 14),   # Ganesh Chaturthi
    date(2026, 10, 2),   # Mahatma Gandhi Jayanti
    date(2026, 10, 20),  # Dussehra
    date(2026, 11, 10),  # Diwali-Balipratipada
    date(2026, 11, 24),  # Prakash Gurpurb Sri Guru Nanak Dev
    date(2026, 12, 25),  # Christmas
    date(2027, 1, 26),   # Republic Day
    date(2027, 3, 10),   # Id-Ul-Fitr (Ramadan Eid)
    date(2027, 3, 22),   # Holi
    date(2027, 3, 26),   # Good Friday
    date(2027, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
    date(2027, 4, 15),   # Shri Ram Navami
    date(2027, 4, 19),   # Shri Mahavir Jayanti
    date(2027, 5, 17),   # Bakri Id
    date(2027, 6, 16),   # Muharram
})


def sessions_after(start: date, end: date, holidays: frozenset[date] = NSE_HOLIDAYS) -> list[date]:
    """Weekday non-holiday dates in (start, end]."""
    out, d = [], start + timedelta(days=1)
    while d <= end:
        if d.weekday() < 5 and d not in holidays:
            out.append(d)
        d += timedelta(days=1)
    return out
