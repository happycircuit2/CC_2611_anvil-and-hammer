"""P5 보유 점검·체크리스트·플래시의 순수 로직 (입출력 없음)."""

from __future__ import annotations

import math

import pytest

from anvil_hammer.report import review


def thesis(**kw):
    base = {
        "id": "H-1",
        "title": "원화 약세",
        "card_status": "active",
        "direction": "long",
        "ref_metric": "usdkrw",
        "entry_ref": 100.0,
        "stop": 98.0,
        "target": 106.0,
        "current": 100.0,
        "current_date": "2026-11-30",
        "stop_hit": False,
        "falsified": False,
        "falsification": [
            {
                "metric": "usdkrw",
                "rule": "close < 90 for 5 days",
                "triggered": False,
                "value": None,
                "as_of": None,
                "reason": "",
            }
        ],
        "suggestion_label": "유지",
    }
    return {**base, **kw}


@pytest.mark.parametrize(
    ("cur", "expect"),
    [(100.0, 0.0), (99.0, 0.5), (98.0, 1.0), (97.0, 1.5), (101.0, -0.5)],
)
def test_stop_progress_long_side(cur, expect):
    assert review.stop_progress(thesis(current=cur)) == pytest.approx(expect)


def test_stop_progress_short_side_and_missing():
    # 기준 지표가 내려야 이익인 가설: 손절 기준이 진입 기준보다 위
    t = thesis(entry_ref=100.0, stop=102.0, target=94.0)
    assert review.stop_progress({**t, "current": 101.0}) == pytest.approx(0.5)
    assert review.stop_progress({**t, "current": 103.0}) == pytest.approx(1.5)
    assert review.stop_progress(thesis(current=None)) is None
    assert review.stop_progress(thesis(current=math.nan)) is None
    assert review.stop_progress(thesis(stop=100.0)) is None  # 거리 0


def test_thesis_state_proximity_boundaries():
    near = review.thesis_state(thesis(current=98.6), 0.3)  # 남은 비율 0.3 → 근접(경계 포함)
    assert near["stop_near"] and not near["stop_hit"]
    far = review.thesis_state(thesis(current=98.7), 0.3)
    assert not far["stop_near"]
    hit = review.thesis_state(thesis(current=97.9), 0.3)
    assert hit["stop_hit"] and not hit["stop_near"] and hit["remaining"] == 0.0
    # 카드가 stop_hit 을 직접 알려도 따른다
    assert review.thesis_state(thesis(stop_hit=True), 0.3)["stop_hit"]


def test_thesis_state_rules_and_unknown():
    t = thesis(
        falsified=True,
        falsification=[
            {
                "metric": "a",
                "rule": "x > 1",
                "triggered": True,
                "value": 2,
                "as_of": "d",
                "reason": "",
            },
            {
                "metric": "b",
                "rule": "y > 1",
                "triggered": None,
                "value": None,
                "as_of": None,
                "reason": "결측",
            },
            {
                "metric": "c",
                "rule": "z > 1",
                "triggered": False,
                "value": 0,
                "as_of": "d",
                "reason": "",
            },
        ],
    )
    s = review.thesis_state(t, 0.3)
    assert [r["state"] for r in s["rules"]] == ["충족 (반증 신호)", "판정 불가", "미충족"]
    assert s["unknown_rules"] == 1 and s["falsified"]


def test_alerts_levels_and_only_active():
    states = review.active_states(
        [
            thesis(id="H-A", falsified=True, current=97.0),
            thesis(id="H-B", current=98.5),
            thesis(id="H-C"),
            thesis(id="H-D", card_status="draft", falsified=True),
        ],
        0.3,
    )
    assert [s["id"] for s in states] == ["H-A", "H-B", "H-C"]
    alerts = review.thesis_alerts(states)
    kinds = [(a["id"], a["kind"], a["level"]) for a in alerts]
    assert kinds == [
        ("H-A", "반증 조건 충족", "warn"),
        ("H-A", "손절선 도달", "warn"),
        ("H-B", "손절선 근접", "watch"),
    ]


def test_group_policy_keeps_order_and_counts_flags():
    rows = [
        {"key": "q1", "question": "Q1?", "label": "a", "aux_flag": True},
        {"key": "q2", "question": "Q2?", "label": "b", "aux_flag": False},
        {"key": "q1", "question": "Q1?", "label": "c", "aux_flag": "True"},
        {"key": "q1", "question": "Q1?", "label": "d", "aux_flag": False},
    ]
    g = review.group_policy(rows)
    assert [x["question"] for x in g] == ["Q1?", "Q2?"]
    assert [i["label"] for i in g[0]["items"]] == ["a", "c", "d"] and g[0]["flagged"] == 2
    assert g[1]["flagged"] == 0 and review.group_policy([]) == []


def holding_row(**kw):
    base = {
        "ticker": "100000",
        "name": "AAA식품",
        "in_universe": True,
        "gate_status": "통과",
        "rank": 3.0,
        "qualitative_status": "완료",
        "sell_triggers": "",
        "flags": "",
    }
    return {**base, **kw}


def test_holdings_view_sell_triggers_and_gate_flags():
    rows = [
        holding_row(
            sell_triggers="해자 훼손 | 경영진 신뢰 상실",
            flags="관문 탈락 — 보유 근거 재검토 대상; 사전 기록한 매도 조건 점검 (사용자 판단)",
        ),
        holding_row(
            ticker="200000",
            name=None,
            rank=math.nan,
            gate_status=None,
            in_universe=False,
            flags="상장 정보 없음 — 종목코드 확인 필요",
        ),
    ]
    out = review.holdings_view(rows, [], [], [])
    assert out[0]["sell_triggers"] == ["해자 훼손", "경영진 신뢰 상실"]
    assert out[0]["flags"][0].startswith("관문 탈락") and len(out[0]["flags"]) == 2
    assert out[1]["rank"] is None and out[1]["name"] is None
    assert out[1]["flags"] == [
        "상장 정보 없음 — 종목코드 확인 필요"
    ]  # thesis_id 없으면 그대로 둔다


def test_holdings_view_links_hammer_holding_to_thesis():
    theses = [thesis(id="H-9", current=97.0), thesis(id="H-8", card_status="draft")]
    states = review.active_states(theses, 0.3)
    rows = [
        holding_row(
            ticker="069500",
            name=None,
            in_universe=False,
            gate_status=None,
            flags="상장 정보 없음 — 종목코드 확인 필요",
        )
    ]
    meta = [{"ticker": "069500", "name": "KODEX 200", "thesis_id": "H-9", "note": ""}]
    v = review.holdings_view(rows, meta, theses, states)[0]
    assert v["name"] == "KODEX 200" and v["flags"] == []  # 망치 보유는 '상장 정보 없음' 경고를 뺀다
    assert {a["kind"] for a in v["thesis"]["alerts"]} == {"손절선 도달"}
    # 활성이 아닌 가설·없는 가설
    v = review.holdings_view(rows, [{**meta[0], "thesis_id": "H-8"}], theses, states)[0]
    assert v["thesis"]["inactive"] and v["thesis"]["alerts"] == []
    v = review.holdings_view(rows, [{**meta[0], "thesis_id": "H-0"}], theses, states)[0]
    assert v["thesis"] is None and any("H-0" in f for f in v["flags"])


def test_section8_counts():
    theses = [thesis(id="H-A", current=97.0)]
    s = review.section8([holding_row(flags="관문 탈락")], [], theses, 0.3, configured=True)
    assert s["n_alerts"] == 1 and s["n_holdings_flagged"] == 1 and s["configured"]
    off = review.section8([], [], [], 0.3, configured=False)
    assert off["holdings"] == [] and off["alerts"] == [] and not off["configured"]


def test_section9_sorting_and_near_list():
    states = review.active_states(
        [
            thesis(id="H-N", current=98.5),
            thesis(
                id="H-U",
                falsification=[
                    {
                        "metric": "m",
                        "rule": "r",
                        "triggered": None,
                        "value": None,
                        "as_of": None,
                        "reason": "",
                    }
                ],
            ),
        ],
        0.3,
    )
    s9 = review.section9(
        score_rows=[
            {"ticker": "A", "name": "a", "rank": 2, "qualitative_complete": False},
            {"ticker": "B", "name": "b", "rank": 1, "qualitative_complete": True},
            {"ticker": "C", "name": "c", "rank": 5, "qualitative_complete": "False"},
        ],
        positions=[
            {"id": "C", "name": "c", "rank": 5, "weight": 0.1, "haircut": True},
            {"id": "Z", "name": "z", "rank": 9, "weight": 0.05, "haircut": True},
        ],
        evidence={"A": {"business_report_url": "http://x"}},
        drafts={"A"},
        pending_thesis=[{"id": "H-D", "title": "초안 카드"}],
        drafts_auto=["D-1"],
        policy_groups=review.group_policy(
            [{"key": "q", "question": "Q?", "label": "a", "aux_flag": False}]
        ),
        states=states,
    )
    # 편입 비중이 큰 종목 먼저, 정성 완료(B)는 제외, 편입 후보지만 상위 N 밖인 Z 도 포함
    assert [u["ticker"] for u in s9["unreviewed"]] == ["C", "Z", "A"]
    assert (
        s9["unreviewed"][2]["draft"] == "qualitative_drafts/A.yaml"
        and s9["unreviewed"][0]["draft"] is None
    )
    assert s9["unreviewed"][2]["report_url"] == "http://x"
    assert (
        s9["pending_thesis"][0]["path"] == "theses/H-D.yaml" and s9["drafts_auto"][0]["id"] == "D-1"
    )
    assert [n["id"] for n in s9["near"]] == ["H-N", "H-U"]
    assert "근접" in s9["near"][0]["points"][0] and "판정 불가" in s9["near"][1]["points"][0]
    assert s9["policy"][0]["question"] == "Q?"
