"""모루 점수 — 유니버스 내 백분위와 그룹 가중 합산 `AnvilScore` (사양서 §4.4).

1. 지표마다 **방향**(높을수록 좋은지 / 낮을수록 좋은지)을 `METRIC_SPECS` 에 명시한다.
2. 백분위 모집단 = 같은 트랙의 유니버스 포함 종목 (관문 통과 여부와 무관 — 통과 종목 수에 따라 점수가
   출렁이지 않게). `sector_neutral` 이면 같은 업종 안에서, 업종 종목이 `sector_min_group` 미만이거나
   업종이 결측이면 트랙 전체로 대신한다.
3. 백분위 = 100 × (순위 − 0.5) / n (동순위는 평균 순위, 좋은 쪽이 100 에 가깝다). 결측은 순위에서 빠진다.
4. 코드 점수 = 그 코드 하위 지표 백분위의 평균. 그룹 점수 = 그룹 내 코드 점수의 평균.
5. `AnvilScore = Σ w_k × 그룹 점수_k`.
   - 트랙 구조상 해당 없는 그룹(금융 트랙의 cash·safety)은 빼고 가중치를 재정규화한다.
   - 데이터 결측으로 그룹 점수가 없으면 중립값 50 을 넣고 `score_note` 에 적는다 (결측이 이득이 되지 않게).
6. 점수는 관문 통과 종목에만 매긴다(§4.4). 그 밖 종목의 AnvilScore 는 NaN.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from anvil_hammer.anvil.universe import FINANCIAL, GENERAL
from anvil_hammer.config import AnvilRules
from anvil_hammer.errors import ConfigError

NEUTRAL = 50.0
BOTH = (GENERAL, FINANCIAL)


@dataclass(frozen=True)
class MetricSpec:
    code: str
    column: str
    higher_is_better: bool
    tracks: tuple[str, ...] = BOTH


#: 지표 코드 → 점수에 쓰는 열과 방향. 같은 코드가 트랙별로 다른 열을 쓸 수 있다 (V1·V3).
METRIC_SPECS: tuple[MetricSpec, ...] = (
    MetricSpec("Q1", "roe_mean", True),
    MetricSpec("Q2", "roe_std", False),
    MetricSpec("Q2", "loss_years", False),
    MetricSpec("Q3", "roic", True, (GENERAL,)),
    MetricSpec("Q4", "gpm_std", False, (GENERAL,)),
    MetricSpec("Q5", "capex_to_sales", False, (GENERAL,)),
    MetricSpec("Q5", "capex_to_dep", False, (GENERAL,)),
    MetricSpec("C1", "oe_margin", True, (GENERAL,)),
    MetricSpec("C2", "ocf_to_ni", True, (GENERAL,)),
    MetricSpec("F1", "net_debt_to_ebitda", False, (GENERAL,)),
    MetricSpec("F2", "interest_coverage", True, (GENERAL,)),
    MetricSpec("M1", "one_dollar", True),
    MetricSpec("M2", "share_change", False),
    MetricSpec("M3", "div_streak", True),
    MetricSpec("M3", "cancel_count", True),
    MetricSpec("V1", "oe_yield", True, (GENERAL,)),
    MetricSpec("V1", "earnings_yield", True, (FINANCIAL,)),
    MetricSpec("V2", "ktb_spread", True),
    MetricSpec("V3", "ev_ebit", False, (GENERAL,)),
    MetricSpec("V3", "pbr", False, (FINANCIAL,)),
    MetricSpec("V4", "margin_of_safety", True),
)


def specs_for(code: str, track: str) -> list[MetricSpec]:
    return [s for s in METRIC_SPECS if s.code == code and track in s.tracks]


def check_groups(rules: AnvilRules) -> None:
    known = {s.code for s in METRIC_SPECS}
    unknown = sorted({c for codes in rules.metric_groups.values() for c in codes} - known)
    if unknown:
        raise ConfigError(f"anvil_rules.metric_groups 에 알 수 없는 지표 코드: {unknown}")


def percentile(values: pd.Series, higher_is_better: bool) -> pd.Series:
    """0~100 백분위 (중간 순위). 결측은 NaN 그대로."""
    v = values.astype("float64")
    v = v if higher_is_better else -v
    n = int(v.notna().sum())
    if n == 0:
        return pd.Series(np.nan, index=values.index)
    ranks = v.rank(method="average", ascending=True)
    return 100.0 * (ranks - 0.5) / n


def _peer_groups(frame: pd.DataFrame, sector_neutral: bool, min_group: int) -> pd.Series:
    """백분위를 매길 동료 집단 키 (트랙 또는 트랙|업종)."""
    key = frame["track"].astype(str)
    if not sector_neutral:
        return key
    ind = frame["industry"].where(frame["industry"].notna(), None)
    sector_key = key + "|" + ind.fillna("").astype(str)
    sizes = sector_key.map(sector_key.value_counts())
    use_sector = ind.notna() & (sizes >= min_group)
    return sector_key.where(use_sector, key)


def score(
    frame: pd.DataFrame, passed: pd.Series, rules: AnvilRules, sector_neutral: bool
) -> tuple[pd.DataFrame, dict[str, object]]:
    """frame: 유니버스 포함 종목 × 지표 (ticker, track, industry 와 METRIC_SPECS 의 열).

    반환: (ticker, pct_<열>…, code_<코드>…, score_<그룹>…, anvil_score, peer_group, score_note),
    공통 정보 dict.
    """
    check_groups(rules)
    df = frame.sort_values("ticker", kind="mergesort").reset_index(drop=True)
    peers = _peer_groups(df, sector_neutral, rules.scoring.sector_min_group)
    out = pd.DataFrame({"ticker": df["ticker"], "peer_group": peers})

    cols = sorted({s.column for s in METRIC_SPECS})
    pct = pd.DataFrame(index=df.index, columns=cols, dtype="float64")
    track_key = df["track"].astype(str)
    sector_rows = peers != track_key  # 업종 백분위를 쓰는 종목 (나머지는 트랙 전체 모집단)
    for spec in METRIC_SPECS:
        for track, idx in df.groupby(track_key, sort=True).groups.items():
            if track not in spec.tracks:
                continue
            whole = percentile(df.loc[idx, spec.column], spec.higher_is_better)
            pct.loc[idx, spec.column] = whole
        for _peer, idx in df[sector_rows].groupby(peers[sector_rows], sort=True).groups.items():
            if df.at[idx[0], "track"] not in spec.tracks:
                continue
            pct.loc[idx, spec.column] = percentile(df.loc[idx, spec.column], spec.higher_is_better)
    for c in cols:
        out[f"pct_{c}"] = pct[c]

    weights = rules.weights.model_dump()
    group_scores = {g: pd.Series(np.nan, index=df.index) for g in rules.metric_groups}
    code_cols = {}
    notes: list[list[str]] = [[] for _ in range(len(df))]
    total = pd.Series(np.nan, index=df.index)
    for i, row in df.iterrows():
        track = row["track"]
        acc, wsum = 0.0, 0.0
        for group, codes in rules.metric_groups.items():
            code_vals = []
            applicable = False
            for code in codes:
                specs = specs_for(code, track)
                if not specs:
                    continue
                applicable = True
                vals = [pct.at[i, s.column] for s in specs]
                vals = [v for v in vals if not pd.isna(v)]
                cv = float(np.mean(vals)) if vals else np.nan
                code_cols.setdefault(code, pd.Series(np.nan, index=df.index))
                code_cols[code].at[i] = cv
                if not np.isnan(cv):
                    code_vals.append(cv)
            if not applicable:
                continue  # 트랙 구조상 해당 없음 → 가중치 재정규화
            gs = float(np.mean(code_vals)) if code_vals else NEUTRAL
            if not code_vals:
                notes[i].append(f"{group} 지표 결측 → 중립 {NEUTRAL:.0f}")
            group_scores[group].at[i] = gs
            acc += weights[group] * gs
            wsum += weights[group]
        total.at[i] = acc / wsum if wsum else np.nan
    for code in sorted(code_cols):
        out[f"code_{code}"] = code_cols[code]
    for group in rules.metric_groups:
        out[f"score_{group}"] = group_scores[group]
    ok = df["ticker"].map(passed).fillna(False).astype(bool)
    out["anvil_score"] = total.where(ok)
    out["score_note"] = ["; ".join(n) for n in notes]
    info = {
        "sector_neutral": sector_neutral,
        "sector_neutral_effective": bool((peers != df["track"].astype(str)).any()),
        "peer_groups": int(peers.nunique()),
        "percentile_population": "트랙별 유니버스 포함 종목",
    }
    return out, info
