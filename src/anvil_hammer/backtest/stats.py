"""검증용 통계 도우미 — 분위 배정, 겹치는 기간을 고려한 t 통계, 최대 낙폭 (난수 없음).

- 분위: 점수 내림차순(동점은 ticker 오름차순)으로 줄 세운 뒤 i 번째(0부터) 종목을 `⌊i·Q/n⌋ + 1` 분위에 넣는다.
  1 분위 = 상위(점수 높음). 분위 크기 차이는 최대 1.
- Newey-West t: 12개월 수익률을 분기마다 새로 재면 기간이 겹쳐(4개 중 3개 분기 공유) 자기상관이 생긴다.
  Bartlett 가중 HAC 분산으로 평균의 t 를 구한다. 표본이 지연 수 + 2 보다 적으면 NaN.
- 최대 낙폭: 시작 가격을 최고점 초기값으로 두고 경로 중 (가격 / 누적 최고 − 1) 의 최솟값 (≤ 0).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import pandas as pd


def assign_quantiles(scores: pd.Series, tickers: pd.Series, n_q: int) -> pd.Series:
    """점수가 있는 종목만 분위(1 = 상위). 결과 인덱스는 입력과 같고, 점수 결측은 <NA>."""
    df = pd.DataFrame({"score": scores.astype("float64"), "ticker": tickers.astype(str)})
    ok = df[df["score"].notna()].sort_values(
        ["score", "ticker"], ascending=[False, True], kind="mergesort"
    )
    n = len(ok)
    q = pd.Series(pd.array([pd.NA] * len(df), dtype="Int64"), index=df.index)
    if n:
        pos = np.arange(n)
        q.loc[ok.index] = (pos * n_q // n + 1).astype("int64")
    return q


def newey_west_t(x: Sequence[float], lags: int) -> float:
    """평균 0 귀무가설에 대한 HAC(Bartlett) t 통계. 결측은 빼고 계산한다."""
    v = np.asarray([a for a in x if a is not None and not math.isnan(a)], dtype="float64")
    n = len(v)
    if n < max(lags + 2, 3):
        return float("nan")
    mu = float(v.mean())
    e = v - mu
    var = float(e @ e) / n
    for j in range(1, lags + 1):
        w = 1.0 - j / (lags + 1.0)
        var += 2.0 * w * float(e[j:] @ e[:-j]) / n
    if var <= 0:
        return float("nan")
    return mu / math.sqrt(var / n)


def max_drawdown(path: pd.Series) -> float:
    """가격 경로(첫 값 = 시작점)의 최대 낙폭 (≤ 0). 2개 미만이면 NaN."""
    p = path.dropna().astype("float64")
    if len(p) < 2:
        return float("nan")
    peak = p.cummax()
    return float((p / peak - 1.0).min())


def mean_or_nan(x: Sequence[float] | pd.Series) -> float:
    s = pd.Series(x, dtype="float64").dropna()
    return float(s.mean()) if len(s) else float("nan")


def median_or_nan(x: Sequence[float] | pd.Series) -> float:
    s = pd.Series(x, dtype="float64").dropna()
    return float(s.median()) if len(s) else float("nan")


def share(
    mask: Sequence[bool] | pd.Series, valid: Sequence[bool] | pd.Series | None = None
) -> float:
    """참 비율 (valid 가 주어지면 그 안에서). 표본 0 이면 NaN."""
    m = pd.Series(mask, dtype="boolean")
    if valid is not None:
        m = m[pd.Series(valid, dtype=bool).to_numpy()]
    m = m.dropna()
    return float(m.mean()) if len(m) else float("nan")
