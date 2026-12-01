"""KRX 어댑터 — KRX Open API(합성 응답, 개발 명세서 필드 기준), FDR 캐시, 네이버, pykrx(가짜 모듈)."""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from anvil_hammer.data import krx
from anvil_hammer.data.base import FallbackChain
from anvil_hammer.data.schemas import LISTINGS, validate
from anvil_hammer.errors import DataSourceError, MissingCredentialError
from fakes import (
    FakeResponse,
    FakeSession,
    all_raw_names,
    fixture_bytes,
    fixture_json,
    make_env,
    ok,
)

ASOF = date(2026, 11, 30)  # 월요일 — 당일 자료는 다음 날 제공되므로 빈 응답
KEY = "KrxTestKey0123456789"
TRADING = {"20261127": 1.0, "20261126": 0.5, "20251128": 0.8}  # 날짜 → 거래대금 배율


def krx_handler(url, params, headers):
    name = url.rsplit("/", 1)[-1]
    if "isu_base_info" in name:
        return ok(fixture_json(f"krx/{name}.json"))
    bas = params["basDd"]
    if bas not in TRADING:
        return ok({"OutBlock_1": []})
    obj = fixture_json(f"krx/{name}.json")
    for r in obj["OutBlock_1"]:
        r["BAS_DD"] = bas
        if "ACC_TRDVAL" in r:
            r["ACC_TRDVAL"] = str(int(float(r["ACC_TRDVAL"]) * TRADING[bas]))
    return ok(obj)


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv("KRX_API_KEY", KEY)


@pytest.fixture
def session():
    return FakeSession([("data-dbg.krx.co.kr", krx_handler)])


def test_prices_from_open_api(tmp_path, session, keyed):
    env = make_env(tmp_path, session)
    df = krx.KrxOpenApiPrices(env).fetch(ASOF)
    assert sorted(df["date"].dt.strftime("%Y%m%d").unique()) == ["20251128", "20261126", "20261127"]
    assert df.loc[df["is_anchor"], "date"].dt.strftime("%Y%m%d").unique().tolist() == ["20251128"]
    row = df[(df["ticker"] == "000010") & (df["date"] == "2026-11-27")].iloc[0]
    assert (
        row["close"] == 178500 and row["mktcap"] == 1043560731528000 and row["shares"] == 5846278608
    )
    assert set(df["market"]) == {"KOSPI", "KOSDAQ"}
    assert any("기준일 2026-11-30 자료 없음" in n for n in df.attrs["notes"])
    # 인증키는 헤더로만, 파라미터·raw 파일에는 없다
    assert all(c["headers"].get("AUTH_KEY") == KEY for c in session.calls)
    assert all(KEY not in json.dumps(c["params"]) for c in session.calls)
    raw_root = tmp_path / "raw"
    assert all(KEY not in n for n in all_raw_names(raw_root))
    assert all(KEY.encode() not in p.read_bytes() for p in raw_root.rglob("*.json"))


def test_raw_cache_makes_rerun_offline_and_deterministic(tmp_path, session, keyed):
    first = krx.KrxOpenApiPrices(make_env(tmp_path, session)).fetch(ASOF)
    dead = FakeSession([("", DataSourceError("x", "down"))])
    second = krx.KrxOpenApiPrices(make_env(tmp_path, dead)).fetch(ASOF)
    pd.testing.assert_frame_equal(first, second)
    assert dead.calls == []


def test_missing_key_falls_back_to_fdr_cache(tmp_path, session):
    def fdr(url, params, headers):
        if url.endswith("/krx/2026-11-27.csv"):
            return FakeResponse(200, fixture_bytes("fdr/krx_2026-11-27.csv"))
        return FakeResponse(404, b"404: Not Found")

    session.add("raw.githubusercontent.com", fdr)
    env = make_env(tmp_path, session)
    res = FallbackChain("prices", [krx.KrxOpenApiPrices(env), krx.FdrCachePrices(env)]).fetch(ASOF)
    assert res.source == "fdr_cache" and res.used_fallback
    assert "MissingCredentialError" in res.provenance[0].reason
    assert set(res.data["ticker"]) == {"000010", "000020", "000030"}  # 코넥스 제외
    notes = " ".join(res.data.attrs["notes"])
    assert "1/2일만" in notes and "기준점 없음" in notes


def test_unauthorized_key_is_source_error(tmp_path, keyed):
    s = FakeSession(
        [("data-dbg.krx.co.kr", FakeResponse(401, fixture_bytes("krx/unauthorized.json")))]
    )
    with pytest.raises(DataSourceError, match="HTTP 401"):
        krx.KrxOpenApiPrices(make_env(tmp_path, s)).fetch(ASOF)


def test_schema_violation_falls_back(tmp_path, keyed):
    def dup(url, params, headers):
        obj = krx_handler(url, params, headers).json()
        obj["OutBlock_1"] = obj["OutBlock_1"] * 2  # 기본키 중복 → SchemaError
        return ok(obj)

    class Stub(krx.KrxOpenApiPrices):
        name = "stub"

        def _fetch(self, asof, **params):
            return pd.DataFrame(
                {
                    "date": pd.to_datetime([asof]),
                    "ticker": ["000010"],
                    "close": [1.0],
                    "volume": [1.0],
                    "value": [1.0],
                    "mktcap": [1.0],
                    "shares": [1.0],
                }
            )

    env = make_env(tmp_path, FakeSession([("data-dbg.krx.co.kr", dup)]))
    res = FallbackChain("prices", [krx.KrxOpenApiPrices(env), Stub(env)]).fetch(ASOF)
    assert res.source == "stub" and "SchemaError" in res.provenance[0].reason


def test_listings_flags(tmp_path, session, keyed):
    df = krx.KrxOpenApiListings(make_env(tmp_path, session)).fetch(ASOF)
    validate(df, LISTINGS)
    by = df.set_index("ticker")
    assert by.loc["000040", "is_spac"] and not by.loc["000010", "is_spac"]
    assert by.loc["000050", "is_reit"]
    assert by.loc["000060", "is_managed"]
    assert by.loc["000030", "is_halted"] and not by.loc["000010", "is_halted"]
    assert by.loc["000015", "stock_kind"] == "구형우선주"
    assert by.loc["000010", "list_date"] == pd.Timestamp("1975-06-11")
    assert df["industry"].isna().all()
    assert any("업종" in n for n in df.attrs["notes"])


def test_etp_master(tmp_path, session, keyed):
    df = krx.KrxOpenApiEtp(make_env(tmp_path, session)).fetch(ASOF).set_index("ticker")
    assert df.loc["900110", "leverage"] == -2
    assert df.loc["900100", "leverage"] == 1 and pd.isna(df.loc["900100", "currency_hedged"])
    assert df.loc["900120", "currency_hedged"]
    assert df.loc["900200", "type"] == "ETN" and df.loc["900200", "leverage"] == 2
    assert df.loc["900200", "issuer"] == "샘플"
    assert df.loc["900200", "tracking_gap"] == pytest.approx(12000 / 11880 - 1)
    assert df.loc["900100", "aum"] == 21245100000000
    assert df.loc["900100", "avg_value_20d"] == pytest.approx(1413991000000 * 0.75)  # 2일 평균
    assert np.isnan(df.loc["900100", "expense_ratio"])


def test_index_and_etf_share_macro(tmp_path, session, keyed):
    env = make_env(tmp_path, session)
    df = krx.KrxOpenApiIndexMacro(env).fetch(ASOF, series=["kospi", "kospi_200dma_gap", "vkospi"])
    got = df.groupby("series_id")["value"].last()
    assert got["kospi"] == pytest.approx(4915.68) and got["vkospi"] == pytest.approx(24.31)
    assert "kospi_200dma_gap" not in got  # 200일이 차지 않으면 값 없음
    share = krx.KrxOpenApiEtfShareMacro(env).fetch(ASOF, series=["leveraged_etf_value_share"])
    expected = 900000000000 / (1413991000000 + 900000000000 + 10000000000) * 100
    assert share["value"].iloc[-1] == pytest.approx(expected)


def test_dma_gap():
    s = pd.Series(np.arange(1.0, 301.0), index=pd.date_range("2026-01-01", periods=300))
    gap = krx.dma_gap(s)
    assert gap.iloc[:199].isna().all()
    assert gap.iloc[-1] == pytest.approx((300 / np.mean(np.arange(101.0, 301.0)) - 1) * 100)


@pytest.mark.parametrize(
    ("name", "lev"),
    [
        ("KODEX 200", 1),
        ("KODEX 레버리지", 2),
        ("KODEX 인버스", -1),
        ("KODEX 200선물인버스2X", -2),
        ("TIGER 미국나스닥100레버리지(합성)", 2),
        ("신한 인버스 2X WTI원유 선물 ETN", -2),
    ],
)
def test_parse_leverage(name, lev):
    assert krx.parse_leverage(name) == lev


def test_listings_from_fdr_cache(tmp_path):
    def fdr(url, params, headers):
        if url.endswith("/krx/2026-11-27.csv"):
            return FakeResponse(200, fixture_bytes("fdr/krx_2026-11-27.csv"))
        return fdr_desc_handler(url, params, headers)

    df = krx.FdrCacheListings(make_env(tmp_path, FakeSession([("githubusercontent", fdr)]))).fetch(
        ASOF
    )
    by = df.set_index("ticker")
    assert by.loc["000010", "industry"] == "통신 및 방송 장비 제조업"
    assert by.loc["000030", "is_halted"]
    assert "000070" not in by.index  # KONEX 제외


def fdr_desc_handler(url, params, headers):
    if url.endswith("/desc/2026-11-27.csv"):
        return FakeResponse(200, fixture_bytes("fdr/desc_2026-11-27.csv"))
    return FakeResponse(404)


def test_open_api_listings_industry_from_fdr_desc(tmp_path, session, keyed):
    """Open API 에는 업종이 없어 같은 거래일(기준정보일)의 FDR desc 파일로 industry 를 채운다."""
    session.add("raw.githubusercontent.com", fdr_desc_handler)
    df = krx.KrxOpenApiListings(make_env(tmp_path, session)).fetch(ASOF)
    validate(df, LISTINGS)
    by = df.set_index("ticker")
    assert by.loc["000010", "industry"] == "통신 및 방송 장비 제조업"
    assert by.loc["000020", "industry"] == "기초 의약물질 제조업"
    assert by.loc["000030", "industry"] == "은행 및 저축기관"
    assert pd.isna(by.loc["000060", "industry"])  # desc 의 Industry 가 빈 칸
    assert pd.isna(by.loc["000015", "industry"])  # 우선주는 desc 에 없음
    assert "000099" not in by.index  # desc 에만 있는 코드는 행을 만들지 않는다
    fdr_urls = [c["url"] for c in session.calls if "githubusercontent" in c["url"]]
    assert fdr_urls == [f"{krx.FDR_CACHE_BASE}/desc/2026-11-27.csv"]
    assert (
        "업종(industry)은 FDR 캐시 desc(2026-11-27) Industry 열로 보강 (3/7종목)"
        in df.attrs["notes"]
    )
    # 재실행은 raw 만 읽어 같은 결과 (FDR·KRX 모두 네트워크 없음)
    dead = FakeSession()
    again = krx.KrxOpenApiListings(make_env(tmp_path, dead)).fetch(ASOF)
    pd.testing.assert_frame_equal(df, again)
    assert dead.calls == []


@pytest.mark.parametrize(
    "fdr_route, expected",
    [
        (None, "접근 실패"),  # 경로 없음 → ConnectionError → DataSourceError
        (FakeResponse(404), "파일 없음"),
        (FakeResponse(200, b"Code,Name\n000010,x\n"), "형식 오류"),  # Industry 열 없음
    ],
)
def test_open_api_listings_survive_fdr_failure(tmp_path, session, keyed, fdr_route, expected):
    """FDR 에 닿지 못해도 KRX 원천은 실패하지 않는다 — industry 결측 + 메모."""
    if fdr_route is not None:
        session.add("raw.githubusercontent.com", fdr_route)
    df = krx.KrxOpenApiListings(make_env(tmp_path, session)).fetch(ASOF)
    validate(df, LISTINGS)
    assert df["industry"].isna().all() and len(df) == 7
    notes = [n for n in df.attrs["notes"] if n.startswith("업종(industry)")]
    assert len(notes) == 1 and "desc(2026-11-27)" in notes[0] and expected in notes[0]


def test_naver_snapshot_only_for_recent_asof(tmp_path):
    s = FakeSession([("finance.naver.com", ok(fixture_bytes("naver/etfItemList.json")))])
    env = make_env(tmp_path, s, today=lambda: date(2026, 12, 2))
    df = krx.NaverEtfSnapshot(env).fetch(ASOF).set_index("ticker")
    assert df.loc["901100", "leverage"] == -2
    assert df.loc["900100", "aum"] == 212451 * 1e8
    # 같은 asof 의 raw 가 있으면 실행 날짜와 무관하게 재사용 (결정성)
    later = make_env(tmp_path, s, today=lambda: date(2027, 3, 1))
    pd.testing.assert_frame_equal(krx.NaverEtfSnapshot(later).fetch(ASOF), df.reset_index())
    # raw 가 없고 기준일이 오래됐으면 현재 스냅샷을 쓰지 않는다
    fresh = make_env(tmp_path / "other", s, today=lambda: date(2027, 3, 1))
    with pytest.raises(DataSourceError, match="스냅샷") as ei:
        krx.NaverEtfSnapshot(fresh).fetch(ASOF)
    assert "일 차" not in str(ei.value)


# --------------------------------------------------------------------------- 선택 의존성 (가짜 모듈)
def _importer(**modules):
    def imp(name):
        if name in modules:
            return modules[name]
        raise ImportError(name, name=name)

    return imp


def test_optional_dependency_missing_is_source_error(tmp_path):
    env = make_env(tmp_path, FakeSession(), importer=_importer())
    with pytest.raises(DataSourceError, match="미설치"):
        krx.PykrxPrices(env).fetch(ASOF)
    with pytest.raises(DataSourceError, match="미설치"):
        krx.FdrIndexMacro(env).fetch(ASOF, series=["kospi"])


def test_pykrx_empty_response_is_source_error(tmp_path):
    stock = SimpleNamespace(get_market_cap=lambda *a, **k: pd.DataFrame())
    env = make_env(tmp_path, FakeSession(), importer=_importer(**{"pykrx.stock": stock}))
    with pytest.raises(DataSourceError, match="KRX 로그인"):
        krx.PykrxPrices(env).fetch(ASOF)


def test_pykrx_flows_and_valuation(tmp_path):
    days = pd.bdate_range("2026-09-01", "2026-11-27")
    flows = pd.DataFrame({"개인": 10.0, "외국인합계": -5.0, "기관합계": -5.0}, index=days)
    idx = pd.DataFrame({"거래대금": 1000.0}, index=days)
    fund = pd.DataFrame({"PER": 15.0, "PBR": 1.1}, index=days)
    stock = SimpleNamespace(
        get_market_trading_value_by_date=lambda *a, **k: flows,
        get_index_ohlcv=lambda *a, **k: idx,
        get_index_fundamental=lambda *a, **k: fund,
    )
    env = make_env(tmp_path, FakeSession(), importer=_importer(**{"pykrx.stock": stock}))
    f = (
        krx.PykrxFlowsMacro(env)
        .fetch(ASOF, series=list(krx.KRX_FLOW_SERIES))
        .groupby("series_id")["value"]
        .last()
    )
    assert f["foreign_net_buy_20d"] == -100.0
    assert f["retail_net_buy_concentration"] == pytest.approx(1.0)  # 200 / 20000 * 100
    v = (
        krx.PykrxValuationMacro(env)
        .fetch(ASOF, series=list(krx.KRX_VALUATION_SERIES))
        .groupby("series_id")["value"]
        .last()
    )
    assert (v["kospi_per"], v["kospi_pbr"]) == (15.0, 1.1)


def test_fdr_index_macro(tmp_path):
    days = pd.bdate_range("2025-06-02", "2026-11-30")
    ks11 = pd.DataFrame({"Close": np.linspace(2500, 5000, len(days))}, index=days)
    fdr = SimpleNamespace(DataReader=lambda code, start, end: ks11)
    env = make_env(tmp_path, FakeSession(), importer=_importer(FinanceDataReader=fdr))
    df = krx.FdrIndexMacro(env).fetch(ASOF, series=["kospi", "kospi_200dma_gap", "vkospi"])
    assert set(df["series_id"]) == {"kospi", "kospi_200dma_gap"}
    assert df["date"].max() <= pd.Timestamp(ASOF)


def test_missing_credential_raised_before_any_call(tmp_path, session):
    with pytest.raises(MissingCredentialError, match="KRX_API_KEY"):
        krx.KrxOpenApiEtp(make_env(tmp_path, session)).fetch(ASOF)
    assert session.calls == []


def test_recent_empty_day_is_not_cached(tmp_path, session, keyed):
    """asof 당일 자료가 아직 공표 전(빈 응답)이면 저장하지 않아, 공표 후 재실행이 그날을 쓴다."""
    env = make_env(tmp_path, session, today=lambda: ASOF)
    krx.KrxOpenApiPrices(env).fetch(ASOF)
    names = all_raw_names(tmp_path / "raw")
    assert not any(n.endswith("stk_bydd_trd_20261130.json") for n in names)
    assert any(n.endswith("stk_bydd_trd_20261127.json") for n in names)


def test_replay_from_raw_without_key(tmp_path, session, keyed, monkeypatch):
    first = krx.KrxOpenApiEtp(make_env(tmp_path, session)).fetch(ASOF)
    monkeypatch.delenv("KRX_API_KEY")
    dead = FakeSession()
    again = krx.KrxOpenApiEtp(make_env(tmp_path, dead)).fetch(ASOF)
    pd.testing.assert_frame_equal(first, again)
    assert dead.calls == []


def test_kosdaq_global_is_normalized(tmp_path, keyed):
    def handler(url, params, headers):
        obj = krx_handler(url, params, headers).json()
        for r in obj["OutBlock_1"]:
            if "000020" in (r.get("ISU_CD"), r.get("ISU_SRT_CD")):
                r["MKT_NM"] = r["MKT_TP_NM"] = "KOSDAQ GLOBAL"
        return ok(obj)

    env = make_env(tmp_path, FakeSession([("data-dbg", handler)]))
    lst = krx.KrxOpenApiListings(env).fetch(ASOF).set_index("ticker")
    assert lst.loc["000020", "market"] == "KOSDAQ"
    assert lst.loc["000020", "market_segment"] == "KOSDAQ GLOBAL"
    px = krx.KrxOpenApiPrices(env).fetch(ASOF)
    assert set(px.loc[px["ticker"] == "000020", "market"]) == {"KOSDAQ"}


def test_listings_use_last_trading_day_for_base_info(tmp_path, session, keyed):
    env = make_env(tmp_path, session)
    krx.KrxOpenApiListings(env).fetch(date(2026, 11, 29))  # 일요일
    days = {c["params"]["basDd"] for c in session.calls if "isu_base_info" in c["url"]}
    assert days == {"20261127"}


def test_vkospi_failure_keeps_kospi_series(tmp_path, keyed):
    """파생상품지수 서비스가 미승인(401)이어도 KOSPI·200일선 시리즈는 유지한다 (실제 응답: Unauthorized API Call)."""

    def handler(url, params, headers):
        if url.endswith("drvprod_dd_trd"):
            return FakeResponse(401, b'{"respMsg":"Unauthorized API Call","respCode":"401"}')
        return krx_handler(url, params, headers)

    env = make_env(tmp_path, FakeSession([("data-dbg", handler)]))
    df = krx.KrxOpenApiIndexMacro(env).fetch(ASOF, series=["kospi", "vkospi"])
    assert set(df["series_id"]) == {"kospi"}
    assert any("vkospi" in n and "Unauthorized API Call" in n for n in df.attrs["notes"])


def test_anchor_inside_lookback_window_is_not_duplicated(tmp_path, session, keyed):
    """기준점(1년 전)이 최근 조회 창 안에 들면 행을 다시 붙이지 않는다 (기본키 중복 → SchemaError 방지)."""
    from anvil_hammer.config import FetchConfig

    env = make_env(
        tmp_path, session, fetch=FetchConfig(price_lookback_days=3, price_anchor_years=1)
    )
    df = krx.KrxOpenApiPrices(env).fetch(date(2026, 11, 28))  # 1년 전 = 2025-11-28 은 창 밖
    assert df.loc[df["anchor_years"] == 1, "date"].unique().tolist() == [pd.Timestamp("2025-11-28")]
    df2 = krx.KrxOpenApiPrices(env).fetch(date(2026, 11, 28), lookback=600)  # 창이 기준점을 포함
    assert not df2.duplicated(["date", "ticker"]).any()
    anchor_rows = df2[df2["anchor_years"] == 1]
    assert set(anchor_rows["date"]) == {pd.Timestamp("2025-11-28")}
    assert not anchor_rows["is_anchor"].any()  # 창 안의 행으로 남는다


def test_pykrx_login_failure_at_import_is_source_error(tmp_path):
    """pykrx 는 import 시점에 로그인한다 — 응답이 깨져 import 가 다른 예외로 실패해도 다음 원천으로 넘어간다."""

    def boom(name):
        raise ValueError("Expecting value: line 13 column 1")

    env = make_env(tmp_path, FakeSession(), importer=boom)
    with pytest.raises(DataSourceError, match="불러오기 실패 \\(ValueError\\)") as ei:
        krx.PykrxPrices(env).fetch(ASOF)
    assert "Expecting" not in str(ei.value)


def test_pykrx_login_prints_are_hidden(tmp_path, capsys, caplog):
    """pykrx 는 import·재로그인 때 로그인 ID 를 print 한다 — 표준출력·로그 어디에도 남지 않아야 한다."""
    days = pd.bdate_range("2026-09-01", "2026-11-27")
    fund = pd.DataFrame({"PER": 15.0, "PBR": 1.1}, index=days)

    def get_index_fundamental(*a, **k):
        print("KRX 세션 만료, 재로그인 시도...")
        print("  로그인 ID: secret-user-id")
        return fund

    def imp(name):
        print("KRX 로그인 시도...")
        print("  로그인 ID: secret-user-id")
        return SimpleNamespace(get_index_fundamental=get_index_fundamental)

    env = make_env(tmp_path, FakeSession(), importer=imp)
    with caplog.at_level("DEBUG"):
        krx.PykrxValuationMacro(env).fetch(ASOF, series=list(krx.KRX_VALUATION_SERIES))
    assert "secret-user-id" not in capsys.readouterr().out
    assert "secret-user-id" not in caplog.text


def test_pykrx_login_failure_print_becomes_warning_without_content(tmp_path, capsys, caplog):
    def imp(name):
        print("  로그인 ID: secret-user-id")
        print("KRX 로그인 실패: 자격 증명을 확인하세요.")
        return SimpleNamespace(get_market_cap=lambda *a, **k: pd.DataFrame())

    env = make_env(tmp_path, FakeSession(), importer=imp)
    with caplog.at_level("WARNING"), pytest.raises(DataSourceError):
        krx.PykrxPrices(env).fetch(ASOF)
    assert "secret-user-id" not in capsys.readouterr().out
    assert "실패 신호" in caplog.text and "secret-user-id" not in caplog.text
