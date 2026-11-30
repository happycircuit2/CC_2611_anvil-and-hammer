"""시점 정합성 (Point-in-Time, 사양서 §3.2).

재무 데이터는 회계기간 종료일이 아니라 **공시 접수일(rcept_dt)** 기준으로 쓴다.
asof 에 알 수 있었던 것만 남기고, 같은 기간에 정정공시가 여러 건이면 asof 이전의 최신본을 쓴다.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from anvil_hammer.data.schemas import FUNDAMENTALS, validate

PERIOD_KEY = ["ticker", "fiscal_year", "fiscal_q"]


def point_in_time(fundamentals: pd.DataFrame, asof: date) -> pd.DataFrame:
    """asof 시점에 알 수 있었던 재무만 기간별 1행으로 돌려준다.

    - `rcept_dt > asof` 인 행(미래 공시)은 버린다.
    - (ticker, fiscal_year, fiscal_q) 마다 `rcept_dt` 가 가장 늦은 행(최신 정정본)을 남긴다.
    - 결과는 기간 키로 정렬한다 (결정성).
    """
    validate(fundamentals, FUNDAMENTALS)
    df = fundamentals.copy()
    df["rcept_dt"] = pd.to_datetime(df["rcept_dt"])
    known = df[df["rcept_dt"] <= pd.Timestamp(asof)]
    latest = (
        known.sort_values([*PERIOD_KEY, "rcept_dt"], kind="mergesort")
        .groupby(PERIOD_KEY, sort=True, as_index=False)
        .tail(1)
    )
    return latest.sort_values(PERIOD_KEY, kind="mergesort").reset_index(drop=True)
