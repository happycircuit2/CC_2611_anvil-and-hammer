"""보유 내역 CSV (`settings.paths.holdings`, 사양서 §4.7) — 형식은 docs/holdings.md.

필수 열은 `ticker` 하나. 선택 열 `name`(표시용), `thesis_id`(이 보유가 표현하는 망치 가설 id —
ETF/ETN 보유를 가설 반증·손절 경고와 연결), `note`. 그 밖 열은 무시한다.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from anvil_hammer.errors import ConfigError

OPTIONAL = ("name", "thesis_id", "note")


def read_holdings_table(path: Path) -> pd.DataFrame:
    """ticker(6자리)·name·thesis_id·note 열의 표 (ticker 중복 제거·정렬, 선택 열이 없으면 빈 문자열)."""
    try:
        df = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise ConfigError(f"보유 내역 파일 없음: {path}") from exc
    except (ValueError, pd.errors.ParserError) as exc:
        raise ConfigError(f"보유 내역 CSV 파싱 실패: {path}: {exc}") from exc
    if "ticker" not in df.columns:
        raise ConfigError(f"보유 내역 CSV 에 ticker 열이 없음: {path}")
    for c in OPTIONAL:
        if c not in df.columns:
            df[c] = ""
    out = df[["ticker", *OPTIONAL]].copy()
    out = out[out["ticker"].notna() & (out["ticker"].astype(str).str.strip() != "")]
    out["ticker"] = out["ticker"].astype(str).str.strip().str.zfill(6)
    for c in OPTIONAL:
        out[c] = out[c].fillna("").astype(str).str.strip()
    out = out.drop_duplicates("ticker", keep="first")
    return out.sort_values("ticker", kind="mergesort").reset_index(drop=True)
