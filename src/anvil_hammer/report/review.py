"""보유 종목 점검(섹션 8)·사용자 체크리스트(섹션 9)·가설 상태(플래시)의 순수 로직 (사양서 §4.7·§7·§8.3, P5).

입출력 없는 함수들 — `Inputs` 가 읽은 표·산출물(dict)만 받는다. 코드는 판정하지 않고 '점검 대상'으로 표시한다:
매도 조건(sell_triggers) 발동 여부, 반증·손절의 의미는 사용자가 판단한다.
"""

from __future__ import annotations

from typing import Any

from anvil_hammer.report.fmt import is_na

RULE_STATE = {True: "충족 (반증 신호)", False: "미충족", None: "판정 불가"}


def _split(text: Any, sep: str) -> list[str]:
    return [p.strip() for p in str(text).split(sep) if p.strip()] if not is_na(text) else []


# --------------------------------------------------------------------------- 가설 상태
def stop_progress(t: dict[str, Any]) -> float | None:
    """진입 기준→손절 거리 중 이미 지나온 비율 (0 = 진입 기준, 1 = 손절선, >1 = 통과). 계산 불가면 None."""
    entry, stop, cur = t.get("entry_ref"), t.get("stop"), t.get("current")
    if any(is_na(v) for v in (entry, stop, cur)) or float(entry) == float(stop):
        return None
    return (float(entry) - float(cur)) / (float(entry) - float(stop))


def thesis_state(t: dict[str, Any], proximity: float) -> dict[str, Any]:
    """가설 카드 1건의 반증·손절 상태 (플래시·경고·체크리스트 공용)."""
    prog = stop_progress(t)
    stop_hit = bool(t.get("stop_hit")) or (prog is not None and prog >= 1)
    near = (not stop_hit) and prog is not None and (1 - prog) <= proximity
    rules = [
        {
            "metric": f.get("metric"),
            "rule": f.get("rule"),
            "state": RULE_STATE[f.get("triggered")],
            "triggered": f.get("triggered"),
            "value": f.get("value"),
            "as_of": f.get("as_of"),
            "reason": f.get("reason"),
        }
        for f in t.get("falsification") or []
    ]
    return {
        "id": t["id"],
        "title": t.get("title"),
        "direction": t.get("direction"),
        "ref_metric": t.get("ref_metric"),
        "entry_ref": t.get("entry_ref"),
        "stop": t.get("stop"),
        "target": t.get("target"),
        "current": t.get("current"),
        "current_date": t.get("current_date"),
        "progress": prog,
        "remaining": None if prog is None else max(0.0, 1 - prog),
        "stop_hit": stop_hit,
        "stop_near": near,
        "falsified": bool(t.get("falsified")),
        "rules": rules,
        "unknown_rules": sum(1 for r in rules if r["triggered"] is None),
        "suggestion_label": t.get("suggestion_label"),
    }


def thesis_alerts(states: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """경고 목록 — 반증 조건 충족·손절선 도달(경고), 손절선 근접(주의). 기준일 현재 상태 사실만 적는다."""
    out: list[dict[str, Any]] = []
    for s in states:
        base = {"id": s["id"], "title": s["title"], "suggestion": s["suggestion_label"]}
        if s["falsified"]:
            hit = "; ".join(f"{r['metric']}: {r['rule']}" for r in s["rules"] if r["triggered"])
            out.append({**base, "kind": "반증 조건 충족", "level": "warn", "detail": hit})
        if s["stop_hit"]:
            out.append(
                {
                    **base,
                    "kind": "손절선 도달",
                    "level": "warn",
                    "detail": f"기준 지표 현재 {s['current']:g} · 손절 기준 {s['stop']:g}",
                }
            )
        elif s["stop_near"]:
            out.append(
                {
                    **base,
                    "kind": "손절선 근접",
                    "level": "watch",
                    "detail": f"손절선까지 진입 기준 대비 {s['remaining']:.0%} 남음 "
                    f"(현재 {s['current']:g} · 손절 기준 {s['stop']:g})",
                }
            )
    return out


def active_states(theses: list[dict[str, Any]], proximity: float) -> list[dict[str, Any]]:
    return [thesis_state(t, proximity) for t in theses if t.get("card_status") == "active"]


# --------------------------------------------------------------------------- 정책-여건 (질문별 묶음)
def group_policy(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """같은 질문의 보조 지표 행을 한 묶음으로 (질문 첫 등장 순서·행 순서 유지)."""
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = str(r.get("key") or r.get("question"))
        g = groups.setdefault(
            key,
            {
                "key": r.get("key"),
                "question": r.get("question"),
                "rule": r.get("aux_rule"),
                "items": [],
            },
        )
        g["items"].append(r)
    for g in groups.values():
        g["flagged"] = sum(1 for i in g["items"] if i.get("aux_flag") in (True, "True"))
    return list(groups.values())


# --------------------------------------------------------------------------- 섹션 8
def holdings_view(
    rows: list[dict[str, Any]],
    meta: list[dict[str, Any]],
    theses: list[dict[str, Any]],
    states: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """보유 종목별 점검 항목. 망치 보유(thesis_id 연결)는 가설 상태를 붙이고 상장 정보 없음 경고는 뺀다."""
    meta_by = {m["ticker"]: m for m in meta}
    state_by = {s["id"]: s for s in states}
    title_by = {t["id"]: t.get("title") for t in theses}
    out = []
    for r in rows:
        m = meta_by.get(r["ticker"], {})
        tid = m.get("thesis_id") or ""
        flags = _split(r.get("flags"), ";")
        thesis: dict[str, Any] | None = None
        if tid:
            hammer_held = not r.get("in_universe") and is_na(r.get("name"))
            if hammer_held:
                flags = [f for f in flags if not f.startswith("상장 정보 없음")]
            if tid in state_by:
                st = state_by[tid]
                thesis = {"id": tid, "title": st["title"], "alerts": thesis_alerts([st])}
            elif tid in title_by:
                thesis = {"id": tid, "title": title_by[tid], "alerts": [], "inactive": True}
            else:
                flags.append(f"연결 가설 {tid} 을(를) 찾을 수 없음 — thesis_id 확인")
        out.append(
            {
                "ticker": r["ticker"],
                "name": r.get("name") if not is_na(r.get("name")) else (m.get("name") or None),
                "gate_status": None if is_na(r.get("gate_status")) else r["gate_status"],
                "rank": None if is_na(r.get("rank")) else r["rank"],
                "qualitative_status": r.get("qualitative_status"),
                "flags": flags,
                "sell_triggers": _split(r.get("sell_triggers"), "|"),
                "thesis": thesis,
                "note": m.get("note") or "",
            }
        )
    return out


def section8(
    rows: list[dict[str, Any]],
    meta: list[dict[str, Any]],
    theses: list[dict[str, Any]],
    proximity: float,
    configured: bool,
) -> dict[str, Any]:
    states = active_states(theses, proximity)
    alerts = thesis_alerts(states)
    held = holdings_view(rows, meta, theses, states)
    n_flag = sum(1 for h in held if h["flags"] or h["sell_triggers"])
    return {
        "configured": configured,
        "holdings": held,
        "alerts": alerts,
        "n_alerts": len(alerts),
        "n_holdings_flagged": n_flag,
    }


# --------------------------------------------------------------------------- 섹션 9
def section9(
    *,
    score_rows: list[dict[str, Any]],
    positions: list[dict[str, Any]],
    evidence: dict[str, dict[str, Any]],
    drafts: set[str],
    pending_thesis: list[dict[str, Any]],
    drafts_auto: list[str],
    policy_groups: list[dict[str, Any]],
    states: list[dict[str, Any]],
    llm_theses: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """사용자가 직접 판단할 항목 — 정성 미검토·활성화 대기·정책 user_judgment·반증/손절 근접."""
    weight = {p["id"]: p.get("weight") for p in positions}
    pool: dict[str, dict[str, Any]] = {}
    for r in score_rows:
        if r.get("qualitative_complete") in (True, "True"):
            continue
        pool[r["ticker"]] = {
            "ticker": r["ticker"],
            "name": r.get("name"),
            "rank": r.get("rank"),
            # LLM 이 판정했지만 일부 항목이 판단 불가라 미완료인 경우 — 판정 파일도 함께 안내
            "llm": f"qualitative_llm/{r['ticker']}.yaml"
            if r.get("qualitative_source") in ("LLM", "사용자+LLM")
            else None,
        }
    for p in positions:
        # LLM 판정 감액 종목은 아래 'LLM 판정 확인 권장' 목록에 따로 싣는다
        if p.get("haircut") and p["id"] not in pool and p.get("qualitative_status") != "LLM 판정":
            pool[p["id"]] = {
                "ticker": p["id"],
                "name": p.get("name"),
                "rank": p.get("rank"),
                "llm": None,
            }
    unreviewed = []
    for t, it in pool.items():
        ev = evidence.get(t, {})
        unreviewed.append(
            {
                **it,
                "weight": weight.get(t),
                "draft": f"qualitative_drafts/{t}.yaml" if t in drafts else None,
                "report_url": ev.get("business_report_url"),
            }
        )
    unreviewed.sort(
        key=lambda x: (
            -(x["weight"] or 0),
            x["rank"] if x["rank"] is not None else 1e9,
            x["ticker"],
        )
    )
    llm_judged = []  # 사람이 검토하지 않은 LLM 판정 — 확인 권장 (ADR-0009)
    for r in score_rows:
        if r.get("qualitative_status") != "LLM 판정":
            continue
        t = r["ticker"]
        flags = r.get("qualitative_flags")
        llm_judged.append(
            {
                "ticker": t,
                "name": r.get("name"),
                "rank": r.get("rank"),
                "weight": weight.get(t),
                "flags": flags if isinstance(flags, str) else "",
                "path": f"qualitative_llm/{t}.yaml",
            }
        )
    llm_judged.sort(
        key=lambda x: (
            -(x["weight"] or 0),
            x["rank"] if x["rank"] is not None else 1e9,
            x["ticker"],
        )
    )
    near = [
        s for s in states if s["falsified"] or s["stop_hit"] or s["stop_near"] or s["unknown_rules"]
    ]
    return {
        "unreviewed": unreviewed,
        "llm_judged": llm_judged,
        "pending_thesis": [
            {"id": t["id"], "title": t["title"], "path": f"theses/{t['id']}.yaml"}
            for t in pending_thesis
        ],
        "drafts_auto": [{"id": d, "path": f"hammer/drafts/{d}.yaml"} for d in drafts_auto],
        "policy": [
            {
                "question": g["question"],
                "aux": [i for i in g["items"] if i.get("label")][:3],
                "llm": g.get("llm"),
            }
            for g in policy_groups
        ],
        # LLM 가설(사람 미검토) — 확인 권장 (ADR-0010). 활성은 비중 순, 이번 호 종료는 뒤에
        "llm_theses": sorted(
            (
                {
                    "id": t["id"],
                    "title": t["title"],
                    "status": t["card_status"],
                    "weight": t.get("weight"),
                    "close_reason": (t.get("llm") or {}).get("close_reason"),
                    "path": f"hammer/llm/theses/{t['id']}.yaml",
                }
                for t in llm_theses or []
            ),
            key=lambda x: (x["status"] != "active", -(x["weight"] or 0), x["id"]),
        ),
        "near": [
            {
                "id": s["id"],
                "title": s["title"],
                "points": [
                    p
                    for p in (
                        "반증 조건이 이미 충족됨" if s["falsified"] else "",
                        "손절선 도달" if s["stop_hit"] else "",
                        f"손절선 근접 (진입 기준 대비 {s['remaining']:.0%} 남음)"
                        if s["stop_near"]
                        else "",
                        f"판정 불가 반증 규칙 {s['unknown_rules']}건 — 데이터 확인"
                        if s["unknown_rules"]
                        else "",
                    )
                    if p
                ],
            }
            for s in near
        ],
    }
