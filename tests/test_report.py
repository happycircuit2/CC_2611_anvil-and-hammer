"""PDF 보고서 (§7) — 필수 섹션·고지문·기준일/출처, 문구 규칙, 결측 허용, 동일 입력 → 동일 PDF."""

from __future__ import annotations

import io
import re
import shutil

import pytest

pypdf = pytest.importorskip("pypdf")
pytest.importorskip("weasyprint")

from anvil_hammer import pipeline  # noqa: E402
from anvil_hammer.cli import EXIT_OK, main  # noqa: E402
from anvil_hammer.report import builder  # noqa: E402
from anvil_hammer.report.fmt import eok, num, pct  # noqa: E402
from report_data import full_project, make_ctx, run_all  # noqa: E402


def pdf_text(path) -> str:
    r = pypdf.PdfReader(io.BytesIO(path.read_bytes()))
    return "\n".join(p.extract_text() or "" for p in r.pages)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    from conftest import REPO

    root = tmp_path_factory.mktemp("report_project")
    for name in ("config", "theses", "qualitative"):
        shutil.copytree(REPO / name, root / name)
    full_project(root)
    ctx, res = run_all(root)
    assert res.ok, res.message
    return root, ctx


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def test_pdf_created_a4_with_sections(built):
    root, ctx = built
    path = ctx.output_dir / "report.pdf"
    assert path.read_bytes().startswith(b"%PDF")
    reader = pypdf.PdfReader(io.BytesIO(path.read_bytes()))
    assert 8 <= len(reader.pages) <= 40
    w, h = float(reader.pages[0].mediabox.width), float(reader.pages[0].mediabox.height)
    assert (round(w), round(h)) == (595, 842)  # A4 세로
    text = norm(pdf_text(path))
    for title in builder.SECTIONS[1:]:
        assert norm(title) in text, title
    assert "Anvil&Hammer" in text and "2026-12" in text and "2026-11-30" in text


def test_disclaimer_and_sources_present(built):
    _, ctx = built
    text = norm(pdf_text(ctx.output_dir / "report.pdf"))
    for phrase in ("투자권유아님", "데이터오류가능성", "과거성과는미래를보장하지않음"):
        assert phrase in text
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    assert html.count('class="src"') >= 15
    assert all(
        "기준일 2026-11-30" in m for m in re.findall(r'<p class="src">(.*?)</p>', html, re.S)
    )
    assert html.count("출처") >= html.count('class="src"')


def test_every_table_and_chart_is_followed_by_source_line(built):
    _, ctx = built
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    for section in html.split("<section")[1:]:
        if 'class="cover"' in section[:40]:
            continue
        assert "</table>" not in section or 'class="src"' in section
        assert "<img" not in section or 'class="src"' in section


def test_no_directive_wording(built):
    _, ctx = built
    text = pdf_text(ctx.output_dir / "report.pdf") + (ctx.output_dir / "report.html").read_text(
        encoding="utf-8"
    )
    for bad in builder.FORBIDDEN_PHRASES:
        assert bad not in text
    assert "검토 대상" in text and "후보" in text


def test_charts_are_300dpi_pngs(built):
    _, ctx = built
    pytest.importorskip("PIL")
    from PIL import Image

    imgs = sorted((ctx.output_dir / "charts").glob("*.png"))
    assert len(imgs) >= 5
    for p in imgs:
        im = Image.open(p)
        assert round(im.info["dpi"][0]) == 300, p.name


def test_same_input_same_pdf_bytes(built):
    root, ctx = built
    first = (ctx.output_dir / "report.pdf").read_bytes()
    pipeline.STAGES["report"](ctx)
    assert (ctx.output_dir / "report.pdf").read_bytes() == first
    # 전체 파이프라인을 새로 돌려도 (같은 캐시·설정) 같은 바이트
    ctx2, res = run_all(root)
    assert res.ok and (ctx2.output_dir / "report.pdf").read_bytes() == first


def test_render_command_rebuilds_from_saved_outputs(built, capsys):
    root, ctx = built
    path = ctx.output_dir / "report.pdf"
    before = path.read_bytes()
    path.unlink()
    assert main(["--root", str(root), "render", "--asof", "2026-11-30"]) == EXIT_OK
    assert path.read_bytes() == before
    import json

    snap = json.loads((ctx.output_dir / "snapshot.json").read_text(encoding="utf-8"))
    assert {"anvil", "hammer", "portfolio", "report"} <= set(
        snap["artifacts"]
    )  # 저장된 산출물 보존


def test_pdf_metadata_is_fixed(built):
    _, ctx = built
    meta = pypdf.PdfReader(io.BytesIO((ctx.output_dir / "report.pdf").read_bytes())).metadata
    assert meta["/CreationDate"] == meta["/ModDate"] == "D:20261130000000+00'00"


def test_report_with_all_data_missing(project):
    """캐시가 전혀 없어도 PDF 가 만들어지고 결측은 '—' 로 표시된다."""
    ctx = make_ctx(project)
    table = dict(pipeline.STAGES)
    table["fetch"] = lambda c: None
    res = pipeline.run("run", ctx, stages=table)
    assert res.ok
    text = pdf_text(ctx.output_dir / "report.pdf")
    assert "—" in text and "결측" in text and "투자 권유 아님" in text


def test_formatters():
    assert pct(0.1234) == "12.3%" and pct(None) == "—" and pct(float("nan")) == "—"
    assert pct(0.05, 1, True) == "+5.0%"
    assert eok(12_345_000_000) == "123억" and eok(None) == "—"
    assert num(1234.567, 1) == "1,234.6" and num(None) == "—"


def test_pdf_bytes_do_not_depend_on_wall_clock(built, monkeypatch):
    """fontTools 가 서브셋 폰트의 head.modified 에 현재 시각을 쓰면 시계가 넘어갈 때 바이트가 달라진다 (플래키 방지)."""
    import os
    import time

    _, ctx = built
    path = ctx.output_dir / "report.pdf"
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    real = time.time
    outputs = []
    for shift in (0, 5, 4000):
        monkeypatch.setattr(time, "time", lambda s=shift: real() + s)
        pipeline.STAGES["report"](ctx)
        outputs.append(path.read_bytes())
    assert outputs[0] == outputs[1] == outputs[2]
    assert "SOURCE_DATE_EPOCH" not in os.environ  # 호출 후 원래대로 복원


def test_source_date_epoch_is_fixed_while_rendering(built, monkeypatch):
    """HarfBuzz-subset 이 없는 환경에서는 fontTools 가 SOURCE_DATE_EPOCH 를 따른다 — 렌더 중 기준일로 고정되어야 한다."""
    import os

    import weasyprint

    _, ctx = built
    seen = []
    orig = weasyprint.HTML.write_pdf

    def spy(self, *a, **k):
        seen.append(os.environ.get("SOURCE_DATE_EPOCH"))
        return orig(self, *a, **k)

    monkeypatch.setenv("SOURCE_DATE_EPOCH", "123")
    monkeypatch.setattr(weasyprint.HTML, "write_pdf", spy)
    pipeline.STAGES["report"](ctx)
    assert seen == ["1795996800"]
    assert os.environ["SOURCE_DATE_EPOCH"] == "123"  # 기존 값 복원


def test_chart_and_html_use_the_same_korean_font(built):
    """차트·HTML 폰트가 같은 해석 결과이고 실제로 한글 글리프를 갖는다 (두부 글자 방지)."""
    from matplotlib import pyplot as plt

    from anvil_hammer.report import fonts

    _, ctx = built
    choice = builder.resolve_font(ctx)
    assert fonts.has_hangul(choice.path)
    assert plt.rcParams["font.family"] == [choice.family]
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    assert f'font-family: "{choice.family}"' in html


def test_font_without_hangul_fails_loudly(tmp_path, monkeypatch):
    from matplotlib import font_manager

    from anvil_hammer.report import fonts

    latin = font_manager.findfont("DejaVu Sans")
    assert not fonts.has_hangul(latin)  # 라틴 전용 폰트는 한글 글리프가 없다
    monkeypatch.setattr(fonts, "has_hangul", lambda path: False)
    fonts.resolve.cache_clear()
    try:
        with pytest.raises(fonts.FontUnavailable, match="fonts-noto-cjk"):
            fonts.resolve("Nonexistent", None)
    finally:
        fonts.resolve.cache_clear()


def test_project_font_dir_is_preferred(tmp_path):
    import shutil

    from anvil_hammer.report import fonts

    src = fonts.resolve().path
    if not src.lower().endswith((".ttf", ".otf")):
        pytest.skip("시스템 한글 폰트가 .ttc 라 폴더 복사 시나리오를 만들 수 없음")
    shutil.copy(src, tmp_path / "K.ttf" if src.lower().endswith(".ttf") else tmp_path / "K.otf")
    choice = fonts.resolve("무관", str(tmp_path))
    assert choice.bundled and choice.path.startswith(str(tmp_path))


def test_last_resort_font_is_never_chosen():
    """matplotlib 번들 LastResort 는 모든 코드포인트를 블록 대표 글리프로 채워 한글 검사를 속인다 — 선택되면 안 된다."""
    from pathlib import Path

    import matplotlib
    from matplotlib import font_manager

    from anvil_hammer.report import fonts

    last = Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "LastResortHE-Regular.ttf"
    if not last.is_file():
        pytest.skip("LastResort 폰트가 없음")
    assert not fonts.has_hangul(str(last))  # 프로브 글자가 같은 글리프를 공유
    font_manager.fontManager.addfont(str(last))  # 설치돼 있는 상황을 재현
    fonts.resolve.cache_clear()
    try:
        choice = fonts.resolve(None, None)
        assert "last" not in choice.family.lower() and "LastResort" not in choice.path
        assert fonts.has_hangul(choice.path)
    finally:
        fonts.resolve.cache_clear()


def test_ttc_collections_are_valid_candidates():
    from anvil_hammer.report import fonts

    choice = fonts.resolve()
    if not choice.path.lower().endswith(".ttc"):
        pytest.skip("선택된 폰트가 .ttc 가 아님")
    assert fonts.has_hangul(choice.path)


def test_wenquanyi_only_environment_picks_real_korean_font(monkeypatch):
    """Noto CJK 가 없고 LastResort·Unifont·WenQuanYi 만 있는 환경(부모 컨테이너)을 재현한다."""
    from pathlib import Path

    import matplotlib
    from matplotlib import font_manager

    from anvil_hammer.report import fonts

    entries = font_manager.fontManager.ttflist
    wqy = [f for f in entries if f.name == "WenQuanYi Zen Hei"]
    if not wqy:
        pytest.skip("WenQuanYi Zen Hei 미설치")
    last = Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "LastResortHE-Regular.ttf"
    fake = [f for f in entries if "Noto" not in f.name and "CJK" not in f.name]
    monkeypatch.setattr(font_manager.fontManager, "ttflist", fake)
    if last.is_file():
        font_manager.fontManager.addfont(str(last))
    fonts.resolve.cache_clear()
    try:
        choice = fonts.resolve(None, None)
        assert choice.family == "WenQuanYi Zen Hei" and choice.path.endswith(".ttc")
    finally:
        fonts.resolve.cache_clear()


def test_pdf_bytes_do_not_depend_on_output_folder(built):
    """차트 이미지를 data URI 로 넣으므로 다른 폴더에서 렌더해도 같은 바이트 (WeasyPrint 이미지 이름의 절대 경로 제거)."""
    _, ctx = built
    first = (ctx.output_dir / "report.pdf").read_bytes()
    html = (ctx.output_dir / "report.html").read_text(encoding="utf-8")
    assert 'src="charts/' in html  # report.html 은 상대 경로 유지
    other = ctx.output_dir.parent / "elsewhere_deep" / "copy"
    shutil.copytree(ctx.output_dir, other)
    builder.write_pdf(html, other, "again.pdf", ctx.asof)
    assert (other / "again.pdf").read_bytes() == first
    assert str(other).encode() not in (other / "again.pdf").read_bytes()
