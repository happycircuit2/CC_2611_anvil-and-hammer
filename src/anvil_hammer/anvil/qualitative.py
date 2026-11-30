"""정성 체크리스트 반영과 자동 근거 (사양서 §4.6).

- 정성 평가는 **코드가 판정하지 않는다.** `qualitative/{ticker}.yaml` (사용자 작성)을 읽어 상태만 반영하고,
  판정 필드(해자·경영진·지배구조 등)는 어떤 경우에도 자동으로 채우거나 파일에 쓰지 않는다.
- 판정 필드가 모두 채워진 종목만 "완료", 파일이 없거나 비어 있는 항목이 있으면 "정성 검토 미완료".
  미완료 종목은 포트폴리오 단계(P4)에서 `unreviewed_qualitative_haircut` 만큼 비중을 감액한다(§6.1).
- 자동 근거는 P1 데이터로 가능한 범위만: 기업가치 제고 계획(밸류업) 공시, 자사주 취득·소각, 유상증자,
  분할·무상증자, 배당 결정 공시 건수와 최근 일자. 근거 열은 `ev_` 접두사로 판정 열과 구분한다.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from anvil_hammer.config import QualitativeReview

STATUS_DONE = "완료"
STATUS_TODO = "정성 검토 미완료"

EVENT_TYPES = ("buyback", "cancel", "issue", "split", "dividend")


def review_table(tickers: list[str], reviews: dict[str, QualitativeReview]) -> pd.DataFrame:
    """종목별 정성 검토 상태 (사용자 기입값을 그대로 옮긴다)."""
    recs = []
    for t in sorted(tickers):
        r = reviews.get(t)
        done = bool(r and r.is_complete)
        recs.append(
            {
                "ticker": t,
                "qualitative_status": STATUS_DONE if done else STATUS_TODO,
                "qualitative_complete": done,
                "qualitative_file": r is not None,
                "reviewed_at": r.reviewed_at.isoformat() if r and r.reviewed_at else None,
                "moat_durable_10y": r.moat_durable_10y if r else None,
                "governance_risk": r.governance_risk if r else None,
                "capital_allocation": r.capital_allocation if r else None,
                "sell_trigger_count": len(r.sell_triggers) if r else 0,
                "sell_triggers": " | ".join(r.sell_triggers) if r else "",
            }
        )
    return pd.DataFrame(
        recs,
        columns=[
            "ticker",
            "qualitative_status",
            "qualitative_complete",
            "qualitative_file",
            "reviewed_at",
            "moat_durable_10y",
            "governance_risk",
            "capital_allocation",
            "sell_trigger_count",
            "sell_triggers",
        ],
    )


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
