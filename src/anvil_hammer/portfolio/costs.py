"""예상 회전율·추정 거래비용 (사양서 §6.3). 세무 판단은 하지 않는다.

- 회전율(편도) = (매수 합 + 매도 합) / 2, 비중 단위. 직전 호가 없으면 전부 신규 매수로 본다(최초 구성).
- 추정 비용 = 수수료율 × (매수 + 매도) + 거래세율 × 매도 (거래세율이 `config/tax.yaml` 에 있을 때만).
  거래세율은 자리표시(null)면 포함하지 않고 그 사실을 밝힌다. 금액이 아니라 포트폴리오 대비 %p 로 표시한다.
- 망치 수단(ETF/ETN)은 증권거래세 대상이 아니라고 단정하지 않는다 — 수수료만 반영하고 세금은 판단하지 않는다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from anvil_hammer.config import AppConfig
from anvil_hammer.portfolio.allocate import Allocation


def load_tax(cfg: AppConfig) -> dict[str, Any]:
    path: Path = cfg.path(cfg.settings.costs.tax_params_file)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def estimate(
    cfg: AppConfig,
    alloc: Allocation,
    prev: dict[str, Any] | None,
    hammer_weights: dict[str, float],
    markets: dict[str, str],
) -> dict[str, Any]:
    new = {p.ticker: p.weight for p in alloc.positions}
    old = {str(t): float(w or 0) for t, w in ((prev or {}).get("anvil") or {}).items()}
    new_h = {k: float(v or 0) for k, v in hammer_weights.items()}
    old_h = {
        k: float((v or {}).get("weight") or 0)
        for k, v in ((prev or {}).get("hammer") or {}).items()
    }
    buys = sells = sells_taxable = 0.0
    tax = load_tax(cfg).get("securities_transaction_tax") or {}
    tax_missing = False
    # 시장 구분: 이번 호 후보 표 → 직전 호 snapshot 에 남긴 시장 순. 둘 다 없는 종목은 거래세 추정에서만 뺀다.
    prev_markets = {str(k): str(v) for k, v in ((prev or {}).get("markets") or {}).items()}
    unknown_market: list[str] = []
    for t in set(new) | set(old):
        d = new.get(t, 0.0) - old.get(t, 0.0)
        if d > 0:
            buys += d
        elif d < 0:
            sells += -d
            mk = markets.get(t) or prev_markets.get(t)
            if not mk or str(mk).lower() == "nan":
                unknown_market.append(t)
                continue
            rate = tax.get(str(mk).lower())
            if rate is None:
                tax_missing = True
            else:
                sells_taxable += -d * float(rate)
    for k in set(new_h) | set(old_h):
        d = new_h.get(k, 0.0) - old_h.get(k, 0.0)
        buys += max(d, 0.0)
        sells += max(-d, 0.0)
    commission = cfg.settings.costs.commission * (buys + sells)
    notes = []
    if not prev:
        notes.append("직전 호 없음 — 최초 구성(전부 신규 매수)으로 계산")
    if sells > 0 and tax_missing:
        notes.append("증권거래세율이 config/tax.yaml 에 입력되지 않아 거래세는 포함하지 않음")
    if unknown_market:
        notes.append(
            "시장 구분을 알 수 없는 매도 종목은 거래세 추정에서 제외함 (수수료·회전율에는 포함): "
            + ", ".join(sorted(unknown_market))
        )
    notes.append("세무 판단 없음 — 세율·과세 방식은 발간 시점에 직접 확인")
    return {
        "buy_total": buys,
        "sell_total": sells,
        "turnover": (buys + sells) / 2.0,
        "commission_rate": cfg.settings.costs.commission,
        "commission_cost": commission,
        "transaction_tax_cost": None if tax_missing and sells > 0 else sells_taxable,
        "estimated_cost": None if tax_missing and sells > 0 else commission + sells_taxable,
        "estimated_cost_ex_tax": commission,
        "notes": notes,
    }
