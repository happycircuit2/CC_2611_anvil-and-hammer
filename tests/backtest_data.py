"""백테스트 검증용 합성 시장 — **정답을 손으로 알 수 있게** 만든 작은 데이터셋 (난수 없음).

모루 (10종목 T0..T9, 단위 억 원 × 1e8)
- 손익 항목(매출·매출총이익·영업이익·순이익·영업현금흐름·CAPEX·감가상각)만 s_i = 1 + i/8 로 키우고
  재무상태(자본·차입금·현금)·배당·이자비용·시총·주식 수는 모두 같다 → 모든 지표가 동률이거나 s_i 에 단조
  (ROE·ROIC·이자보상·오너 어닝 수익률·안전마진 ↑, 순차입/EBITDA·EV/EBIT ↓), 시총 변화 0 → 1달러 테스트 동률.
  ⇒ 점수 순서 = T9 > T8 > … > T0, 5분위면 Q1 = {T9, T8}, …, Q5 = {T1, T0}.
- T1 만 이자비용이 커서 F2(이자보상 ≥ 5) 관문 탈락 (나머지는 모두 통과).
- 가격은 계단식: 2022-07-01 에 100 → 100·(1 + A[i]), 2023-07-03 에 × (1 + B[i]).
  ⇒ 기준일 2022-05-31 → 청산 2023-05-31 총수익률 = A[i], 기준일 2022-08-31 → 2023-08-31 = B[i].
- T3 은 2022-12-30 이 마지막 거래일(상장폐지) → 1기: (1 + A[3])(1 − 0.30) − 1, 2기: −0.30.
- 상장 목록 스냅샷 2022-05-31·2022-08-31 과 **미래 스냅샷** 2023-12-29(T3 없음, 신규 종목 TN 포함).
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from anvil_hammer.backtest.config import BacktestConfig
from anvil_hammer.backtest.history import HistoryBundle, normalize_prices

E8 = 1e8
#: TICKERS[i] 가 s_i·A[i]·B[i] 를 쓴다 (6자리 보통주 코드)
TICKERS = [
    "110000",
    "120000",
    "130000",
    "140000",
    "150000",
    "160000",
    "170000",
    "180000",
    "190000",
    "200000",
]
NEW_TICKER = "210000"
S = [
    1.0 + i / 8 for i in range(10)
]  # 이진 소수로 정확히 표현 → '같은' 비율이 부동소수 오차로 갈리지 않음
A = [-0.10, -0.05, 0.00, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40]
B = [0.30, 0.25, 0.20, 0.15, 0.10, 0.05, 0.00, -0.05, -0.10, -0.20]
DELISTED = 3
DELIST_LAST = "2022-12-30"
T1, X1 = date(2022, 5, 31), date(2023, 5, 31)
T2, X2 = date(2022, 8, 31), date(2023, 8, 31)
STEP1, STEP2 = pd.Timestamp("2022-07-01"), pd.Timestamp("2023-07-03")
YEARS = list(range(2015, 2022))  # n_years 5 → FY2017~2021 (+ 기초 자본용 2016)
MKTCAP = 1000 * E8
SHARES = 10_000_000.0
#: 비용: settings 수수료 0.015% + 기본 슬리피지 0.1% (거래세 미입력)
COST = 0.00015 + 0.001


def net(gross: float) -> float:
    return (1.0 + gross) * (1.0 - COST) / (1.0 + COST) - 1.0


def fundamentals() -> pd.DataFrame:
    rows = []
    for i, t in enumerate(TICKERS):
        s = S[i]
        for y in YEARS:
            rows.append(
                {
                    "ticker": t,
                    "fiscal_year": y,
                    "fiscal_q": 4,
                    "rcept_dt": pd.Timestamp(f"{y + 1}-03-15"),
                    "revenue": 1000 * s * E8,
                    "gross_profit": 400 * s * E8,
                    "op_income": 200 * s * E8,
                    "net_income": 150 * s * E8,
                    "equity": 1000 * E8,
                    "total_assets": 1200 * E8,
                    "total_debt": 200 * E8,
                    "cash": 100 * E8,
                    "ocf": 180 * s * E8,
                    "capex": 40 * s * E8,
                    "dep_amort": 50 * s * E8,
                    "interest_expense": (60 if i == 1 else 10) * E8,
                    "dividends_paid": 30 * E8,
                    "shares_out": SHARES,
                }
            )
    df = pd.DataFrame(rows)
    df["fiscal_year"] = df["fiscal_year"].astype("int64")
    df["fiscal_q"] = df["fiscal_q"].astype("int64")
    return df


def price(i: int, d: pd.Timestamp) -> float:
    p = 100.0
    if d >= STEP1:
        p *= 1.0 + A[i]
    if d >= STEP2:
        p *= 1.0 + B[i]
    return p


def prices() -> pd.DataFrame:
    days = pd.bdate_range("2016-11-01", "2023-12-29")
    frames = []
    for i, t in enumerate(TICKERS):
        d = days if i != DELISTED else days[days <= pd.Timestamp(DELIST_LAST)]
        close = [price(i, x) for x in d]
        frames.append(
            pd.DataFrame(
                {
                    "date": d,
                    "ticker": t,
                    "close": close,
                    "volume": 1000.0,
                    "value": 50 * E8,
                    "mktcap": MKTCAP,
                    "shares": SHARES,
                    "name": f"합성{i}",
                    "market": "KOSPI",
                }
            )
        )
    late = pd.bdate_range(
        "2023-06-01", "2023-12-29"
    )  # 상장 3년 미만 신규 종목 (유니버스 제외 대상)
    frames.append(
        pd.DataFrame(
            {
                "date": late,
                "ticker": NEW_TICKER,
                "close": 50.0,
                "volume": 1000.0,
                "value": 50 * E8,
                "mktcap": MKTCAP,
                "shares": SHARES,
                "name": "신규",
                "market": "KOSPI",
            }
        )
    )
    return normalize_prices(pd.concat(frames, ignore_index=True))


def listings() -> pd.DataFrame:
    snaps = []
    for snap, members in (
        ("2022-05-31", TICKERS),
        ("2022-08-31", TICKERS),
        ("2023-12-29", [t for i, t in enumerate(TICKERS) if i != DELISTED] + [NEW_TICKER]),
    ):
        for t in members:
            snaps.append(
                {
                    "snapshot_date": pd.Timestamp(snap),
                    "ticker": t,
                    "name": "신규" if t == NEW_TICKER else f"합성{TICKERS.index(t)}",
                    "market": "KOSPI",
                    "list_date": pd.Timestamp("2023-06-01" if t == NEW_TICKER else "2005-01-03"),
                    "sec_group": "주권",
                    "stock_kind": "보통주",
                    "dept": None,
                    "industry": "식료품 제조업",
                    "is_spac": False,
                    "is_reit": False,
                    "is_managed": False,
                    "is_caution": False,
                    "is_halted": False,
                }
            )
    df = pd.DataFrame(snaps)
    for c in ("is_spac", "is_reit", "is_managed", "is_caution", "is_halted"):
        df[c] = df[c].astype("boolean")
    return df


def macro() -> pd.DataFrame:
    d = pd.bdate_range("2012-01-02", "2023-12-29")
    return pd.DataFrame({"date": d, "series_id": "ktb_10y", "value": 3.0, "source": "test"})


def bundle(**overrides) -> HistoryBundle:
    b = HistoryBundle(
        prices=prices(),
        listings=listings(),
        fundamentals=fundamentals(),
        corp_actions=pd.DataFrame(columns=["ticker", "date", "type", "amount", "shares"]),
        disclosures=None,
        macro=macro(),
        delistings=None,
        sources={"test": "synthetic"},
    )
    for k, v in overrides.items():
        setattr(b, k, v)
    return b


def bt_config(**anvil) -> BacktestConfig:
    base = {"rebalance_months": [5, 8], "n_quantiles": 5, "min_per_quantile": 2}
    base.update(anvil)
    return BacktestConfig.model_validate(
        {"start": "2022-05-01", "end": "2022-08-31", "anvil": base}
    )


def expected_quantiles() -> dict[str, int]:
    """점수 순서 T9 > … > T0 → 5분위 (1 = 상위)."""
    order = list(reversed(TICKERS))
    return {t: k // 2 + 1 for k, t in enumerate(order)}


def expected_gross(cohort: int) -> dict[str, float]:
    out = {}
    for i, t in enumerate(TICKERS):
        g = A[i] if cohort == 1 else B[i]
        if i == DELISTED:
            g = (1 + A[i]) * 0.7 - 1 if cohort == 1 else -0.30
        out[t] = g
    return out


# --------------------------------------------------------------------------- 국면 검증용
def regime_macro(vkospi_years: float = 1.0) -> pd.DataFrame:
    """KOSPI 12년(완만한 상승 → 2022-01 급락 → 회복), 국고채·원/달러 12년, VKOSPI 는 최근 `vkospi_years` 년만."""
    d = pd.bdate_range("2011-01-03", "2023-12-29")
    n = len(d)
    i = np.arange(n, dtype="float64")
    k = 2000 + 0.2 * i + 60 * np.sin(2 * np.pi * i / 130)
    crash = (d >= "2022-01-03") & (d < "2022-07-01")
    k = np.where(crash, k * (1 - 0.30 * ((d - pd.Timestamp("2022-01-03")).days / 180)), k)
    k = np.where(d >= "2022-07-01", k * 0.70, k)
    parts = [
        pd.DataFrame({"date": d, "series_id": "kospi", "value": k}),
        pd.DataFrame(
            {"date": d, "series_id": "ktb_3y", "value": 3.0 + 0.5 * np.sin(2 * np.pi * i / 500)}
        ),
        pd.DataFrame(
            {"date": d, "series_id": "ktb_10y", "value": 3.3 + 0.4 * np.sin(2 * np.pi * i / 650)}
        ),
        pd.DataFrame(
            {"date": d, "series_id": "usdkrw", "value": 1200 + 50 * np.sin(2 * np.pi * i / 400)}
        ),
    ]
    vk_d = d[d >= d[-1] - pd.Timedelta(days=int(vkospi_years * 365.25))]
    vi = np.arange(len(vk_d), dtype="float64")
    parts.append(
        pd.DataFrame(
            {"date": vk_d, "series_id": "vkospi", "value": 20 + 4 * np.sin(2 * np.pi * vi / 45)}
        )
    )
    df = pd.concat(parts, ignore_index=True)
    df["source"] = "test"
    return df
