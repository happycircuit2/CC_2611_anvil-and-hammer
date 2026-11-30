"""P4 테스트용 합성 프로젝트 — 모루(3종목)·망치(활성 카드 1)·매크로 캐시를 깔고 단계를 이어 실행한다."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml

import anvil_data as D
from anvil_hammer import pipeline
from anvil_hammer.config import load_config
from anvil_hammer.data.store import ParquetCache
from hammer_data import full_macro, sample_etp

ASOF = date(2026, 11, 30)
NOOP = lambda ctx: None  # noqa: E731


def active_card(macro) -> dict:
    cur = float(macro[macro["series_id"] == "usdkrw"].sort_values("date")["value"].iloc[-1])
    return {
        "id": "H-2026-11-01",
        "title": "원화 약세 가설 (테스트)",
        "created": date(2026, 10, 31),
        "status": "active",
        "direction": "long",
        "theme": "usdkrw",
        "hypothesis": "한미 금리차 확대로 원/달러가 오를 수 있다는 가설 (테스트용).",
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


def full_project(project: Path) -> Path:
    D.write_project(project)
    macro = full_macro()
    cache = ParquetCache(project / "data" / "cache")
    cache.put("macro", ASOF, macro)
    cache.put("etp_master", ASOF, sample_etp())
    (project / "theses" / "H-2026-11-01.yaml").write_text(
        yaml.safe_dump(active_card(macro), allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return project


def make_ctx(root: Path, **overrides):
    cfg = load_config(root, asof=ASOF, **overrides)
    return pipeline.build_context(cfg, ASOF, "monthly")


def run_all(root: Path, **overrides):
    """fetch 만 건너뛰고 anvil → hammer → portfolio → report 를 실행한다."""
    ctx = make_ctx(root, **overrides)
    table = dict(pipeline.STAGES)
    table["fetch"] = NOOP
    return ctx, pipeline.run("run", ctx, stages=table)
