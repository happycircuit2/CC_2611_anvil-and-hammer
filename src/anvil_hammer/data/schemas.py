"""공통 데이터 스키마 (사양서 §3.3).

각 스키마는 필수 컬럼과 논리 타입, 기본키를 정의한다. 어댑터는 원천 응답을 이 형태로
정규화해야 하며, `validate` 가 누락 컬럼·타입·기본키 중복·결측 기본키를 검사한다.
추가 컬럼은 허용한다 (원천별 부가 정보).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import pandas as pd

from anvil_hammer.errors import SchemaError

LogicalType = Literal["date", "str", "int", "float", "bool"]


@dataclass(frozen=True)
class Column:
    name: str
    type: LogicalType
    nullable: bool = True


@dataclass(frozen=True)
class Schema:
    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]


def _c(name: str, type_: LogicalType, nullable: bool = True) -> Column:
    return Column(name, type_, nullable)


PRICES = Schema(
    "prices",
    (
        _c("date", "date", False),
        _c("ticker", "str", False),
        _c("close", "float"),
        _c("volume", "float"),
        _c("value", "float"),  # 거래대금 (원)
        _c("mktcap", "float"),  # 시가총액 (원)
        _c("shares", "float"),
    ),
    ("date", "ticker"),
)

FUNDAMENTALS = Schema(
    "fundamentals",
    (
        _c("ticker", "str", False),
        _c("fiscal_year", "int", False),
        _c("fiscal_q", "int", False),  # 4 = 연간(사업보고서)
        _c("rcept_dt", "date", False),  # 공시 접수일 — 시점 정합성의 기준
        _c("revenue", "float"),
        _c("gross_profit", "float"),
        _c("op_income", "float"),
        _c("net_income", "float"),
        _c("equity", "float"),
        _c("total_assets", "float"),
        _c("total_debt", "float"),
        _c("cash", "float"),
        _c("ocf", "float"),
        _c("capex", "float"),
        _c("dep_amort", "float"),
        _c("interest_expense", "float"),
        _c("dividends_paid", "float"),
        _c("shares_out", "float"),
    ),
    # 정정공시가 같은 기간에 여러 건 있을 수 있으므로 rcept_dt 까지 기본키에 포함
    ("ticker", "fiscal_year", "fiscal_q", "rcept_dt"),
)

CORP_ACTIONS = Schema(
    "corp_actions",
    (
        _c("ticker", "str", False),
        _c("date", "date", False),
        _c("type", "str", False),  # buyback | cancel | issue | split | dividend
        _c("amount", "float"),
        _c("shares", "float"),
    ),
    ("ticker", "date", "type"),
)

MACRO = Schema(
    "macro",
    (
        _c("date", "date", False),
        _c("series_id", "str", False),
        _c("value", "float"),
        _c("source", "str", False),
    ),
    ("date", "series_id"),
)

ETP_MASTER = Schema(
    "etp_master",
    (
        _c("ticker", "str", False),
        _c("name", "str", False),
        _c("type", "str", False),  # ETF | ETN
        _c("underlying", "str"),
        _c("leverage", "int", False),  # +1, +2, -1, -2
        _c("currency_hedged", "bool"),
        _c("expense_ratio", "float"),
        _c("aum", "float"),
        _c("avg_value_20d", "float"),
        _c("tracking_gap", "float"),
    ),
    ("ticker",),
)

# --- P1 에서 추가한 보조 스키마 (§3.3 다섯 스키마는 그대로 두고 덧붙임) -----------------------

LISTINGS = Schema(
    "listings",
    (
        _c("ticker", "str", False),
        _c("name", "str", False),
        _c("market", "str", False),  # KOSPI | KOSDAQ
        _c("list_date", "date"),  # 상장일 (상장 3년 미만 제외 §4.1)
        _c("sec_group", "str"),  # 증권구분: 주권, 리츠, 외국주권 …
        _c("stock_kind", "str"),  # 주식종류: 보통주, 우선주 …
        _c("dept", "str"),  # 소속부: 우량기업부, 관리종목(소속부없음), SPAC(소속부없음) …
        _c("industry", "str"),  # 업종 (원천에 따라 결측 가능)
        _c("is_spac", "bool"),
        _c("is_reit", "bool"),
        _c("is_managed", "bool"),  # 관리종목
        _c("is_caution", "bool"),  # 투자주의환기종목
        _c("is_halted", "bool"),  # 기준일 거래 없음(거래정지 추정)
    ),
    ("ticker",),
)

DISCLOSURES = Schema(
    "disclosures",
    (
        _c("ticker", "str", False),
        _c("rcept_dt", "date", False),
        _c("rcept_no", "str", False),
        _c("category", "str", False),  # buyback | cancel | issue | split | dividend | value_up …
        _c("report_nm", "str", False),
        _c("is_amendment", "bool", False),  # [기재정정] 등
    ),
    ("rcept_no", "category"),
)

SCHEMAS: dict[str, Schema] = {
    s.name: s
    for s in (PRICES, FUNDAMENTALS, CORP_ACTIONS, MACRO, ETP_MASTER, LISTINGS, DISCLOSURES)
}

ALLOWED_VALUES: dict[tuple[str, str], frozenset] = {
    ("corp_actions", "type"): frozenset({"buyback", "cancel", "issue", "split", "dividend"}),
    ("etp_master", "type"): frozenset({"ETF", "ETN"}),
    ("etp_master", "leverage"): frozenset({1, 2, -1, -2}),
    ("fundamentals", "fiscal_q"): frozenset({1, 2, 3, 4}),
}


def _type_ok(series: pd.Series, type_: LogicalType) -> bool:
    s = series.dropna()
    if s.empty:
        return True
    if type_ == "date":
        return pd.api.types.is_datetime64_any_dtype(series) or all(
            isinstance(v, pd.Timestamp) or hasattr(v, "isoformat") for v in s
        )
    if type_ == "str":
        return pd.api.types.is_string_dtype(series) or all(isinstance(v, str) for v in s)
    if type_ == "int":
        return pd.api.types.is_integer_dtype(series)
    if type_ == "float":
        return pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)
    if type_ == "bool":
        return pd.api.types.is_bool_dtype(series)
    raise AssertionError(type_)


def validate(df: pd.DataFrame, schema: Schema) -> None:
    """스키마 위반 시 `SchemaError`. 위반 사항을 한 번에 모아 보고한다."""
    problems: list[str] = []
    missing = [c for c in schema.column_names if c not in df.columns]
    if missing:
        problems.append(f"누락 컬럼 {missing}")
    for col in schema.columns:
        if col.name not in df.columns:
            continue
        series = df[col.name]
        if not col.nullable and series.isna().any():
            problems.append(f"{col.name}: 결측 불가 컬럼에 결측 {int(series.isna().sum())}건")
        if not _type_ok(series, col.type):
            problems.append(f"{col.name}: {col.type} 타입 아님 (dtype={series.dtype})")
        allowed = ALLOWED_VALUES.get((schema.name, col.name))
        if allowed is not None:
            bad = sorted({v for v in series.dropna().unique() if v not in allowed}, key=str)
            if bad:
                problems.append(f"{col.name}: 허용되지 않은 값 {bad}")
    if not missing and df.duplicated(list(schema.primary_key)).any():
        n = int(df.duplicated(list(schema.primary_key)).sum())
        problems.append(f"기본키 {schema.primary_key} 중복 {n}건")
    if problems:
        raise SchemaError(f"[{schema.name}] " + "; ".join(problems))


def empty_frame(schema: Schema) -> pd.DataFrame:
    """스키마 컬럼만 있는 빈 DataFrame (테스트·결측 처리용)."""
    return pd.DataFrame({c: pd.Series(dtype="object") for c in schema.column_names})
