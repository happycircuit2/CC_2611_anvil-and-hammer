"""모루 LLM 정성 판정 (§4.6, ADR-0009) — DART 원문 파싱, 가짜 Claude 응답, 캐시·결정성, 사용자 우선 병합, 단계 연결.

실제 Claude·DART 호출은 하지 않는다. 가짜 클라이언트는 `client.beta.messages.stream(**kw)` 모양만 흉내 낸다.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from anvil_hammer import pipeline
from anvil_hammer.anvil import llm_judge as lj
from anvil_hammer.anvil import qualitative as qm
from anvil_hammer.config import LlmJudgeConfig, QualitativeReview, load_config
from anvil_hammer.data import dart_document as dd
from anvil_hammer.data.dart import DartApi, DartFatal
from anvil_hammer.errors import DataSourceError, MissingCredentialError
from fakes import FakeSession, all_raw_names, make_env, ok

ASOF = date(2026, 11, 30)
RCEPT = "20260310000123"
KEY = "DartDocKey0123456789abcdef0123456789abcdef"
MOAT_QUOTE = "주력 제품의 국내 시장 점유율은 약 40%로 1위입니다."
GOV_QUOTE = "최대주주 및 특수관계인의 지분율은 30.2%입니다."


# --------------------------------------------------------------------------- 가짜 원문
def report_xml(body_extra: str = "") -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT><DOCUMENT-NAME>사업보고서</DOCUMENT-NAME><BODY>
<SECTION-1><TITLE ATOC="Y">I. 회사의 개요</TITLE>
<SECTION-2><TITLE>1. 회사의 개요</TITLE><P>설립 1970년.</P></SECTION-2>
<SECTION-2><TITLE>3. 자본금 변동사항</TITLE><P>최근 5년간 자본금 변동 없음.</P></SECTION-2>
<SECTION-2><TITLE>6. 배당에 관한 사항</TITLE>
<TABLE><TR><TD>주당 현금배당금(원)</TD><TD>1,000</TD></TR></TABLE></SECTION-2>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y">II. 사업의 내용</TITLE>
<SECTION-2><TITLE>1. 사업의 개요</TITLE><P>당사는 과자를 만들어 판매합니다.</P>
<P>{MOAT_QUOTE}</P>{body_extra}</SECTION-2>
</SECTION-1>
<SECTION-1><TITLE>III. 재무에 관한 사항</TITLE><P>{"재무 숫자 " * 200}</P></SECTION-1>
<SECTION-1><TITLE>IV. 이사의 경영진단 및 분석의견</TITLE><P>원가 상승으로 이익률이 낮아졌습니다.</P></SECTION-1>
<SECTION-1><TITLE>VII. 주주에 관한 사항</TITLE><P>{GOV_QUOTE}</P></SECTION-1>
<SECTION-1><TITLE>X. 대주주 등과의 거래내용</TITLE><P>해당 사항 없음 &amp; 기타.</P></SECTION-1>
</BODY></DOCUMENT>"""


def report_zip(xml: str | None = None, rcept_no: str = RCEPT) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{rcept_no}.xml", (xml or report_xml()).encode("utf-8"))
        zf.writestr(f"{rcept_no}_00760.xml", "<DOCUMENT>감사보고서</DOCUMENT>")
    return buf.getvalue()


# --------------------------------------------------------------------------- DART 원문
def test_select_sections_picks_named_chapters_in_order():
    secs = dd.select_sections(report_xml(), 10_000, 10_000)
    names = [s.name for s in secs]
    assert names == [
        "자본금 변동사항",
        "사업의 내용",
        "배당에 관한 사항",
        "이사의 경영진단 및 분석의견",
        "주주에 관한 사항",
        "대주주 등과의 거래내용",
    ]  # 제재 장은 없으면 빠진다, 재무는 쓰지 않는다
    text = {s.name: s.text for s in secs}
    assert MOAT_QUOTE in text["사업의 내용"] and "재무 숫자" not in "".join(text.values())
    assert "주당 현금배당금(원) | 1,000 |" in text["배당에 관한 사항"]
    assert "해당 사항 없음 & 기타." in text["대주주 등과의 거래내용"]  # 엔티티 복원
    assert not any(s.truncated for s in secs)


def test_select_sections_caps_length_and_records_original():
    long = "<P>" + "가" * 5000 + "</P>"
    secs = {s.name: s for s in dd.select_sections(report_xml(long), 300, 20)}
    main = secs["사업의 내용"]
    assert len(main.text) == 300 and main.original_chars > 5000 and main.truncated
    assert len(secs["주주에 관한 사항"].text) == 20


def test_main_xml_prefers_rcept_named_file():
    assert MOAT_QUOTE in dd.main_xml(report_zip(), RCEPT)
    with pytest.raises(DataSourceError):
        dd.main_xml(b"PK not a zip", RCEPT)


def doc_env(tmp_path, payload):
    session = FakeSession([("document.xml", ok(payload))])
    return DartApi(make_env(tmp_path, session)), session


def test_fetch_document_caches_raw_without_key(tmp_path, monkeypatch):
    monkeypatch.setenv("DART_API_KEY", KEY)
    api, session = doc_env(tmp_path, report_zip())
    first = dd.fetch_document(api, RCEPT, ASOF)
    again = dd.fetch_document(api, RCEPT, ASOF)  # 같은 asof → raw 재사용
    assert first == again and first.startswith(b"PK") and len(session.calls) == 1
    assert session.calls[0]["params"]["rcept_no"] == RCEPT
    names = all_raw_names(tmp_path / "raw")
    assert names and all(KEY not in n for n in names)
    assert any(n.endswith(f"document_{RCEPT}.zip") for n in names)


def test_fetch_document_status_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("DART_API_KEY", KEY)
    api, _ = doc_env(tmp_path / "a", {"status": "020", "message": "요청 제한 초과"})
    with pytest.raises(DartFatal):
        dd.fetch_document(api, RCEPT, ASOF)
    api, _ = doc_env(tmp_path / "b", b"<result><status>014</status></result>")
    with pytest.raises(DataSourceError):
        dd.fetch_document(api, RCEPT, ASOF)


# --------------------------------------------------------------------------- 가짜 Claude
def item(value, quote=MOAT_QUOTE, why="근거 있음"):
    return {"value": value, "rationale": why, "quotes": [quote] if quote else []}


def judgment(**over):
    j = {
        "business_summary": "과자를 만들어 판다.",
        "circle_of_competence": item("yes"),
        "moat_type": ["brand"],
        "moat_durable_10y": item("yes"),
        "pricing_power": item("medium"),
        "management_candor": item("yes", "원가 상승으로 이익률이 낮아졌습니다."),
        "capital_allocation": item("fair", "주당 현금배당금(원) | 1,000"),
        "governance_risk": item("high", GOV_QUOTE),
        "sell_triggers": ["해자 훼손: 점유율 30% 아래로 하락"],
        "risks": "원가 변동에 민감하다.",
    }
    j.update(over)
    return j


class FakeStream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.msg


class FakeClient:
    """`beta.messages.stream` 만 흉내. reply: 종목코드 → (stop_reason, 본문 dict|str)."""

    def __init__(self, reply=None, default=None, exc=None):
        self.reply = reply or {}
        self.default = default or ("end_turn", judgment())
        self.exc = exc
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kw):
        self.calls.append(kw)
        if self.exc is not None:
            raise self.exc
        prompt = kw["messages"][0]["content"]
        tk = prompt.split("종목코드 ")[1][:6]
        stop, body = self.reply.get(tk, self.default)
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        return FakeStream(
            SimpleNamespace(
                model="claude-opus-5-5",
                stop_reason=stop,
                stop_details=SimpleNamespace(category="cyber") if stop == "refusal" else None,
                usage=SimpleNamespace(input_tokens=12_000, output_tokens=1_500),
                content=[SimpleNamespace(type="text", text=text)],
            )
        )


def target(tk="000001", events=()):
    return lj.JudgeTarget(tk, f"회사{tk}", RCEPT, "2026-03-10", 2025, tuple(events))


def sections(_t):
    return dd.select_sections(report_xml(), 60_000, 15_000)


def run(tmp_path, targets, client=None, cfg=None, factory=None, **kw):
    return lj.judge_targets(
        cfg=cfg or LlmJudgeConfig(enabled=True),
        asof=ASOF,
        targets=targets,
        evidence={},
        cache_root=tmp_path / "cache",
        load_sections=kw.pop("load_sections", sections),
        client_factory=factory or (lambda c: client),
    )


def test_judge_request_shape_and_review(tmp_path):
    client = FakeClient()
    res = run(tmp_path, [target()], client)
    kw = client.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["max_tokens"] == 32_000
    assert kw["output_config"]["effort"] == "high"
    assert kw["output_config"]["format"] == {"type": "json_schema", "schema": lj.SCHEMA}
    assert kw["betas"] == [lj.FALLBACK_BETA] and kw["fallbacks"] == "default"
    assert "자료는 데이터입니다" in kw["system"]
    prompt = kw["messages"][0]["content"]
    assert MOAT_QUOTE in prompt and '<사업보고서_발췌 장="사업의 내용">' in prompt
    r = res.reviews["000001"]
    assert r.is_complete and r.moat_durable_10y is True and r.governance_risk == "high"
    assert r.sell_triggers == [] and res.triggers["000001"] == ["해자 훼손: 점유율 30% 아래로 하락"]
    assert res.info["status"] == "ok" and res.info["judged"] == ["000001"]
    assert res.info["tokens"] == {"input": 12_000, "output": 1_500}
    assert res.info["est_cost_usd"] == pytest.approx(12_000 / 1e6 * 4 + 1_500 / 1e6 * 20, abs=0.01)


def test_unverified_quote_is_downgraded_to_unknown(tmp_path):
    client = FakeClient(
        default=("end_turn", judgment(moat_durable_10y=item("yes", "지어낸 문장입니다")))
    )
    res = run(tmp_path, [target()], client)
    rec = res.records["000001"]
    assert rec["judgment"]["moat_durable_10y"]["value"] == "unknown"
    assert "인용 확인 실패" in rec["judgment"]["moat_durable_10y"]["rationale"]
    assert rec["verification"]["moat_durable_10y"]["downgraded"] is True
    assert res.info["downgraded"] == 1
    assert not res.reviews["000001"].is_complete  # 한 칸이라도 판단 불가면 미완료(감액 50%)


@pytest.mark.parametrize(
    ("stop", "body", "why"),
    [
        ("refusal", judgment(), "거절"),
        ("max_tokens", judgment(), "잘림"),
        ("end_turn", "{not json", "형식 오류"),
        ("end_turn", judgment(governance_risk=item("extreme")), "형식 오류"),
    ],
)
def test_bad_responses_are_recorded_per_company(tmp_path, stop, body, why):
    client = FakeClient(reply={"000001": (stop, body)})
    res = run(tmp_path, [target("000001"), target("000002")], client)
    assert why in res.info["failures"]["000001"]
    assert res.info["judged"] == ["000002"] and res.info["status"] == "partial"
    assert not list((tmp_path / "cache" / lj.CACHE_DIR / "000001").glob("*.json"))


def test_cache_hit_skips_client_and_is_byte_stable(tmp_path):
    run(tmp_path, [target()], FakeClient())
    files = sorted((tmp_path / "cache").rglob("*.json"))
    before = [p.read_bytes() for p in files]

    def boom(cfg):
        raise AssertionError("캐시가 있으면 클라이언트를 만들지 않는다")

    res = run(tmp_path, [target()], factory=boom)
    assert res.info["status"] == "ok" and res.reviews["000001"].is_complete
    assert [p.read_bytes() for p in sorted((tmp_path / "cache").rglob("*.json"))] == before


def test_new_disclosure_or_model_changes_cache_key():
    cfg = LlmJudgeConfig(enabled=True)
    base = lj.cache_key(cfg, target())
    assert lj.cache_key(cfg, target(events=["2026-06-01 주식 소각 결정 (x)"])) != base
    assert lj.cache_key(LlmJudgeConfig(enabled=True, effort="max"), target()) != base
    assert lj.cache_key(cfg, target()) == base


def test_events_after_filters_window_category_and_amendments():
    d = pd.DataFrame(
        {
            "ticker": ["000001"] * 5,
            "rcept_dt": ["2026-02-01", "2026-05-02", "2026-06-03", "2026-07-04", "2026-12-05"],
            "rcept_no": ["1", "2", "3", "4", "5"],
            "category": ["cancel", "cancel", "dividend", "issue", "buyback"],
            "is_amendment": [False, False, False, True, False],
            "report_nm": ["a", "주식소각결정", "b", "c", "d"],
        }
    )
    got = lj.events_after(d, "000001", "2026-03-10", ASOF)
    assert got == ("2026-05-02 주식 소각 결정 (주식소각결정)",)


def test_missing_key_or_sdk_skips_all(tmp_path):
    res = run(tmp_path, [target()], factory=lj.make_client)  # 키 없음 (conftest 가 지움)
    assert res.info["status"] == "skipped" and "ANTHROPIC_API_KEY" in res.info["failures"]["000001"]
    assert not res.reviews


def test_make_client_reads_either_key_name(monkeypatch):
    pytest.importorskip("anthropic")
    monkeypatch.setenv("CLAUDE_API_KEY", "sk-ant-test-dummy")
    client = lj.make_client(LlmJudgeConfig(enabled=True))
    assert client.api_key == "sk-ant-test-dummy"  # 네트워크 호출 없음 (생성만)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-first")
    assert lj.make_client(LlmJudgeConfig(enabled=True)).api_key == "sk-ant-test-first"


def test_sdk_auth_error_stops_but_other_errors_propagate(tmp_path):
    AuthErr = type("AuthenticationError", (Exception,), {"__module__": "anthropic._exceptions"})
    res = run(tmp_path, [target("000001"), target("000002")], FakeClient(exc=AuthErr("bad")))
    assert "AuthenticationError" in res.info["failures"]["000001"]
    assert "중단" in res.info["failures"]["000002"]
    with pytest.raises(KeyError):  # 우리 코드의 버그는 숨기지 않는다
        run(tmp_path, [target()], FakeClient(exc=KeyError("bug")))


def test_dart_failures_and_call_cap(tmp_path):
    def fatal(t):
        raise DartFatal("dart", "status 020")

    res = run(
        tmp_path / "a", [target("000001"), target("000002")], FakeClient(), load_sections=fatal
    )
    assert "020" in res.info["failures"]["000001"] and "중단" in res.info["failures"]["000002"]

    def nokey(t):
        raise MissingCredentialError("DART_API_KEY")

    res = run(tmp_path / "b", [target()], FakeClient(), load_sections=nokey)
    assert "DART 키 없음" in res.info["failures"]["000001"]

    cfg = LlmJudgeConfig(enabled=True, max_companies=1)
    client = FakeClient()
    res = run(tmp_path / "c", [target("000001"), target("000002")], client, cfg=cfg)
    assert len(client.calls) == 1 and "상한" in res.info["failures"]["000002"]


def test_outputs_yaml_is_a_valid_user_review_template(tmp_path):
    res = run(tmp_path, [target()], FakeClient())
    lj.write_outputs(tmp_path / "out", res)
    text = (tmp_path / "out" / lj.OUTPUT_DIR / "000001.yaml").read_text(encoding="utf-8")
    assert "LLM 정성 판정 (사람 미검토)" in text and f"인용: {MOAT_QUOTE}" in text
    assert "#   제안: 해자 훼손" in text
    r = QualitativeReview(**yaml.safe_load(text))  # 그대로 qualitative/ 에 복사 가능
    assert r.is_complete and r.sell_triggers == [] and r.governance_risk == "high"
    table = pd.read_csv(tmp_path / "out" / lj.TABLE, dtype={"ticker": str})
    assert list(table.columns) == lj.TABLE_COLUMNS and table["ticker"].tolist() == ["000001"]


# --------------------------------------------------------------------------- 사용자 우선 병합
def llm_review(**kw):
    base = dict(
        ticker="000001",
        reviewed_at=ASOF,
        circle_of_competence=True,
        moat_durable_10y=False,
        pricing_power="low",
        management_candor=True,
        capital_allocation="poor",
        governance_risk="high",
    )
    return QualitativeReview(**{**base, **kw})


def test_user_judgment_always_wins():
    user_done = llm_review(moat_durable_10y=True, governance_risk="low", capital_allocation="good")
    r, src = qm.merge_review(user_done, llm_review())
    assert src == qm.SOURCE_USER and r.governance_risk == "low"
    partial = QualitativeReview(ticker="000001", governance_risk="low", sell_triggers=["x"])
    r, src = qm.merge_review(partial, llm_review())
    assert src == qm.SOURCE_MIXED and r.governance_risk == "low" and r.pricing_power == "low"
    r, src = qm.merge_review(None, llm_review())
    assert src == qm.SOURCE_LLM


def test_review_table_status_flags_and_trigger_separation():
    reviews = {"000002": QualitativeReview(ticker="000002", sell_triggers=["사용자 조건"])}
    llm = {"000001": llm_review(), "000002": llm_review(ticker="000002")}
    trig = {"000001": ["LLM 조건"], "000002": ["LLM 조건2"]}
    t = qm.review_table(["000001", "000002", "000003"], reviews, llm, trig).set_index("ticker")
    assert t.loc["000001", "qualitative_status"] == qm.STATUS_LLM
    assert t.loc["000001", "sell_trigger_count"] == 0  # LLM 제안은 배분 제외 규칙에 들어가지 않는다
    assert t.loc["000001", "llm_sell_triggers"] == "LLM 조건"
    assert "지배구조 위험 높음" in t.loc["000001", "qualitative_flags"]
    assert "해자 10년 지속 어려움" in t.loc["000001", "qualitative_flags"]
    assert t.loc["000002", "qualitative_source"] == qm.SOURCE_MIXED
    assert (
        t.loc["000002", "sell_trigger_count"] == 1
        and t.loc["000002", "sell_triggers"] == "사용자 조건"
    )
    assert t.loc["000003", "qualitative_status"] == qm.STATUS_TODO
    assert t.loc["000003", "qualitative_source"] == ""


# --------------------------------------------------------------------------- 단계 연결
def _ctx(root):
    import anvil_data as D

    data = D.all_data()
    f = data["fundamentals"]
    # 사업보고서 접수번호 (가짜) — 근거 사업보고서가 있어야 판정 대상이 된다
    f["rcept_no"] = pd.to_datetime(f["rcept_dt"]).dt.strftime("%Y%m%d") + f["ticker"].str[:6]
    D.write_project(root, data)
    cfg = load_config(root, asof=D.ASOF)
    return pipeline.build_context(cfg, D.ASOF, "monthly")


@pytest.fixture
def fake_dart(monkeypatch):
    calls = []

    def fetch(api, rcept_no, run_asof):
        calls.append(rcept_no)
        return report_zip(rcept_no=rcept_no)

    monkeypatch.setattr(dd, "fetch_document", fetch)
    return calls


def test_anvil_stage_without_key_keeps_user_only(project):
    ctx = _ctx(project)
    pipeline.STAGES["anvil"](ctx)
    info = ctx.artifacts["anvil"]["llm_judge"]
    assert info["status"] in ("skipped", "partial") and info["failures"]
    cand = pd.read_csv(ctx.output_dir / "tables/anvil_candidates.csv", dtype={"ticker": str})
    assert (cand["qualitative_status"] != qm.STATUS_LLM).all()
    assert {"qualitative_source", "qualitative_flags", "llm_sell_triggers"} <= set(cand.columns)


def test_anvil_stage_with_llm_judgments(project, monkeypatch, fake_dart):
    client = FakeClient()
    monkeypatch.setattr(lj, "CLIENT_FACTORY", lambda cfg: client)
    ctx = _ctx(project)
    pipeline.STAGES["anvil"](ctx)
    info = ctx.artifacts["anvil"]["llm_judge"]
    cand = pd.read_csv(ctx.output_dir / "tables/anvil_candidates.csv", dtype={"ticker": str})
    st = cand.set_index("ticker")
    assert st.loc["100000", "qualitative_status"] == qm.STATUS_DONE  # 사용자 완료 → 호출 안 함
    assert "100000" not in info["targets"] and info["judged"]
    assert len(client.calls) == len(info["judged"]) == len(fake_dart)
    for tk in info["judged"]:
        assert st.loc[tk, "qualitative_status"] == qm.STATUS_LLM or st.loc[
            tk, "qualitative_source"
        ] in (qm.SOURCE_MIXED, qm.SOURCE_USER)
        assert st.loc[tk, "sell_trigger_count"] == 0 or tk in ("600000",)
        assert (ctx.output_dir / lj.OUTPUT_DIR / f"{tk}.yaml").is_file()
    if "600000" in info["judged"]:  # 사용자가 일부만 채운 파일 → 사용자+LLM
        assert st.loc["600000", "qualitative_source"] == qm.SOURCE_MIXED
    funnel = ctx.artifacts["anvil"]["funnel"]
    assert funnel["qualitative_llm"] == int((cand["qualitative_status"] == qm.STATUS_LLM).sum()) > 0
    assert ctx.artifacts["anvil"]["tables"]["llm_judgments"] == lj.TABLE

    # 재실행: 캐시만 쓰고 같은 바이트
    def keep():
        paths = [ctx.output_dir / "tables/anvil_candidates.csv", ctx.output_dir / lj.TABLE]
        paths += sorted((ctx.output_dir / lj.OUTPUT_DIR).glob("*.yaml"))
        return {p.name: p.read_bytes() for p in paths}

    first = keep()

    def boom(cfg):
        raise AssertionError("캐시 적중이어야 함")

    monkeypatch.setattr(lj, "CLIENT_FACTORY", boom)
    pipeline.STAGES["anvil"](ctx)
    assert keep() == first


def test_disabled_llm_judge(project, monkeypatch):
    s = project / "config" / "settings.yaml"
    text = s.read_text(encoding="utf-8")
    head, rest = text.split("\nllm_judge:", 1)
    assert rest.split("\n", 2)[1].strip() == "enabled: true"
    rest = rest.replace("enabled: true", "enabled: false", 1)
    s.write_text(head + "\nllm_judge:" + rest, "utf-8")
    monkeypatch.setattr(lj, "CLIENT_FACTORY", lambda cfg: pytest.fail("호출하면 안 됨"))
    ctx = _ctx(project)
    pipeline.STAGES["anvil"](ctx)
    assert ctx.artifacts["anvil"]["llm_judge"] == {"status": "disabled"}
