"""백테스트용 과거 데이터 묶음과 **시점 절단(point-in-time slicing)** (사양서 §3.2, §10.3).

핵심 규칙 — 미래 정보 누출 방지
- 기준일 t 의 모루 계산에는 `slice_asof(bundle, t)` 만 넘긴다. 이 함수는 **모든** 데이터셋을 t 이하로 자른다:
  시세 `date ≤ t`, 재무·공시 `rcept_dt ≤ t`(정정본 포함 — 이후 `point_in_time` 이 최신본을 고름), 기업 행위 `date ≤ t`,
  매크로 `date ≤ t`, 상장 목록은 **t 이하 가장 최근 스냅샷**(없으면 None — 현재 목록을 과거에 쓰면 폐지 종목이 빠져
  생존 편향이 생기므로 쓰지 않는다).
- 이후 수익률(결과 변수)만 t 이후 시세를 읽는다 (`anvil_bt.forward_returns`).

데이터 출처 (docs/backtest.md)
1. `history_dir/{dataset}.parquet` — 사용자가 준비한 장기 이력(일별 시세 등). 있으면 우선.
2. 없으면 `data/cache/{dataset}/*.parquet` 날짜별 캐시를 모두 합친다. 시세는 기준일마다 받은 20거래일 창과
   asof−k년 기준점의 합집합이 된다(분기 리밸런싱·12개월 청산에 필요한 날짜가 모두 들어 있음).
   상장 목록은 캐시 날짜를 `snapshot_date` 로 달아 둔다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from anvil_hammer.config import AppConfig
from anvil_hammer.data.common import years_before
from anvil_hammer.data.schemas import SCHEMAS

log = logging.getLogger(__name__)

#: 데이터셋 → 시점 절단에 쓰는 날짜 열
DATE_COLUMN = {
    "prices": "date",
    "fundamentals": "rcept_dt",
    "corp_actions": "date",
    "disclosures": "rcept_dt",
    "macro": "date",
    "delistings": "date",
}
HISTORY_DATASETS = ("prices", "listings", "fundamentals", "corp_actions", "disclosures", "macro")
DELISTING_COLUMNS = ["ticker", "date", "reason"]


@dataclass
class HistoryBundle:
    """백테스트 입력. 시세는 기준점 표시 없이 (date, ticker) 1행씩."""

    prices: pd.DataFrame | None = None
    listings: pd.DataFrame | None = None  # snapshot_date 열 포함
    fundamentals: pd.DataFrame | None = None
    corp_actions: pd.DataFrame | None = None
    disclosures: pd.DataFrame | None = None
    macro: pd.DataFrame | None = None
    delistings: pd.DataFrame | None = None  # ticker, date, reason (선택, 수동 CSV)
    #: 기준점(asof−k년)이 아니라 최근 거래일 창에서 온 날짜 — 캐시 합집합일 때만 (None = 모든 날짜가 창)
    window_dates: pd.DatetimeIndex | None = None
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def price_dates(self) -> pd.DatetimeIndex:
        if self.prices is None or self.prices.empty:
            return pd.DatetimeIndex([])
        return pd.DatetimeIndex(sorted(self.prices["date"].unique()))

    @property
    def rebalance_calendar(self) -> pd.DatetimeIndex:
        """리밸런싱 기준일 후보 — 기준점 날짜만 있는 날(시세 창이 없는 날)은 뺀다."""
        return self.window_dates if self.window_dates is not None else self.price_dates

    @property
    def data_end(self) -> date | None:
        ends = []
        if self.prices is not None and len(self.prices):
            ends.append(pd.Timestamp(self.prices["date"].max()))
        if self.macro is not None and len(self.macro):
            ends.append(pd.Timestamp(self.macro["date"].max()))
        return max(ends).date() if ends else None


# --------------------------------------------------------------------------- 정규화
def normalize_prices(df: pd.DataFrame) -> pd.DataFrame:
    """기준점 표시(is_anchor·anchor_years)를 지우고 (date, ticker) 중복은 뒤(나중 캐시)를 남긴다."""
    px = df.drop(columns=[c for c in ("is_anchor", "anchor_years") if c in df.columns]).copy()
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    px["ticker"] = px["ticker"].astype(str)
    px = px.drop_duplicates(["date", "ticker"], keep="last")
    return px.sort_values(["date", "ticker"], kind="mergesort").reset_index(drop=True)


def _dedupe(name: str, df: pd.DataFrame) -> pd.DataFrame:
    key = list(SCHEMAS[name].primary_key) if name in SCHEMAS else []
    if name == "listings":
        key = ["snapshot_date", "ticker"]
    if key and set(key) <= set(df.columns):
        df = df.drop_duplicates(key, keep="last")
        df = df.sort_values(key, kind="mergesort")
    return df.reset_index(drop=True)


def _cache_files(folder: Path) -> list[tuple[date, Path]]:
    out = []
    for p in sorted(folder.glob("*.parquet")):
        s = p.stem
        try:
            out.append((date(int(s[:4]), int(s[4:6]), int(s[6:8])), p))
        except ValueError:
            continue
    return out


def load_history(config: AppConfig, history_dir: str) -> HistoryBundle:
    """history_dir 우선, 없으면 날짜별 캐시 합집합. 읽기 전용 (네트워크 없음)."""
    hist = config.path(history_dir)
    cache = config.path(config.settings.paths.cache)
    b = HistoryBundle()
    for name in HISTORY_DATASETS:
        df: pd.DataFrame | None = None
        direct = hist / f"{name}.parquet"
        if direct.is_file():
            df = pd.read_parquet(direct)
            b.sources[name] = f"{history_dir}/{name}.parquet"
            if name == "listings" and "snapshot_date" not in df.columns:
                log.warning("history listings 에 snapshot_date 열 없음 — 상장 목록을 쓰지 않음")
                b.sources[name] = "snapshot_date 없음 → 미사용"
                df = None
        else:
            files = _cache_files(cache / name)
            if files:
                parts = []
                for d, p in files:
                    part = pd.read_parquet(p)
                    if name == "listings":
                        part = part.assign(snapshot_date=pd.Timestamp(d))
                    parts.append(part)
                df = pd.concat(parts, ignore_index=True)
                b.sources[name] = f"cache 합집합 {len(files)}개 ({files[0][0]}~{files[-1][0]})"
        if df is None or df.empty:
            b.sources.setdefault(name, "없음")
            continue
        if name == "prices" and "is_anchor" in df.columns:
            win = df.loc[~df["is_anchor"].fillna(False).astype(bool), "date"]
            b.window_dates = pd.DatetimeIndex(sorted(pd.to_datetime(win).dt.normalize().unique()))
        df = normalize_prices(df) if name == "prices" else _dedupe(name, df)
        setattr(b, name, df)
    if b.listings is not None and b.window_dates is not None:
        b.listings = align_snapshots(b.listings, b.window_dates)
    b.delistings = load_delistings(config.path(config.settings.paths.manual) / "delistings.csv")
    b.sources["delistings"] = "manual/delistings.csv" if b.delistings is not None else "없음"
    return b


def align_snapshots(
    listings: pd.DataFrame, calendar: pd.DatetimeIndex, tol_days: int = 10
) -> pd.DataFrame:
    """캐시 파일 날짜(요청 asof, 예: 주말인 달 말일)를 그 이하 마지막 거래일로 옮긴다.

    어댑터는 asof 이하 마지막 거래일 자료를 주므로 내용은 그 거래일 기준이다. 옮기지 않으면 같은 달 마지막
    거래일 기준일(t < 달 말일)에서 그 달 스냅샷이 '미래'로 보여 한 분기 전 스냅샷이 쓰인다.
    """
    snap = pd.to_datetime(listings["snapshot_date"])
    pos = calendar.searchsorted(snap, side="right") - 1
    out = []
    for d, i in zip(snap, pos, strict=True):
        cand = calendar[i] if i >= 0 else None
        out.append(cand if cand is not None and (d - cand).days <= tol_days else d)
    return listings.assign(snapshot_date=pd.DatetimeIndex(out))


def load_delistings(path: Path) -> pd.DataFrame | None:
    """선택 입력: 상장폐지 사유 CSV (ticker, date, reason). KIND·KRX 에서 내려받아 둔다."""
    if not path.is_file():
        return None
    df = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    missing = [c for c in DELISTING_COLUMNS if c not in df.columns]
    if missing:
        from anvil_hammer.errors import ConfigError

        raise ConfigError(f"{path.name}: 필요한 열 없음 {missing} (ticker, date, reason)")
    out = df[DELISTING_COLUMNS].copy()
    out["ticker"] = out["ticker"].astype(str).str.strip().str.zfill(6)
    out["date"] = pd.to_datetime(out["date"])
    out["reason"] = out["reason"].fillna("").astype(str)
    return out.sort_values(["ticker", "date"], kind="mergesort").reset_index(drop=True)


# --------------------------------------------------------------------------- 시점 절단
def prices_for_asof(
    prices: pd.DataFrame, asof: date, lookback: int, n_years: int, tolerance_days: int = 25
) -> pd.DataFrame:
    """P1 `prices` 캐시와 같은 모양(최근 lookback 거래일 + asof−k년 기준점)을 t 이하 이력에서 재구성한다.

    - 창 = t 이하 마지막 `lookback` 개 거래일 (`is_anchor=False`).
    - k = 1..n_years: asof−k년 이하 가장 늦은 거래일(허용 `tolerance_days` 이내)을 기준점으로 `anchor_years = k`.
      기준점이 창 안이면 표시만 단다(P1 `_finish_prices` 와 같은 규칙).
    """
    t = pd.Timestamp(asof)
    px = prices[prices["date"] <= t]
    if px.empty:
        return px.assign(is_anchor=pd.Series(dtype=bool), anchor_years=pd.array([], dtype="Int64"))
    dates = pd.DatetimeIndex(sorted(px["date"].unique()))
    window = set(dates[-lookback:])
    anchors: dict[pd.Timestamp, int] = {}
    for k in range(1, n_years + 1):
        target = pd.Timestamp(years_before(asof, k))
        pos = dates.searchsorted(target, side="right") - 1
        if pos < 0:
            continue
        d = dates[pos]
        if (target - d).days <= tolerance_days:
            anchors.setdefault(d, k)
    keep = window | set(anchors)
    out = px[px["date"].isin(keep)].copy()
    out["is_anchor"] = ~out["date"].isin(window)
    out["anchor_years"] = pd.array(out["date"].map(anchors), dtype="Int64")
    return out.sort_values(["date", "ticker"], kind="mergesort").reset_index(drop=True)


def listings_asof(listings: pd.DataFrame | None, asof: date) -> tuple[pd.DataFrame | None, Any]:
    """t 이하 가장 최근 상장 목록 스냅샷 (없으면 None — 시세 표로 대신)."""
    if listings is None or listings.empty:
        return None, None
    snap = pd.to_datetime(listings["snapshot_date"])
    ok = snap <= pd.Timestamp(asof)
    if not ok.any():
        return None, None
    when = snap[ok].max()
    out = listings[snap == when].drop(columns=["snapshot_date"]).reset_index(drop=True)
    return out, when.date()


def _cut(df: pd.DataFrame | None, col: str, asof: date) -> pd.DataFrame | None:
    if df is None:
        return None
    return df[pd.to_datetime(df[col]) <= pd.Timestamp(asof)].reset_index(drop=True)


def slice_asof(
    b: HistoryBundle, asof: date, lookback: int, n_years: int, anchor_tolerance_days: int = 25
) -> tuple[dict[str, pd.DataFrame | None], dict[str, Any]]:
    """`anvil.stage.screen` 입력 — 모든 데이터셋을 asof 이하로 자른다 (미래 정보 누출 방지).

    반환: (데이터셋 dict, 메타 — 사용한 상장 목록 스냅샷 날짜 등)
    """
    assert b.prices is not None, "prices 이력 없음"
    lst, when = listings_asof(b.listings, asof)
    data: dict[str, pd.DataFrame | None] = {
        "prices": prices_for_asof(b.prices, asof, lookback, n_years, anchor_tolerance_days),
        "listings": lst,
        "fundamentals": _cut(b.fundamentals, "rcept_dt", asof),
        "corp_actions": _cut(b.corp_actions, "date", asof),
        "disclosures": _cut(b.disclosures, "rcept_dt", asof),
        "macro": _cut(b.macro, "date", asof),
    }
    return data, {"listings_snapshot": when.isoformat() if when else None}
