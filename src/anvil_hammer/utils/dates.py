"""기준일(asof)·발간 주기 관련 도우미 (사양서 §8)."""

from __future__ import annotations

from datetime import date, datetime


def parse_asof(value: str | date) -> date:
    """'2026-11-30' 또는 '20261130' 형식을 date 로 바꾼다."""
    if isinstance(value, date):
        return value
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"asof 형식이 올바르지 않습니다: {value!r} (YYYY-MM-DD)")


def issue_month(asof: date) -> date:
    """발간 호(號)의 월. 기준일은 전월 마지막 거래일이므로 발간 호는 기준일의 다음 달이다.

    예: asof 2026-11-30 → 2026-12 호.
    """
    year, month = (asof.year + 1, 1) if asof.month == 12 else (asof.year, asof.month + 1)
    return date(year, month, 1)


def is_full_rescreen(asof: date, full_rescreen_months: list[int], forced: bool = False) -> bool:
    """모루 전면 재심사 호인지 (4·6·9·12월호)."""
    return forced or issue_month(asof).month in full_rescreen_months


def yyyymmdd(d: date) -> str:
    return d.strftime("%Y%m%d")
