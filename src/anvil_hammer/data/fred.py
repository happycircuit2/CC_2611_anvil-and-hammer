"""FRED 어댑터 — `config/hammer_rules.yaml` 의 `source: fred` 지표 (사양서 §3.1, §5.2).

1순위 `fred` (API, 쿼리 `api_key`, env `FRED_API_KEY`):
  GET https://api.stlouisfed.org/fred/series/observations
      ?series_id=..&api_key=..&file_type=json&observation_start=..&observation_end=asof
      &realtime_start=asof&realtime_end=asof
  `realtime_start=realtime_end=asof` 로 **asof 시점에 공개돼 있던 빈티지(ALFRED)** 를 받는다 → 시점 정합성.
  응답 `{"observations": [{"date": "2026-10-01", "value": "3.64"}, ...]}`, 결측은 ".".
  (https://fred.stlouisfed.org/docs/api/fred/series_observations.html, 2026-11-30 실제 호출로 확인)
2순위 `fred_csv` (키 불필요): https://fred.stlouisfed.org/graph/fredgraph.csv?id=..&cosd=..&coed=..
  열 `observation_date,{id}` — 빈티지가 아닌 **현재 값**이므로 provenance 에 남긴다.

월별 자료는 기간 말일로 날짜를 맞춘다 (FRED 는 기간 첫날로 표기). `*_yoy` 지표는 전년동월대비 %.
"""

from __future__ import annotations

import io
import json
from datetime import date
from typing import Any

import pandas as pd

from anvil_hammer.data import macro_utils as mu
from anvil_hammer.data.base import DataSource
from anvil_hammer.data.common import SourceEnv, add_note, raw_cached, to_number, years_before
from anvil_hammer.data.schemas import MACRO
from anvil_hammer.errors import DataSourceError

FRED_API = "https://api.stlouisfed.org/fred/series/observations"
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"

#: FRED 시리즈 → (주기, 단위). 표에 없으면 날짜 모양으로 주기를 추정한다.
FRED_META: dict[str, tuple[str, str]] = {
    "FEDFUNDS": ("M", "%"),
    "DTWEXBGS": ("D", "index"),
    "PCOPPUSDM": ("M", "USD/t"),
    "CPIAUCSL": ("M", "index"),
    "DCOILWTICO": ("D", "USD/bbl"),
}


def _freq(code: str, dates: pd.Series) -> str:
    if code in FRED_META:
        return FRED_META[code][0]
    return "M" if (pd.to_datetime(dates).dt.day == 1).all() else "D"


def _transform_for(series_id: str) -> str:
    return "yoy" if series_id.endswith("_yoy") else "level"


def _to_frame(
    series_id: str, code: str, dates: pd.Series, values: pd.Series, source: str, asof: date
) -> pd.DataFrame:
    freq = _freq(code, dates)
    idx = mu.period_end(pd.to_datetime(dates), freq)
    s = pd.Series(to_number(values).to_numpy(), index=pd.DatetimeIndex(idx))
    s = s[~s.index.duplicated(keep="last")].sort_index()
    how = _transform_for(series_id)
    s = mu.transform(s, how, freq)
    unit = "%" if how == "yoy" else FRED_META.get(code, ("", ""))[1]
    return mu.series_frame(s, series_id, source, unit, asof)


class _FredBase(DataSource):
    dataset = "macro"
    schema = MACRO
    #: 결과 전체에 붙일 메모 (예: 빈티지 아님)
    note: str | None = None

    def __init__(self, env: SourceEnv):
        self.env = env

    def _one(self, series_id: str, code: str, start: date, asof: date) -> pd.DataFrame:
        raise NotImplementedError

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        defs: dict[str, str | None] = params.get("defs") or {}
        if not defs:
            raise DataSourceError(self.name, "요청한 FRED 지표가 없음")
        start = years_before(asof, self.env.fetch.macro_history_years + 1)
        parts, failed = [], []
        for sid in sorted(defs):
            code = defs[sid]
            if not code:
                failed.append(f"{sid}: series 코드 없음")
                continue
            try:
                parts.append(self._one(sid, code, start, asof))
            except DataSourceError as exc:
                failed.append(f"{sid}: {exc.reason}")
            except (KeyError, ValueError, TypeError) as exc:
                failed.append(f"{sid}: 형식 오류 {type(exc).__name__}: {exc}")
        if not parts:
            raise DataSourceError(self.name, "모든 지표 실패: " + "; ".join(failed))
        df = mu.frame(r for p in parts for r in p.itertuples(index=False, name=None))
        if self.note:
            add_note(df, self.note)
        for f in failed:
            add_note(df, f)
        df.attrs["missing_series"] = sorted(f.split(":")[0] for f in failed)
        return df


class FredMacro(_FredBase):
    name = "fred"

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        self._key = self.env.api_key("fred")  # 없으면 MissingCredentialError → fred_csv 로
        return super()._fetch(asof, **params)

    def _one(self, series_id: str, code: str, start: date, asof: date) -> pd.DataFrame:
        key = self._key
        client = self.env.client("fred", secrets=[key])
        params = {
            "series_id": code,
            "api_key": key,
            "file_type": "json",
            "observation_start": start.isoformat(),
            "observation_end": asof.isoformat(),
            "realtime_start": asof.isoformat(),
            "realtime_end": asof.isoformat(),
        }

        def call() -> bytes:
            obj, raw = client.get_json(FRED_API, params=params, label=f"{code} observations")
            if not isinstance(obj, dict) or "observations" not in obj:
                raise DataSourceError(self.name, f"{code}: observations 없음")
            return raw

        obj = json.loads(raw_cached(self.env, self.name, asof, f"{code}.json", call))
        obs = pd.DataFrame(obj["observations"])
        if obs.empty:
            raise DataSourceError(self.name, f"{code}: 관측치 없음")
        return _to_frame(series_id, code, obs["date"], obs["value"], self.name, asof)


class FredCsvMacro(_FredBase):
    name = "fred_csv"
    note = "fredgraph.csv 는 빈티지가 아닌 현재 값 (시점 정합성 약함)"

    def _one(self, series_id: str, code: str, start: date, asof: date) -> pd.DataFrame:
        client = self.env.client("fred_csv")
        params = {"id": code, "cosd": start.isoformat(), "coed": asof.isoformat()}

        def call() -> bytes:
            resp = client.get(FRED_CSV, params=params, label=f"{code} csv")
            if (
                not resp.content.startswith(b"observation_date")
                and b"DATE" not in resp.content[:20]
            ):
                raise DataSourceError(self.name, f"{code}: CSV 형식 아님")
            return resp.content

        raw = pd.read_csv(
            io.BytesIO(raw_cached(self.env, self.name, asof, f"{code}.csv", call)), dtype=str
        )
        date_col = "observation_date" if "observation_date" in raw.columns else "DATE"
        if code not in raw.columns:
            raise DataSourceError(self.name, f"{code}: 값 열 없음")
        return _to_frame(series_id, code, raw[date_col], raw[code], self.name, asof)
