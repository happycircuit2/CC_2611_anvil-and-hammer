from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from anvil_hammer.cli import EXIT_CONFIG, EXIT_OK, EXIT_PENDING, main
from anvil_hammer.config import load_config
from anvil_hammer.pipeline import build_context, run
from anvil_hammer.utils.dates import is_full_rescreen, issue_month, parse_asof


def test_help(capsys):
    with pytest.raises(SystemExit) as ei:
        main(["--help"])
    assert ei.value.code == 0
    assert "run" in capsys.readouterr().out


def test_run_stops_at_unimplemented_stage(project: Path, capsys):
    code = main(["--root", str(project), "run", "--asof", "2026-11-30"])
    assert code == EXIT_PENDING
    captured = capsys.readouterr()
    assert "P2" in captured.err  # fetch(P1)는 키·네트워크 없이도 결측으로 끝나고 anvil 에서 멈춤
    assert "결측" in captured.out
    snap = json.loads((project / "output/2026-11/snapshot.json").read_text(encoding="utf-8"))
    assert snap["completed_stages"] == ["fetch"]
    assert snap["pending_stage"] == "anvil"
    assert set(snap["artifacts"]["fetch"]["unavailable"]) >= {"prices", "fundamentals"}
    assert snap["issue"] == "2026-12"
    assert snap["full_rescreen"] is True  # 12월호 = 분기 재심사 호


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
