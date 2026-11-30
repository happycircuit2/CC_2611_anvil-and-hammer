"""위험 국면 판정 (사양서 §5.3 a).

    RiskScore = Σ wᵢ · scoreᵢ / Σ wᵢ          (사용 가능한 구성요소만, 가중치는 hammer_rules.regime.weights)
    scoreᵢ    = clip(50 + score_per_z × Zᵢ, 0, 100)   (기본 score_per_z = 25)
    regime    = Risk-On (< 40) | Neutral (40 ≤ x ≤ 60) | Risk-Off (> 60)

**0~100 스케일**: 각 구성요소를 "위험 쪽이 +" 인 스트레스 Z 로 바꾼 뒤 선형 변환한다. Z = 0 → 50 (평상),
Z = +2 → 100 (포화), Z = −2 → 0. 즉 RiskScore 50 은 모든 구성요소가 10년 평균 수준이라는 뜻이고,
경계 40·60 은 가중 평균 스트레스 Z ≈ ∓0.4 에 해당한다. 경계값은 Neutral 에 포함되며, 비교 전에 점수를
소수 6자리로 반올림한다(부동소수 흔들림 방지).

구성요소 (스트레스 Z, 모두 asof 이하 마지막 관측 기준)
| 이름 | 정의 | 입력 |
|---|---|---|
| trend_down | −(KOSPI 이동평균 괴리 %) / trend_gap_scale_pct (기본 5%p = Z 1) | kospi 로 `stages.trend_ma_days` 이동평균 계산 (이력 부족 시 kospi_200dma_gap) |
| vkospi_z | VKOSPI 10년 롤링 Z | vkospi |
| rate_spike | 국고채 3년·10년 1개월 변화(%p)의 롤링 Z 평균 | ktb_3y, ktb_10y |
| fx_spike_z | 원/달러 1개월 변화율(%)의 롤링 Z | usdkrw |
| foreign_selling_z | −(외국인 20일 누적 순매수 롤링 Z) | foreign_net_buy_20d |

- 입력이 결측이거나 오래된(일별 14일 초과) 구성요소는 빼고 남은 가중치로 다시 나눈다. `coverage` = 사용한 가중치 합.
- 모든 구성요소가 결측이면 국면은 결측(None) — 포트폴리오 단계는 `label_for_allocation`(Neutral)을 쓴다.
- coverage < 0.5 이면 "판정 근거 부족" 메모를 단다.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from anvil_hammer.config import RegimeRules, StageRules
from anvil_hammer.errors import ConfigError
from anvil_hammer.hammer.indicators import MacroPanel, last_valid

RISK_ON, NEUTRAL, RISK_OFF = "Risk-On", "Neutral", "Risk-Off"
LOW_COVERAGE = 0.5


@dataclass
class Component:
    name: str
    weight: float
    stress_z: float | None = None
    score: float | None = None
    inputs: dict[str, Any] = field(default_factory=dict)
    as_of: str | None = None
    note: str = ""

    @property
    def available(self) -> bool:
        return self.score is not None


@dataclass
class RegimeResult:
    score: float | None
    label: str | None
    coverage: float
    components: list[Component]
    thresholds: dict[str, float]
    notes: list[str] = field(default_factory=list)

    @property
    def label_for_allocation(self) -> str:
        return self.label or NEUTRAL

    @property
    def excluded(self) -> list[str]:
        return [c.name for c in self.components if not c.available]


def classify(score: float, risk_on_below: float, risk_off_above: float) -> str:
    """경계 포함 규칙: score < risk_on_below → Risk-On, score > risk_off_above → Risk-Off, 그 사이 Neutral."""
    x = round(score, 6)
    if x < risk_on_below:
        return RISK_ON
    if x > risk_off_above:
        return RISK_OFF
    return NEUTRAL


def to_score(stress_z: float, score_per_z: float) -> float:
    return min(100.0, max(0.0, 50.0 + score_per_z * stress_z))


def _date(ts: pd.Timestamp | None) -> str | None:
    return None if ts is None else ts.strftime("%Y-%m-%d")


def _fresh(panel: MacroPanel, sid: str, ts: pd.Timestamp | None) -> bool:
    return ts is not None and not panel.is_stale(sid, ts)


# ---------------------------------------------------------------- 구성요소 계산기
Calc = Callable[[MacroPanel, RegimeRules, StageRules], tuple[float | None, dict[str, Any], str]]


def _trend_down(panel: MacroPanel, rules: RegimeRules, stages: StageRules):
    # 테마 단계와 같은 이동평균 길이(stages.trend_ma_days)를 쓰도록 kospi 에서 직접 계산하고,
    # kospi 이력이 모자랄 때만 KRX 원천의 200일선 괴리(kospi_200dma_gap)를 쓴다.
    px = panel.series("kospi")
    n = stages.trend_ma_days
    gap_s = pd.Series(dtype="float64")
    src = "kospi"
    if len(px) >= n:
        gap_s = ((px / px.rolling(n, min_periods=n).mean() - 1.0) * 100.0).dropna()
    if gap_s.empty:
        gap_s, src = panel.series("kospi_200dma_gap"), "kospi_200dma_gap"
    gap, ts = last_valid(gap_s)
    if gap is None or not _fresh(panel, src, ts):
        return None, {}, "KOSPI 200일선 괴리 결측"
    inputs = {"kospi_ma_gap_pct": gap, "ma_days": n if src == "kospi" else 200, "as_of": _date(ts)}
    return -gap / rules.trend_gap_scale_pct, inputs, ""


def _vkospi(panel: MacroPanel, rules: RegimeRules, stages: StageRules):
    v, ts = panel.last("vkospi")
    z = panel.last_z("vkospi")
    if v is None or z is None or not _fresh(panel, "vkospi", ts):
        return None, {}, "VKOSPI 또는 그 Z 결측"
    return z, {"vkospi": v, "z": z, "as_of": _date(ts)}, ""


def _change_z(panel: MacroPanel, sid: str, months: int, pct: bool) -> tuple[float | None, Any]:
    v, ts = panel.last(sid)
    if v is None or not _fresh(panel, sid, ts):
        return None, None
    z, zts = last_valid(panel.zscore_of(panel.changes(sid, months, pct)))
    if z is None or zts != ts:
        return None, None
    return z, ts


def _rate_spike(panel: MacroPanel, rules: RegimeRules, stages: StageRules):
    zs, inputs, dates = [], {}, []
    for sid in ("ktb_3y", "ktb_10y"):
        z, ts = _change_z(panel, sid, 1, pct=False)
        if z is not None:
            zs.append(z)
            inputs[f"{sid}_chg_1m_z"] = z
            dates.append(ts)
    if not zs:
        return None, {}, "국고채 1개월 변화 Z 결측"
    inputs["as_of"] = _date(max(dates))
    return sum(zs) / len(zs), inputs, ""


def _fx_spike(panel: MacroPanel, rules: RegimeRules, stages: StageRules):
    z, ts = _change_z(panel, "usdkrw", 1, pct=True)
    if z is None:
        return None, {}, "원/달러 1개월 변화율 Z 결측"
    return z, {"usdkrw_pct_chg_1m_z": z, "as_of": _date(ts)}, ""


def _foreign_selling(panel: MacroPanel, rules: RegimeRules, stages: StageRules):
    v, ts = panel.last("foreign_net_buy_20d")
    z = panel.last_z("foreign_net_buy_20d")
    if v is None or z is None or not _fresh(panel, "foreign_net_buy_20d", ts):
        return None, {}, "외국인 순매수 결측 (pykrx 로그인 필요)"
    return -z, {"foreign_net_buy_20d": v, "z": z, "as_of": _date(ts)}, ""


COMPONENTS: dict[str, Calc] = {
    "trend_down": _trend_down,
    "vkospi_z": _vkospi,
    "rate_spike": _rate_spike,
    "fx_spike_z": _fx_spike,
    "foreign_selling_z": _foreign_selling,
}


def validate(rules: RegimeRules) -> None:
    unknown = sorted(set(rules.weights) - set(COMPONENTS))
    if unknown:
        raise ConfigError(
            f"hammer_rules.regime.weights: 알 수 없는 구성요소 {unknown} (가능: {sorted(COMPONENTS)})"
        )


def assess(panel: MacroPanel, rules: RegimeRules, stages: StageRules) -> RegimeResult:
    validate(rules)
    comps: list[Component] = []
    for name in sorted(rules.weights):
        w = float(rules.weights[name])
        z, inputs, note = COMPONENTS[name](panel, rules, stages)
        c = Component(name, w, inputs=inputs, note=note)
        if z is not None and not math.isnan(z):
            c.stress_z = z
            c.score = to_score(z, rules.score_per_z)
            c.as_of = inputs.get("as_of")
        comps.append(c)
    used = [c for c in comps if c.available and c.weight > 0]
    coverage = sum(c.weight for c in used)
    th = {k: float(v) for k, v in rules.thresholds.items()}
    notes: list[str] = []
    if coverage <= 0:
        notes.append("국면 판정 불가: 모든 구성요소 결측 — 배분은 Neutral 기준")
        return RegimeResult(None, None, 0.0, comps, th, notes)
    score = sum(c.weight * c.score for c in used) / coverage  # type: ignore[operator]
    score = round(score, 6)
    label = classify(score, th["risk_on_below"], th["risk_off_above"])
    if coverage < LOW_COVERAGE:
        notes.append(f"판정 근거 부족 (사용 가중치 {coverage:.2f})")
    excluded = [c.name for c in comps if not c.available]
    if excluded:
        notes.append(f"제외된 구성요소: {', '.join(excluded)} (가중치 재정규화)")
    return RegimeResult(score, label, round(coverage, 6), comps, th, notes)
