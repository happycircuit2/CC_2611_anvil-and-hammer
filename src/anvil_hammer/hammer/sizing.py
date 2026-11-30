"""망치 가설 사이징 (사양서 §5.6) — 개인용으로 축소한 '확신 × 비대칭'.

    base       = 프리셋 base (3% / 5% / 7%)
    conv_mult  = sizing.conv_mult[conviction]             {0: 0, 1: 0.5, 2: 1.0, 3: 1.5}
    asym_mult  = 0 (R < 1) | clip(R / min_asymmetry_R, 0, 1) (R ≥ 1)  ← R < 1 은 진입 금지
                 (분모는 settings.hammer.min_asymmetry_R = 3, "R ≥ 3 이 아니면 크게 가져가지 않는다")
    stage_mult = sizing.stage_mult[stage]                  {0: 1, 1: 1, 2: 0, 3: 0.5} (단계 미확인 → 1.0, 메모)
    risk_cap   = loss_per_thesis / |current − stop| × current   (1배 수단 기준 손절 시 손실 한도,
                 기준 지표·stop 이 양수 가격일 때만 — 금리차·YoY 처럼 0 이하이면 가설 상한만 적용)
    weight     = min(base × conv × asym × stage, risk_cap, per_thesis_cap)

그다음 묶음 상한을 순서대로 적용한다 (모두 비례 축소, 결정적, 최종 비중은 소수 6자리 내림 → 합계 ≤ 상한):
1. 같은 테마 합산 ≤ `correlated_cap` (1994년 엔화 교훈: 상관 포지션 위험 집중)
2. 망치 전체 합산 ≤ `hammer_total_cap` (`settings.hammer.enabled = false` 이면 0)

비중 대상: 카드 `status: active` 이고 상태 제안이 maintain·reduce 인 가설만. draft·closed·철수 검토·종료 검토는 0.
단계 2 는 stage_mult 0 → **신규 비중 0** (기존 포지션은 상태 제안 'reduce' 로 축소 검토).
±2배 수단 상한(`leveraged_cap`)은 가설이 아니라 수단 비중 한도라 요약에 싣고 후보 표에 표시한다.
`weight` 는 1배 수단 기준 노출이다 (±2배 수단을 쓰면 같은 노출에 필요한 금액은 절반).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from anvil_hammer.config import RiskPreset, SizingRules

MIN_R_FOR_ENTRY = 1.0
SIZED_SUGGESTIONS = ("maintain", "reduce")


@dataclass
class SizingInput:
    id: str
    theme: str
    card_status: str
    suggestion: str
    conviction: int
    R: float | None
    stage: int | None
    current: float | None
    stop: float


@dataclass
class Sizing:
    id: str
    theme: str
    base: float
    conv_mult: float = 0.0
    asym_mult: float = 0.0
    stage_mult: float = 0.0
    raw: float = 0.0
    risk_cap: float | None = None
    per_thesis_cap: float = 0.0
    capped: float = 0.0
    theme_scale: float = 1.0
    total_scale: float = 1.0
    weight: float = 0.0
    binding: str = ""
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base": self.base,
            "conv_mult": self.conv_mult,
            "asym_mult": round(self.asym_mult, 6),
            "stage_mult": self.stage_mult,
            "raw": round(self.raw, 6),
            "risk_cap": None if self.risk_cap is None else round(self.risk_cap, 6),
            "per_thesis_cap": self.per_thesis_cap,
            "capped": round(self.capped, 6),
            "theme_scale": round(self.theme_scale, 6),
            "total_scale": round(self.total_scale, 6),
            "weight": self.weight,
            "binding": self.binding,
            "reasons": list(self.reasons),
        }


def asym_mult(R: float | None, divisor: float) -> float:
    if R is None or R < MIN_R_FOR_ENTRY:
        return 0.0
    return min(1.0, max(0.0, R / divisor))


def risk_cap(loss_per_thesis: float, current: float | None, stop: float) -> float | None:
    """손절 시 손실 한도 비중. 기준 지표가 양수 가격이 아니면(금리차·YoY 등 0 이하) 정의되지 않아 None."""
    if current is None or current <= 0 or stop <= 0:
        return None
    dist = abs(current - stop)
    if dist == 0:
        return 0.0
    return loss_per_thesis / dist * current


def floor6(x: float) -> float:
    """소수 6자리 내림 (반올림 오차로 합계가 상한을 넘지 않게). 1e-9 는 부동소수 표현 오차 보정."""
    return math.floor(x * 1e6 + 1e-9) / 1e6


def size_one(
    x: SizingInput, preset: RiskPreset, rules: SizingRules, asym_divisor: float | None = None
) -> Sizing:
    s = Sizing(x.id, x.theme, base=preset.base, per_thesis_cap=preset.per_thesis_cap)
    if x.card_status != "active":
        s.reasons.append(f"카드 상태 {x.card_status} — 비중 산정 제외")
        s.binding = "status"
        return s
    if x.suggestion not in SIZED_SUGGESTIONS:
        s.reasons.append(f"상태 제안 {x.suggestion} — 비중 0")
        s.binding = "suggestion"
        return s
    s.conv_mult = float(rules.conv_mult[x.conviction])
    s.asym_mult = asym_mult(x.R, asym_divisor or rules.asym_divisor)
    if x.stage is None:
        s.stage_mult = 1.0
        s.reasons.append("단계 미확인 — 단계 배수 1.0")
    else:
        s.stage_mult = float(rules.stage_mult[x.stage])
    s.raw = s.base * s.conv_mult * s.asym_mult * s.stage_mult
    s.risk_cap = risk_cap(preset.loss_per_thesis, x.current, x.stop)
    if x.R is None:
        s.reasons.append("R 계산 불가 — 비중 0")
    elif x.R < MIN_R_FOR_ENTRY:
        s.reasons.append(f"R {x.R:.2f} < {MIN_R_FOR_ENTRY:g} — 비대칭 조건 미충족 (제안 비중 0)")
    if x.stage == 2:
        s.reasons.append("단계 2(괴리 확대) — 신규 제안 비중 0")
    if s.conv_mult == 0:
        s.reasons.append("확신도 0 — 비중 0")
    options = [("formula", s.raw), ("per_thesis_cap", s.per_thesis_cap)]
    if x.current is None:
        options = [("current_missing", 0.0)]
        s.reasons.append("기준 지표 현재값 결측 — 비중 0")
    elif s.risk_cap is not None:
        options.insert(1, ("risk_cap", s.risk_cap))
    else:
        s.reasons.append("기준 지표가 양수 가격이 아니라 risk_cap 계산 불가 — 가설 상한만 적용")
    s.binding, s.capped = min(options, key=lambda kv: kv[1])  # 동률이면 앞쪽(공식)이 이긴다
    return s


def size_all(
    inputs: list[SizingInput],
    preset: RiskPreset,
    rules: SizingRules,
    enabled: bool = True,
    asym_divisor: float | None = None,
) -> tuple[list[Sizing], dict[str, Any]]:
    """asym_divisor: 비대칭 배수 분모 (settings.hammer.min_asymmetry_R, 없으면 sizing.asym_divisor)."""
    rows = [size_one(x, preset, rules, asym_divisor) for x in sorted(inputs, key=lambda i: i.id)]
    by_theme: dict[str, list[Sizing]] = defaultdict(list)
    for r in rows:
        by_theme[r.theme].append(r)
    theme_scaled: list[str] = []
    for theme in sorted(by_theme):
        total = sum(r.capped for r in by_theme[theme])
        if total > preset.correlated_cap + 1e-12:
            k = preset.correlated_cap / total
            theme_scaled.append(theme)
            for r in by_theme[theme]:
                if r.capped > 0:
                    r.theme_scale = k
                    r.binding = "correlated_cap"
                    r.reasons.append(
                        f"같은 테마({theme}) 합산 {total:.2%} > {preset.correlated_cap:.0%} — 비례 축소"
                    )
    pre_total = sum(r.capped * r.theme_scale for r in rows)
    cap_total = preset.hammer_total_cap if enabled else 0.0
    k_total = 1.0
    if pre_total > cap_total + 1e-12:
        k_total = 0.0 if pre_total == 0 else cap_total / pre_total
        for r in rows:
            if r.capped > 0:
                r.total_scale = k_total
                r.binding = "hammer_total_cap" if enabled else "hammer_disabled"
                r.reasons.append(
                    f"망치 합산 {pre_total:.2%} > 상한 {cap_total:.0%} — 비례 축소"
                    if enabled
                    else "망치 비활성 (settings.hammer.enabled = false)"
                )
    for r in rows:
        r.weight = floor6(r.capped * r.theme_scale * r.total_scale)
    themes = {t: round(sum(r.weight for r in by_theme[t]), 6) for t in sorted(by_theme)}
    summary = {
        "enabled": enabled,
        "total_weight": round(sum(r.weight for r in rows), 6),
        "pre_cap_total": round(pre_total, 6),
        "hammer_total_cap": cap_total,
        "per_thesis_cap": preset.per_thesis_cap,
        "correlated_cap": preset.correlated_cap,
        "leveraged_cap": preset.leveraged_cap,
        "loss_per_thesis": preset.loss_per_thesis,
        "base": preset.base,
        "asym_divisor": asym_divisor or rules.asym_divisor,
        "by_theme": themes,
        "theme_scaled": theme_scaled,
        "total_scale": round(k_total, 6),
        "basis": "1배 수단 기준 노출",
    }
    return rows, summary
