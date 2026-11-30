"""사양서 §10.1·§10.2 빈틈 보강 (P6) — 대조표는 docs/validation_matrix.md.

1. 시점 정합성 **파이프라인 전 구간**: asof 이후 행(재무 정정·신규 사업보고서, 기업 행위·공시, 매크로, 시세)을
   모든 캐시에 섞어도 anvil → hammer → portfolio → report 산출물(표·요약·PDF 바이트)이 그대로인지.
2. 금융 트랙 관문 경계값 (기준 직전/직후).
3. 원천 하나를 강제로 실패시킨 fetch → 같은 실행에서 PDF 까지: 대체 경로 기록 + '결측(—)' 표시.
"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import requests

import anvil_data as D
from anvil_hammer import pipeline
from anvil_hammer.data.store import ParquetCache
from conftest import REPO
from report_data import full_project, run_all

ASOF = D.ASOF
E8 = D.E8


def copy_project(dst: Path) -> Path:
    for name in ("config", "theses", "qualitative"):
        shutil.copytree(REPO / name, dst / name)
    return dst


# --------------------------------------------------------------------------- 1. PIT 전 구간
def poison_caches(root: Path) -> None:
    """asof 이후 정보만 터무니없게 추가한다 — 결과에 섞이면 표·PDF 가 달라진다."""
    cache = ParquetCache(root / "data" / "cache")
    f = cache.get("fundamentals", ASOF)
    tickers = sorted(f["ticker"].unique())
    latest = f[f["fiscal_q"] == 4].sort_values("rcept_dt").groupby("ticker").tail(1)
    amend = latest.assign(
        rcept_dt=pd.Timestamp("2026-12-01"), net_income=latest["net_income"] * -40
    )
    new_fy = latest.assign(
        fiscal_year=latest["fiscal_year"] + 1, rcept_dt=pd.Timestamp("2026-12-02"), net_income=-1e15
    )
    cache.put("fundamentals", ASOF, pd.concat([f, amend, new_fy], ignore_index=True))

    ca = cache.get("corp_actions", ASOF)
    fut = pd.DataFrame(
        {
            "ticker": tickers,
            "date": pd.Timestamp("2026-12-01"),
            "type": "issue",
            "amount": 1e13,
            "shares": 1e9,
        }
    )
    cache.put("corp_actions", ASOF, pd.concat([ca, fut], ignore_index=True))

    di = cache.get("disclosures", ASOF)
    fut_d = pd.DataFrame(
        {
            "ticker": tickers,
            "rcept_dt": pd.Timestamp("2026-12-03"),
            "rcept_no": [f"2026120300{i:04d}" for i in range(len(tickers))],
            "category": "value_up",
            "report_nm": "기업가치제고계획(미래)",
            "is_amendment": False,
        }
    )
    cache.put("disclosures", ASOF, pd.concat([di, fut_d], ignore_index=True))

    m = cache.get("macro", ASOF)
    m["date"] = pd.to_datetime(m["date"])
    last = m.sort_values("date").groupby("series_id").tail(1)
    fut_m = []
    for k in range(1, 40):  # 2026-12 ~ 2027-01 영업일: 값 10배
        fut_m.append(
            last.assign(
                date=pd.Timestamp("2026-12-01") + pd.offsets.BDay(k - 1), value=last["value"] * 10
            )
        )
    cache.put("macro", ASOF, pd.concat([m, *fut_m], ignore_index=True))

    px = cache.get("prices", ASOF)
    lastp = px[px["date"] == px["date"].max()]
    fut_p = lastp.assign(
        date=pd.Timestamp("2026-12-01"),
        close=lastp["close"] * 9,
        mktcap=lastp["mktcap"] * 9,
        value=1.0,
    )
    cache.put("prices", ASOF, pd.concat([px, fut_p], ignore_index=True))


def outputs_of(ctx) -> dict[str, bytes]:
    out = ctx.output_dir
    files = {
        p.relative_to(out).as_posix(): p.read_bytes()
        for p in sorted((out / "tables").glob("*.csv"))
    }
    files["report.pdf"] = (out / "report.pdf").read_bytes()
    snap = json.loads((out / "snapshot.json").read_text(encoding="utf-8"))
    snap["artifacts"]["anvil"].pop("inputs", None)  # 입력 행 수(캐시 크기)는 결과가 아니다
    files["snapshot.json"] = json.dumps(snap, ensure_ascii=False, sort_keys=True).encode()
    return files


def test_future_rows_in_every_cache_do_not_change_any_output(tmp_path):
    """같은 폴더에서 깨끗한 캐시 → 독살한 캐시 순으로 돌려 표·요약·PDF 바이트를 비교한다.

    (같은 폴더여야 한다: WeasyPrint 는 이미지 XObject 이름을 절대 경로로 만들어, 같은 입력도 폴더가 다르면
    PDF 바이트가 달라진다 — P4 결정성은 '같은 위치에서 같은 입력' 기준. docs/validation_matrix.md 참고.)
    """
    pytest.importorskip("weasyprint")
    root = full_project(copy_project(tmp_path / "proj"))
    c1, r1 = run_all(root)
    assert r1.ok, r1.message
    a = outputs_of(c1)
    shutil.rmtree(c1.output_dir)
    poison_caches(root)
    f = ParquetCache(root / "data" / "cache").get("fundamentals", ASOF)
    assert (pd.to_datetime(f["rcept_dt"]) > pd.Timestamp(ASOF)).sum() > len(
        D.FUNDS
    )  # 독살이 실제로 들어감
    c2, r2 = run_all(root)
    assert r2.ok, r2.message
    b = outputs_of(c2)
    assert sorted(a) == sorted(b)
    for name in a:
        assert a[name] == b[name], f"asof 이후 정보가 {name} 에 섞임"


# --------------------------------------------------------------------------- 2. 관문 경계값 (금융 트랙)
@pytest.mark.parametrize(
    ("column", "at", "just_bad", "gate"),
    [
        ("roe_mean", 0.08, 0.08 - 1e-6, "fin_roe_mean_min"),
        ("roe_std", 0.04, 0.04 + 1e-6, "fin_roe_std_max"),
        ("pbr", 1.5, 1.5 + 1e-6, "fin_pbr_max"),
        ("div_streak", 3.0, 2.0, "fin_dividend_streak_min"),
    ],
)
def test_financial_gate_boundaries(project, column, at, just_bad, gate):
    from anvil_hammer.anvil.gates import PASS, STATUS_FAIL, STATUS_PASS
    from anvil_hammer.config import load_config
    from test_anvil_gates import run

    rules = load_config(project).anvil_rules
    s, d = run(rules, {column: at}, "financial")
    assert d.loc[gate, "result"] == PASS and s["gate_status"] == STATUS_PASS
    s, d = run(rules, {column: just_bad}, "financial")
    assert d.loc[gate, "result"] == "fail" and s["gate_status"] == STATUS_FAIL


# --------------------------------------------------------------------------- 3. 원천 하나 강제 실패 → 끝까지
def test_one_source_forced_down_still_produces_report(project, monkeypatch):
    """ECOS 를 연결 오류로 죽이고 fetch → anvil → hammer → portfolio → report 를 한 번에 실행한다."""
    pytest.importorskip("weasyprint")
    pypdf = pytest.importorskip("pypdf")
    import test_fetch_stage as tf
    from anvil_hammer.config import FetchConfig, load_config
    from anvil_hammer.data import fetch as fetch_mod
    from fakes import FakeSession, make_env

    for k, v in tf.KEYS.items():
        monkeypatch.setenv(k, v)
    session = FakeSession(
        [
            ("data-dbg.krx.co.kr", tf.krx_handler),
            ("opendart.fss.or.kr", tf.dart_handler),
            ("ecos.bok.or.kr", requests.ConnectionError("강제 실패")),
            ("api.stlouisfed.org", tf.fred_handler),
            ("raw.githubusercontent.com", tf.fdr_desc_handler),
        ]
    )
    fetch = FetchConfig(
        price_lookback_days=2,
        price_anchor_years=1,
        krx_index_lookback_days=3,
        corp_actions_lookback_months=2,
    )
    env = make_env(project / "data", session, fetch=fetch, importer=tf.no_optional)
    ctx = pipeline.build_context(load_config(project), ASOF, "monthly")
    table = dict(pipeline.STAGES)
    table["fetch"] = lambda c: fetch_mod.fetch_stage(c, env)
    res = pipeline.run("run", ctx, stages=table)
    assert res.ok, res.message
    macro = ctx.artifacts["fetch"]["datasets"]["macro"]
    ecos = macro["groups"]["ecos"]
    assert ecos["status"] == "unavailable" and ecos["provenance"][0]["source"] == "ecos"
    assert "ktb_10y" in macro["series_missing"]
    for name in ("prices", "fundamentals"):  # 다른 원천은 그대로
        assert ctx.artifacts["fetch"]["datasets"][name]["status"] == "ok"
    assert ctx.artifacts["anvil"]["status"] == "ok"
    assert any("국고채 10년 결측" in n for n in ctx.artifacts["anvil"]["notes"])
    dash = pd.read_csv(ctx.output_dir / "tables" / "macro_dashboard.csv").set_index("id")
    assert dash.loc["ktb_10y", "status"] == "missing"
    r = pypdf.PdfReader(io.BytesIO((ctx.output_dir / "report.pdf").read_bytes()))
    text = "".join(p.extract_text() or "" for p in r.pages)
    assert "결측" in text and "—" in text
    assert np.isfinite(len(r.pages)) and len(r.pages) >= 8


# --------------------------------------------------------------------------- 4. 대조표가 낡지 않게
def test_validation_matrix_references_existing_tests():
    """docs/validation_matrix.md 에 적힌 `tests/파일.py::test_이름` 이 모두 실제로 있어야 한다."""
    import ast
    import re

    doc = (REPO / "docs" / "validation_matrix.md").read_text(encoding="utf-8")
    refs = sorted(set(re.findall(r"tests/(test_\w+\.py)::(test_\w+)", doc)))
    assert len(refs) > 60
    missing = []
    for fname, test in refs:
        path = REPO / "tests" / fname
        names = (
            {
                n.name
                for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                if isinstance(n, ast.FunctionDef)
            }
            if path.is_file()
            else set()
        )
        if test not in names:
            missing.append(f"{fname}::{test}")
    assert not missing, missing
