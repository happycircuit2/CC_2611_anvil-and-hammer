"""정성 근거용 DART 어댑터 — 최대주주 지분율 (사양서 §4.6, P5).

`hyslrSttus.json` (최대주주 현황, 사업보고서 기준): corp_code, bsns_year, reprt_code=11011.
응답 항목(개발가이드): nm(성명), relate(관계), stock_knd(주식 종류), trmend_posesn_stock_co(기말 소유 주식수),
trmend_posesn_stock_qota_rt(기말 지분율 %), stlm_dt(결산기준일), rcept_no. 마지막 '계' 행이 특수관계인 합계.

기존 어댑터 패턴을 그대로 따른다: `DartApi.json` 으로 키 마스킹·raw 저장(`hyslr_{corp}_{year}.json`)·재사용,
`DataSource` + `FallbackChain`(DART → 직전 캐시). 모든 원천이 실패하면 호출자는 "—" 로 표시한다.
`SCHEMAS`(§3.3) 레지스트리에는 넣지 않는다 — fetch 단계가 받는 공통 5+2 데이터셋이 아니라 후보 종목에 한해
모루 단계에서 조회하는 보조 자료이기 때문이다.
"""

from __future__ import annotations

import math
import re
from datetime import date
from typing import Any

import pandas as pd

from anvil_hammer.data.base import DataSource
from anvil_hammer.data.common import SourceEnv, add_note, parallel_map, sort_frame, to_number
from anvil_hammer.data.dart import DartApi, DartFatal
from anvil_hammer.data.schemas import Column, Schema
from anvil_hammer.errors import DataSourceError

HOLDERS = Schema(
    "holders",
    (
        Column("ticker", "str", False),
        Column("fiscal_year", "int", False),
        Column("rcept_no", "str", True),
        Column("largest_name", "str", True),
        Column("largest_ratio", "float", True),  # 최대주주 본인 지분율 (%)
        Column("total_ratio", "float", True),  # 최대주주 + 특수관계인 합계 지분율 (%)
    ),
    ("ticker", "fiscal_year"),
)
#: 지분율을 읽을 주식 종류 (보통주 우선, 의결권 있는 주식 표기도 허용)
COMMON_KINDS = ("보통주", "의결권 있는 주식", "의결권있는주식")


_WRAP = re.compile(r"\s*\n\s*")


def _clean_name(raw: Any) -> str:
    """DART 표 셀의 줄바꿈 정리: 한글·괄호 사이 줄바꿈은 붙이고(셀 폭 때문에 끊긴 것), 그 밖은 공백 하나."""

    def join(m: re.Match[str]) -> str:
        a, b = m.string[m.start() - 1 : m.start()], m.string[m.end() : m.end() + 1]
        return "" if (a and not a.isascii()) or (b and not b.isascii()) else " "

    text = _WRAP.sub(join, str(raw).strip())
    return " ".join(text.split())


def latest_business_year(asof: date) -> int:
    """asof 시점에 공시됐을 가능성이 높은 최신 사업연도 (사업보고서 기한 3월 말 → 4월부터 직전 연도)."""
    return asof.year - 1 if asof.month >= 4 else asof.year - 2


def _ratio(item: dict[str, Any]) -> float:
    return float(to_number(pd.Series([item.get("trmend_posesn_stock_qota_rt")])).iloc[0])


def summarize_holders(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """`hyslrSttus` 응답 목록 → 최대주주 본인·합계 지분율 (보통주 기준). 행이 없으면 None."""
    if not items:
        return None
    common = [it for it in items if str(it.get("stock_knd", "")).strip() in COMMON_KINDS]
    pool = common or items
    largest = next(
        (it for it in pool if "본인" in str(it.get("relate", "")) and it.get("nm") != "계"),
        next((it for it in pool if it.get("nm") != "계"), None),
    )
    total = next((it for it in pool if str(it.get("nm", "")).strip() == "계"), None)
    return {
        "rcept_no": str(items[0].get("rcept_no") or ""),
        "largest_name": _clean_name(largest.get("nm")) if largest else None,
        "largest_ratio": _ratio(largest) if largest else math.nan,
        "total_ratio": _ratio(total) if total else math.nan,
    }


def holders_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    cols = HOLDERS.column_names
    df = pd.DataFrame(rows, columns=cols)
    df["fiscal_year"] = df["fiscal_year"].astype("int64")
    for c in ("largest_ratio", "total_ratio"):
        df[c] = df[c].astype("float64")
    for c in ("ticker", "rcept_no", "largest_name"):
        df[c] = df[c].astype("object")
    return sort_frame(df, ["ticker", "fiscal_year"])


class DartHolders(DataSource):
    """종목별 최대주주 지분율 추이 (최근 `years` 개 사업연도). params: `tickers`, `years`."""

    name = "dart"
    dataset = "holders"
    schema = HOLDERS

    def __init__(self, env: SourceEnv):
        self.env = env

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        api = DartApi(self.env)
        codes = api.corp_codes(asof)
        by_ticker = dict(zip(codes["ticker"], codes["corp_code"], strict=True))
        tickers = sorted(set(params.get("tickers") or []))
        years = int(params.get("years", self.env.fetch.holders_years))
        fy0 = latest_business_year(asof)
        plan = [fy0 - k for k in range(years)]
        unmapped = [t for t in tickers if t not in by_ticker]
        tickers = [t for t in tickers if t in by_ticker]

        def one(t: str) -> tuple[list[dict[str, Any]], list[str]]:
            corp, out, bad = by_ticker[t], [], []
            for fy in plan:
                try:
                    obj = api.json(
                        "hyslrSttus.json",
                        {"corp_code": corp, "bsns_year": str(fy), "reprt_code": "11011"},
                        f"hyslr_{corp}_{fy}.json",
                        asof,
                    )
                except DartFatal:
                    raise
                except DataSourceError as exc:
                    bad.append(f"{t} {fy}: {exc.reason}")
                    continue
                got = summarize_holders(obj.get("list") or [])
                if got:
                    out.append({"ticker": t, "fiscal_year": fy, **got})
            return out, bad

        rows: list[dict[str, Any]] = []
        failed: list[str] = []
        for out, bad in parallel_map(one, tickers, self.env.fetch.http.workers):
            rows.extend(out)
            failed.extend(bad)
        if tickers and not rows and failed:
            raise DataSourceError(self.name, f"최대주주 조회 전부 실패 (예: {failed[0]})")
        df = holders_frame(rows)
        add_note(df, f"최대주주 현황 {plan[-1]}~{plan[0]} 사업연도, 종목 {len(tickers)}개")
        if unmapped:
            add_note(df, f"DART 고유번호 없는 종목 {len(unmapped)}개 제외")
        if failed:
            add_note(df, f"호출 실패 {len(failed)}건 (예: {'; '.join(failed[:2])})")
        return df


class CachedHolders(DataSource):
    """직전 호의 holders 캐시 (이력형 — 새 호출이 모두 실패했을 때 대체)."""

    name = "cache"
    dataset = "holders"
    schema = HOLDERS

    def __init__(self, env: SourceEnv):
        self.env = env

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        if self.env.cache is None:
            raise DataSourceError(self.name, "캐시 저장소 없음")
        hit = self.env.cache.latest_before("holders", asof)
        if hit is None:
            raise DataSourceError(self.name, f"{asof} 이전 holders 캐시 없음")
        when, df = hit
        add_note(df, f"직전 캐시({when:%Y-%m-%d}) 재사용")
        return df
