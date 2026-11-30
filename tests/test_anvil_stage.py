"""anvil 단계 통합 — 고정 스냅샷 캐시 → CSV·요약, 제외 사유, 정성 상태, 보유 점검, 결측, 결정성."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

import anvil_data as D
from anvil_hammer.anvil.stage import (
    CANDIDATE_COLUMNS,
    FAILURE_COLUMNS,
    anvil_stage,
    screen,
)
from anvil_hammer.config import load_config, load_qualitative
from anvil_hammer.errors import ConfigError
from anvil_hammer.pipeline import STAGES, build_context, run, snapshot_payload


def make_ctx(project: Path, **overrides):
    cfg = load_config(project, **overrides)
    return build_context(cfg, D.ASOF, "monthly")


def tables(ctx) -> Path:
    return ctx.output_dir / "tables"


def read(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype={"ticker": str})


@pytest.fixture
def ran(project):
    D.write_project(project)
    ctx = make_ctx(project)
    anvil_stage(ctx)
    return ctx


def test_candidates_csv(ran):
    cand = read(tables(ran) / "anvil_candidates.csv")
    assert list(cand.columns) == CANDIDATE_COLUMNS
    assert sorted(cand["ticker"]) == ["100000", "300000", "600000"]
    assert cand["rank"].tolist() == [1, 2, 3]
    assert cand["anvil_score"].is_monotonic_decreasing
    a = cand.set_index("ticker").loc["100000"]
    assert a["qualitative_status"] == "완료"
    assert a["sell_trigger_count"] == 1
    assert bool(a["ev_value_up"]) is True and a["ev_cancel_count"] == 1
    f = cand.set_index("ticker").loc["600000"]
    assert f["qualitative_status"] == "정성 검토 미완료"  # 판정 필드 일부만 채움
    assert bool(f["ev_value_up"]) is False  # asof 이후 밸류업 공시는 근거에서 제외
    assert set(cand["track"]) == {"general", "financial"}


def test_gate_failures_csv(ran):
    fails = read(tables(ran) / "anvil_gate_failures.csv")
    assert list(fails.columns) == FAILURE_COLUMNS
    b = fails[fails.ticker == "200000"].set_index("gate")
    assert b.loc["roe_mean_min", "result"] == "탈락"
    assert b.loc["share_dilution_max", "result"] == "판정 불가"
    assert b.loc["roe_mean_min", "name"] == "BBB전자"
    assert set(fails["ticker"]) == {"200000"}  # 통과 종목은 탈락 표에 없음


def test_universe_exclusion_reasons(ran):
    uni = read(tables(ran) / "anvil_universe.csv").set_index("ticker")
    reasons = uni["exclusion_reason"].fillna("")
    assert reasons["100005"] == "우선주"
    assert reasons["400000"].startswith("상장 3년 미만")
    assert reasons["700000"].startswith("20일 평균 거래대금 미달(5.0억 원)")
    assert reasons["800000"].startswith("재무 5년 미완비")
    assert "스팩" in reasons["900000"]
    assert reasons["900000"].count(";") >= 1  # 사유를 모두 기록 (스팩 + 상장 3년 미만 + …)
    assert uni.loc["300000", "track"] == "financial"
    assert uni.loc["200000", "gate_status"] == "탈락"
    assert uni["included"].sum() == 4


def test_summary_artifact(ran):
    s = ran.artifacts["anvil"]
    assert s["status"] == "ok"
    assert s["funnel"]["listed"] == 9
    assert s["funnel"]["universe"] == 4
    assert s["funnel"]["gate_pass"] == 3
    assert s["funnel"]["gate_pass_financial"] == 1
    assert s["funnel"]["qualitative_complete"] == 1
    assert s["exclusions"]["우선주"] == 1
    assert s["gate_failures_by_gate"]["general:Q1"] == {"fail": 1, "na": 0}
    assert [t["rank"] for t in s["top"]] == [1, 2, 3]
    assert s["assumptions"]["ktb_10y_pct"] == 3.0
    assert s["assumptions"]["oe_lower_bound_count"] == 2  # FFF·CCC 감가상각 결측
    assert s["tables"]["candidates"] == "tables/anvil_candidates.csv"
    json.dumps(snapshot_payload(ran, None), sort_keys=True, allow_nan=False)  # NaN 없는 JSON


def test_deterministic_outputs(project):
    D.write_project(project)
    outs = []
    for _ in range(2):
        ctx = make_ctx(project)
        anvil_stage(ctx)
        files = {p.name: p.read_bytes() for p in sorted(tables(ctx).glob("*.csv"))}
        snap = json.dumps(snapshot_payload(ctx, None), sort_keys=True, ensure_ascii=False)
        outs.append((files, snap))
    assert outs[0] == outs[1]


def test_input_row_order_does_not_change_result(project):
    cfg = load_config(project)
    data = D.all_data()
    shuffled = {k: v.iloc[::-1].reset_index(drop=True) for k, v in data.items()}
    a = screen(data, D.ASOF, cfg, {}).candidates
    b = screen(shuffled, D.ASOF, cfg, {}).candidates
    pd.testing.assert_frame_equal(a, b)


def test_qualitative_files_are_never_written(ran, project):
    before = (project / "qualitative" / "600000.yaml").read_text(encoding="utf-8")
    anvil_stage(make_ctx(project))
    assert (project / "qualitative" / "600000.yaml").read_text(encoding="utf-8") == before
    reviews = load_qualitative(project / "qualitative")
    assert reviews["600000"].governance_risk is None  # 코드가 판정 필드를 채우지 않음


def test_holdings_review(project):
    D.write_project(project)
    (project / "holdings.csv").write_text("ticker,qty\n200000,10\n100000,5\n12345,1\n", "utf-8")
    ctx = make_ctx(project, paths={"holdings": "holdings.csv"})
    anvil_stage(ctx)
    hr = read(tables(ctx) / "anvil_holdings_review.csv").set_index("ticker")
    assert "관문 탈락" in hr.loc["200000", "flags"]
    assert "매도 조건 점검" in hr.loc["100000", "flags"]
    assert "상장 정보 없음" in hr.loc["012345", "flags"]
    assert ctx.artifacts["anvil"]["holdings_review"]["count"] == 3
    assert ctx.artifacts["anvil"]["tables"]["holdings_review"] == "tables/anvil_holdings_review.csv"


def test_holdings_without_ticker_column_is_config_error(project):
    D.write_project(project)
    (project / "holdings.csv").write_text("code\n100000\n", "utf-8")
    with pytest.raises(ConfigError):
        anvil_stage(make_ctx(project, paths={"holdings": "holdings.csv"}))


def test_missing_required_data_degrades(project):
    data = D.all_data()
    del data["fundamentals"]
    D.write_project(project, data)
    ctx = make_ctx(project)
    anvil_stage(ctx)
    s = ctx.artifacts["anvil"]
    assert s["status"] == "unavailable" and s["missing"] == ["fundamentals"]
    assert s["inputs"]["fundamentals"]["status"] == "unavailable"
    cand = read(tables(ctx) / "anvil_candidates.csv")
    assert cand.empty and list(cand.columns) == CANDIDATE_COLUMNS


def test_missing_optional_data_continues(project):
    data = D.all_data()
    for k in ("listings", "macro", "corp_actions", "disclosures"):
        del data[k]
    D.write_project(project, data)
    ctx = make_ctx(project)
    anvil_stage(ctx)
    s = ctx.artifacts["anvil"]
    assert s["status"] == "ok"
    assert any("listings" in n for n in s["notes"])
    assert any("국고채 10년 결측" in n for n in s["notes"])
    assert s["assumptions"]["r_base"] == 0.08  # r_floor
    full = read(tables(ctx) / "anvil_metrics.csv").set_index("ticker")
    assert full["ktb_spread"].isna().all()
    # 상장일·업종을 모르므로 400000 도 재무만 맞으면 유니버스에 들어가지만, 시세 기준 필터는 그대로
    uni = read(tables(ctx) / "anvil_universe.csv").set_index("ticker")
    assert "20일 평균 거래대금 미달" in uni.loc["700000", "exclusion_reason"]
    # 업종이 없으면 재무제표 양식(매출액·매출총이익 없음)으로 금융 판정
    assert uni.loc["300000", "track"] == "financial"
    assert uni.loc["300000", "track_basis"] == "statement"


def test_pipeline_runs_anvil_stage(project):
    D.write_project(project)
    ctx = make_ctx(project)
    stages = {**STAGES, "fetch": lambda c: None}
    result = run("run", ctx, stages)
    assert result.completed[:2] == ["fetch", "anvil"]
    snap = json.loads((ctx.output_dir / "snapshot.json").read_text(encoding="utf-8"))
    assert snap["artifacts"]["anvil"]["funnel"]["gate_pass"] == 3


def test_report_wording_has_no_trade_instructions(ran):
    text = "".join(p.read_text(encoding="utf-8") for p in tables(ran).glob("*.csv"))
    text += json.dumps(ran.artifacts["anvil"], ensure_ascii=False)
    for banned in ("매수", "매도하", "매도 추천", "사세요", "파세요", "비중 확대", "강력 추천"):
        assert banned not in text


def test_no_included_tickers(project):
    data = D.all_data()
    f = data["fundamentals"]
    data["fundamentals"] = f[f["fiscal_year"] <= 2023]  # 최신 사업보고서(2025) 없음 → 전부 제외
    D.write_project(project, data)
    ctx = make_ctx(project)
    anvil_stage(ctx)
    s = ctx.artifacts["anvil"]
    assert s["status"] == "ok" and s["funnel"]["universe"] == 0 and s["top"] == []
    assert "유니버스 포함 종목 없음" in s["notes"]
    uni = read(tables(ctx) / "anvil_universe.csv").set_index("ticker")
    assert "최신 사업보고서 없음" in uni.loc["100000", "exclusion_reason"]
    assert read(tables(ctx) / "anvil_candidates.csv").empty


def test_unavailable_rewrites_holdings_table(project):
    D.write_project(project)
    (project / "holdings.csv").write_text("ticker\n100000\n", "utf-8")
    ctx = make_ctx(project, paths={"holdings": "holdings.csv"})
    anvil_stage(ctx)
    assert len(read(tables(ctx) / "anvil_holdings_review.csv")) == 1
    (project / "data" / "cache" / "prices" / "20261130.parquet").unlink()
    ctx = make_ctx(project, paths={"holdings": "holdings.csv"})
    anvil_stage(ctx)
    assert ctx.artifacts["anvil"]["status"] == "unavailable"
    assert ctx.artifacts["anvil"]["holdings_review"] is None
    assert read(tables(ctx) / "anvil_holdings_review.csv").empty  # 이전 결과가 남지 않음
