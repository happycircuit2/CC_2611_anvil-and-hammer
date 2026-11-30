"""망치 단계 통합 — 고정 스냅샷(합성 macro·ETP 캐시) → 표·요약·snapshot, 결정성, 결측 처리, 파이프라인 연결."""

from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest
import yaml

from anvil_hammer import pipeline
from anvil_hammer.config import ReviewLogEntry, ThesisCard, load_config
from anvil_hammer.data.store import ParquetCache
from anvil_hammer.errors import ConfigError
from anvil_hammer.hammer import hammer_stage, regime, run_hammer
from anvil_hammer.hammer.stage import TABLES, jsonable
from hammer_data import ASOF, full_macro, sample_etp


def _active_card(macro: pd.DataFrame) -> dict:
    cur = float(macro[macro["series_id"] == "usdkrw"].sort_values("date")["value"].iloc[-1])
    return {
        "id": "H-2026-11-01",
        "title": "원화 약세 가설 (테스트)",
        "created": date(2026, 10, 31),
        "status": "active",
        "direction": "long",
        "theme": "usdkrw",
        "hypothesis": "테스트",
        "evidence": ["us_kr_rate_gap"],
        "falsification": [
            {"metric": "usdkrw", "rule": f"close < {round(cur * 0.9, 2)} for 5 days"},
            {"metric": "us_kr_rate_gap", "rule": "change_3m <= -5"},
        ],
        "instrument_candidates": ["usdkrw"],
        "ref_metric": "usdkrw",
        "entry_ref": round(cur, 4),
        "target": round(cur * 1.06, 4),
        "stop": round(cur * 0.98, 4),
        "conviction": 2,
        "max_holding_weeks": 26,
    }


@pytest.fixture
def hproject(project):
    macro = full_macro()
    cache = ParquetCache(project / "data" / "cache")
    cache.put("macro", ASOF, macro)
    cache.put("etp_master", ASOF, sample_etp())
    card = _active_card(macro)
    (project / "theses" / "H-2026-11-01.yaml").write_text(
        yaml.safe_dump(card, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return project


def ctx_for(root, **overrides):
    cfg = load_config(root, asof=ASOF, **overrides)
    return pipeline.build_context(cfg, ASOF, "monthly")


def output_files(ctx) -> dict[str, bytes]:
    return {
        p.relative_to(ctx.output_dir).as_posix(): p.read_bytes()
        for p in sorted(ctx.output_dir.rglob("*"))
        if p.is_file()
    }


def test_stage_writes_tables_summary_and_snapshot(hproject):
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    for rel in TABLES.values():
        assert (ctx.output_dir / rel).is_file(), rel
    h = ctx.artifacts["hammer"]
    assert h["regime"]["label"] in ("Risk-On", "Neutral", "Risk-Off")
    assert 0 <= h["regime"]["score"] <= 100
    assert h["active_theses"] == ["H-2026-11-01"]
    t = {x["id"]: x for x in h["theses"]}
    active = t["H-2026-11-01"]
    assert active["R"] == pytest.approx(3.0, abs=1e-3)  # (6%) / (2%)
    assert active["suggestion"] in ("maintain", "reduce")
    assert active["instruments"][0]["ticker"] == "200001"  # 1배 롱, 통과 상품
    assert t["H-EXAMPLE"]["weight"] == 0.0  # draft 는 비중 제외
    assert h["proposed_weight"] == pytest.approx(sum(x["weight"] for x in h["theses"]))
    assert h["proposed_weight"] <= h["sizing"]["hammer_total_cap"]
    # snapshot.json 직렬화 (키 정렬·NaN 없음)
    path = pipeline.write_snapshot(ctx, None)
    snap = json.loads(path.read_text(encoding="utf-8"))
    assert snap["artifacts"]["hammer"]["active_theses"] == ["H-2026-11-01"]
    assert "NaN" not in path.read_text(encoding="utf-8")

    status = pd.read_csv(ctx.output_dir / TABLES["hammer_status"], na_values=["—"])
    assert list(status["id"]) == ["H-2026-11-01", "H-EXAMPLE"]
    for col in ("R", "falsified", "stage", "suggestion", "weight", "binding", "instruments"):
        assert col in status.columns
    dash = pd.read_csv(ctx.output_dir / TABLES["macro_dashboard"], na_values=["—"])
    assert list(dash["id"]) == ctx.config.hammer_rules.indicator_ids()
    assert set(dash.loc[dash["status"] == "missing", "id"]) == {
        "foreign_net_buy_20d",
        "margin_debt_to_mktcap",
        "investor_deposits",
        "kospi_pbr",
        "kospi_per",
        "retail_net_buy_concentration",
    }

    log = yaml.safe_load(
        (ctx.output_dir / "hammer" / "review_log.yaml").read_text(encoding="utf-8")
    )
    assert set(log) == {"H-2026-11-01", "H-EXAMPLE"}
    for entry in log.values():
        ReviewLogEntry.model_validate(entry)
    for name in h["draft_files"]:
        ThesisCard.model_validate(
            yaml.safe_load((ctx.output_dir / name).read_text(encoding="utf-8"))
        )


def test_card_files_are_not_modified(hproject):
    before = {p.name: p.read_bytes() for p in (hproject / "theses").glob("*.yaml")}
    hammer_stage(ctx_for(hproject))
    after = {p.name: p.read_bytes() for p in (hproject / "theses").glob("*.yaml")}
    assert before == after


def test_stage_is_deterministic(hproject, tmp_path):
    ctx1 = ctx_for(hproject)
    hammer_stage(ctx1)
    first = output_files(ctx1)
    art1 = json.dumps(ctx1.artifacts, sort_keys=True, ensure_ascii=False)
    # 같은 폴더 재실행 + 입력 행 순서 섞기 → 같은 바이트
    cache = ParquetCache(hproject / "data" / "cache")
    macro = cache.get("macro", ASOF)
    cache.put("macro", ASOF, macro.iloc[np.argsort(-np.arange(len(macro)))].reset_index(drop=True))
    etp = cache.get("etp_master", ASOF)
    cache.put("etp_master", ASOF, etp.iloc[::-1].reset_index(drop=True))
    ctx2 = ctx_for(hproject)
    hammer_stage(ctx2)
    assert output_files(ctx2) == first
    assert json.dumps(ctx2.artifacts, sort_keys=True, ensure_ascii=False) == art1


def test_stale_draft_files_are_removed(hproject):
    ctx = ctx_for(hproject)
    stale = ctx.output_dir / "hammer" / "drafts" / "D-OLD.yaml"
    stale.parent.mkdir(parents=True)
    stale.write_text("old", encoding="utf-8")
    hammer_stage(ctx)
    assert not stale.exists()


def test_without_any_data_degrades_gracefully(project):
    ctx = ctx_for(project)
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    assert h["regime"]["label"] is None and h["regime"]["label_for_allocation"] == "Neutral"
    assert len(h["dashboard"]["missing"]) == h["dashboard"]["rows"]
    assert any("macro 결측" in n for n in h["notes"])
    assert any("etp_master 결측" in n for n in h["notes"])
    cands = (ctx.output_dir / TABLES["instrument_candidates"]).read_text(encoding="utf-8")
    assert cands.splitlines()[0].startswith("theme,leverage,rank") and len(cands.splitlines()) == 1
    ex = h["theses"][0]
    assert ex["current"] is None and ex["R"] is None and ex["falsified"] is None
    assert h["drafts"] == []


def test_risk_off_adds_hedge_draft(hproject, monkeypatch):
    real = regime.assess

    def risk_off(*a, **k):
        res = real(*a, **k)
        res.label, res.score = regime.RISK_OFF, 75.0
        return res

    monkeypatch.setattr(regime, "assess", risk_off)
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    assert h["regime"]["hedge_suggested"] is True
    assert "D-20261130-hedge-kospi" in h["drafts"]
    assert "hammer/drafts/D-20261130-hedge-kospi.yaml" in h["draft_files"]


def test_hammer_disabled_gives_zero_weights(hproject):
    ctx = ctx_for(hproject, hammer={"enabled": False})
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    assert h["enabled"] is False and h["proposed_weight"] == 0.0
    assert h["regime"]["label"] is not None  # 대시보드·국면은 그대로 계산


def test_bad_rule_in_card_stops_with_config_error(hproject):
    card = yaml.safe_load((hproject / "theses" / "H-2026-11-01.yaml").read_text(encoding="utf-8"))
    card["falsification"][0]["rule"] = "close << 1"
    (hproject / "theses" / "H-2026-11-01.yaml").write_text(
        yaml.safe_dump(card, allow_unicode=True), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="H-2026-11-01"):
        run_hammer(ctx_for(hproject))


def test_unknown_stage_theme_metric_is_config_error(hproject):
    path = hproject / "config" / "hammer_rules.yaml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("price: wti", "price: wtl"), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="wtl"):
        run_hammer(ctx_for(hproject))


def test_pipeline_stage_is_wired(hproject):
    assert pipeline.STAGES["hammer"] is hammer_stage
    ctx = ctx_for(hproject)
    table = dict(pipeline.STAGES)
    table["fetch"] = table["anvil"] = table["report"] = lambda c: None
    res = pipeline.run("run", ctx, stages=table)
    assert res.completed == ["fetch", "anvil", "hammer", "portfolio", "report"]
    assert res.pending_stage is None
    snap = json.loads((ctx.output_dir / "snapshot.json").read_text(encoding="utf-8"))
    assert snap["artifacts"]["hammer"]["tables"]["hammer_status"] == "tables/hammer_status.csv"


def test_jsonable():
    v = {
        "a": float("nan"),
        "b": pd.NA,
        "c": np.int64(3),
        "d": pd.Timestamp("2026-11-30"),
        "e": [np.float64(0.1234567891)],
        "f": np.bool_(True),
    }
    assert jsonable(v) == {
        "a": None,
        "b": None,
        "c": 3,
        "d": "2026-11-30",
        "e": [0.123457],
        "f": True,
    }


def test_hedge_draft_skipped_when_kospi_short_card_exists(hproject, monkeypatch):
    real = regime.assess

    def risk_off(*a, **k):
        res = real(*a, **k)
        res.label = regime.RISK_OFF
        return res

    monkeypatch.setattr(regime, "assess", risk_off)
    hedge = {
        "id": "H-HEDGE",
        "title": "헤지",
        "created": date(2026, 11, 1),
        "status": "active",
        "direction": "short",
        "theme": "kospi_beta",
        "hypothesis": "h",
        "falsification": [{"metric": "kospi", "rule": "z > 5"}],
        "ref_metric": "kospi",
        "entry_ref": 3000.0,
        "target": 2500.0,
        "stop": 3300.0,
        "conviction": 1,
        "max_holding_weeks": 8,
    }
    (hproject / "theses" / "H-HEDGE.yaml").write_text(
        yaml.safe_dump(hedge, allow_unicode=True), encoding="utf-8"
    )
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    assert not any("hedge" in d for d in h["drafts"])
    assert any("이미 있어 헤지 초안" in n for n in h["notes"])


def test_leveraged_only_candidates_shorten_holding(hproject):
    from hammer_data import etp_frame, etp_row

    etp = etp_frame([etp_row("9", "KODEX 미국달러선물레버리지", "미국달러선물지수", leverage=2)])
    ctx = ctx_for(hproject)
    h = run_hammer(ctx, etp=etp)
    t = next(x for x in h["theses"] if x["id"] == "H-2026-11-01")
    assert [p["leverage"] for p in t["instruments"]] == [2]
    assert t["max_holding_weeks"] == ctx.config.settings.hammer.leveraged_max_holding_weeks
