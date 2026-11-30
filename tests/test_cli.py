from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from anvil_hammer.cli import EXIT_CONFIG, EXIT_OK, main
from anvil_hammer.config import load_config
from anvil_hammer.pipeline import build_context, run
from anvil_hammer.utils.dates import is_full_rescreen, issue_month, parse_asof


def test_help(capsys):
    with pytest.raises(SystemExit) as ei:
        main(["--help"])
    assert ei.value.code == 0
    assert "run" in capsys.readouterr().out


def test_run_completes_with_missing_data(project: Path, capsys):
    """키·네트워크가 없어 데이터가 전부 결측이어도 끝까지 가서 PDF 를 만든다 (결측은 "—")."""
    code = main(["--root", str(project), "run", "--asof", "2026-11-30"])
    assert code == EXIT_OK
    captured = capsys.readouterr()
    assert "결측" in captured.out
    snap = json.loads((project / "output/2026-11/snapshot.json").read_text(encoding="utf-8"))
    assert snap["completed_stages"] == ["fetch", "anvil", "hammer", "portfolio", "report"]
    assert snap["pending_stage"] is None
    assert set(snap["artifacts"]["fetch"]["unavailable"]) >= {"prices", "fundamentals"}
    assert snap["artifacts"]["anvil"]["status"] == "unavailable"
    assert (project / "output/2026-11/tables/anvil_candidates.csv").exists()
    assert (project / "output/2026-11/report.pdf").read_bytes().startswith(b"%PDF")
    assert snap["issue"] == "2026-12"
    assert snap["full_rescreen"] is True  # 12월호 = 분기 재심사 호


def test_run_stops_at_unimplemented_stage(project: Path, capsys):
    from anvil_hammer import pipeline

    table = dict(pipeline.STAGES)
    table["report"] = pipeline._todo("PX", "임시")
    ctx = build_context(load_config(project), date(2026, 11, 30), "monthly")
    res = run("run", ctx, table)
    assert res.pending_stage == "report" and not res.ok


def test_bad_asof(project: Path):
    assert main(["--root", str(project), "fetch", "--asof", "30/11/2026"]) == EXIT_CONFIG


def test_completed_pipeline_with_stub_stages(project: Path):
    cfg = load_config(project)
    ctx = build_context(cfg, date(2026, 11, 30), "monthly")
    stages = {
        n: (lambda c, n=n: c.artifacts.__setitem__(n, "ok"))
        for n in ("fetch", "anvil", "hammer", "portfolio", "report")
    }
    result = run("run", ctx, stages)
    assert result.ok and result.completed == list(stages)


def test_snapshot_is_deterministic(project: Path):
    texts = []
    for _ in range(2):
        main(["--root", str(project), "run", "--asof", "2026-11-30"])
        texts.append((project / "output/2026-11/snapshot.json").read_bytes())
    assert texts[0] == texts[1]


def test_dates():
    assert parse_asof("20261130") == date(2026, 11, 30)
    assert issue_month(date(2026, 12, 31)) == date(2027, 1, 1)
    assert is_full_rescreen(date(2026, 3, 31), [4, 6, 9, 12])  # 4월호
    assert not is_full_rescreen(date(2026, 4, 30), [4, 6, 9, 12])  # 5월호
    assert is_full_rescreen(date(2026, 4, 30), [4, 6, 9, 12], forced=True)


def test_ok_exit_code_constant():
    assert EXIT_OK == 0
