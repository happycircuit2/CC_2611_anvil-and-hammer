"""데이터셋별 `FallbackChain` 구성 (사양서 §3.1).

원천 우선순위는 `DEFAULT_PRIORITY` 이고, `settings.yaml` 의 `fetch.priority.{dataset}` 로 순서를 바꾸거나
원천을 뺄 수 있다 (KRX 접근 정책이 바뀌면 설정만 고치면 됨).

macro 는 원천마다 제공하는 지표가 달라 **지표 그룹별 체인**으로 나눈다:
ECOS 지표 / FRED 지표 / KRX 지수(KOSPI·200일선·VKOSPI) / KRX ETF 비중 / KRX 투자자 수급 /
KRX 지수 PER·PBR / 수동 CSV. 그룹은 `hammer_rules.yaml` 의 `source` 로 정한다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from anvil_hammer.config import AppConfig, HammerRules
from anvil_hammer.data import dart, ecos, fred, krx, manual
from anvil_hammer.data.base import DataSource, FallbackChain
from anvil_hammer.data.common import SourceEnv, add_note
from anvil_hammer.data.schemas import SCHEMAS
from anvil_hammer.data.store import ParquetCache, RawStore
from anvil_hammer.errors import ConfigError, DataSourceError

Factory = Callable[[SourceEnv], DataSource]

#: 데이터셋 → 날짜 열 (직전 캐시 대체 시 asof 이후 행을 버리는 데 쓴다)
DATE_COLUMN = {
    "fundamentals": "rcept_dt",
    "corp_actions": "date",
    "disclosures": "rcept_dt",
    "macro": "date",
}


class CachedSnapshot(DataSource):
    """직전 호의 parquet 캐시를 대체 원천으로 쓴다 (재무·공시처럼 이력이 누적되는 데이터만).

    asof 이후 날짜 행은 버리므로 시점 정합성은 유지되고, 최근 공시가 빠질 수 있다는 점만 메모로 남긴다.
    """

    name = "cache"

    def __init__(self, env: SourceEnv, dataset: str):
        self.env = env
        self.dataset = dataset
        self.schema = SCHEMAS[dataset]

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        if self.env.cache is None:
            raise DataSourceError(self.name, "캐시 저장소 없음")
        hit = self.env.cache.latest_before(self.dataset, asof)
        if hit is None:
            raise DataSourceError(self.name, f"{asof} 이전 {self.dataset} 캐시 없음")
        when, df = hit
        col = DATE_COLUMN[self.dataset]
        df = df[pd.to_datetime(df[col]) <= pd.Timestamp(asof)].reset_index(drop=True)
        add_note(df, f"직전 캐시({when:%Y-%m-%d}) 재사용 — 그 뒤 공시는 빠져 있음")
        return df


def _cached(dataset: str) -> Factory:
    return lambda env: CachedSnapshot(env, dataset)


SOURCES: dict[str, dict[str, Factory]] = {
    "listings": {"krx_openapi": krx.KrxOpenApiListings, "fdr_cache": krx.FdrCacheListings},
    "prices": {
        "krx_openapi": krx.KrxOpenApiPrices,
        "fdr_cache": krx.FdrCachePrices,
        "pykrx": krx.PykrxPrices,
    },
    "etp_master": {"krx_openapi": krx.KrxOpenApiEtp, "naver_etf": krx.NaverEtfSnapshot},
    "fundamentals": {"dart": dart.DartFundamentals, "cache": _cached("fundamentals")},
    "corp_actions": {"dart": dart.DartCorpActions, "cache": _cached("corp_actions")},
    "disclosures": {"dart": dart.DartDisclosures, "cache": _cached("disclosures")},
}
DEFAULT_PRIORITY: dict[str, list[str]] = {k: list(v) for k, v in SOURCES.items()}

#: macro 지표 그룹: 이름 → (원천 팩토리 우선순위, 이 그룹이 맡는 지표 id 판정)
MACRO_SOURCES: dict[str, dict[str, Factory]] = {
    "ecos": {"ecos": ecos.EcosMacro},
    "fred": {"fred": fred.FredMacro, "fred_csv": fred.FredCsvMacro},
    "krx_index": {"krx_openapi": krx.KrxOpenApiIndexMacro, "fdr": krx.FdrIndexMacro},
    "krx_etf": {"krx_openapi": krx.KrxOpenApiEtfShareMacro},
    "krx_flows": {"pykrx": krx.PykrxFlowsMacro},
    "krx_valuation": {"pykrx": krx.PykrxValuationMacro},
    "manual": {"manual": manual.ManualCsvMacro},
}
KRX_GROUP = {
    **dict.fromkeys(krx.KRX_INDEX_SERIES, "krx_index"),
    **dict.fromkeys(krx.KRX_ETF_SERIES, "krx_etf"),
    **dict.fromkeys(krx.KRX_FLOW_SERIES, "krx_flows"),
    **dict.fromkeys(krx.KRX_VALUATION_SERIES, "krx_valuation"),
}
#: 설정 지표에는 없지만 함께 받아 두는 보조 시리즈 (P3 추세 판정용)
EXTRA_SERIES = {"krx_index": ["kospi"]}


def _ordered(
    dataset: str, available: Mapping[str, Factory], priority: Mapping[str, Sequence[str]]
) -> list[str]:
    names = list(priority.get(dataset) or available)
    unknown = [n for n in names if n not in available]
    if unknown:
        raise ConfigError(
            f"fetch.priority.{dataset}: 알 수 없는 원천 {unknown} (가능: {sorted(available)})"
        )
    return names


def build_chain(
    dataset: str, env: SourceEnv, priority: Mapping[str, Sequence[str]] | None = None
) -> FallbackChain:
    available = SOURCES[dataset]
    names = _ordered(dataset, available, priority or {})
    return FallbackChain(dataset, [available[n](env) for n in names])


@dataclass
class MacroGroup:
    name: str
    chain: FallbackChain | None
    series: list[str]
    defs: dict[str, str | None] = field(default_factory=dict)  # 지표 id → 원천 시리즈 코드
    skipped: str = ""  # chain 이 없을 때 이유


def macro_groups(
    env: SourceEnv, rules: HammerRules, priority: Mapping[str, Sequence[str]] | None = None
) -> list[MacroGroup]:
    """hammer_rules 지표를 원천 그룹으로 나눠 그룹별 체인을 만든다 (그룹 이름 순 — 결정성)."""
    members: dict[str, dict[str, str | None]] = {g: {} for g in MACRO_SOURCES}
    unknown: dict[str, str | None] = {}
    for block in rules.indicators.values():
        for d in block:
            if d.source is None or d.source == "dart":
                continue  # 파생 지표는 P3 에서 계산, dart 매크로 지표는 아직 없음
            group = KRX_GROUP.get(d.id) if d.source == "krx" else d.source
            members.get(group or "", unknown)[d.id] = d.series
    for g, extra in EXTRA_SERIES.items():
        if members[g]:
            for sid in extra:
                members[g].setdefault(sid, None)
    allowed = list((priority or {}).get("macro") or [])
    known = {n for g in MACRO_SOURCES.values() for n in g}
    if set(allowed) - known:
        raise ConfigError(
            f"fetch.priority.macro: 알 수 없는 원천 {sorted(set(allowed) - known)} (가능: {sorted(known)})"
        )
    out: list[MacroGroup] = []
    for g in sorted(members):
        if not members[g]:
            continue
        names = [n for n in MACRO_SOURCES[g] if not allowed or n in allowed]
        if allowed:
            names.sort(key=allowed.index)
        series = sorted(members[g])
        if not names:
            out.append(MacroGroup(g, None, series, members[g], "fetch.priority.macro 에서 제외됨"))
            continue
        chain = FallbackChain("macro", [MACRO_SOURCES[g][n](env) for n in names])
        out.append(MacroGroup(g, chain, series, members[g]))
    if unknown:
        out.append(MacroGroup("unmapped", None, sorted(unknown), unknown, "구현된 원천 없음"))
    return out


def build_env(config: AppConfig, **overrides: Any) -> SourceEnv:
    s = config.settings
    kw: dict[str, Any] = {
        "raw": RawStore(config.path(s.paths.raw)),
        "cache": ParquetCache(config.path(s.paths.cache)),
        "fetch": s.fetch,
        "manual_dir": config.path(s.paths.manual),
        "key_env": dict(s.api_keys_env),
    }
    kw.update(overrides)
    return SourceEnv(**kw)
