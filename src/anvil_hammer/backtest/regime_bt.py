"""국면 판정 사후 검증 (사양서 §10.3) — 월말마다 RiskScore 를 **그 시점 데이터만으로** 다시 계산하고,
판정 뒤 KOSPI 의 1·3·6개월 수익률·최대 낙폭을 국면별로 비교한다.

- 판정: 기준일 m(벤치마크 시리즈의 월 마지막 관측일)마다 macro 를 `date ≤ m` 으로 잘라 P3 `MacroPanel` →
  `regime.assess` 를 그대로 호출한다 (보고서와 같은 코드·같은 설정).
- 결과 변수: 벤치마크(기본 kospi) m 종가 → m 이 속한 달 + h 개월 말일 이하 마지막 관측 종가 수익률,
  같은 구간 경로의 최대 낙폭(시작 종가를 최고점 초기값으로). 구간 끝 시세가 없으면 결측(미완료).
- **이력 부족 표시**: 국면 입력 시리즈 중 관측 이력이 Z 창(기본 10년)보다 짧은 것(예: KRX VKOSPI 약 1년)을
  `short_history` 로 적고, coverage < `min_coverage` 이거나 이력 부족 시리즈가 있는 달은 '이력 충분' 부분집합에서 뺀다.
- 한계: 매크로 값은 관측일 기준이며 발표 시차·사후 수정(빈티지)은 모델링하지 않는다(ADR-0004 #11). 국면 입력은
  모두 일별 시장 자료라 발표 시차 영향은 작다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from anvil_hammer.backtest import stats
from anvil_hammer.backtest.config import BacktestConfig
from anvil_hammer.config import AppConfig
from anvil_hammer.hammer import regime
from anvil_hammer.hammer.indicators import DAYS_PER_YEAR, MacroPanel

#: 국면 구성요소가 읽는 시리즈 (이력 길이 점검용)
REGIME_INPUTS = (
    "kospi",
    "kospi_200dma_gap",
    "vkospi",
    "ktb_3y",
    "ktb_10y",
    "usdkrw",
    "foreign_net_buy_20d",
)
LABELS = (regime.RISK_ON, regime.NEUTRAL, regime.RISK_OFF)
SUBSET_ALL, SUBSET_OK = "전체", "이력 충분"
COMPONENT_NAMES = tuple(sorted(regime.COMPONENTS))

SUMMARY_COLUMNS = [
    "subset",
    "label",
    "horizon_m",
    "n",
    "mean_return",
    "median_return",
    "mean_mdd",
    "median_mdd",
    "worst_mdd",
    "p_mdd_breach",
]


@dataclass
class RegimeBacktestResult:
    status: str
    monthly: pd.DataFrame
    summary: pd.DataFrame
    info: dict[str, Any] = field(default_factory=dict)


def monthly_columns(horizons: list[int]) -> list[str]:
    cols = [
        "date",
        "score",
        "label",
        "coverage",
        "components_used",
        "components_missing",
        "short_history",
        "history_ok",
    ]
    cols += [f"score_{c}" for c in COMPONENT_NAMES]
    for h in horizons:
        cols += [f"ret_{h}m", f"mdd_{h}m"]
    return cols


def _month_ends(s: pd.Series, start: date | None, end: date | None) -> list[pd.Timestamp]:
    idx = s.dropna().index
    last: dict[tuple[int, int], pd.Timestamp] = {}
    for d in idx:
        last[(d.year, d.month)] = d
    out = [d for _, d in sorted(last.items())]
    if start:
        out = [d for d in out if d.date() >= start]
    if end:
        out = [d for d in out if d.date() <= end]
    return out


def forward_path(bench: pd.Series, m: pd.Timestamp, months: int) -> tuple[float, float]:
    """(m → m+h개월 말일 이하 마지막 관측) 수익률과 최대 낙폭. 구간 끝 시세가 없으면 (NaN, NaN)."""
    target = (m + pd.offsets.MonthEnd(0)) + pd.DateOffset(months=months)
    target = target + pd.offsets.MonthEnd(0)
    if bench.index.max() < target - pd.Timedelta(days=10):
        return float("nan"), float("nan")
    path = bench[(bench.index >= m) & (bench.index <= target)]
    if len(path) < 2:
        return float("nan"), float("nan")
    return float(path.iloc[-1] / path.iloc[0] - 1.0), stats.max_drawdown(path)


def short_history_series(panel: MacroPanel, window_years: float) -> list[str]:
    out = []
    for sid in REGIME_INPUTS:
        s = panel.series(sid)
        if s.empty:
            continue
        span = (panel.asof - s.index[0]).days / DAYS_PER_YEAR
        if span < window_years - 1e-9:
            out.append(sid)
    return out


def run_regime_backtest(
    macro: pd.DataFrame | None, config: AppConfig, bt: BacktestConfig
) -> RegimeBacktestResult:
    rc = bt.regime
    cols = monthly_columns(rc.horizons_months)
    empty = RegimeBacktestResult(
        "unavailable", pd.DataFrame(columns=cols), pd.DataFrame(columns=SUMMARY_COLUMNS)
    )
    if macro is None or macro.empty:
        empty.info = {"notes": ["macro 이력 없음 — 국면 사후 검증 생략"]}
        return empty
    mac = macro.copy()
    mac["date"] = pd.to_datetime(mac["date"]).dt.normalize()
    b = mac[mac["series_id"] == rc.benchmark_series].sort_values("date", kind="mergesort")
    if b.empty:
        empty.info = {
            "notes": [f"벤치마크 시리즈 {rc.benchmark_series} 없음 — 국면 사후 검증 생략"]
        }
        return empty
    bench = pd.Series(b["value"].astype("float64").to_numpy(), index=pd.DatetimeIndex(b["date"]))
    bench = bench[~bench.index.duplicated(keep="last")].dropna()
    st, hr = config.settings, config.hammer_rules
    window = st.hammer.zscore_window_years
    rows = []
    for m in _month_ends(bench, bt.start, bt.end):
        known = mac[mac["date"] <= m]  # 그 시점까지 관측된 값만 (미래 정보 누출 방지)
        panel = MacroPanel(known, m.date(), hr, window, hr.zscore.min_history_years)
        res = regime.assess(panel, hr.regime, hr.stages)
        short = short_history_series(panel, window)
        used = [c.name for c in res.components if c.available and c.weight > 0]
        missing = [c.name for c in res.components if not c.available]
        row: dict[str, Any] = {
            "date": m.date(),
            "score": res.score,
            "label": res.label,
            "coverage": res.coverage,
            "components_used": ",".join(used),
            "components_missing": ",".join(missing),
            "short_history": ",".join(short),
            "history_ok": res.label is not None and res.coverage >= rc.min_coverage and not short,
        }
        comp = {c.name: c.score for c in res.components}
        for name in COMPONENT_NAMES:
            row[f"score_{name}"] = comp.get(name)
        for h in rc.horizons_months:
            row[f"ret_{h}m"], row[f"mdd_{h}m"] = forward_path(bench, m, h)
        rows.append(row)
    monthly = pd.DataFrame(rows, columns=cols)
    if monthly.empty:
        empty.info = {"notes": ["기간 안에 월말 관측 없음"]}
        return empty
    summary = summarize(monthly, rc.horizons_months, rc.drawdown_threshold)
    labeled = monthly[monthly["label"].notna()]
    notes = [
        "매크로 값은 관측일 기준 — 발표 시차·사후 수정(빈티지) 미반영",
        "1·3·6개월 구간이 겹쳐 월별 관측은 독립이 아님 (표본 수를 과대평가하지 말 것)",
    ]
    n_short = int((labeled["short_history"] != "").sum())
    if n_short:
        notes.append(
            f"이력 부족 시리즈가 있는 달 {n_short}개 (예: {_most_common_short(labeled)}) — '이력 충분' 부분집합 참고"
        )
    info = {
        "months": len(monthly),
        "labeled": len(labeled),
        "first": monthly["date"].iloc[0].isoformat(),
        "last": monthly["date"].iloc[-1].isoformat(),
        "label_counts": {lab: int((labeled["label"] == lab).sum()) for lab in LABELS},
        "history_ok_months": int(monthly["history_ok"].sum()),
        "benchmark": rc.benchmark_series,
        "notes": notes,
    }
    return RegimeBacktestResult("ok" if len(labeled) else "unavailable", monthly, summary, info)


def _most_common_short(df: pd.DataFrame) -> str:
    counts: dict[str, int] = {}
    for v in df["short_history"]:
        for s in filter(None, str(v).split(",")):
            counts[s] = counts.get(s, 0) + 1
    if not counts:
        return "—"
    return max(sorted(counts), key=lambda k: counts[k])


def summarize(monthly: pd.DataFrame, horizons: list[int], threshold: float) -> pd.DataFrame:
    rows = []
    for subset, df in ((SUBSET_ALL, monthly), (SUBSET_OK, monthly[monthly["history_ok"]])):
        for lab in LABELS:
            g = df[df["label"] == lab]
            for h in horizons:
                r, d = g[f"ret_{h}m"].dropna(), g[f"mdd_{h}m"].dropna()
                rows.append(
                    {
                        "subset": subset,
                        "label": lab,
                        "horizon_m": h,
                        "n": int(len(d)),
                        "mean_return": stats.mean_or_nan(r),
                        "median_return": stats.median_or_nan(r),
                        "mean_mdd": stats.mean_or_nan(d),
                        "median_mdd": stats.median_or_nan(d),
                        "worst_mdd": float(d.min()) if len(d) else float("nan"),
                        "p_mdd_breach": stats.share(d <= -threshold) if len(d) else float("nan"),
                    }
                )
    return pd.DataFrame(rows, columns=SUMMARY_COLUMNS)
