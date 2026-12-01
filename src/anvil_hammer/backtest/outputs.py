"""검증 산출물 계약 (docs/backtest.md §산출물) — CSV + 차트 PNG + manifest.json.

`{output_dir}/` (기본 `output/validation/`)
- `manifest.json`                         : 기간·설정·데이터 출처·요약·한계 메모·파일 목록 (키 정렬, 실행 시각 없음)
- `tables/anvil_quantile_summary.csv`     : 분위별 평균·중앙값·초과수익·적중률 + 유니버스 평균 + 스프레드(NW t)
- `tables/anvil_quantile_by_period.csv`   : 기준일 × 분위 (기간별 표)
- `tables/anvil_by_year.csv`              : 연도별 상·하위·스프레드
- `tables/anvil_gate_buckets.csv`         : 관문 통과/탈락/판정 불가별 이후 수익률
- `tables/anvil_param_sweep.csv`          : 기본값 + 탐색 변형 (보고서에는 기본값만)
- `tables/anvil_coverage.csv`             : 기준일별 표본·폐지·분할 제외·상장 목록 스냅샷
- `tables/anvil_observations.csv`         : 종목 × 기준일 관측 (감사용)
- `tables/regime_monthly.csv`             : 월말별 RiskScore·국면·구성요소·이력 부족·이후 수익률/낙폭
- `tables/regime_summary.csv`             : (부분집합, 국면, 기간)별 요약
- `charts/anvil_quantiles.png`, `charts/anvil_spread.png`, `charts/regime_forward.png` (300dpi)

CSV: UTF-8, 쉼표, 결측은 빈 칸, 수익률·비율은 소수(0.05 = 5%), 실수는 유효숫자 10자리. 같은 입력 → 같은 바이트.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer import __version__

log = logging.getLogger(__name__)

MANIFEST = "manifest.json"
KIND = "anvil_hammer.validation"
NOTICE = (
    "참고용 검증 — 과거 데이터로 규칙을 사후 점검한 결과이며 미래 성과를 보장하지 않습니다. "
    "투자 권유가 아닙니다. 보고서에는 기본 설정 결과만 싣고, 파라미터 탐색 결과는 별도 표로만 남깁니다."
)
TABLES = {
    "anvil_summary": "tables/anvil_quantile_summary.csv",
    "anvil_by_period": "tables/anvil_quantile_by_period.csv",
    "anvil_by_year": "tables/anvil_by_year.csv",
    "anvil_gate": "tables/anvil_gate_buckets.csv",
    "anvil_sweep": "tables/anvil_param_sweep.csv",
    "anvil_coverage": "tables/anvil_coverage.csv",
    "anvil_observations": "tables/anvil_observations.csv",
    "regime_monthly": "tables/regime_monthly.csv",
    "regime_summary": "tables/regime_summary.csv",
}
CHARTS = {
    "anvil_quantiles": "charts/anvil_quantiles.png",
    "anvil_spread": "charts/anvil_spread.png",
    "regime_forward": "charts/regime_forward.png",
}


def write_csv(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    for c in out.columns:
        if out[c].dtype == object:
            out[c] = out[c].map(lambda v: v.isoformat() if isinstance(v, date) else v)
    out.to_csv(path, index=False, encoding="utf-8", lineterminator="\n", float_format="%.10g")


def jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [jsonable(v) for v in obj]
    if isinstance(obj, bool | np.bool_):
        return bool(obj)
    if isinstance(obj, int | np.integer):
        return int(obj)
    if isinstance(obj, float | np.floating):
        x = float(obj)
        return None if math.isnan(x) or math.isinf(x) else round(x, 8)
    if isinstance(obj, date):
        return obj.isoformat()
    if obj is None or obj is pd.NA or obj is pd.NaT:
        return None
    return obj


def write_manifest(out: Path, manifest: dict[str, Any]) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / MANIFEST
    payload = {"kind": KIND, "version": __version__, "notice": NOTICE, **manifest}
    text = json.dumps(jsonable(payload), ensure_ascii=False, sort_keys=True, indent=2)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def read_manifest(out: Path) -> dict[str, Any] | None:
    path = out / MANIFEST
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("kind") == KIND else None


# --------------------------------------------------------------------------- 차트
def _pct(v: float) -> str:
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v * 100:.1f}%"


def anvil_quantile_chart(summary: pd.DataFrame, n_q: int) -> bytes:
    from anvil_hammer.report import charts

    plt = charts.plt
    q = summary[summary["row"].str.match(r"^Q\d+$")]
    uni = summary.loc[summary["row"] == "유니버스 평균", "mean_ret"]
    if q.empty or q["mean_ret"].isna().all():
        return charts._empty(6.0, 2.6, "모루 백테스트 결과 없음")
    fig, ax = plt.subplots(figsize=(6.0, 2.6))
    x = np.arange(len(q))
    vals = q["mean_ret"].astype("float64").to_numpy() * 100
    colors = [
        charts.ANVIL if i == 0 else (charts.CASH if i == len(q) - 1 else "#7C93B4") for i in x
    ]
    ax.bar(x, np.nan_to_num(vals), color=colors, width=0.6)
    for i, (v, n) in enumerate(zip(vals, q["n_obs"], strict=True)):
        if not math.isnan(v):
            ax.text(
                i,
                v,
                f"{v:.1f}%\n(n={int(n)})",
                ha="center",
                va="bottom" if v >= 0 else "top",
                fontsize=6.5,
            )
    if len(uni) and not math.isnan(float(uni.iloc[0])):
        ax.axhline(
            float(uni.iloc[0]) * 100, color=charts.HAMMER, lw=1, ls="--", label="유니버스 평균"
        )
        ax.legend(frameon=False, fontsize=7, loc="lower right", bbox_to_anchor=(1.0, 1.0))
    ax.axhline(0, color=charts.GRID, lw=0.8)
    # 막대 끝 두 줄 주석(수익률·n)이 축 안에 들도록 — 음수 막대의 주석이 x축 눈금 글자와 겹쳤다
    ax.margins(y=0.3)
    ax.set_xticks(
        x,
        [
            f"{r}{' (상위)' if i == 0 else (' (하위)' if i == len(q) - 1 else '')}"
            for i, r in enumerate(q["row"])
        ],
    )
    ax.set_ylabel("기준일 평균 순수익률 (%)")
    fig.tight_layout()
    return charts._png(fig)


def anvil_spread_chart(by_period: pd.DataFrame, n_q: int) -> bytes:
    from anvil_hammer.report import charts

    plt = charts.plt
    if by_period.empty:
        return charts._empty(6.0, 2.4, "모루 백테스트 결과 없음")
    p = by_period.pivot_table(index="rebalance_date", columns="quantile", values="mean_ret")
    if 1 not in p or n_q not in p:
        return charts._empty(6.0, 2.4, "스프레드 계산 불가")
    sp = (p[1] - p[n_q]).sort_index() * 100
    fig, ax = plt.subplots(figsize=(6.0, 2.4))
    x = np.arange(len(sp))
    ax.bar(
        x,
        np.nan_to_num(sp.to_numpy()),
        color=[charts.ANVIL if v >= 0 else charts.CASH for v in sp],
        width=0.7,
    )
    ax.axhline(0, color=charts.GRID, lw=0.8)
    step = max(1, len(sp) // 12)
    ax.set_xticks(
        x[::step],
        [pd.Timestamp(d).strftime("%Y-%m") for d in sp.index[::step]],
        rotation=45,
        ha="right",
    )
    ax.set_ylabel(f"Q1-Q{n_q} (%p)")
    fig.tight_layout()
    return charts._png(fig)


def regime_chart(summary: pd.DataFrame, horizons: list[int]) -> bytes:
    from anvil_hammer.backtest.regime_bt import LABELS, SUBSET_ALL
    from anvil_hammer.report import charts

    plt = charts.plt
    s = summary[summary["subset"] == SUBSET_ALL]
    if s.empty or s["n"].sum() == 0:
        return charts._empty(6.0, 2.6, "국면 사후 검증 결과 없음")
    fig, axes = plt.subplots(1, 2, figsize=(6.4, 2.6))
    colors = {LABELS[0]: charts.ANVIL, LABELS[1]: charts.CASH, LABELS[2]: charts.HAMMER}
    width = 0.8 / len(LABELS)
    x = np.arange(len(horizons))
    for ax, col, title in (
        (axes[0], "mean_return", "이후 평균 수익률"),
        (axes[1], "mean_mdd", "이후 평균 최대 낙폭"),
    ):
        for j, lab in enumerate(LABELS):
            vals = [
                float(s.loc[(s["label"] == lab) & (s["horizon_m"] == h), col].iloc[0]) * 100
                if len(s.loc[(s["label"] == lab) & (s["horizon_m"] == h)])
                else float("nan")
                for h in horizons
            ]
            ax.bar(
                x + (j - 1) * width, np.nan_to_num(vals), width=width, color=colors[lab], label=lab
            )
        ax.axhline(0, color=charts.GRID, lw=0.8)
        ax.set_xticks(x, [f"{h}개월" for h in horizons])
        ax.set_title(title, fontsize=8, color=charts.MUTED)
        ax.set_ylabel("%")
    axes[0].legend(frameon=False, fontsize=6.5)
    fig.tight_layout()
    return charts._png(fig)


def write_charts(
    out: Path, anvil_res: Any, regime_res: Any, bt: Any, font_family: str
) -> dict[str, str]:
    from anvil_hammer.report import charts

    charts.setup(font_family)
    made: dict[str, str] = {}
    if anvil_res is not None:
        n_q = bt.anvil.n_quantiles
        for key, data in (
            ("anvil_quantiles", anvil_quantile_chart(anvil_res.summary, n_q)),
            ("anvil_spread", anvil_spread_chart(anvil_res.by_period, n_q)),
        ):
            p = out / CHARTS[key]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            made[key] = CHARTS[key]
    if regime_res is not None:
        p = out / CHARTS["regime_forward"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(regime_chart(regime_res.summary, bt.regime.horizons_months))
        made["regime_forward"] = CHARTS["regime_forward"]
    return made
