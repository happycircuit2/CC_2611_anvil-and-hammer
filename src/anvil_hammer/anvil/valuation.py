"""보수적 오너 어닝 DCF — 비관/기준/낙관 3 시나리오와 안전마진 V4 (사양서 §4.5).

    IV = Σ_{t=1..10} OE_0 (1+g)^t / (1+r)^t + TV / (1+r)^10
    TV = OE_10 (1+g_term) / (r − g_term),  OE_10 = OE_0 (1+g)^10
    g  = min(과거 N년 오너 어닝 CAGR, g_cap)      (CAGR 계산 불가 → 0, 보수적)
    r  = max(국고채10년 + equity_premium, r_floor)  (국고채 결측 → r_floor)

시나리오: 기준 (g, r) 에 `anvil_rules.valuation_scenarios` 의 이동폭을 더한다 (비관: g↓ r↑, 낙관: g↑ r↓).
시나리오 r 도 `max(r_floor, g_term + MIN_TERMINAL_SPREAD)` 아래로 내려가지 않는다 (사양서 r_floor 준수,
TV 분모 양수).

내재가치는 **자기자본 가치**(오너 어닝은 이자 차감 후)이므로 시가총액과 바로 비교한다.
`V4 = (IV_기준 − 시총) / IV_기준`. V4 ≥ `margin_of_safety_badge` 이면 "가격 매력" 배지.
결과는 점추정이 아니라 범위(비관~낙관)로 보고한다 — 보고서 문구는 "참고 범위"로만 쓴다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from anvil_hammer.config import ValuationConfig, ValuationScenarios

DCF_YEARS = 10
MIN_TERMINAL_SPREAD = 0.01
SCENARIOS = ("bear", "base", "bull")
BADGE = "가격 매력"


@dataclass(frozen=True)
class DcfParams:
    g: float
    r: float
    g_term: float
    years: int = DCF_YEARS


def dcf_value(oe0: float, p: DcfParams) -> float:
    """오너 어닝 DCF 내재가치. OE_0 ≤ 0 이거나 결측이면 NaN."""
    if oe0 is None or math.isnan(oe0) or oe0 <= 0:
        return float("nan")
    if p.r <= p.g_term:
        raise ValueError("r 은 g_term 보다 커야 한다")
    pv = 0.0
    for t in range(1, p.years + 1):
        pv += oe0 * (1 + p.g) ** t / (1 + p.r) ** t
    oe_n = oe0 * (1 + p.g) ** p.years
    tv = oe_n * (1 + p.g_term) / (p.r - p.g_term)
    return pv + tv / (1 + p.r) ** p.years


def discount_rate(ktb_10y_pct: float, v: ValuationConfig) -> tuple[float, str]:
    """(r, 근거). 국고채 10년(%)이 결측이면 r_floor."""
    if ktb_10y_pct is None or math.isnan(ktb_10y_pct):
        return v.r_floor, "국고채 10년 결측 → r_floor"
    raw = ktb_10y_pct / 100.0 + v.equity_premium
    if raw < v.r_floor:
        return v.r_floor, f"국고채 10년 {ktb_10y_pct:.2f}% + 프리미엄 < r_floor → r_floor"
    return raw, f"국고채 10년 {ktb_10y_pct:.2f}% + 프리미엄 {v.equity_premium:.1%}"


def growth_rate(oe_cagr: float, v: ValuationConfig) -> tuple[float, str]:
    if oe_cagr is None or math.isnan(oe_cagr):
        return 0.0, "오너 어닝 CAGR 계산 불가 → g = 0"
    if oe_cagr > v.g_cap:
        return v.g_cap, "g_cap 적용"
    return oe_cagr, "과거 CAGR"


def scenario_params(
    g: float, r: float, v: ValuationConfig, s: ValuationScenarios
) -> dict[str, DcfParams]:
    # 시나리오 r 도 사양서의 하한(r_floor)을 지킨다 → 기준 r 이 하한이면 낙관은 g 만 오른다
    floor = max(v.r_floor, v.g_term + MIN_TERMINAL_SPREAD)
    shifts = {"bear": s.bear, "base": None, "bull": s.bull}
    out = {}
    for name, sh in shifts.items():
        gg = g if sh is None else g + sh.g_shift
        rr = r if sh is None else r + sh.r_shift
        out[name] = DcfParams(g=gg, r=max(rr, floor), g_term=v.g_term)
    return out


def valuate(
    metrics: pd.DataFrame,
    mktcap: pd.Series,
    shares: pd.Series,
    ktb_10y_pct: float,
    v: ValuationConfig,
    s: ValuationScenarios,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """종목별 3 시나리오 내재가치·주당 가치·안전마진. 반환: (표, 공통 가정)."""
    r, r_basis = discount_rate(ktb_10y_pct, v)
    recs = []
    for row in metrics.itertuples(index=False):
        t = row.ticker
        g, g_basis = growth_rate(row.oe_cagr, v)
        params = scenario_params(g, r, v, s)
        mc = float(mktcap.get(t, np.nan))
        sh = float(shares.get(t, np.nan))
        rec: dict[str, object] = {"ticker": t, "g_base": g, "g_basis": g_basis}
        for name in SCENARIOS:
            iv = dcf_value(row.owner_earnings, params[name])
            rec[f"iv_{name}"] = iv
            rec[f"iv_per_share_{name}"] = iv / sh if sh and not math.isnan(sh) else np.nan
            rec[f"mos_{name}"] = (iv - mc) / iv if not math.isnan(iv) and iv > 0 else np.nan
        rec["margin_of_safety"] = rec["mos_base"]  # V4
        mos = rec["mos_base"]
        rec["price_badge"] = bool(
            isinstance(mos, float) and not math.isnan(mos) and mos >= v.margin_of_safety_badge
        )
        rec["valuation_note"] = (
            "오너 어닝 ≤ 0 또는 결측 — 내재가치 산정 불가" if math.isnan(rec["iv_base"]) else ""
        )
        recs.append(rec)
    cols = ["ticker", "g_base", "g_basis"]
    cols += [f"{k}_{n}" for n in SCENARIOS for k in ("iv", "iv_per_share", "mos")]
    cols += ["margin_of_safety", "price_badge", "valuation_note"]
    df = pd.DataFrame(recs, columns=cols)
    base = scenario_params(0.0, r, v, s)
    assumptions = {
        "dcf_years": DCF_YEARS,
        "r_base": r,
        "r_basis": r_basis,
        "r_bear": base["bear"].r,
        "r_bull": base["bull"].r,
        "g_cap": v.g_cap,
        "g_term": v.g_term,
        "g_shift": {"bear": s.bear.g_shift, "bull": s.bull.g_shift},
        "equity_premium": v.equity_premium,
        "r_floor": v.r_floor,
        "ktb_10y_pct": None if math.isnan(ktb_10y_pct) else ktb_10y_pct,
        "maintenance_capex": v.maintenance_capex,
        "maintenance_capex_k": v.maintenance_capex_k,
        "margin_of_safety_badge": v.margin_of_safety_badge,
    }
    return df, assumptions
