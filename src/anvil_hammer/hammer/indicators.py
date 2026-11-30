"""망치 매크로 대시보드 (사양서 §5.2).

각 지표에 대해 수준, 1·3·12개월 변화, **10년 롤링 Z-점수**, 방향, |Z| ≥ 2 불균형 플래그를 계산한다.

정의 (보고서 부록·테스트의 기준)
- **수준(level)**: asof 이하 마지막 관측값과 그 날짜(`level_date`). 월·분기 자료는 기간 말일 날짜다.
- **N개월 변화(chg_Nm)**: `level − 값(level_date − N개월)`. 단위는 지표 단위 그대로(%, %p, 원 …).
  기준일이 월말이면 N개월 전도 월말로 맞춘다(11-30 − 3개월 → 08-31). 그 날짜 이하 마지막 관측값을 쓰되
  `CHANGE_TOLERANCE_DAYS`(10일)보다 오래된 값이면 결측 — 분기 자료의 1개월 변화는 "—" 가 된다.
- **Z-점수**: `(x_t − mean) / std`, 창은 t 를 포함한 직전 `int(window_years × 365.25)`일
  (10년 = 3,652일, 왼쪽 열린 구간 (t − 3,652일, t]),
  표본 표준편차(ddof=1). 관측 `MIN_Z_OBS`(8)개 미만, 이력 `min_history_years` 미만, std ≈ 0 이면 결측.
  이력이 창보다 짧으면 `short_history` 로 표시한다(KRX 지수·ETF 계열은 수집 기간이 짧다).
- **방향**: 첫 변화 창(기본 1개월) 변화의 부호 → up ↑ / down ↓ / flat →, 결측이면 "—".
- **불균형 플래그**: |Z| ≥ imbalance_z (경계 포함).
- **파생 지표**: `derived: "fed_funds - bok_base_rate"` 처럼 지표 id·숫자·`+ - * /`·괄호만 쓰는 식.
  피연산자 날짜의 합집합에서 각 값을 직전 값으로 채운(as-of) 뒤 계산한다(모든 피연산자가 시작된 뒤부터).
  피연산자 직전 관측이 그 주기의 '오래된 값' 기준(`STALE_DAYS`)보다 오래된 날짜는 계산하지 않는다
  → 한 피연산자가 갱신을 멈추면 파생 지표도 그 시점에서 끝나 오래된 값으로 표시된다.
- 결측 지표는 `status = "missing"` 으로 두고 진행한다(CSV 에는 "—").
"""

from __future__ import annotations

import ast
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from anvil_hammer.config import HammerRules
from anvil_hammer.errors import ConfigError

DAYS_PER_YEAR = 365.25
CHANGE_TOLERANCE_DAYS = 10
MIN_Z_OBS = 8
STD_EPS = 1e-9
#: 주기별 '오래된 값' 기준 (asof − level_date 일수). 월 자료는 1~2개월 발표 시차가 정상이다.
STALE_DAYS = {"D": 14, "M": 100, "Q": 200, "A": 500}
#: 설정 지표는 아니지만 fetch 가 함께 받는 보조 시리즈 (registry.EXTRA_SERIES)
AUX_SERIES = ("kospi",)

LABELS: dict[str, str] = {
    "bok_base_rate": "한은 기준금리",
    "fed_funds": "미 연방기금금리",
    "us_kr_rate_gap": "한미 금리차 (미−한)",
    "ktb_3y": "국고채 3년",
    "ktb_10y": "국고채 10년",
    "ktb_term_spread": "장단기 스프레드 (10년−3년)",
    "usdkrw": "원/달러",
    "dxy": "달러지수 (광의)",
    "jpykrw": "원/엔 (100엔)",
    "current_account_12m": "경상수지 12개월 합",
    "fx_reserves": "외환보유액",
    "foreign_net_buy_20d": "외국인 KOSPI 순매수 (20일 누적)",
    "exports_yoy": "수출 YoY",
    "semis_exports_yoy": "반도체 수출 YoY (금액지수)",
    "copper": "구리 가격",
    "kr_cpi_yoy": "한국 CPI YoY",
    "us_cpi_yoy": "미국 CPI YoY",
    "wti": "WTI",
    "household_credit_yoy": "가계신용 YoY",
    "m2_yoy": "M2 YoY",
    "margin_debt_to_mktcap": "신용융자잔고/시가총액",
    "investor_deposits": "투자자예탁금",
    "kospi_pbr": "KOSPI PBR",
    "kospi_per": "KOSPI PER",
    "kospi_200dma_gap": "KOSPI 200일선 괴리",
    "vkospi": "VKOSPI",
    "retail_net_buy_concentration": "개인 순매수 집중도",
    "leveraged_etf_value_share": "레버리지·인버스 ETF 거래대금 비중",
    "kospi": "KOSPI",
}

ARROWS = {"up": "↑", "down": "↓", "flat": "→", None: "—"}


def label(series_id: str) -> str:
    return LABELS.get(series_id, series_id)


# --------------------------------------------------------------------------- 파생 지표 식
_BINOPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}


def expression_names(expr: str, owner: str = "") -> list[str]:
    """파생 지표 식을 검사하고 참조하는 지표 id 를 돌려준다. 허용되지 않은 문법은 `ConfigError`."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ConfigError(f"파생 지표 {owner}: 식을 해석할 수 없음 {expr!r} ({exc.msg})") from None
    names: list[str] = []

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.Expression):
            walk(node.body)
        elif isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            walk(node.left)
            walk(node.right)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd | ast.USub):
            walk(node.operand)
        elif isinstance(node, ast.Name):
            names.append(node.id)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, int | float)
            and not isinstance(node.value, bool)
        ):
            pass
        else:
            raise ConfigError(
                f"파생 지표 {owner}: 허용되지 않은 식 요소 {type(node).__name__} in {expr!r} "
                "(지표 id·숫자·+ - * /·괄호만 가능)"
            )

    walk(tree)
    return sorted(set(names))


def _evaluate(node: ast.AST, env: dict[str, pd.Series]) -> Any:
    if isinstance(node, ast.Expression):
        return _evaluate(node.body, env)
    if isinstance(node, ast.BinOp):
        a, b = _evaluate(node.left, env), _evaluate(node.right, env)
        op = _BINOPS[type(node.op)]
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        return a / b
    if isinstance(node, ast.UnaryOp):
        v = _evaluate(node.operand, env)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.Constant):
        return float(node.value)
    raise AssertionError(type(node).__name__)  # expression_names 가 먼저 걸러낸다


def evaluate_expression(
    expr: str, operands: dict[str, pd.Series], max_age_days: dict[str, int] | None = None
) -> pd.Series:
    """피연산자 시계열을 날짜 합집합에 as-of 정렬(직전 값 채움)한 뒤 식을 계산한다.

    max_age_days: 피연산자별로 직전 관측이 이 일수보다 오래되면 그 날짜는 계산하지 않는다
    (한 피연산자가 갱신을 멈췄는데 파생 지표가 최신처럼 보이는 것을 막는다).
    """
    frame = pd.concat(operands, axis=1, sort=True).sort_index(kind="mergesort")
    filled = frame.ffill()
    if max_age_days:
        for k, s in operands.items():
            if k not in max_age_days:
                continue
            seen = pd.Series(s.index, index=s.index).reindex(frame.index).ffill()
            age = (frame.index - pd.DatetimeIndex(seen)).days
            filled.loc[np.asarray(age > max_age_days[k]), k] = np.nan
    frame = filled.dropna(how="any")
    env = {k: frame[k] for k in operands}
    out = _evaluate(ast.parse(expr, mode="eval"), env)
    if not isinstance(out, pd.Series):  # 상수식
        out = pd.Series(out, index=frame.index, dtype="float64")
    out = out.astype("float64").replace([np.inf, -np.inf], np.nan).dropna()
    return out


# --------------------------------------------------------------------------- 시계열 계산
def infer_freq(s: pd.Series) -> str:
    """관측 간격 중앙값으로 주기 추정: D(≤7일) · M(≤45일) · Q(≤135일) · A."""
    if len(s) < 2:
        return "D"
    days = np.diff(s.index.values[-60:]).astype("timedelta64[D]").astype("float64")
    med = float(np.median(days))
    if med <= 7:
        return "D"
    if med <= 45:
        return "M"
    if med <= 135:
        return "Q"
    return "A"


def months_back(index: pd.DatetimeIndex, months: int) -> pd.DatetimeIndex:
    """각 날짜의 N개월 전. 월말 날짜는 N개월 전 월말로 맞춘다 (11-30 → 08-31)."""
    target = index - pd.DateOffset(months=months)
    rolled = target + pd.offsets.MonthEnd(0)
    return pd.DatetimeIndex(np.where(index.is_month_end, rolled, target))


def asof_lookup(
    s: pd.Series, targets: pd.DatetimeIndex, tolerance_days: float = CHANGE_TOLERANCE_DAYS
) -> np.ndarray:
    """targets 각각에 대해 그 날짜 이하 마지막 값. tolerance 보다 오래된 값이면 NaN."""
    if s.empty:
        return np.full(len(targets), np.nan)
    pos = s.index.searchsorted(targets, side="right") - 1
    safe = pos.clip(0)
    found = s.index[safe]
    limit = np.timedelta64(round(tolerance_days * 86400), "s")
    ok = (pos >= 0) & ((targets - found).to_numpy() <= limit)
    vals = s.to_numpy(dtype="float64")[safe]
    return np.where(ok, vals, np.nan)


def change_series(s: pd.Series, months: int, pct: bool = False) -> pd.Series:
    """N개월 변화 시계열: 절대 변화(기본) 또는 % 변화(pct=True, 이전 값이 0 이면 결측)."""
    if s.empty:
        return s.astype("float64")
    prev = asof_lookup(s, months_back(s.index, months))
    cur = s.to_numpy(dtype="float64")
    if pct:
        with np.errstate(divide="ignore", invalid="ignore"):
            out = np.where(prev != 0, (cur / prev - 1.0) * 100.0, np.nan)
    else:
        out = cur - prev
    return pd.Series(out, index=s.index, dtype="float64")


@dataclass(frozen=True)
class ZStats:
    z: pd.Series
    mean: pd.Series
    std: pd.Series
    count: pd.Series
    span_years: pd.Series


def zscore_stats(s: pd.Series, window_years: float, min_history_years: float) -> ZStats:
    """시간 기준 롤링 Z (창: t 포함 직전 window_years 년, 표본 std).

    관측 수 < MIN_Z_OBS, 이력 < min_history_years, std ≈ 0 (≤ 1e-9 × max(|mean|, 1)) 인 시점은 NaN.
    """
    s = s.dropna().astype("float64")
    if s.empty:
        empty = pd.Series(dtype="float64")
        return ZStats(empty, empty, empty, empty, empty)
    win = f"{int(window_years * DAYS_PER_YEAR)}D"
    roll = s.rolling(win, min_periods=1)
    mean, std, count = roll.mean(), roll.std(ddof=1), roll.count()
    span = pd.Series(
        (s.index - s.index[0]).days / DAYS_PER_YEAR, index=s.index, dtype="float64"
    ).clip(upper=window_years)
    # std 가 평균 크기 대비 부동소수 오차 수준이면 0 으로 본다 (상수·등비 시계열의 가짜 Z 방지)
    flat = std <= STD_EPS * np.maximum(mean.abs(), 1.0)
    ok = (count >= MIN_Z_OBS) & ~flat & (span >= min_history_years - 1e-9)
    z = ((s - mean) / std).where(ok)
    return ZStats(z, mean.where(ok), std.where(ok), count, span)


def last_valid(s: pd.Series) -> tuple[float | None, pd.Timestamp | None]:
    s = s.dropna()
    if s.empty:
        return None, None
    return float(s.iloc[-1]), s.index[-1]


# --------------------------------------------------------------------------- 패널
class MacroPanel:
    """asof 시점의 매크로 시계열 모음 (fetch 의 macro 캐시 + 파생 지표).

    지표 시계열·Z·변화를 한 곳에서 계산해 국면·단계·반증 규칙이 같은 정의를 쓰게 한다.
    """

    def __init__(
        self,
        macro: pd.DataFrame | None,
        asof: date,
        rules: HammerRules,
        window_years: float,
        min_history_years: float,
    ):
        self.asof = pd.Timestamp(asof).normalize()
        self.window_years = float(window_years)
        self.min_history_years = float(min_history_years)
        self.defs: dict[str, tuple[str, Any]] = {
            d.id: (block, d) for block, items in rules.indicators.items() for d in items
        }
        self._series: dict[str, pd.Series] = {}
        self.units: dict[str, str] = {}
        self.sources: dict[str, str] = {}
        self.notes: list[str] = []
        if macro is not None and len(macro):
            self._load(macro)
        self._derive()
        self._z: dict[str, ZStats] = {}
        self._fields: dict[tuple[str, str, int, bool], pd.Series] = {}

    # ----------------------------------------------------------------- 적재
    def _load(self, macro: pd.DataFrame) -> None:
        df = macro.copy()
        df["date"] = pd.to_datetime(df["date"]).dt.normalize()
        df = df[(df["date"] <= self.asof) & df["value"].notna()]
        df = df.sort_values(["series_id", "date"], kind="mergesort")
        for sid, g in df.groupby("series_id", sort=True):
            s = pd.Series(
                g["value"].astype("float64").to_numpy(),
                index=pd.DatetimeIndex(g["date"]),
                name=str(sid),
            )
            s = s[~s.index.duplicated(keep="last")]
            self._series[str(sid)] = s
            units = g["unit"].dropna().astype(str) if "unit" in g else pd.Series(dtype=str)
            self.units[str(sid)] = units.iloc[-1] if len(units) else ""
            self.sources[str(sid)] = str(g["source"].iloc[-1])

    def known_ids(self) -> set[str]:
        return set(self.defs) | set(AUX_SERIES) | set(self._series)

    def _derive(self) -> None:
        pending: dict[str, tuple[str, list[str]]] = {}
        for sid, (_, d) in self.defs.items():
            if d.derived:
                pending[sid] = (d.derived, expression_names(d.derived, sid))
        known = self.known_ids()
        for sid, (expr, names) in sorted(pending.items()):
            unknown = [n for n in names if n not in known]
            if unknown:
                raise ConfigError(f"파생 지표 {sid}: 알 수 없는 지표 {unknown} in {expr!r}")
        done: set[str] = set()
        while pending:
            ready = sorted(k for k, (_, ns) in pending.items() if not set(ns) & set(pending))
            if not ready:
                raise ConfigError(f"파생 지표 순환 참조: {sorted(pending)}")
            for sid in ready:
                expr, names = pending.pop(sid)
                done.add(sid)
                operands = {n: self._series.get(n, pd.Series(dtype="float64")) for n in names}
                missing = [n for n, s in operands.items() if s.empty]
                if missing:
                    self.notes.append(f"{sid}: 피연산자 결측 {missing} → 계산 안 함")
                    continue
                ages = {n: STALE_DAYS[infer_freq(s)] for n, s in operands.items()}
                derived = evaluate_expression(expr, operands, ages).rename(sid)
                if derived.empty:
                    self.notes.append(f"{sid}: 피연산자 날짜가 겹치지 않음 → 계산 안 함")
                    continue
                self._series[sid] = derived
                units = {self.units.get(n, "") for n in names}
                self.units[sid] = units.pop() if len(units) == 1 else ""
                self.sources[sid] = "derived"

    # ----------------------------------------------------------------- 조회
    def has(self, sid: str) -> bool:
        return not self.series(sid).empty

    def series(self, sid: str) -> pd.Series:
        return self._series.get(sid, pd.Series(dtype="float64", name=sid))

    def freq(self, sid: str) -> str:
        return infer_freq(self.series(sid))

    def is_stale(self, sid: str, when: pd.Timestamp | None = None) -> bool:
        s = self.series(sid)
        if s.empty:
            return True
        when = s.index[-1] if when is None else when
        return (self.asof - when).days > STALE_DAYS[infer_freq(s)]

    def zstats(self, sid: str) -> ZStats:
        if sid not in self._z:
            self._z[sid] = zscore_stats(self.series(sid), self.window_years, self.min_history_years)
        return self._z[sid]

    def zscore_of(self, s: pd.Series) -> pd.Series:
        """임의 시계열(변화 시계열 등)의 롤링 Z (같은 창·최소 이력)."""
        return zscore_stats(s, self.window_years, self.min_history_years).z

    def changes(self, sid: str, months: int, pct: bool = False) -> pd.Series:
        key = (sid, "chg", months, pct)
        if key not in self._fields:
            self._fields[key] = change_series(self.series(sid), months, pct)
        return self._fields[key]

    def last(self, sid: str) -> tuple[float | None, pd.Timestamp | None]:
        return last_valid(self.series(sid))

    def last_z(self, sid: str) -> float | None:
        s = self.series(sid)
        if s.empty:
            return None
        z = self.zstats(sid).z
        v = z.iloc[-1] if len(z) else np.nan
        return None if pd.isna(v) else float(v)


# --------------------------------------------------------------------------- 대시보드
@dataclass
class IndicatorRow:
    block: str
    id: str
    label: str
    kind: str  # source | derived
    source: str | None
    unit: str
    freq: str | None
    level: float | None = None
    level_date: pd.Timestamp | None = None
    changes: dict[int, float | None] = field(default_factory=dict)
    z: float | None = None
    z_mean: float | None = None
    z_std: float | None = None
    z_obs: int | None = None
    z_years: float | None = None
    imbalance: bool | None = None
    direction: str | None = None
    stale: bool | None = None
    short_history: bool | None = None
    status: str = "missing"
    note: str = ""

    @property
    def arrow(self) -> str:
        return ARROWS[self.direction]


def _num(v: Any) -> float | None:
    if v is None:
        return None
    f = float(v)
    return None if math.isnan(f) else f


def build_row(
    panel: MacroPanel,
    block: str,
    d: Any,
    change_windows: Iterable[int],
    imbalance_z: float,
) -> IndicatorRow:
    s = panel.series(d.id)
    row = IndicatorRow(
        block=block,
        id=d.id,
        label=label(d.id),
        kind="derived" if d.derived else "source",
        source=panel.sources.get(d.id, d.source or "derived"),
        unit=panel.units.get(d.id, ""),
        freq=None,
    )
    windows = list(change_windows)
    if s.empty:
        row.changes = dict.fromkeys(windows)
        row.note = "데이터 결측"
        return row
    row.status = "ok"
    row.freq = infer_freq(s)
    row.level, row.level_date = float(s.iloc[-1]), s.index[-1]
    row.changes = {m: _num(panel.changes(d.id, m).iloc[-1]) for m in windows}
    st = panel.zstats(d.id)
    row.z = _num(st.z.iloc[-1])
    row.z_mean = _num(st.mean.iloc[-1])
    row.z_std = _num(st.std.iloc[-1])
    row.z_obs = int(st.count.iloc[-1])
    row.z_years = round(float(st.span_years.iloc[-1]), 2)
    row.short_history = row.z_years < panel.window_years - 1e-9
    row.imbalance = None if row.z is None else abs(row.z) >= imbalance_z - 1e-12
    row.stale = panel.is_stale(d.id)
    first = next((row.changes[m] for m in windows if row.changes[m] is not None), None)
    if first is not None:
        row.direction = "up" if first > 0 else "down" if first < 0 else "flat"
    notes = []
    if row.z is None:
        notes.append(f"Z 계산 불가 (이력 {row.z_years}년·{row.z_obs}개)")
    elif row.short_history:
        notes.append(f"짧은 이력 Z ({row.z_years}년)")
    if row.stale:
        notes.append(f"오래된 값 ({row.level_date:%Y-%m-%d})")
    row.note = "; ".join(notes)
    return row


def dashboard(
    panel: MacroPanel, rules: HammerRules, imbalance_z: float, change_windows: Iterable[int]
) -> list[IndicatorRow]:
    """설정 순서(블록 → 지표)대로 대시보드 행을 만든다."""
    windows = list(change_windows)
    return [
        build_row(panel, block, d, windows, imbalance_z)
        for block, items in rules.indicators.items()
        for d in items
    ]


def dashboard_frame(rows: list[IndicatorRow], change_windows: Iterable[int]) -> pd.DataFrame:
    windows = list(change_windows)
    recs = []
    for r in rows:
        rec: dict[str, Any] = {
            "block": r.block,
            "id": r.id,
            "label": r.label,
            "kind": r.kind,
            "source": r.source,
            "unit": r.unit,
            "freq": r.freq,
            "level": r.level,
            "level_date": None if r.level_date is None else r.level_date.strftime("%Y-%m-%d"),
        }
        for m in windows:
            rec[f"chg_{m}m"] = r.changes.get(m)
        rec.update(
            {
                "z": r.z,
                "z_mean": r.z_mean,
                "z_std": r.z_std,
                "z_obs": r.z_obs,
                "z_years": r.z_years,
                "imbalance": r.imbalance,
                "direction": r.direction,
                "arrow": r.arrow,
                "stale": r.stale,
                "short_history": r.short_history,
                "status": r.status,
                "note": r.note,
            }
        )
        recs.append(rec)
    df = pd.DataFrame(recs)
    if len(df):
        df["z_obs"] = df["z_obs"].astype("Int64")
    return df
