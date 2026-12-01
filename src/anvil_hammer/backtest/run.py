"""`python -m anvil_hammer backtest` 실행기 — 메인 파이프라인(`pipeline.STAGES`)과 분리된 선택 모듈.

- `run_backtest`: 과거 이력(`history.load_history`)을 읽어 모루 분위 백테스트·국면 사후 검증을 돌리고
  `output/validation/` 에 CSV·PNG·manifest 를 쓴다. 네트워크를 쓰지 않는다.
- `prepare_history`: (실제 실행용) 리밸런싱 기준일마다 시세·상장 목록을 받아 캐시에 두고, 마지막 날짜에
  재무·기업 행위·공시·매크로를 넓은 범위로 한 번 받는다. P1 체인(`data.fetch.run_dataset`)을 그대로 쓴다.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from anvil_hammer.backtest import outputs
from anvil_hammer.backtest.anvil_bt import AnvilBacktestResult, run_anvil_backtest
from anvil_hammer.backtest.config import BacktestConfig
from anvil_hammer.backtest.history import HistoryBundle, load_history
from anvil_hammer.backtest.regime_bt import RegimeBacktestResult, run_regime_backtest
from anvil_hammer.config import AppConfig
from anvil_hammer.errors import DataUnavailable

log = logging.getLogger(__name__)

PARTS = ("anvil", "regime")


def _settings_snapshot(config: AppConfig) -> dict[str, Any]:
    s, r = config.settings, config.anvil_rules
    return {
        "n_years": s.anvil.n_years,
        "sector_neutral": s.anvil.sector_neutral,
        "weights": r.weights.model_dump(),
        "gates": r.gates.model_dump(),
        "universe_min_value_20d_krw": s.universe.min_value_20d_krw,
        "zscore_window_years": s.hammer.zscore_window_years,
        "regime_weights": dict(sorted(config.hammer_rules.regime.weights.items())),
        "regime_thresholds": dict(sorted(config.hammer_rules.regime.thresholds.items())),
    }


def _anvil_headline(res: AnvilBacktestResult) -> dict[str, Any]:
    s = res.summary
    sp = s[s["row"].str.startswith("스프레드")]
    if sp.empty:
        return {}
    r = sp.iloc[0]
    return {
        "spread_mean": r["mean_ret"],
        "spread_median": r["median_ret"],
        "spread_hit_rate": r["hit_rate"],
        "spread_nw_t": r["nw_t"],
        "n_cohorts": r["n_cohorts"],
    }


def _write_tables(
    out: Any, a: AnvilBacktestResult | None, g: RegimeBacktestResult | None
) -> dict[str, str]:
    frames: dict[str, pd.DataFrame] = {}
    if a is not None:
        frames.update(
            anvil_summary=a.summary,
            anvil_by_period=a.by_period,
            anvil_by_year=a.by_year,
            anvil_gate=a.gate,
            anvil_sweep=a.sweep,
            anvil_coverage=a.coverage,
            anvil_observations=a.observations,
        )
    if g is not None:
        frames.update(regime_monthly=g.monthly, regime_summary=g.summary)
    written = {}
    for key, rel in outputs.TABLES.items():
        path = out / rel
        if key in frames:
            outputs.write_csv(frames[key], path)
            written[key] = rel
        elif path.exists():
            path.unlink()  # 이번 실행이 만들지 않은 계약 파일은 지운다 (manifest 와 어긋나지 않게)
    return written


def run_backtest(
    config: AppConfig,
    bt: BacktestConfig,
    only: str | None = None,
    bundle: HistoryBundle | None = None,
) -> dict[str, Any]:
    """검증을 실행하고 manifest(dict)를 돌려준다. 이력이 전혀 없으면 `DataUnavailable`."""
    parts = PARTS if only is None else (only,)
    b = bundle if bundle is not None else load_history(config, bt.history_dir)
    out = config.path(bt.output_dir)
    a_res = run_anvil_backtest(b, config, bt) if "anvil" in parts else None
    g_res = run_regime_backtest(b.macro, config, bt) if "regime" in parts else None
    if all(r is None or r.status != "ok" for r in (a_res, g_res)):
        reasons = [
            (p, "; ".join(r.info.get("notes", [])))
            for p, r in (("anvil", a_res), ("regime", g_res))
            if r
        ]
        raise DataUnavailable("history", reasons)
    tables = _write_tables(out, a_res, g_res)
    notes: list[str] = []
    charts: dict[str, str] = {}
    try:
        from anvil_hammer.report.builder import templates_dir
        from anvil_hammer.report.fonts import FontUnavailable, resolve

        try:
            font = resolve(config.settings.report.font, str(templates_dir(config.root) / "fonts"))
            charts = outputs.write_charts(out, a_res, g_res, bt, font.family)
        except FontUnavailable as exc:
            notes.append(f"한글 폰트 없음 — 차트 생략 ({exc})")
    except ImportError as exc:  # matplotlib 미설치 등
        notes.append(f"차트 라이브러리 없음 — 차트 생략 ({type(exc).__name__})")
    for key, rel in outputs.CHARTS.items():
        if key not in charts and (out / rel).exists():
            (out / rel).unlink()
    manifest: dict[str, Any] = {
        "data_end": b.data_end,
        "requested": {"start": bt.start, "end": bt.end, "parts": list(parts)},
        "config": bt.model_dump(mode="json"),
        "settings": _settings_snapshot(config),
        "sources": dict(sorted(b.sources.items())),
        "tables": tables,
        "charts": charts,
        "notes": notes,
    }
    if a_res is not None:
        manifest["anvil"] = {
            "status": a_res.status,
            **a_res.info,
            "headline": _anvil_headline(a_res),
        }
    if g_res is not None:
        manifest["regime"] = {"status": g_res.status, **g_res.info}
    outputs.write_manifest(out, manifest)
    return outputs.jsonable(manifest)


# --------------------------------------------------------------------------- 실제 데이터 준비
def prepare_dates(bt: BacktestConfig, start: date, end: date) -> list[date]:
    """리밸런싱 월 말일(달력일) + 각 기준일의 청산 월 말일(+horizon — 12의 배수가 아니어도).

    실제 거래일은 어댑터가 asof 이하 마지막 거래일로 맞춘다.
    """
    h = bt.anvil.horizon_months
    end_m = pd.Timestamp(end) + pd.offsets.MonthEnd(0)
    rng = pd.date_range(pd.Timestamp(start), end_m, freq="ME")
    rebal = [d for d in rng if d.month in set(bt.anvil.rebalance_months)]
    exits = [(d + pd.DateOffset(months=h)) + pd.offsets.MonthEnd(0) for d in rebal]
    return sorted({d.date() for d in [*rebal, *exits]})


def fundamentals_dates(bt: BacktestConfig, end: date, today: date) -> list[date]:
    """재무 수집 기준일: fundamentals_first_year … 의 `fundamentals_month` 말일 (사업보고서 제출 기한 3월 말 이후)."""
    p = bt.prepare
    out = []
    for y in range(p.fundamentals_first_year, end.year + 1):
        d = (pd.Timestamp(y, p.fundamentals_month, 1) + pd.offsets.MonthEnd(0)).date()
        if d <= end and d < today:
            out.append(d)
    return out


#: `--prepare` 이어받기 기록 (data/cache 아래 — 캐시와 함께 보관·복원된다)
PREPARE_DONE = "backtest_prepare_done.json"


def _real(info: dict[str, Any]) -> bool:
    """원천에서 실제로 받았는가. DART 한도(020) 등으로 직전 캐시로 대체됐으면 False — 그 캐시는 이어받기 대상이 아니다."""
    if info.get("status") == "unavailable":
        return False
    if "groups" in info:  # macro: 직전 캐시로 대체된 그룹이 하나라도 있으면 다시 받는다
        return all(g.get("source") != "cache" for g in info["groups"].values())
    return info.get("source") not in (None, "cache") and not info.get("used_fallback", False)


class _Done:
    """`--prepare` 가 끝낸 (데이터셋, 기준일) 기록. 컨테이너가 바뀌어도 캐시와 함께 복원되면 끝낸 단계를 건너뛴다."""

    def __init__(self, cache_root: Path | None):
        self.path = None if cache_root is None else Path(cache_root) / PREPARE_DONE
        self.keys: set[str] = set()
        if self.path is not None and self.path.exists():
            self.keys = set(json.loads(self.path.read_text(encoding="utf-8")).get("done", []))

    def has(self, ds: str, d: date) -> bool:
        return f"{ds}:{d.isoformat()}" in self.keys

    def mark(self, ds: str, d: date, info: dict[str, Any]) -> None:
        if self.path is None or not _real(info):
            return
        self.keys.add(f"{ds}:{d.isoformat()}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"done": sorted(self.keys)}, ensure_ascii=False, indent=1)
        self.path.write_text(text + "\n", encoding="utf-8")


def prepare_history(
    config: AppConfig, bt: BacktestConfig, start: date, end: date, today: date, env: Any = None
) -> dict[str, Any]:
    """실제 API 로 백테스트 이력을 모은다 (네트워크·API 키 필요 — 기본 테스트에서는 가짜 원천으로만 검증).

    1. 리밸런싱 기준일·청산일마다 `prices`·`listings` → `data/cache/{dataset}/{날짜}.parquet`.
    2. 해마다 `fundamentals_month` 말일: 그해 사업보고서 1건(`fundamentals_years=1`, 분기 제외) — 시세에 한 번이라도
       나온 **모든** 보통주(폐지 종목 포함) 대상 — 와 매크로(`index_lookback_days` 거래일). 둘 다 이력형이라 P1 이
       직전 캐시와 병합한다.
    3. 마지막 기준일: `corp_actions`·`disclosures` 를 전 기간(`months`)으로 한 번.

    이어받기: 원천에서 실제로 받은 단계는 `data/cache/backtest_prepare_done.json` 에 기록하고 다음 실행에서 건너뛴다
    (DART 일 한도로 며칠에 걸쳐 실행하거나, 캐시만 복원된 새 컨테이너에서 이어 갈 때). 직전 캐시로 대체된
    단계는 기록하지 않는다.
    """
    from anvil_hammer.config import FetchConfig
    from anvil_hammer.data import fetch as fetch_mod
    from anvil_hammer.data.registry import build_env
    from anvil_hammer.pipeline import build_context

    p = bt.prepare

    def with_fetch(**upd: Any) -> AppConfig:
        f = FetchConfig.model_validate(
            {**config.settings.fetch.model_dump(), **upd}
        )  # P1 범위 검증 유지
        return config.model_copy(
            update={"settings": config.settings.model_copy(update={"fetch": f})}
        )

    env = env or build_env(config)
    base_fetch = env.fetch
    done = _Done(env.cache.root if env.cache is not None else None)
    dates = [d for d in prepare_dates(bt, start, end) if d < today]
    summary: dict[str, Any] = {
        "dates": [d.isoformat() for d in dates],
        "per_date": {},
        "yearly": {},
    }
    tickers: set[str] = set()
    for d in dates:
        ctx = build_context(config, d, "monthly")
        row = {}
        for ds in ("prices", "listings"):
            if done.has(ds, d) and env.cache is not None and env.cache.get(ds, d) is not None:
                row[ds] = "done"
                df = env.cache.get(ds, d) if ds == "prices" else None
            else:
                info, df = fetch_mod.run_dataset(env, ctx, ds)
                row[ds] = info["status"]
                done.mark(ds, d, info)
            if ds == "prices" and df is not None:
                tickers |= set(df["ticker"].astype(str))
        summary["per_date"][d.isoformat()] = row
    if not dates:
        return summary
    universe = sorted(t for t in tickers if t.endswith("0"))  # 보통주 (우선주 단축코드는 0 이 아님)
    yearly = with_fetch(
        fundamentals_years=1,
        include_quarterly=False,
        macro_history_years=p.macro_history_years,
        krx_index_lookback_days=p.index_lookback_days,
    )
    try:
        env.fetch = yearly.settings.fetch
        for d in fundamentals_dates(bt, end, today):
            ctx = build_context(yearly, d, "monthly")
            row = {}
            if done.has("fundamentals", d):
                row["fundamentals"] = "done"
            else:
                f_info, _ = fetch_mod.run_dataset(env, ctx, "fundamentals", tickers=universe)
                row["fundamentals"] = f_info["status"]
                done.mark("fundamentals", d, f_info)
            if done.has("macro", d):
                row["macro"] = "done"
            else:
                m_info, _ = fetch_mod.run_macro(env, ctx)
                row["macro"] = m_info["status"]
                done.mark("macro", d, m_info)
            summary["yearly"][d.isoformat()] = row
        last = dates[-1]
        # M3 소각·자동 근거 창(n년)이 첫 기준일에도 차도록 start − n년부터
        first = pd.Timestamp(start) - pd.DateOffset(years=config.settings.anvil.n_years)
        months = (last.year - first.year) * 12 + (last.month - first.month) + 1
        ctx = build_context(yearly, last, "monthly")
        summary["final"] = {}
        for ds in ("corp_actions", "disclosures"):
            if done.has(ds, last):
                summary["final"][ds] = "done"
                continue
            info, _ = fetch_mod.run_dataset(env, ctx, ds, months=months)
            summary["final"][ds] = info["status"]
            done.mark(ds, last, info)
        info, _ = fetch_mod.run_macro(env, ctx)  # 마지막 청산일까지 (국면 이후 수익률)
        summary["final"]["macro"] = info["status"]
    finally:
        env.fetch = base_fetch
    summary["tickers"] = len(universe)
    return summary
