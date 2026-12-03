"""보고서 빌더 (사양서 §7) — 산출물 → 차트(PNG) → Jinja2 HTML → WeasyPrint PDF (A4 세로).

결정성: 같은 입력이면 같은 PDF 바이트가 나오도록 PDF 메타데이터의 생성·수정 시각을 기준일로 고정하고
(`dcterms.created`/`modified`), 문서 식별자를 내용 해시로 고정하며, 차트는 난수 없이 그린다. 표·목록은 입력 순서를
유지하거나 키로 정렬한다.

문구 원칙: "후보 / 검토 대상 / 조건 충족 여부" 만 쓴다. 매수·매도 지시 표현을 쓰지 않는다 (`FORBIDDEN_PHRASES`).
"""

from __future__ import annotations

import base64
import calendar
import contextlib
import hashlib
import logging
import os
import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import jinja2
import pandas as pd

from anvil_hammer.report import charts, review
from anvil_hammer.report.data import Inputs, macro_series
from anvil_hammer.report.fmt import FILTERS, num
from anvil_hammer.report.fonts import FontChoice, resolve
from anvil_hammer.report.validation import validation_appendix

log = logging.getLogger(__name__)

TITLE = "Anvil & Hammer · 모루와 망치"
DISCLAIMER = (
    "이 보고서는 투자 권유가 아니라 후보·근거·체크리스트·리스크를 정리한 참고 자료입니다. "
    "데이터 오류·지연·결측 가능성이 있으며 과거 성과는 미래를 보장하지 않습니다. "
    "세금·세율에 대한 판단은 포함하지 않으며, 모든 판단과 책임은 사용자에게 있습니다."
)
#: 보고서 문구에 들어가면 안 되는 지시형 표현 (테스트가 렌더 텍스트를 검사한다)
FORBIDDEN_PHRASES = (
    "매수하세요",
    "매도하세요",
    "매수 추천",
    "매도 추천",
    "사세요",
    "파세요",
    "매수해야",
    "매도해야",
)
SECTIONS = [
    "표지",
    "1. 요약",
    "2. 매크로 대시보드",
    "3. 망치: 가설 카드",
    "4. 망치: 가설 성적표",
    "5. 모루: 스크리닝 요약",
    "6. 모루: 상위 후보 스코어카드",
    "7. 포트폴리오 제안",
    "8. 보유 종목 점검",
    "9. 사용자 체크리스트",
    "부록 A",
]
FIXED_EPOCH = "T00:00:00+00:00"

REPO_TEMPLATES = Path(__file__).resolve().parents[3] / "templates"


def resolve_font(ctx: Any) -> FontChoice:
    cfg = ctx.config
    return resolve(cfg.settings.report.font, str(templates_dir(cfg.root) / "fonts"))


def templates_dir(root: Path) -> Path:
    for p in (root / "templates", REPO_TEMPLATES):
        if (p / "report.html.j2").is_file():
            return p
    raise FileNotFoundError("templates/report.html.j2 를 찾을 수 없음")


def _img(out: Path, name: str, data: bytes) -> str:
    path = out / "charts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return f"charts/{name}"


def _issue_label(inp: Inputs) -> str:
    kind = "분기 재심사 호" if inp.full_rescreen else "정기 호"
    return f"{inp.issue:%Y-%m} 월간 / {kind}"


def _thesis_view(t: dict[str, Any]) -> dict[str, Any]:
    t = dict(t)
    stage = t.get("stage") or {}
    t["stage_label"] = stage.get("label")
    t["stage_hint"] = stage.get("hint")
    t["stage_confidence"] = stage.get("confidence")
    t["falsification"] = t.get("falsification") or []
    return t


def build_context(inp: Inputs, out: Path) -> dict[str, Any]:
    cfg = inp.ctx.config
    st = cfg.settings
    font = resolve_font(inp.ctx)
    charts.setup(font.family)
    hm, an, pf = inp.hammer, inp.anvil, inp.portfolio
    w = pf.get("weights") or {}
    reg = hm.get("regime") or {}
    asof = pd.Timestamp(inp.asof)

    # ---- 차트
    img: dict[str, str | None] = {}
    img["donut"] = _img(
        out,
        "allocation.png",
        charts.allocation_donut(w.get("anvil", 0), w.get("hammer", 0), w.get("cash", 0)),
    )
    img["regime"] = _img(
        out,
        "regime.png",
        charts.regime_chart(reg.get("components") or {}, reg.get("score"), reg.get("label")),
    )
    ids = [m[0] for m in charts.MACRO_PANELS]
    img["macro"] = _img(
        out,
        "macro_panel.png",
        charts.macro_panel(macro_series(inp.ctx, ids + ["fed_funds", "bok_base_rate"]), asof),
    )
    fun = an.get("funnel") or {}
    sizes = [
        ("상장 종목", fun.get("listed")),
        ("유니버스 포함", fun.get("universe")),
        ("관문 통과", fun.get("gate_pass")),
        ("포트폴리오 편입", len(pf.get("positions") or []) if pf else None),
    ]
    img["funnel"] = _img(
        out, "funnel.png", charts.funnel_chart([(k, int(v)) for k, v in sizes if v is not None])
    )
    img["sector"] = _img(
        out,
        "sector.png",
        charts.sector_chart(pf.get("sector_weights") or {}, cap=st.anvil.per_sector_cap),
    )
    cands = inp.table("candidates")
    top_n = st.anvil.top_n
    score_rows = [r for r in cands if r.get("rank") is not None and r["rank"] <= top_n]
    score_rows.sort(key=lambda r: (r["rank"], str(r["ticker"])))
    evidence = {str(r["ticker"]): r for r in inp.table("evidence")}
    for r in score_rows:
        r["chart"] = _img(out, f"scorecard_{r['ticker']}.png", charts.scorecard_chart(r))
        r["evidence"] = evidence.get(str(r["ticker"]))

    # ---- 가설
    theses = [_thesis_view(t) for t in hm.get("theses") or []]
    active = [t for t in theses if t["card_status"] == "active"]
    drafts_cards = [t for t in theses if t["card_status"] == "draft"]
    focus = sorted(active, key=lambda t: (-(t.get("weight") or 0), t["id"]))[:3]

    # ---- 변경 3줄
    diff_counts = pf.get("diff_counts") or {}
    changes: list[str] = []
    if pf.get("previous"):
        changes.append(
            f"모루 신규 편입 {diff_counts.get('신규 편입', 0)}건 · 제외 {diff_counts.get('제외', 0)}건 · "
            f"비중 변경 {diff_counts.get('비중 변경', 0)}건 (직전 호 {pf['previous']} 기준)"
        )
        changes.append(
            f"망치 가설 상태 변화 {diff_counts.get('가설 상태 변화', 0) + diff_counts.get('신규 카드', 0)}건"
        )
    else:
        changes.append("직전 호 산출물이 없어 이번 호를 최초 구성으로 표시합니다 (변경 비교 없음).")
    changes.append(
        f"국면: {reg.get('label') or '판정 불가'} (점수 {num(reg.get('score'), 1)}, "
        f"구성요소 적용 {num(reg.get('coverage'), 2)})"
    )
    flags = (hm.get("dashboard") or {}).get("imbalance_flags") or []
    if flags:
        changes[-1] += f" · 쏠림 플래그 {len(flags)}개 ({', '.join(f['id'] for f in flags[:4])})"
    changes = changes[:3]

    # ---- 표
    dash_rows = inp.table("dashboard")
    blocks: dict[str, list[dict[str, Any]]] = {}
    for r in dash_rows:
        blocks.setdefault(str(r["block"]), []).append(r)
    proposal = inp.table("proposal")
    positions = [p for p in proposal if p["kind"] == "모루"]
    hammer_rows = [p for p in proposal if p["kind"] == "망치"]
    hedge_rows = [p for p in proposal if p["kind"] == "헤지 제안"]
    cash_row = next((p for p in proposal if p["kind"] == "현금"), None)
    diff_rows = inp.table("diff")

    # 정책-여건(질문별 묶음)·보유 종목 점검(8)·사용자 체크리스트(9)
    pending_thesis = [t for t in theses if t["card_status"] == "draft"]
    drafts_auto = list(hm.get("drafts") or [])
    policy = inp.table("policy")
    policy_groups = review.group_policy(policy)
    llm_policy = {p["key"]: p.get("llm_judgment") for p in hm.get("policy") or []}
    for g in policy_groups:
        g["llm"] = llm_policy.get(g.get("key"))
    hammer_llm = hm.get("hammer_llm") or {}
    proximity = st.report.stop_proximity
    s8 = review.section8(
        inp.table("holdings_review"),
        inp.holdings_meta,
        theses,
        proximity,
        configured=bool(st.paths.holdings and st.report.include_holdings_review),
    )
    drafts_dir = out / "qualitative_drafts"
    s9 = review.section9(
        score_rows=score_rows,
        positions=positions,
        evidence=evidence,
        drafts={p.stem for p in drafts_dir.glob("*.yaml")} if drafts_dir.is_dir() else set(),
        pending_thesis=pending_thesis,
        drafts_auto=drafts_auto,
        policy_groups=policy_groups,
        states=review.active_states(theses, proximity),
        llm_theses=[t for t in theses if t.get("source") == "llm"],
    )

    fetch_ds = (inp.fetch.get("datasets") or {}) if inp.fetch else {}
    ds_rows = [
        {
            "name": k,
            "status": v.get("status"),
            "source": v.get("source") or "—",
            "rows": v.get("rows"),
            "note": "; ".join(v.get("notes") or [])[:160]
            if isinstance(v.get("notes"), list)
            else (v.get("note") or ""),
        }
        for k, v in sorted(fetch_ds.items())
    ]
    gate_fail = inp.frame("gate_failures")
    gate_fail_rows: list[dict[str, Any]] = []
    if not gate_fail.empty:
        g = gate_fail.groupby(["gate", "label", "result"], sort=True).size().reset_index(name="n")
        gate_fail_rows = g.to_dict("records")

    return {
        "title": TITLE,
        "asof_text": f"{inp.asof:%Y-%m-%d}",
        "issue": _issue_label(inp),
        "preset": st.risk_preset,
        "disclaimer": DISCLAIMER,
        "img": img,
        "regime": reg,
        "weights": w,
        "pf": pf,
        "changes": changes,
        "focus": focus,
        "theses": theses,
        "active_theses": active,
        "draft_theses": drafts_cards,
        "drafts_auto": drafts_auto,
        "hedge": pf.get("hedge"),
        "blocks": blocks,
        "dash_summary": hm.get("dashboard") or {},
        "policy": policy,
        "policy_groups": policy_groups,
        "anvil": an,
        "funnel": fun,
        "score_rows": score_rows,
        "positions": positions,
        "hammer_rows": hammer_rows,
        "hedge_rows": hedge_rows,
        "cash_row": cash_row,
        "diff_rows": diff_rows,
        "costs": pf.get("costs") or {},
        "pf_notes": pf.get("notes") or [],
        "s8": s8,
        "s9": s9,
        "pending_thesis": pending_thesis,
        "ds_rows": ds_rows,
        "gate_fail_rows": gate_fail_rows,
        "validation": validation_appendix(inp, out),  # 부록 B (선택, P6) — 산출물 없으면 None
        "instruments": (hm.get("instruments") or {}),
        "inst_themes": (hm.get("instruments") or {}).get("themes") or {},
        "params": _params(cfg),
        "font": font,
        "font_uri": Path(font.path).as_uri(),
        "pdict": {
            "margin_badge": f"{st.anvil.valuation.margin_of_safety_badge:.0%}",
            "haircut": f"{st.anvil.unreviewed_qualitative_haircut:.0%}",
            "llm_haircut": f"{st.anvil.llm_qualitative_haircut:.0%}",
        },
        "llm_judge": an.get("llm_judge") or {},
        "hammer_llm": hammer_llm,
        "llm_sources": list(hammer_llm.get("sources") or [])[:40],
        "closed_llm": [
            t for t in theses if t.get("source") == "llm" and t["card_status"] == "closed"
        ],
        "caps": {
            "stock": st.anvil.per_stock_cap,
            "sector": st.anvil.per_sector_cap,
            "min": st.anvil.min_holdings,
            "top_n": top_n,
        },
    }


def _params(cfg: Any) -> list[tuple[str, str]]:
    s = cfg.settings
    a, h = s.anvil, s.hammer
    return [
        ("위험 프리셋", s.risk_preset),
        (
            "현금 목표 (Risk-On / Neutral / Risk-Off)",
            f"{s.cash_target.risk_on:.0%} / {s.cash_target.neutral:.0%} / {s.cash_target.risk_off:.0%}",
        ),
        (
            "모루 상위 N · 종목 상한 · 업종 상한 · 최소 종목",
            f"{a.top_n} · {a.per_stock_cap:.0%} · {a.per_sector_cap:.0%} · {a.min_holdings}",
        ),
        (
            "정성 감액률 (미검토 · LLM 판정) · LLM 판정 모델",
            f"{a.unreviewed_qualitative_haircut:.0%} · {a.llm_qualitative_haircut:.0%} · "
            + (f"{s.llm_judge.model} ({s.llm_judge.effort})" if s.llm_judge.enabled else "미사용"),
        ),
        (
            "망치 LLM 가설 · 웹 검색 · 한 호 새 가설 상한",
            (
                f"{s.hammer_llm.model} ({s.hammer_llm.effort}) · "
                + (
                    f"사용 (최대 {s.hammer_llm.max_searches}회)"
                    if s.hammer_llm.web_search
                    else "미사용"
                )
                + f" · {s.hammer_llm.max_new_theses}개"
            )
            if s.hammer_llm.enabled
            else "미사용",
        ),
        (
            "내재가치: 주식 위험 프리미엄 · 할인율 하한 · 성장 상한 · 영구 성장",
            f"{a.valuation.equity_premium:.1%} · {a.valuation.r_floor:.1%} · {a.valuation.g_cap:.1%} · {a.valuation.g_term:.1%}",
        ),
        ("안전마진 배지 기준", f"{a.valuation.margin_of_safety_badge:.0%}"),
        (
            "망치: Z 창 · 불균형 |Z| · 최소 비대칭 R · 레버리지 최대 보유",
            f"{h.zscore_window_years}년 · {h.imbalance_z:g} · {h.min_asymmetry_R:g} · {h.leveraged_max_holding_weeks}주",
        ),
        ("모루 전면 재심사 월", ", ".join(str(m) for m in s.full_rescreen_months)),
        ("수수료율(편도)", f"{s.costs.commission:.4%}"),
    ]


def make_env(root: Path) -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(templates_dir(root))),
        autoescape=jinja2.select_autoescape(["html", "j2"]),
        undefined=jinja2.ChainableUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(FILTERS)
    return env


def render_html(inp: Inputs, out: Path, root: Path) -> str:
    ctx = build_context(inp, out)
    ctx["css"] = (templates_dir(root) / "report.css").read_text(encoding="utf-8")
    ctx["created"] = f"{inp.asof:%Y-%m-%d}{FIXED_EPOCH}"
    return make_env(root).get_template("report.html.j2").render(**ctx)


@contextlib.contextmanager
def _fixed_source_date(asof: date) -> Iterator[None]:
    """폰트 서브셋(fontTools)이 `head.modified` 에 현재 시각을 쓰지 않도록 SOURCE_DATE_EPOCH 를 기준일로 고정한다.

    렌더 사이에 시계가 넘어가면 PDF 바이트가 달라지는 문제를 막는다. 환경변수는 프로세스 전역이라 스레드 안전하지
    않다 — 보고서는 단일 스레드로만 렌더하며, 호출 전후로 기존 값을 복원한다.
    """
    old = os.environ.get("SOURCE_DATE_EPOCH")
    os.environ["SOURCE_DATE_EPOCH"] = str(calendar.timegm(asof.timetuple()))
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("SOURCE_DATE_EPOCH", None)
        else:
            os.environ["SOURCE_DATE_EPOCH"] = old


_IMG_SRC = re.compile(r'(<img\b[^>]*?\bsrc=")(charts/[^"]+)(")')


def inline_images(html: str, out: Path) -> str:
    """`charts/…png` 상대 경로를 data URI 로 바꾼다 — WeasyPrint 가 이미지 XObject 이름에 절대 경로를 쓰므로,
    출력 폴더 경로와 무관하게 같은 PDF 바이트가 되도록 PDF 용 HTML 에만 적용한다 (report.html 은 상대 경로 유지)."""

    def sub(m: re.Match[str]) -> str:
        path = out / m.group(2)
        if not path.is_file():
            return m.group(0)
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"{m.group(1)}data:image/png;base64,{b64}{m.group(3)}"

    return _IMG_SRC.sub(sub, html)


def write_pdf(html: str, out: Path, name: str, asof: date) -> Path:
    """HTML → `out/name` (PDF 식별자는 내용 해시, 시각은 기준일로 고정). WeasyPrint 가 없으면 ImportError."""
    from weasyprint import HTML  # report 엑스트라 — 지연 import

    html = inline_images(html, out)
    ident = hashlib.sha256(html.encode("utf-8")).hexdigest()[:32]
    with _fixed_source_date(asof):
        pdf = HTML(string=html, base_url=str(out)).write_pdf(
            pdf_identifier=ident.encode("ascii"), uncompressed_pdf=False
        )
    path = out / name
    path.write_bytes(pdf)
    return path


def build_pdf(inp: Inputs, out: Path, root: Path) -> Path:
    """HTML 을 만들어 `report.pdf` 로 저장한다. WeasyPrint 가 없으면 ImportError."""
    out.mkdir(parents=True, exist_ok=True)
    html = render_html(inp, out, root)
    (out / "report.html").write_text(html, encoding="utf-8")
    return write_pdf(html, out, "report.pdf", inp.asof)
