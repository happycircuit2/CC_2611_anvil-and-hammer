"""KRX 어댑터 — 종목 목록(listings), 일별 시세(prices), ETF·ETN(etp_master), 시장 매크로 (사양서 §3.1).

1순위: **KRX Open API** (`https://data-dbg.krx.co.kr/svc/apis/...`, 헤더 `AUTH_KEY`, env `KRX_API_KEY`).
  엔드포인트·출력 필드는 openapi.krx.co.kr 「서비스 이용 > 개발 명세서」(2026-11 확인)에 따른다.
  - sto/stk_bydd_trd, sto/ksq_bydd_trd : 유가증권·코스닥 일별매매정보 (basDd)
      BAS_DD, ISU_CD(단축코드 6자리), ISU_NM, MKT_NM, SECT_TP_NM(소속부), TDD_CLSPRC, CMPPREVDD_PRC,
      FLUC_RT, TDD_OPNPRC, TDD_HGPRC, TDD_LWPRC, ACC_TRDVOL, ACC_TRDVAL, MKTCAP, LIST_SHRS
  - sto/stk_isu_base_info, sto/ksq_isu_base_info : 종목기본정보
      ISU_CD(표준코드), ISU_SRT_CD(단축코드), ISU_NM, ISU_ABBRV, ISU_ENG_NM, LIST_DD, MKT_TP_NM,
      SECUGRP_NM, SECT_TP_NM, KIND_STKCERT_TP_NM, PARVAL, LIST_SHRS
  - etp/etf_bydd_trd : ETF 일별매매정보 … NAV, INVSTASST_NETASST_TOTAMT(순자산총액), IDX_IND_NM(기초지수명)
  - etp/etn_bydd_trd : ETN 일별매매정보 … PER1SECU_INDIC_VAL(지표가치), INDIC_VAL_AMT, IDX_IND_NM
  - idx/kospi_dd_trd : KOSPI 시리즈 일별시세 (IDX_NM, CLSPRC_IDX …)
  - idx/drvprod_dd_trd : 파생상품지수 시세 (코스피 200 변동성지수 = VKOSPI)
  응답은 `{"OutBlock_1": [...]}`, 숫자는 문자열이며 값이 없으면 "-". 당일 자료는 다음 날 제공된다.
  Open API 에는 업종·투자자별 매매·지수 PER/PBR·투자경고 정보가 없다.
  (listings 의 업종은 같은 거래일의 FDR 캐시 desc 파일로 보강 — `KrxOpenApiListings`.)

대체 원천
- `fdr_cache`: FinanceDataReader 가 쓰는 KRX 일자별 캐시 CSV (raw.githubusercontent.com/FinanceData/
  fdr_krx_data_cache, 키 불필요, 최근 약 1년만 제공). 날짜를 지정할 수 있어 시점 정합성이 유지된다.
- `pykrx`: data.krx.co.kr 스크래핑. 2025년 이후 KRX 로그인(KRX_ID/KRX_PW, pykrx 가 직접 읽음)이 없으면
  빈 표를 돌려준다 → 빈 응답은 `DataSourceError`.
- `fdr`: FinanceDataReader `DataReader('KS11')` (KOSPI 지수 이력, 키 불필요).
- `naver_etf`: 네이버 금융 ETF 목록 (현재 시점 스냅샷 — 최근 기준일에만 사용, ETN 없음).
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer.data import macro_utils as mu
from anvil_hammer.data.base import DataSource
from anvil_hammer.data.common import (
    SourceEnv,
    add_note,
    quiet_stdout,
    raw_cached,
    sort_frame,
    to_number,
    weekdays_back,
    years_before,
)
from anvil_hammer.data.schemas import ETP_MASTER, LISTINGS, MACRO, PRICES
from anvil_hammer.errors import DataSourceError

log = logging.getLogger(__name__)

KRX_BASE = "https://data-dbg.krx.co.kr/svc/apis"
FDR_CACHE_BASE = "https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/refs/heads/master/data/listing"
NAVER_ETF_URL = "https://finance.naver.com/api/sise/etfItemList.nhn"

DAILY = {"KOSPI": "sto/stk_bydd_trd", "KOSDAQ": "sto/ksq_bydd_trd"}
BASE_INFO = {"KOSPI": "sto/stk_isu_base_info", "KOSDAQ": "sto/ksq_isu_base_info"}
ETF_DAILY, ETN_DAILY = "etp/etf_bydd_trd", "etp/etn_bydd_trd"
KOSPI_IDX, DRV_IDX = "idx/kospi_dd_trd", "idx/drvprod_dd_trd"

#: KRX 지표 id 를 제공하는 원천 그룹 (hammer_rules.yaml 의 source: krx 지표)
KRX_INDEX_SERIES = ("kospi", "kospi_200dma_gap", "vkospi")
KRX_ETF_SERIES = ("leveraged_etf_value_share",)
KRX_FLOW_SERIES = ("foreign_net_buy_20d", "retail_net_buy_concentration")
KRX_VALUATION_SERIES = ("kospi_pbr", "kospi_per")

PRICE_COLUMNS = [
    *PRICES.column_names,
    "name",
    "market",
    "dept",
    "open",
    "is_anchor",
    "anchor_years",
]


# --------------------------------------------------------------------------- 공통 판별
def parse_leverage(name: str) -> int:
    """상품명에서 배율을 추정한다: 인버스2X → -2, 인버스 → -1, 레버리지/2X → 2, 그 밖 1."""
    n = name.upper().replace(" ", "")
    inverse = "인버스" in n or "INVERSE" in n or "숏" in n or "SHORT" in n
    double = "레버리지" in n or "2X" in n or "LEVERAGE" in n or "울트라" in n
    if inverse:
        return -2 if double else -1
    return 2 if double else 1


def parse_hedged(name: str) -> bool | None:
    """환헤지 표기: (H) → True, (UH) → False, 표기 없음 → None."""
    n = name.upper().replace(" ", "")
    if "(UH)" in n:
        return False
    if "(H)" in n:
        return True
    return None


def listing_flags(name: str, dept: str | None, sec_group: str | None) -> dict[str, bool]:
    d = dept or ""
    g = sec_group or ""
    return {
        "is_spac": "스팩" in name or "SPAC" in d.upper(),
        "is_reit": "리츠" in g or "부동산투자회사" in g or name.endswith("리츠"),
        "is_managed": "관리종목" in d,
        "is_caution": "투자주의환기" in d,
    }


def _bool_col(values: Sequence[Any]) -> Any:
    """None 을 허용하는 bool 열 (pandas nullable boolean — 스키마 bool 타입 검사 통과)."""
    return pd.array(
        [None if v is None or (isinstance(v, float) and np.isnan(v)) else bool(v) for v in values],
        dtype="boolean",
    )


def _finish_listings(df: pd.DataFrame) -> pd.DataFrame:
    for c in ("is_spac", "is_reit", "is_managed", "is_caution", "is_halted"):
        df[c] = _bool_col(df[c].tolist())
    df["list_date"] = pd.to_datetime(df["list_date"], errors="coerce")
    df = df.drop_duplicates("ticker", keep="first")
    return sort_frame(df, ["ticker"])


# --------------------------------------------------------------------------- KRX Open API
#: 이 기간 안의 날짜는 자료가 아직 공표되지 않았을 수 있다 (KRX 는 다음 날 08시 이후 제공)
UNPUBLISHED_DAYS = 3


def recent(env: SourceEnv, d: date) -> bool:
    return (env.today() - d).days <= UNPUBLISHED_DAYS


def normalize_market(value: Any, fallback: str = "") -> str:
    """시장구분 정규화: 'KOSDAQ GLOBAL' 같은 하위 구분을 KOSPI/KOSDAQ/KONEX 로 묶는다."""
    v = str(value or fallback).strip().upper()
    for m in ("KOSPI", "KOSDAQ", "KONEX"):
        if v.startswith(m):
            return m
    return {"STK": "KOSPI", "KSQ": "KOSDAQ", "KNX": "KONEX"}.get(v, v)


class KrxOpenApi:
    """KRX Open API 호출 + raw 캐시. 일자별 호출 결과를 원천들이 공유한다."""

    source = "krx_openapi"

    def __init__(self, env: SourceEnv):
        self.env = env

    def rows(self, path: str, bas_dd: date, run_asof: date) -> list[dict[str, Any]]:
        """일자별 행. 같은 asof 의 raw 가 있으면 키 없이도 그것을 쓴다 (재현용 재실행).

        최근 며칠의 **빈 응답**은 아직 공표 전일 수 있으므로 raw 에 저장하지 않는다
        (저장하면 이후 재실행이 그날을 영구히 휴장일로 본다).
        """
        name = f"{path.replace('/', '_')}_{bas_dd:%Y%m%d}.json"
        label = f"{path} basDd={bas_dd:%Y%m%d}"
        hit = self.env.raw.load_bytes(self.source, run_asof, name) if self.env.raw else None
        if hit is None:
            key = self.env.api_key("krx")
            client = self.env.client("krx", secrets=[key])
            obj, hit = client.get_json(
                f"{KRX_BASE}/{path}",
                params={"basDd": f"{bas_dd:%Y%m%d}"},
                headers={"AUTH_KEY": key},
                label=label,
            )
            self._check(obj, label)
            if self.env.raw is not None and (obj["OutBlock_1"] or not recent(self.env, bas_dd)):
                self.env.raw.save_bytes(self.source, run_asof, name, hit)
        obj = json.loads(hit)
        self._check(obj, label)
        return list(obj["OutBlock_1"])

    def _check(self, obj: Any, label: str) -> None:
        if not isinstance(obj, dict) or not isinstance(obj.get("OutBlock_1"), list):
            msg = obj.get("respMsg") if isinstance(obj, dict) else None
            raise DataSourceError(
                self.source, f"{label}: 예상과 다른 응답 ({msg or type(obj).__name__})"
            )

    def trading_days(
        self, path: str, asof: date, n: int, run_asof: date
    ) -> list[tuple[date, list[dict[str, Any]]]]:
        """asof 이전 거래일 n 개와 그날의 행. 빈 응답은 휴장일로 본다."""
        out: list[tuple[date, list[dict[str, Any]]]] = []
        for d in weekdays_back(asof, n * 2 + 15):
            rows = self.rows(path, d, run_asof)
            if rows:
                out.append((d, rows))
                if len(out) >= n:
                    break
        return out


def _shape_error(source: str, exc: Exception) -> DataSourceError:
    return DataSourceError(source, f"응답 형식 변경 의심: {type(exc).__name__}: {exc}")


def _finish_prices(frames: list[pd.DataFrame], anchors: dict[date, int]) -> pd.DataFrame:
    """시세 프레임을 합치고 기준점 표시를 단다.

    `anchor_years` = k 는 그 날짜가 asof−k년 기준점이라는 뜻이다. 기준점이 최근 조회 창 안에 들면
    행을 다시 붙이지 않고(기본키 중복 방지) 창 안의 행에 표시만 한다 — 그 행은 `is_anchor=False` 로 남는다.
    """
    df = pd.concat(frames, ignore_index=True)
    k_by_date = {pd.Timestamp(d): k for d, k in anchors.items()}
    df["anchor_years"] = pd.array(df["date"].map(k_by_date), dtype="Int64")
    return sort_frame(df, ["date", "ticker"])


def _price_frame(rows: list[dict[str, Any]], d: date, anchor: bool, market: str) -> pd.DataFrame:
    raw = pd.DataFrame(rows)
    return pd.DataFrame(
        {
            "date": pd.Timestamp(d),
            "ticker": raw["ISU_CD"].astype(str).str.strip(),
            "close": to_number(raw["TDD_CLSPRC"]),
            "volume": to_number(raw["ACC_TRDVOL"]),
            "value": to_number(raw["ACC_TRDVAL"]),
            "mktcap": to_number(raw["MKTCAP"]),
            "shares": to_number(raw["LIST_SHRS"]),
            "name": raw["ISU_NM"].astype(str).str.strip(),
            "market": market,  # 엔드포인트로 정한다 (MKT_NM 은 'KOSDAQ GLOBAL' 등 하위 구분 포함)
            "market_segment": raw["MKT_NM"].astype(str).str.strip(),
            "dept": raw.get("SECT_TP_NM", pd.Series([None] * len(raw))).replace({"-": None}),
            "open": to_number(raw["TDD_OPNPRC"]),
            "is_anchor": anchor,
        }
    )


class KrxOpenApiPrices(DataSource):
    """KOSPI·KOSDAQ 일별 시세: 최근 `price_lookback_days` 거래일 + asof−k년 기준점."""

    name = "krx_openapi"
    dataset = "prices"
    schema = PRICES

    def __init__(self, env: SourceEnv):
        self.env = env
        self.api = KrxOpenApi(env)

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        cfg = self.env.fetch
        lookback = int(params.get("lookback", cfg.price_lookback_days))
        days = self.api.trading_days(DAILY["KOSPI"], asof, lookback, asof)
        if not days:
            raise DataSourceError(self.name, f"{asof} 이전 거래일 자료 없음")
        frames: list[pd.DataFrame] = []
        try:
            for d, rows in days:
                frames.append(_price_frame(rows, d, False, "KOSPI"))
                frames.append(
                    _price_frame(self.api.rows(DAILY["KOSDAQ"], d, asof), d, False, "KOSDAQ")
                )
        except (KeyError, TypeError, ValueError) as exc:
            raise _shape_error(self.name, exc) from None
        notes: list[str] = []
        if days[0][0] != asof:
            notes.append(f"기준일 {asof} 자료 없음 → 직전 거래일 {days[0][0]} 사용")
        window = {d for d, _ in days}
        anchors: dict[date, int] = {}
        for k in range(1, cfg.price_anchor_years + 1):
            target = years_before(asof, k)
            try:
                hit = self.api.trading_days(DAILY["KOSPI"], target, 1, asof)
                if not hit:
                    notes.append(f"{k}년 전 기준점 자료 없음")
                    continue
                d, rows = hit[0]
                anchors.setdefault(d, k)
                if d in window:
                    continue  # 최근 조회 창 안 → 이미 받은 행을 기준점으로 쓴다
                frames.append(_price_frame(rows, d, True, "KOSPI"))
                frames.append(
                    _price_frame(self.api.rows(DAILY["KOSDAQ"], d, asof), d, True, "KOSDAQ")
                )
            except DataSourceError as exc:
                notes.append(f"{k}년 전 기준점 실패: {exc.reason}")
            except (KeyError, TypeError, ValueError) as exc:
                notes.append(f"{k}년 전 기준점 형식 오류: {exc}")
        df = _finish_prices(frames, anchors)
        for n in notes:
            add_note(df, n)
        return df


class KrxOpenApiListings(DataSource):
    """유가증권·코스닥 종목기본정보.

    업종은 Open API 에 없어 같은 거래일의 FDR 캐시 `desc` 파일(`Industry`)로 보강한다.
    FDR 에 닿지 못하거나 파일이 없으면 industry 는 결측으로 두고 메모만 남긴다 (이 원천을 실패시키지 않음).
    """

    name = "krx_openapi"
    dataset = "listings"
    schema = LISTINGS

    def __init__(self, env: SourceEnv):
        self.env = env
        self.api = KrxOpenApi(env)
        self.fdr = FdrCache(env)

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        last = self.api.trading_days(DAILY["KOSPI"], asof, 1, asof)
        halted: set[str] = set()
        if last:
            d = last[0][0]
            for rows in (last[0][1], self.api.rows(DAILY["KOSDAQ"], d, asof)):
                for r in rows:
                    if to_number(pd.Series([r.get("ACC_TRDVOL")])).iloc[0] == 0:
                        halted.add(str(r.get("ISU_CD", "")).strip())
        info_day = last[0][0] if last else asof  # 휴일·미공표 asof 대신 직전 거래일 기준
        recs: list[dict[str, Any]] = []
        try:
            for market, path in BASE_INFO.items():
                for r in self.api.rows(path, info_day, asof):
                    name = str(r["ISU_ABBRV"] or r["ISU_NM"]).strip()
                    dept = r.get("SECT_TP_NM")
                    dept = None if dept in (None, "", "-") else str(dept).strip()
                    group = str(r.get("SECUGRP_NM") or "").strip() or None
                    ticker = str(r["ISU_SRT_CD"]).strip()
                    recs.append(
                        {
                            "ticker": ticker,
                            "name": name,
                            "market": normalize_market(r.get("MKT_TP_NM"), market),
                            "market_segment": str(r.get("MKT_TP_NM") or market).strip(),
                            "list_date": pd.to_datetime(
                                str(r.get("LIST_DD") or ""), format="%Y%m%d", errors="coerce"
                            ),
                            "sec_group": group,
                            "stock_kind": (str(r.get("KIND_STKCERT_TP_NM") or "").strip() or None),
                            "dept": dept,
                            "industry": None,
                            **listing_flags(name, dept, group),
                            "is_halted": (ticker in halted) if last else None,
                            "isin": str(r.get("ISU_CD") or "").strip(),
                        }
                    )
        except (KeyError, TypeError, ValueError) as exc:
            raise _shape_error(self.name, exc) from None
        if not recs:
            raise DataSourceError(self.name, f"{info_day} 종목기본정보가 비어 있음")
        df = _finish_listings(pd.DataFrame(recs))
        self._fill_industry(df, info_day, asof)
        return df

    def _fill_industry(self, df: pd.DataFrame, d: date, asof: date) -> None:
        """같은 거래일의 FDR `desc` 파일로 industry 를 채운다. 실패는 메모로만 남긴다."""
        missing = f"업종(industry)은 KRX Open API 에 없음 — FDR 캐시 desc({d}) "
        try:
            desc = self.fdr.csv("desc", d, asof)
            if desc is None:
                add_note(df, missing + "파일 없음 → 결측")
                return
            codes = desc["Code"].astype(str).str.strip().str.zfill(6)
            by_code: dict[str, str] = {}
            for code, ind in zip(codes, desc["Industry"], strict=True):
                if isinstance(ind, str) and ind.strip():
                    by_code.setdefault(code, ind.strip())  # 중복 코드는 첫 행 (결정성)
        except DataSourceError as exc:
            add_note(df, missing + f"접근 실패 → 결측 ({exc.reason})")
            return
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            add_note(df, missing + f"형식 오류 → 결측 ({type(exc).__name__}: {exc})")
            return
        df["industry"] = [by_code.get(t) for t in df["ticker"]]
        filled = int(df["industry"].notna().sum())
        add_note(
            df,
            f"업종(industry)은 FDR 캐시 desc({d}) Industry 열로 보강 ({filled}/{len(df)}종목)",
        )


def _etp_frame(days: list[tuple[date, list[dict[str, Any]]]], kind: str) -> pd.DataFrame:
    """일자별 ETF/ETN 행 → 종목별 1행 (asof 값 + 20일 평균 거래대금)."""
    hist = []
    for d, rows in days:
        raw = pd.DataFrame(rows)
        hist.append(
            pd.DataFrame(
                {
                    "date": pd.Timestamp(d),
                    "ticker": raw["ISU_CD"].astype(str).str.strip(),
                    "value": to_number(raw["ACC_TRDVAL"]),
                }
            )
        )
    avg = pd.concat(hist).groupby("ticker", sort=True)["value"].mean()
    d0, rows0 = days[0]
    raw = pd.DataFrame(rows0)
    close = to_number(raw["TDD_CLSPRC"])
    if kind == "ETF":
        ref, aum = to_number(raw["NAV"]), to_number(raw["INVSTASST_NETASST_TOTAMT"])
    else:
        ref, aum = to_number(raw["PER1SECU_INDIC_VAL"]), to_number(raw["INDIC_VAL_AMT"])
    names = raw["ISU_NM"].astype(str).str.strip()
    tickers = raw["ISU_CD"].astype(str).str.strip()
    gap = (close / ref.replace(0, np.nan)) - 1.0
    return pd.DataFrame(
        {
            "ticker": tickers,
            "name": names,
            "type": kind,
            "underlying": raw.get("IDX_IND_NM", pd.Series([None] * len(raw))).replace({"-": None}),
            "leverage": names.map(parse_leverage).astype("int64"),
            "currency_hedged": _bool_col(names.map(parse_hedged)),
            "expense_ratio": np.nan,  # Open API 미제공 → P3 에서 결측 처리
            "aum": aum,
            "avg_value_20d": tickers.map(avg).astype("float64"),
            "tracking_gap": gap,
            "close": close,
            "issuer": names.str.split().str[0] if kind == "ETN" else None,
            "asof_date": pd.Timestamp(d0),
        }
    )


class KrxOpenApiEtp(DataSource):
    """ETF·ETN 마스터 (기초지수·배율·순자산/지표가치총액·20일 평균 거래대금·괴리율)."""

    name = "krx_openapi"
    dataset = "etp_master"
    schema = ETP_MASTER

    def __init__(self, env: SourceEnv):
        self.env = env
        self.api = KrxOpenApi(env)

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        n = int(params.get("lookback", self.env.fetch.price_lookback_days))
        frames = []
        try:
            for kind, path in (("ETF", ETF_DAILY), ("ETN", ETN_DAILY)):
                days = self.api.trading_days(path, asof, n, asof)
                if not days:
                    raise DataSourceError(self.name, f"{kind} 일별매매정보 없음")
                frames.append(_etp_frame(days, kind))
        except (KeyError, TypeError, ValueError) as exc:
            raise _shape_error(self.name, exc) from None
        df = sort_frame(pd.concat(frames, ignore_index=True), ["ticker"])
        add_note(df, "총보수(expense_ratio)·ETN 만기는 KRX Open API 미제공 → 결측")
        add_note(df, "배율·환헤지는 상품명에서 추정 (레버리지/인버스/2X, (H)/(UH))")
        return df


def _wanted(params: dict[str, Any], group: Sequence[str]) -> list[str]:
    series = params.get("series")
    return [s for s in group if series is None or s in series]


def dma_gap(close: pd.Series, window: int = 200) -> pd.Series:
    """종가의 이동평균 괴리율 % (창이 다 차지 않으면 NaN)."""
    ma = close.rolling(window, min_periods=window).mean()
    return (close / ma - 1.0) * 100.0


class KrxOpenApiIndexMacro(DataSource):
    """KOSPI 지수·200일선 괴리율·VKOSPI (KOSPI 시리즈·파생상품지수 일별시세)."""

    name = "krx_openapi"
    dataset = "macro"
    schema = MACRO

    def __init__(self, env: SourceEnv):
        self.env = env
        self.api = KrxOpenApi(env)

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        wanted = _wanted(params, KRX_INDEX_SERIES)
        n = self.env.fetch.krx_index_lookback_days
        kospi: dict[date, float] = {}
        vk: dict[date, float] = {}
        vk_error = ""
        try:
            for d, rows in self.api.trading_days(KOSPI_IDX, asof, n, asof):
                for r in rows:
                    if str(r["IDX_NM"]).strip() == "코스피":
                        kospi[d] = float(to_number(pd.Series([r["CLSPRC_IDX"]])).iloc[0])
                if "vkospi" in wanted and not vk_error:
                    # 파생상품지수는 별도 서비스 이용신청이 필요하다. 실패해도 KOSPI 시리즈는 살린다.
                    try:
                        drv = self.api.rows(DRV_IDX, d, asof)
                    except DataSourceError as exc:
                        vk_error = exc.reason
                        continue
                    for r in drv:
                        nm = str(r["IDX_NM"]).replace(" ", "")
                        if "변동성지수" in nm and "200" in nm:
                            vk[d] = float(to_number(pd.Series([r["CLSPRC_IDX"]])).iloc[0])
        except (KeyError, TypeError, ValueError) as exc:
            raise _shape_error(self.name, exc) from None
        if not kospi:
            raise DataSourceError(self.name, "코스피 지수 행을 찾지 못함")
        close = pd.Series(kospi).sort_index()
        close.index = pd.to_datetime(close.index)
        parts = []
        if "kospi" in wanted:
            parts.append(mu.series_frame(close, "kospi", self.name, "pt", asof))
        if "kospi_200dma_gap" in wanted:
            parts.append(mu.series_frame(dma_gap(close), "kospi_200dma_gap", self.name, "%", asof))
        if "vkospi" in wanted and vk:
            s = pd.Series(vk).sort_index()
            s.index = pd.to_datetime(s.index)
            parts.append(mu.series_frame(s, "vkospi", self.name, "pt", asof))
        df = mu.frame(r for p in parts for r in p.itertuples(index=False, name=None))
        if vk_error:
            add_note(df, f"vkospi: 파생상품지수 조회 실패 ({vk_error})")
        return df


def leveraged_share(days: list[tuple[date, list[dict[str, Any]]]]) -> pd.Series:
    """일자별 (레버리지+인버스 ETF 거래대금) / 전체 ETF 거래대금 %."""
    out = {}
    for d, rows in days:
        raw = pd.DataFrame(rows)
        val = to_number(raw["ACC_TRDVAL"]).fillna(0.0)
        lev = raw["ISU_NM"].astype(str).map(parse_leverage) != 1
        total = float(val.sum())
        if total > 0:
            out[pd.Timestamp(d)] = float(val[lev].sum()) / total * 100.0
    return pd.Series(out, dtype="float64").sort_index()


class KrxOpenApiEtfShareMacro(DataSource):
    """레버리지·인버스 ETF 거래대금 비중 (ETF 일별매매정보에서 계산)."""

    name = "krx_openapi"
    dataset = "macro"
    schema = MACRO

    def __init__(self, env: SourceEnv):
        self.env = env
        self.api = KrxOpenApi(env)

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        if not _wanted(params, KRX_ETF_SERIES):
            return mu.empty()
        try:
            days = self.api.trading_days(ETF_DAILY, asof, self.env.fetch.price_lookback_days, asof)
            s = leveraged_share(days)
        except (KeyError, TypeError, ValueError) as exc:
            raise _shape_error(self.name, exc) from None
        if s.empty:
            raise DataSourceError(self.name, "ETF 거래대금 자료 없음")
        return mu.series_frame(s, "leveraged_etf_value_share", self.name, "%", asof)


# --------------------------------------------------------------------------- FDR KRX 캐시
class FdrCache:
    """FinanceDataReader KRX 일자별 캐시 CSV (키 불필요). 없는 날짜는 404."""

    source = "fdr_cache"

    def __init__(self, env: SourceEnv):
        self.env = env

    def csv(self, kind: str, d: date, run_asof: date) -> pd.DataFrame | None:
        client = self.env.client("fdr_cache")
        name = f"{kind}_{d:%Y%m%d}.csv"
        if self.env.raw is not None:
            hit = self.env.raw.load_bytes(self.source, run_asof, name)
            if hit is not None:
                return self._parse(hit) if hit else None
        resp = client.get(
            f"{FDR_CACHE_BASE}/{kind}/{d:%Y-%m-%d}.csv", accept=(404,), label=f"{kind} {d}"
        )
        payload = b"" if resp.status_code == 404 else resp.content
        # 최근 날짜의 404 는 아직 캐시가 갱신되지 않은 것일 수 있어 저장하지 않는다
        if self.env.raw is not None and (payload or not recent(self.env, d)):
            self.env.raw.save_bytes(self.source, run_asof, name, payload)
        return self._parse(payload) if payload else None

    def _parse(self, payload: bytes) -> pd.DataFrame:
        try:
            df = pd.read_csv(io.BytesIO(payload), dtype={"Code": str}, encoding="utf-8-sig")
        except (ValueError, pd.errors.ParserError) as exc:
            raise DataSourceError(self.source, f"CSV 파싱 실패: {exc}") from None
        return df.drop(columns=[c for c in df.columns if c.startswith("Unnamed")])

    def trading_days(
        self, kind: str, asof: date, n: int, run_asof: date
    ) -> list[tuple[date, pd.DataFrame]]:
        out = []
        for d in weekdays_back(asof, n * 2 + 15):
            df = self.csv(kind, d, run_asof)
            if df is not None and len(df):
                out.append((d, df))
                if len(out) >= n:
                    break
        return out


def _fdr_price_frame(df: pd.DataFrame, d: date, anchor: bool) -> pd.DataFrame:
    df = df[df["MarketId"].isin(["STK", "KSQ"])]
    return pd.DataFrame(
        {
            "date": pd.Timestamp(d),
            "ticker": df["Code"].astype(str).str.zfill(6),
            "close": to_number(df["Close"]),
            "volume": to_number(df["Volume"]),
            "value": to_number(df["Amount"]),
            "mktcap": to_number(df["Marcap"]),
            "shares": to_number(df["Stocks"]),
            "name": df["Name"].astype(str),
            "market": df["MarketId"].map(normalize_market),
            "market_segment": df["Market"].astype(str),
            "dept": df["Dept"].where(df["Dept"].notna(), None),
            "open": to_number(df["Open"]),
            "is_anchor": anchor,
        }
    )


class FdrCachePrices(DataSource):
    name = "fdr_cache"
    dataset = "prices"
    schema = PRICES

    def __init__(self, env: SourceEnv):
        self.env = env
        self.cache = FdrCache(env)

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        cfg = self.env.fetch
        n = int(params.get("lookback", cfg.price_lookback_days))
        days = self.cache.trading_days("krx", asof, n, asof)
        if not days:
            raise DataSourceError(self.name, f"{asof} 이전 캐시 파일 없음")
        try:
            frames = [_fdr_price_frame(df, d, False) for d, df in days]
            notes = []
            if len(days) < n:
                notes.append(f"캐시에 거래일 {len(days)}/{n}일만 있음")
            window = {d for d, _ in days}
            anchors: dict[date, int] = {}
            for k in range(1, cfg.price_anchor_years + 1):
                hit = self.cache.trading_days("krx", years_before(asof, k), 1, asof)
                if hit:
                    anchors.setdefault(hit[0][0], k)
                    if hit[0][0] not in window:
                        frames.append(_fdr_price_frame(hit[0][1], hit[0][0], True))
                else:
                    notes.append(f"{k}년 전 기준점 없음 (캐시 보관 기간 밖)")
        except (KeyError, TypeError, ValueError) as exc:
            raise _shape_error(self.name, exc) from None
        df = _finish_prices(frames, anchors)
        if days[0][0] != asof:
            add_note(df, f"기준일 {asof} 자료 없음 → 직전 거래일 {days[0][0]} 사용")
        for note in notes:
            add_note(df, note)
        return df


class FdrCacheListings(DataSource):
    """FDR 캐시의 종목 설명(desc: 업종·상장일) + 시세(krx: 소속부·거래량) 파일."""

    name = "fdr_cache"
    dataset = "listings"
    schema = LISTINGS

    def __init__(self, env: SourceEnv):
        self.env = env
        self.cache = FdrCache(env)

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        days = self.cache.trading_days("krx", asof, 1, asof)
        if not days:
            raise DataSourceError(self.name, f"{asof} 이전 캐시 파일 없음")
        d, krx = days[0]
        desc = self.cache.csv("desc", d, asof)
        try:
            krx = krx[krx["MarketId"].isin(["STK", "KSQ"])].copy()
            krx["Code"] = krx["Code"].astype(str).str.zfill(6)
            info = pd.DataFrame(columns=["Code", "Industry", "ListingDate"])
            if desc is not None:
                info = desc.assign(Code=desc["Code"].astype(str).str.zfill(6))[
                    ["Code", "Industry", "ListingDate"]
                ]
            m = krx.merge(info, on="Code", how="left")
            recs = []
            for r in m.itertuples(index=False):
                dept = r.Dept if isinstance(r.Dept, str) and r.Dept.strip() else None
                name = str(r.Name)
                recs.append(
                    {
                        "ticker": r.Code,
                        "name": name,
                        "market": normalize_market(r.MarketId),
                        "market_segment": str(r.Market),
                        "list_date": r.ListingDate,
                        "sec_group": None,
                        "stock_kind": "보통주" if r.Code.endswith("0") else "우선주(추정)",
                        "dept": dept,
                        "industry": r.Industry if isinstance(r.Industry, str) else None,
                        **listing_flags(name, dept, None),
                        "is_halted": bool(to_number(pd.Series([r.Volume])).iloc[0] == 0),
                    }
                )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise _shape_error(self.name, exc) from None
        df = _finish_listings(pd.DataFrame(recs))
        add_note(df, "증권구분·주식종류는 FDR 캐시에 없어 코드·이름으로 추정")
        if desc is None or df["industry"].isna().all():
            add_note(df, "업종 정보(desc) 없음")
        return df


class FdrIndexMacro(DataSource):
    """FinanceDataReader `DataReader('KS11')` — KOSPI 지수·200일선 괴리율 (VKOSPI 없음)."""

    name = "fdr"
    dataset = "macro"
    schema = MACRO

    def __init__(self, env: SourceEnv):
        self.env = env

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        wanted = _wanted(params, ("kospi", "kospi_200dma_gap"))
        if not wanted:
            return mu.empty()
        fdr = self.env.import_optional("FinanceDataReader", self.name)
        start = asof - timedelta(days=int(self.env.fetch.krx_index_lookback_days * 1.6) + 30)
        try:
            raw = fdr.DataReader("KS11", start.isoformat(), asof.isoformat())
        except Exception as exc:  # noqa: BLE001 — 외부 라이브러리 오류를 원천 실패로 감싼다
            raise DataSourceError(
                self.name, f"KS11 조회 실패: {type(exc).__name__}: {exc}"
            ) from None
        if raw is None or len(raw) == 0 or "Close" not in raw:
            raise DataSourceError(self.name, "KS11 빈 응답")
        close = raw["Close"].astype("float64")
        close.index = pd.to_datetime(close.index).normalize()
        close = close[close.index <= pd.Timestamp(asof)].sort_index()
        parts = []
        if "kospi" in wanted:
            parts.append(mu.series_frame(close, "kospi", self.name, "pt", asof))
        if "kospi_200dma_gap" in wanted:
            parts.append(mu.series_frame(dma_gap(close), "kospi_200dma_gap", self.name, "%", asof))
        return mu.frame(r for p in parts for r in p.itertuples(index=False, name=None))


# --------------------------------------------------------------------------- pykrx
def _pykrx(env: SourceEnv) -> Any:
    return env.import_optional("pykrx.stock", "pykrx")


def _pykrx_call(source: str, fn: Any, *args: Any, **kw: Any) -> pd.DataFrame:
    try:
        with quiet_stdout(source):  # 세션 만료 시 재로그인 메시지(로그인 ID 포함 가능) 숨김
            df = fn(*args, **kw)
    except Exception as exc:  # noqa: BLE001
        raise DataSourceError(source, f"pykrx 오류: {type(exc).__name__}: {exc}") from None
    if df is None or len(df) == 0:
        raise DataSourceError(source, "pykrx 빈 응답 — KRX 로그인(KRX_ID/KRX_PW)이 필요할 수 있음")
    return df


class PykrxPrices(DataSource):
    name = "pykrx"
    dataset = "prices"
    schema = PRICES

    def __init__(self, env: SourceEnv):
        self.env = env

    def _day(self, stock: Any, d: date, anchor: bool) -> pd.DataFrame | None:
        frames = []
        for market in ("KOSPI", "KOSDAQ"):
            try:
                cap = _pykrx_call(self.name, stock.get_market_cap, f"{d:%Y%m%d}", market=market)
            except DataSourceError:
                return None
            frames.append(
                pd.DataFrame(
                    {
                        "date": pd.Timestamp(d),
                        "ticker": cap.index.astype(str),
                        "close": cap["종가"].astype("float64").to_numpy(),
                        "volume": cap["거래량"].astype("float64").to_numpy(),
                        "value": cap["거래대금"].astype("float64").to_numpy(),
                        "mktcap": cap["시가총액"].astype("float64").to_numpy(),
                        "shares": cap["상장주식수"].astype("float64").to_numpy(),
                        "name": None,
                        "market": market,
                        "dept": None,
                        "open": np.nan,
                        "is_anchor": anchor,
                    }
                )
            )
        return pd.concat(frames, ignore_index=True)

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        stock = _pykrx(self.env)
        n = int(params.get("lookback", self.env.fetch.price_lookback_days))
        frames: list[pd.DataFrame] = []
        try:
            for d in weekdays_back(asof, n * 2 + 15):
                f = self._day(stock, d, False)
                if f is not None and (f["volume"] > 0).any():
                    frames.append(f)
                    if len(frames) >= n:
                        break
        except KeyError as exc:
            raise _shape_error(self.name, exc) from None
        if not frames:
            raise DataSourceError(
                self.name, "pykrx 빈 응답 — KRX 로그인(KRX_ID/KRX_PW)이 필요할 수 있음"
            )
        df = sort_frame(pd.concat(frames, ignore_index=True), ["date", "ticker"])
        add_note(df, "pykrx 경로: 기준점(asof−k년) 시세는 생략")
        return df


class PykrxFlowsMacro(DataSource):
    """투자자별 순매수(KOSPI): 외국인 20일 누적, 개인 순매수 집중도(20일 개인 순매수/거래대금 %)."""

    name = "pykrx"
    dataset = "macro"
    schema = MACRO

    def __init__(self, env: SourceEnv):
        self.env = env

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        wanted = _wanted(params, KRX_FLOW_SERIES)
        if not wanted:
            return mu.empty()
        stock = _pykrx(self.env)
        start = asof - timedelta(days=int(self.env.fetch.krx_index_lookback_days * 1.6) + 30)
        a, b = f"{start:%Y%m%d}", f"{asof:%Y%m%d}"
        flows = _pykrx_call(self.name, stock.get_market_trading_value_by_date, a, b, "KOSPI")
        parts = []
        try:
            flows.index = pd.to_datetime(flows.index)
            if "foreign_net_buy_20d" in wanted:
                s = flows["외국인합계"].astype("float64").rolling(20, min_periods=20).sum()
                parts.append(mu.series_frame(s, "foreign_net_buy_20d", self.name, "KRW", asof))
            if "retail_net_buy_concentration" in wanted:
                idx = _pykrx_call(self.name, stock.get_index_ohlcv, a, b, "1001")
                idx.index = pd.to_datetime(idx.index)
                value = idx["거래대금"].astype("float64").reindex(flows.index)
                s = (
                    flows["개인"].astype("float64").rolling(20, min_periods=20).sum()
                    / value.rolling(20, min_periods=20).sum()
                ) * 100.0
                parts.append(
                    mu.series_frame(s, "retail_net_buy_concentration", self.name, "%", asof)
                )
        except KeyError as exc:
            raise _shape_error(self.name, exc) from None
        return mu.frame(r for p in parts for r in p.itertuples(index=False, name=None))


class PykrxValuationMacro(DataSource):
    """KOSPI PER·PBR (pykrx `get_index_fundamental`, 지수코드 1001)."""

    name = "pykrx"
    dataset = "macro"
    schema = MACRO

    def __init__(self, env: SourceEnv):
        self.env = env

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        wanted = _wanted(params, KRX_VALUATION_SERIES)
        if not wanted:
            return mu.empty()
        stock = _pykrx(self.env)
        start = asof - timedelta(days=365 * self.env.fetch.macro_history_years)
        df = _pykrx_call(
            self.name, stock.get_index_fundamental, f"{start:%Y%m%d}", f"{asof:%Y%m%d}", "1001"
        )
        parts = []
        try:
            df.index = pd.to_datetime(df.index)
            for sid, col in (("kospi_per", "PER"), ("kospi_pbr", "PBR")):
                if sid in wanted:
                    s = df[col].astype("float64").replace(0.0, np.nan)
                    parts.append(mu.series_frame(s, sid, self.name, "x", asof))
        except KeyError as exc:
            raise _shape_error(self.name, exc) from None
        return mu.frame(r for p in parts for r in p.itertuples(index=False, name=None))


# --------------------------------------------------------------------------- 네이버 ETF (스냅샷)
SNAPSHOT_MAX_AGE_DAYS = 7


class NaverEtfSnapshot(DataSource):
    """네이버 금융 ETF 목록. 현재 시점 자료이므로 asof 가 최근(7일 이내)일 때만 쓴다."""

    name = "naver_etf"
    dataset = "etp_master"
    schema = ETP_MASTER

    def __init__(self, env: SourceEnv):
        self.env = env

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        def call() -> bytes:
            # 실제 호출이 필요할 때만 나이 검사 (저장된 raw 재사용은 실행 날짜와 무관하게 결정적)
            age = (self.env.today() - asof).days
            if age > SNAPSHOT_MAX_AGE_DAYS or age < 0:
                raise DataSourceError(
                    self.name,
                    f"현재 시점 스냅샷이라 기준일 {asof} 와 맞지 않음 "
                    f"({SNAPSHOT_MAX_AGE_DAYS}일 이내 기준일에만 사용)",
                )
            return self.env.client("naver").get(NAVER_ETF_URL, label="etfItemList").content

        payload = raw_cached(self.env, self.name, asof, "etfItemList.json", call)
        try:
            obj = json.loads(payload.decode("utf-8", errors="replace"))
            items = obj["result"]["etfItemList"]
            raw = pd.DataFrame(items)
            names = raw["itemname"].astype(str)
            close, nav = to_number(raw["nowVal"]), to_number(raw["nav"])
            df = pd.DataFrame(
                {
                    "ticker": raw["itemcode"].astype(str),
                    "name": names,
                    "type": "ETF",
                    "underlying": None,
                    "leverage": names.map(parse_leverage).astype("int64"),
                    "currency_hedged": _bool_col(names.map(parse_hedged)),
                    "expense_ratio": np.nan,
                    "aum": to_number(raw["marketSum"]) * 1e8,  # 억원 → 원 (시가총액 기준)
                    "avg_value_20d": to_number(raw["amonut"]) * 1e6,  # 백만원 → 원 (당일 거래대금)
                    "tracking_gap": close / nav.replace(0, np.nan) - 1.0,
                    "close": close,
                }
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise _shape_error(self.name, exc) from None
        df = sort_frame(df, ["ticker"])
        add_note(
            df, "네이버 스냅샷: ETN·기초지수 없음, avg_value_20d 는 당일 거래대금, aum 은 시가총액"
        )
        return df


__all__ = [
    "FdrCacheListings",
    "FdrCachePrices",
    "FdrIndexMacro",
    "KrxOpenApiEtfShareMacro",
    "KrxOpenApiEtp",
    "KrxOpenApiIndexMacro",
    "KrxOpenApiListings",
    "KrxOpenApiPrices",
    "NaverEtfSnapshot",
    "PykrxFlowsMacro",
    "PykrxPrices",
    "PykrxValuationMacro",
    "dma_gap",
    "leveraged_share",
    "parse_hedged",
    "parse_leverage",
]
