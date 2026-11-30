"""실제 외부 API 호출 테스트 — 기본 실행에서 제외: `pytest -m network` 로만 돌린다.

키가 없으면 해당 테스트는 건너뛴다. raw 파일은 임시 폴더에 저장한다.
"""

from __future__ import annotations

import os
from datetime import date

import pytest

from anvil_hammer.config import FetchConfig
from anvil_hammer.data import dart, ecos, fred, krx
from anvil_hammer.data.common import SourceEnv
from anvil_hammer.data.store import RawStore

pytestmark = pytest.mark.network
ASOF = date(2026, 10, 30)


def env(tmp_path, **kw) -> SourceEnv:
    return SourceEnv(raw=RawStore(tmp_path / "raw"), fetch=FetchConfig(**kw))


def need(name: str) -> None:
    if not os.environ.get(name):
        pytest.skip(f"{name} 없음")


def _no_key_in(tmp_path, name: str) -> None:
    key = os.environ[name]
    for p in (tmp_path / "raw").rglob("*"):
        assert key not in p.as_posix()
        if p.is_file():
            assert key.encode() not in p.read_bytes()


def test_ecos_live(tmp_path):
    need("ECOS_API_KEY")
    df = ecos.EcosMacro(env(tmp_path, macro_history_years=2)).fetch(
        ASOF, series=list(ecos.ECOS_SERIES)
    )
    assert set(df["series_id"]) == set(ecos.ECOS_SERIES), df.attrs.get("notes")
    _no_key_in(tmp_path, "ECOS_API_KEY")


def test_fred_live(tmp_path):
    need("FRED_API_KEY")
    defs = {
        "fed_funds": "FEDFUNDS",
        "us_cpi_yoy": "CPIAUCSL",
        "wti": "DCOILWTICO",
        "dxy": "DTWEXBGS",
        "copper": "PCOPPUSDM",
    }
    df = fred.FredMacro(env(tmp_path, macro_history_years=2)).fetch(ASOF, defs=defs)
    assert set(df["series_id"]) == set(defs), df.attrs.get("notes")
    _no_key_in(tmp_path, "FRED_API_KEY")


def test_fred_csv_live(tmp_path):
    df = fred.FredCsvMacro(env(tmp_path, macro_history_years=1)).fetch(
        ASOF, defs={"fed_funds": "FEDFUNDS"}
    )
    assert len(df) >= 10


def test_dart_live(tmp_path):
    need("DART_API_KEY")
    e = env(tmp_path, fundamentals_years=3, include_quarterly=True, corp_actions_lookback_months=1)
    fund = dart.DartFundamentals(e).fetch(ASOF, tickers=["005930", "000660"])
    assert set(fund["ticker"]) == {"005930", "000660"}
    assert fund["revenue"].notna().all()
    disc = dart.DartDisclosures(e).fetch(ASOF)
    assert len(disc) > 0
    _no_key_in(tmp_path, "DART_API_KEY")


def test_krx_openapi_live(tmp_path):
    need("KRX_API_KEY")
    df = krx.KrxOpenApiPrices(env(tmp_path, price_lookback_days=1, price_anchor_years=0)).fetch(
        ASOF
    )
    assert len(df) > 2000
    _no_key_in(tmp_path, "KRX_API_KEY")


def test_fdr_cache_live(tmp_path):
    df = krx.FdrCachePrices(env(tmp_path, price_lookback_days=1, price_anchor_years=0)).fetch(ASOF)
    assert len(df) > 2000


def test_krx_openapi_listings_etp_index_live(tmp_path):
    need("KRX_API_KEY")
    e = env(tmp_path, price_lookback_days=1, krx_index_lookback_days=1)
    lst = krx.KrxOpenApiListings(e).fetch(ASOF)
    assert set(lst["market"]) == {"KOSPI", "KOSDAQ"} and len(lst) > 2000
    etp = krx.KrxOpenApiEtp(e).fetch(ASOF)
    assert set(etp["type"]) == {"ETF", "ETN"}
    idx = krx.KrxOpenApiIndexMacro(e).fetch(ASOF, series=["kospi", "vkospi"])
    assert "kospi" in set(idx["series_id"])  # vkospi 는 파생상품지수 이용신청이 있어야 함
    _no_key_in(tmp_path, "KRX_API_KEY")
