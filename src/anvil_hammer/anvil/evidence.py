"""정성 체크리스트 자동 근거 수집·초안 생성 (사양서 §4.6, P5).

원칙: 코드는 **근거만** 모은다. 해자·경영진·지배구조 같은 판정 필드는 어떤 경우에도 채우지 않는다.
- `build_evidence`  : 종목별 근거 표 (사업보고서 링크, 최대주주 지분율 추이, 자사주 취득·소각, 밸류업 공시,
  유상증자·분할 이력). 순수 함수 — P1 캐시(fundamentals·corp_actions·disclosures)와 holders 표만 읽는다.
- `draft_yaml`      : `qualitative/{ticker}.yaml` 초안 텍스트. 근거는 주석, 판정 필드는 전부 null.
  `QualitativeReview` 모델로 그대로 읽히므로 사용자가 복사해 채우면 된다.
- `evidence_stage`  : 후보 상위 N + 보유 종목 중 정성 미완료 종목의 근거·초안을 `tables/anvil_evidence.csv`,
  `qualitative_drafts/` 에 쓴다. 최대주주 조회는 DART 키가 있을 때만(없으면 "—").

특수관계자 거래 비중은 DART 정형 API 가 없다(연결재무제표 주석 서술). 값을 추정하지 않고 사업보고서 링크와
함께 '주석 확인' 안내만 남긴다 (사양서의 "가능 범위").
"""

from __future__ import annotations

import logging
import math
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

from anvil_hammer.anvil import qualitative as qual_mod
from anvil_hammer.config import QualitativeReview
from anvil_hammer.data.base import FallbackChain
from anvil_hammer.data.common import years_before
from anvil_hammer.data.dart_evidence import CachedHolders, DartHolders
from anvil_hammer.data.pit import point_in_time
from anvil_hammer.data.registry import build_env
from anvil_hammer.errors import DataUnavailable

if TYPE_CHECKING:
    from anvil_hammer.pipeline import RunContext

log = logging.getLogger(__name__)

DART_VIEWER = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"
RELATED_PARTY_NOTE = "정형 API 없음 — 사업보고서의 연결재무제표 주석(특수관계자와의 거래) 확인"
EVIDENCE_TABLE = "tables/anvil_evidence.csv"
DRAFTS_DIR = "qualitative_drafts"

EVIDENCE_COLUMNS = [
    "ticker",
    "name",
    "business_report_url",
    "business_report_fy",
    "business_report_rcept_dt",
    "holder_name",
    "holder_ratio",
    "holder_total_ratio",
    "holder_trend",
    "holder_change_pp",
    "related_party_note",
    "buyback_count",
    "buyback_amount",
    "last_buyback",
    "cancel_count",
    "last_cancel",
    "value_up",
    "value_up_date",
    "issue_count",
    "last_issue",
    "spin_off_count",
    "last_spin_off",
    "split_count",
    "evidence_from",
]

#: 판정 필드 — 초안에서 항상 null (is_complete 가 요구하는 것과 같은 집합 + 선택 판정)
JUDGMENT_FIELDS = (
    "reviewed_at",
    "circle_of_competence",
    "moat_durable_10y",
    "pricing_power",
    "management_candor",
    "capital_allocation",
    "governance_risk",
    "value_up_disclosure",
)


def _iso(ts: Any) -> str | None:
    return None if ts is None or pd.isna(ts) else pd.Timestamp(ts).date().isoformat()


def business_reports(fundamentals: pd.DataFrame | None, asof: date) -> dict[str, dict[str, Any]]:
    """종목별 asof 시점 최신 사업보고서 (접수번호·접수일·사업연도). rcept_no 열이 없으면 빈 결과."""
    if fundamentals is None or fundamentals.empty or "rcept_no" not in fundamentals:
        return {}
    pit = point_in_time(fundamentals, asof)
    annual = pit[(pit["fiscal_q"] == 4) & pit["rcept_no"].notna()]
    out: dict[str, dict[str, Any]] = {}
    for t, g in annual.groupby("ticker", sort=True):
        last = g.sort_values(["rcept_dt", "fiscal_year"], kind="mergesort").iloc[-1]
        same = g[g["rcept_no"] == last["rcept_no"]]
        out[str(t)] = {
            "rcept_no": str(last["rcept_no"]),
            "rcept_dt": _iso(last["rcept_dt"]),
            "fy": int(same["fiscal_year"].max()),
        }
    return out


HOLDER_KEYS = (
    "holder_name",
    "holder_ratio",
    "holder_total_ratio",
    "holder_trend",
    "holder_change_pp",
)


def _opt(x: Any) -> float | None:
    return None if pd.isna(x) else float(x)


def _holder_view(g: pd.DataFrame | None) -> dict[str, Any]:
    out: dict[str, Any] = dict.fromkeys(HOLDER_KEYS)
    if g is None or g.empty:
        return out
    g = g.sort_values("fiscal_year", kind="mergesort")
    pts = [
        (int(r.fiscal_year), r.largest_ratio)
        for r in g.itertuples()
        if not pd.isna(r.largest_ratio)
    ]
    last = g.iloc[-1]
    out.update(
        holder_name=last["largest_name"],
        holder_ratio=_opt(last["largest_ratio"]),
        holder_total_ratio=_opt(last["total_ratio"]),
        holder_trend=" → ".join(f"{y} {v:.1f}%" for y, v in pts) or None,
        holder_change_pp=round(pts[-1][1] - pts[0][1], 2) if len(pts) >= 2 else None,
    )
    return out


def _events(
    df: pd.DataFrame | None, date_col: str, tickers: list[str], asof: date, years: int
) -> dict[str, pd.DataFrame]:
    """대상 종목의 최근 `years` 년 사건 (asof 이후 제외), 종목별로 한 번에 나눠 둔다. 없으면 빈 dict."""
    if df is None or df.empty:
        return {}
    d = df[df["ticker"].isin(tickers)].copy()
    d[date_col] = pd.to_datetime(d[date_col])
    since = pd.Timestamp(years_before(asof, years))
    d = d[(d[date_col] <= pd.Timestamp(asof)) & (d[date_col] >= since)]
    return {str(t): g for t, g in d.groupby("ticker", sort=True)}


def _count_last(
    frame: pd.DataFrame | None, date_col: str, kind_col: str, kind: str
) -> tuple[int, str | None]:
    if frame is None:
        return 0, None
    sub = frame[frame[kind_col] == kind]
    return len(sub), (_iso(sub[date_col].max()) if len(sub) else None)


def build_evidence(
    tickers: list[str],
    names: dict[str, str],
    fundamentals: pd.DataFrame | None,
    corp_actions: pd.DataFrame | None,
    disclosures: pd.DataFrame | None,
    holders: pd.DataFrame | None,
    asof: date,
    years: int,
) -> pd.DataFrame:
    """종목별 근거 표 (EVIDENCE_COLUMNS 열, ticker 오름차순). 결측은 None."""
    base, window = qual_mod.auto_evidence(tickers, corp_actions, disclosures, asof, years)
    base = base.set_index("ticker")
    reports = business_reports(fundamentals, asof)
    ca = _events(corp_actions, "date", tickers, asof, years)
    ds = _events(disclosures, "rcept_dt", tickers, asof, years)
    ds = {t: g[~g["is_amendment"].astype(bool)] for t, g in ds.items()}  # 정정공시는 건수에서 제외
    holders_by = {} if holders is None else {str(t): g for t, g in holders.groupby("ticker")}
    evidence_from = min(
        (x for x in (window["corp_actions_from"], window["disclosures_from"]) if x), default=None
    )
    rows = []
    for t in sorted(tickers):
        rep = reports.get(t)
        b = base.loc[t]
        hv = _holder_view(holders_by.get(t))
        c, d = ca.get(t), ds.get(t)
        buy_n, buy_last = _count_last(c, "date", "type", "buyback")
        amt = (
            c.loc[c["type"] == "buyback", "amount"].sum(min_count=1) if c is not None else math.nan
        )
        _, cancel_last = _count_last(c, "date", "type", "cancel")
        issue_n, issue_last = _count_last(c, "date", "type", "issue")
        sp_n, sp_last = _count_last(d, "rcept_dt", "category", "spin_off")
        rows.append(
            {
                "ticker": t,
                "name": names.get(t),
                "business_report_url": DART_VIEWER.format(rcept_no=rep["rcept_no"])
                if rep
                else None,
                "business_report_fy": rep["fy"] if rep else None,
                "business_report_rcept_dt": rep["rcept_dt"] if rep else None,
                **hv,
                "related_party_note": RELATED_PARTY_NOTE,
                "buyback_count": buy_n,
                "buyback_amount": None if pd.isna(amt) else float(amt),
                "last_buyback": buy_last,
                "cancel_count": int(b["ev_cancel_count"]),
                "last_cancel": b["ev_last_cancel"],
                "value_up": bool(b["ev_value_up"]),
                "value_up_date": b["ev_value_up_date"],
                "issue_count": issue_n,
                "last_issue": issue_last,
                "spin_off_count": sp_n,
                "last_spin_off": sp_last,
                "split_count": int(b["ev_split_count"]),
                "evidence_from": evidence_from,
            }
        )
    out = pd.DataFrame(rows, columns=EVIDENCE_COLUMNS)
    return out.astype(object).where(out.notna(), None)


def evidence_lines(r: dict[str, Any]) -> list[str]:
    """근거 한 종목을 사람이 읽는 줄로 (초안 주석·스코어카드 공용). 판정 표현 없이 사실만."""
    lines = [
        f"사업의 내용(최신 사업보고서 {r.get('business_report_fy') or '—'}년, 접수 "
        f"{r.get('business_report_rcept_dt') or '—'}): {r.get('business_report_url') or '—'}"
    ]
    if r.get("holder_trend"):
        own = f"{r['holder_name']} · " if r.get("holder_name") else ""
        tot = (
            f" (특수관계인 합계 {r['holder_total_ratio']:.1f}%)"
            if r.get("holder_total_ratio") is not None
            else ""
        )
        lines.append(f"최대주주 지분율 추이: {own}{r['holder_trend']}{tot}")
    else:
        lines.append("최대주주 지분율 추이: — (DART 조회 결측)")
    lines.append(f"특수관계자 거래 비중: {r.get('related_party_note') or RELATED_PARTY_NOTE}")
    amt = r.get("buyback_amount")
    amt_txt = f", 금액 합계 {amt / 1e8:,.0f}억 원" if amt else ""
    lines.append(
        f"자사주 취득 결정 {r.get('buyback_count') or 0}건{amt_txt}"
        f"{' (최근 ' + r['last_buyback'] + ')' if r.get('last_buyback') else ''} · "
        f"소각 결정 {r.get('cancel_count') or 0}건"
        f"{' (최근 ' + r['last_cancel'] + ')' if r.get('last_cancel') else ''}"
    )
    lines.append(
        "기업가치 제고 계획(밸류업) 공시: "
        + (f"있음 ({r['value_up_date']})" if r.get("value_up") else "확인되지 않음")
    )
    lines.append(
        f"유상증자 결정 {r.get('issue_count') or 0}건"
        f"{' (최근 ' + r['last_issue'] + ')' if r.get('last_issue') else ''} · "
        f"회사분할 결정 {r.get('spin_off_count') or 0}건"
        f"{' (최근 ' + r['last_spin_off'] + ', 물적·인적 구분은 원문 확인)' if r.get('last_spin_off') else ''}"
        f" · 분할·무상증자 {r.get('split_count') or 0}건"
    )
    if r.get("evidence_from"):
        lines.append(f"(공시 근거 범위: {r['evidence_from']} 이후)")
    return lines


def draft_yaml(r: dict[str, Any], asof: date, has_file: bool) -> str:
    """`qualitative/{ticker}.yaml` 초안. 근거는 주석, 판정 필드는 null (템플릿과 같은 키)."""
    name = str(r.get("name") or "").replace("\n", " ")
    head = [
        "# 정성 체크리스트 초안 (사양서 §4.6) — 코드는 아래 근거만 수집했고 판정은 하지 않았습니다.",
        f"# 기준일 {asof:%Y-%m-%d} · {name} ({r['ticker']})",
        f"# 사용법: 이 파일을 qualitative/{r['ticker']}.yaml 로 복사한 뒤 null 칸을 직접 판단해 채우세요.",
    ]
    if has_file:
        head.append(
            "# 주의: qualitative/ 에 이미 파일이 있으나 판정이 비어 있습니다 — 덮어쓰지 말고 근거만 참고하세요."
        )
    head.append("# ---- 자동 수집 근거 (참고용, 판정 아님) ----")
    head += [f"#  · {line}" for line in evidence_lines(r)]
    body = [
        f'ticker: "{r["ticker"]}"',
        "reviewed_at: null",
        "circle_of_competence: null      # 3문장으로 사업 설명 가능? true/false",
        'business_summary: ""',
        "moat_type: []                   # brand, cost, network, switching, regulatory",
        "moat_durable_10y: null",
        "pricing_power: null             # low | medium | high",
        "management_candor: null",
        "capital_allocation: null        # good | fair | poor",
        "governance_risk: null           # low | medium | high",
        "value_up_disclosure: null       # 위 근거를 참고해 직접 기입",
        "sell_triggers: []               # 미리 적어 두는 매도 조건",
        'notes: ""',
    ]
    return "\n".join([*head, *body]) + "\n"


def load_holders(ctx: RunContext, tickers: list[str]) -> tuple[pd.DataFrame | None, dict[str, Any]]:
    """후보 종목의 최대주주 지분율 (DART → 직전 캐시). 모두 실패하면 (None, 사유) — 단계는 계속된다."""
    if not tickers:
        return None, {"status": "skipped", "reason": "대상 종목 없음"}
    env = build_env(ctx.config)
    chain = FallbackChain("holders", [DartHolders(env), CachedHolders(env)])
    try:
        res = chain.fetch(ctx.asof, tickers=sorted(tickers))
    except DataUnavailable as exc:
        log.warning("최대주주 근거 결측: %s", exc)
        return None, {"status": "unavailable", "attempts": [f"{s}: {r}" for s, r in exc.attempts]}
    df = res.data
    if env.cache is not None and res.source != "cache":
        # 직전 호 캐시와 같은 asof 의 기존 캐시(대상 종목이 달라진 재실행) 모두와 병합한다
        old = [h[1] for h in (env.cache.latest_before("holders", ctx.asof),) if h]
        same = env.cache.get("holders", ctx.asof)
        if same is not None:
            old.append(same)
        df = pd.concat([*old, df], ignore_index=True).drop_duplicates(
            ["ticker", "fiscal_year"], keep="last"
        )
        df = df.sort_values(["ticker", "fiscal_year"], kind="mergesort").reset_index(drop=True)
        env.cache.put("holders", ctx.asof, df)
    return df, {"status": "ok", "source": res.source, "rows": int(len(df))}


def write_drafts(
    out_dir: Path,
    evidence: pd.DataFrame,
    todo: list[str],
    reviews: dict[str, QualitativeReview],
    asof: date,
) -> list[str]:
    """`qualitative_drafts/` 를 비우고 todo 종목의 초안을 쓴다 (재실행해도 같은 결과). 쓴 종목 목록 반환."""
    d = out_dir / DRAFTS_DIR
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("*.yaml"):
        old.unlink()
    rows = {r["ticker"]: r for r in evidence.to_dict("records")}
    written = []
    for t in sorted(todo):
        if t in rows:
            (d / f"{t}.yaml").write_text(draft_yaml(rows[t], asof, t in reviews), encoding="utf-8")
            written.append(t)
    return written


def evidence_stage(
    ctx: RunContext,
    candidates: pd.DataFrame,
    names: dict[str, str],
    held: list[str],
    data: dict[str, pd.DataFrame | None],
    reviews: dict[str, QualitativeReview],
) -> dict[str, Any]:
    """anvil 단계 끝에서 호출 — 근거 표·초안을 쓰고 snapshot 용 요약을 돌려준다."""
    s = ctx.config.settings
    top = candidates.sort_values("rank", kind="mergesort").head(s.anvil.top_n)["ticker"].tolist()
    # 모루 유니버스 밖 보유(ETF/ETN 등)는 주식용 근거·초안 대상이 아니다
    targets = sorted(set(top) | (set(held) & set(names)))
    holders, holders_info = load_holders(ctx, targets)
    ev = build_evidence(
        targets,
        names,
        data.get("fundamentals"),
        data.get("corp_actions"),
        data.get("disclosures"),
        holders,
        ctx.asof,
        s.anvil.n_years,
    )
    path = ctx.output_dir / EVIDENCE_TABLE
    path.parent.mkdir(parents=True, exist_ok=True)
    ev.reindex(columns=EVIDENCE_COLUMNS).to_csv(
        path, index=False, encoding="utf-8", lineterminator="\n"
    )
    todo = [t for t in targets if not (t in reviews and reviews[t].is_complete)]
    drafts = write_drafts(ctx.output_dir, ev, todo, reviews, ctx.asof)
    return {
        "table": EVIDENCE_TABLE,
        "tickers": targets,
        "drafts_dir": DRAFTS_DIR,
        "drafts": drafts,
        "holders": holders_info,
    }
