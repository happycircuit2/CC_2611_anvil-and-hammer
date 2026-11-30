"""DataSource 인터페이스와 대체 원천 체인 (사양서 §3.1).

규칙
- 모든 원천은 `DataSource` 를 구현한다: `fetch(asof, **params) -> DataFrame`, `schema_check(df)`.
- 1순위 원천이 실패하면 `FallbackChain` 이 다음 원천으로 넘어간다.
- 어떤 원천에서 왔는지, 앞선 원천이 왜 실패했는지를 `FetchResult.provenance` 에 남긴다
  (보고서의 "데이터 출처·기준일" 표기에 쓰인다).
- 모든 원천이 실패하면 `DataUnavailable` — 보고서는 해당 항목을 "데이터 결측"으로 표시한다.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from anvil_hammer.data.schemas import Schema, validate
from anvil_hammer.errors import (
    DataSourceError,
    DataUnavailable,
    MissingCredentialError,
    SchemaError,
)

log = logging.getLogger(__name__)


class DataSource(ABC):
    """단일 데이터 원천 어댑터.

    하위 클래스는 `name`, `dataset`, `schema` 를 정하고 `_fetch` 를 구현한다.
    네트워크·인증·응답 형식 오류는 `DataSourceError` 로 바꿔 던져야 한다.
    """

    #: 원천 이름 (예: "dart", "krx_openapi", "pykrx"). raw 저장 경로에 쓰인다.
    name: str
    #: 공통 스키마 이름 (예: "prices", "fundamentals")
    dataset: str
    #: §3.3 공통 스키마. `schema_check` 가 이것으로 검증한다.
    schema: Schema

    @abstractmethod
    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        """원천을 호출해 공통 스키마로 정규화한 DataFrame 을 돌려준다."""

    def fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        df = self._fetch(asof, **params)
        self.schema_check(df)
        return df

    def schema_check(self, df: pd.DataFrame) -> None:
        validate(df, self.schema)


@dataclass(frozen=True)
class Attempt:
    source: str
    ok: bool
    reason: str = ""


@dataclass(frozen=True)
class FetchResult:
    dataset: str
    asof: date
    source: str
    data: pd.DataFrame
    provenance: tuple[Attempt, ...] = field(default_factory=tuple)

    @property
    def used_fallback(self) -> bool:
        return any(not a.ok for a in self.provenance)


class FallbackChain:
    """같은 데이터셋을 제공하는 원천들을 우선순위대로 묶는다."""

    def __init__(self, dataset: str, sources: Sequence[DataSource]):
        if not sources:
            raise ValueError("FallbackChain 에는 원천이 하나 이상 필요하다")
        mismatched = [s.name for s in sources if s.dataset != dataset]
        if mismatched:
            raise ValueError(f"{dataset} 체인에 다른 데이터셋 원천이 섞임: {mismatched}")
        self.dataset = dataset
        self.sources = list(sources)

    def fetch(self, asof: date, **params: Any) -> FetchResult:
        attempts: list[Attempt] = []
        for src in self.sources:
            try:
                df = src.fetch(asof, **params)
            except (DataSourceError, SchemaError, MissingCredentialError) as exc:
                reason = f"{type(exc).__name__}: {exc}"
                log.warning("%s: %s 실패 → 다음 원천 시도 (%s)", self.dataset, src.name, reason)
                attempts.append(Attempt(src.name, False, reason))
                continue
            attempts.append(Attempt(src.name, True))
            return FetchResult(self.dataset, asof, src.name, df, tuple(attempts))
        raise DataUnavailable(self.dataset, [(a.source, a.reason) for a in attempts])
