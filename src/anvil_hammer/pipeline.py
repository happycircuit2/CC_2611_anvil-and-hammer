"""파이프라인 오케스트레이션 (사양서 §2).

fetch → anvil → hammer → portfolio → report 순서로 단계를 실행한다. 각 단계는 `RunContext`
를 받아 산출물을 `ctx.artifacts` 에 넣는다. 아직 구현되지 않은 단계는 `StageNotImplemented`
를 던지고, 파이프라인은 그 지점까지의 상태를 `snapshot.json` 에 남긴 채 멈춘다.

재현성: 난수를 쓰지 않으며 snapshot 은 키 정렬된 JSON 이다. 실행 시각 같은 비결정적 값은 넣지 않는다.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from anvil_hammer import __version__
from anvil_hammer.config import AppConfig
from anvil_hammer.errors import StageNotImplemented
from anvil_hammer.hammer import hammer_stage
from anvil_hammer.portfolio import portfolio_stage
from anvil_hammer.utils.dates import is_full_rescreen, issue_month

log = logging.getLogger(__name__)


@dataclass
class RunContext:
    config: AppConfig
    asof: date
    cadence: str
    full_rescreen: bool
    output_dir: Path
    artifacts: dict[str, Any] = field(default_factory=dict)
    completed: list[str] = field(default_factory=list)


Stage = Callable[[RunContext], None]


def _todo(phase: str, what: str) -> Stage:
    def stage(ctx: RunContext) -> None:
        raise StageNotImplemented(f"{phase}: {what} — 아직 구현되지 않았습니다")

    return stage


def _fetch_stage(ctx: RunContext) -> None:
    from anvil_hammer.data.fetch import fetch_stage  # 순환 import 방지 (fetch → pipeline 타입)

    fetch_stage(ctx)


def _anvil_stage(ctx: RunContext) -> None:
    from anvil_hammer.anvil.stage import anvil_stage  # 순환 import 방지 (stage → pipeline 타입)

    anvil_stage(ctx)


def _report_stage(ctx: RunContext) -> None:
    from anvil_hammer.report.stage import report_stage  # 무거운 import(matplotlib 등)는 지연

    report_stage(ctx)


#: 단계 이름 → 구현. 하위 단계(P1~P4)가 구현되면 이 표의 항목을 실제 함수로 교체한다.
STAGES: dict[str, Stage] = {
    "fetch": _fetch_stage,
    "anvil": _anvil_stage,
    "hammer": hammer_stage,
    "portfolio": portfolio_stage,
    "report": _report_stage,
}

COMMAND_STAGES: dict[str, list[str]] = {
    "run": ["fetch", "anvil", "hammer", "portfolio", "report"],
    "fetch": ["fetch"],
    "render": ["report"],
}


@dataclass(frozen=True)
class RunResult:
    command: str
    output_dir: Path
    completed: list[str]
    pending_stage: str | None
    message: str

    @property
    def ok(self) -> bool:
        return self.pending_stage is None


def build_context(
    config: AppConfig, asof: date, cadence: str, force_full_rescreen: bool = False
) -> RunContext:
    out_tmpl = config.settings.report.output_dir
    output_dir = config.path(out_tmpl.format(asof=asof))
    return RunContext(
        config=config,
        asof=asof,
        cadence=cadence,
        full_rescreen=is_full_rescreen(
            asof, config.settings.full_rescreen_months, forced=force_full_rescreen
        ),
        output_dir=output_dir,
    )


def snapshot_payload(ctx: RunContext, pending: str | None) -> dict[str, Any]:
    return {
        "version": __version__,
        "asof": ctx.asof.isoformat(),
        "issue": issue_month(ctx.asof).strftime("%Y-%m"),
        "cadence": ctx.cadence,
        "full_rescreen": ctx.full_rescreen,
        "risk_preset": ctx.config.settings.risk_preset,
        "completed_stages": list(ctx.completed),
        "pending_stage": pending,
        "artifacts": {k: ctx.artifacts[k] for k in sorted(ctx.artifacts)},
    }


def write_snapshot(ctx: RunContext, pending: str | None) -> Path:
    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    path = ctx.output_dir / "snapshot.json"
    text = json.dumps(snapshot_payload(ctx, pending), ensure_ascii=False, sort_keys=True, indent=2)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def run(command: str, ctx: RunContext, stages: dict[str, Stage] | None = None) -> RunResult:
    table = STAGES if stages is None else stages
    pending: str | None = None
    message = "완료"
    for name in COMMAND_STAGES[command]:
        log.info("단계 시작: %s", name)
        try:
            table[name](ctx)
        except StageNotImplemented as exc:
            pending, message = name, str(exc)
            break
        ctx.completed.append(name)
    write_snapshot(ctx, pending)
    return RunResult(command, ctx.output_dir, list(ctx.completed), pending, message)
