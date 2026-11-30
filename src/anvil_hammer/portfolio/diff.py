"""직전 호 대비 변경 내역 (사양서 §6.2).

직전 호 `snapshot.json` 의 `artifacts.portfolio` 와 이번 제안을 비교한다. 회전율 억제 규칙(top_n × 1.5 이내 +
관문 통과 시 유지)은 `allocate.anvil_candidates` 에서 편입 대상을 고를 때 적용된다 — 여기서는 보유 종목 집합을
읽어 주고(`held_tickers`) 결과를 표로 만든다.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from anvil_hammer.config import AppConfig
from anvil_hammer.portfolio.allocate import Allocation

#: 이 값(포인트, 비중 단위) 이상 달라져야 '비중 변경' 으로 표시한다.
MIN_WEIGHT_CHANGE = 0.005

DIFF_COLUMNS = ["kind", "id", "name", "change", "prev_weight", "weight", "delta", "note"]


def previous_dir(cfg: AppConfig, asof: date) -> Path:
    """직전 호 출력 폴더 (출력 경로 틀이 월 단위일 때: 기준일이 속한 달의 전달)."""
    last_prev_month = asof.replace(day=1) - timedelta(days=1)
    return cfg.path(cfg.settings.report.output_dir.format(asof=last_prev_month))


def load_previous(cfg: AppConfig, asof: date) -> dict[str, Any] | None:
    """직전 호의 `artifacts.portfolio` (없거나 읽을 수 없으면 None)."""
    path = previous_dir(cfg, asof) / "snapshot.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    prev = (data.get("artifacts") or {}).get("portfolio")
    return prev if isinstance(prev, dict) and prev.get("asof") else None


def held_tickers(prev: dict[str, Any] | None) -> set[str]:
    if not prev:
        return set()
    return {str(t) for t, w in (prev.get("anvil") or {}).items() if (w or 0) > 0}


def hammer_state(hammer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """이번 호 가설 상태 요약 (다음 호의 diff 입력)."""
    out: dict[str, dict[str, Any]] = {}
    for t in (hammer or {}).get("theses") or []:
        stage = t.get("stage") or {}
        out[t["id"]] = {
            "title": t.get("title"),
            "card_status": t.get("card_status"),
            "suggestion": t.get("suggestion"),
            "suggestion_label": t.get("suggestion_label"),
            "stage": stage.get("stage"),
            "weight": t.get("weight") or 0.0,
        }
    return out


def _reason_missing(
    ticker: str, alloc: Allocation, cand_tickers: set[str], ranks: dict[str, int | None]
) -> str:
    for e in alloc.excluded:
        if e["ticker"] == ticker:
            return e["reason"]
    if ticker in cand_tickers:
        return "순위 밖 (회전율 억제 범위 top_n×1.5 초과)"
    return "관문 탈락 또는 후보 아님"


def diff_table(
    prev: dict[str, Any] | None,
    alloc: Allocation,
    hammer: dict[str, Any],
    cand_tickers: set[str],
    names: dict[str, str],
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    if not prev:
        return pd.DataFrame(columns=DIFF_COLUMNS)
    prev_anvil = {str(t): float(w or 0) for t, w in (prev.get("anvil") or {}).items()}
    new_anvil = {p.ticker: p for p in alloc.positions if p.weight > 0}
    pnames = prev.get("names") or {}
    for t in sorted(set(prev_anvil) | set(new_anvil)):
        pw, p = prev_anvil.get(t, 0.0), new_anvil.get(t)
        nw = p.weight if p else 0.0
        if pw <= 0 and p:
            change, note = "신규 편입", f"순위 {p.rank}" if p.rank else ""
        elif p is None:
            change, note = "제외", _reason_missing(t, alloc, cand_tickers, {})
        elif abs(nw - pw) >= MIN_WEIGHT_CHANGE:
            change, note = "비중 변경", "회전율 억제로 유지" if p.retained else ""
        else:
            continue
        rows.append(
            {
                "kind": "모루",
                "id": t,
                "name": (p.name if p else None) or names.get(t) or pnames.get(t),
                "change": change,
                "prev_weight": pw,
                "weight": nw,
                "delta": nw - pw,
                "note": note,
            }
        )
    prev_h = prev.get("hammer") or {}
    new_h = hammer_state(hammer)
    for i in sorted(set(prev_h) | set(new_h)):
        a, b = prev_h.get(i), new_h.get(i)
        pw = float((a or {}).get("weight") or 0.0)
        nw = float((b or {}).get("weight") or 0.0)
        notes = []
        if a is None:
            change = "신규 카드"
        elif b is None:
            change = "카드 제외"
        else:
            if a.get("card_status") != b.get("card_status"):
                notes.append(f"카드 상태 {a.get('card_status')}→{b.get('card_status')}")
            if a.get("suggestion") != b.get("suggestion"):
                notes.append(f"상태 제안 {a.get('suggestion_label')}→{b.get('suggestion_label')}")
            if a.get("stage") != b.get("stage"):
                notes.append(f"단계 {a.get('stage')}→{b.get('stage')}")
            if abs(nw - pw) >= MIN_WEIGHT_CHANGE:
                notes.append("제안 비중 변경")
            if not notes:
                continue
            change = "가설 상태 변화"
        rows.append(
            {
                "kind": "망치",
                "id": i,
                "name": (b or a or {}).get("title"),
                "change": change,
                "prev_weight": pw,
                "weight": nw,
                "delta": nw - pw,
                "note": "; ".join(notes),
            }
        )
    return pd.DataFrame(rows, columns=DIFF_COLUMNS)
