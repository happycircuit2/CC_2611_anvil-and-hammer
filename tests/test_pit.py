from __future__ import annotations

from datetime import date

import pandas as pd

from anvil_hammer.data.pit import point_in_time
from anvil_hammer.data.schemas import FUNDAMENTALS


def _rows(rows: list[tuple]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["ticker", "fiscal_year", "fiscal_q", "rcept_dt", "net_income"])
    df["rcept_dt"] = pd.to_datetime(df["rcept_dt"])
    for col in FUNDAMENTALS.column_names:
        if col not in df.columns:
            df[col] = 0.0
    return df


def test_excludes_filings_after_asof():
    df = _rows(
        [
            ("005930", 2025, 4, "2026-03-15", 100.0),
            ("005930", 2026, 3, "2026-11-14", 30.0),
            ("005930", 2026, 4, "2027-03-10", 120.0),  # 미래 공시
        ]
    )
    out = point_in_time(df, date(2026, 11, 30))
    assert list(zip(out.fiscal_year, out.fiscal_q, strict=True)) == [(2025, 4), (2026, 3)]


def test_uses_latest_amendment_known_at_asof():
    df = _rows(
        [
            ("000660", 2025, 4, "2026-03-14", 100.0),
            ("000660", 2025, 4, "2026-05-02", 95.0),  # 정정공시
            ("000660", 2025, 4, "2026-12-20", 90.0),  # asof 이후 정정 → 무시
        ]
    )
    assert point_in_time(df, date(2026, 4, 30)).net_income.tolist() == [100.0]
    assert point_in_time(df, date(2026, 11, 30)).net_income.tolist() == [95.0]


def test_filing_on_asof_is_known():
    df = _rows([("005930", 2026, 3, "2026-11-30", 1.0)])
    assert len(point_in_time(df, date(2026, 11, 30))) == 1


def test_deterministic_order():
    rows = [
        ("B", 2025, 4, "2026-03-01", 1.0),
        ("A", 2025, 4, "2026-03-01", 2.0),
        ("A", 2024, 4, "2025-03-01", 3.0),
    ]
    a = point_in_time(_rows(rows), date(2026, 11, 30))
    b = point_in_time(_rows(list(reversed(rows))), date(2026, 11, 30))
    pd.testing.assert_frame_equal(a, b)
    assert a.ticker.tolist() == ["A", "A", "B"]
