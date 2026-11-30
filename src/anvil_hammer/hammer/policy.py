"""정책-여건 충돌 체크의 정량 보조 지표 (사양서 §5.4) — **판단은 사용자가 한다.**

코드는 질문별 보조 수치를 모으고, 기계적인 "보조 신호"(`aux_flag`) 하나를 덧붙인다. 보조 신호는 아래 규칙이
참이라는 사실만 뜻하며 정책 실패 판단이 아니다. 입력이 하나라도 없으면 None("—").

| key | 질문 | 보조 수치 | 보조 신호 규칙 |
|---|---|---|---|
| bok_vs_economy | 한은 금리 경로 vs 국내 성장·물가 | 기준금리 12M 변화, CPI YoY·3M 변화, 수출 YoY·3M 변화, 실질 기준금리 | (금리 12M 인하 AND 물가 3M 상승) OR (금리 12M 인상 AND 물가·수출 3M 모두 둔화) |
| fx_defense | 환율 방어 의지 vs 능력 | 원/달러 3M 변화율·Z, 외환보유액 3M 변화율 | 원/달러 3M 상승 AND 외환보유액 3M 감소 |
| us_kr_decoupling | 한미 정책 디커플링 지속 가능성 | 한미 금리차 수준·Z, 외국인 순매수 Z, 경상수지 12M | 한미 금리차 |Z| ≥ 불균형 기준 |
| policy_narrative | 정책 서사 vs 실제 실행 (정성 위주) | KOSPI PBR·Z, KOSPI 12M 변화율, 최근 12개월 밸류업 공시 건수 | 없음 (정성) |
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from anvil_hammer.hammer.indicators import MacroPanel, label, last_valid

QUESTIONS = {
    "bok_vs_economy": "한은의 금리 경로와 국내 성장/물가가 충돌하는가?",
    "fx_defense": "환율 방어 의지와 방어 능력의 괴리가 있는가?",
    "us_kr_decoupling": "한미 정책 디커플링이 지속 가능한가?",
    "policy_narrative": "정부 정책 서사(밸류업·산업정책)와 실제 실행이 어긋나는가?",
}


@dataclass
class Metric:
    id: str
    label: str
    value: float | None
    unit: str
    as_of: str | None


@dataclass
class PolicyCheck:
    key: str
    question: str
    metrics: list[Metric] = field(default_factory=list)
    aux_flag: bool | None = None
    aux_rule: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "question": self.question,
            "metrics": [m.__dict__ for m in self.metrics],
            "aux_flag": self.aux_flag,
            "aux_rule": self.aux_rule,
            "note": self.note,
            "user_judgment": None,
        }


class _Collector:
    def __init__(self, panel: MacroPanel):
        self.p = panel

    def level(self, sid: str) -> Metric:
        v, ts = self.p.last(sid)
        return Metric(sid, label(sid), v, self.p.units.get(sid, ""), _d(ts))

    def change(self, sid: str, months: int, pct: bool = False) -> Metric:
        v, ts = last_valid(self.p.changes(sid, months, pct))
        if ts is not None and ts != self.p.series(sid).index[-1]:
            v, ts = None, None
        kind = "변화율" if pct else "변화"
        unit = "%" if pct else _delta_unit(self.p.units.get(sid, ""))
        return Metric(
            f"{sid}:chg_{months}m{'_pct' if pct else ''}",
            f"{label(sid)} {months}M {kind}",
            v,
            unit,
            _d(ts),
        )

    def z(self, sid: str) -> Metric:
        v = self.p.last_z(sid)
        _, ts = self.p.last(sid)
        return Metric(f"{sid}:z", f"{label(sid)} Z", v, "σ", _d(ts) if v is not None else None)


def _d(ts: pd.Timestamp | None) -> str | None:
    return None if ts is None else ts.strftime("%Y-%m-%d")


def _delta_unit(unit: str) -> str:
    return "%p" if unit == "%" else unit


def _all(*vals: float | None) -> bool:
    return all(v is not None for v in vals)


def checks(
    panel: MacroPanel,
    imbalance_z: float,
    disclosures: pd.DataFrame | None = None,
    asof: date | None = None,
) -> list[PolicyCheck]:
    c = _Collector(panel)
    out: list[PolicyCheck] = []

    # 1. 한은 금리 경로 vs 성장·물가
    rate12 = c.change("bok_base_rate", 12)
    cpi, cpi3 = c.level("kr_cpi_yoy"), c.change("kr_cpi_yoy", 3)
    exp, exp3 = c.level("exports_yoy"), c.change("exports_yoy", 3)
    base = c.level("bok_base_rate")
    real = Metric(
        "real_policy_rate",
        "실질 기준금리 (기준금리 − CPI YoY)",
        None if not _all(base.value, cpi.value) else base.value - cpi.value,  # type: ignore[operator]
        "%p",
        cpi.as_of,
    )
    chk = PolicyCheck(
        "bok_vs_economy", QUESTIONS["bok_vs_economy"], [base, rate12, cpi, cpi3, exp, exp3, real]
    )
    chk.aux_rule = "(금리 12M 인하 AND 물가 3M 상승) OR (금리 12M 인상 AND 물가·수출 3M 모두 둔화)"
    if _all(rate12.value, cpi3.value, exp3.value):
        r, p, e = rate12.value, cpi3.value, exp3.value
        chk.aux_flag = bool((r < 0 and p > 0) or (r > 0 and p < 0 and e < 0))  # type: ignore[operator]
    out.append(chk)

    # 2. 환율 방어 의지 vs 능력
    fx3, fxz = c.change("usdkrw", 3, pct=True), c.z("usdkrw")
    res3 = c.change("fx_reserves", 3, pct=True)
    chk = PolicyCheck(
        "fx_defense",
        QUESTIONS["fx_defense"],
        [c.level("usdkrw"), fx3, fxz, c.level("fx_reserves"), res3],
    )
    chk.aux_rule = "원/달러 3M 상승 AND 외환보유액 3M 감소"
    if _all(fx3.value, res3.value):
        chk.aux_flag = bool(fx3.value > 0 and res3.value < 0)  # type: ignore[operator]
    out.append(chk)

    # 3. 한미 디커플링
    gap, gapz = c.level("us_kr_rate_gap"), c.z("us_kr_rate_gap")
    chk = PolicyCheck(
        "us_kr_decoupling",
        QUESTIONS["us_kr_decoupling"],
        [gap, gapz, c.z("foreign_net_buy_20d"), c.level("current_account_12m")],
    )
    chk.aux_rule = f"한미 금리차 |Z| ≥ {imbalance_z:g}"
    if gapz.value is not None:
        chk.aux_flag = abs(gapz.value) >= imbalance_z
    out.append(chk)

    # 4. 정책 서사 vs 실행 (정성 위주)
    mets = [c.level("kospi_pbr"), c.z("kospi_pbr"), c.change("kospi", 12, pct=True)]
    n_valueup = _value_up_count(disclosures, asof)
    mets.append(
        Metric(
            "value_up_disclosures_12m",
            "최근 12개월 기업가치 제고 계획 공시 수",
            n_valueup,
            "건",
            None if n_valueup is None or asof is None else asof.isoformat(),
        )
    )
    chk = PolicyCheck("policy_narrative", QUESTIONS["policy_narrative"], mets)
    chk.aux_rule = "없음 — 정성 판단 항목"
    chk.note = "공시·지수 성과는 참고 수치일 뿐, 정책 실행 평가는 사용자 판단"
    out.append(chk)
    return out


def _value_up_count(disclosures: pd.DataFrame | None, asof: date | None) -> float | None:
    if disclosures is None or asof is None or disclosures.empty:
        return None
    d = disclosures
    when = pd.to_datetime(d["rcept_dt"])
    start = pd.Timestamp(asof) - pd.DateOffset(months=12)
    mask = (d["category"] == "value_up") & (when > start) & (when <= pd.Timestamp(asof))
    if "is_amendment" in d:
        mask &= ~d["is_amendment"].astype(bool)
    return float(int(mask.sum()))


def checks_frame(items: list[PolicyCheck]) -> pd.DataFrame:
    recs = []
    for chk in items:
        for m in chk.metrics:
            recs.append(
                {
                    "key": chk.key,
                    "question": chk.question,
                    "metric": m.id,
                    "label": m.label,
                    "value": m.value,
                    "unit": m.unit,
                    "as_of": m.as_of,
                    "aux_flag": chk.aux_flag,
                    "aux_rule": chk.aux_rule,
                    "user_judgment": None,
                }
            )
    return pd.DataFrame(recs)
