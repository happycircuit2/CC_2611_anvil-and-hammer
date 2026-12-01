"""fetch 단계 통합 — 모든 원천을 녹화 응답으로 돌려 요약·캐시·결정성·키 비노출·이력 병합을 확인한다."""

from __future__ import annotations

import json
from datetime import date

import pandas as pd
import pytest

from anvil_hammer.cli import EXIT_CONFIG, EXIT_OK, main
from anvil_hammer.config import FetchConfig, load_config
from anvil_hammer.data import fetch as fetch_mod
from anvil_hammer.data.pit import point_in_time
from anvil_hammer.data.registry import macro_groups
from anvil_hammer.data.schemas import SCHEMAS, validate
from anvil_hammer.pipeline import build_context, snapshot_payload
from fakes import FakeSession, fixture_json, make_env, ok
from test_dart import KEY as DART_KEY
from test_dart import annual, dart_handler
from test_krx import KEY as KRX_KEY
from test_krx import fdr_desc_handler, krx_handler
from test_macro import ECOS_KEY, FRED_KEY, ecos_handler

ASOF = date(2026, 11, 30)
KEYS = {
    "KRX_API_KEY": KRX_KEY,
    "DART_API_KEY": DART_KEY,
    "ECOS_API_KEY": ECOS_KEY,
    "FRED_API_KEY": FRED_KEY,
}


def fred_handler(url, params, headers):
    return ok(fixture_json("fred/CPIAUCSL.json"))


def no_optional(name):
    raise ImportError(name, name=name)


def full_session():
    return FakeSession(
        [
            ("data-dbg.krx.co.kr", krx_handler),
            ("opendart.fss.or.kr", dart_handler),
            ("ecos.bok.or.kr", ecos_handler),
            ("api.stlouisfed.org", fred_handler),
            ("raw.githubusercontent.com", fdr_desc_handler),  # listings 업종 보강 (FDR desc)
        ]
    )


@pytest.fixture
def keyed(monkeypatch):
    for k, v in KEYS.items():
        monkeypatch.setenv(k, v)


def run_fetch(project, session, **cfg):
    ctx = build_context(load_config(project), ASOF, "monthly")
    fetch = FetchConfig(
        price_lookback_days=2,
        price_anchor_years=1,
        krx_index_lookback_days=3,
        corp_actions_lookback_months=2,
        **cfg,
    )
    env = make_env(project / "data", session, fetch=fetch, importer=no_optional)
    fetch_mod.fetch_stage(ctx, env)
    return ctx, env


def test_fetch_all_datasets(project, keyed):
    ctx, env = run_fetch(project, full_session())
    summary = ctx.artifacts["fetch"]
    ds = summary["datasets"]
    assert summary["unavailable"] == []
    for name in ("listings", "prices", "etp_master"):
        assert ds[name]["status"] == "ok" and ds[name]["source"] == "krx_openapi"
    assert any("FDR 캐시 desc(2026-11-27)" in n for n in ds["listings"]["notes"])
    lst = env.cache.get("listings", ASOF).set_index("ticker")
    assert lst.loc["000010", "industry"] == "통신 및 방송 장비 제조업"  # KRX 원천 + FDR 업종
    assert ds["fundamentals"]["source"] == "dart" and ds["fundamentals"]["rows"] > 0
    assert ds["corp_actions"]["status"] == ds["disclosures"]["status"] == "ok"
    macro = ds["macro"]
    assert macro["status"] == "partial"
    assert {
        "kr_cpi_yoy",
        "us_cpi_yoy",
        "vkospi",
        "leveraged_etf_value_share",
    } <= set(macro["series_present"])
    assert {"foreign_net_buy_20d", "kospi_pbr", "fx_reserves"} <= set(macro["series_missing"])
    assert macro["groups"]["krx_flows"]["status"] == "unavailable"
    for name in SCHEMAS:
        df = env.cache.get(name, ASOF)
        assert df is not None, name
        validate(df, SCHEMAS[name])
    # 재무는 유니버스(SPAC·리츠·우선주 제외) 중 DART 고유번호가 있는 종목만
    fund = env.cache.get("fundamentals", ASOF)
    assert set(fund["ticker"]) == {"000010", "000020"}


def test_keys_never_leak(project, keyed):
    ctx, env = run_fetch(project, full_session())
    snapshot = json.dumps(snapshot_payload(ctx, None), ensure_ascii=False)
    files = [p for p in (project / "data").rglob("*") if p.is_file()]
    assert files
    for key in KEYS.values():
        assert key not in snapshot
        for p in files:
            assert key not in p.as_posix()
            assert key.encode() not in p.read_bytes()


def test_rerun_is_deterministic_and_served_from_raw(project, keyed):
    first, _ = run_fetch(project, full_session())
    dead = FakeSession([("", ConnectionError("network down"))])
    for name in (
        "fundamentals",
        "corp_actions",
        "disclosures",
        "macro",
        "prices",
        "listings",
        "etp_master",
    ):
        (project / "data" / "cache" / name / "20261130.parquet").unlink()
    second, _ = run_fetch(project, dead)
    assert dead.calls == []
    assert json.dumps(first.artifacts, sort_keys=True) == json.dumps(
        second.artifacts, sort_keys=True
    )


def test_without_keys_everything_degrades_gracefully(project):
    ctx, _ = run_fetch(project, FakeSession())
    ds = ctx.artifacts["fetch"]["datasets"]
    assert set(ctx.artifacts["fetch"]["unavailable"]) >= {"listings", "prices", "fundamentals"}
    reasons = " ".join(a["reason"] for a in ds["prices"]["provenance"])
    assert "MissingCredentialError" in reasons and "fdr_cache" in [
        a["source"] for a in ds["prices"]["provenance"]
    ]
    assert "manual" not in ds["macro"]["groups"]  # 수동 입력 지표 없음 (2026-12-01 제외)


def test_history_merge_keeps_amendments(project, keyed):
    def handler_for(rcept_no, revenue):
        def h(url, params, headers):
            if (
                url.endswith("fnlttSinglAcntAll.json")
                and params["corp_code"] == "00000001"
                and params["bsns_year"] == "2025"
                and params["fs_div"] == "CFS"
            ):
                obj = annual(rcept_no)
                for it in obj["list"]:
                    if it["account_id"] == "ifrs-full_Revenue":
                        it["thstrm_amount"] = revenue
                return ok(obj)
            return dart_handler(url, params, headers)

        return FakeSession([("opendart", h)])

    cfg = load_config(project)
    fetch = FetchConfig(include_quarterly=False, corp_actions_lookback_months=1)
    for asof, sess in (
        (date(2026, 10, 30), handler_for("20260310002820", "333605938000000")),
        (ASOF, handler_for("20261105000999", "330000000000000")),
    ):
        ctx = build_context(cfg, asof, "monthly")
        env = make_env(project / "data", sess, fetch=fetch)
        info, _ = fetch_mod.run_dataset(env, ctx, "fundamentals", tickers=["000010"])
    assert info["merged_with_cache"] == "2026-10-30"
    merged = env.cache.get("fundamentals", ASOF)
    fy25 = merged[(merged["fiscal_year"] == 2025) & (merged["ticker"] == "000010")]
    assert sorted(fy25["rcept_no"]) == ["20260310002820", "20261105000999"]
    assert (
        point_in_time(merged, date(2026, 10, 31)).query("fiscal_year == 2025")["revenue"].item()
        == 333605938000000
    )
    assert (
        point_in_time(merged, ASOF).query("fiscal_year == 2025")["revenue"].item()
        == 330000000000000
    )


def test_universe_filters():
    lst = pd.DataFrame(
        {
            "ticker": ["000010", "000015", "000040", "000050", "000070"],
            "market": ["KOSPI", "KOSPI", "KOSDAQ", "KOSPI", "KONEX"],
            "is_spac": pd.array([False, False, True, False, False], dtype="boolean"),
            "is_reit": pd.array([False, False, False, True, None], dtype="boolean"),
        }
    )

    class Ctx:
        config = load_config(fetch_mod.__file__.rsplit("/src/", 1)[0])

    assert fetch_mod._universe({"listings": lst}, Ctx) == ["000010"]


def test_macro_groups_cover_config(project):
    cfg = load_config(project)
    groups = {g.name: g for g in macro_groups(make_env(project, FakeSession()), cfg.hammer_rules)}
    assert "unmapped" not in groups
    assert set(groups) == {
        "ecos",
        "fred",
        "krx_etf",
        "krx_flows",
        "krx_index",
        "krx_valuation",
    }
    assert groups["fred"].defs["wti"] == "DCOILWTICO"
    assert "kospi" in groups["krx_index"].series  # 보조 시리즈


def test_cli_fetch_without_keys_exits_ok(project, capsys):
    assert main(["--root", str(project), "fetch", "--asof", "2026-11-30"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "prices" in out and "결측" in out


def test_bad_priority_is_config_error(project, capsys):
    path = project / "config/settings.yaml"
    path.write_text(
        path.read_text(encoding="utf-8") + "\nfetch:\n  priority:\n    prices: [nope]\n",
        encoding="utf-8",
    )
    assert main(["--root", str(project), "fetch", "--asof", "2026-11-30"]) == EXIT_CONFIG
    assert "nope" in capsys.readouterr().err


def test_universe_from_prices_respects_settings():
    px = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-11-27"] * 3 + ["2025-11-28"]),
            "ticker": ["000010", "000015", "000020", "000030"],
            "market": ["KOSPI", "KOSPI", "KOSDAQ", "KOSPI"],
            "is_anchor": [False, False, False, True],
        }
    )

    class Ctx:
        config = load_config(fetch_mod.__file__.rsplit("/src/", 1)[0])

    assert fetch_mod._universe({"prices": px}, Ctx) == ["000010", "000020"]


def test_no_indicator_needs_manual_input(project):
    """사용자 결정(2026-12-01): 수동 CSV 입력이 필요한 지표는 쓰지 않는다."""
    rules = load_config(project).hammer_rules
    manual = [d.id for block in rules.indicators.values() for d in block if d.source == "manual"]
    assert manual == []
