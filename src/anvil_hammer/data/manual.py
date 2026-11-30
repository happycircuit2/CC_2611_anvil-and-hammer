"""수동 CSV 어댑터 — `data/manual/{지표 id}.csv` (사양서 §3.1, docs/data_sources.md).

금융투자협회 FreeSIS(신용융자잔고·투자자예탁금)는 클라우드 컨테이너에서 접속되지 않아 사용자가
내려받은 값을 CSV 로 둔다. 형식(UTF-8, 머리글 필수):

    date,value[,unit]
    2026-10-31,0.82,%

- 파일 이름(확장자 제외)이 series_id 가 된다 (예: `margin_debt_to_mktcap.csv`).
- `date` 는 YYYY-MM-DD, `value` 는 숫자. asof 이후 행은 버린다(시점 정합성).
- 형식이 틀린 파일은 그 지표만 실패로 기록하고 나머지는 계속 읽는다.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from anvil_hammer.data import macro_utils as mu
from anvil_hammer.data.base import DataSource
from anvil_hammer.data.common import SourceEnv, add_note
from anvil_hammer.data.schemas import MACRO
from anvil_hammer.errors import DataSourceError


def read_manual_csv(path: Any, series_id: str, asof: date) -> pd.DataFrame:
    try:
        raw = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        raise DataSourceError("manual", f"{series_id}: CSV 읽기 실패 {exc}") from None
    cols = {c.strip().lower(): c for c in raw.columns}
    if not {"date", "value"} <= set(cols):
        raise DataSourceError(
            "manual", f"{series_id}: date,value 열이 필요 (현재 {list(raw.columns)})"
        )
    dates = pd.to_datetime(raw[cols["date"]].str.strip(), format="%Y-%m-%d", errors="coerce")
    values = pd.to_numeric(raw[cols["value"]].str.replace(",", "").str.strip(), errors="coerce")
    bad = int((dates.isna() | (values.isna() & raw[cols["value"]].notna())).sum())
    if bad:
        raise DataSourceError("manual", f"{series_id}: 날짜·값을 읽을 수 없는 행 {bad}개")
    if dates.duplicated().any():
        raise DataSourceError("manual", f"{series_id}: 날짜 중복")
    unit = ""
    if "unit" in cols:
        units = raw[cols["unit"]].dropna().str.strip().unique()
        unit = str(units[0]) if len(units) else ""
    s = pd.Series(values.to_numpy(), index=pd.DatetimeIndex(dates)).sort_index()
    return mu.series_frame(s, series_id, "manual", unit, asof)


class ManualCsvMacro(DataSource):
    name = "manual"
    dataset = "macro"
    schema = MACRO

    def __init__(self, env: SourceEnv):
        self.env = env

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        folder = self.env.manual_dir
        if folder is None or not folder.is_dir():
            raise DataSourceError(self.name, f"수동 CSV 폴더 없음 ({folder})")
        wanted = params.get("series")
        files = {p.stem: p for p in sorted(folder.glob("*.csv"))}
        targets = sorted(wanted) if wanted is not None else sorted(files)
        parts, failed = [], []
        for sid in targets:
            if sid not in files:
                failed.append(f"{sid}: 파일 없음 ({sid}.csv)")
                continue
            try:
                parts.append(read_manual_csv(files[sid], sid, asof))
            except DataSourceError as exc:
                failed.append(exc.reason)
        if not parts:
            raise DataSourceError(self.name, "읽은 지표 없음: " + "; ".join(failed))
        df = mu.frame(r for p in parts for r in p.itertuples(index=False, name=None))
        for f in failed:
            add_note(df, f)
        df.attrs["missing_series"] = sorted(f.split(":")[0] for f in failed)
        return df
