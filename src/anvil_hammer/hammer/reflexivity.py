"""테마별 붐-버스트 단계 추정 (사양서 §5.3 b).

**확정 신호가 아니라 "단계 추정 + 근거 지표"** 다 (2000년 드러켄밀러 교훈: 단계 인식과 실행은 별개).
입력은 `hammer_rules.yaml` 의 `stages.themes.<테마>`: 가격(price, price_sign)·쏠림(crowding)·펀더멘털(fundamentals).

신호 (방향 d = price_sign × (롱 +1 / 숏 −1), 가격을 d 쪽으로 본다)
- 추세: 가격의 `trend_ma_days`(200) 이동평균 대비 괴리 % × d > 0 → 위(상승 추세). 일별 가격만 사용.
- 이탈: 지금은 아래인데 최근 `lookback_months`(3개월) 안에 위였던 적이 있음.
- 급등: 가격 `lookback_months` 수익률(양수 시리즈는 %, 금리 등은 %p)의 롤링 Z × d ≥ `price_surge_z`(2).
- 쏠림 Z: 쏠림 대리 지표들의 롤링 Z 중 **최댓값**(보수적). 극단 = ≥ `crowding_z_extreme`(2),
  상승 = 3개월 전보다 높음, 급감 = 3개월 전보다 `crowding_drop_z`(1) 이상 낮음.
  대리 지표는 롱 방향 쏠림이므로 숏(d<0) 판정에서는 쓰지 않는다(→ 결측).
- 펀더멘털: 지표별 `lookback_months` 변화 × 우호 방향 × (롱 +1/숏 −1) 의 부호 평균 > 0 → 개선(동행),
  ≤ 0 → 정체/둔화.

판정 순서 (결측 신호는 막지도, 근거가 되지도 않는다)
| 단계 | 규칙 |
|---|---|
| — | 가격 추세 결측 |
| 3 반전 | 추세 아래 AND 최근 이탈 AND 쏠림 급감이 거짓이 아님 |
| 0 미인지 | 추세 아래 (그 밖) |
| 2 괴리 확대 | 추세 위 AND (급등 또는 쏠림 극단 중 하나 이상 참) AND 급등·쏠림 극단·펀더멘털 정체 중 거짓 없음 |
| 1 자기강화 | 추세 위 (그 밖) |

신뢰도: 쏠림 결측 → low (지시 사항). 그 밖에는 급등·펀더멘털 결측 개수 0 → high, 1 → medium, 2 → low.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer.config import StageRules, ThemeSignals
from anvil_hammer.hammer.indicators import MacroPanel, asof_lookup, label, last_valid, months_back

STAGE_LABELS = {0: "미인지", 1: "자기강화", 2: "괴리 확대", 3: "반전"}
STAGE_HINTS = {
    0: "선점 기회 검토 대상 (가설 필요)",
    1: "추세 편승 허용 범위",
    2: "신규 제안 비중 0, 기존 포지션 축소 검토 대상",
    3: "반대 방향 가설 검토 대상",
}


@dataclass
class StageEstimate:
    theme: str
    direction: int  # +1 롱 / −1 숏
    stage: int | None
    confidence: str  # high | medium | low
    evidence: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    signals: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return "—" if self.stage is None else STAGE_LABELS[self.stage]

    @property
    def hint(self) -> str:
        return "단계 미확인" if self.stage is None else STAGE_HINTS[self.stage]

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme": self.theme,
            "direction": "long" if self.direction > 0 else "short",
            "stage": self.stage,
            "label": self.label,
            "hint": self.hint,
            "confidence": self.confidence,
            "evidence": list(self.evidence),
            "missing": list(self.missing),
            "signals": dict(self.signals),
            "note": "단계 추정 — 확정 신호 아님",
        }


def _basis(d: int) -> str:
    return "" if d > 0 else " (가격 반대 방향 기준)"


def _use_pct(panel: MacroPanel, sid: str, s: pd.Series) -> bool:
    return panel.units.get(sid, "") not in ("%", "%p") and bool((s > 0).all())


def _trend(panel: MacroPanel, sid: str, d: int, rules: StageRules, out: StageEstimate):
    """(위 여부, 최근 이탈 여부) — 결측이면 (None, None)."""
    s = panel.series(sid)
    if s.empty:
        out.missing.append(f"가격({sid})")
        return None, None
    if panel.freq(sid) != "D":
        out.missing.append(f"가격({sid}) 일별 아님")
        return None, None
    if panel.is_stale(sid):
        out.missing.append(f"가격({sid}) 오래된 값")
        return None, None
    ma = s.rolling(rules.trend_ma_days, min_periods=rules.trend_ma_days).mean()
    gap = ((s - ma) / ma.abs() * 100.0).dropna()
    if gap.empty:
        out.missing.append(f"{rules.trend_ma_days}일선 (이력 {len(s)}개)")
        return None, None
    raw = float(gap.iloc[-1])
    now = raw * d
    since = months_back(pd.DatetimeIndex([gap.index[-1]]), rules.lookback_months)[0]
    recent = gap[gap.index >= since] * d
    above = now > 0
    crossed = (not above) and bool((recent > 0).any())
    out.signals["trend_gap_pct"] = round(now, 4)
    side = "상승" if above else "하락"
    basis = _basis(d)
    out.evidence.append(
        f"{label(sid)} {rules.trend_ma_days}일선 대비 {raw:+.1f}% → {side} 추세{basis}"
        + (" — 최근 이탈" if crossed else "")
    )
    return above, crossed


def _surge(panel: MacroPanel, sid: str, d: int, rules: StageRules, out: StageEstimate):
    s = panel.series(sid)
    if s.empty or panel.freq(sid) != "D":
        out.missing.append("급등 Z")
        return None
    chg = panel.changes(sid, rules.lookback_months, pct=_use_pct(panel, sid, s))
    z, ts = last_valid(panel.zscore_of(chg))
    if z is None or ts != s.index[-1]:
        out.missing.append("급등 Z (이력 부족)")
        return None
    z *= d
    out.signals["surge_z"] = round(z, 4)
    surge = z >= rules.price_surge_z
    out.evidence.append(
        f"{rules.lookback_months}개월 변화 Z {z:+.2f}" + (" (급등)" if surge else "") + _basis(d)
    )
    return surge


def _crowding(panel: MacroPanel, ids: list[str], d: int, rules: StageRules, out: StageEstimate):
    """(극단, 상승, 급감) — 결측이면 None 셋."""
    if d < 0:
        out.missing.append("쏠림 (숏 방향 대리 지표 없음)")
        return None, None, None
    now_z: list[float] = []
    prev_z: list[float] = []
    used = []
    for sid in ids:
        s = panel.series(sid)
        if s.empty or panel.is_stale(sid):
            continue
        z = panel.zstats(sid).z.dropna()
        if z.empty or z.index[-1] != s.index[-1]:
            continue
        now_z.append(float(z.iloc[-1]))
        prev = asof_lookup(z, months_back(pd.DatetimeIndex([z.index[-1]]), rules.lookback_months))
        if not np.isnan(prev[0]):
            prev_z.append(float(prev[0]))
        used.append(sid)
    if not now_z:
        out.missing.append("쏠림 대리 지표" + (f" ({', '.join(ids)})" if ids else " (미지정)"))
        return None, None, None
    cz = max(now_z)
    extreme = cz >= rules.crowding_z_extreme
    rising = dropping = None
    if len(prev_z) == len(now_z):
        pz = max(prev_z)
        rising, dropping = cz > pz, (pz - cz) >= rules.crowding_drop_z
        out.signals["crowding_z_prev"] = round(pz, 4)
    out.signals["crowding_z"] = round(cz, 4)
    out.signals["crowding_used"] = used
    trend = (
        "" if rising is None else (" 상승" if rising else " 하락") + (" (급감)" if dropping else "")
    )
    out.evidence.append(
        f"쏠림 Z 최대 {cz:+.2f}{trend}" + (" — 극단" if extreme else "") + f" [{', '.join(used)}]"
    )
    return extreme, rising, dropping


def _fundamentals(
    panel: MacroPanel, items: dict[str, int], d: int, rules: StageRules, out: StageEstimate
):
    """펀더멘털 정체/둔화 여부 (True = 정체/둔화, False = 개선) — 결측이면 None."""
    votes: list[int] = []
    parts = []
    for sid in sorted(items):
        s = panel.series(sid)
        if s.empty or panel.is_stale(sid):
            continue
        chg, ts = last_valid(panel.changes(sid, rules.lookback_months))
        if chg is None or ts != s.index[-1]:
            continue  # 최신 관측의 변화가 없으면 오래된 변화로 판정하지 않는다
        v = float(np.sign(chg * items[sid] * d))
        votes.append(int(v))
        parts.append(f"{label(sid)} {chg:+.2f}")
    if not votes:
        out.missing.append(
            "펀더멘털" + (f" ({', '.join(sorted(items))})" if items else " (미지정)")
        )
        return None
    score = sum(votes) / len(votes)
    weak = score <= 0
    out.signals["fundamental_score"] = round(score, 4)
    out.evidence.append(
        f"펀더멘털 {rules.lookback_months}개월 변화: {', '.join(parts)} → "
        + ("정체/둔화" if weak else "개선(동행)")
    )
    return weak


def decide(
    above: bool | None,
    crossed: bool | None,
    surge: bool | None,
    extreme: bool | None,
    dropping: bool | None,
    weak: bool | None,
) -> int | None:
    """단계 판정 규칙 (모듈 docstring 표). None 은 '결측' — 막지도, 근거가 되지도 않는다."""
    if above is None:
        return None
    if not above:
        return 3 if crossed and dropping is not False else 0
    positive = surge is True or extreme is True
    no_false = surge is not False and extreme is not False and weak is not False
    return 2 if positive and no_false else 1


def confidence(
    above: bool | None, surge: bool | None, extreme: bool | None, weak: bool | None
) -> str:
    """쏠림 결측 → low. 그 밖에는 급등·펀더멘털 결측 수 0 → high, 1 → medium, 2 → low."""
    n_missing = int(surge is None) + int(weak is None)
    if above is None or extreme is None or n_missing >= 2:
        return "low"
    return "high" if n_missing == 0 else "medium"


def estimate_stage(
    panel: MacroPanel, theme: str, sig: ThemeSignals | None, rules: StageRules, direction: int = 1
) -> StageEstimate:
    out = StageEstimate(theme, direction, None, "low")
    if sig is None or sig.price is None:
        out.missing.append("가격 시리즈 미지정 (hammer_rules.stages.themes)")
        out.evidence.append("단계 판정 입력 없음")
        return out
    d = sig.price_sign * direction
    above, crossed = _trend(panel, sig.price, d, rules, out)
    surge = _surge(panel, sig.price, d, rules, out) if above is not None else None
    extreme, _rising, dropping = _crowding(panel, sig.crowding, direction, rules, out)
    weak = _fundamentals(panel, dict(sig.fundamentals), direction, rules, out)

    out.stage = decide(above, crossed, surge, extreme, dropping, weak)
    out.confidence = confidence(above, surge, extreme, weak)
    return out


def theme_stages(
    panel: MacroPanel, themes: list[str], rules: StageRules
) -> dict[str, StageEstimate]:
    """테마별(롱 기준) 단계. 테마 순서는 이름순 (결정성)."""
    return {t: estimate_stage(panel, t, rules.themes.get(t), rules, 1) for t in sorted(themes)}
