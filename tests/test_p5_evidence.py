"""P5 정성 근거 (§4.6) — 최대주주 어댑터(녹화 응답), 근거 표, 작성 초안(판정 필드 null), anvil 단계 연결."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
import yaml

from anvil_hammer import pipeline
from anvil_hammer.anvil import evidence as ev
from anvil_hammer.config import FetchConfig, QualitativeReview, load_config
from anvil_hammer.data import dart, dart_evidence
from anvil_hammer.data.base import FallbackChain
from anvil_hammer.errors import DataUnavailable, MissingCredentialError
from fakes import FakeSession, all_raw_names, corp_zip, fixture_json, make_env, ok

ASOF = date(2026, 11, 30)
KEY = "DartHolderKey0123456789abcdef0123456789abcd"
NODATA = fixture_json("dart/status_013.json")


def handler(url, params, headers):
    ep = url.rsplit("/", 1)[-1]
    if ep == "corpCode.xml":
        return ok(corp_zip())
    assert ep == "hyslrSttus.json"
    assert params["reprt_code"] == "11011" and params["crtfc_key"] == KEY
    if params["corp_code"] == "00000001" and params["bsns_year"] in ("2025", "2024"):
        obj = fixture_json("dart/hyslrSttus.json")
        if params["bsns_year"] == "2024":  # 한 해 전: 지분율이 더 낮았음
            for it in obj["list"]:
                it["trmend_posesn_stock_qota_rt"] = {"20.20": "19.00", "30.20": "28.50"}.get(
                    it["trmend_posesn_stock_qota_rt"], it["trmend_posesn_stock_qota_rt"]
                )
        return ok(obj)
    return ok(NODATA)


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv("DART_API_KEY", KEY)


def holders_env(tmp_path, **kw):
    session = FakeSession([("opendart.fss.or.kr", handler)])
    return make_env(tmp_path, session, fetch=FetchConfig(holders_years=3, **kw)), session


def test_summarize_holders_picks_largest_and_total():
    got = dart_evidence.summarize_holders(fixture_json("dart/hyslrSttus.json")["list"])
    assert got == {
        "rcept_no": "20260320000111",
        "largest_name": "샘플대표",
        "largest_ratio": 20.2,
        "total_ratio": 30.2,
    }
    assert dart_evidence.summarize_holders([]) is None


def test_holder_name_cell_wrap_is_cleaned():
    """실제 hyslrSttus 응답은 표 셀 폭 때문에 이름에 줄바꿈이 섞인다 (2026-11-30 첫 실행에서 확인)."""
    assert dart_evidence._clean_name("㈜영원무역\n홀딩스") == "㈜영원무역홀딩스"
    assert (
        dart_evidence._clean_name("Aphrodite Acquisition\nHoldings")
        == "Aphrodite Acquisition Holdings"
    )
    assert dart_evidence._clean_name("  정철 ") == "정철"


def test_latest_business_year():
    assert dart_evidence.latest_business_year(date(2026, 11, 30)) == 2025
    assert dart_evidence.latest_business_year(date(2026, 3, 31)) == 2024  # 사업보고서 제출 전


def test_holders_fetch_trend_and_no_key_in_raw(tmp_path, keyed):
    env, session = holders_env(tmp_path)
    df = dart_evidence.DartHolders(env).fetch(ASOF, tickers=["000010", "000020", "999999"])
    t = df[df["ticker"] == "000010"].set_index("fiscal_year")
    assert list(t.index) == [2024, 2025]  # 2023 은 자료 없음(013)
    assert (t.loc[2024, "largest_ratio"], t.loc[2025, "largest_ratio"]) == (19.0, 20.2)
    assert set(df["ticker"]) == {"000010"}  # 자료 없는 종목·고유번호 없는 종목은 행이 없다
    assert any("고유번호 없는 종목 1개" in n for n in df.attrs["notes"])
    # 키는 URL 에만 실리고 raw 파일 이름에는 섞이지 않는다
    assert all(KEY not in n for n in all_raw_names(tmp_path / "raw"))
    assert "hyslr_00000001_2025.json" in "".join(all_raw_names(tmp_path / "raw"))


def test_holders_chain_falls_back_to_cache_without_key(tmp_path):
    env, _ = holders_env(tmp_path)
    prev = dart_evidence.holders_frame(
        [
            {
                "ticker": "000010",
                "fiscal_year": 2025,
                "rcept_no": "x",
                "largest_name": "a",
                "largest_ratio": 20.0,
                "total_ratio": 30.0,
            }
        ]
    )
    env.cache.put("holders", date(2026, 10, 30), prev)
    chain = FallbackChain(
        "holders", [dart_evidence.DartHolders(env), dart_evidence.CachedHolders(env)]
    )
    res = chain.fetch(ASOF, tickers=["000010"])  # 키 없음 → 캐시
    assert res.source == "cache" and res.used_fallback
    assert "MissingCredentialError" in res.provenance[0].reason


def test_holders_all_fail_is_unavailable(tmp_path):
    env, _ = holders_env(tmp_path)
    chain = FallbackChain(
        "holders", [dart_evidence.DartHolders(env), dart_evidence.CachedHolders(env)]
    )
    with pytest.raises(DataUnavailable):
        chain.fetch(ASOF, tickers=["000010"])
    with pytest.raises(MissingCredentialError):
        dart_evidence.DartHolders(env).fetch(ASOF, tickers=["000010"])


def test_spin_off_disclosure_classified():
    assert dart.classify("주요사항보고서(회사분할결정)") == ("spin_off", False)
    assert dart.classify("[기재정정]주요사항보고서(회사분할결정)") == ("spin_off", True)
    assert dart.classify("주요사항보고서(회사분할합병결정)")[0] is None
    assert "spin_off" not in dart.ACTION_TYPE.values()  # corp_actions 계약은 그대로


# --------------------------------------------------------------------------- 근거 표·초안
def _fund():
    from anvil_hammer.data.schemas import FUNDAMENTALS

    rows = [
        (2024, "20250320000099", "2025-03-20"),
        (2025, "20260320000111", "2026-03-20"),
        (2025, "20260410000222", "2026-04-10"),  # 정정 — 최신 정정본의 접수번호를 써야 한다
    ]
    df = pd.DataFrame({c: [float("nan")] * len(rows) for c in FUNDAMENTALS.column_names})
    df["ticker"] = "000010"
    df["fiscal_q"] = 4
    df["fiscal_year"] = [r[0] for r in rows]
    df["rcept_dt"] = pd.to_datetime([r[2] for r in rows])
    df["rcept_no"] = [r[1] for r in rows]
    return df


def _actions():
    return pd.DataFrame(
        {
            "ticker": ["000010", "000010", "000010", "000020"],
            "date": pd.to_datetime(["2026-05-04", "2026-08-10", "2026-09-01", "2026-06-01"]),
            "type": ["buyback", "buyback", "cancel", "issue"],
            "amount": [2e9, 3e9, None, 1e10],
            "shares": [1.0, 2.0, None, 5.0],
        }
    )


def _disc():
    return pd.DataFrame(
        {
            "ticker": ["000010", "000020", "000020"],
            "rcept_dt": pd.to_datetime(["2026-10-01", "2026-07-01", "2026-07-02"]),
            "rcept_no": ["a", "b", "c"],
            "category": ["value_up", "spin_off", "spin_off"],
            "report_nm": ["x", "y", "[기재정정]y"],
            "is_amendment": [False, False, True],
        }
    )


def _holders():
    return dart_evidence.holders_frame(
        [
            {
                "ticker": "000010",
                "fiscal_year": 2024,
                "rcept_no": "r",
                "largest_name": "샘플대표",
                "largest_ratio": 19.0,
                "total_ratio": 28.5,
            },
            {
                "ticker": "000010",
                "fiscal_year": 2025,
                "rcept_no": "r",
                "largest_name": "샘플대표",
                "largest_ratio": 20.2,
                "total_ratio": 30.2,
            },
        ]
    )


def test_build_evidence_contents():
    out = ev.build_evidence(
        ["000020", "000010"],
        {"000010": "샘플전자", "000020": "샘플바이오"},
        _fund(),
        _actions(),
        _disc(),
        _holders(),
        ASOF,
        5,
    )
    assert list(out.columns) == ev.EVIDENCE_COLUMNS and out["ticker"].tolist() == [
        "000010",
        "000020",
    ]
    a, b = (r for r in out.to_dict("records"))
    assert a["business_report_url"] == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260410000222"
    assert (a["business_report_fy"], a["business_report_rcept_dt"]) == (2025, "2026-04-10")
    assert a["holder_trend"] == "2024 19.0% → 2025 20.2%" and a["holder_change_pp"] == 1.2
    assert (a["buyback_count"], a["buyback_amount"], a["last_buyback"]) == (2, 5e9, "2026-08-10")
    assert (a["cancel_count"], a["last_cancel"]) == (1, "2026-09-01")
    assert a["value_up"] is True and a["value_up_date"] == "2026-10-01"
    # 종목 b: 유상증자·분할(정정공시는 건수에서 제외), 근거 없는 항목은 0건·None
    assert (b["issue_count"], b["last_issue"]) == (1, "2026-06-01")
    assert (b["spin_off_count"], b["last_spin_off"]) == (1, "2026-07-01")
    assert b["business_report_url"] is None and b["holder_trend"] is None
    assert a["related_party_note"] == ev.RELATED_PARTY_NOTE


def test_build_evidence_without_optional_data():
    out = ev.build_evidence(["000010"], {}, None, None, None, None, ASOF, 5)
    r = out.to_dict("records")[0]
    assert r["business_report_url"] is None and r["buyback_count"] == 0 and r["value_up"] is False
    assert any("DART 조회 결측" in line for line in ev.evidence_lines(r))


def test_draft_yaml_has_evidence_but_no_judgment():
    out = ev.build_evidence(
        ["000010"], {"000010": "샘플전자"}, _fund(), _actions(), _disc(), _holders(), ASOF, 5
    )
    row = out.to_dict("records")[0]
    text = ev.draft_yaml(row, ASOF, has_file=False)
    assert text.startswith("# 정성 체크리스트 초안") and "rcpNo=20260410000222" in text
    assert "2024 19.0% → 2025 20.2%" in text and "밸류업" in text
    data = yaml.safe_load(text)
    review = QualitativeReview(**data)  # 사용자가 복사해 그대로 쓸 수 있는 형식
    assert data["ticker"] == "000010" and review.is_complete is False
    for f in ev.JUDGMENT_FIELDS:
        assert getattr(review, f) is None, f
    assert review.moat_type == [] and review.sell_triggers == [] and review.business_summary == ""
    assert "덮어쓰지 말고" in ev.draft_yaml(row, ASOF, has_file=True)


def test_write_drafts_replaces_stale_files(tmp_path):
    out = ev.build_evidence(["000010", "000020"], {}, None, None, None, None, ASOF, 5)
    d = tmp_path / ev.DRAFTS_DIR
    d.mkdir()
    (d / "stale.yaml").write_text("x", encoding="utf-8")
    written = ev.write_drafts(tmp_path, out, ["000020", "000010"], {}, ASOF)
    assert written == ["000010", "000020"]
    assert sorted(p.name for p in d.iterdir()) == ["000010.yaml", "000020.yaml"]


# --------------------------------------------------------------------------- anvil 단계 연결
def _anvil_ctx(root):
    import anvil_data as D

    D.write_project(root)
    cfg = load_config(root, asof=D.ASOF)
    return pipeline.build_context(cfg, D.ASOF, "monthly")


def test_anvil_stage_writes_evidence_table_and_drafts(project):
    ctx = _anvil_ctx(project)
    pipeline.STAGES["anvil"](ctx)  # 키 없음 → 최대주주는 결측으로 두고 계속
    table = pd.read_csv(ctx.output_dir / ev.EVIDENCE_TABLE, dtype={"ticker": str})
    assert list(table.columns) == ev.EVIDENCE_COLUMNS
    info = ctx.artifacts["anvil"]["evidence"]
    assert info["holders"]["status"] == "unavailable"
    cand = pd.read_csv(ctx.output_dir / "tables/anvil_candidates.csv", dtype={"ticker": str})
    assert set(table["ticker"]) == set(cand["ticker"])  # 후보(top_n 이내) 전부
    # 정성 완료 종목(100000)은 초안 없음, 미완료 종목만 초안
    drafts = {p.stem for p in (ctx.output_dir / ev.DRAFTS_DIR).glob("*.yaml")}
    done = set(cand.loc[cand["qualitative_complete"], "ticker"])
    assert drafts == set(cand["ticker"]) - done and drafts and done
    for p in (ctx.output_dir / ev.DRAFTS_DIR).glob("*.yaml"):
        r = QualitativeReview(**yaml.safe_load(p.read_text(encoding="utf-8")))
        assert not r.is_complete
    # 사용자 파일은 손대지 않는다
    assert (project / "qualitative" / "100000.yaml").read_text(encoding="utf-8").count(
        "reviewed_at"
    ) == 1
    assert info["drafts"] == sorted(drafts)


def test_anvil_stage_evidence_is_deterministic(project):
    ctx = _anvil_ctx(project)

    def files():
        keep = [
            ctx.output_dir / ev.EVIDENCE_TABLE,
            *(ctx.output_dir / ev.DRAFTS_DIR).glob("*.yaml"),
        ]
        return {p.name: p.read_bytes() for p in keep}

    pipeline.STAGES["anvil"](ctx)
    first = files()
    pipeline.STAGES["anvil"](ctx)
    assert files() == first and len(first) >= 2
