"""모루 분위 백테스트 (§10.3) — 합성 시장의 알려진 정답, 상장폐지 포함, 거래비용, 미래 정보 누출 없음, 결정성."""

from __future__ import annotations

import math
import shutil
from datetime import date

import pandas as pd
import pytest

import backtest_data as BD
from anvil_hammer.anvil.stage import screen
from anvil_hammer.backtest import anvil_bt
from anvil_hammer.backtest.config import BacktestConfig, load_backtest_config
from anvil_hammer.backtest.history import listings_asof, prices_for_asof, slice_asof
from anvil_hammer.config import load_config
from anvil_hammer.errors import ConfigError
from conftest import REPO


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    root = tmp_path_factory.mktemp("bt_project")
    for name in ("config", "theses", "qualitative"):
        shutil.copytree(REPO / name, root / name)
    return load_config(root)


@pytest.fixture(scope="module")
def result(cfg):
    return anvil_bt.run_anvil_backtest(BD.bundle(), cfg, BD.bt_config())


def cohort(res, t):
    o = res.observations
    return o[o["rebalance_date"] == t].set_index("ticker")


# --------------------------------------------------------------------------- 알려진 정답
def test_quantiles_match_designed_ranking(result):
    want = BD.expected_quantiles()
    for t in (BD.T1, BD.T2):
        got = cohort(result, t)["quantile"].astype(int).to_dict()
        assert got == want, t


def test_forward_returns_and_costs_match_hand_calculation(result):
    for k, (t, x) in enumerate(((BD.T1, BD.X1), (BD.T2, BD.X2)), start=1):
        c = cohort(result, t)
        assert set(c["exit_date"]) == {x}
        for tk, g in BD.expected_gross(k).items():
            assert c.loc[tk, "gross_ret"] == pytest.approx(g), (t, tk)
            assert c.loc[tk, "net_ret"] == pytest.approx(BD.net(g)), (t, tk)


def test_period_table_means_and_spread(result):
    p = result.by_period.set_index(["rebalance_date", "quantile"])
    want_q = BD.expected_quantiles()
    for k, t in ((1, BD.T1), (2, BD.T2)):
        nets = {tk: BD.net(g) for tk, g in BD.expected_gross(k).items()}
        uni = sum(nets.values()) / len(nets)
        for q in range(1, 6):
            members = [nets[tk] for tk, qq in want_q.items() if qq == q]
            assert p.loc[(t, q), "mean_ret"] == pytest.approx(sum(members) / 2)
            assert p.loc[(t, q), "n"] == 2
            assert p.loc[(t, q), "universe_mean"] == pytest.approx(uni)
    s = result.summary.set_index("row")
    q1 = [p.loc[(t, 1), "mean_ret"] for t in (BD.T1, BD.T2)]
    q5 = [p.loc[(t, 5), "mean_ret"] for t in (BD.T1, BD.T2)]
    spreads = [a - b for a, b in zip(q1, q5, strict=True)]
    assert spreads[0] > 0 > spreads[1]  # 1기는 상위 우세, 2기는 하위 우세로 설계
    assert s.loc["Q1", "mean_ret"] == pytest.approx(sum(q1) / 2)
    assert s.loc["스프레드 Q1−Q5", "mean_ret"] == pytest.approx(sum(spreads) / 2)
    assert s.loc["스프레드 Q1−Q5", "hit_rate"] == 0.5
    assert s.loc["스프레드 Q1−Q5", "n_cohorts"] == 2
    assert s.loc["Q1", "n_obs"] == 4
    assert math.isnan(s.loc["스프레드 Q1−Q5", "nw_t"])  # 표본 2 < 지연 1 + 2


def test_delisted_stock_stays_in_sample(result):
    tk = BD.TICKERS[BD.DELISTED]
    for t in (BD.T1, BD.T2):
        row = cohort(result, t).loc[tk]
        assert bool(row["delisted"]) and bool(row["valid"])
        assert row["delist_adj"] == -0.30
        assert row["exit_px_date"] == date(2022, 12, 30)
    cov = result.coverage.set_index("rebalance_date")
    assert (cov["n_delisted_priced"] == 1).all() and (cov["n_delisted_universe"] == 1).all()
    s = result.summary.set_index("row")
    assert s.loc["Q4", "delisted_share"] == 0.5  # Q4 = {T3(폐지), T2} × 2기


def test_delisting_reason_table_overrides_default(cfg):
    dl = pd.DataFrame(
        {
            "ticker": [BD.TICKERS[BD.DELISTED]],
            "date": [pd.Timestamp("2023-01-10")],
            "reason": ["흡수합병"],
        }
    )
    res = anvil_bt.run_anvil_backtest(BD.bundle(delistings=dl), cfg, BD.bt_config())
    row = cohort(res, BD.T1).loc[BD.TICKERS[BD.DELISTED]]
    assert row["delist_reason"] == "흡수합병" and row["delist_adj"] == 0.0  # '합병' 부분 일치
    assert row["gross_ret"] == pytest.approx(BD.A[BD.DELISTED])
    assert not any("폐지 사유 자료 없음" in n for n in res.info["notes"])


def test_ungated_score_equals_anvil_score_for_gate_passers(result):
    o = result.observations
    passed = o[o["gate_status"] == "통과"]
    assert len(passed) == 18
    assert (passed["score"] - passed["anvil_score"]).abs().max() < 1e-9
    failed = o[o["gate_status"] == "탈락"]
    assert set(failed["ticker"]) == {BD.TICKERS[1]}
    assert failed["anvil_score"].isna().all() and failed["score"].notna().all()


def test_gate_bucket_table(result):
    g = result.gate.set_index("gate_status")
    assert g.loc["관문 통과", "n_obs"] == 18 and g.loc["관문 탈락", "n_obs"] == 2
    t1 = BD.TICKERS[1]
    want = (BD.net(BD.A[1]) + BD.net(BD.B[1])) / 2  # 탈락 종목 1개 × 2기 평균
    assert g.loc["관문 탈락", "mean_ret"] == pytest.approx(want), t1
    assert g.loc["판정 불가", "n_obs"] == 0


def test_gate_pass_basis_ranks_only_passers(cfg):
    res = anvil_bt.run_anvil_backtest(
        BD.bundle(), cfg, BD.bt_config(score_basis="gate_pass", n_quantiles=3, min_per_quantile=3)
    )
    c = cohort(res, BD.T1)
    assert c.loc[BD.TICKERS[1], "quantile"] is pd.NA or pd.isna(c.loc[BD.TICKERS[1], "quantile"])
    assert c["quantile"].notna().sum() == 9
    assert c.loc[BD.TICKERS[9], "quantile"] == 1 and c.loc[BD.TICKERS[0], "quantile"] == 3


def test_small_cohort_is_skipped_with_reason(cfg):
    res = anvil_bt.run_anvil_backtest(BD.bundle(), cfg, BD.bt_config(min_per_quantile=3))
    assert res.status == "unavailable"
    assert (res.coverage["status"] == "skipped").all()
    assert res.coverage["note"].str.contains("점수 종목 10개 < 5분위 × 3").all()


def test_cohort_without_full_horizon_is_excluded(cfg):
    bt = BacktestConfig.model_validate(
        {
            "start": "2022-05-01",
            "end": "2023-08-31",
            "anvil": {"rebalance_months": [5, 8], "min_per_quantile": 2},
        }
    )
    res = anvil_bt.run_anvil_backtest(BD.bundle(), cfg, bt)
    assert res.info["cohorts_ok"] == 2  # 2023-05·08 기준일은 12개월 뒤 시세 없음
    assert any("이후 12개월 시세가 없는 기준일 2개" in n for n in res.info["notes"])


def test_trading_halt_uses_last_price_without_delisting(cfg):
    b = BD.bundle()
    tk = BD.TICKERS[5]
    px = b.prices
    gap = (px["ticker"] == tk) & px["date"].between("2023-05-01", "2023-06-15")
    b.prices = px[~gap].reset_index(drop=True)  # 청산일 전후 거래정지, 뒤에 다시 거래
    res = anvil_bt.run_anvil_backtest(b, cfg, BD.bt_config())
    row = cohort(res, BD.T1).loc[tk]
    assert bool(row["exit_stale"]) and not bool(row["delisted"])
    assert row["exit_px_date"] == date(2023, 4, 28)
    assert row["gross_ret"] == pytest.approx(BD.A[5])


def test_split_suspect_is_excluded_unless_adjusted_prices(cfg):
    b = BD.bundle()
    tk = BD.TICKERS[6]
    px = b.prices.copy()
    after = (px["ticker"] == tk) & (px["date"] >= "2022-10-04")
    px.loc[after, "shares"] *= 5
    px.loc[after, "close"] /= 5  # 1:5 액면분할 — 종가만 보면 −80%
    b.prices = px
    res = anvil_bt.run_anvil_backtest(b, cfg, BD.bt_config())
    row = cohort(res, BD.T1).loc[tk]
    assert bool(row["split_suspect"]) and not bool(row["valid"]) and math.isnan(row["net_ret"])
    assert res.coverage.set_index("rebalance_date").loc[BD.T1.isoformat(), "n_split_excluded"] == 1
    # 수정주가가 있으면 그것으로 계산하고 제외하지 않는다
    px["adj_close"] = px["close"]
    px.loc[after, "adj_close"] *= 5
    b.prices = px
    res2 = anvil_bt.run_anvil_backtest(b, cfg, BD.bt_config())
    row2 = cohort(res2, BD.T1).loc[tk]
    assert bool(row2["valid"]) and row2["gross_ret"] == pytest.approx(BD.A[6])
    assert res2.info["return_basis"] == "adj_close"


def test_sell_tax_from_backtest_config_is_applied(cfg):
    bt = BD.bt_config(costs={"sell_tax": {"kospi": 0.002, "kosdaq": 0.002}})
    res = anvil_bt.run_anvil_backtest(BD.bundle(), cfg, bt)
    tk = BD.TICKERS[9]
    want = (1 + BD.A[9]) * (1 - BD.COST - 0.002) / (1 + BD.COST) - 1
    assert cohort(res, BD.T1).loc[tk, "net_ret"] == pytest.approx(want)
    assert res.info["costs"]["tax_included"] is True


def test_sweep_reports_baseline_flag_and_all_variants(result):
    sw = result.sweep.set_index("variant")
    assert sw.loc["baseline", "is_default"] and sw["is_default"].sum() == 1
    assert set(sw.index) == {
        "baseline",
        "quality_heavy",
        "value_heavy",
        "equal_weights",
        "no_sector_neutral",
    }
    # 합성 시장은 모든 지표가 같은 방향 → 어떤 가중치든 순서가 같아 결과가 같다
    assert sw["spread_mean"].round(12).nunique() == 1
    s = result.summary.set_index("row")
    assert sw.loc["baseline", "spread_mean"] == pytest.approx(s.loc["스프레드 Q1−Q5", "mean_ret"])


def test_by_year_table(result):
    y = result.by_year.set_index("year")
    assert list(y.index) == [2022] and y.loc[2022, "n_cohorts"] == 2


def test_backtest_is_deterministic(cfg, result):
    again = anvil_bt.run_anvil_backtest(BD.bundle(), cfg, BD.bt_config())
    for name in ("observations", "by_period", "summary", "gate", "sweep", "coverage", "by_year"):
        pd.testing.assert_frame_equal(getattr(result, name), getattr(again, name), check_exact=True)


# --------------------------------------------------------------------------- 시점 절단 (미래 정보 누출 없음)
def poisoned(b, t):
    """t 이후 정보만 터무니없이 바꾼 묶음 — 기준일 t 의 점수·분위·관문은 그대로여야 한다."""
    tp = pd.Timestamp(t)
    f = b.fundamentals.copy()
    fut = f[f["fiscal_year"] == 2021].copy()
    fut["rcept_dt"] = tp + pd.Timedelta(days=1)  # 정정공시(다음날 접수): 순위를 뒤집는 값
    fut["net_income"] = fut["net_income"].iloc[::-1].to_numpy() * 50
    nxt = fut.copy()
    nxt["fiscal_year"], nxt["rcept_dt"] = 2022, pd.Timestamp("2023-03-15")
    b.fundamentals = pd.concat([f, fut, nxt], ignore_index=True)
    lst = b.listings.copy()
    future_snap = lst[lst["snapshot_date"] == lst["snapshot_date"].min()].copy()
    future_snap["snapshot_date"] = tp + pd.Timedelta(days=1)
    future_snap["is_managed"] = True  # 미래 스냅샷이 쓰이면 전부 '관리종목'으로 빠진다
    b.listings = pd.concat([lst, future_snap], ignore_index=True)
    m = b.macro.copy()
    m.loc[m["date"] > tp, "value"] = 50.0  # 국고채 50%
    b.macro = m
    b.corp_actions = pd.DataFrame(
        {
            "ticker": BD.TICKERS,
            "date": tp + pd.Timedelta(days=2),
            "type": "issue",
            "amount": 1e12,
            "shares": 1e9,
        }
    )
    px = b.prices.copy()
    later = px["date"] > tp
    px.loc[later, "value"] = 1.0  # 이후 거래대금·시총이 바뀌어도 t 시점 유동성 필터와 무관
    px.loc[later, "mktcap"] *= 7
    b.prices = px
    return b


@pytest.mark.parametrize("t", [BD.T1, BD.T2])
def test_no_future_information_leaks_into_scores(cfg, t):
    x = BD.X1 if t == BD.T1 else BD.X2
    bt = BD.bt_config()
    clean, _ = anvil_bt.run_cohort(BD.bundle(), t, x, cfg, bt)
    dirty, cov = anvil_bt.run_cohort(poisoned(BD.bundle(), t), t, x, cfg, bt)
    cols = [
        "ticker",
        "gate_status",
        "anvil_score",
        "score",
        "quantile",
        *[c for c in clean if c.startswith("q_")],
    ]
    pd.testing.assert_frame_equal(clean[cols], dirty[cols], check_exact=True)
    assert cov["listings_snapshot"] == t.isoformat()


def test_slice_asof_cuts_every_dataset(cfg):
    b = poisoned(BD.bundle(), BD.T1)
    data, meta = slice_asof(b, BD.T1, 20, 5)
    tp = pd.Timestamp(BD.T1)
    assert data["prices"]["date"].max() == tp
    assert (pd.to_datetime(data["fundamentals"]["rcept_dt"]) <= tp).all()
    assert (data["macro"]["date"] <= tp).all()
    assert data["corp_actions"].empty
    assert meta["listings_snapshot"] == "2022-05-31" and not data["listings"]["is_managed"].any()


def test_listings_snapshot_is_never_from_the_future():
    lst = BD.listings()
    assert listings_asof(lst, date(2022, 5, 30)) == (
        None,
        None,
    )  # 그 이전 스냅샷 없음 → 시세로 대신
    got, when = listings_asof(lst, date(2023, 12, 28))
    assert when == date(2022, 8, 31) and BD.TICKERS[BD.DELISTED] in set(got["ticker"])


def test_prices_for_asof_rebuilds_window_and_anchors():
    px = BD.prices()
    out = prices_for_asof(px, BD.T1, 20, 5)
    window = out[~out["is_anchor"]]
    assert window["date"].nunique() == 20 and window["date"].max() == pd.Timestamp(BD.T1)
    anchors = (
        out.dropna(subset=["anchor_years"])
        .drop_duplicates("date")
        .set_index("anchor_years")["date"]
    )
    assert anchors.loc[1] == pd.Timestamp("2021-05-31")
    assert anchors.loc[5] == pd.Timestamp("2017-05-31")
    assert out["is_anchor"].sum() == 5 * 10  # 기준점 5개 × 10종목 (신규 종목은 아직 없음)


def test_screen_on_sliced_data_matches_screen_on_p1_shaped_input(cfg):
    """백테스트 경로(시점 절단)와 월간 보고서 경로(P1 캐시 모양)가 같은 결과를 낸다."""
    b = BD.bundle()
    data, _ = slice_asof(b, BD.T1, 20, 5)
    res = screen(data, BD.T1, cfg, {})
    assert res.summary["funnel"]["universe"] == 10
    assert res.summary["assumptions"]["anchor_years"] == 5


# --------------------------------------------------------------------------- 날짜·설정
def test_rebalance_and_exit_dates():
    cal = pd.DatetimeIndex(pd.bdate_range("2021-01-01", "2023-06-30"))
    got = anvil_bt.rebalance_dates(cal, [3, 5, 8, 11], date(2021, 4, 1), date(2022, 12, 31))
    assert got == [
        date(2021, 5, 31),
        date(2021, 8, 31),
        date(2021, 11, 30),
        date(2022, 3, 31),
        date(2022, 5, 31),
        date(2022, 8, 31),
        date(2022, 11, 30),
    ]
    assert anvil_bt.exit_date_for(cal, date(2021, 5, 31), 12, 10) == date(2022, 5, 31)
    assert anvil_bt.exit_date_for(cal, date(2022, 8, 31), 12, 10) is None  # 2023-08 시세 없음
    assert anvil_bt.exit_date_for(cal, date(2022, 4, 29), 2, 10) == date(2022, 6, 30)


def test_newey_west_lag_default_follows_overlap():
    assert anvil_bt.newey_west_lags(BacktestConfig().anvil) == 3  # 12개월 / 분기 − 1
    assert anvil_bt.newey_west_lags(BD.bt_config().anvil) == 1  # 연 2회
    assert anvil_bt.newey_west_lags(BD.bt_config(newey_west_lags=0).anvil) == 0


def test_backtest_config_validation(tmp_path):
    with pytest.raises(ValueError):
        BacktestConfig.model_validate({"anvil": {"unknown": 1}})
    with pytest.raises(ValueError):
        BacktestConfig.model_validate({"start": "2023-01-01", "end": "2022-01-01"})
    with pytest.raises(ValueError):
        BacktestConfig.model_validate({"anvil": {"sweep": {"variants": {"baseline": {}}}}})
    with pytest.raises(ValueError):
        BacktestConfig.model_validate(
            {
                "anvil": {
                    "sweep": {
                        "variants": {
                            "x": {
                                "weights": {
                                    "quality": 0.9,
                                    "cash": 0.9,
                                    "safety": 0,
                                    "steward": 0,
                                    "value": 0,
                                }
                            }
                        }
                    }
                }
            }
        )
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "backtest.yaml").write_text(
        "anvil: {n_quantiles: 1}\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError):
        load_backtest_config(tmp_path)


def test_repo_backtest_yaml_loads_and_matches_defaults():
    bt = load_backtest_config(REPO)
    assert bt == BacktestConfig()
    assert bt.anvil.rebalance_months == [3, 5, 8, 11] and bt.anvil.n_quantiles == 5
