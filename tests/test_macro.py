"""매크로 어댑터 — ECOS(키가 URL 경로), FRED(빈티지·CSV 대체), 수동 CSV, 변환 도우미."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from anvil_hammer.data import ecos, fred, macro_utils
from anvil_hammer.data.base import FallbackChain
from anvil_hammer.data.manual import ManualCsvMacro
from anvil_hammer.errors import DataSourceError
from fakes import (
    FakeResponse,
    FakeSession,
    all_raw_names,
    fixture_bytes,
    fixture_json,
    make_env,
    ok,
)

ASOF = date(2026, 11, 30)
ECOS_KEY = "EcosTestKey0123456789"
FRED_KEY = "fredtestkey0123456789abcdef012345"


def ecos_handler(url, params, headers):
    parts = url.split("/api/StatisticSearch/")[1].split("/")
    key, stat = parts[0], parts[5]
    if key != ECOS_KEY:
        return ok(fixture_json("ecos/info100.json"))
    name = {
        "901Y009": "kr_cpi_M",
        "722Y001": "bok_base_rate_D",
        "151Y001": "household_credit_Q",
    }.get(stat, "info200")
    return ok(fixture_json(f"ecos/{name}.json"))


@pytest.fixture
def ecos_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ECOS_API_KEY", ECOS_KEY)
    s = FakeSession([("ecos.bok.or.kr", ecos_handler)])
    return make_env(tmp_path, s), s


def _cpi_level(period: str) -> float:
    rows = fixture_json("ecos/kr_cpi_M.json")["StatisticSearch"]["row"]
    return float(next(r["DATA_VALUE"] for r in rows if r["TIME"] == period))


def test_ecos_series_and_transforms(ecos_env, tmp_path):
    env, session = ecos_env
    wanted = ["kr_cpi_yoy", "bok_base_rate", "household_credit_yoy", "fx_reserves"]
    df = ecos.EcosMacro(env).fetch(ASOF, series=wanted)
    s = df.set_index(["series_id", "date"])["value"]
    expected = (_cpi_level("202610") / _cpi_level("202510") - 1) * 100
    assert s[("kr_cpi_yoy", pd.Timestamp("2026-10-31"))] == pytest.approx(expected)
    base_rows = fixture_json("ecos/bok_base_rate_D.json")["StatisticSearch"]["row"]
    last = base_rows[-1]
    assert s[("bok_base_rate", pd.Timestamp(last["TIME"]))] == float(last["DATA_VALUE"])
    hh = df[df["series_id"] == "household_credit_yoy"]
    assert hh["date"].dt.strftime("%m-%d").isin(["03-31", "06-30", "09-30", "12-31"]).all()
    assert "fx_reserves" in df.attrs["missing_series"]  # INFO-200 (자료 없음) 은 지표 단위 결측
    # 키는 URL 경로에만, raw 파일 이름에는 지표 id 만
    assert all(ECOS_KEY in c["url"] for c in session.calls)
    names = all_raw_names(tmp_path / "raw")
    assert "ecos/20261130/kr_cpi_yoy.json" in names
    assert all(ECOS_KEY not in n for n in names)


def test_ecos_invalid_key_aborts_with_masked_message(tmp_path, monkeypatch):
    monkeypatch.setenv("ECOS_API_KEY", "WrongKey000000000")
    s = FakeSession([("ecos.bok.or.kr", ecos_handler)])
    with pytest.raises(DataSourceError, match="INFO-100") as ei:
        ecos.EcosMacro(make_env(tmp_path, s)).fetch(ASOF, series=["kr_cpi_yoy", "ktb_3y"])
    assert "WrongKey000000000" not in str(ei.value)
    assert len(s.calls) == 1  # 키 오류면 나머지 지표는 부르지 않음


def test_ecos_series_override_from_config():
    spec = ecos.resolve("kr_cpi_yoy", "901Y009/M/0")
    assert (spec.stat_code, spec.cycle, spec.items, spec.transform) == (
        "901Y009",
        "M",
        ("0",),
        "yoy",
    )
    with pytest.raises(KeyError):
        ecos.resolve("unknown_series", None)


def test_ecos_mapping_covers_config(project):
    from anvil_hammer.config import load_config

    rules = load_config(project).hammer_rules
    ids = {d.id for block in rules.indicators.values() for d in block if d.source == "ecos"}
    assert ids <= set(ecos.ECOS_SERIES)


def test_fred_vintage_and_missing_values(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", FRED_KEY)
    s = FakeSession([("api.stlouisfed.org", ok(fixture_bytes("fred/CPIAUCSL.json")))])
    df = fred.FredMacro(make_env(tmp_path, s)).fetch(ASOF, defs={"us_cpi_yoy": "CPIAUCSL"})
    p = s.calls[0]["params"]
    assert p["realtime_start"] == p["realtime_end"] == "2026-11-30"  # asof 시점 빈티지
    assert p["api_key"] == FRED_KEY
    obs = {o["date"]: o["value"] for o in fixture_json("fred/CPIAUCSL.json")["observations"]}
    v = df.set_index("date")["value"]
    assert v[pd.Timestamp("2026-09-30")] == pytest.approx(
        (float(obs["2026-09-01"]) / float(obs["2025-09-01"]) - 1) * 100
    )
    assert obs["2025-10-01"] == "."
    assert pd.Timestamp("2026-10-31") not in v.index  # 전년 동월 결측 → YoY 계산 안 함
    assert all(FRED_KEY not in n for n in all_raw_names(tmp_path / "raw"))


def test_fred_falls_back_to_csv_without_key(tmp_path):
    s = FakeSession([("fredgraph.csv", FakeResponse(200, fixture_bytes("fred/FEDFUNDS.csv")))])
    env = make_env(tmp_path, s)
    chain = FallbackChain("macro", [fred.FredMacro(env), fred.FredCsvMacro(env)])
    res = chain.fetch(ASOF, defs={"fed_funds": "FEDFUNDS"})
    assert res.source == "fred_csv"
    assert res.data["date"].min() == pd.Timestamp("2026-01-31")  # 기간 말일
    assert any("빈티지" in n for n in res.data.attrs["notes"])


def test_fred_partial_failure_is_noted(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", FRED_KEY)

    def handler(url, params, headers):
        if params["series_id"] == "CPIAUCSL":
            return ok(fixture_bytes("fred/CPIAUCSL.json"))
        return FakeResponse(400, b'{"error_message":"Bad Request. series does not exist."}')

    s = FakeSession([("api.stlouisfed.org", handler)])
    df = fred.FredMacro(make_env(tmp_path, s)).fetch(
        ASOF, defs={"us_cpi_yoy": "CPIAUCSL", "bogus": "NOPE"}
    )
    assert df.attrs["missing_series"] == ["bogus"]
    assert set(df["series_id"]) == {"us_cpi_yoy"}


def test_manual_csv(tmp_path):
    env = make_env(tmp_path, FakeSession())
    df = ManualCsvMacro(env).fetch(
        ASOF, series=["margin_debt_to_mktcap", "investor_deposits", "nothing"]
    )
    assert df["date"].max() == pd.Timestamp("2026-10-31")  # asof 이후 행은 버림
    assert df["unit"].unique().tolist() == ["%"]
    assert df.attrs["missing_series"] == ["investor_deposits", "nothing"]


def test_manual_missing_folder(tmp_path):
    env = make_env(tmp_path, FakeSession(), manual_dir=tmp_path / "none")
    with pytest.raises(DataSourceError, match="폴더 없음"):
        ManualCsvMacro(env).fetch(ASOF)


def test_transform_helpers():
    idx = pd.date_range("2024-01-31", periods=25, freq="ME")
    s = pd.Series(range(100, 125), index=idx, dtype="float64")
    yoy = macro_utils.transform(s, "yoy", "M")
    assert yoy.iloc[:12].isna().all() and yoy.iloc[12] == pytest.approx((112 / 100 - 1) * 100)
    s12 = macro_utils.transform(s, "sum12", "M")
    assert s12.iloc[11] == sum(range(100, 112))
    gap = s.drop(idx[5])
    assert pd.isna(
        macro_utils.transform(gap, "sum12", "M").loc[idx[12]]
    )  # 빈 달이 있으면 합계 안 냄
