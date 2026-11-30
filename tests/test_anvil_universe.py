"""유니버스 — 금융 트랙 판정, 종목별 기준점, 재무 완비 판정 (사양서 §4.1)."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from anvil_hammer.anvil.universe import (
    FINANCIAL,
    GENERAL,
    anchor_snapshot,
    classify_track,
    expected_latest_fy,
)


@pytest.mark.parametrize(
    ("industry", "name", "bank_like", "track"),
    [
        ("은행 및 저축기관", "기업은행", False, FINANCIAL),
        ("보험업", "삼성화재", False, FINANCIAL),
        ("금융 지원 서비스업", "키움증권", False, FINANCIAL),  # 증권사
        ("기타 금융업", "KB금융", True, FINANCIAL),  # 금융지주 = 금융업 양식 재무제표
        ("기타 금융업", "LG", False, GENERAL),  # 일반 지주회사
        ("1차 철강 제조업", "POSCO홀딩스", False, GENERAL),
        (None, "한화생명", False, FINANCIAL),  # 업종 결측 → 종목명
        (None, "코오롱생명과학", False, GENERAL),  # 생명과학 제외어
        (None, "농심홀딩스", False, GENERAL),  # 홀딩스는 금융 키워드가 아님
        (None, "신한지주", True, FINANCIAL),  # 업종 결측 → 재무제표 양식
        (None, "삼성전자", False, GENERAL),
    ],
)
def test_classify_track(industry, name, bank_like, track):
    assert classify_track(industry, name, True, bank_like)[0] == track


def test_classify_track_off():
    assert classify_track("은행 및 저축기관", "기업은행", False) == (GENERAL, "off")


def test_expected_latest_fy():
    assert expected_latest_fy(date(2026, 11, 30)) == 2025
    assert expected_latest_fy(date(2026, 3, 31)) == 2024  # 사업보고서 제출 기한 전


def test_anchor_per_ticker_uses_longest_available():
    px = pd.DataFrame(
        {
            "date": pd.to_datetime(["2021-11-30", "2023-11-30", "2023-11-30", "2026-11-30"]),
            "ticker": ["000010", "000010", "000020", "000020"],  # 000020 은 2022년 상장
            "close": 1.0,
            "volume": 1.0,
            "value": 1.0,
            "mktcap": [100.0, 120.0, 50.0, 80.0],
            "shares": [10.0, 10.0, 5.0, 5.0],
            "is_anchor": [True, True, True, False],
        }
    )
    a = anchor_snapshot(px, date(2026, 11, 30), 5).set_index("ticker")
    assert a.loc["000010", "anchor_years"] == 5 and a.loc["000010", "anchor_mktcap"] == 100.0
    assert a.loc["000020", "anchor_years"] == 3 and a.loc["000020", "anchor_mktcap"] == 50.0


def test_anchor_uses_p1_anchor_years_tag_inside_window():
    """P1 은 최근 조회 창 안의 기준점을 is_anchor=False 행에 anchor_years 로만 표시한다."""
    px = pd.DataFrame(
        {
            "date": pd.to_datetime(["2021-11-30", "2025-11-28", "2026-11-30"]),
            "ticker": ["000010", "000010", "000010"],
            "close": 1.0,
            "volume": 1.0,
            "value": 1.0,
            "mktcap": [100.0, 150.0, 200.0],
            "shares": [10.0, 10.0, 10.0],
            "is_anchor": [True, False, False],
            "anchor_years": pd.array([5, 1, None], dtype="Int64"),
        }
    )
    a = anchor_snapshot(px, date(2026, 11, 30), 5)
    assert a["anchor_years"].tolist() == [5] and a["anchor_mktcap"].tolist() == [100.0]
    a = anchor_snapshot(px[px["date"] > "2022-01-01"], date(2026, 11, 30), 5)
    assert a["anchor_years"].tolist() == [1] and a["anchor_mktcap"].tolist() == [150.0]
