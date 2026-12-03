"""파이프라인 `anvil` 단계 (P2) — 유니버스 → 지표 → 관문 → 점수 → 내재가치 → 정성 상태.

`screen()` 은 입출력 없는 순수 함수(테스트 대상), `anvil_stage(ctx)` 는 P1 캐시를 읽고 표를 쓴 뒤
요약을 `ctx.artifacts["anvil"]` 에 담는다.

산출물 (`output/YYYY-MM/tables/`, P4 가 읽는 형식)
- `anvil_candidates.csv`  : 관문 통과 종목 (§4.7). AnvilScore 내림차순 → ticker 오름차순, `rank` 1..n
- `anvil_gate_failures.csv`: (종목, 관문) 단위 탈락·판정 불가 사유 (부록 표)
- `anvil_universe.csv`    : 상장 종목 전체의 유니버스 포함 여부·제외 사유·트랙·관문 결과 (깔때기)
- `anvil_metrics.csv`     : 유니버스 포함 종목 전체의 지표·백분위·점수·내재가치 (부록·디버깅)
- `anvil_holdings_review.csv` : `paths.holdings` 가 있을 때 보유 종목 점검 (§4.7)

데이터 결측: 가격·재무가 통째로 없으면 단계는 실패하지 않고 `status = "unavailable"` 과 헤더만 있는 표를
남긴다 (보고서는 "—"). 그 밖의 결측은 지표 단위 NaN + 사유 기록으로 처리한다.
결정성: 난수 없음, 모든 정렬은 안정 정렬, 요약 JSON 은 파이프라인이 키 정렬로 저장한다.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from anvil_hammer.anvil import evidence as evidence_mod
from anvil_hammer.anvil import gates as gates_mod
from anvil_hammer.anvil import llm_judge as llm_mod
from anvil_hammer.anvil import qualitative as qual_mod
from anvil_hammer.anvil.metrics import (
    METRIC_COLUMNS,
    MetricInputs,
    compute_metrics,
    latest_macro,
)
from anvil_hammer.anvil.scoring import score
from anvil_hammer.anvil.universe import (
    FINANCIAL,
    GENERAL,
    anchor_snapshot,
    annual_frame,
    build_universe,
    financial_window,
    price_snapshot,
)
from anvil_hammer.anvil.valuation import BADGE, valuate
from anvil_hammer.config import AppConfig, QualitativeReview, load_qualitative
from anvil_hammer.data.pit import point_in_time
from anvil_hammer.errors import DataUnavailable
from anvil_hammer.holdings import read_holdings_table

if TYPE_CHECKING:
    from anvil_hammer.pipeline import RunContext

log = logging.getLogger(__name__)

KTB_SERIES = "ktb_10y"
KTB_STALE_DAYS = 31
DATASETS = ("listings", "prices", "fundamentals", "corp_actions", "disclosures", "macro")
REQUIRED = ("prices", "fundamentals")
GROUPS = ("quality", "cash", "safety", "steward", "value")

CANDIDATE_COLUMNS = [
    "rank",
    "ticker",
    "name",
    "market",
    "industry",
    "track",
    "anvil_score",
    *[f"score_{g}" for g in GROUPS],
    "close",
    "mktcap",
    "shares",
    "iv_bear",
    "iv_base",
    "iv_bull",
    "iv_per_share_bear",
    "iv_per_share_base",
    "iv_per_share_bull",
    "margin_of_safety",
    "mos_bear",
    "mos_bull",
    "price_badge",
    "badges",
    "qualitative_status",
    "qualitative_complete",
    "qualitative_source",
    "reviewed_at",
    "qualitative_flags",
    "qualitative_summary",
    "sell_trigger_count",
    "sell_triggers",
    "llm_sell_triggers",
    "in_top_n",
    "fy_start",
    "latest_fy",
    *METRIC_COLUMNS,
    "data_flags",
    "oe_lower_bound",
    "ebitda_lower_bound",
    "anchor_years",
    "oe_cagr_basis",
    "g_base",
    "g_basis",
    "roe_by_year",
    "ev_value_up",
    "ev_value_up_date",
    "ev_buyback_count",
    "ev_cancel_count",
    "ev_last_cancel",
    "ev_issue_count",
    "ev_split_count",
    "ev_dividend_count",
    "peer_group",
    "score_note",
    "valuation_note",
]
FAILURE_COLUMNS = [
    "ticker",
    "name",
    "track",
    "gate",
    "code",
    "label",
    "value",
    "threshold",
    "result",
    "reason",
]
UNIVERSE_COLUMNS = [
    "ticker",
    "name",
    "market",
    "industry",
    "track",
    "track_basis",
    "list_date",
    "value_20d",
    "mktcap",
    "latest_fy",
    "included",
    "exclusion_reason",
    "universe_note",
    "gate_status",
    "gates_failed",
    "gates_na",
]
HOLDINGS_COLUMNS = [
    "ticker",
    "name",
    "in_universe",
    "exclusion_reason",
    "gate_status",
    "gates_failed",
    "gates_na",
    "gate_reasons",
    "rank",
    "anvil_score",
    "margin_of_safety",
    "qualitative_status",
    "sell_triggers",
    "flags",
]
RESULT_KO = {gates_mod.FAIL: gates_mod.STATUS_FAIL, gates_mod.NA: gates_mod.STATUS_NA}


@dataclass
class ScreenResult:
    universe: pd.DataFrame
    full: pd.DataFrame  # 유니버스 포함 종목 × (지표·점수·내재가치·정성)
    candidates: pd.DataFrame
    failures: pd.DataFrame
    gate_detail: pd.DataFrame
    summary: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- 순수 계산
def screen(
    data: dict[str, pd.DataFrame | None],
    asof: date,
    config: AppConfig,
    reviews: dict[str, QualitativeReview],
) -> ScreenResult:
    """P1 데이터셋 → 모루 결과. `data` 에 prices·fundamentals 가 반드시 있어야 한다."""
    s, rules = config.settings, config.anvil_rules
    n = s.anvil.n_years
    v = s.anvil.valuation
    notes: list[str] = []

    pit = point_in_time(data["fundamentals"], asof)  # asof 이후 공시 배제 + 최신 정정본
    annual = annual_frame(pit)
    fin = financial_window(annual, asof, n)
    snap = price_snapshot(data["prices"], asof, s.fetch.price_lookback_days)
    anchor = anchor_snapshot(data["prices"], asof, n)
    if anchor.empty:
        notes.append("과거 시총·주식수 기준점 없음 — M1·M2 판정 불가")
    elif int(anchor["anchor_years"].iloc[0]) < n:
        notes.append(
            f"{n}년 전 기준점 없음 → {int(anchor['anchor_years'].iloc[0])}년 기준점으로 M1·M2 계산"
        )
    universe = build_universe(data.get("listings"), snap, fin, asof, s.universe, n)
    if data.get("listings") is None:
        notes.append("상장 정보(listings) 결측 — 시세 표로 대신 (관리종목·스팩·상장일 필터 미적용)")
    if not universe["included"].any():
        notes.append("유니버스 포함 종목 없음")

    ktb, ktb_date = latest_macro(data.get("macro"), KTB_SERIES, asof)
    if math.isnan(ktb):
        notes.append("국고채 10년 결측 — V2 판정 불가, 할인율은 r_floor")
    elif (asof - ktb_date).days > KTB_STALE_DAYS:
        notes.append(f"국고채 10년 최신 관측일 {ktb_date} — {KTB_STALE_DAYS}일 넘게 지난 값 사용")
    p = MetricInputs(
        asof=asof,
        n_years=n,
        maintenance_capex=v.maintenance_capex,
        maintenance_k=v.maintenance_capex_k,
        tax_rate=rules.metrics.nopat_tax_rate,
        min_years=rules.metrics.min_years,
        ktb_10y_pct=ktb,
        dilution_band=rules.gates.share_dilution_max,
    )
    inc = universe[universe["included"]]
    metrics, why = compute_metrics(inc, annual, anchor, data.get("corp_actions"), p)

    base = inc[
        ["ticker", "name", "market", "industry", "track", "close", "mktcap", "shares"]
    ].reset_index(drop=True)
    val, assumptions = valuate(
        metrics,
        base.set_index("ticker")["mktcap"],
        base.set_index("ticker")["shares"],
        ktb,
        v,
        rules.valuation_scenarios,
    )
    full = base.merge(metrics, on="ticker", how="left").merge(val, on="ticker", how="left")

    tracks = full.set_index("ticker")["track"]
    gate_summary, gate_detail = gates_mod.evaluate(full, tracks, why, rules)
    full = full.merge(gate_summary, on="ticker", how="left")
    passed = full.set_index("ticker")["gate_status"] == gates_mod.STATUS_PASS

    scores, score_info = score(full, passed, rules, s.anvil.sector_neutral)
    full = full.merge(scores, on="ticker", how="left")
    if s.anvil.sector_neutral and not score_info["sector_neutral_effective"]:
        notes.append("업종 정보 결측 또는 업종별 종목 수 부족 — 업종 중립 대신 트랙 전체 백분위")

    tickers = full["ticker"].tolist()
    full = full.merge(qual_mod.review_table(tickers, reviews), on="ticker", how="left")
    evidence, ev_window = qual_mod.auto_evidence(
        tickers, data.get("corp_actions"), data.get("disclosures"), asof, n
    )
    full = full.merge(evidence, on="ticker", how="left")
    full["badges"] = np.where(full["price_badge"].fillna(False).astype(bool), BADGE, "")
    full = full.sort_values("ticker", kind="mergesort").reset_index(drop=True)

    cand = full[full["gate_status"] == gates_mod.STATUS_PASS].copy()
    cand = cand.sort_values(
        ["anvil_score", "ticker"], ascending=[False, True], kind="mergesort"
    ).reset_index(drop=True)
    cand.insert(0, "rank", np.arange(1, len(cand) + 1))
    cand["in_top_n"] = cand["rank"] <= s.anvil.top_n
    full = full.merge(cand[["ticker", "rank"]], on="ticker", how="left")

    names = universe.set_index("ticker")["name"]
    fails = gate_detail[gate_detail["result"] != gates_mod.PASS].copy()
    fails["name"] = fails["ticker"].map(names)
    fails["result"] = fails["result"].map(RESULT_KO)

    uni = universe.merge(gate_summary, on="ticker", how="left")
    summary = _summary(universe, full, cand, gate_detail, s.anvil.top_n)
    summary.update(
        {
            "assumptions": {
                **assumptions,
                "n_years": n,
                "nopat_tax_rate": rules.metrics.nopat_tax_rate,
                "min_years": rules.metrics.min_years,
                "ktb_10y_date": ktb_date.isoformat() if ktb_date else None,
                "price_date": _iso(snap["price_date"].max()) if len(snap) else None,
                "anchor_years": int(anchor["anchor_years"].iloc[0]) if len(anchor) else None,
                "financial_capital_adequacy": "미적용 — 자본적정성 데이터 없음",
                "oe_lower_bound_count": int(full["oe_lower_bound"].fillna(False).sum())
                if "oe_lower_bound" in full
                else 0,
            },
            "scoring": score_info,
            "evidence_window": ev_window,
            "notes": notes,
        }
    )
    return ScreenResult(
        universe=uni,
        full=full,
        candidates=cand,
        failures=fails,
        gate_detail=gate_detail,
        summary=summary,
    )


def _iso(x: Any) -> str | None:
    if x is None or (isinstance(x, float) and math.isnan(x)) or pd.isna(x):
        return None
    return pd.Timestamp(x).date().isoformat()


def _reason_label(reason: str) -> str:
    return reason.split("(")[0].strip()


def _summary(
    universe: pd.DataFrame,
    full: pd.DataFrame,
    cand: pd.DataFrame,
    detail: pd.DataFrame,
    top_n: int,
) -> dict[str, Any]:
    exclusions: dict[str, int] = {}
    for reasons in universe["exclusion_reason"]:
        for r in filter(None, str(reasons).split("; ")):
            lab = _reason_label(r)
            exclusions[lab] = exclusions.get(lab, 0) + 1
    by_gate: dict[str, dict[str, int]] = {}
    for r in detail.itertuples(index=False):
        if r.result == gates_mod.PASS:
            continue
        key = f"{r.track}:{r.code}"
        d = by_gate.setdefault(key, {"fail": 0, "na": 0})
        d["fail" if r.result == gates_mod.FAIL else "na"] += 1

    def count(df: pd.DataFrame, track: str | None = None) -> int:
        return int(len(df if track is None else df[df["track"] == track]))

    inc = universe[universe["included"]]
    funnel = {
        "listed": count(universe),
        "universe": count(inc),
        "universe_general": count(inc, GENERAL) if len(inc) else 0,
        "universe_financial": count(inc, FINANCIAL) if len(inc) else 0,
        "gate_pass": count(cand),
        "gate_pass_general": count(cand, GENERAL) if len(cand) else 0,
        "gate_pass_financial": count(cand, FINANCIAL) if len(cand) else 0,
        "gate_fail": int((full["gate_status"] == gates_mod.STATUS_FAIL).sum()) if len(full) else 0,
        "gate_na": int((full["gate_status"] == gates_mod.STATUS_NA).sum()) if len(full) else 0,
        "price_badge": int(cand["price_badge"].fillna(False).sum()) if len(cand) else 0,
        "qualitative_complete": int(cand["qualitative_complete"].fillna(False).sum())
        if len(cand)
        else 0,
    }
    top = []
    for r in cand.head(top_n).itertuples(index=False):
        top.append(
            {
                "rank": int(r.rank),
                "ticker": r.ticker,
                "name": r.name,
                "track": r.track,
                "industry": r.industry,
                "anvil_score": r.anvil_score,
                "scores": {g: getattr(r, f"score_{g}") for g in GROUPS},
                "close": r.close,
                "iv_per_share": {
                    "bear": r.iv_per_share_bear,
                    "base": r.iv_per_share_base,
                    "bull": r.iv_per_share_bull,
                },
                "margin_of_safety": r.margin_of_safety,
                "price_badge": bool(r.price_badge),
                "qualitative_status": r.qualitative_status,
            }
        )
    return {
        "funnel": funnel,
        "exclusions": dict(sorted(exclusions.items())),
        "gate_failures_by_gate": dict(sorted(by_gate.items())),
        "top": top,
    }


def apply_llm_reviews(
    res: ScreenResult,
    reviews: dict[str, QualitativeReview],
    llm_reviews: dict[str, QualitativeReview],
    llm_triggers: dict[str, list[str]],
    top_n: int,
) -> ScreenResult:
    """LLM 판정을 합쳐 정성 열을 다시 만든다 (지표·점수·순위는 그대로). ADR-0009."""
    cols = [c for c in qual_mod.REVIEW_COLUMNS if c != "ticker"]
    tickers = res.full["ticker"].tolist()
    table = qual_mod.review_table(tickers, reviews, llm_reviews, llm_triggers)
    full = res.full.drop(columns=[c for c in cols if c in res.full]).merge(
        table, on="ticker", how="left"
    )
    cand = res.candidates.drop(columns=[c for c in cols if c in res.candidates]).merge(
        table, on="ticker", how="left"
    )
    summary = dict(res.summary)
    funnel = dict(summary.get("funnel") or {})
    if len(cand):
        funnel["qualitative_complete"] = int(cand["qualitative_complete"].fillna(False).sum())
        funnel["qualitative_llm"] = int((cand["qualitative_status"] == qual_mod.STATUS_LLM).sum())
    summary["funnel"] = funnel
    status = cand.set_index("ticker")["qualitative_status"].to_dict() if len(cand) else {}
    summary["top"] = [
        {**it, "qualitative_status": status.get(it["ticker"], it.get("qualitative_status"))}
        for it in summary.get("top") or []
    ][:top_n]
    return ScreenResult(
        universe=res.universe,
        full=full,
        candidates=cand,
        failures=res.failures,
        gate_detail=res.gate_detail,
        summary=summary,
    )


# --------------------------------------------------------------------------- 보유 종목 점검
def read_holdings(path: Path) -> list[str]:
    """보유 내역 CSV — `ticker` 열만 필수 (그 밖 열은 무시). 6자리로 맞춘다."""
    return read_holdings_table(path)["ticker"].tolist()


def holdings_review(holdings: list[str], res: ScreenResult) -> pd.DataFrame:
    """보유 중인데 유니버스 제외·관문 탈락·판정 불가이거나, 사전 기록한 매도 조건이 있는 종목 표시.

    매도 조건(sell_triggers) 발동 여부는 사용자가 판단한다 — 코드는 점검 대상으로만 표시한다.
    """
    uni = res.universe.set_index("ticker") if not res.universe.empty else pd.DataFrame()
    full = res.full.set_index("ticker") if not res.full.empty else pd.DataFrame()
    det = res.gate_detail[res.gate_detail["result"] != gates_mod.PASS]
    reasons = det.groupby("ticker", sort=True)["reason"].agg(" / ".join).to_dict()
    recs = []
    for t in holdings:
        u = uni.loc[t] if t in uni.index else None
        f = full.loc[t] if t in full.index else None
        flags = []
        if u is None:
            flags.append("상장 정보 없음 — 종목코드 확인 필요")
        elif not bool(u["included"]):
            flags.append("유니버스 제외 — 보유 근거 재검토 대상")
        status = f["gate_status"] if f is not None else None
        if status == gates_mod.STATUS_FAIL:
            flags.append("관문 탈락 — 보유 근거 재검토 대상")
        elif status == gates_mod.STATUS_NA:
            flags.append("관문 판정 불가 — 데이터 확인 필요")
        triggers = f["sell_triggers"] if f is not None else ""
        if triggers:
            flags.append("사전 기록한 매도 조건 점검 (사용자 판단)")
        qflags = f.get("qualitative_flags", "") if f is not None else ""
        if isinstance(qflags, str) and qflags:
            src = f.get("qualitative_source", "")
            flags.append(f"정성 경고({src or '—'} 판정): {qflags}")
        rank = f["rank"] if f is not None else np.nan
        recs.append(
            {
                "ticker": t,
                "name": u["name"] if u is not None else None,
                "in_universe": bool(u["included"]) if u is not None else False,
                "exclusion_reason": u["exclusion_reason"] if u is not None else "",
                "gate_status": status,
                "gates_failed": f["gates_failed"] if f is not None else "",
                "gates_na": f["gates_na"] if f is not None else "",
                "gate_reasons": reasons.get(t, ""),
                "rank": rank,
                "anvil_score": f["anvil_score"] if f is not None else np.nan,
                "margin_of_safety": f["margin_of_safety"] if f is not None else np.nan,
                "qualitative_status": f["qualitative_status"]
                if f is not None
                else qual_mod.STATUS_TODO,
                "sell_triggers": triggers,
                "flags": "; ".join(flags),
            }
        )
    return pd.DataFrame(recs, columns=HOLDINGS_COLUMNS)


# --------------------------------------------------------------------------- 단계 (I/O)
def _load(ctx: RunContext) -> tuple[dict[str, pd.DataFrame | None], dict[str, Any]]:
    from anvil_hammer.data.fetch import load_dataset  # 순환 import 방지

    data: dict[str, pd.DataFrame | None] = {}
    status: dict[str, Any] = {}
    for name in DATASETS:
        try:
            df = load_dataset(ctx, name)
        except DataUnavailable as exc:
            data[name] = None
            status[name] = {"status": "unavailable", "rows": 0, "reason": str(exc)}
            continue
        data[name] = df
        status[name] = {"status": "ok", "rows": int(len(df))}
    return data, status


def _write(df: pd.DataFrame, columns: list[str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.reindex(columns=columns)
    out.to_csv(path, index=False, encoding="utf-8", lineterminator="\n")


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, bool | np.bool_):
        return bool(obj)
    if isinstance(obj, int | np.integer):
        return int(obj)
    if isinstance(obj, float | np.floating):
        x = float(obj)
        return None if math.isnan(x) or math.isinf(x) else round(x, 6)
    if obj is None or obj is pd.NA or obj is pd.NaT:
        return None
    return obj


TABLES = {
    "candidates": "anvil_candidates.csv",
    "gate_failures": "anvil_gate_failures.csv",
    "universe": "anvil_universe.csv",
    "metrics": "anvil_metrics.csv",
    "holdings_review": "anvil_holdings_review.csv",
}


def metric_table_columns(full: pd.DataFrame) -> list[str]:
    """anvil_metrics.csv 열: 후보 표 열 + 관문 요약 + 지표별 백분위(pct_)·코드 점수(code_)."""
    cols = [c for c in CANDIDATE_COLUMNS if c != "in_top_n"]
    cols += ["gate_status", "gates_failed", "gates_na"]
    return cols + sorted(c for c in full.columns if c.startswith(("pct_", "code_")))


def anvil_stage(ctx: RunContext) -> None:
    """`pipeline.STAGES["anvil"]` 구현."""
    cfg = ctx.config
    tables = ctx.output_dir / "tables"
    data, inputs = _load(ctx)
    reviews = load_qualitative(cfg.path(cfg.settings.paths.qualitative))
    paths = {k: f"tables/{v}" for k, v in TABLES.items() if k != "holdings_review"}
    base = {
        "asof": ctx.asof.isoformat(),
        "full_rescreen": ctx.full_rescreen,
        "inputs": inputs,
        "tables": paths,
    }
    missing = [n for n in REQUIRED if data[n] is None]
    if missing:
        log.warning("모루: 필수 데이터 결측 %s — 빈 표를 남기고 계속", missing)
        empty = pd.DataFrame()
        _write(empty, CANDIDATE_COLUMNS, tables / TABLES["candidates"])
        _write(empty, FAILURE_COLUMNS, tables / TABLES["gate_failures"])
        _write(empty, UNIVERSE_COLUMNS, tables / TABLES["universe"])
        _write(empty, metric_table_columns(empty), tables / TABLES["metrics"])
        _write(empty, evidence_mod.EVIDENCE_COLUMNS, ctx.output_dir / evidence_mod.EVIDENCE_TABLE)
        evidence_mod.write_drafts(ctx.output_dir, empty, [], {}, ctx.asof)  # 이전 실행의 초안 정리
        s = cfg.settings
        if s.paths.holdings and s.report.include_holdings_review:
            # 이전 실행의 보유 점검 표가 남아 빈 후보 표와 어긋나지 않게 헤더만 다시 쓴다
            _write(empty, HOLDINGS_COLUMNS, tables / TABLES["holdings_review"])
            paths["holdings_review"] = f"tables/{TABLES['holdings_review']}"
        ctx.artifacts["anvil"] = _jsonable(
            {
                **base,
                "status": "unavailable",
                "missing": missing,
                "top": [],
                "funnel": {},
                "holdings_review": None,
            }
        )
        return

    res = screen(data, ctx.asof, cfg, reviews)
    s = cfg.settings
    held: list[str] = []
    if s.paths.holdings and s.report.include_holdings_review:
        held = read_holdings(cfg.path(s.paths.holdings))
    names = res.universe.set_index("ticker")["name"].to_dict()
    try:  # 근거 수집은 보조 단계 — 실패해도 스크리닝 결과는 남긴다
        ev_info = evidence_mod.evidence_stage(ctx, res.candidates, names, held, data, reviews)
        paths["evidence"] = ev_info["table"]
    except Exception as exc:  # noqa: BLE001
        log.exception("정성 근거 수집 실패 — 건너뜀")
        ev_info = {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"}
    try:  # LLM 정성 판정도 보조 단계 — 실패하면 사용자 판정만으로 진행 (ADR-0009)
        llm = llm_mod.run_stage(ctx, res.candidates, names, held, data, reviews)
        llm_info = llm.info
        if llm.reviews:
            res = apply_llm_reviews(res, reviews, llm.reviews, llm.triggers, s.anvil.top_n)
        if llm_info.get("table"):
            paths["llm_judgments"] = llm_info["table"]
    except Exception as exc:  # noqa: BLE001
        log.exception("LLM 정성 판정 실패 — 건너뜀")
        llm_info = {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"}

    _write(res.candidates, CANDIDATE_COLUMNS, tables / TABLES["candidates"])
    _write(res.failures, FAILURE_COLUMNS, tables / TABLES["gate_failures"])
    _write(res.universe, UNIVERSE_COLUMNS, tables / TABLES["universe"])
    _write(res.full, metric_table_columns(res.full), tables / TABLES["metrics"])

    holdings_info: dict[str, Any] | None = None
    if s.paths.holdings and s.report.include_holdings_review:
        review = holdings_review(held, res)
        _write(review, HOLDINGS_COLUMNS, tables / TABLES["holdings_review"])
        paths["holdings_review"] = f"tables/{TABLES['holdings_review']}"
        holdings_info = {
            "count": len(held),
            "flagged": int((review["flags"] != "").sum()),
            "items": review[["ticker", "name", "gate_status", "flags"]].to_dict("records"),
        }
    ctx.artifacts["anvil"] = _jsonable(
        {
            **base,
            "status": "ok",
            **res.summary,
            "holdings_review": holdings_info,
            "evidence": ev_info,
            "llm_judge": llm_info,
        }
    )
