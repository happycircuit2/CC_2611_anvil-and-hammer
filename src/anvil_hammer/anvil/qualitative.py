"""정성 체크리스트 반영과 자동 근거 (사양서 §4.6, ADR-0009).

- 판정 출처는 둘이다: 사용자가 쓴 `qualitative/{ticker}.yaml` 과 LLM 판정(`llm_judge`). **사용자 판정이 항상
  우선**한다 — 완료된 사용자 파일은 그대로, 일부만 채운 파일은 채운 칸을 살리고 빈 칸만 LLM 판정으로 보탠다.
  코드는 사용자 파일을 쓰거나 고치지 않는다.
- 상태: 사용자 판정만으로 판정 필드가 모두 채워지면 "완료", LLM 판정이 섞여 채워지면 "LLM 판정"(사람 미검토),
  그 밖은 "정성 검토 미완료". 포트폴리오 단계(P4)는 각각 감액 없음 / `llm_qualitative_haircut` /
  `unreviewed_qualitative_haircut` 만큼 비중을 줄인다(§6.1).
- 부정 판정(지배구조 위험 높음, 해자 지속 낮음 등)은 후보에서 빼지 않고 `qualitative_flags` 경고로만 보여 준다.
- 자동 근거는 P1 데이터로 가능한 범위만: 기업가치 제고 계획(밸류업) 공시, 자사주 취득·소각, 유상증자,
  분할·무상증자, 배당 결정 공시 건수와 최근 일자. 근거 열은 `ev_` 접두사로 판정 열과 구분한다.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from anvil_hammer.config import QualitativeReview

STATUS_DONE = "완료"
STATUS_LLM = "LLM 판정"
STATUS_TODO = "정성 검토 미완료"
SOURCE_USER, SOURCE_LLM, SOURCE_MIXED = "사용자", "LLM", "사용자+LLM"

EVENT_TYPES = ("buyback", "cancel", "issue", "split", "dividend")


def merge_review(
    user: QualitativeReview | None, llm: QualitativeReview | None
) -> tuple[QualitativeReview | None, str | None]:
    """(합친 판정, 출처). 사용자 완료 판정은 그대로, 일부만 채운 파일은 빈 칸만 LLM 값으로 채운다."""
    if user is not None and (user.is_complete or llm is None):
        return user, SOURCE_USER
    if llm is None:
        return None, None
    if user is None:
        return llm, SOURCE_LLM
    data = llm.model_dump()
    filled = {k: v for k, v in user.model_dump().items() if v not in (None, "", [])}
    data.update(filled)
    return QualitativeReview(**data), SOURCE_MIXED


def negative_flags(r: QualitativeReview | None) -> list[str]:
    """부정 판정 경고 (후보 제외가 아니라 표시만)."""
    if r is None:
        return []
    out = []
    if r.governance_risk == "high":
        out.append("지배구조 위험 높음")
    if r.moat_durable_10y is False:
        out.append("해자 10년 지속 어려움")
    if r.capital_allocation == "poor":
        out.append("자본배분 미흡")
    if r.management_candor is False:
        out.append("경영진 솔직성 의문")
    if r.circle_of_competence is False:
        out.append("사업 이해 어려움(능력범위 밖)")
    return out


def review_table(
    tickers: list[str],
    reviews: dict[str, QualitativeReview],
    llm_reviews: dict[str, QualitativeReview] | None = None,
    llm_triggers: dict[str, list[str]] | None = None,
) -> pd.DataFrame:
    """종목별 정성 검토 상태. 매도 조건(`sell_triggers`)은 사용자 기록만 — LLM 제안은 `llm_sell_triggers`."""
    llm_reviews = llm_reviews or {}
    llm_triggers = llm_triggers or {}
    recs = []
    for t in sorted(tickers):
        user = reviews.get(t)
        r, source = merge_review(user, llm_reviews.get(t))
        done = bool(r and r.is_complete)
        status = (STATUS_DONE if source == SOURCE_USER else STATUS_LLM) if done else STATUS_TODO
        flags = negative_flags(r)
        recs.append(
            {
                "ticker": t,
                "qualitative_status": status,
                "qualitative_complete": done,
                "qualitative_source": source or "",
                "qualitative_file": user is not None,
                "reviewed_at": r.reviewed_at.isoformat() if r and r.reviewed_at else None,
                "moat_durable_10y": r.moat_durable_10y if r else None,
                "governance_risk": r.governance_risk if r else None,
                "capital_allocation": r.capital_allocation if r else None,
                "qualitative_flags": "; ".join(flags),
                "qualitative_summary": (r.business_summary if r else "") or "",
                "sell_trigger_count": len(user.sell_triggers) if user else 0,
                "sell_triggers": " | ".join(user.sell_triggers) if user else "",
                "llm_sell_triggers": " | ".join(llm_triggers.get(t, []))
                if source in (SOURCE_LLM, SOURCE_MIXED)
                else "",
            }
        )
    return pd.DataFrame(recs, columns=REVIEW_COLUMNS)


REVIEW_COLUMNS = [
    "ticker",
    "qualitative_status",
    "qualitative_complete",
    "qualitative_source",
    "qualitative_file",
    "reviewed_at",
    "moat_durable_10y",
    "governance_risk",
    "capital_allocation",
    "qualitative_flags",
    "qualitative_summary",
    "sell_trigger_count",
    "sell_triggers",
    "llm_sell_triggers",
]


def auto_evidence(
    tickers: list[str],
    corp_actions: pd.DataFrame | None,
    disclosures: pd.DataFrame | None,
    asof: date,
    years: int,
) -> tuple[pd.DataFrame, dict[str, str | None]]:
    """종목별 자동 근거와 근거 기간 (최근 `years` 년, asof 이후 공시는 쓰지 않는다).

    공시 캐시는 매 호 병합돼 길어지므로 기간을 고정해야 건수가 호마다 비교 가능하다.
    """
    ts = pd.Timestamp(asof)
    since = ts - pd.DateOffset(years=years)
    out = pd.DataFrame({"ticker": pd.Series(sorted(tickers), dtype=object)})
    window: dict[str, str | None] = {"corp_actions_from": None, "disclosures_from": None}
    for ty in EVENT_TYPES:
        out[f"ev_{ty}_count"] = 0
    out["ev_last_cancel"] = None
    if corp_actions is not None and not corp_actions.empty:
        ca = corp_actions.copy()
        ca["date"] = pd.to_datetime(ca["date"])
        ca = ca[(ca["date"] <= ts) & (ca["date"] >= since)]
        if not ca.empty:
            window["corp_actions_from"] = ca["date"].min().date().isoformat()
        counts = ca.groupby(["ticker", "type"], sort=True).size()
        for ty in EVENT_TYPES:
            m = {t: int(n) for (t, k), n in counts.items() if k == ty}
            out[f"ev_{ty}_count"] = out["ticker"].map(m).fillna(0).astype("int64")
        last_cancel = ca[ca["type"] == "cancel"].groupby("ticker")["date"].max()
        out["ev_last_cancel"] = out["ticker"].map(
            {t: d.date().isoformat() for t, d in last_cancel.items()}
        )
    out["ev_value_up"] = False
    out["ev_value_up_date"] = None
    if disclosures is not None and not disclosures.empty:
        d = disclosures.copy()
        d["rcept_dt"] = pd.to_datetime(d["rcept_dt"])
        d = d[(d["rcept_dt"] <= ts) & (d["rcept_dt"] >= since)]
        if not d.empty:
            window["disclosures_from"] = d["rcept_dt"].min().date().isoformat()
        vu = d[d["category"] == "value_up"].groupby("ticker")["rcept_dt"].max()
        out["ev_value_up"] = out["ticker"].isin(vu.index)
        out["ev_value_up_date"] = out["ticker"].map(
            {t: x.date().isoformat() for t, x in vu.items()}
        )
    return out, window
