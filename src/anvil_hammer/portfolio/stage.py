"""파이프라인 `portfolio` 단계 (P4, 사양서 §6).

입력: 모루 `tables/anvil_candidates.csv`, 망치 요약(`ctx.artifacts["hammer"]` 또는 snapshot.json), 직전 호 snapshot.
산출물: `tables/portfolio_proposal.csv`, `tables/portfolio_diff.csv`, `ctx.artifacts["portfolio"]`.
다음 호의 diff 입력이 되도록 `artifacts.portfolio` 에 종목별 비중(`anvil`)과 가설 상태(`hammer`)를 남긴다.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import pandas as pd
import yaml

from anvil_hammer.hammer.stage import jsonable, write_csv
from anvil_hammer.portfolio import costs, diff
from anvil_hammer.portfolio.allocate import Allocation, allocate

if TYPE_CHECKING:
    from anvil_hammer.pipeline import RunContext

log = logging.getLogger(__name__)

TABLES = {
    "proposal": "tables/portfolio_proposal.csv",
    "diff": "tables/portfolio_diff.csv",
}
PROPOSAL_COLUMNS = [
    "kind", "id", "name", "sector", "weight", "rank", "anvil_score", "margin_of_safety",
    "qualitative_status", "haircut", "retained", "binding", "instruments", "note",
]  # fmt: skip
CANDIDATES = "tables/anvil_candidates.csv"


def load_artifact(ctx: RunContext, name: str) -> dict[str, Any] | None:
    """이번 실행의 산출물, 없으면 저장된 snapshot.json 에서 읽는다 (`render` 단독 실행용)."""
    if name in ctx.artifacts:
        return ctx.artifacts[name]
    try:
        data = json.loads((ctx.output_dir / "snapshot.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    art = (data.get("artifacts") or {}).get(name)
    return art if isinstance(art, dict) else None


def read_table(ctx: RunContext, rel: str) -> pd.DataFrame | None:
    """CSV 표 (결측 표기 '—'·빈 칸 모두 NaN). 파일이 없으면 None."""
    path = ctx.output_dir / rel
    if not path.is_file():
        return None
    try:
        return pd.read_csv(path, na_values=["—"], dtype={"ticker": str, "id": str})
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _hedge(ctx: RunContext, hammer: dict[str, Any]) -> dict[str, Any] | None:
    """Risk-Off 헤지 가설 초안(P3 가 만든 `D-…-hedge-kospi`) — 제안 항목으로만 표시한다."""
    if not ((hammer.get("regime") or {}).get("hedge_suggested")):
        return None
    for did in hammer.get("drafts") or []:
        if "-hedge-" not in did:
            continue
        info: dict[str, Any] = {"id": did, "title": "Risk-Off 국면 모루 베타 헤지 가설 초안"}
        path = ctx.output_dir / "hammer" / "drafts" / f"{did}.yaml"
        try:
            card = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            info["title"] = card.get("title", info["title"])
            info["stop"], info["target"] = card.get("stop"), card.get("target")
        except (OSError, yaml.YAMLError):
            pass
        return info
    return None


def proposal_frame(
    alloc: Allocation, hammer: dict[str, Any], hedge: dict[str, Any] | None
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for p in alloc.positions:
        note = "; ".join(
            x
            for x in (
                p.binding,
                (
                    "LLM 판정(사람 미검토) — 비중 감액"
                    if p.haircut and p.qualitative_status == "LLM 판정"
                    else ("정성 검토 미완료 — 비중 감액" if p.haircut else "")
                ),
                "회전율 억제로 유지" if p.retained else "",
            )
            if x
        )
        rows.append(
            {
                "kind": "모루", "id": p.ticker, "name": p.name, "sector": p.sector,
                "weight": p.weight, "rank": p.rank, "anvil_score": p.anvil_score,
                "margin_of_safety": p.margin_of_safety, "qualitative_status": p.qualitative_status,
                "haircut": p.haircut, "retained": p.retained, "binding": p.binding or None,
                "instruments": None, "note": note or None,
            }
        )  # fmt: skip
    for t in (hammer or {}).get("theses") or []:
        if (t.get("weight") or 0) <= 0:
            continue
        rows.append(
            {
                "kind": "망치", "id": t["id"], "name": t["title"], "sector": t.get("theme"),
                "weight": t["weight"], "instruments": "; ".join(
                    f"{i['ticker']} {i['name']}" for i in t.get("instruments") or []
                ) or None,
                "note": "; ".join(
                    x
                    for x in (
                        "LLM 가설(사람 미검토)" if t.get("source") == "llm" else "",
                        t.get("suggestion_label") or "",
                    )
                    if x
                ) or None,
            }
        )  # fmt: skip
    if hedge:
        rows.append(
            {
                "kind": "헤지 제안", "id": hedge["id"], "name": hedge["title"],
                "sector": "kospi_beta", "weight": None,
                "note": "초안 — 헤지 비율·수단·활성화는 사용자가 정함 (비중에 미포함)",
            }
        )  # fmt: skip
    rows.append(
        {"kind": "현금", "id": "CASH", "name": "현금", "weight": alloc.cash_weight,
         "note": f"국면 {alloc.regime_label} 목표 {alloc.cash_target:.1%}"
         + (f" + 상한 미배정 {alloc.unallocated:.1%}p" if alloc.unallocated > 1e-9 else "")}
    )  # fmt: skip
    df = pd.DataFrame(rows, columns=PROPOSAL_COLUMNS)
    for c in ("haircut", "retained"):
        df[c] = df[c].astype("boolean")
    return df


def scale_hammer(hammer: dict[str, Any], scale: float) -> dict[str, Any]:
    """망치 총량을 줄였을 때(§5.6 총량 ↔ §6.1 현금 목표) 가설별 제안 비중에 같은 비율을 곱한다 (합 = 망치 총량)."""
    if scale >= 1.0 or not hammer:
        return hammer
    out = dict(hammer)
    out["theses"] = [
        {**t, "weight": float(t.get("weight") or 0.0) * scale} for t in hammer.get("theses") or []
    ]
    return out


def portfolio_stage(ctx: RunContext) -> None:
    cfg = ctx.config
    hammer = load_artifact(ctx, "hammer") or {}
    cands = read_table(ctx, CANDIDATES)
    prev = diff.load_previous(cfg, ctx.asof)
    alloc = allocate(cands, hammer, cfg, diff.held_tickers(prev))
    hedge = _hedge(ctx, hammer)
    hammer = scale_hammer(hammer, alloc.hammer_scale)

    prop = proposal_frame(alloc, hammer, hedge)
    cand_tickers = set() if cands is None or cands.empty else set(cands["ticker"].astype(str))
    names = (
        {}
        if cands is None or cands.empty
        else dict(zip(cands["ticker"].astype(str), cands["name"], strict=True))
    )
    markets = (
        {}
        if cands is None or cands.empty
        else dict(zip(cands["ticker"].astype(str), cands["market"], strict=True))
    )
    pos_markets = {t: markets[t] for t in (p.ticker for p in alloc.positions) if t in markets}
    dtab = diff.diff_table(prev, alloc, hammer, cand_tickers, names)
    hw = {t["id"]: t.get("weight") or 0.0 for t in hammer.get("theses") or []}
    cost = costs.estimate(cfg, alloc, prev, hw, markets)

    write_csv(prop, ctx.output_dir / TABLES["proposal"])
    write_csv(dtab, ctx.output_dir / TABLES["diff"])

    ctx.artifacts["portfolio"] = jsonable(
        {
            "asof": ctx.asof.isoformat(),
            "status": "ok" if cands is not None else "unavailable",
            "regime": alloc.regime_label,
            "cash_target": alloc.cash_target,
            "weights": {
                "anvil": alloc.anvil_weight,
                "hammer": alloc.hammer_weight,
                "cash": alloc.cash_weight,
            },
            "anvil": {p.ticker: p.weight for p in alloc.positions},
            "names": {p.ticker: p.name for p in alloc.positions},
            "markets": pos_markets,
            "hammer": diff.hammer_state(hammer),
            "positions": [
                {
                    "ticker": p.ticker,
                    "name": p.name,
                    "sector": p.sector,
                    "rank": p.rank,
                    "weight": p.weight,
                    "binding": p.binding,
                    "haircut": p.haircut,
                    "retained": p.retained,
                }
                for p in alloc.positions
            ],  # fmt: skip
            "sector_weights": alloc.sector_weights,
            "excluded": alloc.excluded,
            "min_holdings_met": alloc.min_holdings_met,
            "unallocated": alloc.unallocated,
            "hedge": hedge,
            "costs": cost,
            "previous": None if prev is None else prev["asof"],
            "diff_counts": (
                {}
                if dtab.empty
                else {str(k): int(v) for k, v in dtab["change"].value_counts().items()}
            ),
            "notes": alloc.notes,
            "tables": dict(TABLES),
        }
    )
    log.info(
        "포트폴리오: 모루 %d종목 %.1f%% / 망치 %.1f%% / 현금 %.1f%%",
        len(alloc.positions),
        alloc.anvil_weight * 100,
        alloc.hammer_weight * 100,
        alloc.cash_weight * 100,
    )


__all__ = ["load_artifact", "portfolio_stage", "read_table"]
