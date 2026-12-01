"""검증 산출물 계약·CLI `backtest`·보고서 부록 B·`--prepare` 수집 계획 (§10.3, docs/backtest.md)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import backtest_data as BD
from anvil_hammer.backtest import outputs
from anvil_hammer.backtest.config import load_backtest_config
from anvil_hammer.backtest.history import load_history
from anvil_hammer.backtest.run import fundamentals_dates, prepare_dates, prepare_history
from anvil_hammer.cli import EXIT_CONFIG, EXIT_DATA, EXIT_OK, main
from anvil_hammer.config import load_config
from anvil_hammer.data.store import ParquetCache

BT_YAML = """start: 2022-01-01
end: 2022-08-31
anvil: {rebalance_months: [5, 8], min_per_quantile: 2}
"""


def write_history_dir(root: Path) -> None:
    """history_dir 방식: {dataset}.parquet (장기 이력을 직접 준비한 경우)."""
    h = root / "data" / "history"
    h.mkdir(parents=True)
    BD.prices().to_parquet(h / "prices.parquet", index=False)
    BD.listings().to_parquet(h / "listings.parquet", index=False)
    BD.fundamentals().to_parquet(h / "fundamentals.parquet", index=False)
    macro = pd.concat(
        [BD.macro(), BD.regime_macro()[lambda d: d["series_id"] != "ktb_10y"]], ignore_index=True
    )
    macro.to_parquet(h / "macro.parquet", index=False)


def write_cache_union(root: Path) -> None:
    """캐시 방식: 날짜별 P1 캐시 파일 여러 개 (시세는 기준점 표시 포함, 상장 목록은 날짜별 스냅샷)."""
    cache = ParquetCache(root / "data" / "cache")
    px = BD.prices()
    for year, chunk in px.groupby(px["date"].dt.year):
        part = chunk.assign(
            is_anchor=False, anchor_years=pd.array([pd.NA] * len(chunk), dtype="Int64")
        )
        cache.put("prices", date(int(year), 12, 31), part)
    lst = BD.listings()
    for snap, g in lst.groupby("snapshot_date"):
        cache.put("listings", snap.date(), g.drop(columns=["snapshot_date"]))
    cache.put("fundamentals", date(2023, 12, 29), BD.fundamentals())
    cache.put("macro", date(2023, 12, 29), BD.macro())


@pytest.fixture
def bt_project(project):
    (project / "config" / "backtest.yaml").write_text(BT_YAML, encoding="utf-8")
    write_history_dir(project)
    return project


def files(root: Path) -> dict[str, bytes]:
    out = root / "output" / "validation"
    return {
        p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()
    }


# --------------------------------------------------------------------------- 이력 읽기
def test_cache_union_equals_history_dir(project):
    write_cache_union(project)
    cfg = load_config(project)
    b = load_history(cfg, "data/history")
    pd.testing.assert_frame_equal(
        b.prices.drop(columns=[]).reset_index(drop=True), BD.prices(), check_dtype=False
    )
    assert sorted(b.listings["snapshot_date"].dt.date.unique()) == [
        date(2022, 5, 31),
        date(2022, 8, 31),
        date(2023, 12, 29),
    ]
    assert "is_anchor" not in b.prices and b.sources["prices"].startswith("cache 합집합 8개")
    assert b.delistings is None and b.data_end == date(2023, 12, 29)


def test_delistings_csv_is_read_from_manual_dir(project):
    write_cache_union(project)
    manual = project / "data" / "manual"
    manual.mkdir(parents=True, exist_ok=True)
    (manual / "delistings.csv").write_text(
        "ticker,date,reason\n140000,2023-01-10,감사의견 거절\n", encoding="utf-8"
    )
    b = load_history(load_config(project), "data/history")
    assert b.delistings.iloc[0].to_dict() == {
        "ticker": "140000",
        "date": pd.Timestamp("2023-01-10"),
        "reason": "감사의견 거절",
    }


# --------------------------------------------------------------------------- CLI·산출물
def test_cli_backtest_writes_contract_files(bt_project, capsys):
    assert main(["--root", str(bt_project), "backtest"]) == EXIT_OK
    got = files(bt_project)
    for rel in [*outputs.TABLES.values(), *outputs.CHARTS.values(), outputs.MANIFEST]:
        assert rel in got, rel
    m = json.loads(got[outputs.MANIFEST])
    assert m["kind"] == outputs.KIND and m["notice"] == outputs.NOTICE
    assert m["anvil"]["status"] == "ok" and m["anvil"]["cohorts_ok"] == 2
    assert m["regime"]["status"] == "ok" and m["data_end"] == "2023-12-29"
    assert m["anvil"]["headline"]["spread_hit_rate"] == 0.5
    assert m["sources"]["prices"] == "data/history/prices.parquet"  # 절대 경로를 남기지 않음
    assert "2026" not in json.dumps(m["requested"])  # 실행 시각·오늘 날짜 없음
    summ = pd.read_csv(bt_project / "output/validation/tables/anvil_quantile_summary.csv")
    assert list(summ["row"]) == ["Q1", "Q2", "Q3", "Q4", "Q5", "유니버스 평균", "스프레드 Q1−Q5"]
    out = capsys.readouterr().out
    assert "참고용 검증 산출물" in out


def test_cli_backtest_is_byte_deterministic(bt_project):
    assert main(["--root", str(bt_project), "backtest"]) == EXIT_OK
    first = files(bt_project)
    assert main(["--root", str(bt_project), "backtest"]) == EXIT_OK
    assert files(bt_project) == first


def test_only_regime_removes_stale_anvil_outputs(bt_project):
    assert main(["--root", str(bt_project), "backtest"]) == EXIT_OK
    assert main(["--root", str(bt_project), "backtest", "--only", "regime"]) == EXIT_OK
    got = files(bt_project)
    assert (
        outputs.TABLES["anvil_summary"] not in got and outputs.CHARTS["anvil_quantiles"] not in got
    )
    m = json.loads(got[outputs.MANIFEST])
    assert "anvil" not in m and m["requested"]["parts"] == ["regime"]


def test_no_sweep_keeps_only_baseline(bt_project):
    assert main(["--root", str(bt_project), "backtest", "--no-sweep", "--only", "anvil"]) == EXIT_OK
    sw = pd.read_csv(bt_project / "output/validation/tables/anvil_param_sweep.csv")
    assert list(sw["variant"]) == ["baseline"]


def test_cli_backtest_without_history_is_data_error(project, capsys):
    assert main(["--root", str(project), "backtest"]) == EXIT_DATA
    assert "데이터 오류" in capsys.readouterr().err
    assert not (project / "output" / "validation" / "manifest.json").exists()


def test_cli_backtest_bad_dates_are_config_errors(project):
    assert (
        main(["--root", str(project), "backtest", "--start", "2023-01-01", "--end", "2022-01-01"])
        == EXIT_CONFIG
    )
    assert main(["--root", str(project), "backtest", "--start", "2023/01/01"]) == EXIT_CONFIG
    assert main(["--root", str(project), "backtest", "--prepare"]) == EXIT_CONFIG  # 기간 필수


# --------------------------------------------------------------------------- 실제 수집 계획 (--prepare)
def test_prepare_dates_and_yearly_fundamentals_plan():
    bt = load_backtest_config(".")
    got = prepare_dates(bt, date(2021, 1, 1), date(2021, 12, 31))
    assert got[0] == date(2021, 3, 31) and got[-1] == date(2022, 11, 30) and len(got) == 8
    fd = fundamentals_dates(bt, date(2019, 12, 31), today=date(2026, 11, 30))
    assert fd == [date(2016, 5, 31), date(2017, 5, 31), date(2018, 5, 31), date(2019, 5, 31)]


def test_prepare_history_call_plan_with_fake_sources(project, monkeypatch):
    """네트워크 없이: 어떤 데이터셋을 어떤 기준일·범위로 부르는지만 확인한다 (P1 체인 대신 가짜)."""
    from anvil_hammer.data import fetch as fetch_mod

    calls: list[tuple] = []

    def fake_dataset(env, ctx, ds, **params):
        f = env.fetch
        calls.append(
            (
                ds,
                ctx.asof,
                f.fundamentals_years,
                f.include_quarterly,
                f.krx_index_lookback_days,
                params,
            )
        )
        if ds == "prices":
            tick = ["110000", "120005"] + (["140000"] if ctx.asof < date(2023, 1, 1) else [])
            return {"status": "ok"}, pd.DataFrame({"ticker": tick})
        return {"status": "ok"}, None

    def fake_macro(env, ctx):
        calls.append(("macro", ctx.asof, None, None, env.fetch.krx_index_lookback_days, {}))
        return {"status": "ok"}, None

    monkeypatch.setattr(fetch_mod, "run_dataset", fake_dataset)
    monkeypatch.setattr(fetch_mod, "run_macro", fake_macro)
    cfg = load_config(project)
    bt = load_backtest_config(project).model_copy(update={})
    info = prepare_history(cfg, bt, date(2022, 5, 1), date(2022, 12, 31), today=date(2026, 11, 30))
    per_date = [c for c in calls if c[0] in ("prices", "listings")]
    assert {c[1] for c in per_date} == {
        date(2022, 5, 31),
        date(2022, 8, 31),
        date(2022, 11, 30),
        date(2023, 5, 31),
        date(2023, 8, 31),
        date(2023, 11, 30),
    }
    funds = [c for c in calls if c[0] == "fundamentals"]
    assert [c[1] for c in funds] == [date(y, 5, 31) for y in range(2016, 2023)]
    assert all(c[2] == 1 and c[3] is False for c in funds)  # 해마다 사업보고서 1건, 분기 제외
    assert funds[0][5]["tickers"] == ["110000", "140000"]  # 폐지 종목 포함, 우선주 제외
    macros = [c for c in calls if c[0] == "macro"]
    assert len(macros) == len(funds) + 1 and all(c[4] == 600 for c in macros)
    ev = {c[0]: c[5] for c in calls if c[0] in ("corp_actions", "disclosures")}
    assert (
        ev["corp_actions"]["months"]
        == ev["disclosures"]["months"]
        == (2023 - 2017) * 12 + (11 - 5) + 1
    )
    assert info["tickers"] == 2
    # 원래 수집 범위로 되돌려 놓는다
    assert cfg.settings.fetch.fundamentals_years == 6


# --------------------------------------------------------------------------- 보고서 부록 B
@pytest.fixture
def report_with_validation(project):
    pytest.importorskip("weasyprint")
    pytest.importorskip("pypdf")
    from report_data import full_project

    (project / "config" / "backtest.yaml").write_text(BT_YAML, encoding="utf-8")
    write_history_dir(project)
    full_project(project)
    assert main(["--root", str(project), "backtest"]) == EXIT_OK
    return project


def pdf_text(path: Path) -> str:
    import io

    import pypdf

    r = pypdf.PdfReader(io.BytesIO(path.read_bytes()))
    return "".join((p.extract_text() or "") for p in r.pages).replace(" ", "").replace("\n", "")


def test_report_appendix_b_included_when_outputs_exist(report_with_validation):
    from report_data import run_all

    ctx, res = run_all(report_with_validation)
    assert res.ok, res.message
    text = pdf_text(ctx.output_dir / "report.pdf")
    assert "부록B.참고용검증" in text and "참고용검증—과거데이터로" in text
    assert "스프레드Q1−Q5" in text and "Risk-Off" in text
    charts = sorted(p.name for p in (ctx.output_dir / "charts").glob("validation_*.png"))
    assert charts == [
        "validation_anvil_quantiles.png",
        "validation_anvil_spread.png",
        "validation_regime_forward.png",
    ]
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    sec = html.split("부록 B.")[1]
    assert sec.count('class="src"') == 3 and "파라미터 탐색 4개 변형" in sec


def test_report_appendix_b_omitted_for_future_data_and_when_absent(report_with_validation):
    from report_data import run_all

    mpath = report_with_validation / "output" / "validation" / "manifest.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["data_end"] = "2026-12-31"  # 이번 호(기준일 2026-11-30)보다 뒤 데이터로 만든 검증 → 싣지 않음
    mpath.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    ctx, res = run_all(report_with_validation)
    assert res.ok and "부록B" not in pdf_text(ctx.output_dir / "report.pdf")
    assert not list((ctx.output_dir / "charts").glob("validation_*.png"))
    mpath.unlink()
    ctx, res = run_all(report_with_validation)
    assert res.ok and "부록B" not in pdf_text(ctx.output_dir / "report.pdf")


# --------------------------------------------------------------------------- /code-review 반영 회귀 테스트
def test_prepare_dates_include_exit_months_for_non_annual_horizon():
    bt = load_backtest_config(".")
    bt6 = bt.model_copy(update={"anvil": bt.anvil.model_copy(update={"horizon_months": 6})})
    got = prepare_dates(bt6, date(2021, 1, 1), date(2021, 12, 31))
    months = sorted({(d.year, d.month) for d in got})
    # 기준일 3·5·8·11월 + 청산 9·11월(2021), 2·5월(2022)
    assert months == [(2021, 3), (2021, 5), (2021, 8), (2021, 9), (2021, 11), (2022, 2), (2022, 5)]


def test_listing_snapshot_cached_on_weekend_month_end_aligns_to_trading_day(project):
    """캐시 날짜가 토요일 달 말일(2022-04-30)이면 그 이하 마지막 거래일(04-29) 스냅샷으로 본다."""
    from anvil_hammer.backtest.history import listings_asof

    write_cache_union(project)
    cache = ParquetCache(project / "data" / "cache")
    px = BD.prices()
    window = px[(px["date"] > "2022-04-01") & (px["date"] <= "2022-04-29")]
    cache.put(
        "prices",
        date(2022, 4, 30),
        window.assign(is_anchor=False, anchor_years=pd.array([pd.NA] * len(window), dtype="Int64")),
    )
    lst = BD.listings()
    first = lst[lst["snapshot_date"] == "2022-05-31"].drop(columns=["snapshot_date"])
    cache.put("listings", date(2022, 4, 30), first)
    b = load_history(load_config(project), "data/history")
    assert pd.Timestamp("2022-04-29") in set(b.listings["snapshot_date"])
    _, when = listings_asof(b.listings, date(2022, 4, 29))
    assert when == date(2022, 4, 29)


def test_anchor_only_dates_are_not_rebalance_dates(project):
    """캐시 합집합에서 기준점(asof−k년)만 있는 날짜는 기준일이 되지 않는다."""
    cache = ParquetCache(project / "data" / "cache")
    px = BD.prices()
    window = px[(px["date"] > "2022-05-01") & (px["date"] <= "2022-05-31")]
    anchor = px[px["date"] == "2019-05-31"]
    part = pd.concat(
        [window.assign(is_anchor=False), anchor.assign(is_anchor=True)], ignore_index=True
    )
    part["anchor_years"] = pd.array([3 if a else pd.NA for a in part["is_anchor"]], dtype="Int64")
    cache.put("prices", date(2022, 5, 31), part)
    b = load_history(load_config(project), "data/history")
    assert pd.Timestamp("2019-05-31") in b.price_dates
    assert pd.Timestamp("2019-05-31") not in b.rebalance_calendar
    assert b.rebalance_calendar.max() == pd.Timestamp("2022-05-31")


def test_cohort_with_sparse_price_window_is_skipped(project):
    from anvil_hammer.backtest import anvil_bt

    cfg = load_config(project)
    b = BD.bundle()
    d = b.prices["date"]
    b.prices = b.prices[(d <= "2022-04-01") | (d >= "2022-05-31")].reset_index(drop=True)
    obs, cov = anvil_bt.run_cohort(b, BD.T1, BD.X1, cfg, BD.bt_config())
    assert obs.empty and cov["status"] == "skipped" and "시세 창 불완전" in cov["note"]


def test_missing_on_last_data_date_is_not_assumed_delisted(project):
    """청산일이 데이터 마지막 날이면 그날 시세가 없다는 것만으로 폐지(−30%)로 보지 않는다."""
    from anvil_hammer.backtest import anvil_bt

    cfg = load_config(project)
    b = BD.bundle()
    tk = BD.TICKERS[6]
    px = b.prices[b.prices["date"] <= pd.Timestamp(BD.X1)]
    drop = (px["ticker"] == tk) & (px["date"] == pd.Timestamp(BD.X1))
    b.prices = px[~drop].reset_index(drop=True)
    obs, _ = anvil_bt.run_cohort(b, BD.T1, BD.X1, cfg, BD.bt_config())
    row = obs.set_index("ticker").loc[tk]
    assert not bool(row["delisted"]) and bool(row["exit_stale"])
    assert row["gross_ret"] == pytest.approx(BD.A[6])
    # 폐지 표가 확인하면 폐지로 본다
    b.delistings = pd.DataFrame(
        {"ticker": [tk], "date": [pd.Timestamp("2023-05-31")], "reason": ["감사의견 거절"]}
    )
    obs, _ = anvil_bt.run_cohort(b, BD.T1, BD.X1, cfg, BD.bt_config())
    row = obs.set_index("ticker").loc[tk]
    assert bool(row["delisted"]) and row["delist_adj"] == -0.30


def test_prepare_history_resumes_only_really_fetched_steps(project, monkeypatch):
    """며칠에 걸친 --prepare: 원천에서 받은 단계만 기록해 건너뛰고, DART 한도로 직전 캐시로 대체된 해는 다시 받는다."""
    from anvil_hammer.data import fetch as fetch_mod
    from anvil_hammer.data.registry import build_env

    calls: list[tuple] = []
    limited = {date(2018, 5, 31)}  # 이 해는 첫 실행에서 DART 한도 → 직전 캐시로 대체

    def fake_dataset(env, ctx, ds, **params):
        calls.append((ds, ctx.asof))
        if ds in ("prices", "listings"):
            df = pd.DataFrame({"ticker": ["110000"], "date": [ctx.asof]})
            env.cache.put(ds, ctx.asof, df)
            return {"status": "ok", "source": "krx_openapi", "used_fallback": False}, df
        if ds == "fundamentals" and ctx.asof in limited:
            return {"status": "ok", "source": "cache", "used_fallback": True}, None
        return {"status": "ok", "source": "dart", "used_fallback": False}, None

    def fake_macro(env, ctx):
        calls.append(("macro", ctx.asof))
        return {"status": "ok", "groups": {"ecos": {"source": "ecos"}}}, None

    monkeypatch.setattr(fetch_mod, "run_dataset", fake_dataset)
    monkeypatch.setattr(fetch_mod, "run_macro", fake_macro)
    cfg = load_config(project)
    bt = load_backtest_config(project)
    env = build_env(cfg)
    args = (cfg, bt, date(2022, 5, 1), date(2022, 6, 30))
    first = prepare_history(*args, today=date(2026, 11, 30), env=env)
    assert first["yearly"]["2018-05-31"]["fundamentals"] == "ok"

    calls.clear()
    limited.clear()  # 다음 날: 한도 풀림
    second = prepare_history(*args, today=date(2026, 11, 30), env=env)
    funds = [c[1] for c in calls if c[0] == "fundamentals"]
    assert funds == [date(2018, 5, 31)]  # 대체됐던 해만 다시 받는다
    assert not [c for c in calls if c[0] in ("prices", "listings", "corp_actions", "disclosures")]
    assert second["yearly"]["2017-05-31"] == {"fundamentals": "done", "macro": "done"}
    assert second["per_date"]["2022-05-31"]["prices"] == "done"


def test_chart_labels_avoid_unicode_minus():
    """차트 글꼴(WenQuanYi 등)에 U+2212 가 없어 축 제목이 네모(두부)로 찍혔다 — 차트 문자열은 ASCII '-'."""
    import ast

    import anvil_hammer.backtest.outputs as bo
    import anvil_hammer.report.charts as rc

    for mod in (bo, rc):
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr
                in {"set_ylabel", "set_xlabel", "set_title", "text", "suptitle", "annotate"}
            ):
                src = (
                    ast.get_source_segment(Path(mod.__file__).read_text(encoding="utf-8"), node)
                    or ""
                )
                assert "−" not in src, f"{mod.__name__}:{node.lineno} 차트 문자열에 U+2212"
