"""모루 분위 백테스트 (사양서 §10.3) — AnvilScore 분위별 이후 N개월 수익률.

절차 (기준일 t 마다, 분기 리밸런싱)
1. `history.slice_asof(bundle, t)` 로 **t 이하 데이터만** 잘라 P2 순수 함수 `anvil.stage.screen()` 에 넣는다
   (PIT 재무·정정본, t 시점 시세·기준점, t 이하 최신 상장 목록). 정성 검토는 과거 기록이 없으므로 비워 둔다
   (AnvilScore 는 정성 입력과 무관).
2. 점수: 기본 `score_basis = universe` — 유니버스 포함 종목 전체의 **비관문(ungated) AnvilScore**
   (= 그룹 점수 가중 평균, 관문 통과 종목에서는 `anvil_score` 와 같은 값). `gate_pass` 면 관문 통과 종목만.
   분위는 t 시점 정보만으로 정한다(`stats.assign_quantiles`, 1 = 상위).
3. 결과 변수: t 종가 → 청산일(t 가 속한 달 + horizon 개월의 말일 이하 마지막 거래일) 종가 수익률.
   - **상장폐지 포함**: t 에 시세가 있던 종목이 청산일 단면에 없고 이후에도 나타나지 않으면 폐지로 본다.
     마지막 관측 종가까지의 수익률에 폐지 사유별 추가 수익률(`delisting.reasons`, 기본 −30%)을 곱한다.
   - 청산일에 없지만 뒤에 다시 나타나면(거래정지 등) 청산일 이하 마지막 종가를 쓰고 `exit_stale` 표시.
   - 수정주가(`adj_close`)가 없으면 주식 수가 1.5배 이상·2/3 이하로 바뀐 종목은 분할·병합 의심으로 표본에서 뺀다.
   - 거래비용: 순수익률 = (1 + 총수익률) × (1 − 매도 비용) / (1 + 매수 비용) − 1.
     매수 = 수수료 + 슬리피지, 매도 = 수수료 + 슬리피지 + 거래세(설정에 값이 있을 때만). 배당은 미포함(가격 수익률).
4. 분위별 동일가중 평균·중앙값, 상·하위 스프레드(1분위 − Q분위), 적중률, 표본 수, 기간별·연도별 표.

과최적화 방지: 보고서에는 기본 설정(baseline) 결과만 싣고, `sweep.variants` 결과는 `anvil_param_sweep.csv` 에만 둔다.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer.anvil import gates as gates_mod
from anvil_hammer.anvil.metrics import SPLIT_SUSPECT_RATIO
from anvil_hammer.anvil.scoring import score
from anvil_hammer.anvil.stage import screen
from anvil_hammer.backtest import stats
from anvil_hammer.backtest.config import AnvilBacktestConfig, BacktestConfig
from anvil_hammer.backtest.history import HistoryBundle, slice_asof
from anvil_hammer.config import AppConfig
from anvil_hammer.portfolio.costs import load_tax

log = logging.getLogger(__name__)

BASELINE = "baseline"
ENTRY_STALE_DAYS = 10
#: 최근 거래일 창(기본 20거래일 ≈ 4주)이 이보다 길게 퍼져 있으면 그 기준일 시세가 불완전한 것으로 본다
MAX_WINDOW_SPAN_DAYS = 45
GATE_LABELS = {
    gates_mod.STATUS_PASS: "관문 통과",
    gates_mod.STATUS_FAIL: "관문 탈락",
    gates_mod.STATUS_NA: "판정 불가",
}

OBS_COLUMNS = [
    "rebalance_date",
    "exit_date",
    "ticker",
    "name",
    "market",
    "track",
    "industry",
    "gate_status",
    "anvil_score",
    "score",
    "quantile",
    "entry_date",
    "entry_px",
    "exit_px_date",
    "exit_px",
    "gross_ret",
    "net_ret",
    "delisted",
    "delist_reason",
    "delist_adj",
    "exit_stale",
    "split_suspect",
    "valid",
    "universe_mean",
]
FWD_COLUMNS = [
    "ticker",
    "entry_date",
    "entry_px",
    "exit_px_date",
    "exit_px",
    "gross_ret",
    "delisted",
    "delist_reason",
    "delist_adj",
    "exit_stale",
    "split_suspect",
    "valid",
]
PERIOD_COLUMNS = [
    "rebalance_date",
    "exit_date",
    "quantile",
    "n",
    "n_valid",
    "n_delisted",
    "mean_ret",
    "median_ret",
    "win_rate",
    "universe_mean",
]
SUMMARY_COLUMNS = [
    "row",
    "n_cohorts",
    "n_obs",
    "mean_ret",
    "median_ret",
    "mean_excess",
    "win_rate",
    "hit_rate",
    "std",
    "nw_t",
    "delisted_share",
]
COVERAGE_COLUMNS = [
    "rebalance_date",
    "exit_date",
    "status",
    "listings_snapshot",
    "n_priced",
    "n_universe",
    "n_scored",
    "n_gate_pass",
    "n_valid",
    "n_delisted_priced",
    "n_delisted_universe",
    "n_split_excluded",
    "n_exit_stale",
    "note",
]
GATE_COLUMNS = ["gate_status", "n_cohorts", "n_obs", "mean_ret", "median_ret", "delisted_share"]
SWEEP_COLUMNS = [
    "variant",
    "description",
    "is_default",
    "n_cohorts",
    "top_mean",
    "bottom_mean",
    "spread_mean",
    "spread_median",
    "hit_rate",
    "nw_t",
]
YEAR_COLUMNS = ["year", "n_cohorts", "top_mean", "bottom_mean", "universe_mean", "spread_mean"]


@dataclass
class AnvilBacktestResult:
    status: str
    observations: pd.DataFrame
    by_period: pd.DataFrame
    summary: pd.DataFrame
    by_year: pd.DataFrame
    gate: pd.DataFrame
    sweep: pd.DataFrame
    coverage: pd.DataFrame
    info: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- 날짜
def month_last_dates(calendar: pd.DatetimeIndex) -> dict[tuple[int, int], pd.Timestamp]:
    """(연, 월) → 그 달 마지막 거래일."""
    out: dict[tuple[int, int], pd.Timestamp] = {}
    for d in calendar:
        out[(d.year, d.month)] = d  # 오름차순이므로 마지막 값이 남는다
    return out


def rebalance_dates(
    calendar: pd.DatetimeIndex, months: list[int], start: date | None, end: date | None
) -> list[date]:
    last = month_last_dates(calendar)
    out = []
    for (_y, m), d in sorted(last.items()):
        if m not in months:
            continue
        if start and d.date() < start:
            continue
        if end and d.date() > end:
            continue
        out.append(d.date())
    return out


def exit_date_for(
    calendar: pd.DatetimeIndex, t: date, horizon_months: int, tolerance_days: int
) -> date | None:
    """t 가 속한 달 + horizon 개월의 말일 이하 마지막 거래일. 그 거래일이 말일보다 tolerance 넘게 이르면 None."""
    target = (pd.Timestamp(t) + pd.offsets.MonthEnd(0)) + pd.DateOffset(months=horizon_months)
    target = target + pd.offsets.MonthEnd(0)
    pos = calendar.searchsorted(target, side="right") - 1
    if pos < 0:
        return None
    d = calendar[pos]
    if d <= pd.Timestamp(t) or (target - d).days > tolerance_days:
        return None
    return d.date()


def newey_west_lags(cfg: AnvilBacktestConfig) -> int:
    if cfg.newey_west_lags is not None:
        return cfg.newey_west_lags
    step = 12.0 / len(cfg.rebalance_months)
    return max(int(math.ceil(cfg.horizon_months / step)) - 1, 0)


# --------------------------------------------------------------------------- 비용
@dataclass(frozen=True)
class CostModel:
    buy: float
    sell: dict[str, float]  # 시장(소문자) → 매도 비용
    tax_included: bool
    commission: float
    slippage: float

    def net(self, gross: float, market: str | None) -> float:
        if gross is None or math.isnan(gross):
            return float("nan")
        cs = self.sell.get(str(market or "").lower(), self.sell.get("_default", 0.0))
        return (1.0 + gross) * (1.0 - cs) / (1.0 + self.buy) - 1.0


def cost_model(config: AppConfig, cfg: AnvilBacktestConfig) -> CostModel:
    c = cfg.costs
    comm = c.commission if c.commission is not None else config.settings.costs.commission
    tax_yaml = load_tax(config).get("securities_transaction_tax") or {}
    sell: dict[str, float] = {}
    included = True
    for mkt in ("kospi", "kosdaq"):
        rate = c.sell_tax.get(mkt)
        if rate is None:
            rate = tax_yaml.get(mkt)
        if rate is None:
            included = False
            rate = 0.0
        sell[mkt] = comm + c.slippage + float(rate)
    sell["_default"] = comm + c.slippage
    return CostModel(comm + c.slippage, sell, included, comm, c.slippage)


# --------------------------------------------------------------------------- 결과 변수
def _delist_return(reason: str, cfg: AnvilBacktestConfig) -> float:
    for key, ret in cfg.delisting.reasons.items():
        if key and key in reason:
            return float(ret)
    return float(cfg.delisting.default_return)


def forward_returns(
    b: HistoryBundle,
    tickers: list[str],
    t: date,
    exit_date: date,
    cfg: AnvilBacktestConfig,
) -> pd.DataFrame:
    """종목별 t → 청산일 총수익률 (폐지·정지·분할 의심 처리 포함). t 이후 시세를 읽는 유일한 곳."""
    assert b.prices is not None
    px = b.prices
    tt, te = pd.Timestamp(t), pd.Timestamp(exit_date)
    use_adj = "adj_close" in px.columns
    col = "adj_close" if use_adj else "close"
    sub = px[px["ticker"].isin(tickers)]
    before = sub[sub["date"] <= tt].sort_values(["ticker", "date"], kind="mergesort")
    entry = before.groupby("ticker", sort=True).tail(1).set_index("ticker")
    path = sub[(sub["date"] > tt) & (sub["date"] <= te)].sort_values(
        ["ticker", "date"], kind="mergesort"
    )
    last = path.groupby("ticker", sort=True).tail(1).set_index("ticker")
    later = set(sub.loc[sub["date"] > te, "ticker"])
    #: 청산일 뒤 자료가 아예 없으면(데이터 끝) 단면에 없다는 것만으로 폐지를 판단할 수 없다 → 폐지 표가 확인할 때만
    no_future = px["date"].max() <= te
    dl = b.delistings
    confirmed: set[str] = set()
    if dl is not None:
        confirmed = set(dl.loc[(dl["date"] > tt) & (dl["date"] <= te), "ticker"])
    rows = []
    for tk in sorted(tickers):
        e = entry.loc[tk] if tk in entry.index else None
        rec: dict[str, Any] = {"ticker": tk}
        if e is None or (tt - e["date"]).days > ENTRY_STALE_DAYS or pd.isna(e[col]) or e[col] <= 0:
            rec.update(entry_date=None, valid=False)
            rows.append(rec)
            continue
        x = last.loc[tk] if tk in last.index else None
        at_exit = x is not None and x["date"] == te
        gone = not at_exit and tk not in later
        delisted = gone and (not no_future or tk in confirmed)
        stale = not at_exit and not delisted
        ref = x if x is not None else e
        gross = float(ref[col]) / float(e[col]) - 1.0 if not pd.isna(ref[col]) else float("nan")
        reason, adj = "", 0.0
        if delisted:
            if dl is not None:
                hit = dl[(dl["ticker"] == tk) & (dl["date"] > tt)]
                reason = str(hit["reason"].iloc[0]) if len(hit) else ""
            adj = _delist_return(reason, cfg)
            gross = (1.0 + gross) * (1.0 + adj) - 1.0
        split = False
        if not use_adj:
            s0, s1 = e.get("shares"), ref.get("shares")
            if s0 and s1 and not pd.isna(s0) and not pd.isna(s1) and s0 > 0:
                ratio = float(s1) / float(s0)
                split = ratio >= SPLIT_SUSPECT_RATIO or ratio <= 1.0 / SPLIT_SUSPECT_RATIO
        rec.update(
            entry_date=e["date"].date(),
            entry_px=float(e[col]),
            exit_px_date=ref["date"].date(),
            exit_px=float(ref[col]) if not pd.isna(ref[col]) else float("nan"),
            gross_ret=gross,
            delisted=delisted,
            delist_reason=reason if delisted else "",
            delist_adj=adj if delisted else 0.0,
            exit_stale=stale,
            split_suspect=split,
            valid=not split and not math.isnan(gross),
        )
        rows.append(rec)
    out = pd.DataFrame(rows, columns=FWD_COLUMNS)
    for c in ("delisted", "exit_stale", "split_suspect", "valid"):
        if c not in out:
            out[c] = False
        out[c] = out[c].fillna(False).astype(bool)
    return out


# --------------------------------------------------------------------------- 점수
def ungated_score(scored: pd.DataFrame, weights: dict[str, float]) -> pd.Series:
    """그룹 점수 가중 평균 (해당 없는 그룹 = NaN 은 빼고 재정규화 — `scoring.score` 와 같은 식)."""
    num = pd.Series(0.0, index=scored.index)
    den = pd.Series(0.0, index=scored.index)
    for g, w in weights.items():
        s = scored.get(f"score_{g}")
        if s is None:
            continue
        ok = s.notna()
        num = num + np.where(ok, w * s.fillna(0.0), 0.0)
        den = den + np.where(ok, w, 0.0)
    return (num / den.where(den > 0)).astype("float64")


def variant_scores(
    full: pd.DataFrame, config: AppConfig, bt: BacktestConfig
) -> dict[str, pd.Series]:
    """기본값 + 탐색 변형별 점수 (ticker 인덱스). 지표·관문은 그대로, 점수 집계만 바꾼다."""
    a = bt.anvil
    rules = config.anvil_rules
    sector = config.settings.anvil.sector_neutral
    passed = full.set_index("ticker")["gate_status"] == gates_mod.STATUS_PASS
    configs: dict[str, tuple[Any, bool]] = {BASELINE: (rules, sector)}
    if a.sweep.enabled:
        for name, v in sorted(a.sweep.variants.items()):
            r = rules.model_copy(update={"weights": v.weights}) if v.weights else rules
            configs[name] = (r, sector if v.sector_neutral is None else v.sector_neutral)
    out: dict[str, pd.Series] = {}
    for name, (r, sn) in configs.items():
        if name == BASELINE:
            sc = full  # screen() 이 이미 계산한 값
        else:
            sc, _ = score(full, passed, r, sn)
            sc = sc.set_index("ticker").reindex(full["ticker"]).reset_index()
        s = ungated_score(sc, r.weights.model_dump())
        s.index = full["ticker"].to_numpy()
        if a.score_basis == "gate_pass":
            s = s.where(passed.reindex(s.index).fillna(False).to_numpy())
        out[name] = s
    return out


# --------------------------------------------------------------------------- 기준일 하나
def run_cohort(
    b: HistoryBundle, t: date, exit_date: date, config: AppConfig, bt: BacktestConfig
) -> tuple[pd.DataFrame, dict[str, Any]]:
    a = bt.anvil
    s = config.settings
    n_years = s.anvil.n_years
    data, meta = slice_asof(b, t, s.fetch.price_lookback_days, n_years, a.anchor_tolerance_days)
    cov: dict[str, Any] = {
        "rebalance_date": t.isoformat(),
        "exit_date": exit_date.isoformat(),
        "listings_snapshot": meta["listings_snapshot"],
    }
    if data["fundamentals"] is None or data["fundamentals"].empty or data["prices"].empty:
        cov.update(status="skipped", note="t 이하 재무 또는 시세 없음")
        return pd.DataFrame(columns=OBS_COLUMNS), cov
    res = screen(data, t, config, reviews={})
    full = res.full
    snap_t = data["prices"][~data["prices"]["is_anchor"].astype(bool)]
    span = (pd.Timestamp(t) - snap_t["date"].min()).days if len(snap_t) else 0
    if span > MAX_WINDOW_SPAN_DAYS:
        cov.update(status="skipped", note=f"시세 창 불완전 — 최근 거래일 창이 {span}일에 걸침")
        return pd.DataFrame(columns=OBS_COLUMNS), cov
    priced = sorted(
        set(snap_t["ticker"].astype(str))
    )  # t 창 안에 시세가 있던 모든 종목 (폐지 예정 포함)
    fwd = forward_returns(b, priced, t, exit_date, a)
    fwd_i = fwd.set_index("ticker")
    scores = variant_scores(full, config, bt)

    obs = full[
        ["ticker", "name", "market", "track", "industry", "gate_status", "anvil_score"]
    ].copy()
    obs["score"] = scores[BASELINE].reindex(obs["ticker"]).to_numpy()
    for name, sc in scores.items():
        obs[f"q_{name}"] = stats.assign_quantiles(
            pd.Series(sc.reindex(obs["ticker"]).to_numpy(), index=obs.index),
            obs["ticker"],
            a.n_quantiles,
        )
    obs = obs.join(fwd_i, on="ticker")
    for c in ("delisted", "exit_stale", "split_suspect", "valid"):
        obs[c] = obs[c].fillna(False).astype(bool)
    costs = cost_model(config, a)
    obs["net_ret"] = [
        costs.net(g, m) if v else float("nan")
        for g, m, v in zip(obs["gross_ret"], obs["market"], obs["valid"], strict=True)
    ]
    obs["quantile"] = obs[f"q_{BASELINE}"]
    obs.insert(0, "exit_date", exit_date)
    obs.insert(0, "rebalance_date", t)

    n_scored = int(obs["score"].notna().sum())
    need = a.n_quantiles * a.min_per_quantile
    delisted_priced = set(fwd.loc[fwd["delisted"], "ticker"])
    cov.update(
        n_priced=len(priced),
        n_universe=len(full),
        n_scored=n_scored,
        n_gate_pass=int((full["gate_status"] == gates_mod.STATUS_PASS).sum()),
        n_valid=int((obs["valid"] & obs["score"].notna()).sum()),
        n_delisted_priced=len(delisted_priced),
        n_delisted_universe=int(obs["delisted"].sum()),
        n_split_excluded=int(obs["split_suspect"].sum()),
        n_exit_stale=int(obs["exit_stale"].sum()),
        note="; ".join(res.summary.get("notes", [])),
    )
    if n_scored < need:
        cov["status"] = "skipped"
        cov["note"] = f"점수 종목 {n_scored}개 < {a.n_quantiles}분위 × {a.min_per_quantile}" + (
            f"; {cov['note']}" if cov["note"] else ""
        )
        for name in scores:
            obs[f"q_{name}"] = pd.array([pd.NA] * len(obs), dtype="Int64")
        obs["quantile"] = obs[f"q_{BASELINE}"]
    else:
        cov["status"] = "ok"
    return obs, cov


# --------------------------------------------------------------------------- 집계
def _period_table(obs: pd.DataFrame, qcol: str, n_q: int) -> pd.DataFrame:
    rows = []
    for (t, x), g in obs.groupby(["rebalance_date", "exit_date"], sort=True):
        live = g[g[qcol].notna()]
        if live.empty:
            continue
        valid = live[live["valid"]]
        uni = stats.mean_or_nan(g.loc[g["valid"], "net_ret"])
        for q in range(1, n_q + 1):
            gq = live[live[qcol] == q]
            vq = valid[valid[qcol] == q]
            rows.append(
                {
                    "rebalance_date": t,
                    "exit_date": x,
                    "quantile": q,
                    "n": len(gq),
                    "n_valid": len(vq),
                    "n_delisted": int(gq["delisted"].sum()),
                    "mean_ret": stats.mean_or_nan(vq["net_ret"]),
                    "median_ret": stats.median_or_nan(vq["net_ret"]),
                    "win_rate": stats.share(vq["net_ret"] > uni) if len(vq) else float("nan"),
                    "universe_mean": uni,
                }
            )
    return pd.DataFrame(rows, columns=PERIOD_COLUMNS)


def _spreads(period: pd.DataFrame, n_q: int) -> pd.Series:
    if period.empty:
        return pd.Series(dtype="float64")
    p = period.pivot_table(index="rebalance_date", columns="quantile", values="mean_ret")
    if 1 not in p or n_q not in p:
        return pd.Series(dtype="float64")
    return (p[1] - p[n_q]).sort_index()


def _summary(obs: pd.DataFrame, period: pd.DataFrame, qcol: str, n_q: int, lags: int):
    rows = []
    live = obs[obs[qcol].notna() & obs["valid"]]
    for q in range(1, n_q + 1):
        pq = period[period["quantile"] == q]
        oq = live[live[qcol] == q]
        excess = pq["mean_ret"] - pq["universe_mean"]
        allq = obs[obs[qcol] == q]
        rows.append(
            {
                "row": f"Q{q}",
                "n_cohorts": int(pq["mean_ret"].notna().sum()),
                "n_obs": len(oq),
                "mean_ret": stats.mean_or_nan(pq["mean_ret"]),
                "median_ret": stats.median_or_nan(oq["net_ret"]),
                "mean_excess": stats.mean_or_nan(excess),
                "win_rate": stats.share(oq["net_ret"] > oq["universe_mean"])
                if len(oq)
                else float("nan"),
                "hit_rate": stats.share(excess > 0, excess.notna()),
                "std": float(pq["mean_ret"].std(ddof=1)) if len(pq) > 1 else float("nan"),
                "nw_t": float("nan"),
                "delisted_share": stats.share(allq["delisted"]) if len(allq) else float("nan"),
            }
        )
    uni = period.drop_duplicates("rebalance_date")["universe_mean"] if len(period) else []
    rows.append(
        {
            "row": "유니버스 평균",
            "n_cohorts": int(pd.Series(uni, dtype="float64").notna().sum()),
            "n_obs": len(obs[obs[qcol].notna() & obs["valid"]]),
            "mean_ret": stats.mean_or_nan(uni),
            "median_ret": stats.median_or_nan(live["net_ret"]),
            "mean_excess": 0.0 if len(uni) else float("nan"),
        }
    )
    sp = _spreads(period, n_q)
    rows.append(
        {
            "row": f"스프레드 Q1−Q{n_q}",
            "n_cohorts": int(sp.notna().sum()),
            "mean_ret": stats.mean_or_nan(sp),
            "median_ret": stats.median_or_nan(sp),
            "hit_rate": stats.share(sp > 0, sp.notna()),
            "std": float(sp.std(ddof=1)) if sp.notna().sum() > 1 else float("nan"),
            "nw_t": stats.newey_west_t(sp.tolist(), lags),
        }
    )
    return pd.DataFrame(rows, columns=SUMMARY_COLUMNS)


def _with_universe(obs: pd.DataFrame) -> pd.DataFrame:
    """관측마다 같은 기준일 유니버스 동일가중 평균 순수익률을 붙인다 (적중률 기준선)."""
    if obs.empty:
        return obs.assign(universe_mean=pd.Series(dtype="float64"))
    uni = obs[obs["valid"]].groupby("rebalance_date", sort=True)["net_ret"].mean()
    return obs.assign(universe_mean=obs["rebalance_date"].map(uni))


def _by_year(period: pd.DataFrame, n_q: int) -> pd.DataFrame:
    if period.empty:
        return pd.DataFrame(columns=YEAR_COLUMNS)
    p = period.copy()
    p["year"] = pd.to_datetime(p["rebalance_date"]).dt.year
    rows = []
    for y, g in p.groupby("year", sort=True):
        top = g[g["quantile"] == 1]["mean_ret"]
        bot = g[g["quantile"] == n_q]["mean_ret"]
        sp = _spreads(g, n_q)
        rows.append(
            {
                "year": int(y),
                "n_cohorts": int(g["rebalance_date"].nunique()),
                "top_mean": stats.mean_or_nan(top),
                "bottom_mean": stats.mean_or_nan(bot),
                "universe_mean": stats.mean_or_nan(
                    g.drop_duplicates("rebalance_date")["universe_mean"]
                ),
                "spread_mean": stats.mean_or_nan(sp),
            }
        )
    return pd.DataFrame(rows, columns=YEAR_COLUMNS)


def _gate_table(obs: pd.DataFrame) -> pd.DataFrame:
    """관문 결과별 이후 수익률 (관문 자체의 사후 점검 — 분위와 별개)."""
    rows = []
    live = obs
    for status in (gates_mod.STATUS_PASS, gates_mod.STATUS_FAIL, gates_mod.STATUS_NA):
        g = live[live["gate_status"] == status]
        v = g[g["valid"]]
        per = v.groupby("rebalance_date", sort=True)["net_ret"].mean()
        rows.append(
            {
                "gate_status": GATE_LABELS.get(status, status),
                "n_cohorts": int(per.notna().sum()),
                "n_obs": len(v),
                "mean_ret": stats.mean_or_nan(per),
                "median_ret": stats.median_or_nan(v["net_ret"]),
                "delisted_share": stats.share(g["delisted"]) if len(g) else float("nan"),
            }
        )
    return pd.DataFrame(rows, columns=GATE_COLUMNS)


def _sweep_table(obs: pd.DataFrame, bt: BacktestConfig, lags: int) -> pd.DataFrame:
    a = bt.anvil
    names = [BASELINE] + (sorted(a.sweep.variants) if a.sweep.enabled else [])
    rows = []
    for name in names:
        qcol = f"q_{name}"
        if qcol not in obs:
            continue
        period = _period_table(obs, qcol, a.n_quantiles)
        sp = _spreads(period, a.n_quantiles)
        desc = "기본 설정 (보고서 게재)" if name == BASELINE else a.sweep.variants[name].description
        rows.append(
            {
                "variant": name,
                "description": desc,
                "is_default": name == BASELINE,
                "n_cohorts": int(sp.notna().sum()),
                "top_mean": stats.mean_or_nan(period.loc[period["quantile"] == 1, "mean_ret"]),
                "bottom_mean": stats.mean_or_nan(
                    period.loc[period["quantile"] == a.n_quantiles, "mean_ret"]
                ),
                "spread_mean": stats.mean_or_nan(sp),
                "spread_median": stats.median_or_nan(sp),
                "hit_rate": stats.share(sp > 0, sp.notna()),
                "nw_t": stats.newey_west_t(sp.tolist(), lags),
            }
        )
    return pd.DataFrame(rows, columns=SWEEP_COLUMNS)


# --------------------------------------------------------------------------- 진입점
def run_anvil_backtest(
    b: HistoryBundle, config: AppConfig, bt: BacktestConfig
) -> AnvilBacktestResult:
    a = bt.anvil
    empty = AnvilBacktestResult(
        "unavailable",
        pd.DataFrame(columns=OBS_COLUMNS),
        pd.DataFrame(columns=PERIOD_COLUMNS),
        pd.DataFrame(columns=SUMMARY_COLUMNS),
        pd.DataFrame(columns=YEAR_COLUMNS),
        pd.DataFrame(columns=GATE_COLUMNS),
        pd.DataFrame(columns=SWEEP_COLUMNS),
        pd.DataFrame(columns=COVERAGE_COLUMNS),
    )
    notes: list[str] = []
    if b.prices is None or b.prices.empty or b.fundamentals is None or b.fundamentals.empty:
        empty.info = {"notes": ["시세 또는 재무 이력 없음 — 모루 백테스트 생략"]}
        return empty
    cal = b.price_dates
    dates = rebalance_dates(b.rebalance_calendar, a.rebalance_months, bt.start, bt.end)
    obs_parts: list[pd.DataFrame] = []
    cov_rows: list[dict[str, Any]] = []
    incomplete: list[str] = []
    for t in dates:
        x = exit_date_for(cal, t, a.horizon_months, a.exit_tolerance_days)
        if x is None:
            incomplete.append(t.isoformat())
            continue
        o, c = run_cohort(b, t, x, config, bt)
        cov_rows.append(c)
        if len(o):
            obs_parts.append(o)
    if incomplete:
        notes.append(
            f"이후 {a.horizon_months}개월 시세가 없는 기준일 {len(incomplete)}개 제외 "
            f"({incomplete[0]}~{incomplete[-1]})"
        )
    coverage = pd.DataFrame(cov_rows, columns=COVERAGE_COLUMNS)
    if not obs_parts:
        empty.coverage = coverage
        empty.info = {"notes": [*notes, "유효 기준일 없음"], "rebalance_candidates": len(dates)}
        return empty
    obs = pd.concat(obs_parts, ignore_index=True)
    obs = _with_universe(obs)
    ok_dates = set(coverage.loc[coverage["status"] == "ok", "rebalance_date"])
    obs_ok = obs[obs["rebalance_date"].map(lambda d: d.isoformat()).isin(ok_dates)]
    n_q = a.n_quantiles
    lags = newey_west_lags(a)
    period = _period_table(obs, "quantile", n_q)
    summary = _summary(obs, period, "quantile", n_q, lags)
    costs = cost_model(config, a)
    if not costs.tax_included:
        notes.append(
            "증권거래세율 미입력(config/tax.yaml·backtest.yaml) — 거래세 제외, 수수료·슬리피지만 반영"
        )
    if "adj_close" not in b.prices.columns:
        notes.append(
            "수정주가 없음 — 종가 수익률(배당 제외), 주식 수 급변 종목은 분할 의심으로 제외"
        )
    if b.delistings is None:
        notes.append(
            f"상장폐지 사유 자료 없음 — 폐지 종목은 마지막 종가 이후 {a.delisting.default_return:+.0%} 가정"
        )
    if b.listings is None:
        notes.append("상장 목록 이력 없음 — 관리종목·스팩·상장 연수 필터 미적용(시세 표로 대신)")
    ok = coverage[coverage["status"] == "ok"]
    if (
        len(ok)
        and int(ok["n_delisted_priced"].sum()) > 0
        and int(ok["n_delisted_universe"].sum()) == 0
    ):
        notes.append(
            "시세에 있던 폐지 종목이 유니버스에 하나도 없음 — 폐지 회사 재무가 빠졌을 수 있음(생존 편향 위험)"
        )
    info = {
        "rebalance_candidates": len(dates),
        "cohorts_ok": int(len(ok)),
        "cohorts_skipped": int((coverage["status"] == "skipped").sum()),
        "first": ok["rebalance_date"].iloc[0] if len(ok) else None,
        "last": ok["rebalance_date"].iloc[-1] if len(ok) else None,
        "newey_west_lags": lags,
        "costs": {
            "buy": costs.buy,
            "sell": {k: v for k, v in sorted(costs.sell.items()) if k != "_default"},
            "commission": costs.commission,
            "slippage": costs.slippage,
            "tax_included": costs.tax_included,
        },
        "return_basis": "adj_close" if "adj_close" in b.prices.columns else "close",
        "notes": notes,
    }
    keep = [*OBS_COLUMNS, *sorted(c for c in obs.columns if c.startswith("q_"))]
    return AnvilBacktestResult(
        status="ok" if len(ok) else "unavailable",
        observations=obs.reindex(columns=keep),
        by_period=period,
        summary=summary,
        by_year=_by_year(period, n_q),
        gate=_gate_table(obs_ok),
        sweep=_sweep_table(obs, bt, lags),
        coverage=coverage,
        info=info,
    )
