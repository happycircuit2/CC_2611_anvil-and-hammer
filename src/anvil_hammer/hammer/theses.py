"""가설 카드 평가 (사양서 §5.5) — 카드를 읽어 현재 데이터로 상태를 평가한다. 카드 파일은 고치지 않는다.

매 호 계산
- **기준 지표(ref_metric)**: entry_ref·target·stop 이 표시된 지표. 카드 `ref_metric` → `theme` 이 지표 id 이면
  그것 → 첫 `close/level` 반증 규칙의 지표 순으로 정한다. 현재값 = asof 이하 마지막 관측.
- **비대칭 R**: s = +1(long) / −1(short), reward = s·(target − current), risk = s·(current − stop),
  R = reward / risk. (short 은 부호 반전 — 식으로는 long 과 같은 (target − current)/(current − stop) 이다.)
  risk ≤ 0 → 손절선 도달(R 없음), reward ≤ 0 → 목표 도달(R = 0).
- **반증**: 규칙(`rules.py`)을 하나라도 충족하면 `falsified = True`. 모두 평가 불가면 None("—").
- **경과**: (asof − created) / 7 주. 숏 가설은 인버스(일일 재조정) 수단뿐이라 최대 보유를
  min(카드 max_holding_weeks, leveraged_max_holding_weeks) 로 강제한다.
- **손익**: s·(current / entry_ref − 1) — 기준 지표 기준(수단 수익률 아님).
- **단계**: 테마 단계(§5.3 b)를 가설 방향으로 추정.
- **상태 제안** (위에서부터 첫 일치)
  | 제안 | 조건 |
  |---|---|
  | close (종료 검토) | 카드가 closed |
  | exit-review (철수 검토) | 반증 조건 충족 · 손절선 도달 · 최대 보유 기간 초과 |
  | close (종료 검토) | 목표 도달 |
  | reduce (축소 검토) | 단계 2(괴리 확대) · R < 1 |
  | maintain (유지) | 그 밖 |
- **review_log 항목**: 카드 파일을 덮어쓰지 않고 산출물(`hammer/review_log.yaml`)로 낸다. 사용자가 확인 후 붙인다.

자동 가설 초안(§5.5 선택): 불균형 플래그(|Z| ≥ 2) 지표마다 평균 회귀 가정의 `status: draft` 카드를 만든다.
활성화(확신도·수단·방향 확정)는 사용자만 한다 — 초안의 확신도는 0 이라 그대로 활성화해도 비중은 0.
Risk-Off 국면이면 §6.1 헤지 가설 초안(KOSPI200 인버스 1배로 모루 베타 일부 헤지)을 함께 낸다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd
import yaml

from anvil_hammer.config import StageRules, ThesisCard
from anvil_hammer.errors import ConfigError
from anvil_hammer.hammer.indicators import IndicatorRow, MacroPanel, label
from anvil_hammer.hammer.reflexivity import StageEstimate, estimate_stage
from anvil_hammer.hammer.rules import Rule, RuleResult, evaluate_rule, parse_rule

SUGGESTION_LABELS = {
    "maintain": "유지 (조건 유지)",
    "reduce": "축소 검토",
    "exit-review": "철수 검토",
    "close": "종료 검토",
}


def parse_card_rules(card: ThesisCard) -> list[Rule]:
    return [
        parse_rule(f.rule, where=f"가설 {card.id} falsification[{i}] ({f.metric})")
        for i, f in enumerate(card.falsification)
    ]


def resolve_ref_metric(
    card: ThesisCard, rules: list[Rule], known: set[str]
) -> tuple[str | None, str]:
    if card.ref_metric:
        return card.ref_metric, "ref_metric"
    if card.theme in known:
        return card.theme, "theme"
    for f, r in zip(card.falsification, rules, strict=True):
        if r.field == "level":
            return f.metric, "falsification"
    return None, ""


def check_card(
    card: ThesisCard, rules: list[Rule], known: set[str], theme_keys: set[str] | None = None
) -> None:
    """알 수 없는 지표 id·수단 테마 키는 오타일 가능성이 커서 설정 오류로 멈춘다."""
    bad = sorted({f.metric for f in card.falsification} - known)
    if card.ref_metric and card.ref_metric not in known:
        bad.append(card.ref_metric)
    if bad:
        raise ConfigError(
            f"가설 {card.id}: 알 수 없는 지표 {sorted(set(bad))} "
            "(hammer_rules.yaml 지표 id 또는 보조 시리즈 kospi)"
        )
    if theme_keys is not None:
        unknown = sorted(set(card.instrument_candidates) - theme_keys)
        if unknown:
            raise ConfigError(
                f"가설 {card.id}: instrument_candidates 의 {unknown} 는 instruments.yaml 테마가 아님 "
                f"(가능: {sorted(theme_keys)})"
            )


def check_ref_sign(card: ThesisCard, ref: str | None, stage_rules: StageRules) -> None:
    """기준 지표가 테마 가격 시리즈면 그 부호(price_sign)와 카드 ref_sign 이 같아야 한다."""
    sig = stage_rules.themes.get(card.theme)
    if ref is None or sig is None or sig.price != ref or sig.price_sign == card.ref_sign:
        return
    raise ConfigError(
        f"가설 {card.id}: 기준 지표 {ref} 는 {card.theme} 테마 수단과 반대로 움직인다 "
        f"(stages.themes.{card.theme}.price_sign = {sig.price_sign}) — 카드에 "
        f"ref_sign: {sig.price_sign} 를 지정하고 entry_ref·target·stop 순서를 맞출 것"
    )


def compute_r(
    direction: str | int, current: float | None, target: float, stop: float
) -> tuple[float | None, bool | None, bool | None]:
    """(R, 손절선 도달, 목표 도달). direction: "long"/"short" 또는 기준 지표 방향 부호(+1/−1)."""
    if current is None:
        return None, None, None
    s = float(direction) if isinstance(direction, int) else (1.0 if direction == "long" else -1.0)
    reward = s * (target - current)
    risk = s * (current - stop)
    if risk <= 0:
        return None, True, reward <= 0
    if reward <= 0:
        return 0.0, False, True
    return reward / risk, False, False


@dataclass
class ThesisEval:
    card: ThesisCard
    rules: list[Rule]
    ref_metric: str | None
    ref_source: str
    current: float | None = None
    current_date: str | None = None
    R: float | None = None
    stop_hit: bool | None = None
    target_hit: bool | None = None
    pnl: float | None = None
    pnl_points: float | None = None
    results: list[RuleResult] = field(default_factory=list)
    falsified: bool | None = None
    elapsed_weeks: float = 0.0
    max_weeks: int = 0
    over_holding: bool = False
    stage: StageEstimate | None = None
    suggestion: str = "maintain"
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def triggered(self) -> list[RuleResult]:
        return [r for r in self.results if r.triggered]

    @property
    def unknown(self) -> list[RuleResult]:
        return [r for r in self.results if r.triggered is None]


def suggest(ev: ThesisEval) -> tuple[str, list[str]]:
    c = ev.card
    if c.status == "closed":
        return "close", ["카드 상태 closed"]
    reasons = []
    if ev.falsified:
        reasons += [f"반증 조건 충족: {r.metric} {r.rule.text}" for r in ev.triggered]
    if ev.stop_hit:
        reasons.append(f"손절선 도달 (현재 {ev.current:g}, stop {c.stop:g})")
    if ev.over_holding:
        reasons.append(f"최대 보유 기간 초과 ({ev.elapsed_weeks:.1f}주 > {ev.max_weeks}주)")
    if reasons:
        return "exit-review", reasons
    if ev.target_hit:
        return "close", [f"목표 도달 (현재 {ev.current:g}, target {c.target:g})"]
    if ev.stage is not None and ev.stage.stage == 2:
        reasons.append("단계 2(괴리 확대) — 기존 포지션 축소 검토 대상")
    if ev.R is not None and ev.R < 1:
        reasons.append(f"R {ev.R:.2f} < 1 — 비대칭 소멸")
    if reasons:
        return "reduce", reasons
    return "maintain", ["반증·손절·기간 조건 미충족"]


def evaluate_card(
    card: ThesisCard,
    panel: MacroPanel,
    stage_rules: StageRules,
    asof: date,
    leveraged_max_weeks: int,
    theme_keys: set[str] | None = None,
    leveraged_only: bool = False,
) -> ThesisEval:
    """카드 하나 평가. leveraged_only: 통과한 수단 후보가 레버리지·인버스뿐인지 (최대 보유 단축)."""
    rules = parse_card_rules(card)
    known = panel.known_ids()
    check_card(card, rules, known, theme_keys)
    ref, src = resolve_ref_metric(card, rules, known)
    check_ref_sign(card, ref, stage_rules)
    ev = ThesisEval(card, rules, ref, src)
    if ref is None:
        ev.notes.append("기준 지표를 정할 수 없음 — ref_metric 지정 필요 (R·손익 '—')")
    else:
        v, ts = panel.last(ref)
        if v is None:
            ev.notes.append(f"기준 지표 {ref} 결측 — R·손익 '—'")
        else:
            ev.current, ev.current_date = v, ts.strftime("%Y-%m-%d")
            if panel.is_stale(ref):
                ev.notes.append(f"기준 지표 {ref} 오래된 값 ({ev.current_date})")
    s = card.ref_direction
    ev.R, ev.stop_hit, ev.target_hit = compute_r(s, ev.current, card.target, card.stop)
    if ev.current is not None:
        ev.pnl_points = s * (ev.current - card.entry_ref)
        if card.entry_ref > 0 and ev.current > 0:
            ev.pnl = s * (ev.current / card.entry_ref - 1.0)
        else:
            ev.notes.append("기준 지표가 0 이하라 손익률 '—' (pnl_points 는 기준 지표 단위 차이)")
    if theme_keys is not None and card.theme not in theme_keys:
        ev.notes.append(f"테마 {card.theme} 는 instruments.yaml 에 없음 — 수단 후보 없음")
    ev.results = [
        evaluate_rule(panel, f.metric, r) for f, r in zip(card.falsification, rules, strict=True)
    ]
    known_results = [r.triggered for r in ev.results if r.triggered is not None]
    ev.falsified = any(known_results) if known_results else None
    if ev.unknown:
        ev.notes.append(f"평가 불가 반증 규칙 {len(ev.unknown)}개 ('—')")
    ev.elapsed_weeks = round((asof - card.created).days / 7.0, 1)
    if ev.elapsed_weeks < 0:
        ev.notes.append("created 가 기준일 이후")
    ev.max_weeks = card.max_holding_weeks
    if card.direction == "short" or leveraged_only:
        ev.max_weeks = min(card.max_holding_weeks, leveraged_max_weeks)
        if ev.max_weeks < card.max_holding_weeks:
            why = (
                "숏(인버스) 수단" if card.direction == "short" else "1배 후보 없음(레버리지 수단만)"
            )
            ev.notes.append(f"{why} — 일일 재조정 상품이라 최대 보유 {ev.max_weeks}주로 단축")
    ev.over_holding = ev.elapsed_weeks > ev.max_weeks
    direction = 1 if card.direction == "long" else -1
    ev.stage = estimate_stage(
        panel, card.theme, stage_rules.themes.get(card.theme), stage_rules, direction
    )
    ev.suggestion, ev.reasons = suggest(ev)
    return ev


def review_log_entry(ev: ThesisEval, asof: date, weight: float) -> dict[str, Any]:
    """카드의 review_log 에 붙일 항목 (config.ReviewLogEntry: date·status 필수, 나머지 자유)."""
    return {
        "date": asof.isoformat(),
        "status": ev.suggestion,
        "card_status": ev.card.status,
        "ref_metric": ev.ref_metric,
        "current": None if ev.current is None else round(ev.current, 6),
        "pnl": None if ev.pnl is None else round(ev.pnl, 6),
        "pnl_points": None if ev.pnl_points is None else round(ev.pnl_points, 6),
        "R": None if ev.R is None else round(ev.R, 4),
        "falsified": ev.falsified,
        "triggered": [f"{r.metric}: {r.rule.text}" for r in ev.triggered],
        "stage": None if ev.stage is None else ev.stage.stage,
        "weight": weight,
    }


# --------------------------------------------------------------------------- 초안
def _round(x: float) -> float:
    return float(f"{x:.6g}")


def draft_from_imbalance(
    row: IndicatorRow, asof: date, theme_keys: set[str], max_weeks: int = 26
) -> ThesisCard | None:
    """불균형 지표 → 평균 회귀 가정 초안 카드 (status: draft, conviction 0). 오래된 값이면 만들지 않는다."""
    if not row.imbalance or row.z is None or row.z_mean is None or not row.z_std or row.stale:
        return None
    z, mu, sd, lvl = row.z, row.z_mean, row.z_std, row.level
    assert lvl is not None
    up = z > 0
    direction = "short" if up else "long"
    target = mu + sd if up else mu - sd  # Z ±1 까지 부분 회귀
    stop = lvl + 0.5 * sd if up else lvl - 0.5 * sd
    theme = row.id if row.id in theme_keys else "unassigned"
    z_stop = round(z + 1.0, 2) if up else round(z - 1.0, 2)
    rule = f"z >= {z_stop}" if up else f"z <= {z_stop}"
    basis = "Z 창" if row.z_years is None else f"최근 {row.z_years:g}년"
    short = " (이력이 Z 창보다 짧음)" if row.short_history else ""
    data = {
        "id": f"D-{asof:%Y%m%d}-{row.id}",
        "title": f"{row.label} 불균형 (Z {z:+.2f}) — 평균 회귀 가설 초안",
        "created": asof,
        "status": "draft",
        "direction": direction,
        "theme": theme,
        "hypothesis": (
            f"{row.label}이(가) {basis} 평균 대비 {z:+.2f}σ 로 불균형 플래그가 켜졌다{short}. "
            f"평균 쪽으로 되돌아온다는 가정의 자동 초안이며(기준 지표 {row.id} 기준 {direction}), "
            "방향·수단·확신도·가격 수준은 사용자가 검토해 정한다. 검토 대상일 뿐 매매 권유가 아니다."
        ),
        "evidence": [row.id],
        "catalysts": [],
        "falsification": [{"metric": row.id, "rule": rule}],
        "instrument_candidates": [theme] if theme in theme_keys else [],
        "ref_metric": row.id,
        "entry_ref": _round(lvl),
        "target": _round(target),
        "stop": _round(stop),
        "conviction": 0,
        "max_holding_weeks": max_weeks,
        "review_log": [],
    }
    return ThesisCard.model_validate(data)


def hedge_draft(
    panel: MacroPanel, asof: date, leveraged_max_weeks: int, theme_keys: set[str]
) -> ThesisCard | None:
    """Risk-Off 국면의 §6.1 헤지 가설 초안 (KOSPI200 인버스 1배, 모루 베타 일부 헤지)."""
    lvl, _ = panel.last("kospi")
    if lvl is None:
        return None
    stop = lvl * 1.05
    data = {
        "id": f"D-{asof:%Y%m%d}-hedge-kospi",
        "title": "Risk-Off 국면 모루 베타 헤지 가설 초안",
        "created": asof,
        "status": "draft",
        "direction": "short",
        "theme": "kospi_beta",
        "hypothesis": (
            "국면 판정이 Risk-Off 다. 모루 보유 종목을 팔지 않고 KOSPI200 인버스(1배)로 모루 베타 일부를 "
            "헤지하는 방안을 검토 대상으로 제시한다(세금·회전율 절감, 장기 보유 유지 — 사양서 §6.1). "
            "헤지 비율·수단·확신도는 사용자가 정한다."
        ),
        "evidence": ["kospi_200dma_gap", "vkospi"],
        "catalysts": [],
        "falsification": [{"metric": "kospi", "rule": f"close > {_round(stop):g} for 5 days"}],
        "instrument_candidates": ["kospi_beta"] if "kospi_beta" in theme_keys else [],
        "ref_metric": "kospi",
        "entry_ref": _round(lvl),
        "target": _round(lvl * 0.90),
        "stop": _round(stop),
        "conviction": 0,
        "max_holding_weeks": leveraged_max_weeks,
        "review_log": [],
    }
    return ThesisCard.model_validate(data)


def drafts_for(
    rows: list[IndicatorRow], cards: list[ThesisCard], asof: date, theme_keys: set[str]
) -> list[ThesisCard]:
    """불균형 지표 초안 — 이미 그 지표를 기준·근거로 쓰는 카드가 있으면 만들지 않는다."""
    covered: set[str] = set()
    for c in cards:
        covered |= set(c.evidence) | {f.metric for f in c.falsification}
        if c.ref_metric:
            covered.add(c.ref_metric)
    out = []
    for r in rows:
        if r.id in covered:
            continue
        card = draft_from_imbalance(r, asof, theme_keys)
        if card is not None:
            out.append(card)
    return sorted(out, key=lambda c: c.id)


def card_yaml(card: ThesisCard) -> str:
    data = card.model_dump(mode="python", exclude_none=True)
    header = (
        "# 자동 생성 가설 초안 (status: draft) — 검토 대상이며 매매 권유가 아님.\n"
        "# 활성화하려면 내용을 검토·수정해 theses/ 로 옮기고 status: active, conviction 을 직접 정한다.\n"
    )
    return header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)


def rule_summary(results: list[RuleResult]) -> str:
    def mark(r: RuleResult) -> str:
        return {True: "충족", False: "미충족", None: "—"}[r.triggered]

    return " | ".join(f"{label(r.metric)} {r.rule.text}: {mark(r)}" for r in results)


def frame_value(v: Any) -> Any:
    return None if v is None or (isinstance(v, float) and pd.isna(v)) else v
