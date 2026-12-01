"""포트폴리오 단계 — 산출물 CSV·snapshot, 직전 호 diff, 회전율·비용, 헤지 제안."""

from __future__ import annotations

import json
import shutil

import pandas as pd
import pytest

from anvil_hammer import pipeline
from anvil_hammer.portfolio import costs, diff
from anvil_hammer.portfolio.allocate import Allocation, Position, allocate
from report_data import ASOF, NOOP, full_project, make_ctx, run_all


@pytest.fixture
def ran(project):
    full_project(project)
    ctx, res = run_all(project)
    assert res.ok, res.message
    return ctx


def test_stage_wired_and_outputs(ran):
    assert pipeline.STAGES["portfolio"].__name__ == "portfolio_stage"
    prop = pd.read_csv(
        ran.output_dir / "tables/portfolio_proposal.csv", na_values=["—"], dtype={"id": str}
    )
    assert set(prop["kind"]) >= {"모루", "망치", "현금"}
    assert prop["weight"].sum() == pytest.approx(1.0, abs=1e-5)
    assert (ran.output_dir / "tables/portfolio_diff.csv").exists()
    art = ran.artifacts["portfolio"]
    w = art["weights"]
    assert w["anvil"] + w["hammer"] + w["cash"] == pytest.approx(1.0, abs=1e-5)
    # 100000 은 사전 기록 매도 조건이 발동해 제외된다
    assert set(art["anvil"]) == {"300000", "600000"} and art["previous"] is None
    assert art["costs"]["turnover"] > 0 and "최초 구성" in " ".join(art["costs"]["notes"])


def test_proposal_marks_haircut(ran):
    prop = pd.read_csv(
        ran.output_dir / "tables/portfolio_proposal.csv", na_values=["—"], dtype={"id": str}
    )
    unrev = prop[(prop["kind"] == "모루") & (prop["haircut"] == True)]  # noqa: E712
    assert "600000" in set(unrev["id"]) and unrev["note"].str.contains("감액").all()


def test_diff_against_previous_issue(project):
    full_project(project)
    ctx, _ = run_all(project)
    first = ctx.artifacts["portfolio"]
    # 직전 호 snapshot 을 만들어 두고(10월호 폴더) 이번 호를 다시 계산
    prev_dir = project / "output" / "2026-10"
    prev_dir.mkdir(parents=True)
    prev = json.loads(json.dumps(first))
    prev["asof"] = "2026-10-30"
    prev["anvil"] = {"100000": 0.15, "999999": 0.10}  # 999999 는 후보에 없음 → 제외
    prev["names"] = {"999999": "사라진종목"}
    prev["hammer"] = {"H-2026-11-01": {"title": "t", "card_status": "draft", "suggestion": "close",
                                        "suggestion_label": "종료 검토", "stage": 1, "weight": 0.0}}  # fmt: skip
    (prev_dir / "snapshot.json").write_text(
        json.dumps({"artifacts": {"portfolio": prev}}), encoding="utf-8"
    )
    ctx2 = make_ctx(project)
    table = dict(pipeline.STAGES)
    table["fetch"] = NOOP
    table["report"] = NOOP
    pipeline.run("run", ctx2, stages=table)
    d = pd.read_csv(
        ctx2.output_dir / "tables/portfolio_diff.csv", na_values=["—"], dtype={"id": str}
    )
    by = d.set_index(["kind", "id"])
    assert by.loc[("모루", "999999"), "change"] == "제외"
    assert by.loc[("모루", "100000"), "change"] == "제외"
    assert "매도 조건" in by.loc[("모루", "100000"), "note"]
    assert by.loc[("모루", "300000"), "change"] == "신규 편입"
    assert by.loc[("망치", "H-2026-11-01"), "change"] == "가설 상태 변화"
    assert ctx2.artifacts["portfolio"]["previous"] == "2026-10-30"
    assert ctx2.artifacts["portfolio"]["costs"]["sell_total"] > 0


def test_load_previous_and_held(project):
    ctx = make_ctx(project)
    assert diff.load_previous(ctx.config, ASOF) is None
    assert diff.held_tickers(None) == set()
    assert diff.held_tickers({"anvil": {"1": 0.1, "2": 0.0}}) == {"1"}
    assert diff.previous_dir(ctx.config, ASOF).name == "2026-10"


def test_costs_math(project):
    cfg = make_ctx(project).config
    pos = [Position("A", "a", "x", 1, 60, 0.1, "완료", False, False, 1.0, weight=0.10)]
    alloc = Allocation("Neutral", 0.1, 0.0, 0.9, positions=pos)
    c = costs.estimate(cfg, alloc, {"anvil": {"A": 0.04, "B": 0.06}}, {}, {"B": "KOSPI"})
    assert c["buy_total"] == pytest.approx(0.06) and c["sell_total"] == pytest.approx(0.06)
    assert c["turnover"] == pytest.approx(0.06)
    assert c["commission_cost"] == pytest.approx(0.12 * cfg.settings.costs.commission)
    assert c["estimated_cost"] is None and any(
        "거래세" in n for n in c["notes"]
    )  # 세율 자리표시(null)
    assert any("세무 판단 없음" in n for n in c["notes"])


def test_hedge_suggestion_only_in_risk_off(project):
    from anvil_hammer.portfolio.stage import _hedge, proposal_frame

    ctx = make_ctx(project)
    drafts = ctx.output_dir / "hammer" / "drafts"
    drafts.mkdir(parents=True)
    (drafts / "D-20261130-hedge-kospi.yaml").write_text(
        "title: 헤지 초안\nstop: 5\ntarget: 3\n", encoding="utf-8"
    )
    ham = {
        "regime": {"hedge_suggested": True},
        "drafts": ["D-20261130-copper", "D-20261130-hedge-kospi"],
    }
    hedge = _hedge(ctx, ham)
    assert hedge["id"] == "D-20261130-hedge-kospi" and hedge["title"] == "헤지 초안"
    assert _hedge(ctx, {**ham, "regime": {"hedge_suggested": False}}) is None
    prop = proposal_frame(Allocation("Risk-Off", 0.2, 0.0, 0.8), ham, hedge)
    row = prop[prop["kind"] == "헤지 제안"].iloc[0]
    assert (
        pd.isna(row["weight"]) and "사용자가 정함" in row["note"]
    )  # 비중에 포함하지 않는 제안 항목


def test_portfolio_stage_without_anvil_table(project):
    """모루 표가 없어도(데이터 결측) 현금·망치만으로 끝난다."""
    ctx = make_ctx(project)
    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    pipeline.STAGES["portfolio"](ctx)
    art = ctx.artifacts["portfolio"]
    assert art["status"] == "unavailable" and art["weights"]["cash"] == pytest.approx(1.0)
    shutil.rmtree(ctx.output_dir)


def test_costs_prev_market_fallback_and_unknown_market(project):
    """직전 호 보유 종목이 이번 후보 표에 없어도(시장 미상) 비용을 '—' 로 만들지 않는다 — 그 종목만 거래세에서 제외."""
    cfg = make_ctx(project).config
    pos = [Position("A", "a", "x", 1, 60, 0.1, "완료", False, False, 1.0, weight=0.10)]
    alloc = Allocation("Neutral", 0.1, 0.0, 0.9, positions=pos)
    prev = {"anvil": {"A": 0.04, "B": 0.06}, "markets": {"B": "KOSPI"}}
    c = costs.estimate(cfg, alloc, prev, {}, {})
    assert not any("시장 구분을 알 수 없는" in n for n in c["notes"])  # 직전 호 시장으로 해결
    c2 = costs.estimate(cfg, alloc, {"anvil": {"A": 0.04, "B": 0.06}}, {}, {})
    assert any("시장 구분을 알 수 없는" in n and "B" in n for n in c2["notes"])
    assert c2["commission_cost"] == pytest.approx(0.12 * cfg.settings.costs.commission)
    assert c2["estimated_cost"] == pytest.approx(c2["commission_cost"])  # 세율 입력 전에도 표시
    assert c2["transaction_tax_cost"] == 0.0


def test_hammer_cap_scales_thesis_weights_proportionally(project):
    from anvil_hammer.portfolio.stage import scale_hammer

    cfg = make_ctx(project).config
    ham = {
        "proposed_weight": 0.30,
        "regime": {"label_for_allocation": "Risk-Off"},
        "theses": [{"id": "T1", "weight": 0.20}, {"id": "T2", "weight": 0.10}],
    }
    alloc = allocate(None, ham, cfg, set())
    cap = 1.0 - alloc.cash_target
    if cap >= 0.30:  # 현금 목표가 작아 축소가 없으면 총량을 키워 강제
        ham["proposed_weight"] = 2 * cap
        ham["theses"] = [{"id": "T1", "weight": cap}, {"id": "T2", "weight": cap}]
        alloc = allocate(None, ham, cfg, set())
    assert alloc.hammer_weight == pytest.approx(cap) and alloc.hammer_scale < 1.0
    scaled = scale_hammer(ham, alloc.hammer_scale)
    assert sum(t["weight"] for t in scaled["theses"]) == pytest.approx(alloc.hammer_weight)
    ratio = [
        t["weight"] / o["weight"] for t, o in zip(scaled["theses"], ham["theses"], strict=True)
    ]
    assert ratio[0] == pytest.approx(ratio[1])
    assert scale_hammer(ham, 1.0) is ham
