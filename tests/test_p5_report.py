"""P5 보고서 보강 — 섹션 8·9, 정책-여건 묶음, 성적표 쪽 나눔, 플래시(1쪽), 보유 내역 CSV."""

from __future__ import annotations

import io
import re
import shutil

import pandas as pd
import pytest
import yaml

pypdf = pytest.importorskip("pypdf")
pytest.importorskip("weasyprint")

from anvil_hammer import pipeline  # noqa: E402
from anvil_hammer.cli import EXIT_CONFIG, EXIT_OK, main  # noqa: E402
from anvil_hammer.errors import ConfigError  # noqa: E402
from anvil_hammer.holdings import read_holdings_table  # noqa: E402
from anvil_hammer.report import builder, flash  # noqa: E402
from conftest import KEY_ENVS  # noqa: E402
from report_data import active_card, full_project, make_ctx, run_all  # noqa: E402

STOP_HIT_ID = "H-2026-11-02"
HOLDINGS = "ticker,name,thesis_id,note\n600000,FFF제과,,\n100000,AAA식품,,장기 보유\n69500,KODEX 200,H-2026-11-02,\n"


def pages(path) -> list[str]:
    r = pypdf.PdfReader(io.BytesIO(path.read_bytes()))
    return [p.extract_text() or "" for p in r.pages]


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def stop_hit_card(base: dict) -> dict:
    """진입 기준이 현재보다 2% 위, 손절 기준이 현재보다 0.5% 위 → 현재값이 이미 손절선을 지난 롱 가설."""
    cur = base["entry_ref"]
    return {
        **base,
        "id": STOP_HIT_ID,
        "title": "손절선 도달 가설 (테스트)",
        "entry_ref": round(cur * 1.02, 4),
        "stop": round(cur * 1.005, 4),
        "target": round(cur * 1.06, 4),
    }


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    from conftest import REPO

    root = tmp_path_factory.mktemp("p5_project")
    for name in ("config", "theses", "qualitative"):
        shutil.copytree(REPO / name, root / name)
    full_project(root)
    base = active_card(__import__("hammer_data").full_macro())
    (root / "theses" / f"{STOP_HIT_ID}.yaml").write_text(
        yaml.safe_dump(stop_hit_card(base), allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    (root / "holdings.csv").write_text(HOLDINGS, encoding="utf-8")
    settings = root / "config" / "settings.yaml"
    settings.write_text(
        settings.read_text(encoding="utf-8").replace("holdings: null", 'holdings: "holdings.csv"'),
        encoding="utf-8",
    )
    # module 범위 픽스처에는 conftest 의 autouse offline 이 적용되지 않는다 — 키를 직접 지워 실호출을 막는다
    with pytest.MonkeyPatch.context() as mp:
        for name in KEY_ENVS:
            mp.delenv(name, raising=False)
        ctx, res = run_all(root)
    assert res.ok, res.message
    return root, ctx


# --------------------------------------------------------------------------- 레이아웃
def test_policy_questions_are_grouped(built):
    _, ctx = built
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    block = html.split('<table class="policy">')[1].split("</table>")[0]
    policy = pd.read_csv(ctx.output_dir / "tables/policy_checks.csv")
    questions = list(dict.fromkeys(policy["question"]))
    assert (
        len(policy) > len(questions) >= 2
    )  # 질문마다 보조 지표가 여러 개 — 예전에는 행마다 질문이 반복
    for q in questions:
        assert block.count(q) == 1, q
    assert block.count('class="group"') == len(questions)
    assert "<th>질문</th>" not in block


def test_scorecard_sections_keep_their_rows_together(built):
    """성적표 표의 모든 행이 같은 쪽에 있고, 마지막 행 하나가 넘어가 빈 쪽이 생기지 않는다."""
    _, ctx = built
    texts = pages(ctx.output_dir / "report.pdf")
    idx = [i for i, t in enumerate(texts) if "4.망치:가설성적표" in norm(t)]
    assert len(idx) == 1
    here = norm(texts[idx[0]])
    for tid in ("H-2026-11-01", STOP_HIT_ID, "H-EXAMPLE"):
        assert tid in here, tid
    # 다음 쪽은 성적표 뒤에 이어지는 5번 섹션으로 채워져 있다 (한 쪽이 거의 비는 일 없음)
    assert len(norm(texts[idx[0]])) > 300


def test_no_page_holds_only_a_table_tail(built):
    _, ctx = built
    texts = pages(ctx.output_dir / "report.pdf")
    for i, t in enumerate(texts[1:], start=2):
        body = norm(re.sub(r"투자권유아님.*?\d+/\d+", "", norm(t)))
        assert len(body) > 120, f"{i}쪽에 내용이 거의 없음: {body[:60]}"


# --------------------------------------------------------------------------- 섹션 8·9
def test_section8_holdings_and_thesis_alerts(built):
    _, ctx = built
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    s8 = html.split("8. 보유 종목 점검")[1].split("9. 사용자 체크리스트")[0]
    assert "해자 훼손: 점유율 3년 연속 하락" in s8  # qualitative sell_triggers 원문
    assert "발동 여부는 사용자 판단" in s8
    assert "KODEX 200" in s8 and STOP_HIT_ID in s8 and "손절선 도달" in s8
    assert "상장 정보 없음" not in s8  # 망치 보유(thesis_id)는 종목 경고에서 제외
    assert "활성 가설 반증·손절 경고" in s8
    assert "H-2026-11-01" not in s8.split("활성 가설 반증·손절 경고")[1]  # 정상 가설은 경고 없음


def test_section9_user_checklist(built):
    _, ctx = built
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    s9 = html.split("9. 사용자 체크리스트")[1].split("부록 A")[0]
    assert "정성 검토 미완료 종목" in s9 and "qualitative_drafts/600000.yaml" in s9
    assert "활성화 대기 가설" in s9 and "H-EXAMPLE" in s9
    assert "반증·손절 근접 가설" in s9
    near = s9.split("반증·손절 근접 가설")[1].split("정책-여건 질문")[0]
    assert STOP_HIT_ID in near and "손절선 도달" in near
    policy = pd.read_csv(ctx.output_dir / "tables/policy_checks.csv")
    pol = s9.split("정책-여건 질문")[1]
    for q in dict.fromkeys(policy["question"]):
        assert pol.count(q) == 1  # 질문별로 한 번만


def test_scorecards_carry_evidence_line(built):
    _, ctx = built
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    cands = pd.read_csv(ctx.output_dir / "tables/anvil_candidates.csv")
    assert html.count('class="small ev"') == len(cands)
    assert "근거(자동 수집·판정 아님)" in html and "특수관계자 거래 비중: 주석 확인" in html


def test_no_directive_wording_in_new_sections(built):
    _, ctx = built
    text = "".join(pages(ctx.output_dir / "report.pdf")) + (
        ctx.output_dir / "report.html"
    ).read_text(encoding="utf-8")
    for bad in builder.FORBIDDEN_PHRASES:
        assert bad not in text


def test_report_without_holdings_file_or_evidence(project):
    """보유 내역·근거 표가 없는 예전 산출물 구성에서도 렌더되고 결측 안내가 나온다."""
    full_project(project)
    ctx, res = run_all(project)
    assert res.ok
    (ctx.output_dir / "tables" / "anvil_evidence.csv").unlink()
    pipeline.STAGES["report"](ctx)
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    assert "settings.paths.holdings)이 설정되지 않아" in html and 'class="small ev"' not in html


# --------------------------------------------------------------------------- 플래시
@pytest.fixture
def offline_macro(monkeypatch):
    monkeypatch.setattr(flash, "run_macro", lambda env, ctx: ({"status": "unavailable"}, None))


def test_flash_cli_one_page_and_regular_issue_untouched(built, offline_macro):
    root, ctx = built
    keep = {
        n: (ctx.output_dir / n).read_bytes()
        for n in (
            "snapshot.json",
            "report.pdf",
            "tables/hammer_status.csv",
            "tables/anvil_candidates.csv",
        )
    }
    assert main(["--root", str(root), "run", "--asof", "2026-11-30", "--flash"]) == EXIT_OK
    pdf = ctx.output_dir / "flash_20261130.pdf"
    texts = pages(pdf)
    assert len(texts) == 1
    t = norm(texts[0])
    assert "가설점검플래시" in t and STOP_HIT_ID in t and "손절선도달" in t
    assert "활성가설" in t and "투자권유아님" in t
    assert not any(bad in texts[0] for bad in builder.FORBIDDEN_PHRASES)
    for name, before in keep.items():  # 정규 호 산출물은 그대로
        assert (ctx.output_dir / name).read_bytes() == before, name
    first = pdf.read_bytes()
    assert main(["--root", str(root), "run", "--asof", "2026-11-30", "--flash"]) == EXIT_OK
    assert pdf.read_bytes() == first  # 결정적
    snap = (ctx.output_dir / "flash_20261130" / "snapshot.json").read_text(encoding="utf-8")
    assert '"cadence": "flash"' in snap and "anvil" not in yaml.safe_load(snap)["artifacts"]


def test_flash_reports_unavailable_data_without_failing(project, offline_macro):
    """캐시·활성 가설이 전혀 없어도 1쪽 PDF 가 만들어진다."""
    ctx = make_ctx(project, cadence="flash")
    path = flash.run_flash(ctx, refresh=True)
    texts = pages(path)
    assert len(texts) == 1 and "활성(active) 가설 카드가 없습니다" in texts[0].replace("\n", "")


def test_flash_does_not_run_regular_stages(built, offline_macro, monkeypatch):
    root, _ = built

    def boom(ctx):
        raise AssertionError("정규 호 단계는 플래시에서 실행되지 않아야 한다")

    for name in ("fetch", "anvil", "portfolio", "report"):
        monkeypatch.setitem(pipeline.STAGES, name, boom)
    assert main(["--root", str(root), "run", "--asof", "2026-11-30", "--flash"]) == EXIT_OK


# --------------------------------------------------------------------------- 보유 내역 CSV
def test_read_holdings_table(tmp_path):
    p = tmp_path / "h.csv"
    p.write_text(
        "ticker,name,thesis_id,memo\n5930,삼성,,x\n 069500 ,KODEX,H-1,y\n5930,중복,,\n,빈칸,,\n",
        encoding="utf-8",
    )
    df = read_holdings_table(p)
    assert df["ticker"].tolist() == ["005930", "069500"]
    assert df.loc[1, "thesis_id"] == "H-1" and df.loc[0, "name"] == "삼성" and "memo" not in df
    p.write_text("ticker\n005930\n", encoding="utf-8")
    assert read_holdings_table(p)["thesis_id"].tolist() == [""]  # 선택 열은 없어도 된다


def test_read_holdings_table_errors(tmp_path):
    with pytest.raises(ConfigError, match="파일 없음"):
        read_holdings_table(tmp_path / "none.csv")
    bad = tmp_path / "bad.csv"
    bad.write_text("code\n005930\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="ticker 열"):
        read_holdings_table(bad)


def test_missing_holdings_file_is_config_error(project):
    full_project(project)
    settings = project / "config" / "settings.yaml"
    settings.write_text(
        settings.read_text(encoding="utf-8").replace("holdings: null", 'holdings: "nope.csv"'),
        encoding="utf-8",
    )
    assert main(["--root", str(project), "run", "--asof", "2026-11-30"]) in (EXIT_CONFIG, 4)
