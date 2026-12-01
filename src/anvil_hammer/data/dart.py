"""OpenDART 어댑터 — 재무(fundamentals), 주식 관련 사건(corp_actions), 공시 분류(disclosures) (사양서 §3.1~3.3).

키: 쿼리 `crtfc_key` (env `DART_API_KEY`). 키가 URL 에 실리므로 로그·예외는 `http.redact` 를 거치고,
raw 파일 이름은 corp_code·연도·보고서코드 등 논리적 이름만 쓴다.
응답 `status`: 000 정상, 013 자료 없음(정상 처리), 010/011/012/901 키·권한 문제, 020 호출 한도 초과
(https://opendart.fss.or.kr/guide/main.do 개발가이드, 2026-11-30 실제 호출로 확인).

사용 API
- `corpCode.xml` : 전체 회사 고유번호 ZIP(CORPCODE.xml: corp_code, corp_name, stock_code, modify_date).
  약 3.6MB, 컨테이너에서 수 분 걸릴 수 있어 raw 캐시를 우선 쓴다.
- `fnlttSinglAcntAll.json` : 단일회사 전체 재무제표 (corp_code, bsns_year, reprt_code, fs_div=CFS|OFS)
  항목: rcept_no(앞 8자리 = 접수일), sj_div(BS/IS/CIS/CF/SCE), account_id(IFRS·DART 표준계정),
  account_nm, thstrm_amount, thstrm_add_amount(분·반기 누적), frmtrm_amount, bfefrmtrm_amount.
  사업보고서(11011)는 당기·전기·전전기 3개 연도를 담는다 → 비교기 값도 그 보고서의 접수일로 행을 만든다
  (그 시점에 공개된 재작성 값이므로 시점 정합성 위반이 아니다).
- `list.json` : 공시검색 (pblntf_ty B=주요사항보고, I=거래소공시; corp_code 없이 조회 시 기간 3개월 이내)
- `tsstkAqDecsn.json` : 자기주식 취득 결정 (aqpln_stk_ostk/estk 주식수, aqpln_prc_ostk/estk 금액)
- `piicDecsn.json` : 유상증자 결정 (nstk_ostk_cnt/estk_cnt 신주 수, fdpp_* 자금조달 목적별 금액)

정정공시: `fnlttSinglAcntAll` 은 조회 시점의 최종 제출본 값을 돌려준다. 그래서 매 호 결과를 직전 캐시와
**병합**(기본키에 rcept_dt 포함)해 정정 전·후 값을 모두 보존한다(`data/fetch.py`). 정정 이전 원본을 과거로
거슬러 채우려면 XBRL 원문(`fnlttXbrl.xml`)이 필요하다 — P6(백테스트)에서 검토.

흐름 값(손익·현금흐름)은 **연초 누적(YTD)** 기준이다(`flow_basis = "ytd"`). 분기 단독 값은 P2 에서 차분.
"""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from xml.etree import ElementTree

import numpy as np
import pandas as pd

from anvil_hammer.data.base import DataSource
from anvil_hammer.data.common import (
    SourceEnv,
    add_note,
    parallel_map,
    raw_cached,
    sort_frame,
    to_number,
)
from anvil_hammer.data.schemas import CORP_ACTIONS, DISCLOSURES, FUNDAMENTALS
from anvil_hammer.errors import DataSourceError

DART_BASE = "https://opendart.fss.or.kr/api"
#: 보고서 코드 → 분기 (4 = 사업보고서/연간)
REPRT_Q = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
#: 분기 보고서 제출 기한 (분기말 + 45일). 이 날짜가 지나면 보고서가 있다고 본다.
QUARTER_DEADLINE = {"11013": (5, 15), "11012": (8, 14), "11014": (11, 14)}
FATAL_STATUS = {"010", "011", "012", "020", "901"}
NO_DATA = "013"


class DartFatal(DataSourceError):
    """키 오류·호출 한도 초과 — 나머지 호출도 모두 실패하므로 즉시 중단한다."""


# --------------------------------------------------------------------------- API 클라이언트
class DartApi:
    source = "dart"

    def __init__(self, env: SourceEnv):
        self.env = env
        self._key: str | None = None

    @property
    def key(self) -> str:
        if self._key is None:
            self._key = self.env.api_key("dart")
        return self._key

    def _client(self) -> Any:
        return self.env.client("dart", secrets=[self.key])

    def _status(self, obj: Any, label: str) -> str:
        if not isinstance(obj, dict) or "status" not in obj:
            raise DataSourceError(self.source, f"{label}: 예상과 다른 응답")
        status = str(obj["status"])
        if status in ("000", NO_DATA):
            return status
        msg = f"{label}: status {status} {obj.get('message', '')}".strip()
        raise (DartFatal if status in FATAL_STATUS else DataSourceError)(self.source, msg)

    def json(
        self, endpoint: str, params: dict[str, str], name: str, run_asof: date
    ) -> dict[str, Any]:
        label = f"{endpoint} " + " ".join(f"{k}={v}" for k, v in sorted(params.items()))

        def call() -> bytes:
            obj, raw = self._client().get_json(
                f"{DART_BASE}/{endpoint}", params={**params, "crtfc_key": self.key}, label=label
            )
            self._status(obj, label)
            return raw

        obj = json.loads(raw_cached(self.env, self.source, run_asof, name, call))
        self._status(obj, label)
        return obj

    def corp_codes(self, run_asof: date) -> pd.DataFrame:
        """corp_code ↔ stock_code(6자리) 표. 상장사만 (stock_code 가 있는 회사)."""

        def call() -> bytes:
            resp = self._client().get(
                f"{DART_BASE}/corpCode.xml", params={"crtfc_key": self.key}, label="corpCode.xml"
            )
            payload = resp.content
            if not payload.startswith(b"PK"):
                try:
                    obj = json.loads(payload)
                except ValueError:
                    status = re.search(rb"<status>(\d+)</status>", payload)
                    obj = {
                        "status": status.group(1).decode() if status else "?",
                        "message": "corpCode 응답이 ZIP 아님",
                    }
                self._status(obj, "corpCode.xml")
                raise DataSourceError(self.source, "corpCode.xml: ZIP 이 아닌 응답")
            return payload

        payload = raw_cached(self.env, self.source, run_asof, "corpCode.zip", call)
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as zf:
                xml = zf.read(zf.namelist()[0])
            root = ElementTree.fromstring(xml)
        except (zipfile.BadZipFile, ElementTree.ParseError, IndexError) as exc:
            raise DataSourceError(self.source, f"corpCode 파싱 실패: {exc}") from None
        recs = []
        for el in root.iter("list"):
            stock = (el.findtext("stock_code") or "").strip()
            if stock:
                recs.append(
                    {
                        "corp_code": (el.findtext("corp_code") or "").strip(),
                        "corp_name": (el.findtext("corp_name") or "").strip(),
                        "ticker": stock,
                        "modify_date": (el.findtext("modify_date") or "").strip(),
                    }
                )
        df = pd.DataFrame(recs, columns=["corp_code", "corp_name", "ticker", "modify_date"])
        # 같은 종목코드가 여러 고유번호에 걸린 드문 경우: 가장 최근 수정본
        df = df.sort_values(["ticker", "modify_date", "corp_code"], kind="mergesort")
        return df.drop_duplicates("ticker", keep="last").reset_index(drop=True)


# --------------------------------------------------------------------------- 재무 정규화
def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


@dataclass(frozen=True)
class FieldRule:
    sj: tuple[str, ...]
    ids: tuple[str, ...]
    names: tuple[str, ...] = ()


FIELD_RULES: dict[str, FieldRule] = {
    "revenue": FieldRule(
        ("IS", "CIS"), ("ifrs-full_Revenue",), ("매출액", "수익(매출액)", "영업수익", "매출")
    ),
    "gross_profit": FieldRule(
        ("IS", "CIS"), ("ifrs-full_GrossProfit",), ("매출총이익", "매출총이익(손실)")
    ),
    "op_income": FieldRule(
        ("IS", "CIS"), ("dart_OperatingIncomeLoss",), ("영업이익", "영업이익(손실)", "영업손익")
    ),
    "net_income_total": FieldRule(
        ("IS", "CIS"),
        ("ifrs-full_ProfitLoss",),
        (
            "당기순이익",
            "당기순이익(손실)",
            "분기순이익",
            "분기순이익(손실)",
            "반기순이익",
            "반기순이익(손실)",
        ),
    ),
    "net_income_owners": FieldRule(
        ("IS", "CIS"), ("ifrs-full_ProfitLossAttributableToOwnersOfParent",)
    ),
    "equity_total": FieldRule(("BS",), ("ifrs-full_Equity",), ("자본총계",)),
    "equity_owners": FieldRule(("BS",), ("ifrs-full_EquityAttributableToOwnersOfParent",)),
    "issued_capital": FieldRule(("BS",), ("ifrs-full_IssuedCapital",), ("자본금",)),
    "total_assets": FieldRule(("BS",), ("ifrs-full_Assets",), ("자산총계",)),
    "cash": FieldRule(("BS",), ("ifrs-full_CashAndCashEquivalents",), ("현금및현금성자산",)),
    "ocf": FieldRule(
        ("CF",),
        ("ifrs-full_CashFlowsFromUsedInOperatingActivities",),
        ("영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동으로부터의현금흐름"),
    ),
    "capex": FieldRule(
        ("CF",),
        (
            "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
            "ifrs-full_PurchaseOfPropertyPlantAndEquipment",
        ),
        ("유형자산의취득", "유형자산취득"),
    ),
    "dividends_paid": FieldRule(
        ("CF",),
        ("ifrs-full_DividendsPaidClassifiedAsFinancingActivities", "ifrs-full_DividendsPaid"),
        ("배당금의지급", "배당금지급"),
    ),
    "interest_expense": FieldRule(
        ("IS", "CIS", "CF"),
        ("ifrs-full_InterestExpense", "ifrs-full_AdjustmentsForInterestExpense"),
        ("이자비용",),
    ),
    "interest_paid": FieldRule(
        ("CF",),
        (
            "ifrs-full_InterestPaidClassifiedAsOperatingActivities",
            "ifrs-full_InterestPaidClassifiedAsFinancingActivities",
        ),
        ("이자의지급", "이자지급"),
    ),
    "depreciation": FieldRule(
        ("CF",), ("ifrs-full_AdjustmentsForDepreciationExpense",), ("감가상각비",)
    ),
    # 감가상각비와 무형자산상각비를 합친 한 줄 — 있으면 이것만 쓴다 (상각비를 또 더하지 않음)
    "dep_amort_combined": FieldRule(
        ("CF",),
        ("ifrs-full_AdjustmentsForDepreciationAndAmortisationExpense",),
        ("감가상각비와무형자산상각비", "감가상각비및무형자산상각비"),
    ),
    "amortisation": FieldRule(
        ("CF",), ("ifrs-full_AdjustmentsForAmortisationExpense",), ("무형자산상각비",)
    ),
}

#: 이자부 부채(차입금·사채). 리스부채는 제외. 같은 행은 한 번만 더한다.
DEBT_IDS = frozenset(
    {
        "ifrs-full_ShorttermBorrowings",
        "ifrs-full_CurrentPortionOfLongtermBorrowings",
        "ifrs-full_LongtermBorrowings",
        "ifrs-full_NoncurrentPortionOfNoncurrentLoansReceived",
        "ifrs-full_CurrentPortionOfNoncurrentLoansReceived",
        "ifrs-full_BondsIssued",
        "ifrs-full_NoncurrentPortionOfNoncurrentBondsIssued",
        "ifrs-full_CurrentPortionOfNoncurrentBondsIssued",
        "dart_ShortTermBorrowings",
        "dart_LongTermBorrowingsGross",
        "dart_BondsIssued",
    }
)
DEBT_NAMES = frozenset(
    {
        "단기차입금",
        "장기차입금",
        "사채",
        "유동성장기부채",
        "유동성장기차입금",
        "유동성사채",
        "비유동사채",
    }
)
UNMAPPED_ID = "-표준계정코드 미사용-"


def _amount(item: dict[str, Any], period: str, ytd: bool) -> float:
    keys = (f"{period}_add_amount", f"{period}_amount") if ytd else (f"{period}_amount",)
    for k in keys:
        v = item.get(k)
        if v not in (None, "", "-"):
            n = to_number(pd.Series([v])).iloc[0]
            if not math.isnan(n):
                return float(n)
    return float("nan")


def _pick(items: Sequence[dict[str, Any]], rule: FieldRule, period: str, ytd: bool) -> float:
    pool = [it for sj in rule.sj for it in items if it.get("sj_div") == sj]
    for aid in rule.ids:
        for it in pool:
            if it.get("account_id") == aid:
                v = _amount(it, period, ytd and it.get("sj_div") != "BS")
                if not math.isnan(v):
                    return v
    names = {_norm(n) for n in rule.names}
    for it in pool:
        if _norm(it.get("account_nm", "")) in names:
            v = _amount(it, period, ytd and it.get("sj_div") != "BS")
            if not math.isnan(v):
                return v
    return float("nan")


def _debt(items: Sequence[dict[str, Any]], period: str) -> float:
    bs = [it for it in items if it.get("sj_div") == "BS"]
    # 이 기간의 재무상태표 값이 하나도 없으면 (예: 전전기 BS 미제공) 부채도 알 수 없다
    if not any(not math.isnan(_amount(it, period, False)) for it in bs):
        return float("nan")
    total, found = 0.0, False
    for it in bs:
        aid = it.get("account_id", "")
        if aid in DEBT_IDS or (
            aid in (UNMAPPED_ID, "") and _norm(it.get("account_nm", "")) in DEBT_NAMES
        ):
            v = _amount(it, period, False)
            if not math.isnan(v):
                total += v
                found = True
    if found:
        return total
    # 차입금 행이 하나도 없으면 무차입(0), 행은 있는데 이 기간 값이 비면 결측
    has_rows = any(
        it.get("account_id", "") in DEBT_IDS or _norm(it.get("account_nm", "")) in DEBT_NAMES
        for it in bs
    )
    return float("nan") if has_rows else 0.0


def _owners_equity(v: dict[str, float]) -> float:
    """지배기업 소유주지분. 없으면 자본총계.

    일부 회사는 '납입자본'(= 자본금) 행에 `EquityAttributableToOwnersOfParent` 태그를 잘못 붙이고
    자본총계는 표준계정 없이 둔다(실제 사례: 2022 사업보고서). 소유주지분이 자본금과 같고 자본총계가
    그보다 크면 잘못된 태그로 보고 자본총계를 쓴다 (P2 실데이터 검증에서 발견).
    """
    owners, total, issued = v["equity_owners"], v["equity_total"], v["issued_capital"]
    if math.isnan(owners):
        return total
    if not math.isnan(issued) and owners == issued and not math.isnan(total) and total > owners:
        return total
    return owners


def normalize_statement(
    items: Sequence[dict[str, Any]],
    ticker: str,
    corp_code: str,
    bsns_year: int,
    reprt_code: str,
    fs_div: str,
) -> list[dict[str, Any]]:
    """`fnlttSinglAcntAll` 응답 1건 → fundamentals 행들 (연간이면 당기·전기·전전기)."""
    if not items:
        return []
    rcept_no = str(items[0]["rcept_no"])
    rcept_dt = pd.Timestamp(f"{rcept_no[:4]}-{rcept_no[4:6]}-{rcept_no[6:8]}")
    q = REPRT_Q[reprt_code]
    periods = [("thstrm", bsns_year, "own")]
    if q == 4:
        periods += [
            ("frmtrm", bsns_year - 1, "comparative"),
            ("bfefrmtrm", bsns_year - 2, "comparative"),
        ]
    rows = []
    for period, fy, basis in periods:
        v = {f: _pick(items, rule, period, ytd=True) for f, rule in FIELD_RULES.items()}
        if all(math.isnan(x) for x in v.values()):
            continue  # 이 기간 값이 응답에 없음 (예: 신규 상장사의 전전기)
        if not math.isnan(v["dep_amort_combined"]):
            dep = [v["dep_amort_combined"]]
        else:
            dep = [x for x in (v["depreciation"], v["amortisation"]) if not math.isnan(x)]
        equity = _owners_equity(v)
        interest = v["interest_expense"]
        src = "is"
        if math.isnan(interest) and not math.isnan(v["interest_paid"]):
            interest, src = abs(v["interest_paid"]), "cf_paid"
        rows.append(
            {
                "ticker": ticker,
                "fiscal_year": int(fy),
                "fiscal_q": q,
                "rcept_dt": rcept_dt,
                "revenue": v["revenue"],
                "gross_profit": v["gross_profit"],
                "op_income": v["op_income"],
                "net_income": v["net_income_owners"]
                if not math.isnan(v["net_income_owners"])
                else v["net_income_total"],
                "equity": equity,
                "total_assets": v["total_assets"],
                "total_debt": _debt(items, period),
                "cash": v["cash"],
                "ocf": v["ocf"],
                "capex": abs(v["capex"]),
                "dep_amort": float(sum(dep)) if dep else float("nan"),
                "interest_expense": interest,
                "dividends_paid": abs(v["dividends_paid"]),
                "shares_out": float("nan"),  # 재무제표에 없음 → prices.shares (KRX 상장주식수) 사용
                "net_income_total": v["net_income_total"],
                "equity_total": v["equity_total"],
                "interest_expense_src": src if not math.isnan(interest) else None,
                "corp_code": corp_code,
                "rcept_no": rcept_no,
                "reprt_code": reprt_code,
                "fs_div": fs_div,
                "basis": basis,
                "flow_basis": "ytd",
            }
        )
    return rows


def report_plan(asof: date, years: int, include_quarterly: bool) -> list[tuple[int, str]]:
    """(사업연도, 보고서코드) 호출 목록. 사업보고서는 3개 연도를 담으므로 3년 간격으로 부른다.

    사업보고서 제출 기한은 3월 말이므로 3월 이후 asof 는 직전 연도를 최신으로 본다. 아직 제출 전이면
    응답이 비어 있고, 그때는 `DartFundamentals` 가 한 해 앞 보고서를 추가로 부른다.
    """
    latest_fy = asof.year - 1 if asof.month >= 3 else asof.year - 2
    plan = [(latest_fy - 3 * k, "11011") for k in range(math.ceil(years / 3))]
    if include_quarterly:
        for y in (asof.year, asof.year - 1):
            done = [rc for rc, (m, d) in QUARTER_DEADLINE.items() if date(y, m, d) <= asof]
            if done:
                rc = max(done, key=lambda c: REPRT_Q[c])
                plan += [(y, rc), (y - 1, rc)]
                break
    return plan


FUND_EXTRA = [
    "net_income_total",
    "equity_total",
    "interest_expense_src",
    "corp_code",
    "rcept_no",
    "reprt_code",
    "fs_div",
    "basis",
    "flow_basis",
]


def fundamentals_frame(rows: Iterable[dict[str, Any]]) -> pd.DataFrame:
    cols = [*FUNDAMENTALS.column_names, *FUND_EXTRA]
    df = pd.DataFrame(list(rows), columns=cols)
    df["rcept_dt"] = pd.to_datetime(df["rcept_dt"])
    for c in ("fiscal_year", "fiscal_q"):
        df[c] = df[c].astype("int64")
    for c in FUNDAMENTALS.column_names[4:] + ["net_income_total", "equity_total"]:
        df[c] = df[c].astype("float64")
    for c in (
        "ticker",
        "interest_expense_src",
        "corp_code",
        "rcept_no",
        "reprt_code",
        "fs_div",
        "basis",
        "flow_basis",
    ):
        df[c] = df[c].astype("object")
    # 같은 날 두 보고서가 같은 기간을 담으면(예: 2023·2025 사업보고서를 같은 날 접수 → 2023년이
    # 2023 보고서의 당기이자 2025 보고서의 전전기) 기본키가 겹친다. 그 기간 자체 보고서(own)를
    # 우선하고, 그다음 늦은 접수번호를 남긴다 (결정적).
    df["_own"] = (df["basis"] == "own").astype("int64")
    df = sort_frame(df, [*FUNDAMENTALS.primary_key, "_own", "rcept_no"])
    df = df.drop_duplicates(list(FUNDAMENTALS.primary_key), keep="last").drop(columns="_own")
    return df.reset_index(drop=True)


def _failure_guard(source: str, failed: list[str], total: int) -> None:
    if total and len(failed) > max(5, 0.2 * total):
        raise DataSourceError(
            source, f"{len(failed)}/{total} 건 실패 (예: {'; '.join(failed[:3])})"
        )


class DartFundamentals(DataSource):
    name = "dart"
    dataset = "fundamentals"
    schema = FUNDAMENTALS

    def __init__(self, env: SourceEnv):
        self.env = env

    def _statement(
        self, api: DartApi, corp: str, year: int, rc: str, asof: date
    ) -> tuple[list[dict[str, Any]], str]:
        for fs_div in ("CFS", "OFS"):
            obj = api.json(
                "fnlttSinglAcntAll.json",
                {"corp_code": corp, "bsns_year": str(year), "reprt_code": rc, "fs_div": fs_div},
                f"fs_{corp}_{year}_{rc}_{fs_div}.json",
                asof,
            )
            if obj["status"] == "000" and obj.get("list"):
                return obj["list"], fs_div
        return [], ""

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        cfg = self.env.fetch
        api = DartApi(self.env)
        codes = api.corp_codes(asof)
        by_ticker = dict(zip(codes["ticker"], codes["corp_code"], strict=True))
        universe = params.get("tickers")
        tickers = sorted(set(universe) if universe is not None else set(by_ticker))
        unmapped = [t for t in tickers if t not in by_ticker]
        tickers = [t for t in tickers if t in by_ticker]
        if cfg.max_tickers is not None:
            tickers = tickers[: cfg.max_tickers]
        plan = report_plan(asof, cfg.fundamentals_years, cfg.include_quarterly)

        planned = set(plan)

        def one(t: str) -> tuple[list[dict[str, Any]], list[str]]:
            corp = by_ticker[t]
            out: list[dict[str, Any]] = []
            bad: list[str] = []
            todo = list(plan)
            while todo:
                year, rc = todo.pop(0)
                try:
                    items, fs_div = self._statement(api, corp, year, rc, asof)
                    if not items and (year, rc) == plan[0]:
                        todo.insert(0, (year - 1, rc))  # 최신 사업보고서 미제출 → 비교기 공백 방지
                    elif (
                        not items
                        and rc == "11011"
                        and (year, rc) in planned
                        and (year + 1, rc) not in planned
                        and year + 1 < plan[0][0]
                    ):
                        # 과거 사업보고서(Y)가 비면(예: 금융업은 전체 재무제표 API 가 FY2023 보고서부터)
                        # Y+1 보고서로 대신한다 — Y−1·Y·Y+1 을 담으므로 Y−2 한 해만 비고, 그 해는
                        # N년 창의 기초 자본(평균자기자본)용이라 모루는 기말 자본으로 대신한다.
                        todo.insert(0, (year + 1, rc))
                    out.extend(normalize_statement(items, t, corp, year, rc, fs_div))
                except DartFatal:
                    raise
                except DataSourceError as exc:
                    bad.append(f"{t} {year}/{rc}: {exc.reason}")
                except (KeyError, TypeError, ValueError) as exc:
                    bad.append(f"{t} {year}/{rc}: 형식 오류 {exc}")
            return out, bad

        # 종목 단위 병렬 (결과는 종목 순서대로 모아 결정성 유지). 실패가 많으면 다음 묶음 전에 중단.
        rows: list[dict[str, Any]] = []
        failed: list[str] = []
        empty = 0
        batch = max(1, cfg.http.workers) * 25
        for i in range(0, len(tickers), batch):
            for out, bad in parallel_map(one, tickers[i : i + batch], cfg.http.workers):
                rows.extend(out)
                failed.extend(bad)
                empty += not out
            _failure_guard(self.name, failed, len(tickers) * len(plan))
        if not rows:
            raise DataSourceError(self.name, f"재무 행이 없음 (종목 {len(tickers)}개)")
        df = fundamentals_frame(rows)
        add_note(df, f"호출 계획 {plan}, 종목 {len(tickers)}개")
        if unmapped:
            add_note(df, f"DART 고유번호 없는 종목 {len(unmapped)}개 제외 (우선주·외국기업 등)")
        if empty:
            add_note(df, f"재무 자료 없는 종목 {empty}개")
        if failed:
            add_note(df, f"호출 실패 {len(failed)}건 (예: {'; '.join(failed[:3])})")
        add_note(df, "shares_out 은 재무제표에 없어 결측 — prices.shares 사용")
        return df


# --------------------------------------------------------------------------- 공시 분류
#: (분류, 정규화된 보고서명에 포함될 문자열, 제외할 문자열)
CATEGORY_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("buyback", "자기주식취득결정", ("자회사",)),
    ("buyback_trust", "자기주식취득신탁계약체결결정", ("자회사",)),
    ("treasury_disposal", "자기주식처분결정", ("자회사",)),
    ("cancel", "주식소각결정", ("자회사",)),
    ("issue", "유상증자결정", ("자회사",)),
    ("bonus_issue", "무상증자결정", ("자회사",)),
    ("split", "주식분할결정", ("자회사",)),
    ("dividend", "현금ㆍ현물배당결정", ("자회사",)),
    ("dividend", "현금·현물배당결정", ("자회사",)),
    ("value_up", "기업가치제고계획", ()),
    # 회사분할결정 (물적·인적 분할 구분은 제목에 없어 원문 확인 필요 — 정성 근거용, corp_actions 에는 넣지 않음)
    ("spin_off", "회사분할결정", ("자회사",)),
)
#: 공시 분류 → corp_actions.type (정정공시는 제외)
ACTION_TYPE = {
    "buyback": "buyback",
    "buyback_trust": "buyback",
    "cancel": "cancel",
    "issue": "issue",
    "bonus_issue": "split",
    "split": "split",
    "dividend": "dividend",
}


def classify(report_nm: str) -> tuple[str | None, bool]:
    n = _norm(report_nm)
    amendment = n.startswith("[")
    for cat, pat, excludes in CATEGORY_RULES:
        if pat in n and not any(x in n for x in excludes):
            return cat, amendment
    return None, amendment


def month_windows(asof: date, months: int) -> list[tuple[date, date]]:
    """asof 를 포함해 거꾸로 months 개월의 (시작, 끝) 창 (corp_code 없는 공시검색은 3개월 제한)."""
    out = []
    end = asof
    for _ in range(months):
        start = end.replace(day=1)
        out.append((start, end))
        end = start - timedelta(days=1)
    return list(reversed(out))


def _scan_window(api: DartApi, asof: date, ty: str, start: date, end: date) -> list[dict[str, Any]]:
    recs = []
    page = 1
    while True:
        params = {
            "bgn_de": f"{start:%Y%m%d}",
            "end_de": f"{end:%Y%m%d}",
            "pblntf_ty": ty,
            "page_no": str(page),
            "page_count": "100",
        }
        name = f"list_{ty}_{start:%Y%m%d}_{end:%Y%m%d}_p{page}.json"
        obj = api.json("list.json", params, name, asof)
        for it in obj.get("list", []) if obj["status"] == "000" else []:
            if it.get("corp_cls") not in ("Y", "K") or not str(it.get("stock_code", "")).strip():
                continue
            cat, amend = classify(it.get("report_nm", ""))
            if cat is None:
                continue
            recs.append(
                {
                    "ticker": str(it["stock_code"]).strip(),
                    "rcept_dt": pd.Timestamp(str(it["rcept_dt"])),
                    "rcept_no": str(it["rcept_no"]),
                    "category": cat,
                    "report_nm": re.sub(r"\s+", " ", str(it["report_nm"])).strip(),
                    "is_amendment": amend,
                    "corp_code": str(it["corp_code"]),
                }
            )
        if obj["status"] != "000" or page >= int(obj.get("total_page", 1) or 1):
            return recs
        page += 1


def scan_disclosures(api: DartApi, asof: date, months: int) -> pd.DataFrame:
    """주요사항보고(B)·거래소공시(I) 중 분류 규칙에 맞는 상장사(유가·코스닥) 공시.

    (공시유형, 월) 창 단위로 병렬 조회하고, 결과는 창 순서대로 모은 뒤 정렬한다(결정성).
    """
    units = [(ty, a, b) for ty in ("B", "I") for a, b in month_windows(asof, months)]
    parts = parallel_map(lambda u: _scan_window(api, asof, *u), units, api.env.fetch.http.workers)
    recs = [r for part in parts for r in part]
    df = pd.DataFrame(recs, columns=[*DISCLOSURES.column_names, "corp_code"])
    df["rcept_dt"] = pd.to_datetime(df["rcept_dt"])
    df["is_amendment"] = df["is_amendment"].astype(bool)
    df = df[df["rcept_dt"] <= pd.Timestamp(asof)]
    df = df.drop_duplicates(["rcept_no", "category"], keep="first")
    return sort_frame(df, ["rcept_dt", "rcept_no", "category"])


class DartDisclosures(DataSource):
    name = "dart"
    dataset = "disclosures"
    schema = DISCLOSURES

    def __init__(self, env: SourceEnv):
        self.env = env

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        months = int(params.get("months", self.env.fetch.corp_actions_lookback_months))
        df = scan_disclosures(DartApi(self.env), asof, months)
        add_note(df, f"공시검색 {months}개월 (B 주요사항보고, I 거래소공시)")
        return df


DETAIL = {
    "buyback": (
        "tsstkAqDecsn.json",
        ("aqpln_stk_ostk", "aqpln_stk_estk"),
        ("aqpln_prc_ostk", "aqpln_prc_estk"),
    ),
    "issue": (
        "piicDecsn.json",
        ("nstk_ostk_cnt", "nstk_estk_cnt"),
        ("fdpp_fclt", "fdpp_bsninh", "fdpp_op", "fdpp_dtrp", "fdpp_ocsa", "fdpp_etc"),
    ),
}


def _sum_fields(item: dict[str, Any], fields: Sequence[str]) -> float:
    vals = to_number(pd.Series([item.get(f) for f in fields]))
    return float(vals.sum()) if vals.notna().any() else float("nan")


class DartCorpActions(DataSource):
    """자사주 취득·소각, 유상증자, 무상증자·분할, 배당 결정 공시 → corp_actions.

    금액·주식수는 자사주 취득(tsstkAqDecsn)과 유상증자(piicDecsn)만 채운다. 소각·배당 결정은
    거래소공시(I)라 구조화된 상세 API 가 없어 결측으로 둔다(공시 존재·날짜만 사용).
    """

    name = "dart"
    dataset = "corp_actions"
    schema = CORP_ACTIONS

    def __init__(self, env: SourceEnv):
        self.env = env

    def _details(
        self, api: DartApi, cat: str, corps: list[str], start: date, asof: date
    ) -> tuple[dict[str, tuple[float, float]], list[str]]:
        endpoint, share_f, amount_f = DETAIL[cat]
        out: dict[str, tuple[float, float]] = {}
        failed: list[str] = []

        def one(corp: str) -> tuple[dict[str, tuple[float, float]], str | None]:
            params = {"corp_code": corp, "bgn_de": f"{start:%Y%m%d}", "end_de": f"{asof:%Y%m%d}"}
            name = f"{endpoint.split('.')[0]}_{corp}_{start:%Y%m%d}_{asof:%Y%m%d}.json"
            try:
                obj = api.json(endpoint, params, name, asof)
            except DartFatal:
                raise
            except DataSourceError as exc:
                return {}, f"{corp}: {exc.reason}"
            got = {
                str(it.get("rcept_no")): (_sum_fields(it, share_f), _sum_fields(it, amount_f))
                for it in obj.get("list", [])
            }
            return got, None

        for got, err in parallel_map(one, sorted(set(corps)), self.env.fetch.http.workers):
            out.update(got)
            if err:
                failed.append(err)
        return out, failed

    def _fetch(self, asof: date, **params: Any) -> pd.DataFrame:
        months = int(params.get("months", self.env.fetch.corp_actions_lookback_months))
        api = DartApi(self.env)
        disc = scan_disclosures(api, asof, months)
        ev = disc[(~disc["is_amendment"]) & disc["category"].isin(list(ACTION_TYPE))].copy()
        start = month_windows(asof, months)[0][0]
        detail: dict[str, tuple[float, float]] = {}
        failed: list[str] = []
        for cat in DETAIL:
            got, bad = self._details(
                api, cat, ev.loc[ev["category"] == cat, "corp_code"].tolist(), start, asof
            )
            detail.update(got)
            failed += bad
        ev["type"] = ev["category"].map(ACTION_TYPE)
        ev["shares"] = (
            ev["rcept_no"].map(lambda r: detail.get(r, (np.nan, np.nan))[0]).astype("float64")
        )
        ev["amount"] = (
            ev["rcept_no"].map(lambda r: detail.get(r, (np.nan, np.nan))[1]).astype("float64")
        )
        ev = ev.rename(columns={"rcept_dt": "date"})
        if ev.empty:
            df = pd.DataFrame(
                {
                    c: pd.Series(dtype=t)
                    for c, t in (
                        ("ticker", "object"),
                        ("date", "datetime64[ns]"),
                        ("type", "object"),
                        ("amount", "float64"),
                        ("shares", "float64"),
                        ("rcept_no", "object"),
                        ("category", "object"),
                    )
                }
            )
            add_note(df, f"공시검색 {months}개월 동안 해당 공시 없음")
            return df
        grouped = (
            ev.groupby(["ticker", "date", "type"], sort=True)
            .agg(
                amount=("amount", lambda s: s.sum(min_count=1)),
                shares=("shares", lambda s: s.sum(min_count=1)),
                rcept_no=("rcept_no", lambda s: ",".join(sorted(s))),
                category=("category", lambda s: ",".join(sorted(set(s)))),
            )
            .reset_index()
        )
        grouped["amount"] = grouped["amount"].astype("float64")
        grouped["shares"] = grouped["shares"].astype("float64")
        df = sort_frame(grouped, ["ticker", "date", "type"])
        add_note(df, f"공시검색 {months}개월; 소각·배당·분할 결정은 금액·주식수 결측")
        if failed:
            add_note(df, f"상세 조회 실패 {len(failed)}건 (예: {'; '.join(failed[:3])})")
        return df
