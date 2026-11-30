"""파이프라인 `report` 단계 (P4, 사양서 §7) — `output/YYYY-MM/report.pdf` 생성.

`run` 에서는 방금 계산한 `ctx.artifacts` 를, `render` 에서는 저장된 snapshot.json·tables/*.csv 를 읽는다.
WeasyPrint(`pip install -e ".[report]"`)가 없으면 `DataUnavailable` 대신 설치 안내와 함께 실패한다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from anvil_hammer.errors import AnvilHammerError
from anvil_hammer.report.builder import build_pdf
from anvil_hammer.report.data import Inputs

if TYPE_CHECKING:
    from anvil_hammer.pipeline import RunContext

log = logging.getLogger(__name__)


def report_stage(ctx: RunContext) -> None:
    inp = Inputs(ctx)
    # `render` 단독 실행에서도 snapshot.json 이 저장된 산출물을 잃지 않게 읽은 값을 되돌려 놓는다
    for name, art in (
        ("fetch", inp.fetch),
        ("anvil", inp.anvil),
        ("hammer", inp.hammer),
        ("portfolio", inp.portfolio),
    ):
        if art:
            ctx.artifacts.setdefault(name, art)
    try:
        path = build_pdf(inp, ctx.output_dir, ctx.config.root)
    except ImportError as exc:
        raise AnvilHammerError(
            f"PDF 렌더 라이브러리가 없습니다 ({exc}) — pip install -e '.[report]' 후 "
            "Pango 시스템 라이브러리와 한글 폰트(Noto Sans KR/CJK)가 필요합니다"
        ) from exc
    ctx.artifacts["report"] = {"path": path.name, "asof": ctx.asof.isoformat()}
    log.info("보고서 저장: %s", path)
