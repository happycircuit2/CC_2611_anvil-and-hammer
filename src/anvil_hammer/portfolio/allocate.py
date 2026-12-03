"""포트폴리오 배분 (사양서 §6.1) — 국면 → 현금, 망치 → 모루 순서로 비중 제안.

입력은 순수 데이터(모루 후보 표, 망치 요약 dict, 설정)이고 출력은 `Allocation` 이다. 파일 입출력은 `stage.py`.

규칙
1. 현금 = `cash_target[국면]` (국면 결측이면 Neutral — `regime.label_for_allocation`).
2. 망치 = 활성 가설 제안 비중 합(`hammer.proposed_weight`, P3 에서 총량 상한 적용 완료). 현금과 합쳐 100% 를
   넘으면 `1 − 현금` 으로 줄인다.
3. 모루 = 100% − 현금 − 망치.
4. 모루 후보 = 관문 통과(`anvil_candidates.csv`) ∩ 안전마진 ≥ 0 ∩ 정성 매도 조건 미발동.
   정성 검토 미완료는 원점수 비중을 `unreviewed_qualitative_haircut` 만큼 감액한다 (제외가 아님).
   사람이 검토하지 않은 LLM 판정은 `llm_qualitative_haircut` 만큼 감액한다 (ADR-0009).
   편입 대상 = (순위 ≤ top_n) ∪ (직전 호 보유 중이고 순위 ≤ top_n × 1.5 인 후보 — 회전율 억제, §6.2),
   8종목에 못 미치면 순위 순으로 더 채운다.
5. 비중 ∝ AnvilScore × (1 + 안전마진) × (미완료면 1 − 감액률). 종목당·업종당 상한은 **포트폴리오 전체 대비**이며
   초과분은 상한에 못 미친 종목에 다시 배분한다(워터필링). 상한 때문에 다 채우지 못한 몫은 현금으로 둔다.
   업종이 결측인 종목은 모두 하나의 '업종 미상' 묶음으로 보고 같은 업종 상한을 적용한다(보수적).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer.config import AppConfig

UNKNOWN_SECTOR = "업종 미상"
EPS = 1e-12


@dataclass
class Position:
    ticker: str
    name: str
    sector: str
    rank: int | None
    anvil_score: float | None
    margin_of_safety: float | None
    qualitative_status: str
    haircut: bool
    retained: bool  # 직전 호 보유라 회전율 억제 규칙으로 유지된 종목
    raw: float
    weight: float = 0.0
    binding: str = ""  # "" | "종목 상한" | "업종 상한"


@dataclass
class Allocation:
    regime_label: str
    cash_target: float
    hammer_weight: float
    anvil_budget: float
    hammer_scale: float = (
        1.0  # 망치 총량을 줄였을 때 가설별 제안 비중에 곱할 비율 (1.0 = 축소 없음)
    )
    positions: list[Position] = field(default_factory=list)
    excluded: list[dict[str, str]] = field(default_factory=list)
    unallocated: float = 0.0  # 상한 때문에 배정하지 못해 현금으로 넘어간 몫
    min_holdings_met: bool = True
    sector_weights: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def anvil_weight(self) -> float:
        return float(sum(p.weight for p in self.positions))

    @property
    def cash_weight(self) -> float:
        return max(0.0, 1.0 - self.anvil_weight - self.hammer_weight)


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) else f


def _sector(v: Any) -> str:
    return v.strip() if isinstance(v, str) and v.strip() else UNKNOWN_SECTOR


def fill_with_caps(
    raw: dict[str, float],
    sectors: dict[str, str],
    budget: float,
    stock_cap: float,
    sector_cap: float,
) -> tuple[dict[str, float], dict[str, str], float]:
    """raw 비례 배분 + 종목·업종 상한 워터필링. (비중, 묶인 상한, 미배정 합) 을 돌려준다."""
    w = dict.fromkeys(raw, 0.0)
    binding: dict[str, str] = {}
    frozen: set[str] = set()
    while True:
        free = [k for k in sorted(raw) if k not in frozen and raw[k] > 0]
        left = budget - sum(w.values())
        if not free or left <= EPS:
            break
        total = sum(raw[k] for k in free)
        # 각 종목이 이번 라운드에 받을 몫 → 상한 여유 안에서만 받는다
        headroom: dict[str, float] = {}
        for k in free:
            room_stock = stock_cap - w[k]
            sec = sectors[k]
            room_sector = sector_cap - sum(w[j] for j in raw if sectors[j] == sec)
            headroom[k] = max(0.0, min(room_stock, room_sector))
        # 스케일 s: 모든 종목에 s·raw 를 주되, 종목·업종 여유를 넘지 않는 최대 s
        s = left / total
        for k in free:
            s = min(s, headroom[k] / raw[k])
        by_sector: dict[str, float] = {}
        for k in free:
            by_sector[sectors[k]] = by_sector.get(sectors[k], 0.0) + raw[k]
        for sec, tot in by_sector.items():
            room = sector_cap - sum(w[j] for j in raw if sectors[j] == sec)
            s = min(s, max(0.0, room) / tot)
        if s <= EPS:
            s = 0.0
        for k in free:
            w[k] += s * raw[k]
        # 상한에 닿은 종목은 얼린다
        sector_sum = {
            sec: sum(w[j] for j in raw if sectors[j] == sec) for sec in set(sectors.values())
        }
        progressed = s > 0
        for k in free:
            if w[k] >= stock_cap - EPS:
                frozen.add(k)
                binding[k] = "종목 상한"
            elif sector_sum[sectors[k]] >= sector_cap - EPS:
                frozen.add(k)
                binding[k] = "업종 상한"
        if not progressed:
            break
    unallocated = max(0.0, budget - sum(w.values()))
    return w, binding, unallocated


def anvil_candidates(
    cands: pd.DataFrame, holdings: set[str], cfg: AppConfig
) -> tuple[list[Position], list[dict[str, str]], list[str]]:
    """편입 대상 선정 (관문 통과 ∩ 안전마진 ≥ 0 ∩ 매도 조건 미발동 + 회전율 억제 + 최소 종목 수)."""
    a = cfg.settings.anvil
    notes: list[str] = []
    excluded: list[dict[str, str]] = []
    if cands is None or cands.empty:
        return [], excluded, ["모루 후보 없음 — 모루 몫은 전부 현금"]
    df = cands.copy()
    df["ticker"] = df["ticker"].astype(str)
    df = df.sort_values(["rank", "ticker"], kind="mergesort")
    eligible: list[Position] = []
    for r in df.itertuples(index=False):
        t, nm = str(r.ticker), str(getattr(r, "name", ""))
        mos = _num(getattr(r, "margin_of_safety", None))
        score = _num(getattr(r, "anvil_score", None))
        trig = _num(getattr(r, "sell_trigger_count", 0)) or 0
        why = None
        if mos is None:
            why = "안전마진 결측"
        elif mos < 0:
            why = f"안전마진 {mos:.1%} < 0"
        elif score is None:
            why = "AnvilScore 결측"
        elif trig > 0:
            why = "정성 매도 조건 발동"
        if why:
            excluded.append({"ticker": t, "name": nm, "reason": why})
            continue
        status = str(getattr(r, "qualitative_status", ""))
        done = bool(getattr(r, "qualitative_complete", False)) and status == "완료"
        if done:
            factor = 1.0
        elif status == "LLM 판정":  # 사람 미검토 LLM 판정 — 감액을 줄인다 (ADR-0009)
            factor = 1.0 - a.llm_qualitative_haircut
        else:
            factor = 1.0 - a.unreviewed_qualitative_haircut
        rank = _num(getattr(r, "rank", None))
        eligible.append(
            Position(
                ticker=t,
                name=nm,
                sector=_sector(getattr(r, "industry", None)),
                rank=None if rank is None else int(rank),
                anvil_score=score,
                margin_of_safety=mos,
                qualitative_status=str(getattr(r, "qualitative_status", "")) or "—",
                haircut=not done,
                retained=False,
                raw=score * (1.0 + mos) * factor,
            )
        )
    keep_rank = a.top_n * 1.5
    chosen: list[Position] = []
    for p in eligible:
        rank = p.rank if p.rank is not None else 10**9
        if rank <= a.top_n:
            chosen.append(p)
        elif p.ticker in holdings and rank <= keep_rank:
            p.retained = True
            chosen.append(p)
    if len(chosen) < a.min_holdings:
        have = {p.ticker for p in chosen}
        for p in eligible:
            if len(chosen) >= a.min_holdings:
                break
            if p.ticker not in have:
                chosen.append(p)
                have.add(p.ticker)
    if len(chosen) < a.min_holdings:
        notes.append(f"편입 가능 후보 {len(chosen)}개 < 최소 종목 수 {a.min_holdings}")
    return chosen, excluded, notes


def allocate(
    cands: pd.DataFrame | None, hammer: dict[str, Any], cfg: AppConfig, holdings: set[str]
) -> Allocation:
    st = cfg.settings
    reg = (hammer or {}).get("regime") or {}
    label = reg.get("label_for_allocation") or "Neutral"
    key = {"Risk-On": "risk_on", "Neutral": "neutral", "Risk-Off": "risk_off"}.get(label, "neutral")
    cash = float(getattr(st.cash_target, key))
    hammer_w = float((hammer or {}).get("proposed_weight") or 0.0)
    notes: list[str] = []
    hammer_scale = 1.0
    if hammer_w > 1.0 - cash:
        notes.append("망치 제안 비중이 100% − 현금을 넘어 가설별 제안 비중을 같은 비율로 줄임")
        hammer_scale = max(0.0, 1.0 - cash) / hammer_w
        hammer_w = 1.0 - cash
    budget = max(0.0, 1.0 - cash - hammer_w)
    chosen, excluded, cnotes = anvil_candidates(
        cands if cands is not None else pd.DataFrame(), holdings, cfg
    )
    notes += cnotes
    a = st.anvil
    weights, binding, unalloc = fill_with_caps(
        {p.ticker: p.raw for p in chosen},
        {p.ticker: p.sector for p in chosen},
        budget,
        a.per_stock_cap,
        a.per_sector_cap,
    )
    for p in chosen:
        p.weight = weights[p.ticker]
        p.binding = binding.get(p.ticker, "")
    chosen.sort(key=lambda p: (-p.weight, p.ticker))
    sector_w: dict[str, float] = {}
    for p in chosen:
        sector_w[p.sector] = sector_w.get(p.sector, 0.0) + p.weight
    if unalloc > 1e-9:
        notes.append(f"종목·업종 상한으로 {unalloc:.1%}p 를 배정하지 못해 현금으로 둠")
    if any(p.sector == UNKNOWN_SECTOR for p in chosen):
        notes.append("업종이 결측인 종목은 '업종 미상' 한 묶음으로 보고 업종 상한을 적용함")
    if reg.get("label") is None:
        notes.append("국면 판정 불가 → Neutral 현금 목표 사용")
    return Allocation(
        regime_label=label,
        cash_target=cash,
        hammer_weight=hammer_w,
        anvil_budget=budget,
        hammer_scale=hammer_scale,
        positions=chosen,
        excluded=excluded,
        unallocated=unalloc,
        min_holdings_met=len(chosen) >= a.min_holdings,
        sector_weights=dict(sorted(sector_w.items())),
        notes=notes,
    )
