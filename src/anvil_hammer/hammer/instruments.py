"""망치 수단 후보 선별 (사양서 §5.7) — KRX ETP 마스터에서 테마 키워드·배율로 자동 선별.

종목코드를 하드코딩하지 않는다. 절차:
1. **일치**: 공백 제거·대문자로 바꾼 기초지수명(underlying) 또는 상품명에 `underlying_keywords` 중 하나가
   있고 `exclude_keywords` 는 없으며, 배율(leverage)이 테마 `leverage` 목록에 있는 상품.
2. **필터** (`selection_rules`, 결측은 탈락): 순자산(ETN 은 지표가치총액) ≥ `min_aum_krw`,
   20일 평균 거래대금 ≥ `min_avg_value_20d_krw`, |괴리율| ≤ 기초자산별 상한(국내 `max_abs_tracking_gap_domestic`, 해외 `..._overseas`).
   국내/해외는 KRX ETP 데이터에 구분 필드가 없어 기초지수명·상품명 키워드로 상품마다 판정한다 (`underlying_market`).
3. **정렬**: (테마, 배율) 묶음 안에서 `prefer` 순서 — 총보수 낮은 순(결측은 뒤), 거래대금 많은 순 — 마지막은
   종목코드 (결정성). 통과 상품에만 `rank` 1, 2, … 를 매긴다.
4. **표시**: ETN 은 발행사·만기(Open API 미제공 → "—")와 신용위험 경고. 레버리지·인버스(배율 ≠ 1)는
   일일 재조정 변동성 손실 경고와 최대 보유 `leveraged_max_holding_weeks`(기본 8주). ±2배 수단은 프리셋
   `leveraged_cap` 이 0 이면 `preset_allowed = False`.

가설별 후보는 카드의 `instrument_candidates`(없으면 `theme`) 테마에서 방향(롱 → 배율 > 0, 숏 → 배율 < 0)에
맞는 통과 상품을 |배율| 작은 순 → rank 순으로 고른다 (1배 우선 — 레버리지는 단기 전술 수단).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer.config import Instruments

LEVERAGED_ETP_NOTICE = (
    "레버리지·인버스 ETF/ETN 은 일일 수익률을 추종하도록 매일 재조정되어, 장기 보유 시 기초지수 수익률 × 배율과 "
    "성과가 달라질 수 있습니다(변동성 손실). 개인투자자가 레버리지 ETP 를 매수하려면 금융투자협회 사전교육 이수와 "
    "증권사 기본예탁금 등 요건이 적용될 수 있으며, 세부 요건은 발간 시점에 증권사·금융투자협회 안내로 확인해야 합니다. "
    "이 목록은 조건 충족 여부를 보여 주는 검토 대상이며 매수 권유가 아닙니다."
)
ETN_NOTICE = (
    "ETN 은 발행사 신용위험과 조기상환·만기 조건이 있습니다. 발행사 공시에서 만기를 확인하세요."
)

CANDIDATE_COLUMNS = [
    "theme",
    "leverage",
    "rank",
    "eligible",
    "preset_allowed",
    "ticker",
    "name",
    "type",
    "underlying",
    "direction",
    "currency_hedged",
    "aum",
    "avg_value_20d",
    "tracking_gap",
    "underlying_market",
    "tracking_gap_limit",
    "expense_ratio",
    "close",
    "issuer",
    "maturity",
    "max_holding_weeks",
    "fail_reasons",
    "warnings",
]


def norm(text: Any) -> str:
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return ""
    return re.sub(r"\s+", "", str(text)).upper()


def _contains_any(hay: pd.Series, needles: list[str]) -> pd.Series:
    keys = [norm(k) for k in needles if norm(k)]
    if not keys:
        return pd.Series(False, index=hay.index)
    return hay.map(lambda h: any(k in h for k in keys))


def match_theme(etp: pd.DataFrame, theme: Any) -> pd.DataFrame:
    """테마 키워드·제외어·배율로 일치하는 행 (원본 행 순서 유지)."""
    if etp is None or etp.empty:
        return pd.DataFrame(columns=list(etp.columns) if etp is not None else [])
    hay = etp["underlying"].map(norm) + "|" + etp["name"].map(norm)
    hit = _contains_any(hay, theme.underlying_keywords)
    if theme.exclude_keywords:
        hit &= ~_contains_any(hay, theme.exclude_keywords)
    hit &= etp["leverage"].isin(list(theme.leverage))
    return etp[hit]


def _f(v: Any) -> float | None:
    if v is None or pd.isna(v):
        return None
    return float(v)


def _issuer(r: Any) -> str | None:
    """ETN 발행사 (etp_master 의 추가 열 — 없거나 결측이면 None)."""
    v = getattr(r, "issuer", None)
    if r.type != "ETN" or v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    return str(v) or None


def underlying_market(underlying: Any, name: Any, rules: Any) -> str:
    """상품별 기초자산 시장 — '해외' 또는 '국내' (domestic_keywords 우선, 해외 키워드가 없으면 국내)."""
    hay = norm(underlying) + "|" + norm(name)
    if any(k in hay for k in (norm(x) for x in rules.domestic_keywords) if k):
        return "국내"
    if any(k in hay for k in (norm(x) for x in rules.overseas_keywords) if k):
        return "해외"
    return "국내"


def gap_limit_for(market: str, rules: Any) -> float:
    return (
        rules.max_abs_tracking_gap_overseas
        if market == "해외"
        else rules.max_abs_tracking_gap_domestic
    )


def _row_checks(r: Any, rules: Any, gap_limit: float) -> list[str]:
    fails = []
    aum, val, gap = _f(r.aum), _f(r.avg_value_20d), _f(r.tracking_gap)
    if aum is None:
        fails.append("순자산 결측")
    elif aum < rules.min_aum_krw:
        fails.append(f"순자산 {aum / 1e8:,.0f}억 < {rules.min_aum_krw / 1e8:,.0f}억")
    if val is None:
        fails.append("거래대금 결측")
    elif val < rules.min_avg_value_20d_krw:
        fails.append(
            f"20일 평균 거래대금 {val / 1e8:,.1f}억 < {rules.min_avg_value_20d_krw / 1e8:,.0f}억"
        )
    if gap is None:
        fails.append("괴리율 결측")
    elif abs(gap) > gap_limit + 1e-12:
        fails.append(f"|괴리율| {abs(gap):.2%} > {gap_limit:.2%}")
    return fails


def _warnings(r: Any, lev_weeks: int, leveraged_cap: float) -> list[str]:
    out = []
    lev = int(r.leverage)
    name = norm(r.name) + norm(r.underlying)
    if lev != 1:
        out.append(
            f"레버리지·인버스(일일 재조정) — 장기 보유 시 변동성 손실, 최대 보유 {lev_weeks}주"
        )
    if abs(lev) >= 2:
        if "3X" in name:
            out.append("상품명상 3배 — 스키마 배율은 ±2로 표시됨")
        out.append(
            "현재 프리셋에서 ±2배 수단 비중 0"
            if leveraged_cap <= 0
            else f"±2배 수단 합산 상한 {leveraged_cap:.0%}"
        )
    if r.type == "ETN":
        out.append(f"ETN 발행사({_issuer(r) or '—'}) 신용위험·조기상환 조건 확인, 만기 —")
    return out


def screen(
    etp: pd.DataFrame | None, cfg: Instruments, lev_weeks: int, leveraged_cap: float
) -> pd.DataFrame:
    """모든 테마의 일치 상품 표 (통과·탈락 모두, 탈락 사유 포함)."""
    rules = cfg.selection_rules
    recs: list[dict[str, Any]] = []
    for theme_name in sorted(cfg.themes):
        if etp is None or etp.empty:
            break
        theme = cfg.themes[theme_name]
        for r in match_theme(etp, theme).itertuples(index=False):
            market = underlying_market(r.underlying, r.name, rules)
            gap_limit = gap_limit_for(market, rules)
            fails = _row_checks(r, rules, gap_limit)
            lev = int(r.leverage)
            recs.append(
                {
                    "theme": theme_name,
                    "leverage": lev,
                    "eligible": not fails,
                    "preset_allowed": not (abs(lev) >= 2 and leveraged_cap <= 0),
                    "ticker": str(r.ticker),
                    "name": str(r.name),
                    "type": str(r.type),
                    "underlying": None if pd.isna(r.underlying) else str(r.underlying),
                    "direction": "long" if lev > 0 else "short",
                    "currency_hedged": None
                    if pd.isna(r.currency_hedged)
                    else bool(r.currency_hedged),
                    "aum": _f(r.aum),
                    "avg_value_20d": _f(r.avg_value_20d),
                    "tracking_gap": _f(r.tracking_gap),
                    "underlying_market": market,
                    "tracking_gap_limit": gap_limit,
                    "expense_ratio": _f(r.expense_ratio),
                    "close": _f(getattr(r, "close", None)),
                    "issuer": _issuer(r),
                    "maturity": None,  # KRX Open API 미제공
                    "max_holding_weeks": lev_weeks if lev != 1 else None,
                    "fail_reasons": "; ".join(fails),
                    "warnings": "; ".join(_warnings(r, lev_weeks, leveraged_cap)),
                }
            )
    if not recs:
        return pd.DataFrame(columns=CANDIDATE_COLUMNS)
    df = pd.DataFrame(recs)
    for c in ("aum", "avg_value_20d", "tracking_gap", "expense_ratio", "close"):
        df[c] = df[c].astype("float64")
    df["max_holding_weeks"] = df["max_holding_weeks"].astype("Int64")
    return _rank(df, rules.prefer)[CANDIDATE_COLUMNS]


def _rank(df: pd.DataFrame, prefer: list[str]) -> pd.DataFrame:
    """(테마, 배율) 묶음마다 통과 상품을 선호 순으로 정렬해 rank 1.. 를 매긴다 (탈락은 뒤, rank 없음)."""
    by, asc = ["theme", "leverage", "_failed"], [True, True, True]
    for p in prefer:
        if p == "lower_expense_ratio":
            by.append("expense_ratio")
            asc.append(True)
        elif p == "higher_liquidity":
            by.append("avg_value_20d")
            asc.append(False)
    by.append("ticker")
    asc.append(True)
    out = df.assign(_failed=~df["eligible"].astype(bool))
    out = out.sort_values(by, ascending=asc, na_position="last", kind="mergesort")
    out = out.reset_index(drop=True)
    ranks = out[~out["_failed"]].groupby(["theme", "leverage"], sort=False).cumcount() + 1
    out["rank"] = pd.array([pd.NA] * len(out), dtype="Int64")
    out.loc[ranks.index, "rank"] = ranks.to_numpy()
    return out.drop(columns="_failed")


@dataclass(frozen=True)
class Pick:
    ticker: str
    name: str
    type: str
    leverage: int
    theme: str
    warnings: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "name": self.name,
            "type": self.type,
            "leverage": self.leverage,
            "theme": self.theme,
            "warnings": self.warnings,
        }


def for_thesis(cands: pd.DataFrame, themes: list[str], direction: str, top: int = 3) -> list[Pick]:
    """가설 방향에 맞는 통과 후보 (|배율| 작은 순 → rank 순)."""
    if cands.empty:
        return []
    sign = 1 if direction == "long" else -1
    c = cands[
        cands["theme"].isin(themes)
        & cands["eligible"]
        & cands["preset_allowed"]
        & (np.sign(cands["leverage"]) == sign)
    ].copy()
    if c.empty:
        return []
    c["abs_lev"] = c["leverage"].abs()
    c["theme_order"] = c["theme"].map({t: i for i, t in enumerate(themes)})
    c = c.sort_values(["abs_lev", "rank", "theme_order", "ticker"], kind="mergesort")
    return [
        Pick(r.ticker, r.name, r.type, int(r.leverage), r.theme, r.warnings)
        for r in c.head(top).itertuples(index=False)
    ]


def coverage_notes(etp: pd.DataFrame | None) -> list[str]:
    """일치 판정에 필요한 정보가 비어 후보가 조용히 사라질 수 있는 경우를 알린다."""
    if etp is None or etp.empty:
        return []
    notes = []
    if etp["underlying"].isna().all():
        notes.append(
            "ETP 마스터에 기초지수(underlying)가 없음 (대체 원천) — 상품명으로만 일치 판정, "
            "'KODEX 200'·'KODEX 인버스' 처럼 이름에 키워드가 없는 상품은 후보에서 빠짐"
        )
    if (etp["type"] == "ETN").sum() == 0:
        notes.append("ETP 마스터에 ETN 이 없음 (대체 원천) — ETF 만 선별")
    return notes


def theme_summary(cands: pd.DataFrame, themes: list[str]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for t in sorted(themes):
        g = cands[cands["theme"] == t] if not cands.empty else cands
        out[t] = {"matched": len(g), "eligible": int(g["eligible"].sum()) if len(g) else 0}
    return out
