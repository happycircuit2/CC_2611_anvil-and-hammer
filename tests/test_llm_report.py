"""LLM 정성 판정이 보고서에 어떻게 보이는지 (ADR-0009) — 가짜 Claude 응답으로 run 전체를 돌린다."""

from __future__ import annotations

import pandas as pd
import pytest

pytest.importorskip("weasyprint")

from anvil_hammer.anvil import evidence as ev  # noqa: E402
from anvil_hammer.anvil import llm_judge as lj  # noqa: E402
from anvil_hammer.data import dart_document as dd  # noqa: E402
from report_data import full_project, run_all  # noqa: E402
from test_llm_judge import FakeClient, item, judgment, report_zip  # noqa: E402

AAA = "100000"  # 사용자 완료 파일이 있는 종목


@pytest.fixture
def llm_report(project, monkeypatch):
    full_project(project)

    # 테스트 재무에는 접수번호가 없어 근거 사업보고서를 만들어 준다
    def reports(fundamentals, asof):
        tickers = sorted(set(fundamentals["ticker"].astype(str)))
        return {
            t: {"rcept_no": f"20260310{t}", "rcept_dt": "2026-03-10", "fy": 2025} for t in tickers
        }

    monkeypatch.setattr(ev, "business_reports", reports)
    monkeypatch.setattr(dd, "fetch_document", lambda api, no, asof: report_zip(rcept_no=no))
    bad = judgment(governance_risk=item("high", "최대주주 및 특수관계인의 지분율은 30.2%입니다."))
    client = FakeClient(default=("end_turn", bad))
    monkeypatch.setattr(lj, "CLIENT_FACTORY", lambda cfg: client)
    ctx, res = run_all(project)
    assert res.ok, res.message
    return ctx, client


def test_report_shows_llm_judgments_as_unreviewed(llm_report):
    ctx, client = llm_report
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    assert client.calls
    assert "LLM 판정(사람 미검토)" in html and "정성 경고" in html and "지배구조 위험 높음" in html
    assert "LLM 이 제안한 매도 점검 조건(기록되지 않음" in html
    s9 = html.split("9. 사용자 체크리스트")[1].split("부록 A")[0]
    assert "LLM 판정 확인 권장" in s9 and "qualitative_llm/" in s9
    unrev = s9.split("정성 검토 미완료 종목")[1].split("LLM 판정 확인 권장")[0]
    llm = s9.split("LLM 판정 확인 권장")[1].split("활성화 대기 가설")[0]
    for tk in ctx.artifacts["anvil"]["llm_judge"]["judged"]:  # 두 목록에 중복으로 싣지 않는다
        assert not (tk in unrev and tk in llm)
    assert "사업보고서 2025년" in html and "2,025" not in html
    assert "사람이 검토하지 않은 LLM 판정은 25% 감액" in html
    assert "LLM 정성 판정은 과거 시점의 판단을 재현할 수 없어" in html or "부록 B" not in html
    pf = pd.read_csv(ctx.output_dir / "tables/portfolio_proposal.csv", dtype={"id": str})
    notes = pf.set_index("id")["note"].fillna("")
    llm_ids = [i for i, n in notes.items() if "LLM 판정(사람 미검토)" in n]
    assert llm_ids and AAA not in llm_ids
    # 제외는 사용자가 기록한 매도 조건(AAA)뿐 — LLM 제안 매도 조건으로는 제외되지 않는다
    trig = {
        x["ticker"]
        for x in ctx.artifacts["portfolio"].get("excluded") or []
        if x.get("reason") == "정성 매도 조건 발동"
    }
    assert trig <= {AAA}
