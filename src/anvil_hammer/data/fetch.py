"""파이프라인 `fetch` 단계 (P1) — 모든 데이터셋을 받아 parquet 캐시에 저장하고 요약을 남긴다.

- 데이터셋마다 `FallbackChain` 을 돌린다. 모두 실패하면(`DataUnavailable`) 요약에 "unavailable" 로 기록하고
  **다음 데이터셋으로 계속** 간다. 보고서는 해당 항목을 "—"(데이터 결측)으로 표시한다.
- 이력형 데이터셋(fundamentals·corp_actions·disclosures·macro)은 직전 캐시와 병합한다. 기본키가 같으면
  이번 값이 이긴다. fundamentals 는 기본키에 `rcept_dt` 가 있어 정정 전·후 값이 모두 남는다.
- 결과 요약(원천·provenance·행 수·메모)은 `ctx.artifacts["fetch"]` 에 담겨 `snapshot.json` 으로 저장된다.
  실행 시각 같은 비결정적 값은 넣지 않는다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pandas as pd

from anvil_hammer.data.base import FetchResult
from anvil_hammer.data.common import SourceEnv, sort_frame
from anvil_hammer.data.registry import build_chain, build_env, macro_groups
from anvil_hammer.data.schemas import SCHEMAS, validate
from anvil_hammer.errors import DataUnavailable

if TYPE_CHECKING:
    from anvil_hammer.pipeline import RunContext

log = logging.getLogger(__name__)

ORDER = ["listings", "prices", "etp_master", "fundamentals", "corp_actions", "disclosures"]
HISTORY = {"fundamentals", "corp_actions", "disclosures", "macro"}


def _attempts(attempts: Any) -> list[dict[str, Any]]:
    return [{"source": a.source, "ok": a.ok, "reason": a.reason} for a in attempts]


def _merge_history(
    env: SourceEnv, dataset: str, asof: Any, df: pd.DataFrame
) -> tuple[pd.DataFrame, str | None]:
    """직전 캐시와 병합 (이번 값 우선). 반환: (병합 결과, 병합한 캐시 날짜)."""
    if env.cache is None:
        return df, None
    prev = env.cache.latest_before(dataset, asof)
    if prev is None:
        return df, None
    when, old = prev
    key = list(SCHEMAS[dataset].primary_key)
    combined = pd.concat([old, df], ignore_index=True)
    combined = combined.drop_duplicates(key, keep="last")
    return sort_frame(combined, key), when.isoformat()


def _store(env: SourceEnv, dataset: str, asof: Any, df: pd.DataFrame, root: Any) -> str | None:
    if env.cache is None:
        return None
    path = env.cache.put(dataset, asof, df)
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _record(
    res: FetchResult, rows: int, notes: list[str], cache: str | None, merged: str | None
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "ok",
        "source": res.source,
        "used_fallback": res.used_fallback,
        "rows": rows,
        "provenance": _attempts(res.provenance),
        "notes": notes,
        "cache": cache,
    }
    if merged:
        out["merged_with_cache"] = merged
    return out


def _unavailable(exc: DataUnavailable) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "rows": 0,
        "provenance": [{"source": s, "ok": False, "reason": r} for s, r in exc.attempts],
    }


def _universe(results: dict[str, pd.DataFrame], ctx: RunContext) -> list[str] | None:
    """DART 재무를 받을 종목 (호출 수를 줄이려고 SPAC·리츠·우선주는 미리 뺀다)."""
    u = ctx.config.settings.universe
    lst = results.get("listings")
    if lst is not None and len(lst):
        keep = lst["market"].isin(u.markets)
        if u.exclude_spac:
            keep &= ~lst["is_spac"].fillna(False).astype(bool)
        if u.exclude_reits:
            keep &= ~lst["is_reit"].fillna(False).astype(bool)
        if not u.include_preferred:
            keep &= lst["ticker"].str.endswith("0")
        return sorted(lst.loc[keep, "ticker"].tolist())
    px = results.get("prices")
    if px is not None and len(px):
        last = px[~px["is_anchor"].astype(bool)]["date"].max()
        t = px.loc[(px["date"] == last) & px["market"].isin(u.markets), "ticker"]
        if not u.include_preferred:
            t = t[t.str.endswith("0")]
        return sorted(t.tolist())
    return None


def run_dataset(
    env: SourceEnv, ctx: RunContext, dataset: str, **params: Any
) -> tuple[dict[str, Any], pd.DataFrame | None]:
    chain = build_chain(dataset, env, ctx.config.settings.fetch.priority)
    try:
        res = chain.fetch(ctx.asof, **params)
    except DataUnavailable as exc:
        log.warning("%s 결측: %s", dataset, exc)
        return _unavailable(exc), None
    notes = list(res.data.attrs.get("notes", []))
    df, merged = res.data, None
    if dataset in HISTORY:
        df, merged = _merge_history(env, dataset, ctx.asof, df)
        validate(df, SCHEMAS[dataset])
    cache = _store(env, dataset, ctx.asof, df, ctx.config.root)
    return _record(res, len(df), notes, cache, merged), df


def run_macro(env: SourceEnv, ctx: RunContext) -> tuple[dict[str, Any], pd.DataFrame | None]:
    groups: dict[str, Any] = {}
    frames: list[pd.DataFrame] = []
    requested: list[str] = []
    for g in macro_groups(env, ctx.config.hammer_rules, ctx.config.settings.fetch.priority):
        requested += g.series
        if g.chain is None:
            groups[g.name] = {
                "status": "unavailable",
                "series": g.series,
                "reason": g.skipped,
                "provenance": [],
            }
            continue
        try:
            res = g.chain.fetch(ctx.asof, series=g.series, defs=g.defs)
        except DataUnavailable as exc:
            groups[g.name] = {"series": g.series, **_unavailable(exc)}
            continue
        got = sorted(set(res.data["series_id"]))
        groups[g.name] = {
            "status": "ok" if set(g.series) <= set(got) else "partial",
            "series": g.series,
            "source": res.source,
            "used_fallback": res.used_fallback,
            "rows": len(res.data),
            "provenance": _attempts(res.provenance),
            "notes": list(res.data.attrs.get("notes", [])),
        }
        frames.append(res.data)
    present = sorted(set().union(*(set(f["series_id"]) for f in frames))) if frames else []
    missing = sorted(set(requested) - set(present))
    summary: dict[str, Any] = {
        "groups": groups,
        "series_present": present,
        "series_missing": missing,
    }
    if not frames:
        return {"status": "unavailable", "rows": 0, **summary}, None
    df = sort_frame(pd.concat(frames, ignore_index=True), ["series_id", "date"])
    df = df.drop_duplicates(["date", "series_id"], keep="first")
    validate(df, SCHEMAS["macro"])
    df, merged = _merge_history(env, "macro", ctx.asof, df)
    validate(df, SCHEMAS["macro"])
    cache = _store(env, "macro", ctx.asof, df, ctx.config.root)
    status = "ok" if not missing else "partial"
    out = {"status": status, "rows": len(df), "cache": cache, **summary}
    if merged:
        out["merged_with_cache"] = merged
    return out, df


def fetch_stage(ctx: RunContext, env: SourceEnv | None = None) -> None:
    """`pipeline.STAGES["fetch"]` 구현."""
    env = env or build_env(ctx.config)
    results: dict[str, pd.DataFrame] = {}
    datasets: dict[str, Any] = {}
    for ds in ORDER:
        params: dict[str, Any] = {}
        if ds == "fundamentals":
            universe = _universe(results, ctx)
            if universe is not None:
                params["tickers"] = universe
        datasets[ds], df = run_dataset(env, ctx, ds, **params)
        if df is not None:
            results[ds] = df
    datasets["macro"], _ = run_macro(env, ctx)
    ctx.artifacts["fetch"] = {
        "asof": ctx.asof.isoformat(),
        "datasets": {k: datasets[k] for k in sorted(datasets)},
        "unavailable": sorted(k for k, v in datasets.items() if v["status"] == "unavailable"),
    }


def load_dataset(ctx: RunContext, dataset: str) -> pd.DataFrame:
    """후속 단계(P2·P3)가 fetch 결과를 읽는 창구. 캐시가 없으면 `DataUnavailable`."""
    env = build_env(ctx.config)
    assert env.cache is not None
    df = env.cache.get(dataset, ctx.asof)
    if df is None:
        raise DataUnavailable(dataset, [("cache", f"{ctx.asof} 캐시 없음 — fetch 를 먼저 실행")])
    return df
