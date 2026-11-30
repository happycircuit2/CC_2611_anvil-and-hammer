"""모루 정량 지표 Q1~Q5, C1~C2, F1~F2, M1~M3, V1~V3 (사양서 §4.2). V4 는 `valuation.py`.

재무는 반드시 `data.pit.point_in_time(df, asof)` 결과(= asof 에 알 수 있었던 최신 정정본)를 받는다.
연간 지표는 종목별 최근 `n_years` 사업연도(유니버스 단계의 `fy_start..latest_fy`)로 계산한다.

결측 원칙: 계산에 필요한 값이 없으면 지표를 NaN 으로 두고, **왜 NaN 인지**를 `why` 표
(ticker, column, reason)에 남긴다. 관문 단계가 이 사유로 "판정 불가"를 설명한다.

정의 (보고서 부록에 그대로 싣는 가정)
- ROE_t = 순이익_t / 평균자기자본(기초·기말). 기초 자본이 없으면 기말 자본. 평균자기자본 ≤ 0 이면 NaN.
- Q2 표준편차는 모표준편차(ddof=0) — 관측된 N년의 흔들림을 기술하는 값.
- Q3 ROIC_t = 영업이익 × (1 − t) / (자기자본 + 총차입금 − 현금). 투하자본 ≤ 0(대규모 순현금)이면 NaN.
- C1 오너 어닝 = 순이익 + 감가상각비 − 유지 CAPEX. 유지 CAPEX = min(CAPEX, 감가상각비)
  또는 감가상각비 × k (설정). 감가상각비·CAPEX 가 결측이면 **보수적 하한**을 쓴다:
  min 규칙에서는 OE = NI + max(D − CAPEX, 0) ≥ NI 이고, k ≤ 1 규칙에서는 OE = NI + D(1 − k) ≥ NI
  이므로 하한은 순이익이다(`oe_lower_bound = True`). k > 1 이면 하한이 없어 NaN.
- C2 현금 전환율 = Σ영업현금흐름 / Σ순이익 (N년 합계). 연도별 비율의 평균은 적자·소액 이익 연도에
  폭주하므로 합계 비율을 쓴다. Σ순이익 ≤ 0 이면 NaN.
- F1 EBITDA = 영업이익 + 감가상각비. 감가상각비 결측이면 영업이익(하한)을 써서 비율을 보수적으로 키운다.
- F2 이자비용 0(또는 결측이면서 차입금 0)이면 상한값 `COVERAGE_CAP` 으로 둔다 (CSV 에 inf 를 쓰지 않음).
- M1 1달러 테스트 = (시총_asof − 시총_asof−k년) / Σ(순이익 − 배당금 지급)_최근 k년. 배당 결측은 0.
  k 는 종목별로 기준점이 있는 가장 긴 기간(≤ N, `anchor_years`).
- M2 주식 수 변화 = 상장주식수_asof / 상장주식수_asof−k년 − 1. 무상증자·분할·병합·감자와 유상증자를
  주식 수만으로는 구분할 수 없어 `share_change()` 규칙(정수배 = 액면분할 조정, 소각·유상증자 공시로 확인)
  으로 값·판정 불가(NaN)를 가른다.
- M3 배당 연속 연수(최근 연도부터 거꾸로 배당금 지급 > 0 인 연수, 최신 연도 결측이면 NaN),
  최근 N년 자사주 소각 공시 건수.
- DCF 성장률 입력 `oe_cagr` 는 양 끝 오너 어닝이 같은 기준(둘 다 하한이거나 둘 다 완전한 값)일 때만
  오너 어닝으로, 아니면 순이익으로 계산한다 (`oe_cagr_basis`).
- V1 오너 어닝 수익률 = OE / 시총, V2 = V1 − 국고채 10년(소수). 금융 트랙은 OE 대신 순이익.
- V3 EV/EBIT = (시총 + 순차입금) / 영업이익. 영업이익 ≤ 0 이면 NaN.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer.anvil.universe import FINANCIAL

COVERAGE_CAP = 1000.0
SPLIT_SUSPECT_RATIO = 1.5
SHRINK_SUSPECT_RATIO = 0.8
SPLIT_INTEGER_TOL = 0.002
MAINT_MIN = "min(capex, dep_amort)"
MAINT_K = "dep_amort * k"

METRIC_COLUMNS = [
    "roe_mean",  # Q1
    "roe_std",  # Q2
    "loss_years",  # Q2
    "roic",  # Q3
    "gpm_std",  # Q4
    "capex_to_sales",  # Q5
    "capex_to_dep",  # Q5
    "owner_earnings",  # C1 (원)
    "oe_margin",  # C1 (OE / 매출)
    "ocf_to_ni",  # C2
    "net_debt",  # F1 보조 (원)
    "ebitda",  # F1 보조 (원)
    "net_debt_to_ebitda",  # F1
    "interest_coverage",  # F2
    "one_dollar",  # M1
    "share_change",  # M2
    "div_streak",  # M3
    "cancel_count",  # M3
    "oe_yield",  # V1 (일반)
    "earnings_yield",  # V1 (금융)
    "ktb_spread",  # V2
    "ev_ebit",  # V3 (일반)
    "pbr",  # V3 (금융)
    "oe_cagr",  # DCF 성장률 입력
]


@dataclass(frozen=True)
class MetricInputs:
    asof: date
    n_years: int
    maintenance_capex: str
    maintenance_k: float
    tax_rate: float
    min_years: int
    ktb_10y_pct: float  # 국고채 10년 (%). 결측이면 NaN
    dilution_band: float = 0.10  # M2 관문 기준 (anvil_rules.gates.share_dilution_max)


def latest_macro(macro: pd.DataFrame | None, series_id: str, asof: date) -> tuple[float, Any]:
    """asof 이전 마지막 관측값 (값, 날짜). 없으면 (NaN, None)."""
    if macro is None or macro.empty:
        return float("nan"), None
    m = macro[(macro["series_id"] == series_id) & macro["value"].notna()].copy()
    m["date"] = pd.to_datetime(m["date"])
    m = m[m["date"] <= pd.Timestamp(asof)].sort_values("date", kind="mergesort")
    if m.empty:
        return float("nan"), None
    last = m.iloc[-1]
    return float(last["value"]), last["date"].date()


# --------------------------------------------------------------------------- 수치 도우미
def _f(x: Any) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v


def _nan(x: float) -> bool:
    return isinstance(x, float) and math.isnan(x)


def _div(a: float, b: float, positive_denominator: bool = True) -> float:
    if _nan(a) or _nan(b) or b == 0 or (positive_denominator and b < 0):
        return float("nan")
    return a / b


def _mean(values: list[float], min_obs: int) -> float:
    v = [x for x in values if not _nan(x)]
    return float(np.mean(v)) if len(v) >= min_obs else float("nan")


def _std(values: list[float], min_obs: int) -> float:
    v = [x for x in values if not _nan(x)]
    return float(np.std(v, ddof=0)) if len(v) >= min_obs else float("nan")


def owner_earnings(
    ni: float, dep: float, capex: float, method: str, k: float
) -> tuple[float, bool]:
    """(오너 어닝, 하한 사용 여부). 정의는 모듈 docstring."""
    if _nan(ni):
        return float("nan"), False
    if method == MAINT_MIN:
        if _nan(dep) or _nan(capex):
            return ni, True
        return ni + dep - min(capex, dep), False
    if method == MAINT_K:
        if _nan(dep):
            return (ni, True) if k <= 1 else (float("nan"), False)
        return ni + dep - dep * k, False
    raise ValueError(f"알 수 없는 유지 CAPEX 방식: {method}")


def roe_series(rows: pd.DataFrame, years: list[int]) -> list[float]:
    """연도별 ROE (평균자기자본 기준, 기초 자본 결측 시 기말)."""
    out = []
    for y in years:
        ni = _f(rows.at[y, "net_income"]) if y in rows.index else float("nan")
        e1 = _f(rows.at[y, "equity"]) if y in rows.index else float("nan")
        e0 = _f(rows.at[y - 1, "equity"]) if (y - 1) in rows.index else float("nan")
        avg = e1 if _nan(e0) else (e0 + e1) / 2
        out.append(_div(ni, avg))
    return out


def cagr(first: float, last: float, periods: int) -> float:
    if _nan(first) or _nan(last) or first <= 0 or last <= 0 or periods <= 0:
        return float("nan")
    return (last / first) ** (1.0 / periods) - 1.0


EQUITY_JUMP = 5.0
ROE_IMPLAUSIBLE = 1.0


def data_flags(years: list[int], equity: list[float], roe: list[float]) -> list[str]:
    """계정 매핑 오류가 의심되는 값 (정보 표시용 — 계산은 바꾸지 않는다).

    자기자본이 한 해에 5배 넘게 늘거나 1/5 아래로 줄면, 또는 |ROE| > 100% 이면 표시한다.
    """
    flags = []
    for y, e0, e1 in zip(years[1:], equity[:-1], equity[1:], strict=True):
        if not _nan(e0) and not _nan(e1) and e0 > 0 and e1 > 0:
            r = e1 / e0
            if r > EQUITY_JUMP or r < 1 / EQUITY_JUMP:
                flags.append(f"자기자본 급변 {y - 1}→{y} ({r:.1f}배) — 원자료 확인")
    big = [y for y, r in zip(years, roe, strict=True) if not _nan(r) and abs(r) > ROE_IMPLAUSIBLE]
    if big:
        flags.append(f"ROE 절댓값 100% 초과 {big} — 원자료 확인")
    return flags


def share_change(
    shares: float, anchor_shares: float, events: dict[str, int], band: float
) -> tuple[float, str, str]:
    """M2 주식 수 변화 → (값, NaN 사유, 참고 메모).

    상장주식수만으로는 유상증자(희석)와 무상증자·액면분할·병합·감자·인적분할을 구분할 수 없고, 공시 이력
    (corp_actions, 기준점 이후)은 수집 기간이 짧다. 그래서
    - 비율이 정수 k ≥ 2 의 ±0.2% 안이면 액면분할(또는 1:k−1 무상증자)로 보고 분할 조정값 비율/k − 1
    - 그 밖에 비율 ≥ 1.5 이거나 분할·무상증자 공시가 있으면 → 판정 불가
    - 비율 < 0.8 이면 자사주 소각 공시가 있을 때만 그대로(소각으로 인한 감소), 없으면 병합·감자 의심 → 판정 불가
    - 증가율이 `band`(관문 기준)를 넘으면 유상증자 공시가 있을 때만 희석으로 확정, 없으면 판정 불가
    """
    ratio = _div(shares, anchor_shares)
    if _nan(ratio):
        return float("nan"), "상장주식수 결측", ""
    k = round(ratio)
    if k >= 2 and abs(ratio / k - 1) <= SPLIT_INTEGER_TOL:
        return ratio / k - 1.0, "", f"주식 수 {ratio:.2f}배 — 1:{k} 액면분할 추정, 분할 조정값 사용"
    if ratio >= SPLIT_SUSPECT_RATIO or events.get("split", 0) > 0:
        return float("nan"), f"주식 수 {ratio:.2f}배 — 액면분할·무상증자 여부 확인 필요", ""
    if ratio < SHRINK_SUSPECT_RATIO and events.get("cancel", 0) == 0:
        return float("nan"), f"주식 수 {ratio:.2f}배 — 주식 병합·감자·분할 여부 확인 필요", ""
    change = ratio - 1.0
    if change > band + 1e-12 and events.get("issue", 0) == 0:
        reason = f"주식 수 {change:+.1%} — 유상증자 공시 이력 없음, 무상증자 여부 확인 필요"
        return float("nan"), reason, ""
    return change, "", ""


def dividend_streak(dividends: list[float]) -> float:
    """최근 연도부터 거꾸로 배당금 지급 > 0 인 연수. 최신 연도가 결측이면 NaN, 중간 결측은 거기서 멈춘다."""
    if not dividends or _nan(dividends[-1]):
        return float("nan")
    streak = 0
    for dv in reversed(dividends):
        if _nan(dv) or dv <= 0:
            break
        streak += 1
    return float(streak)


# --------------------------------------------------------------------------- 종목 단위
def ticker_metrics(
    rows: pd.DataFrame,
    fy_start: int,
    latest_fy: int,
    snap: dict[str, Any],
    anchor: dict[str, Any] | None,
    events: dict[str, int],
    track: str,
    p: MetricInputs,
) -> tuple[dict[str, float], dict[str, str], dict[str, Any]]:
    """한 종목의 지표. rows = 그 종목의 연간 PIT 재무 (index=fiscal_year).

    반환: (지표 값, NaN 사유, 부가 정보)
    """
    why: dict[str, str] = {}
    years = list(range(fy_start, latest_fy + 1))
    col = {c: [_f(rows.at[y, c]) if y in rows.index else float("nan") for y in years] for c in rows}

    def last(c: str) -> float:
        return col[c][-1] if c in col else float("nan")

    m: dict[str, float] = {}
    # Q1·Q2 -------------------------------------------------------------------------------
    roe = roe_series(rows, years)
    m["roe_mean"] = float(np.mean(roe)) if not any(_nan(x) for x in roe) else float("nan")
    if _nan(m["roe_mean"]):
        why["roe_mean"] = "ROE 계산 불가 연도 있음 (평균자기자본 ≤ 0 또는 결측)"
    m["roe_std"] = _std(roe, len(years))
    if _nan(m["roe_std"]):
        why["roe_std"] = why.get("roe_mean", "ROE 결측")
    ni = col["net_income"]
    m["loss_years"] = (
        float(sum(1 for x in ni if x < 0)) if not any(_nan(x) for x in ni) else float("nan")
    )
    if _nan(m["loss_years"]):
        why["loss_years"] = "순이익 결측 연도 있음"

    # Q3 ROIC --------------------------------------------------------------------------------
    roic = []
    for op, eq, debt, cash in zip(
        col["op_income"], col["equity"], col["total_debt"], col["cash"], strict=True
    ):
        ic = eq + debt - cash
        roic.append(_div(op * (1 - p.tax_rate), ic))
    m["roic"] = _mean(roic, p.min_years)
    if _nan(m["roic"]):
        why["roic"] = (
            f"ROIC 계산 가능 연도 {p.min_years}년 미만 (영업이익·차입금·현금 결측 또는 투하자본 ≤ 0)"
        )

    # Q4·Q5 --------------------------------------------------------------------------------
    gpm = [_div(gp, rev) for gp, rev in zip(col["gross_profit"], col["revenue"], strict=True)]
    m["gpm_std"] = _std(gpm, p.min_years)
    if _nan(m["gpm_std"]):
        why["gpm_std"] = f"매출총이익률 계산 가능 연도 {p.min_years}년 미만"
    cs = [_div(c, rev) for c, rev in zip(col["capex"], col["revenue"], strict=True)]
    cd = [_div(c, d) for c, d in zip(col["capex"], col["dep_amort"], strict=True)]
    m["capex_to_sales"] = _mean(cs, p.min_years)
    m["capex_to_dep"] = _mean(cd, p.min_years)
    if _nan(m["capex_to_sales"]):
        why["capex_to_sales"] = "CAPEX·매출 결측"
    if _nan(m["capex_to_dep"]):
        why["capex_to_dep"] = "CAPEX·감가상각비 결측"

    # C1 오너 어닝 (연도별 → 최신 연도, 성장률) ------------------------------------------------
    oe, lb = [], []
    for n_, d_, c_ in zip(ni, col["dep_amort"], col["capex"], strict=True):
        v, low = owner_earnings(n_, d_, c_, p.maintenance_capex, p.maintenance_k)
        oe.append(v)
        lb.append(low)
    m["owner_earnings"] = oe[-1]
    if _nan(oe[-1]):
        why["owner_earnings"] = "순이익 또는 감가상각비 결측 (유지 CAPEX k > 1 이면 하한 없음)"
    m["oe_margin"] = _div(oe[-1], last("revenue"))
    if _nan(m["oe_margin"]):
        why["oe_margin"] = "오너 어닝 또는 매출 결측"
    # 성장률은 양 끝이 같은 기준일 때만 (하한=순이익 vs 완전한 오너 어닝을 섞으면 g 가 부풀려진다)
    if lb[0] == lb[-1]:
        m["oe_cagr"] = cagr(oe[0], oe[-1], len(years) - 1)
        cagr_basis = "owner_earnings"
    else:
        m["oe_cagr"] = cagr(ni[0], ni[-1], len(years) - 1)
        cagr_basis = "net_income"

    # C2 ---------------------------------------------------------------------------------
    pairs = [(o, n_) for o, n_ in zip(col["ocf"], ni, strict=True) if not _nan(o) and not _nan(n_)]
    if len(pairs) >= p.min_years:
        m["ocf_to_ni"] = _div(sum(o for o, _ in pairs), sum(n_ for _, n_ in pairs))
        if _nan(m["ocf_to_ni"]):
            why["ocf_to_ni"] = "N년 순이익 합계 ≤ 0"
    else:
        m["ocf_to_ni"] = float("nan")
        why["ocf_to_ni"] = f"영업현금흐름·순이익이 모두 있는 연도 {p.min_years}년 미만"

    # F1·F2 (최신 연도) ----------------------------------------------------------------------
    debt, cash, op, dep = last("total_debt"), last("cash"), last("op_income"), last("dep_amort")
    m["net_debt"] = debt - cash
    if _nan(m["net_debt"]):
        why["net_debt"] = "총차입금 또는 현금 결측"
    ebitda_lb = _nan(dep)
    m["ebitda"] = op if ebitda_lb else op + dep
    if _nan(m["net_debt"]) or _nan(m["ebitda"]) or m["ebitda"] <= 0:
        m["net_debt_to_ebitda"] = float("nan")
        why["net_debt_to_ebitda"] = why.get("net_debt") or (
            "영업이익 결측" if _nan(m["ebitda"]) else "EBITDA ≤ 0"
        )
    else:
        m["net_debt_to_ebitda"] = m["net_debt"] / m["ebitda"]
    interest = last("interest_expense")
    if not _nan(interest) and interest > 0:
        m["interest_coverage"] = min(_div(op, interest, False), COVERAGE_CAP)
        if _nan(m["interest_coverage"]):
            why["interest_coverage"] = "영업이익 결측"
    elif (not _nan(interest) and interest == 0) or (_nan(interest) and debt == 0):
        m["interest_coverage"] = COVERAGE_CAP if not _nan(op) else float("nan")
        if _nan(op):
            why["interest_coverage"] = "영업이익 결측"
    else:
        m["interest_coverage"] = float("nan")
        why["interest_coverage"] = "이자비용 결측"

    # M1·M2 -------------------------------------------------------------------------------
    mktcap = _f(snap.get("mktcap"))
    shares = _f(snap.get("shares"))
    k = int(anchor["years"]) if anchor else 0
    if anchor and k >= 1:
        ret = [
            n_ - (0.0 if _nan(dv) else dv)
            for n_, dv in zip(ni[-k:], col["dividends_paid"][-k:], strict=True)
        ]
        retained = float("nan") if any(_nan(x) for x in ret) else float(sum(ret))
        d_mcap = mktcap - _f(anchor["mktcap"])
        m["one_dollar"] = _div(d_mcap, retained)
        if _nan(m["one_dollar"]):
            why["one_dollar"] = f"누적 유보이익({k}년) ≤ 0" if not _nan(retained) else "순이익 결측"
        m2_events = {
            "split": events.get("split", 0),
            "issue": events.get("issue", 0),
            "cancel": events.get("cancel_since_anchor", 0),
        }
        m["share_change"], reason, share_note = share_change(
            shares, _f(anchor["shares"]), m2_events, p.dilution_band
        )
        if reason:
            why["share_change"] = reason
    else:
        m["one_dollar"] = m["share_change"] = float("nan")
        why["one_dollar"] = why["share_change"] = "과거 시총·주식수 기준점 없음"
        share_note = ""

    # M3 ---------------------------------------------------------------------------------
    m["div_streak"] = dividend_streak(col["dividends_paid"])
    if _nan(m["div_streak"]):
        why["div_streak"] = "최신 연도 배당금 지급액 결측"
    m["cancel_count"] = float(events.get("cancel", 0))

    # V1~V3 ------------------------------------------------------------------------------
    m["oe_yield"] = _div(oe[-1], mktcap)
    m["earnings_yield"] = _div(ni[-1], mktcap)
    base_yield = m["earnings_yield"] if track == FINANCIAL else m["oe_yield"]
    ktb = p.ktb_10y_pct / 100.0
    m["ktb_spread"] = base_yield - ktb
    if _nan(m["ktb_spread"]):
        why["ktb_spread"] = "국고채 10년 결측" if _nan(ktb) else "수익률 결측"
    if _nan(m["oe_yield"]):
        why["oe_yield"] = "오너 어닝 또는 시가총액 결측"
    ev = mktcap + m["net_debt"]
    m["ev_ebit"] = _div(ev, op)
    if _nan(m["ev_ebit"]):
        why["ev_ebit"] = "영업이익 ≤ 0 또는 순차입금 결측"
    m["pbr"] = _div(mktcap, last("equity"))
    if _nan(m["pbr"]):
        why["pbr"] = "자기자본 ≤ 0 또는 결측"

    info = {
        "data_flags": "; ".join(
            [*data_flags(years, col["equity"], roe), *([share_note] if share_note else [])]
        ),
        "oe_lower_bound": bool(lb[-1]),
        "ebitda_lower_bound": bool(ebitda_lb and not _nan(op)),
        "anchor_years": k,
        "oe_cagr_basis": cagr_basis,
        "fy_start": fy_start,
        "latest_fy": latest_fy,
        "roe_by_year": ";".join(
            f"{y}:{'' if _nan(r) else round(r, 6)}" for y, r in zip(years, roe, strict=True)
        ),
    }
    return {c: float(m[c]) for c in METRIC_COLUMNS}, why, info


INFO_COLUMNS = [
    "data_flags",
    "oe_lower_bound",
    "ebitda_lower_bound",
    "anchor_years",
    "oe_cagr_basis",
    "fy_start",
    "latest_fy",
    "roe_by_year",
]

FUND_COLUMNS = (
    "revenue",
    "gross_profit",
    "op_income",
    "net_income",
    "equity",
    "total_debt",
    "cash",
    "ocf",
    "capex",
    "dep_amort",
    "interest_expense",
    "dividends_paid",
)


def event_counts(corp_actions: pd.DataFrame | None, asof: date, since: Any) -> pd.DataFrame:
    """종목별 corp_actions 유형 건수 (since ≤ date ≤ asof). since=None 이면 전체 이력."""
    cols = ["ticker", "type", "n"]
    if corp_actions is None or corp_actions.empty:
        return pd.DataFrame(columns=cols)
    ca = corp_actions.copy()
    ca["date"] = pd.to_datetime(ca["date"])
    keep = ca["date"] <= pd.Timestamp(asof)
    if since is not None:
        keep &= ca["date"] >= pd.Timestamp(since)
    g = ca[keep].groupby(["ticker", "type"], sort=True).size().rename("n").reset_index()
    return g[cols]


def compute_metrics(
    universe: pd.DataFrame,
    annual: pd.DataFrame,
    anchor: pd.DataFrame,
    corp_actions: pd.DataFrame | None,
    p: MetricInputs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """유니버스 포함 종목의 지표 표와 NaN 사유 표 (ticker, column, reason)."""
    inc = universe[universe["included"]].sort_values("ticker", kind="mergesort")
    by_t = {t: g.set_index("fiscal_year") for t, g in annual.groupby("ticker", sort=True)}
    anc = anchor.set_index("ticker") if len(anchor) else None
    # 공시 건수(M3 소각)는 최근 N년만 — 캐시 누적 기간에 따라 점수가 흔들리지 않게
    since = pd.Timestamp(p.asof) - pd.DateOffset(years=p.n_years)
    counts = event_counts(corp_actions, p.asof, since)
    by_type = {
        ty: g.set_index("ticker")["n"].to_dict() for ty, g in counts.groupby("type", sort=True)
    }
    # 분할·무상증자·유상증자 공시는 종목별 기준점 이후만 (M2)
    m2_events = pd.DataFrame(columns=["ticker", "date", "type"])
    if corp_actions is not None and not corp_actions.empty and anc is not None:
        ca = corp_actions[["ticker", "date", "type"]].copy()
        ca["date"] = pd.to_datetime(ca["date"])
        ca = ca[ca["date"] <= pd.Timestamp(p.asof)]
        ca["since"] = ca["ticker"].map(anc["anchor_date"])
        m2_events = ca[ca["since"].notna() & (ca["date"] >= pd.to_datetime(ca["since"]))]
    m2_counts = m2_events.groupby(["ticker", "type"], sort=True).size().to_dict()

    recs, whys = [], []
    for u in inc.itertuples(index=False):
        t = u.ticker
        rows = by_t[t]
        rows = rows[[c for c in FUND_COLUMNS if c in rows.columns]]
        a = None
        if anc is not None and t in anc.index:
            a = {
                "years": int(anc.at[t, "anchor_years"]),
                "mktcap": anc.at[t, "anchor_mktcap"],
                "shares": anc.at[t, "anchor_shares"],
            }
        events = {
            "cancel": int(by_type.get("cancel", {}).get(t, 0)),  # M3 (최근 N년)
            "split": int(m2_counts.get((t, "split"), 0)),  # M2 (기준점 이후)
            "issue": int(m2_counts.get((t, "issue"), 0)),
            "cancel_since_anchor": int(m2_counts.get((t, "cancel"), 0)),
        }
        snap = {"mktcap": u.mktcap, "shares": u.shares}
        m, why, info = ticker_metrics(
            rows, int(u.fy_start), int(u.latest_fy), snap, a, events, u.track, p
        )
        recs.append({"ticker": t, **m, **info})
        whys += [{"ticker": t, "column": c, "reason": r} for c, r in sorted(why.items())]
    cols = ["ticker", *METRIC_COLUMNS, *INFO_COLUMNS]
    out = pd.DataFrame(recs, columns=cols)
    why_df = pd.DataFrame(whys, columns=["ticker", "column", "reason"])
    return out.reset_index(drop=True), why_df
