from __future__ import annotations

import pandas as pd
import pytest

from anvil_hammer.data.schemas import CORP_ACTIONS, MACRO, PRICES, empty_frame, validate
from anvil_hammer.errors import SchemaError


def _prices(**overrides) -> pd.DataFrame:
    df = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-11-27", "2026-11-27"]),
            "ticker": ["005930", "000660"],
            "close": [70000.0, 180000.0],
            "volume": [1.0e7, 3.0e6],
            "value": [7.0e11, 5.4e11],
            "mktcap": [4.2e14, 1.3e14],
            "shares": [5.9e9, 7.2e8],
        }
    )
    for k, v in overrides.items():
        df[k] = v
    return df


def test_valid_prices():
    validate(_prices(), PRICES)


def test_extra_columns_allowed():
    validate(_prices(market=["KOSPI", "KOSPI"]), PRICES)


def test_missing_column():
    with pytest.raises(SchemaError, match="누락 컬럼"):
        validate(_prices().drop(columns=["mktcap"]), PRICES)


def test_duplicate_primary_key():
    with pytest.raises(SchemaError, match="기본키"):
        validate(_prices(ticker=["005930", "005930"]), PRICES)


def test_non_nullable_and_type():
    with pytest.raises(SchemaError) as ei:
        validate(_prices(ticker=["005930", None], close=["a", "b"]), PRICES)
    msg = str(ei.value)
    assert "결측 불가" in msg and "close" in msg


def test_allowed_values():
    df = pd.DataFrame(
        {
            "ticker": ["005930"],
            "date": pd.to_datetime(["2026-11-01"]),
            "type": ["merger"],
            "amount": [1.0],
            "shares": [1.0],
        }
    )
    with pytest.raises(SchemaError, match="허용되지 않은 값"):
        validate(df, CORP_ACTIONS)


def test_empty_frame_passes():
    validate(empty_frame(MACRO), MACRO)
