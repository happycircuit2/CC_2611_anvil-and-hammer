"""모루 관문 — AND 조건 (사양서 §4.3). 점수 계산 **전에** 모두 통과해야 "모루 후보"가 된다.

- 일반 트랙: Q1 평균 ROE, Q2 적자 연도 수, F1 순차입금/EBITDA(순현금이면 자동 통과), F2 이자보상배율,
  C2 현금 전환율, C1 오너 어닝 > 0, M2 N년 주식 수 희석.
- 금융 트랙 (은행·보험·증권·지주): Q1 평균 ROE, Q2 ROE 표준편차, PBR, 배당 연속 연수.
  자본적정성(BIS·RBC·NCR)은 P1 데이터에 없어 적용하지 않는다 (부록에 명시).

경계값은 **포함**이다: `≥ 최소값`, `≤ 최대값` 이면 통과 (부동소수 오차 `EPS` 허용).
각 관문 결과는 pass / fail / na(판정 불가) 이고, 종목 판정은
fail 이 하나라도 있으면 "탈락", 그 외 na 가 있으면 "판정 불가", 모두 pass 면 "통과" 다.
탈락·판정 불가 사유는 (종목, 관문) 단위로 모두 기록해 부록 표(anvil_gate_failures.csv)에 쓴다.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd

from anvil_hammer.anvil.universe import FINANCIAL, GENERAL
from anvil_hammer.config import AnvilRules

EPS = 1e-12
PASS, FAIL, NA = "pass", "fail", "na"
STATUS_PASS, STATUS_FAIL, STATUS_NA = "통과", "탈락", "판정 불가"


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _x(x: float) -> str:
    return f"{x:.2f}배"


def _n(x: float) -> str:
    return f"{x:.0f}"


@dataclass(frozen=True)
class Gate:
    id: str
    code: str
    label: str
    column: str
    op: str  # ">=" | "<=" | ">"
    threshold: float
    fmt: Callable[[float], str]

    def judge(self, value: float) -> str:
        if value is None or math.isnan(value):
            return NA
        if self.op == ">=":
            return PASS if value >= self.threshold - EPS else FAIL
        if self.op == "<=":
            return PASS if value <= self.threshold + EPS else FAIL
        if self.op == ">":
            return PASS if value > self.threshold else FAIL
        raise AssertionError(self.op)


def general_gates(rules: AnvilRules) -> list[Gate]:
    g = rules.gates
    gates = [
        Gate("roe_mean_min", "Q1", "평균 ROE", "roe_mean", ">=", g.roe_mean_min, _pct),
        Gate("loss_years_max", "Q2", "적자 연도 수", "loss_years", "<=", g.loss_years_max, _n),
        Gate(
            "net_debt_to_ebitda_max",
            "F1",
            "순차입금/EBITDA",
            "net_debt_to_ebitda",
            "<=",
            g.net_debt_to_ebitda_max,
            _x,
        ),
        Gate(
            "interest_coverage_min",
            "F2",
            "이자보상배율",
            "interest_coverage",
            ">=",
            g.interest_coverage_min,
            _x,
        ),
        Gate("ocf_to_ni_min", "C2", "현금 전환율", "ocf_to_ni", ">=", g.ocf_to_ni_min, _x),
    ]
    if g.owner_earnings_positive:
        gates.append(
            Gate(
                "owner_earnings_positive",
                "C1",
                "오너 어닝",
                "owner_earnings",
                ">",
                0.0,
                lambda v: f"{v / 1e8:,.0f}억 원",
            )
        )
    gates.append(
        Gate(
            "share_dilution_max",
            "M2",
            "주식 수 증가율",
            "share_change",
            "<=",
            g.share_dilution_max,
            _pct,
        )
    )
    return gates


def financial_gates(rules: AnvilRules) -> list[Gate]:
    f = rules.financial_gates
    return [
        Gate("fin_roe_mean_min", "Q1", "평균 ROE", "roe_mean", ">=", f.roe_mean_min, _pct),
        Gate("fin_roe_std_max", "Q2", "ROE 표준편차", "roe_std", "<=", f.roe_std_max, _pct),
        Gate("fin_pbr_max", "V3", "PBR", "pbr", "<=", f.pbr_max, _x),
        Gate(
            "fin_dividend_streak_min",
            "M3",
            "배당 연속 연수",
            "div_streak",
            ">=",
            f.dividend_streak_min_years,
            _n,
        ),
    ]


def _symbol(op: str) -> tuple[str, str]:
    """(통과 기준 표기, 탈락 시 부등호)."""
    return {">=": ("≥", "<"), "<=": ("≤", ">"), ">": (">", "≤")}[op]


def evaluate(
    metrics: pd.DataFrame, tracks: pd.Series, why: pd.DataFrame, rules: AnvilRules
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """관문 판정.

    반환: (종목별 요약, 관문별 상세)
    - 요약 열: ticker, gate_status, gates_failed, gates_na
    - 상세 열: ticker, track, gate, code, label, value, threshold, result, reason (모든 관문 × 종목)
    """
    reason_of = {(r.ticker, r.column): r.reason for r in why.itertuples(index=False)}
    by_track = {GENERAL: general_gates(rules), FINANCIAL: financial_gates(rules)}
    detail, summary = [], []
    for row in metrics.sort_values("ticker", kind="mergesort").itertuples(index=False):
        t = row.ticker
        track = tracks[t]
        failed, na = [], []
        for gate in by_track[track]:
            value = float(getattr(row, gate.column))
            result = gate.judge(value)
            ok_sym, bad_sym = _symbol(gate.op)
            crit = f"기준 {ok_sym} {gate.fmt(gate.threshold)}"
            if gate.id == "net_debt_to_ebitda_max":
                nd = float(row.net_debt)
                if not math.isnan(nd) and nd <= 0:
                    result = PASS  # 순현금 기업은 자동 통과 (§4.3)
                    reason = "순현금 — 자동 통과"
                elif result == NA and not math.isnan(nd) and not math.isnan(float(row.ebitda)):
                    result = FAIL  # 순차입 상태인데 EBITDA ≤ 0
                    reason = f"순차입 {nd / 1e8:,.0f}억 원인데 EBITDA ≤ 0"
                else:
                    reason = ""
            else:
                reason = ""
            if not reason:
                if result == PASS:
                    reason = f"{gate.fmt(value)} ({crit})"
                elif result == FAIL:
                    reason = f"{gate.label} {gate.fmt(value)} {bad_sym} {gate.fmt(gate.threshold)}"
                else:
                    cause = reason_of.get((t, gate.column), "지표 결측")
                    reason = f"{gate.label} 판정 불가: {cause}"
            detail.append(
                {
                    "ticker": t,
                    "track": track,
                    "gate": gate.id,
                    "code": gate.code,
                    "label": gate.label,
                    "value": value,
                    "threshold": float(gate.threshold),
                    "result": result,
                    "reason": reason,
                }
            )
            if result == FAIL:
                failed.append(gate.code)
            elif result == NA:
                na.append(gate.code)
        status = STATUS_FAIL if failed else (STATUS_NA if na else STATUS_PASS)
        summary.append(
            {
                "ticker": t,
                "gate_status": status,
                "gates_failed": ",".join(failed),
                "gates_na": ",".join(na),
            }
        )
    det_cols = ["ticker", "track", "gate", "code", "label", "value", "threshold", "result"]
    det = pd.DataFrame(detail, columns=[*det_cols, "reason"])
    summ = pd.DataFrame(summary, columns=["ticker", "gate_status", "gates_failed", "gates_na"])
    return summ, det
