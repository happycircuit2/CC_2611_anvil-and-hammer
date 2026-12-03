"""설정 로딩과 검증 (사양서 §9).

모든 YAML 설정은 pydantic v2 모델로 검증한다. 알 수 없는 키는 오타를 잡기 위해 거부한다
(`extra="forbid"`). API 키 값은 설정에 담지 않고 환경변수 이름만 담는다.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from anvil_hammer.errors import ConfigError, MissingCredentialError

RiskPresetName = Literal["conservative", "balanced", "aggressive"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------- settings.yaml
class UniverseConfig(_Strict):
    markets: list[Literal["KOSPI", "KOSDAQ"]] = ["KOSPI", "KOSDAQ"]
    include_preferred: bool = False
    min_value_20d_krw: int = Field(1_000_000_000, ge=0)
    min_listing_years: int = Field(3, ge=0)
    exclude_spac: bool = True
    exclude_reits: bool = True
    financials_separate_track: bool = True


class ValuationConfig(_Strict):
    equity_premium: float = Field(0.04, ge=0)
    r_floor: float = Field(0.08, gt=0)
    g_cap: float = 0.05
    g_term: float = 0.015
    maintenance_capex: Literal["min(capex, dep_amort)", "dep_amort * k"] = "min(capex, dep_amort)"
    maintenance_capex_k: float = Field(1.0, gt=0)
    margin_of_safety_badge: float = 0.25

    @model_validator(mode="after")
    def _terminal_below_discount(self) -> ValuationConfig:
        if self.g_term >= self.r_floor:
            raise ValueError("g_term 은 r_floor 보다 작아야 한다 (TV 분모 r − g_term > 0)")
        return self


class AnvilConfig(_Strict):
    n_years: int = Field(5, ge=3)
    top_n: int = Field(20, ge=1)
    sector_neutral: bool = True
    per_stock_cap: float = Field(0.15, gt=0, le=1)
    per_sector_cap: float = Field(0.30, gt=0, le=1)
    min_holdings: int = Field(8, ge=1)
    unreviewed_qualitative_haircut: float = Field(0.5, ge=0, le=1)
    #: (ADR-0009) 판정 필드를 LLM 이 채운 종목(사람 미검토)의 비중 감액률
    llm_qualitative_haircut: float = Field(0.25, ge=0, le=1)
    valuation: ValuationConfig = ValuationConfig()


Effort = Literal["low", "medium", "high", "xhigh", "max"]


class LlmJudgeConfig(_Strict):
    """(ADR-0009) 모루 정성 판정을 Claude API 로 채운다 — 사용자가 기입한 판정이 항상 우선한다.

    결과는 `data/cache/qualitative_llm/` 에 (종목, 근거 사업보고서 접수번호, 이후 주요 공시, 프롬프트·모델) 단위로
    저장하고 다시 쓴다. 같은 캐시 → 같은 보고서. 키가 없거나 SDK 가 없으면 건너뛰고 '정성 검토 미완료'로 둔다.
    """

    enabled: bool = False
    model: str = "claude-opus-5-5"
    effort: Effort = "high"
    fallbacks: bool = True  # 안전 분류기 거절 시 서버 측 대체 모델 (server-side-fallback 베타)
    #: 키를 읽을 환경변수 — 앞에서부터 처음 설정된 것을 쓴다 (클라우드 환경에 CLAUDE_API_KEY 로 등록한 경우 포함)
    api_key_envs: list[str] = Field(
        default_factory=lambda: ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"], min_length=1
    )
    max_companies: int = Field(40, ge=0)  # 한 번 실행에서 새로 판정(호출)할 최대 종목 수
    main_section_chars: int = Field(
        60_000, ge=1_000
    )  # '사업의 내용' 길이 상한 (넘으면 앞부분, 기록)
    other_section_chars: int = Field(15_000, ge=500)  # 그 밖의 장 길이 상한
    max_output_tokens: int = Field(32_000, ge=1_024)
    timeout_sec: float = Field(900.0, gt=0)
    workers: int = Field(2, ge=1, le=8)
    #: 비용 추정용 단가 (USD / 백만 토큰) — 발간 시 공식 가격으로 확인
    input_usd_per_mtok: float = Field(4.0, ge=0)
    output_usd_per_mtok: float = Field(20.0, ge=0)


class HammerLlmConfig(_Strict):
    """(ADR-0010) 망치 가설 카드를 LLM 이 작성·관리한다 — 사용자 카드(theses/)가 항상 우선한다.

    매 호 ① 웹 검색 조사(출처 메모) → ② 정해진 형식의 판정(새 가설·기존 LLM 가설 유지/종료·정책 질문 답).
    코드가 판정을 검증하고(지표·테마·규칙 문법·가격 순서·사용자 카드와 테마 충돌), 통과한 카드만
    `data/cache/hammer_llm/ledger/{asof}.yaml` 장부에 남긴다. 사이징은 사용자 카드와 같은 규칙 (사용자 결정).
    """

    enabled: bool = False
    model: str = "claude-opus-5-5"
    effort: Effort = "high"
    fallbacks: bool = True
    api_key_envs: list[str] = Field(
        default_factory=lambda: ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"], min_length=1
    )
    web_search: bool = True  # 조사 단계에서 웹 검색 허용 (사용자 결정 2026-12-03)
    web_search_tool: str = "web_search_20260209"
    max_searches: int = Field(15, ge=1, le=50)  # 조사 1회 검색 상한 (max_uses)
    max_continuations: int = Field(5, ge=0, le=20)  # pause_turn 이어받기 상한
    max_new_theses: int = Field(3, ge=0, le=10)  # 한 호에 새로 열 수 있는 LLM 가설 수
    research_max_tokens: int = Field(16_000, ge=1_024)
    decision_max_tokens: int = Field(32_000, ge=1_024)
    timeout_sec: float = Field(900.0, gt=0)
    #: 비용 추정용 단가 — 발간 시 공식 가격으로 확인
    input_usd_per_mtok: float = Field(4.0, ge=0)
    output_usd_per_mtok: float = Field(20.0, ge=0)
    search_usd_per_1k: float = Field(10.0, ge=0)


class HammerConfig(_Strict):
    enabled: bool = True
    zscore_window_years: int = Field(10, ge=1)
    imbalance_z: float = Field(2.0, gt=0)
    min_asymmetry_R: float = Field(3.0, gt=0)
    leveraged_max_holding_weeks: int = Field(8, ge=1)


class CashTarget(_Strict):
    risk_on: float = Field(0.05, ge=0, le=1)
    neutral: float = Field(0.10, ge=0, le=1)
    risk_off: float = Field(0.20, ge=0, le=1)


class CostsConfig(_Strict):
    commission: float = Field(0.00015, ge=0)
    tax_params_file: str = "config/tax.yaml"


class ReportConfig(_Strict):
    font: str = "Noto Sans KR"
    output_dir: str = "output/{asof:%Y-%m}"
    include_holdings_review: bool = True
    #: (P5) 손절선 근접 판정 — 기준 지표가 진입 기준→손절 거리의 이 비율 이내로 남았을 때 '근접'
    stop_proximity: float = Field(0.3, gt=0, lt=1)
    colors: dict[str, str] = {"anvil": "#1F3A5F", "hammer": "#D9622B"}


class PathsConfig(_Strict):
    raw: str = "data/raw"
    cache: str = "data/cache"
    manual: str = "data/manual"
    theses: str = "theses"
    qualitative: str = "qualitative"
    holdings: str | None = None


DatasetName = Literal[
    "listings", "prices", "etp_master", "fundamentals", "corp_actions", "disclosures", "macro"
]


class HttpConfig(_Strict):
    """HTTP 재시도·간격 (P1 §3.1). 원천별 최소 호출 간격은 호출 한도를 고려한 값."""

    timeout_sec: float = Field(30.0, gt=0)
    max_retries: int = Field(3, ge=0, le=5)
    backoff_sec: float = Field(1.0, ge=0)
    workers: int = Field(4, ge=1, le=16)  # DART 처럼 호출이 많은 원천의 동시 요청 수
    min_interval_sec: dict[str, float] = {
        "krx": 0.05,
        "dart": 0.1,  # OpenDART: 일 20,000회 한도
        "ecos": 0.05,
        "fred": 0.5,  # FRED: 분당 120회 한도
        "fdr_cache": 0.0,
        "naver": 0.2,
    }


class FetchConfig(_Strict):
    """데이터 수집 범위 (P1). 값이 없으면 기본값을 쓴다."""

    price_lookback_days: int = Field(20, ge=1, le=260)  # 거래일 수 (20일 평균 거래대금 등)
    price_anchor_years: int = Field(5, ge=0, le=10)  # asof−k년 시점 시총·주식수 (M1·M2)
    fundamentals_years: int = Field(6, ge=1, le=15)  # 연간 재무 연수 (비교기 포함)
    include_quarterly: bool = True
    corp_actions_lookback_months: int = Field(12, ge=1, le=120)
    holders_years: int = Field(3, ge=1, le=6)  # (P5) 최대주주 지분율 추이 연수 (정성 근거)
    macro_history_years: int = Field(12, ge=1, le=40)  # Z 10년 + YoY 계산용 여유
    krx_index_lookback_days: int = Field(260, ge=1, le=600)  # 200일선 계산용 거래일
    max_tickers: int | None = Field(None, ge=1)  # 개발·점검용 종목 수 제한 (None = 전체)
    priority: dict[DatasetName, list[str]] = {}  # 데이터셋별 원천 우선순위 재정의 (선택)
    http: HttpConfig = HttpConfig()


class CalendarConfig(_Strict):
    bok_mpc: list[date] = []
    fomc: list[date] = []
    disclosure_deadlines: list[date] = []


class Settings(_Strict):
    asof: date
    cadence: Literal["monthly", "flash"] = "monthly"
    full_rescreen_months: list[int] = [4, 6, 9, 12]
    risk_preset: RiskPresetName = "balanced"
    universe: UniverseConfig = UniverseConfig()
    anvil: AnvilConfig = AnvilConfig()
    hammer: HammerConfig = HammerConfig()
    cash_target: CashTarget = CashTarget()
    costs: CostsConfig = CostsConfig()
    report: ReportConfig = ReportConfig()
    paths: PathsConfig = PathsConfig()
    fetch: FetchConfig = FetchConfig()
    llm_judge: LlmJudgeConfig = LlmJudgeConfig()
    hammer_llm: HammerLlmConfig = HammerLlmConfig()
    api_keys_env: dict[str, str] = {
        "dart": "DART_API_KEY",
        "ecos": "ECOS_API_KEY",
        "fred": "FRED_API_KEY",
        "krx": "KRX_API_KEY",
    }
    calendar: CalendarConfig = CalendarConfig()

    @field_validator("full_rescreen_months")
    @classmethod
    def _months(cls, v: list[int]) -> list[int]:
        if any(m < 1 or m > 12 for m in v):
            raise ValueError("full_rescreen_months 는 1~12 사이여야 한다")
        return sorted(set(v))


# --------------------------------------------------------------------------- anvil_rules.yaml
class AnvilGates(_Strict):
    roe_mean_min: float = 0.12
    loss_years_max: int = Field(0, ge=0)
    net_debt_to_ebitda_max: float = 2.0
    interest_coverage_min: float = 5.0
    ocf_to_ni_min: float = 0.8
    owner_earnings_positive: bool = True
    share_dilution_max: float = 0.10


class FinancialGates(_Strict):
    roe_mean_min: float = 0.08
    roe_std_max: float = 0.04
    pbr_max: float = 1.5
    dividend_streak_min_years: int = 3


class AnvilWeights(_Strict):
    quality: float = 0.35
    cash: float = 0.15
    safety: float = 0.10
    steward: float = 0.15
    value: float = 0.25

    @model_validator(mode="after")
    def _sum_to_one(self) -> AnvilWeights:
        total = self.quality + self.cash + self.safety + self.steward + self.value
        if abs(total - 1.0) > 1e-9:
            raise ValueError(f"모루 가중치 합은 1 이어야 한다 (현재 {total:.4f})")
        return self


class AnvilMetricRules(_Strict):
    """지표 계산 가정 (P2, §4.2). 보고서 부록에 그대로 싣는다."""

    nopat_tax_rate: float = Field(0.22, ge=0, lt=1)  # Q3 NOPAT = 영업이익 × (1 − t)
    min_years: int = Field(3, ge=2)  # 연도별 비율의 평균·표준편차에 필요한 최소 연수 (Q3·Q4·Q5)


class AnvilScoringRules(_Strict):
    sector_min_group: int = Field(5, ge=1)  # 업종 중립 백분위 최소 종목 수 (미만이면 트랙 전체)


class ScenarioShift(_Strict):
    g_shift: float = 0.0  # 기준 시나리오 성장률 g 에 더하는 값
    r_shift: float = 0.0  # 기준 시나리오 할인율 r 에 더하는 값


class ValuationScenarios(_Strict):
    """§4.5 비관/기준/낙관 3 시나리오. 기준은 settings.anvil.valuation 값 그대로."""

    bear: ScenarioShift = ScenarioShift(g_shift=-0.03, r_shift=0.01)
    bull: ScenarioShift = ScenarioShift(g_shift=0.02, r_shift=-0.01)

    @model_validator(mode="after")
    def _ordered(self) -> ValuationScenarios:
        if not (self.bear.g_shift <= 0 <= self.bull.g_shift):
            raise ValueError("bear.g_shift ≤ 0 ≤ bull.g_shift 이어야 한다")
        if not (self.bull.r_shift <= 0 <= self.bear.r_shift):
            raise ValueError("bull.r_shift ≤ 0 ≤ bear.r_shift 이어야 한다")
        return self


class AnvilRules(_Strict):
    gates: AnvilGates = AnvilGates()
    financial_gates: FinancialGates = FinancialGates()
    weights: AnvilWeights = AnvilWeights()
    metric_groups: dict[str, list[str]]
    metrics: AnvilMetricRules = AnvilMetricRules()
    scoring: AnvilScoringRules = AnvilScoringRules()
    valuation_scenarios: ValuationScenarios = ValuationScenarios()

    @model_validator(mode="after")
    def _groups_match_weights(self) -> AnvilRules:
        if set(self.metric_groups) != set(AnvilWeights.model_fields):
            raise ValueError("metric_groups 키는 weights 키와 같아야 한다")
        return self


# --------------------------------------------------------------------------- hammer_rules.yaml
class IndicatorDef(_Strict):
    id: str
    source: Literal["ecos", "fred", "krx", "dart", "manual"] | None = None
    series: str | None = None
    derived: str | None = None

    @model_validator(mode="after")
    def _source_or_derived(self) -> IndicatorDef:
        if (self.source is None) == (self.derived is None):
            raise ValueError(f"지표 {self.id}: source 와 derived 중 정확히 하나만 지정")
        return self


class ZScoreRules(_Strict):
    window_years: int = 10
    imbalance_abs_z: float = 2.0
    change_windows_months: list[int] = [1, 3, 12]
    #: (P3) Z 를 계산하려면 필요한 최소 이력 (년). 이보다 짧으면 Z 는 결측("—").
    #: 창(window_years)보다 짧은 이력으로 계산한 Z 는 `short_history` 로 표시된다.
    min_history_years: float = Field(1.0, gt=0)


class RegimeRules(_Strict):
    thresholds: dict[Literal["risk_on_below", "risk_off_above"], float]
    weights: dict[str, float]
    #: (P3) 구성요소 스트레스 Z → 0~100 점수: clip(50 + score_per_z × Z, 0, 100)
    score_per_z: float = Field(25.0, gt=0)
    #: (P3) 추세 하락 구성요소: KOSPI 200일선 괴리 몇 %p 를 스트레스 Z 1 로 볼지
    trend_gap_scale_pct: float = Field(5.0, gt=0)

    @model_validator(mode="after")
    def _check(self) -> RegimeRules:
        if self.thresholds["risk_on_below"] >= self.thresholds["risk_off_above"]:
            raise ValueError("risk_on_below < risk_off_above 이어야 한다")
        if abs(sum(self.weights.values()) - 1.0) > 1e-9:
            raise ValueError("국면 가중치 합은 1 이어야 한다")
        return self


class ThemeSignals(_Strict):
    """(P3) 테마별 붐-버스트 단계 판정 입력 (§5.3 b). 값은 매크로 지표 id."""

    price: str | None = None  # 추세·급등 판정 가격 시리즈 (일별 권장)
    #: 테마 기본(+1배) 수단이 price 와 반대로 움직이면 -1 (예: 금리 ↔ 채권 가격)
    price_sign: Literal[1, -1] = 1
    crowding: list[str] = []  # 쏠림 대리 지표 (롱 방향 쏠림)
    fundamentals: dict[str, Literal[1, -1]] = {}  # 지표 id → 테마에 우호적인 방향


class StageRules(_Strict):
    crowding_z_extreme: float = 2.0
    trend_ma_days: int = Field(200, ge=2)
    #: (P3) 가격 급등: 가격 lookback_months 수익률의 Z 가 이 값 이상
    price_surge_z: float = Field(2.0, gt=0)
    #: (P3) 쏠림 급감: 쏠림 Z 가 lookback_months 동안 이 값 이상 하락
    crowding_drop_z: float = Field(1.0, gt=0)
    lookback_months: int = Field(3, ge=1, le=24)
    themes: dict[str, ThemeSignals] = {}


class RiskPreset(_Strict):
    """가설 사이징 한도 (사양서 §5.6 표)."""

    base: float = Field(gt=0, le=1)
    per_thesis_cap: float = Field(gt=0, le=1)
    loss_per_thesis: float = Field(gt=0, le=1)
    hammer_total_cap: float = Field(ge=0, le=1)
    leveraged_cap: float = Field(ge=0, le=1)
    correlated_cap: float = Field(ge=0, le=1)


class SizingRules(_Strict):
    conv_mult: dict[int, float]
    stage_mult: dict[int, float]
    asym_divisor: float = Field(3.0, gt=0)
    presets: dict[RiskPresetName, RiskPreset]

    @model_validator(mode="after")
    def _keys(self) -> SizingRules:
        if set(self.conv_mult) != {0, 1, 2, 3}:
            raise ValueError("conv_mult 키는 0~3")
        if set(self.stage_mult) != {0, 1, 2, 3}:
            raise ValueError("stage_mult 키는 0~3")
        if set(self.presets) != {"conservative", "balanced", "aggressive"}:
            raise ValueError("presets 는 conservative/balanced/aggressive 모두 필요")
        return self


class HammerRules(_Strict):
    indicators: dict[str, list[IndicatorDef]]
    zscore: ZScoreRules = ZScoreRules()
    regime: RegimeRules
    stages: StageRules = StageRules()
    sizing: SizingRules

    def indicator_ids(self) -> list[str]:
        ids = [d.id for block in self.indicators.values() for d in block]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ConfigError(f"중복 지표 id: {sorted(dupes)}")
        return ids


# --------------------------------------------------------------------------- instruments.yaml
class ThemeDef(_Strict):
    underlying_keywords: list[str] = Field(min_length=1)
    leverage: list[Literal[1, -1, 2, -2]] = Field(min_length=1)
    #: (P3) 기초지수·상품명에 이 단어가 있으면 제외 (커버드콜·혼합·섹터 지수 등 테마 노출이 다른 상품)
    exclude_keywords: list[str] = []


class SelectionRules(_Strict):
    min_aum_krw: int = 50_000_000_000
    min_avg_value_20d_krw: int = 1_000_000_000
    #: 괴리율 상한은 테마가 아니라 상품별 기초자산(국내/해외)으로 정한다 (P4).
    #: 해외 기초자산은 KRX 종가와 전일 해외 종가 기준 NAV 의 시차로 괴리율이 커 보인다.
    max_abs_tracking_gap_domestic: float = Field(0.01, gt=0)
    max_abs_tracking_gap_overseas: float = Field(0.02, gt=0)
    #: 기초지수명·상품명(공백 제거·대문자)에 하나라도 있으면 해외 기초자산. 단 domestic_keywords 가 먼저.
    overseas_keywords: list[str] = []
    #: 해외 단어가 들어 있어도 국내 거래소 기초자산인 상품 (예: KRX 미국달러선물 — 같은 시각 거래)
    domestic_keywords: list[str] = []
    prefer: list[Literal["lower_expense_ratio", "higher_liquidity"]] = [
        "lower_expense_ratio",
        "higher_liquidity",
    ]


class Instruments(_Strict):
    themes: dict[str, ThemeDef]
    selection_rules: SelectionRules = SelectionRules()


# --------------------------------------------------------------------------- theses / qualitative
class FalsificationRule(_Strict):
    metric: str
    rule: str  # 문법: hammer/rules.py (예: "close < 1350 for 5 days", "change_3m <= -0.5")


class ReviewLogEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    date: date
    status: str


class ThesisCard(_Strict):
    id: str
    title: str
    created: date
    status: Literal["draft", "active", "closed"]
    direction: Literal["long", "short"]
    theme: str
    hypothesis: str
    evidence: list[str] = []
    catalysts: list[str] = []
    falsification: list[FalsificationRule] = Field(min_length=1)
    instrument_candidates: list[str] = []
    #: (P3) entry_ref·target·stop 이 표시된 기준 지표 id. 없으면 theme → 첫 'close' 반증 규칙 지표 순으로 추정
    ref_metric: str | None = None
    #: (P3) 기준 지표가 수단(direction) 쪽으로 움직이면 1, 반대로 움직이면 -1
    #: (예: 국고채 금리로 표시한 채권 롱 가설 → -1, 금리가 내려야 이익). 가격 순서 검사도 이 부호를 따른다.
    ref_sign: Literal[1, -1] = 1
    entry_ref: float
    target: float
    stop: float
    conviction: Literal[0, 1, 2, 3]
    max_holding_weeks: int = Field(ge=1)
    review_log: list[ReviewLogEntry] = []

    @property
    def ref_direction(self) -> int:
        """기준 지표 기준 방향: +1 이면 기준 지표가 올라야 이익, -1 이면 내려야 이익."""
        return (1 if self.direction == "long" else -1) * self.ref_sign

    @model_validator(mode="after")
    def _price_order(self) -> ThesisCard:
        rising = self.ref_direction > 0
        lo, hi = (self.stop, self.target) if rising else (self.target, self.stop)
        if not lo < self.entry_ref < hi:
            order = "stop < entry_ref < target" if rising else "target < entry_ref < stop"
            sign = "" if self.ref_sign == 1 else " (ref_sign -1: 기준 지표 반대 방향)"
            raise ValueError(f"{self.id}: {self.direction} 가설{sign}은 {order} 이어야 한다")
        return self


class QualitativeReview(_Strict):
    ticker: str = Field(pattern=r"^\d{6}$|^[0-9A-Z]{6}$")
    reviewed_at: date | None = None
    circle_of_competence: bool | None = None
    business_summary: str = ""
    moat_type: list[Literal["brand", "cost", "network", "switching", "regulatory"]] = []
    moat_durable_10y: bool | None = None
    pricing_power: Literal["low", "medium", "high"] | None = None
    management_candor: bool | None = None
    capital_allocation: Literal["good", "fair", "poor"] | None = None
    governance_risk: Literal["low", "medium", "high"] | None = None
    value_up_disclosure: bool | None = None
    sell_triggers: list[str] = []
    notes: str = ""

    @property
    def is_complete(self) -> bool:
        """판정 필드가 모두 채워졌는지 (미완료 종목은 §6.1에 따라 비중 감액)."""
        required = (
            self.reviewed_at,
            self.circle_of_competence,
            self.moat_durable_10y,
            self.pricing_power,
            self.management_candor,
            self.capital_allocation,
            self.governance_risk,
        )
        return all(v is not None for v in required)


# --------------------------------------------------------------------------- 로더
class AppConfig(_Strict):
    settings: Settings
    anvil_rules: AnvilRules
    hammer_rules: HammerRules
    instruments: Instruments
    root: Path

    @property
    def preset(self) -> RiskPreset:
        return self.hammer_rules.sizing.presets[self.settings.risk_preset]

    def path(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else self.root / p


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except FileNotFoundError as exc:
        raise ConfigError(f"설정 파일 없음: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML 파싱 실패: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"최상위가 매핑이 아님: {path}")
    return data


def _build(model: type[BaseModel], path: Path, overrides: dict[str, Any] | None = None):
    data = _read_yaml(path)
    if overrides:
        data.update(overrides)
    try:
        return model.model_validate(data)
    except ValueError as exc:  # pydantic.ValidationError 는 ValueError 하위
        raise ConfigError(f"{path.name} 검증 실패:\n{exc}") from exc


def load_config(root: str | Path = ".", **settings_overrides: Any) -> AppConfig:
    """`root/config/*.yaml` 을 읽어 검증된 `AppConfig` 를 돌려준다.

    `settings_overrides` 는 CLI 인자(asof, cadence 등)로 settings.yaml 값을 덮어쓴다.
    """
    root = Path(root).resolve()
    cfg_dir = root / "config"
    app = AppConfig(
        settings=_build(Settings, cfg_dir / "settings.yaml", settings_overrides),
        anvil_rules=_build(AnvilRules, cfg_dir / "anvil_rules.yaml"),
        hammer_rules=_build(HammerRules, cfg_dir / "hammer_rules.yaml"),
        instruments=_build(Instruments, cfg_dir / "instruments.yaml"),
        root=root,
    )
    app.hammer_rules.indicator_ids()  # 중복 검사
    return app


def load_theses(directory: str | Path) -> list[ThesisCard]:
    """가설 카드 YAML 전부를 id 순으로 정렬해 읽는다 (결정성)."""
    cards = [_build(ThesisCard, p) for p in sorted(Path(directory).glob("*.yaml"))]
    ids = [c.id for c in cards]
    if len(ids) != len(set(ids)):
        raise ConfigError(f"가설 카드 id 중복: {ids}")
    return sorted(cards, key=lambda c: c.id)


def load_qualitative(directory: str | Path) -> dict[str, QualitativeReview]:
    """`_` 로 시작하는 템플릿 파일은 건너뛴다."""
    out: dict[str, QualitativeReview] = {}
    for p in sorted(Path(directory).glob("*.yaml")):
        if p.name.startswith("_"):
            continue
        review = _build(QualitativeReview, p)
        out[review.ticker] = review
    return out


def get_api_key(env_name: str) -> str:
    """환경변수에서 API 키를 읽는다. 없거나 비어 있으면 `MissingCredentialError`."""
    value = os.environ.get(env_name, "").strip()
    if not value:
        raise MissingCredentialError(env_name)
    return value
