"""망치 LLM 가설이 보고서·배분에 어떻게 보이는지 (ADR-0010) — 가짜 Claude 응답으로 run 전체를 돌린다."""

from __future__ import annotations

import pandas as pd
import pytest

pytest.importorskip("weasyprint")

from anvil_hammer.hammer import llm_theses as lt  # noqa: E402
from report_data import full_project, run_all  # noqa: E402
from test_hammer_llm import URL1, FakeClient, decision, kospi_thesis  # noqa: E402


@pytest.fixture
def hammer_llm_report(project, monkeypatch):
    full_project(project)
    client = FakeClient(dec=decision([kospi_thesis()]))
    monkeypatch.setattr(lt, "CLIENT_FACTORY", lambda cfg: client)
    ctx, res = run_all(project)
    assert res.ok, res.message
    return ctx, client


def test_report_marks_llm_theses_and_shows_sources(hammer_llm_report):
    ctx, client = hammer_llm_report
    assert client.research_calls and client.decision_calls
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    s3 = html.split("3. 망치: 가설 카드")[1].split("4. 망치: 가설 성적표")[0]
    assert "LLM 가설(사람 미검토)" in s3 and "L-20261130-01" in s3
    assert "LLM 근거" in s3 and URL1 in s3
    s2 = html.split("2. 매크로 대시보드")[1].split("3. 망치: 가설 카드")[0]
    assert "LLM 판단(사람 미검토)" in s2 and "충돌 있음" in s2
    s9 = html.split("9. 사용자 체크리스트")[1].split("부록 A. 방법론")[0]
    assert "LLM 가설 확인 권장 (1개" in s9 and "hammer/llm/theses/L-20261130-01.yaml" in s9
    assert "LLM 판단: 충돌 있음" in s9
    apx = html.split("부록 A. 방법론")[1]
    assert "망치 LLM 조사 출처" in apx and URL1 in apx and "망치 LLM 가설" in apx
    pf = pd.read_csv(ctx.output_dir / "tables/portfolio_proposal.csv", dtype={"id": str})
    row = pf[pf["id"] == "L-20261130-01"]
    if len(row):  # 비중이 있으면 배분표 비고에 표시
        assert "LLM 가설(사람 미검토)" in row["note"].iloc[0]
    assert (ctx.output_dir / "report.pdf").is_file()
