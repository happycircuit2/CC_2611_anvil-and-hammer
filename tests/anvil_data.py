"""모루 테스트용 고정 스냅샷 — 손으로 검산할 수 있게 고른 소수 종목의 재무·시세 (단위: 억 원 × 1e8).

종목 구성 (asof 2026-11-30, n_years 5 → 사업연도 2021~2025, 2020 은 기초 자본용)
- 100000 AAA식품   일반 · 모든 관문 통과 · 정성 검토 완료 · 밸류업 공시 · 자사주 소각
- 200000 BBB전자   일반 · ROE 약 9.5% 로 Q1 탈락 · 주식 수 2.08배 + 무상증자 공시(M2 판정 불가)
- 300000 CCC은행   금융 트랙 · 금융 관문 통과
- 600000 FFF제과   일반 · 감가상각비 결측(오너 어닝 하한) · 순현금 · 무차입 · 관문 통과 · 정성 미완료
- 100005 AAA식품우 우선주 → 제외
- 400000 DDD바이오 상장 3년 미만 → 제외
- 700000 GGG소재   20일 평균 거래대금 5억 → 제외
- 800000 HHH건설   재무 자료 없음 → 제외
- 900000 OO스팩1호 스팩 → 제외
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ASOF = date(2026, 11, 30)
E8 = 1e8
NAN = np.nan

PRICE_DATES = ["2026-11-26", "2026-11-27", "2026-11-30"]
ANCHOR_DATE = "2021-11-30"

#: ticker → (이름, 시장, 업종, 상장일, 시총(억), 주식수, 20일 거래대금(억), 5년 전 시총(억), 5년 전 주식수)
# fmt: off
STOCKS = {
    "100000": ("AAA식품", "KOSPI", "식료품 제조업", "2001-05-01", 3000, 10_000_000, 50, 2000, 9_800_000),
    "100005": ("AAA식품우", "KOSPI", "식료품 제조업", "2001-05-01", 100, 500_000, 20, 80, 500_000),
    "200000": ("BBB전자", "KOSDAQ", "전자부품 제조업", "2010-03-02", 1500, 5_000_000, 30, 1400, 2_400_000),
    "300000": ("CCC은행", "KOSPI", "은행 및 저축기관", "1995-01-03", 5000, 100_000_000, 80, 4000, 100_000_000),
    "400000": ("DDD바이오", "KOSDAQ", "의료용 물질 제조업", "2024-06-03", 800, 4_000_000, 40, NAN, NAN),
    "600000": ("FFF제과", "KOSPI", "식료품 제조업", "1999-07-01", 1000, 2_000_000, 15, 900, 2_000_000),
    "700000": ("GGG소재", "KOSDAQ", "화학물질 제조업", "2005-01-04", 300, 3_000_000, 5, 250, 3_000_000),
    "800000": ("HHH건설", "KOSPI", "종합 건설업", "1990-01-04", 600, 6_000_000, 25, 500, 6_000_000),
    "900000": ("OO스팩1호", "KOSDAQ", "금융 지원 서비스업", "2024-01-02", 100, 10_000_000, 12, NAN, NAN),
}
# fmt: on

YEARS = [2020, 2021, 2022, 2023, 2024, 2025]
FUND_COLS = [
    "revenue",
    "gross_profit",
    "op_income",
    "net_income",
    "equity",
    "total_debt",
    "cash",
    "ocf",
    "capex",
    "dep_amort",
    "interest_expense",
    "dividends_paid",
]


def _series(**cols: list[float]) -> dict[str, list[float]]:
    return cols


#: ticker → 열 → 2020..2025 값 (억 원)
FUNDS: dict[str, dict[str, list[float]]] = {
    "100000": _series(
        revenue=[950, 1000, 1050, 1100, 1150, 1200],
        gross_profit=[380, 400, 420, 440, 460, 480],
        op_income=[190, 200, 210, 220, 230, 260],
        net_income=[140, 150, 160, 170, 180, 200],
        equity=[1000, 1100, 1200, 1300, 1400, 1500],
        total_debt=[300, 300, 300, 300, 300, 300],
        cash=[100, 100, 100, 100, 100, 100],
        ocf=[170, 180, 190, 200, 210, 230],
        capex=[40, 40, 45, 60, 50, 30],
        dep_amort=[50, 50, 50, 50, 50, 50],
        interest_expense=[20, 20, 20, 20, 20, 20],
        dividends_paid=[50, 50, 50, 50, 50, 50],
    ),
    "200000": _series(
        revenue=[2000] * 6,
        gross_profit=[500, 520, 480, 510, 490, 500],
        op_income=[150] * 6,
        net_income=[100] * 6,
        equity=[1000, 1050, 1050, 1060, 1060, 1070],
        total_debt=[200] * 6,
        cash=[100] * 6,
        ocf=[120] * 6,
        capex=[80] * 6,
        dep_amort=[70] * 6,
        interest_expense=[10] * 6,
        dividends_paid=[0] * 6,
    ),
    "300000": _series(
        revenue=[NAN] * 6,
        gross_profit=[NAN] * 6,
        op_income=[1200] * 6,
        net_income=[900] * 6,
        equity=[10000] * 6,
        total_debt=[NAN] * 6,
        cash=[NAN] * 6,
        ocf=[NAN] * 6,
        capex=[NAN] * 6,
        dep_amort=[NAN] * 6,
        interest_expense=[NAN] * 6,
        dividends_paid=[300] * 6,
    ),
    "600000": _series(
        revenue=[800] * 6,
        gross_profit=[300] * 6,
        op_income=[110] * 6,
        net_income=[90, 90, 95, 100, 105, 110],
        equity=[600, 650, 700, 750, 800, 850],
        total_debt=[0] * 6,
        cash=[500] * 6,
        ocf=[100] * 6,
        capex=[20] * 6,
        dep_amort=[NAN] * 6,
        interest_expense=[NAN] * 6,
        dividends_paid=[40] * 6,
    ),
    "100005": _series(**{c: [1.0] * 6 for c in FUND_COLS}),
    "400000": _series(**{c: [1.0] * 6 for c in FUND_COLS}),
    "700000": _series(**{c: [10.0] * 6 for c in FUND_COLS}),
    "900000": _series(**{c: [1.0] * 6 for c in FUND_COLS}),
}


def fundamentals() -> pd.DataFrame:
    rows = []
    for t, cols in FUNDS.items():
        for i, y in enumerate(YEARS):
            row = {"ticker": t, "fiscal_year": y, "fiscal_q": 4}
            row["rcept_dt"] = pd.Timestamp(f"{y + 1}-03-15")
            for c in FUND_COLS:
                v = cols[c][i]
                row[c] = v * E8 if not np.isnan(v) else NAN
            row["total_assets"] = (
                row["equity"] + row["total_debt"] if not np.isnan(row["total_debt"]) else NAN
            )
            row["shares_out"] = NAN
            rows.append(row)
    df = pd.DataFrame(rows)
    # PIT 확인용: (1) 2024년 정정본 — asof 이전 접수라 반영, (2) 2025년 정정본·2026년 사업보고서 — asof 이후라 배제
    amend = df[(df.ticker == "100000") & (df.fiscal_year == 2024)].copy()
    amend["rcept_dt"] = pd.Timestamp("2025-05-02")
    amend["net_income"] = 180 * E8  # 원본과 같은 값 (원본은 아래에서 175 로 바꿈)
    df.loc[(df.ticker == "100000") & (df.fiscal_year == 2024), "net_income"] = 175 * E8
    future = df[(df.ticker == "100000") & (df.fiscal_year == 2025)].copy()
    future["rcept_dt"] = pd.Timestamp("2026-12-15")
    future["net_income"] = 999 * E8
    nxt = future.copy()
    nxt["fiscal_year"] = 2026
    nxt["rcept_dt"] = pd.Timestamp("2027-03-15")
    q3 = df[(df.ticker == "100000") & (df.fiscal_year == 2025)].copy()
    q3["fiscal_year"], q3["fiscal_q"], q3["rcept_dt"] = 2026, 3, pd.Timestamp("2026-11-14")
    df = pd.concat([df, amend, future, nxt, q3], ignore_index=True)
    df["fiscal_year"] = df["fiscal_year"].astype("int64")
    df["fiscal_q"] = df["fiscal_q"].astype("int64")
    return df.sort_values(["ticker", "fiscal_year", "fiscal_q", "rcept_dt"], kind="mergesort")


def prices() -> pd.DataFrame:
    rows = []
    for t, (name, mkt, _ind, _ld, cap, sh, val, acap, ash) in STOCKS.items():
        for d in PRICE_DATES:
            rows.append(
                {
                    "date": pd.Timestamp(d),
                    "ticker": t,
                    "close": cap * E8 / sh,
                    "volume": 1000.0,
                    "value": val * E8,
                    "mktcap": cap * E8,
                    "shares": float(sh),
                    "name": name,
                    "market": mkt,
                    "is_anchor": False,
                }
            )
        if not np.isnan(acap):
            rows.append(
                {
                    "date": pd.Timestamp(ANCHOR_DATE),
                    "ticker": t,
                    "close": acap * E8 / ash,
                    "volume": 1000.0,
                    "value": val * E8,
                    "mktcap": acap * E8,
                    "shares": float(ash),
                    "name": name,
                    "market": mkt,
                    "is_anchor": True,
                }
            )
    return (
        pd.DataFrame(rows).sort_values(["date", "ticker"], kind="mergesort").reset_index(drop=True)
    )


def listings() -> pd.DataFrame:
    rows = []
    for t, (name, mkt, ind, ld, *_rest) in STOCKS.items():
        rows.append(
            {
                "ticker": t,
                "name": name,
                "market": mkt,
                "list_date": pd.Timestamp(ld),
                "sec_group": "주권",
                "stock_kind": "우선주" if t.endswith("5") else "보통주",
                "dept": None,
                "industry": ind,
                "is_spac": "스팩" in name,
                "is_reit": False,
                "is_managed": False,
                "is_caution": False,
                "is_halted": False,
            }
        )
    df = pd.DataFrame(rows)
    for c in ("is_spac", "is_reit", "is_managed", "is_caution", "is_halted"):
        df[c] = df[c].astype("boolean")
    return df


def corp_actions() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ticker": ["100000", "100000", "200000", "100000"],
            "date": pd.to_datetime(["2026-05-01", "2026-04-20", "2025-02-03", "2026-12-10"]),
            "type": ["cancel", "buyback", "split", "cancel"],  # 마지막은 asof 이후 → 배제
            "amount": [NAN, 50 * E8, NAN, NAN],
            "shares": [NAN, 100_000.0, NAN, NAN],
        }
    )


def disclosures() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ticker": ["100000", "600000"],
            "rcept_dt": pd.to_datetime(["2026-06-01", "2026-12-20"]),  # 600000 은 asof 이후
            "rcept_no": ["20260601000001", "20261220000001"],
            "category": ["value_up", "value_up"],
            "report_nm": ["기업가치제고계획(자율공시)", "기업가치제고계획(자율공시)"],
            "is_amendment": [False, False],
        }
    )


def macro() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-11-26", "2026-11-27", "2026-12-04"]),
            "series_id": ["ktb_10y", "ktb_10y", "ktb_10y"],
            "value": [2.9, 3.0, 9.9],  # 12-04 는 asof 이후 → 배제
            "source": ["ecos"] * 3,
        }
    )


def all_data() -> dict[str, pd.DataFrame]:
    return {
        "listings": listings(),
        "prices": prices(),
        "fundamentals": fundamentals(),
        "corp_actions": corp_actions(),
        "disclosures": disclosures(),
        "macro": macro(),
    }


AAA_REVIEW = """ticker: "100000"
reviewed_at: 2026-11-28
circle_of_competence: true
business_summary: "라면·스낵 제조"
moat_type: [brand]
moat_durable_10y: true
pricing_power: medium
management_candor: true
capital_allocation: good
governance_risk: low
value_up_disclosure: true
sell_triggers: ["해자 훼손: 점유율 3년 연속 하락"]
notes: ""
"""

FFF_PARTIAL = """ticker: "600000"
reviewed_at: 2026-11-20
circle_of_competence: true
moat_durable_10y: true
pricing_power: low
"""


def write_project(root: Path, data: dict[str, pd.DataFrame] | None = None) -> None:
    """임시 프로젝트에 P1 캐시(parquet)와 정성 YAML 을 깐다."""
    from anvil_hammer.data.store import ParquetCache

    cache = ParquetCache(root / "data" / "cache")
    for name, df in (data if data is not None else all_data()).items():
        cache.put(name, ASOF, df)
    (root / "qualitative" / "100000.yaml").write_text(AAA_REVIEW, encoding="utf-8")
    (root / "qualitative" / "600000.yaml").write_text(FFF_PARTIAL, encoding="utf-8")
