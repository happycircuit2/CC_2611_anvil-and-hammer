"""보고서 입력 수집 — 저장된 산출물(snapshot.json·tables/*.csv)과 fetch 캐시에서 읽는다.

`render` 명령은 이 모듈만으로 PDF 를 다시 만든다 (모루·망치·포트폴리오를 다시 계산하지 않는다).
결측은 모두 허용한다 — 섹션은 "—" 또는 '데이터 결측' 으로 표시되고 보고서는 끝까지 만들어진다.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import TYPE_CHECKING, Any

import pandas as pd

from anvil_hammer.errors import DataUnavailable
from anvil_hammer.portfolio.stage import load_artifact, read_table
from anvil_hammer.utils.dates import issue_month

if TYPE_CHECKING:
    from anvil_hammer.pipeline import RunContext

log = logging.getLogger(__name__)

TABLE_PATHS = {
    "dashboard": "tables/macro_dashboard.csv",
    "regime_components": "tables/regime_components.csv",
    "policy": "tables/policy_checks.csv",
    "candidates": "tables/anvil_candidates.csv",
    "gate_failures": "tables/anvil_gate_failures.csv",
    "proposal": "tables/portfolio_proposal.csv",
    "diff": "tables/portfolio_diff.csv",
    "holdings_review": "tables/anvil_holdings_review.csv",
    "instruments": "tables/instrument_candidates.csv",
}


def records(df: pd.DataFrame | None) -> list[dict[str, Any]]:
    """DataFrame → dict 목록 (NaN → None, 열 순서·행 순서 유지)."""
    if df is None or df.empty:
        return []
    out = df.astype(object).where(df.notna(), None)
    return out.to_dict("records")


def macro_series(ctx: RunContext, ids: list[str]) -> dict[str, pd.Series | None]:
    """차트용 매크로 시계열 (fetch 캐시의 macro). 캐시가 없으면 전부 None."""
    from anvil_hammer.data.fetch import load_dataset  # 무거운 import 는 필요할 때만

    try:
        macro = load_dataset(ctx, "macro")
    except DataUnavailable:
        return dict.fromkeys(ids)
    out: dict[str, pd.Series | None] = {}
    for sid in ids:
        sub = macro[macro["series_id"] == sid]
        if sub.empty:
            out[sid] = None
            continue
        s = sub.sort_values("date", kind="mergesort").set_index(pd.to_datetime(sub["date"]))[
            "value"
        ]
        out[sid] = s.astype("float64")
    # 파생 지표(한미 금리차)는 캐시에 없으므로 구성요소에서 계산
    if "us_kr_rate_gap" in out and out["us_kr_rate_gap"] is None:
        a, b = (
            macro[macro["series_id"] == k].sort_values("date", kind="mergesort")
            for k in ("fed_funds", "bok_base_rate")
        )
        if not a.empty and not b.empty:
            sa = a.set_index(pd.to_datetime(a["date"]))["value"]
            sb = b.set_index(pd.to_datetime(b["date"]))["value"]
            idx = sa.index.union(sb.index)
            out["us_kr_rate_gap"] = (sa.reindex(idx).ffill() - sb.reindex(idx).ffill()).dropna()
    return out


class Inputs:
    """보고서가 쓰는 모든 입력 (결측이면 빈 값)."""

    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self.asof: date = ctx.asof
        self.issue = issue_month(ctx.asof)
        self.fetch = load_artifact(ctx, "fetch") or {}
        self.anvil = load_artifact(ctx, "anvil") or {}
        self.hammer = load_artifact(ctx, "hammer") or {}
        self.portfolio = load_artifact(ctx, "portfolio") or {}
        self.tables = {k: read_table(ctx, rel) for k, rel in TABLE_PATHS.items()}
        self.full_rescreen = ctx.full_rescreen

    def table(self, name: str) -> list[dict[str, Any]]:
        return records(self.tables.get(name))

    def frame(self, name: str) -> pd.DataFrame:
        df = self.tables.get(name)
        return pd.DataFrame() if df is None else df
