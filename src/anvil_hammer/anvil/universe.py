"""모루 유니버스 구성 — 제외 필터 (사양서 §4.1).

입력은 P1 데이터셋(`listings`, `prices`, PIT 재무)이고, 출력은 **상장 종목 전체**에 대해
`included`(유니버스 포함 여부)와 `exclusion_reason`(탈락 사유, "; " 구분)을 붙인 표다.
탈락 사유는 부록·깔때기 표에 그대로 쓰이므로 종목별로 모두 기록한다 (첫 사유에서 멈추지 않음).

금융업(은행·보험·증권·금융지주)은 제외하지 않고 `track = "financial"` 로 분리한다 (§4.1, §4.3 별도 관문).
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from anvil_hammer.config import UniverseConfig

GENERAL, FINANCIAL = "general", "financial"

#: 업종명(KSIC 계열, 예: FDR `Industry`)에 이 문자열이 있으면 금융 트랙 (은행·보험·증권·신탁·저축).
#: 증권사는 "금융 지원 서비스업" 으로 분류된다.
FINANCIAL_INDUSTRY_KEYWORDS = ("은행", "보험", "신탁", "저축", "금융 지원 서비스")
#: "기타 금융업" 은 금융지주(KB금융·신한지주 …)와 일반 지주회사(LG·CJ·롯데지주 …)가 섞여 있어
#: 재무제표 구조(금융업 양식 = 매출액·매출총이익 행이 없음)로 가른다.
HOLDING_INDUSTRY = "기타 금융업"
#: 업종이 결측일 때만 쓰는 종목명 보조 규칙 (KRX Open API 종목정보에는 업종이 없다).
#: '지주'·'홀딩스' 는 일반 지주회사가 대부분이라 쓰지 않는다 (금융지주는 재무제표 구조로 잡힌다).
FINANCIAL_NAME_KEYWORDS = ("금융", "은행", "증권", "보험", "화재", "생명", "해상", "캐피탈", "카드")
FINANCIAL_NAME_EXCLUDES = ("생명과학", "생명공학", "생명자원", "바이오")

UNIVERSE_FRAME_COLUMNS = [
    "ticker",
    "name",
    "market",
    "industry",
    "list_date",
    "track",
    "track_basis",
    "value_20d",
    "mktcap",
    "close",
    "shares",
    "latest_fy",
    "fy_start",
    "included",
    "exclusion_reason",
    "universe_note",
]

#: 연간 재무 '완비' 판정에 필요한 열 (없으면 ROE·적자 연도 등 핵심 지표를 계산할 수 없음)
CORE_FIELDS = ("net_income", "equity")


def expected_latest_fy(asof: date) -> int:
    """asof 에 공개돼 있어야 할 최신 사업연도 (사업보고서 제출 기한 3월 말)."""
    return asof.year - 1 if asof >= date(asof.year, 4, 1) else asof.year - 2


def annual_frame(pit: pd.DataFrame) -> pd.DataFrame:
    """PIT 재무 중 연간(사업보고서, fiscal_q=4) 행만, (ticker, fiscal_year) 정렬."""
    a = pit[pit["fiscal_q"] == 4].copy()
    a["fiscal_year"] = a["fiscal_year"].astype("int64")
    return a.sort_values(["ticker", "fiscal_year"], kind="mergesort").reset_index(drop=True)


def financial_window(annual: pd.DataFrame, asof: date, n_years: int) -> pd.DataFrame:
    """종목별 재무 완비 여부: 최근 n_years 연도가 모두 있고 핵심 열(CORE_FIELDS)이 채워졌는지.

    반환 열: ticker, latest_fy, fy_start, years_complete(bool), fin_note,
    bank_like(최신 연도 재무제표가 금융업 양식 — 매출액·매출총이익 없이 순이익·자본만 있음)
    """
    want = expected_latest_fy(asof)
    rows = []
    for ticker, g in annual.groupby("ticker", sort=True):
        g = g.set_index("fiscal_year")
        latest = int(g.index.max())
        last = g.loc[latest]
        bank_like = bool(
            pd.isna(last.get("revenue"))
            and pd.isna(last.get("gross_profit"))
            and not pd.isna(last.get("net_income"))
            and not pd.isna(last.get("equity"))
        )
        start = latest - n_years + 1
        note = ""
        if latest < want:
            note = f"최신 사업보고서 없음 (최신 {latest}년, 기대 {want}년)"
        else:
            missing = [
                y
                for y in range(start, latest + 1)
                if y not in g.index or g.loc[y, list(CORE_FIELDS)].isna().any()
            ]
            if missing:
                note = f"연간 재무 결측 연도 {missing}"
        rows.append(
            {
                "ticker": ticker,
                "latest_fy": latest,
                "fy_start": start,
                "years_complete": note == "",
                "fin_note": note,
                "bank_like": bank_like,
            }
        )
    cols = ["ticker", "latest_fy", "fy_start", "years_complete", "fin_note", "bank_like"]
    return pd.DataFrame(rows, columns=cols)


def price_snapshot(prices: pd.DataFrame, asof: date, lookback: int = 20) -> pd.DataFrame:
    """종목별 기준일 시세와 최근 `lookback` 거래일 평균 거래대금.

    - 기준일 = asof 이전 가장 늦은 (기준점이 아닌) 거래일. 그날 행이 없는 종목은 창 안의 최신 행.
    - 반환 열: ticker, price_date, close, mktcap, shares, value_20d, value_days, market, name
    """
    px = prices.copy()
    px["date"] = pd.to_datetime(px["date"])
    anchor = (
        px["is_anchor"].fillna(False).astype(bool)
        if "is_anchor" in px
        else pd.Series(False, index=px.index)
    )
    px = px[(~anchor) & (px["date"] <= pd.Timestamp(asof))]
    dates = sorted(px["date"].unique())[-lookback:]
    win = px[px["date"].isin(dates)].sort_values(["ticker", "date"], kind="mergesort")
    last = win.groupby("ticker", sort=True).tail(1).set_index("ticker")
    value = win.groupby("ticker", sort=True)["value"].agg(["mean", "count"])
    out = pd.DataFrame(
        {
            "price_date": last["date"],
            "close": last["close"].astype("float64"),
            "mktcap": last["mktcap"].astype("float64"),
            "shares": last["shares"].astype("float64"),
            "value_20d": value["mean"].astype("float64"),
            "value_days": value["count"].astype("int64"),
        }
    )
    for c in ("market", "name"):
        out[c] = last.get(c, None)
    return out.reset_index()


def anchor_snapshot(prices: pd.DataFrame, asof: date, max_years: int) -> pd.DataFrame:
    """종목별 asof−k년 기준점의 시총·주식수 (M1·M2 입력). 종목마다 행이 있는 가장 긴 k(≤ max_years).

    기준점은 P1 이 붙인 `anchor_years`(= k) 열로 찾는다 — 기준점이 최근 조회 창 안에 들면 그 행은
    `is_anchor=False` 로 남고 표시만 붙는다. `anchor_years` 가 없는 예전 캐시는 `is_anchor` 행의 날짜가
    asof−k년 ±45일에 맞는지로 k 를 정한다. N년 전에는 상장 전이었던 종목도 더 짧은 기간으로 계산된다.
    반환 열: ticker, anchor_date, anchor_years, anchor_mktcap, anchor_shares
    """
    cols = ["ticker", "anchor_date", "anchor_years", "anchor_mktcap", "anchor_shares"]
    px = prices.copy()
    px["date"] = pd.to_datetime(px["date"])
    px = px[(px["date"] <= pd.Timestamp(asof)) & (px["mktcap"].notna() | px["shares"].notna())]
    if "anchor_years" in px and px["anchor_years"].notna().any():
        cand = px[px["anchor_years"].notna()].assign(k=px["anchor_years"].astype("float64"))
    elif "is_anchor" in px:
        cand = px[px["is_anchor"].fillna(False).astype(bool)].copy()
        dates = sorted(cand["date"].unique())
        k_of: dict[pd.Timestamp, int] = {}
        for k in range(max_years, 0, -1):
            target = pd.Timestamp(asof) - pd.DateOffset(years=k)
            near = [d for d in dates if abs((pd.Timestamp(d) - target).days) <= 45]
            if near:
                best = min(near, key=lambda d: abs((pd.Timestamp(d) - target).days))
                k_of.setdefault(pd.Timestamp(best), k)
        cand["k"] = cand["date"].map(k_of)
    else:
        return pd.DataFrame(columns=cols)
    cand = cand[cand["k"].notna() & (cand["k"] >= 1) & (cand["k"] <= max_years)]
    if cand.empty:
        return pd.DataFrame(columns=cols)
    cand = cand.sort_values(
        ["ticker", "k", "date"], ascending=[True, False, True], kind="mergesort"
    )
    best = cand.drop_duplicates("ticker", keep="first")
    out = pd.DataFrame(
        {
            "ticker": best["ticker"].to_numpy(),
            "anchor_date": best["date"].to_numpy(),
            "anchor_years": best["k"].astype("int64").to_numpy(),
            "anchor_mktcap": best["mktcap"].astype("float64").to_numpy(),
            "anchor_shares": best["shares"].astype("float64").to_numpy(),
        }
    )
    return out.reset_index(drop=True)


def classify_track(
    industry: object, name: object, separate: bool, bank_like: bool = False
) -> tuple[str, str]:
    """(트랙, 판정 근거).

    - 업종이 있으면: 은행·보험·신탁·저축·금융 지원 서비스(증권) 업종은 금융, "기타 금융업"(지주회사)은
      재무제표가 금융업 양식(`bank_like`)일 때만 금융 — 일반 지주회사(LG·CJ 등)는 일반 트랙.
    - 업종이 없으면: 재무제표 양식, 그다음 종목명 규칙(생명과학·바이오 등 제외어 우선).
    """
    if not separate:
        return GENERAL, "off"
    if isinstance(industry, str) and industry.strip():
        if any(k in industry for k in FINANCIAL_INDUSTRY_KEYWORDS):
            return FINANCIAL, "industry"
        if HOLDING_INDUSTRY in industry:
            return (FINANCIAL, "industry+statement") if bank_like else (GENERAL, "industry")
        return GENERAL, "industry"
    if bank_like:
        return FINANCIAL, "statement"
    n = str(name or "")
    if any(x in n for x in FINANCIAL_NAME_EXCLUDES):
        return GENERAL, "name"
    hit = any(k in n for k in FINANCIAL_NAME_KEYWORDS)
    return (FINANCIAL if hit else GENERAL), "name"


def _is_preferred(ticker: str, stock_kind: object) -> bool:
    if isinstance(stock_kind, str) and stock_kind.strip():
        return "우선" in stock_kind
    return not ticker.endswith("0")  # 보통주 단축코드는 0 으로 끝난다


def _flag(value: object) -> bool:
    return bool(value) if value is not None and not pd.isna(value) else False


def build_universe(
    listings: pd.DataFrame | None,
    snapshot: pd.DataFrame,
    fin_window: pd.DataFrame,
    asof: date,
    cfg: UniverseConfig,
    n_years: int,
) -> pd.DataFrame:
    """상장 종목 전체 × 제외 필터. `listings` 가 없으면 시세 표의 종목으로 대신한다.

    반환 열: ticker, name, market, industry, list_date, track, track_basis, value_20d, mktcap,
    close, shares, latest_fy, fy_start, included, exclusion_reason, universe_note
    """
    if listings is not None and len(listings):
        base = listings.copy()
    else:
        base = snapshot[["ticker", "name", "market"]].copy()
        for c in ("list_date", "stock_kind", "dept", "industry"):
            base[c] = None
        for c in ("is_spac", "is_reit", "is_managed", "is_caution", "is_halted"):
            base[c] = None
    base = base.drop_duplicates("ticker").sort_values("ticker", kind="mergesort")
    snap = snapshot.drop(columns=[c for c in ("name", "market") if c in snapshot]).set_index(
        "ticker"
    )
    fin = fin_window.set_index("ticker")
    min_list_date = pd.Timestamp(asof) - pd.DateOffset(years=cfg.min_listing_years)

    rows = []
    for r in base.itertuples(index=False):
        t = str(r.ticker)
        reasons: list[str] = []
        notes: list[str] = []
        name = r.name if isinstance(r.name, str) else ""
        if r.market not in cfg.markets:
            reasons.append(f"시장 범위 밖({r.market})")
        if not cfg.include_preferred and _is_preferred(t, getattr(r, "stock_kind", None)):
            reasons.append("우선주")
        if cfg.exclude_spac and _flag(getattr(r, "is_spac", None)):
            reasons.append("스팩")
        if cfg.exclude_reits and _flag(getattr(r, "is_reit", None)):
            reasons.append("리츠")
        if _flag(getattr(r, "is_managed", None)):
            reasons.append("관리종목")
        if _flag(getattr(r, "is_caution", None)):
            reasons.append("투자주의환기종목")
        if _flag(getattr(r, "is_halted", None)):
            reasons.append("거래정지(기준일 거래량 0)")
        ld = pd.to_datetime(getattr(r, "list_date", None), errors="coerce")
        if pd.isna(ld):
            notes.append("상장일 결측 — 상장 연수 필터 판정 불가(재무 완비로 대신 확인)")
        elif ld > min_list_date:
            reasons.append(f"상장 {cfg.min_listing_years}년 미만({ld:%Y-%m-%d})")
        s = snap.loc[t] if t in snap.index else None
        value_20d = float(s["value_20d"]) if s is not None else np.nan
        if s is None or pd.isna(s["mktcap"]):
            reasons.append("시세 결측")
        elif pd.isna(value_20d) or value_20d < cfg.min_value_20d_krw:
            v = "결측" if pd.isna(value_20d) else f"{value_20d / 1e8:,.1f}억 원"
            reasons.append(f"20일 평균 거래대금 미달({v})")
        f = fin.loc[t] if t in fin.index else None
        if f is None:
            reasons.append(f"재무 {n_years}년 미완비(재무 자료 없음)")
        elif not bool(f["years_complete"]):
            reasons.append(f"재무 {n_years}년 미완비({f['fin_note']})")
        industry = getattr(r, "industry", None)
        bank_like = bool(f["bank_like"]) if f is not None else False
        track, basis = classify_track(industry, name, cfg.financials_separate_track, bank_like)
        rows.append(
            {
                "ticker": t,
                "name": name,
                "market": r.market,
                "industry": industry if isinstance(industry, str) and industry else None,
                "list_date": ld,
                "track": track,
                "track_basis": basis,
                "value_20d": value_20d,
                "mktcap": float(s["mktcap"]) if s is not None else np.nan,
                "close": float(s["close"]) if s is not None else np.nan,
                "shares": float(s["shares"]) if s is not None else np.nan,
                "latest_fy": int(f["latest_fy"]) if f is not None else pd.NA,
                "fy_start": int(f["fy_start"]) if f is not None else pd.NA,
                "included": not reasons,
                "exclusion_reason": "; ".join(reasons),
                "universe_note": "; ".join(notes),
            }
        )
    out = pd.DataFrame(rows, columns=UNIVERSE_FRAME_COLUMNS)
    out["included"] = out["included"].astype(bool)
    out["latest_fy"] = out["latest_fy"].astype("Int64")
    out["fy_start"] = out["fy_start"].astype("Int64")
    return out.sort_values("ticker", kind="mergesort").reset_index(drop=True)
