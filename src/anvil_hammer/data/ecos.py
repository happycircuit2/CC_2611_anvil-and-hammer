"""한국은행 ECOS 어댑터 — `config/hammer_rules.yaml` 의 `source: ecos` 지표 (사양서 §3.1, §5.2).

API: `https://ecos.bok.or.kr/api/StatisticSearch/{KEY}/json/kr/{시작건}/{종료건}/{통계표}/{주기}/{시작}/{종료}/{항목1}`
- 키가 **URL 경로**에 들어간다 → 로그·예외는 `http.redact` 로 가리고, raw 파일 이름은 지표 id 만 쓴다.
- 응답: `{"StatisticSearch": {"list_total_count": n, "row": [{"TIME", "DATA_VALUE", "UNIT_NAME", ...}]}}`
  자료 없음: `{"RESULT": {"CODE": "INFO-200"}}`, 키 오류: `INFO-100`.
- 주기별 시점 형식: D=YYYYMMDD, M=YYYYMM, Q=YYYYQn, A=YYYY.
  (ECOS 개발 가이드 https://ecos.bok.or.kr/api/#/DevGuide/StatisticalCodeSearch, 2026-11-30 실제 호출로 확인)

통계코드 매핑 (2026-11-30 `StatisticTableList`·`StatisticItemList` 로 확정)
| 지표 id | 통계표 | 주기 | 항목 | 변환 |
|---|---|---|---|---|
| bok_base_rate | 722Y001 한국은행 기준금리 및 여수신금리 | D | 0101000 기준금리 | 수준 |
| ktb_3y / ktb_10y | 817Y002 시장금리(일별) | D | 010200000 / 010210000 | 수준 |
| usdkrw / jpykrw | 731Y001 주요국 통화의 대원화환율 | D | 0000001 / 0000002(100엔) | 수준 |
| current_account_12m | 301Y013 국제수지 | M | 000000 경상수지 | 12개월 합 |
| fx_reserves | 732Y001 외환보유액 | M | 99 합계 | 수준 |
| exports_yoy | 901Y092 성질별 수출입 | M | E100 수출금액 합계 | YoY |
| semis_exports_yoy | 403Y001 수출금액지수 | M | 3091AA 반도체 | YoY |
| kr_cpi_yoy | 901Y009 소비자물가지수 | M | 0 총지수 | YoY |
| household_credit_yoy | 151Y001 가계신용(업권별, 분기) | Q | 1000000 가계신용 | YoY |
| m2_yoy | 161Y006 M2 상품별 구성내역(평잔, 원계열) | M | BBHA00 M2 | YoY |

`hammer_rules.yaml` 지표의 `series` 에 "통계표/주기/항목[/항목2]" 를 적으면 위 표를 덮어쓴다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd

from anvil_hammer.data import macro_utils as mu
from anvil_hammer.data.base import DataSource
from anvil_hammer.data.common import SourceEnv, add_note, raw_cached, to_number, years_before
from anvil_hammer.data.schemas import MACRO
from anvil_hammer.errors import DataSourceError

ECOS_BASE = "https://ecos.bok.or.kr/api/StatisticSearch"
PAGE = 100_000


@dataclass(frozen=True)
class EcosSeries:
    stat_code: str
    cycle: str  # D | M | Q | A
    items: tuple[str, ...]
    transform: str = "level"  # level | yoy | sum12
    unit: str = ""
    label: str = ""

    @classmethod
    def parse(cls, spec: str, transform: str, unit: str = "") -> EcosSeries:
        parts = [p.strip() for p in spec.split("/") if p.strip()]
        if len(parts) < 3:
            raise ValueError(f"ECOS series 형식은 '통계표/주기/항목[/항목2]': {spec!r}")
        return cls(parts[0], parts[1].upper(), tuple(parts[2:]), transform, unit)


ECOS_SERIES: dict[str, EcosSeries] = {
    "bok_base_rate": EcosSeries("722Y001", "D", ("0101000",), "level", "%", "한국은행 기준금리"),
    "ktb_3y": EcosSeries("817Y002", "D", ("010200000",), "level", "%", "국고채(3년)"),
    "ktb_10y": EcosSeries("817Y002", "D", ("010210000",), "level", "%", "국고채(10년)"),
    "usdkrw": EcosSeries(
        "731Y001", "D", ("0000001",), "level", "KRW/USD", "원/미국달러(매매기준율)"
    ),
    "jpykrw": EcosSeries("731Y001", "D", ("0000002",), "level", "KRW/100JPY", "원/일본엔(100엔)"),
    "current_account_12m": EcosSeries(
        "301Y013", "M", ("000000",), "sum12", "USD mn", "경상수지 12개월 합"
    ),
    "fx_reserves": EcosSeries("732Y001", "M", ("99",), "level", "USD th", "외환보유액 합계"),
    "exports_yoy": EcosSeries("901Y092", "M", ("E100",), "yoy", "%", "수출금액 합계 YoY"),
    "semis_exports_yoy": EcosSeries(
        "403Y001", "M", ("3091AA",), "yoy", "%", "수출금액지수(반도체) YoY"
    ),
    "kr_cpi_yoy": EcosSeries("901Y009", "M", ("0",), "yoy", "%", "소비자물가지수 총지수 YoY"),
    "household_credit_yoy": EcosSeries("151Y001", "Q", ("1000000",), "yoy", "%", "가계신용 YoY"),
    "m2_yoy": EcosSeries("161Y006", "M", ("BBHA00",), "yoy", "%", "M2(평잔, 원계열) YoY"),
}


def _transform_for(series_id: str) -> str:
    if series_id.endswith("_yoy"):
        return "yoy"
    if series_id.endswith("_12m"):
        return "sum12"
    return "level"


def resolve(series_id: str, override: str | None) -> EcosSeries:
    if override:
        base = ECOS_SERIES.get(series_id)
        return EcosSeries.parse(override, _transform_for(series_id), base.unit if base else "")
    if series_id not in ECOS_SERIES:
        raise KeyError(series_id)
    return ECOS_SERIES[series_id]


def _fmt(d: date, cycle: str) -> str:
    if cycle == "D":
        return f"{d:%Y%m%d}"
    if cycle == "M":
        return f"{d:%Y%m}"
    if cycle == "Q":
        return f"{d.year}Q{(d.month - 1) // 3 + 1}"
    return f"{d.year}"


def parse_time(values: pd.Series, cycle: str) -> pd.Series:
    """ECOS TIME 문자열 → 기간 말일 Timestamp."""
    v = values.astype(str).str.strip()
    if cycle == "D":
        return pd.to_datetime(v, format="%Y%m%d")
    if cycle == "M":
        return mu.period_end(pd.to_datetime(v, format="%Y%m"), "M")
    if cycle == "Q":
        p = pd.PeriodIndex([s.replace("Q", "-Q") for s in v], freq="Q")
        return pd.Series(p.to_timestamp(how="end").normalize(), index=values.index)
    return mu.period_end(pd.to_datetime(v, format="%Y"), "A")


class EcosMacro(DataSource):
    name = "ecos"
    dataset = "macro"
    schema = MACRO

    def __init__(self, env: SourceEnv):
        self.env = env

    def _call(
        self, series_id: str, spec: EcosSeries, start: date, asof: date
    ) -> list[dict[str, Any]]:
        """한 지표의 모든 행. 키는 raw 에 없을 때만 읽는다 (저장된 raw 로 키 없이 재현 가능)."""
        items = "/".join(spec.items)
        rows: list[dict[str, Any]] = []
        first = 1
        while True:
            last = first + PAGE - 1
            tail = (
                f"json/kr/{first}/{last}/{spec.stat_code}/{spec.cycle}/"
                f"{_fmt(start, spec.cycle)}/{_fmt(asof, spec.cycle)}/{items}"
            )
            label = f"{series_id} ({spec.stat_code}/{spec.cycle}/{items}) {first}-{last}"

            def call(tail: str = tail, label: str = label) -> bytes:
                key = self.env.api_key("ecos")
                client = self.env.client("ecos", secrets=[key])
                obj, raw = client.get_json(f"{ECOS_BASE}/{key}/{tail}", label=label)
                self._check(obj, label)
                return raw

            name = f"{series_id}.json" if first == 1 else f"{series_id}_p{first}.json"
            obj = json.loads(raw_cached(self.env, self.name, asof, name, call))
            self._check(obj, label)
            block = obj.get("StatisticSearch")
            if not block:  # INFO-200: 자료 없음
                return rows
            rows.extend(block.get("row", []))
            total = int(block.get("list_total_count", len(rows)))
            if len(rows) >= total:
                return rows
            first = last + 1

    def _check(self, obj: Any, label: str) -> None:
        if not isinstance(obj, dict):
            raise DataSourceError(self.name, f"{label}: 예상과 다른 응답")
        if "StatisticSearch" in obj:
            return
        result = obj.get("RESULT") or {}
        code = str(result.get("CODE", ""))
        if code == "INFO-200":  # 해당하는 데이터가 없습니다
            return
        raise DataSourceError(self.name, f"{label}: {code} {result.get('MESSAGE', '')}".strip())

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        overrides: dict[str, str | None] = params.get("defs") or {}
        wanted = list(params.get("series") or ECOS_SERIES)
        start = years_before(asof, self.env.fetch.macro_history_years + 1)
        parts: list[pd.DataFrame] = []
        failed: list[str] = []
        for sid in sorted(wanted):
            try:
                spec = resolve(sid, overrides.get(sid))
            except (KeyError, ValueError) as exc:
                failed.append(f"{sid}: 매핑 없음 ({exc})")
                continue
            try:
                rows = self._call(sid, spec, start, asof)
            except DataSourceError as exc:
                if "INFO-100" in exc.reason:  # 인증키 오류 → 나머지도 모두 실패하므로 중단
                    raise
                failed.append(f"{sid}: {exc.reason}")
                continue
            if not rows:
                failed.append(f"{sid}: 자료 없음")
                continue
            try:
                raw = pd.DataFrame(rows)
                s = pd.Series(
                    to_number(raw["DATA_VALUE"]).to_numpy(),
                    index=parse_time(raw["TIME"], spec.cycle).to_numpy(),
                )
                s = s[~s.index.duplicated(keep="last")].sort_index()
                s = mu.transform(s, spec.transform, spec.cycle)
            except (KeyError, ValueError, TypeError) as exc:
                failed.append(f"{sid}: 형식 오류 {type(exc).__name__}: {exc}")
                continue
            parts.append(mu.series_frame(s, sid, self.name, spec.unit, asof))
        if not parts:
            raise DataSourceError(self.name, "모든 지표 실패: " + "; ".join(failed))
        df = mu.frame(r for p in parts for r in p.itertuples(index=False, name=None))
        for f in failed:
            add_note(df, f)
        df.attrs["missing_series"] = sorted(f.split(":")[0] for f in failed)
        return df
