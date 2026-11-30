"""보고서 부록 B (선택) — 참고용 검증 산출물(`python -m anvil_hammer backtest`)을 읽어 부록용 값으로 바꾼다.

계약: docs/backtest.md. 산출물이 없거나, manifest 가 깨졌거나, 검증 데이터의 마지막 날짜가 이번 호 기준일보다
늦으면(과거 호를 다시 렌더할 때 그 시점에 없던 결과가 섞이지 않게) `None` → 템플릿이 섹션을 생략한다.
보고서에는 기본 설정 결과만 싣는다 (파라미터 탐색 표는 싣지 않고 존재만 알린다).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pandas as pd

from anvil_hammer.errors import ConfigError

log = logging.getLogger(__name__)

MAX_NOTES = 6


def _records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    df = pd.read_csv(path, encoding="utf-8")
    return df.astype(object).where(df.notna(), None).to_dict("records")


def regime_rows(rows: list[dict[str, Any]], all_: str, ok: str) -> list[dict[str, Any]]:
    """'전체' 행에 '이력 충분' 부분집합의 표본 수(n_ok)를 붙인다."""
    ok_n = {(r["label"], int(r["horizon_m"])): r["n"] for r in rows if r.get("subset") == ok}
    out = []
    for r in rows:
        if r.get("subset") == all_:
            out.append({**r, "n_ok": ok_n.get((r["label"], int(r["horizon_m"])))})
    return out


def validation_appendix(inp: Any, out: Path) -> dict[str, Any] | None:
    from anvil_hammer.backtest import outputs
    from anvil_hammer.backtest.config import load_backtest_config
    from anvil_hammer.backtest.regime_bt import SUBSET_ALL, SUBSET_OK

    for old in sorted((out / "charts").glob("validation_*.png")):
        old.unlink()  # 이전 렌더의 부록 B 차트가 남아 산출물과 어긋나지 않게
    cfg = inp.ctx.config
    try:
        bt = load_backtest_config(cfg.root)
    except ConfigError as exc:
        log.warning("부록 B 생략 — backtest 설정 오류: %s", exc)
        return None
    vdir = cfg.path(bt.output_dir)
    m = outputs.read_manifest(vdir)
    if not m:
        return None
    data_end = m.get("data_end")
    if not data_end or str(data_end) > inp.asof.isoformat():
        log.info("부록 B 생략 — 검증 데이터 마지막 날짜 %s 가 기준일 %s 이후", data_end, inp.asof)
        return None
    imgs: dict[str, str] = {}
    for key, rel in (m.get("charts") or {}).items():
        src = vdir / rel
        if src.is_file():
            dst = out / "charts" / f"validation_{Path(rel).name}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
            imgs[key] = f"charts/{dst.name}"
    tables = m.get("tables") or {}
    anvil = m.get("anvil") or {}
    regime = m.get("regime") or {}
    a_rows = _records(vdir / tables["anvil_summary"]) if "anvil_summary" in tables else []
    r_rows = _records(vdir / tables["regime_summary"]) if "regime_summary" in tables else []
    sweep_n = len(_records(vdir / tables["anvil_sweep"])) - 1 if "anvil_sweep" in tables else 0
    notes = [*(anvil.get("notes") or []), *(regime.get("notes") or []), *(m.get("notes") or [])]
    return {
        "notice": m.get("notice") or outputs.NOTICE,
        "data_end": data_end,
        "anvil": anvil if anvil.get("status") == "ok" else None,
        "anvil_rows": a_rows,
        "n_q": (m.get("config") or {}).get("anvil", {}).get("n_quantiles"),
        "horizon": (m.get("config") or {}).get("anvil", {}).get("horizon_months"),
        "sweep_variants": max(sweep_n, 0),
        "regime": regime if regime.get("status") == "ok" else None,
        "regime_rows": regime_rows(r_rows, SUBSET_ALL, SUBSET_OK),
        "img": imgs,
        "notes": notes[:MAX_NOTES],
        "notes_more": max(len(notes) - MAX_NOTES, 0),
    }
