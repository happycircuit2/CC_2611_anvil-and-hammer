"""가설 점검 플래시 (사양서 §8.3) — `run --asof … --flash`.

활성 가설의 반증 조건과 가격 손절 상태만 담은 1쪽 PDF `output/YYYY-MM/flash_YYYYMMDD.pdf`.
정규 호 산출물(snapshot.json·tables/·report.pdf)을 건드리지 않도록 작업 폴더를 `flash_YYYYMMDD/` 로 분리한다:
macro(+ETF 마스터는 받지 않음)만 새로 받고 망치 단계를 그 폴더에서 돌린 결과로 그린다.
`pipeline.STAGES` 는 쓰지 않는다 — 정규 호와 단계 구성이 다르기 때문.
"""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from anvil_hammer.data.fetch import run_macro
from anvil_hammer.data.registry import build_env
from anvil_hammer.errors import AnvilHammerError
from anvil_hammer.hammer import hammer_stage
from anvil_hammer.report import review
from anvil_hammer.report.builder import (
    DISCLAIMER,
    FIXED_EPOCH,
    TITLE,
    make_env,
    resolve_font,
    templates_dir,
    write_pdf,
)

if TYPE_CHECKING:
    from anvil_hammer.pipeline import RunContext

log = logging.getLogger(__name__)


def flash_name(ctx: RunContext) -> str:
    return f"flash_{ctx.asof:%Y%m%d}"


def render_flash_html(ctx: RunContext, theses: list[dict[str, Any]]) -> str:
    cfg = ctx.config
    states = review.active_states(theses, cfg.settings.report.stop_proximity)
    font = resolve_font(ctx)
    tdir = templates_dir(cfg.root)
    page = {
        "title": TITLE,
        "asof_text": f"{ctx.asof:%Y-%m-%d}",
        "disclaimer": DISCLAIMER,
        "font": font,
        "font_uri": Path(font.path).as_uri(),
        "css": (tdir / "report.css").read_text(encoding="utf-8"),
        "created": f"{ctx.asof:%Y-%m-%d}{FIXED_EPOCH}",
        "states": states,
        "n_fals": sum(s["falsified"] for s in states),
        "n_hit": sum(s["stop_hit"] for s in states),
        "n_near": sum(s["stop_near"] for s in states),
    }
    return make_env(cfg.root).get_template("flash.html.j2").render(**page)


def run_flash(ctx: RunContext, refresh: bool = True) -> Path:
    """플래시를 만들어 PDF 경로를 돌려준다. `refresh` 면 macro 만 새로 받는다 (실패해도 기존 캐시로 계속)."""
    from anvil_hammer.pipeline import write_snapshot  # 순환 import 방지

    work = dataclasses.replace(
        ctx,
        output_dir=ctx.output_dir / flash_name(ctx),
        artifacts={},
        completed=[],
        cadence="flash",
    )
    if refresh:
        summary, _ = run_macro(build_env(ctx.config), work)
        work.artifacts["fetch"] = {"datasets": {"macro": summary}}
    hammer_stage(work)
    work.completed.append("hammer")
    hammer = work.artifacts.get("hammer") or {}
    html = render_flash_html(work, list(hammer.get("theses") or []))
    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    (work.output_dir / "flash.html").write_text(html, encoding="utf-8")
    try:
        path = write_pdf(html, ctx.output_dir, f"{flash_name(ctx)}.pdf", ctx.asof)
    except ImportError as exc:
        raise AnvilHammerError(
            f"PDF 렌더 라이브러리가 없습니다 ({exc}) — pip install -e '.[report]'"
        ) from exc
    write_snapshot(work, None)  # 작업 폴더의 snapshot.json — 정규 호 snapshot 은 건드리지 않는다
    log.info("플래시 저장: %s", path)
    return path
