"""Calendar helpers shared by analysis, API, and sparse-cache workers."""
from __future__ import annotations

import datetime as dt


def month_bounds(label: str) -> tuple[dt.date, dt.date]:
    year, month = int(label[:4]), int(label[5:])
    next_month = dt.date(year + (month == 12), month % 12 + 1, 1)
    return dt.date(year, month, 1), next_month - dt.timedelta(days=1)


def current_label(today: dt.date | None = None) -> str:
    today = today or dt.date.today()
    return f"{today.year:04d}-{today.month:02d}"


def last_complete_label(today: dt.date | None = None) -> str:
    first = (today or dt.date.today()).replace(day=1)
    previous = first - dt.timedelta(days=1)
    return f"{previous.year:04d}-{previous.month:02d}"


def retry_no_imagery(label: str, today: dt.date | None = None) -> bool:
    last = last_complete_label(today)
    last_start, _ = month_bounds(last)
    previous_start, _ = month_bounds(last_complete_label(last_start))
    first = last_complete_label(previous_start)
    return first <= label <= last


def months_between(start: str, end: str) -> list[str]:
    year, month = int(start[:4]), int(start[5:])
    end_year, end_month = int(end[:4]), int(end[5:])
    months = []
    while (year, month) <= (end_year, end_month):
        months.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return months
