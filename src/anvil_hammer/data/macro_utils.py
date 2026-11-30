"""매크로 시계열 정규화·변환 도우미 (macro 스키마: date, series_id, value, source + unit).

날짜 규칙: 월·분기 자료는 **기간 말일**로 둔다 (ECOS 202610 → 2026-10-31, FRED 2026-10-01 → 2026-10-31).
발표 시차는 모델링하지 않는다 (P3 에서 필요하면 반영).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

import pandas as pd

from anvil_hammer.data.common import sort_frame
from anvil_hammer.data.schemas import MACRO

MACRO_COLUMNS = [*MACRO.column_names, "unit"]

#: 변환 이름 → (설명, 단위 접미사)
TRANSFORMS = {"level": "수준", "yoy": "전년동기대비 %", "sum12": "최근 12개월 합"}


def period_end(ts: pd.Series, freq: str) -> pd.Series:
    """기간 시작일·임의 일자를 기간 말일로 바꾼다. freq: D | M | Q | A."""
    if freq == "D":
        return pd.to_datetime(ts).dt.normalize()
    code = {"M": "M", "Q": "Q", "A": "Y"}[freq]
    return pd.to_datetime(ts).dt.to_period(code).dt.to_timestamp(how="end").dt.normalize()


def transform(values: pd.Series, how: str, freq: str) -> pd.Series:
    """기간 인덱스(date) 시계열에 변환을 적용한다. 결측 기간은 건너뛰지 않고 NaN 으로 둔다.

    - yoy: 같은 기간 전년 값 대비 % (월 12기, 분기 4기 이전 **기간** 기준 — 행 위치가 아님)
    - sum12: 연속 12개월 합 (12개월 중 하나라도 결측이면 NaN)
    """
    if how == "level":
        return values
    if freq not in ("M", "Q"):
        raise ValueError(f"{how} 변환은 월·분기 자료만 지원 (freq={freq})")
    code = "M" if freq == "M" else "Q"
    s = values.copy()
    s.index = pd.DatetimeIndex(s.index).to_period(code)
    full = pd.period_range(s.index.min(), s.index.max(), freq=code)
    s = s.reindex(full)
    if how == "yoy":
        lag = 12 if freq == "M" else 4
        out = (s / s.shift(lag) - 1.0) * 100.0
    elif how == "sum12":
        if freq != "M":
            raise ValueError("sum12 는 월 자료만 지원")
        out = s.rolling(12, min_periods=12).sum()
    else:
        raise ValueError(f"알 수 없는 변환: {how}")
    out.index = out.index.to_timestamp(how="end").normalize()
    return out


def frame(
    rows: Iterable[tuple[date | pd.Timestamp, str, float, str, str]],
) -> pd.DataFrame:
    """(date, series_id, value, source, unit) 튜플 → macro 프레임 (정렬·타입 고정)."""
    df = pd.DataFrame(list(rows), columns=MACRO_COLUMNS)
    df["date"] = pd.to_datetime(df["date"])
    df["value"] = pd.to_numeric(df["value"], errors="coerce").astype("float64")
    for c in ("series_id", "source", "unit"):
        df[c] = df[c].astype("object")
    return sort_frame(df, ["series_id", "date"])


def series_frame(
    values: pd.Series, series_id: str, source: str, unit: str, asof: date
) -> pd.DataFrame:
    """date 인덱스 시계열 → macro 프레임. asof 이후·결측 값은 버린다 (시점 정합성)."""
    s = values.dropna()
    s = s[pd.DatetimeIndex(s.index) <= pd.Timestamp(asof)]
    return frame((d, series_id, float(v), source, unit) for d, v in s.items())


def empty() -> pd.DataFrame:
    return frame([])
