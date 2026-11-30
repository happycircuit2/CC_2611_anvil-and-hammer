"""망치 테스트용 결정적 합성 데이터 (난수 없음 — 사인·추세식)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer.config import HammerRules, load_config

REPO = Path(__file__).resolve().parents[1]
ASOF = date(2026, 11, 30)


def repo_rules() -> HammerRules:
    return load_config(REPO).hammer_rules


def rules_with(**changes: Any) -> HammerRules:
    """저장소 hammer_rules 를 바탕으로 일부 키만 바꾼 모델 (검증 포함)."""
    data = repo_rules().model_dump(mode="python")
    data.update(changes)
    return HammerRules.model_validate(data)


def bdays(n: int, end: date = ASOF) -> pd.DatetimeIndex:
    return pd.bdate_range(end=pd.Timestamp(end), periods=n)


def month_ends(n: int, end: date = ASOF) -> pd.DatetimeIndex:
    return pd.date_range(end=pd.Timestamp(end), periods=n, freq="ME")


def wave(n: int, base: float, amp: float, period: float, trend: float = 0.0) -> np.ndarray:
    i = np.arange(n, dtype="float64")
    return base + amp * np.sin(2 * math.pi * i / period) + trend * i


def series(index: pd.DatetimeIndex, values: Any, name: str = "") -> pd.Series:
    return pd.Series(np.asarray(values, dtype="float64"), index=index, name=name)


def macro_frame(
    data: Mapping[str, pd.Series], units: Mapping[str, str] | None = None, source: str = "test"
) -> pd.DataFrame:
    """{series_id: 시계열} → macro 스키마 프레임 (date, series_id, value, source, unit)."""
    units = units or {}
    parts = []
    for sid, s in data.items():
        parts.append(
            pd.DataFrame(
                {
                    "date": pd.DatetimeIndex(s.index),
                    "series_id": sid,
                    "value": s.to_numpy(dtype="float64"),
                    "source": source,
                    "unit": units.get(sid, ""),
                }
            )
        )
    if not parts:
        return pd.DataFrame(columns=["date", "series_id", "value", "source", "unit"])
    return pd.concat(parts, ignore_index=True)


def full_macro(asof: date = ASOF) -> pd.DataFrame:
    """설정 지표 대부분을 채운 11년치 합성 macro (pykrx·수동 지표는 결측 — 실제 환경과 같게)."""
    nd, nm, nq = 260 * 11, 12 * 11, 4 * 11
    d, m = bdays(nd, asof), month_ends(nm, asof)
    q = pd.date_range(end=pd.Timestamp(asof), periods=nq, freq="QE")
    kospi_idx = bdays(260, asof)
    k = wave(260, 2500, 150, 90, 1.5)
    data = {
        "bok_base_rate": series(d, np.round(wave(nd, 2.5, 0.75, 700), 2)),
        "fed_funds": series(m, wave(nm, 3.0, 1.5, 48)),
        "ktb_3y": series(d, wave(nd, 3.0, 0.6, 500)),
        "ktb_10y": series(d, wave(nd, 3.3, 0.5, 650, 0.0001)),
        "usdkrw": series(d, wave(nd, 1250, 80, 400, 0.04)),
        "dxy": series(d, wave(nd, 115, 6, 520)),
        "jpykrw": series(d, wave(nd, 1000, 60, 330, -0.05)),
        "current_account_12m": series(m, wave(nm, 80000, 30000, 30, 300)),
        "fx_reserves": series(m, wave(nm, 4.1e8, 1.5e7, 40, 2e5)),
        "exports_yoy": series(m, wave(nm, 5, 12, 26)),
        "semis_exports_yoy": series(m, wave(nm, 10, 30, 22)),
        "copper": series(m, wave(nm, 8000, 1500, 36, 15)),
        "kr_cpi_yoy": series(m, wave(nm, 2.2, 1.2, 40)),
        "us_cpi_yoy": series(m, wave(nm, 3.0, 2.0, 50)),
        "wti": series(d, wave(nd, 70, 15, 300)),
        "household_credit_yoy": series(q, wave(nq, 5, 3, 14)),
        "m2_yoy": series(m, wave(nm, 6.5, 2.5, 33)),
        "kospi": series(kospi_idx, k),
        "kospi_200dma_gap": series(
            kospi_idx, (k / pd.Series(k).rolling(200, min_periods=200).mean().to_numpy() - 1) * 100
        ).dropna(),
        "vkospi": series(kospi_idx, wave(260, 20, 5, 45)),
        "leveraged_etf_value_share": series(kospi_idx[-20:], wave(20, 30, 3, 7)),
    }
    units = {
        "bok_base_rate": "%",
        "fed_funds": "%",
        "ktb_3y": "%",
        "ktb_10y": "%",
        "exports_yoy": "%",
        "semis_exports_yoy": "%",
        "kr_cpi_yoy": "%",
        "us_cpi_yoy": "%",
        "household_credit_yoy": "%",
        "m2_yoy": "%",
        "kospi_200dma_gap": "%",
        "leveraged_etf_value_share": "%",
        "usdkrw": "KRW/USD",
        "kospi": "pt",
        "vkospi": "pt",
    }
    return macro_frame(data, units)


def etp_row(
    ticker: str,
    name: str,
    underlying: str | None,
    leverage: int = 1,
    aum: float = 1e12,
    value: float = 1e11,
    gap: float = -0.002,
    type_: str = "ETF",
    expense: float = float("nan"),
    issuer: str | None = None,
) -> dict[str, Any]:
    return {
        "ticker": ticker,
        "name": name,
        "type": type_,
        "underlying": underlying,
        "leverage": leverage,
        "currency_hedged": None,
        "expense_ratio": expense,
        "aum": aum,
        "avg_value_20d": value,
        "tracking_gap": gap,
        "close": 10000.0,
        "issuer": issuer,
    }


def etp_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    df["leverage"] = df["leverage"].astype("int64")
    df["currency_hedged"] = pd.array(df["currency_hedged"].tolist(), dtype="boolean")
    for c in ("expense_ratio", "aum", "avg_value_20d", "tracking_gap", "close"):
        df[c] = df[c].astype("float64")
    return df


def sample_etp() -> pd.DataFrame:
    return etp_frame(
        [
            etp_row("100001", "KODEX 200", "코스피 200", aum=2e13, value=2e12),
            etp_row("100002", "TIGER 200", "코스피 200", aum=8e12, value=9e11),
            etp_row(
                "100003", "KODEX 200타겟위클리커버드콜", "코스피 200 타겟 15% 위클리 커버드콜 지수"
            ),
            etp_row("100004", "KODEX 인버스", "코스피 200 선물지수", leverage=-1, value=1.3e12),
            etp_row("100005", "KODEX 레버리지", "코스피 200", leverage=2, value=1.5e12),
            etp_row(
                "100006", "KODEX 200선물인버스2X", "코스피 200 선물지수", leverage=-2, value=1.2e12
            ),
            etp_row("100007", "소형 200", "코스피 200", aum=4.9e10),
            etp_row("200001", "KODEX 미국달러선물", "미국달러선물지수", aum=6.1e10, value=1.16e9),
            etp_row(
                "200002", "KODEX 미국달러선물인버스", "미국달러선물지수", leverage=-1, value=2.6e8
            ),
            etp_row(
                "300001",
                "신한 인버스 WTI원유 선물 ETN",
                "S&P GSCI Crude Oil Index ER",
                leverage=-1,
                type_="ETN",
                issuer="신한",
            ),
            etp_row("400001", "TIGER 미국S&P500", "S&P 500", gap=0.0187),
        ]
    )
