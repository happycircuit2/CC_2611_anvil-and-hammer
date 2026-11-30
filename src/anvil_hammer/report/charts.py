"""보고서 차트 (matplotlib → PNG 300dpi). 모루 = 남색, 망치 = 주황, 현금 = 회색.

결정성: Agg 백엔드, 고정 rcParams, PNG 메타데이터(Software) 제거. 난수 없음.
한글 폰트는 설치된 Noto Sans KR / Noto Sans CJK KR 등을 순서대로 찾는다 (없으면 경고 + 기본 폰트).
"""

from __future__ import annotations

import functools
import io
import logging
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib import font_manager  # noqa: E402

log = logging.getLogger(__name__)

DPI = 300
ANVIL, HAMMER, CASH = "#1F3A5F", "#D9622B", "#8A8F98"
INK, MUTED, GRID = "#1D2733", "#5B6572", "#E3E6EA"
FONT_CANDIDATES = ["Noto Sans KR", "Noto Sans CJK KR", "Pretendard", "NanumGothic", "Malgun Gothic"]


@functools.lru_cache(maxsize=4)
def korean_font(preferred: str | None = None) -> str | None:
    have = {f.name for f in font_manager.fontManager.ttflist}
    for name in ([preferred] if preferred else []) + FONT_CANDIDATES:
        if name in have:
            return name
    log.warning("한글 폰트를 찾지 못함 (Noto Sans KR 설치 필요) — 차트 글자가 깨질 수 있음")
    return None


def setup(preferred: str | None = None) -> None:
    font = korean_font(preferred)
    plt.rcParams.update(
        {
            "font.family": [font] if font else ["sans-serif"],
            "axes.unicode_minus": False,
            "axes.edgecolor": GRID,
            "axes.labelcolor": MUTED,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
            "text.color": INK,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "figure.facecolor": "white",
            "savefig.facecolor": "white",
            "font.size": 8,
        }
    )


def _png(fig: Any) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, metadata={"Software": None}, bbox_inches=None)
    plt.close(fig)
    return buf.getvalue()


def _empty(fig_w: float, fig_h: float, message: str) -> bytes:
    fig = plt.figure(figsize=(fig_w, fig_h))
    fig.text(0.5, 0.5, message, ha="center", va="center", color=MUTED)
    return _png(fig)


def allocation_donut(anvil: float, hammer: float, cash: float) -> bytes:
    fig, ax = plt.subplots(figsize=(3.4, 3.0))
    vals = [max(anvil, 0), max(hammer, 0), max(cash, 0)]
    if sum(vals) <= 0:
        plt.close(fig)
        return _empty(3.4, 3.0, "배분 데이터 결측")
    labels = ["모루", "망치", "현금"]
    colors = [ANVIL, HAMMER, CASH]
    ax.pie(
        vals,
        colors=colors,
        startangle=90,
        counterclock=False,
        wedgeprops={"width": 0.38, "edgecolor": "white", "linewidth": 2},
    )
    ax.text(0, 0, "권장\n배분", ha="center", va="center", color=MUTED, fontsize=9)
    ax.legend(
        handles=[plt.Rectangle((0, 0), 1, 1, color=c) for c in colors],
        labels=[f"{lab} {v * 100:.1f}%" for lab, v in zip(labels, vals, strict=True)],
        loc="upper center",
        bbox_to_anchor=(0.5, 0.0),
        ncol=3,
        frameon=False,
        fontsize=7.5,
    )
    fig.subplots_adjust(left=0.02, right=0.98, top=0.98, bottom=0.12)
    return _png(fig)


def regime_chart(
    components: dict[str, dict[str, Any]], score: float | None, label: str | None
) -> bytes:
    rows = [(k, v) for k, v in sorted(components.items())]
    fig, ax = plt.subplots(figsize=(6.6, 0.28 * max(len(rows), 3) + 0.9))
    if not rows:
        plt.close(fig)
        return _empty(6.6, 2.0, "국면 구성요소 결측")
    ys = np.arange(len(rows))[::-1]
    for y, (_k, v) in zip(ys, rows, strict=True):
        s = v.get("score")
        ok = bool(v.get("available")) and s is not None
        ax.barh(y, s if ok else 0, height=0.55, color=HAMMER if ok else GRID)
        ax.text(
            (s if ok else 0) + 1.5,
            y,
            f"{s:.0f}" if ok else "결측",
            va="center",
            fontsize=7,
            color=INK if ok else MUTED,
        )
    ax.set_yticks(ys, [k for k, _ in rows], fontsize=7)
    ax.set_xlim(0, 110)
    for x in (40, 60):
        ax.axvline(x, color=MUTED, lw=0.6, ls=(0, (3, 3)))
    ax.text(40, len(rows) - 0.3, "Risk-On <40", fontsize=6.5, color=MUTED, ha="right")
    ax.text(60, len(rows) - 0.3, "Risk-Off >60", fontsize=6.5, color=MUTED, ha="left")
    if score is not None:
        ax.axvline(score, color=ANVIL, lw=1.4)
        ax.text(
            score,
            -0.9,
            f"종합 {score:.1f} ({label or '—'})",
            color=ANVIL,
            fontsize=7.5,
            ha="center",
        )
    ax.set_xlabel("스트레스 점수 (0~100, 높을수록 위험 회피 쪽)", fontsize=7)
    ax.grid(axis="x", color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    fig.tight_layout()
    return _png(fig)


MACRO_PANELS = [
    ("usdkrw", "원/달러", "원"),
    ("us_kr_rate_gap", "한미 금리차 (미−한)", "%p"),
    ("exports_yoy", "수출 YoY", "%"),
    ("margin_debt_to_mktcap", "신용융자잔고/시총", "%"),
    ("kospi_pbr", "KOSPI PBR", "배"),
    ("vkospi", "VKOSPI", "pt"),
]


def macro_panel(series: dict[str, pd.Series | None], asof: pd.Timestamp, years: int = 5) -> bytes:
    fig, axes = plt.subplots(3, 2, figsize=(6.9, 6.0))
    start = asof - pd.DateOffset(years=years)
    for ax, (sid, title, unit) in zip(axes.ravel(), MACRO_PANELS, strict=True):
        s = series.get(sid)
        ax.set_title(f"{title} ({unit})", fontsize=8, loc="left", color=INK)
        if s is None or s.dropna().empty:
            ax.text(
                0.5,
                0.5,
                "데이터 결측",
                transform=ax.transAxes,
                ha="center",
                va="center",
                color=MUTED,
            )
            ax.set_xticks([])
            ax.set_yticks([])
            continue
        s = s.dropna()
        s = s[(s.index >= start) & (s.index <= asof)]
        if s.empty:
            ax.text(
                0.5,
                0.5,
                "최근 5년 데이터 없음",
                transform=ax.transAxes,
                ha="center",
                va="center",
                color=MUTED,
            )
            continue
        ax.plot(s.index, s.values, color=HAMMER, lw=1.2)
        ax.scatter(
            [s.index[-1]],
            [s.values[-1]],
            color=HAMMER,
            s=14,
            zorder=3,
            edgecolor="white",
            linewidth=1,
        )
        ax.annotate(
            f"{s.values[-1]:,.2f}", (s.index[-1], s.values[-1]), textcoords="offset points",
            xytext=(-4, 5), ha="right", fontsize=7, color=INK,
        )  # fmt: skip
        ax.grid(axis="y", color=GRID, lw=0.5)
        ax.tick_params(labelsize=6.5)
    fig.tight_layout()
    return _png(fig)


def funnel_chart(stages: list[tuple[str, int]]) -> bytes:
    stages = [(k, v) for k, v in stages if v is not None]
    if not stages:
        return _empty(6.6, 2.2, "스크리닝 요약 결측")
    fig, ax = plt.subplots(figsize=(6.6, 0.5 * len(stages) + 0.6))
    ys = np.arange(len(stages))[::-1]
    top = max(v for _, v in stages) or 1
    for y, (_k, v) in zip(ys, stages, strict=True):
        ax.barh(y, v, height=0.6, color=ANVIL)
        ax.text(v + top * 0.01, y, f"{v:,}", va="center", fontsize=8)
    ax.set_yticks(ys, [k for k, _ in stages], fontsize=8)
    ax.set_xlim(0, top * 1.12)
    ax.grid(axis="x", color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    fig.tight_layout()
    return _png(fig)


def sector_chart(
    sectors: dict[str, float],
    title: str = "업종별 비중 (포트폴리오 대비)",
    cap: float | None = None,
) -> bytes:
    items = sorted(((k, v) for k, v in sectors.items() if v > 0), key=lambda kv: (-kv[1], kv[0]))
    if not items:
        return _empty(6.6, 2.2, "업종 분포 결측")
    fig, ax = plt.subplots(figsize=(6.6, 0.3 * len(items) + 0.7))
    ys = np.arange(len(items))[::-1]
    for y, (_k, v) in zip(ys, items, strict=True):
        ax.barh(y, v * 100, height=0.6, color=ANVIL)
        ax.text(v * 100 + 0.4, y, f"{v * 100:.1f}%", va="center", fontsize=7.5)
    ax.set_yticks(ys, [k for k, _ in items], fontsize=7.5)
    if cap:
        ax.axvline(cap * 100, color=HAMMER, lw=1, ls=(0, (3, 3)))
        ax.text(
            cap * 100,
            len(items) - 0.4,
            f"상한 {cap * 100:.0f}%",
            color=HAMMER,
            fontsize=7,
            ha="center",
        )
    ax.set_xlim(0, max(max(v for _, v in items) * 100 * 1.2, (cap or 0) * 100 * 1.1))
    ax.set_title(title, fontsize=8, loc="left")
    ax.grid(axis="x", color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    fig.tight_layout()
    return _png(fig)


def parse_series(text: Any) -> list[tuple[int, float]]:
    """'2021:0.12;2022:0.15' → [(2021, .12), (2022, .15)]."""
    out: list[tuple[int, float]] = []
    if not isinstance(text, str):
        return out
    for part in text.split(";"):
        try:
            y, v = part.split(":")
            out.append((int(y), float(v)))
        except ValueError:
            continue
    return sorted(out)


GROUPS = [("score_quality", "질"), ("score_cash", "현금"), ("score_safety", "안정"),
          ("score_steward", "경영"), ("score_value", "가치")]  # fmt: skip


def scorecard_chart(row: dict[str, Any]) -> bytes:
    """종목 스코어카드 그림: 그룹 점수 레이더 · ROE 추이 · 내재가치 범위 vs 현재가."""
    fig = plt.figure(figsize=(6.9, 1.9))
    gs = fig.add_gridspec(1, 3, width_ratios=[1, 1.25, 1.55], wspace=0.35)
    # 레이더
    ax = fig.add_subplot(gs[0], projection="polar")
    vals = [row.get(k) for k, _ in GROUPS]
    vals = [float(v) if v is not None and not pd.isna(v) else 0.0 for v in vals]
    ang = np.linspace(0, 2 * np.pi, len(GROUPS), endpoint=False)
    ax.plot(np.r_[ang, ang[:1]], np.r_[vals, vals[:1]], color=ANVIL, lw=1.2)
    ax.fill(np.r_[ang, ang[:1]], np.r_[vals, vals[:1]], color=ANVIL, alpha=0.18)
    ax.set_xticks(ang, [lab for _, lab in GROUPS], fontsize=6.5)
    ax.set_ylim(0, 100)
    ax.set_yticks([50, 100], ["50", "100"], fontsize=5)
    ax.grid(color=GRID, lw=0.5)
    ax.spines["polar"].set_color(GRID)
    ax.set_title("그룹 점수 (백분위)", fontsize=7, pad=16)
    # ROE
    ax = fig.add_subplot(gs[1])
    pts = parse_series(row.get("roe_by_year"))
    ax.set_title("ROE 추이", fontsize=7, loc="left")
    if pts:
        xs, ys = [p[0] for p in pts], [p[1] * 100 for p in pts]
        ax.plot(xs, ys, color=ANVIL, lw=1.4, marker="o", ms=3)
        ax.annotate(
            f"{ys[-1]:.1f}%",
            (xs[-1], ys[-1]),
            textcoords="offset points",
            xytext=(0, 5),
            ha="center",
            fontsize=7,
        )
        ax.set_xticks(xs, [str(x)[-2:] + "'" for x in xs], fontsize=6.5)
        ax.grid(axis="y", color=GRID, lw=0.5)
        ax.tick_params(axis="y", labelsize=6.5)
    else:
        ax.text(
            0.5, 0.5, "데이터 결측", transform=ax.transAxes, ha="center", va="center", color=MUTED
        )
        ax.set_xticks([])
        ax.set_yticks([])
    # 내재가치
    ax = fig.add_subplot(gs[2])
    ax.set_title("주당 내재가치 범위 vs 현재가", fontsize=7, loc="left")
    bear, base, bull = (row.get(f"iv_per_share_{k}") for k in ("bear", "base", "bull"))
    close = row.get("close")
    ok = [v for v in (bear, base, bull) if v is not None and not pd.isna(v)]
    if len(ok) == 3:
        ax.barh(0, bull - bear, left=bear, height=0.35, color=ANVIL, alpha=0.25)
        ax.plot([base, base], [-0.25, 0.25], color=ANVIL, lw=2)
        if close is not None and not pd.isna(close):
            ax.plot([close, close], [-0.35, 0.35], color=HAMMER, lw=2)
            ax.text(close, 0.45, f"현재가 {close:,.0f}", color=HAMMER, fontsize=6.5, ha="center")
        ax.text(bear, -0.55, f"{bear:,.0f}", fontsize=6.5, ha="center", color=MUTED)
        ax.text(base, -0.55, f"{base:,.0f}", fontsize=6.5, ha="center", color=ANVIL)
        ax.text(bull, -0.55, f"{bull:,.0f}", fontsize=6.5, ha="center", color=MUTED)
        lo = min([bear] + ([close] if close is not None and not pd.isna(close) else []))
        hi = max([bull] + ([close] if close is not None and not pd.isna(close) else []))
        pad = (hi - lo) * 0.12 or 1
        ax.set_xlim(lo - pad, hi + pad)
        ax.set_ylim(-0.9, 0.9)
        ax.set_yticks([])
        ax.tick_params(axis="x", labelsize=6)
    else:
        ax.text(
            0.5,
            0.5,
            "내재가치 산출 불가",
            transform=ax.transAxes,
            ha="center",
            va="center",
            color=MUTED,
        )
        ax.set_xticks([])
        ax.set_yticks([])
    fig.subplots_adjust(left=0.04, right=0.98, top=0.82, bottom=0.2)
    return _png(fig)
