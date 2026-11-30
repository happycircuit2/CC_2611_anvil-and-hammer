"""원천 응답 원본 저장(재현성)과 parquet 캐시 (사양서 §3.1).

- RawStore: `data/raw/{source}/{asof:%Y%m%d}/{name}` 에 원천 응답을 **원본 그대로** 저장한다.
- ParquetCache: 정규화된 DataFrame 을 `data/cache/{dataset}/{asof:%Y%m%d}.parquet` 로 저장한다.
  pyarrow 가 없으면 `ImportError` 를 그대로 올린다 (설치 의존성).
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

_SAFE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def _safe_part(part: str) -> str:
    if not _SAFE.match(part) or part in {".", ".."}:
        raise ValueError(f"경로 구성요소로 쓸 수 없는 이름: {part!r}")
    return part


class RawStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def dir_for(self, source: str, asof: date) -> Path:
        return self.root / _safe_part(source) / asof.strftime("%Y%m%d")

    def save_bytes(self, source: str, asof: date, name: str, payload: bytes) -> Path:
        path = self.dir_for(source, asof) / _safe_part(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def save_json(self, source: str, asof: date, name: str, obj: Any) -> Path:
        payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1).encode("utf-8")
        return self.save_bytes(source, asof, name, payload)

    def load_bytes(self, source: str, asof: date, name: str) -> bytes | None:
        path = self.dir_for(source, asof) / _safe_part(name)
        return path.read_bytes() if path.exists() else None


class ParquetCache:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def path_for(self, dataset: str, asof: date) -> Path:
        return self.root / _safe_part(dataset) / f"{asof:%Y%m%d}.parquet"

    def get(self, dataset: str, asof: date) -> pd.DataFrame | None:
        path = self.path_for(dataset, asof)
        return pd.read_parquet(path) if path.exists() else None

    def latest_before(self, dataset: str, asof: date) -> tuple[date, pd.DataFrame] | None:
        """asof 보다 이른 캐시 중 가장 최근 것 (이력형 데이터셋 병합·대체용)."""
        folder = self.root / _safe_part(dataset)
        if not folder.is_dir():
            return None
        found: list[date] = []
        for p in folder.glob("*.parquet"):
            try:
                d = date(int(p.stem[:4]), int(p.stem[4:6]), int(p.stem[6:8]))
            except ValueError:
                continue
            if d < asof:
                found.append(d)
        if not found:
            return None
        best = max(found)
        return best, pd.read_parquet(self.path_for(dataset, best))

    def put(self, dataset: str, asof: date, df: pd.DataFrame) -> Path:
        path = self.path_for(dataset, asof)
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path, index=False)
        return path
