"""백테스트·사후 검증 설정 (`config/backtest.yaml`, 사양서 §10.3, docs/backtest.md).

메인 파이프라인 설정(`AppConfig`)과 분리된 선택 모듈 설정이다. 파일이 없으면 기본값을 쓴다.
다른 설정과 같은 규칙: pydantic v2, 알 수 없는 키 거부(`extra="forbid"`), 불변(`frozen=True`).

과최적화 방지(§10.3): 보고서에는 **기본값(baseline)** 결과만 싣는다. `anvil.sweep.variants` 는 미리 정한 소수의
대안 설정이며 결과는 별도 표(`anvil_param_sweep.csv`)로만 남긴다. 탐색 범위는 docs/backtest.md 에 문서화한다.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from anvil_hammer.config import AnvilWeights, _build, _Strict


class DelistingRules(_Strict):
    """상장폐지 종목의 마지막 관측 이후 수익률 가정 (생존 편향 방지, §3.2).

    `reasons` 는 폐지 사유 문자열(부분 일치, 정의 순서대로 먼저 맞는 것) → 추가 수익률.
    사유가 없거나 맞는 키가 없으면 `default_return` (실적 악화 폐지를 가정한 보수적 값).
    """

    default_return: float = Field(-0.30, ge=-1.0, le=0.0)
    reasons: dict[str, float] = {"피흡수합병": 0.0, "합병": 0.0, "지주회사": 0.0, "이전상장": 0.0}

    @field_validator("reasons")
    @classmethod
    def _range(cls, v: dict[str, float]) -> dict[str, float]:
        bad = {k: x for k, x in v.items() if not -1.0 <= x <= 1.0}
        if bad:
            raise ValueError(f"폐지 사유별 수익률은 −1~1 범위여야 한다: {bad}")
        return v


class BacktestCosts(_Strict):
    """편도 비용(비율). `commission` 이 null 이면 settings.costs.commission.

    `sell_tax` 가 null 이면 `config/tax.yaml` 의 증권거래세율, 그것도 null 이면 미반영(manifest 에 기록).
    """

    commission: float | None = Field(None, ge=0, le=0.05)
    slippage: float = Field(0.001, ge=0, le=0.05)
    sell_tax: dict[Literal["kospi", "kosdaq"], float | None] = {"kospi": None, "kosdaq": None}


class SweepVariant(_Strict):
    """기본값 대비 바꾸는 항목만 적는다 (점수 집계에만 영향 — 지표·관문은 그대로)."""

    description: str = ""
    weights: AnvilWeights | None = None
    sector_neutral: bool | None = None


class SweepConfig(_Strict):
    enabled: bool = True
    variants: dict[str, SweepVariant] = {
        "quality_heavy": SweepVariant(
            description="질 0.50 · 현금 0.15 · 안전 0.10 · 경영 0.10 · 가치 0.15",
            weights=AnvilWeights(quality=0.50, cash=0.15, safety=0.10, steward=0.10, value=0.15),
        ),
        "value_heavy": SweepVariant(
            description="질 0.20 · 현금 0.15 · 안전 0.10 · 경영 0.15 · 가치 0.40",
            weights=AnvilWeights(quality=0.20, cash=0.15, safety=0.10, steward=0.15, value=0.40),
        ),
        "equal_weights": SweepVariant(
            description="다섯 그룹 동일 가중 0.20",
            weights=AnvilWeights(quality=0.2, cash=0.2, safety=0.2, steward=0.2, value=0.2),
        ),
        "no_sector_neutral": SweepVariant(
            description="업종 중립 끔 (트랙 전체 백분위)", sector_neutral=False
        ),
    }

    @field_validator("variants")
    @classmethod
    def _names(cls, v: dict[str, SweepVariant]) -> dict[str, SweepVariant]:
        if "baseline" in v:
            raise ValueError("'baseline' 은 기본값 결과의 예약 이름이다")
        return v


class AnvilBacktestConfig(_Strict):
    #: 리밸런싱 기준일의 월 — 기본은 전면 재심사 호(4·6·9·12월호)의 기준일 월(3·5·8·11월 말)
    rebalance_months: list[int] = [3, 5, 8, 11]
    horizon_months: int = Field(12, ge=1, le=36)
    n_quantiles: int = Field(5, ge=2, le=10)
    #: 분위당 최소 종목 수 — 미달 기준일은 표본에서 빼고 사유를 남긴다
    min_per_quantile: int = Field(3, ge=1)
    #: universe = 유니버스 전체의 비관문(ungated) 점수로 분위, gate_pass = 관문 통과 종목만
    score_basis: Literal["universe", "gate_pass"] = "universe"
    #: 청산일 가격이 이만큼(달력일) 넘게 오래되면 청산 가격 없음
    exit_tolerance_days: int = Field(10, ge=0, le=31)
    #: asof−k년 기준점(M1·M2)을 찾을 때 허용하는 거리
    anchor_tolerance_days: int = Field(25, ge=0, le=60)
    delisting: DelistingRules = DelistingRules()
    costs: BacktestCosts = BacktestCosts()
    #: Newey-West 지연 수. null = 겹치는 기간 수(horizon / 리밸런싱 간격 − 1)
    newey_west_lags: int | None = Field(None, ge=0)
    sweep: SweepConfig = SweepConfig()

    @field_validator("rebalance_months")
    @classmethod
    def _months(cls, v: list[int]) -> list[int]:
        if not v or any(m < 1 or m > 12 for m in v) or len(set(v)) != len(v):
            raise ValueError("rebalance_months 는 1~12 의 서로 다른 월 목록이어야 한다")
        return sorted(v)


class RegimeBacktestConfig(_Strict):
    horizons_months: list[int] = [1, 3, 6]
    #: 이후 최대 낙폭이 이 값 이상(−10% 이하)이면 '낙폭 발생'으로 센다
    drawdown_threshold: float = Field(0.10, gt=0, lt=1)
    #: 이 값 미만 coverage 또는 이력 부족 지표가 있는 달은 '이력 충분' 부분집합에서 뺀다
    min_coverage: float = Field(0.5, ge=0, le=1)
    benchmark_series: str = "kospi"

    @field_validator("horizons_months")
    @classmethod
    def _h(cls, v: list[int]) -> list[int]:
        if not v or any(h < 1 or h > 24 for h in v):
            raise ValueError("horizons_months 는 1~24 사이 정수 목록이어야 한다")
        return sorted(set(v))


class PrepareConfig(_Strict):
    """`backtest --prepare` 가 과거 데이터를 모을 때 쓰는 범위 (값은 settings.fetch 검증 범위 안에서만).

    - 재무: 해마다 `fundamentals_month` 말일 기준으로 **그해 사업보고서 한 건씩** 받는다. P1 의 3년 간격 호출은 비교기
      값을 나중 보고서 접수일로 기록하므로 과거 시점에서는 연도가 비어 보이기 때문이다 (ADR-0006).
      OpenDART 재무 API 는 2015 사업연도부터 → 기본 2016년부터.
    - 매크로: 같은 연 1회 기준일마다 `index_lookback_days`(≤ 600, P1 상한) 거래일씩 받아 이력을 이어 붙인다
      (macro 는 이력형 — P1 이 직전 캐시와 병합).
    """

    fundamentals_first_year: int = Field(2016, ge=2010, le=2100)
    fundamentals_month: int = Field(5, ge=4, le=12)
    macro_history_years: int = Field(22, ge=1, le=40)
    index_lookback_days: int = Field(600, ge=200, le=600)


class BacktestConfig(_Strict):
    output_dir: str = "output/validation"
    #: 과거 이력 parquet 폴더 (`{dataset}.parquet`). 없으면 data/cache 의 날짜별 캐시를 합친다
    history_dir: str = "data/history"
    start: date | None = None
    end: date | None = None
    anvil: AnvilBacktestConfig = AnvilBacktestConfig()
    regime: RegimeBacktestConfig = RegimeBacktestConfig()
    prepare: PrepareConfig = PrepareConfig()

    @model_validator(mode="after")
    def _period(self) -> BacktestConfig:
        if self.start and self.end and self.start >= self.end:
            raise ValueError(f"start({self.start}) 는 end({self.end}) 보다 앞이어야 한다")
        return self


def load_backtest_config(root: str | Path = ".", **overrides: object) -> BacktestConfig:
    """`root/config/backtest.yaml` (없으면 기본값). `overrides` 는 CLI 인자 (start, end 등)."""
    path = Path(root).resolve() / "config" / "backtest.yaml"
    clean = {k: v for k, v in overrides.items() if v is not None}
    if not path.is_file():
        try:
            return BacktestConfig.model_validate(clean)
        except ValueError as exc:
            from anvil_hammer.errors import ConfigError

            raise ConfigError(f"backtest 설정 검증 실패:\n{exc}") from exc
    return _build(BacktestConfig, path, clean)
