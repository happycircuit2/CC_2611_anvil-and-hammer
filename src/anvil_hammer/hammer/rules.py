"""가설 카드 반증 규칙 파서·평가기 (사양서 §5.5).

카드의 `falsification` 항목은 `{metric: <지표 id>, rule: "<규칙>"}` 이다. 지표 id 는 대시보드 지표
(hammer_rules.yaml 의 source·derived 지표)와 보조 시리즈(`kospi`)를 쓸 수 있다.

문법 (대소문자 무시, 공백 자유)

    rule      := field op number [ "for" N unit ]
    field     := "close" | "level" | "value"           지표 수준 (세 이름은 같은 뜻)
               | "change_" K ("m" | "y")              K개월(년) 절대 변화 (지표 단위, 예: %p)
               | "pct_change_" K ("m" | "y")          K개월(년) 변화율 (%, 예: -3 = −3%)
               | "z"                                  10년 롤링 Z-점수
    op        := "<" | "<=" | ">" | ">=" | "≤" | "≥"
    number    := [+|-] 숫자 [. 숫자]   (천 단위 구분 1,350 / 1_350 허용)
    unit      := "day(s)" | "obs" | "observation(s)"  최근 N개 관측 (일별 지표 전용)
               | "week(s)" | "month(s)"               최근 N개 주말·월말 표본

예: `close < 1350 for 5 days`, `change_3m <= -0.5`, `z >= 2.5`, `pct_change_1m <= -5 for 2 months`

의미
- `for` 가 없으면 asof 이하 **마지막 관측**에서 조건을 본다.
- `for N days|obs` 는 최근 N개 관측이 **모두** 조건을 만족해야 참 (일별 지표가 아니면 평가 불가).
- `for N weeks|months` 는 각 주·월의 마지막 관측(진행 중인 기간 포함)을 표본으로 최근 N개 모두 만족.
- 변화 정의는 대시보드와 같다(`indicators.change_series`). 결측·자료 부족이면 결과는 **None**("—").
  지표의 최신 관측에서 필드 값을 계산할 수 없으면(예: 1개월 전 값 결측) 더 오래된 값으로 판정하지 않고 None.
- 경계: `<` 는 같으면 거짓, `<=` 는 같으면 참. 비교 전에 값을 소수 9자리로 반올림한다.
- 동등 비교(`==`, `!=`)는 부동소수 비교라 허용하지 않는다.

잘못된 규칙은 `RuleSyntaxError`(`ConfigError` 하위 → CLI 종료 코드 2)로, 규칙 원문과 이유를 담는다.
"""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pandas as pd

from anvil_hammer.errors import ConfigError
from anvil_hammer.hammer.indicators import MacroPanel, infer_freq

GRAMMAR = "<field> <op> <number> [for <N> days|obs|weeks|months]"
FIELDS_HELP = "close|level|value, change_<K>m|y, pct_change_<K>m|y, z"

OPS: dict[str, Callable[[Any, Any], Any]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
_OP_ALIASES = {"≤": "<=", "≥": ">=", "=<": "<=", "=>": ">="}
_UNITS = {
    "day": "obs",
    "days": "obs",
    "obs": "obs",
    "observation": "obs",
    "observations": "obs",
    "week": "week",
    "weeks": "week",
    "month": "month",
    "months": "month",
}

_NUM = r"[+-]?(?:\d{1,3}(?:[,_]\d{3})+|\d+)(?:\.\d+)?"
_RULE_RE = re.compile(
    r"^\s*(?P<field>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?P<op><=|>=|=<|=>|<|>|≤|≥|==|!=|=)\s*"
    rf"(?P<num>{_NUM})\s*"
    r"(?:for\s+(?P<n>[+-]?\d+)\s*(?P<unit>[A-Za-z]+)\s*)?$",
    re.IGNORECASE,
)
_FIELD_RE = re.compile(r"^(?P<kind>change|pct_change)_(?P<k>\d+)(?P<u>[my])$")


class RuleSyntaxError(ConfigError):
    """반증 규칙 문법 오류."""

    def __init__(self, text: str, reason: str, where: str = ""):
        self.text = text
        self.reason = reason
        prefix = f"{where}: " if where else ""
        super().__init__(f"{prefix}반증 규칙 {text!r} 해석 실패 — {reason}. 문법: {GRAMMAR}")


@dataclass(frozen=True)
class Rule:
    text: str
    field: str  # level | change | pct_change | z
    months: int | None
    op: str
    threshold: float
    window: int | None = None
    unit: str | None = None  # obs | week | month

    def describe(self) -> str:
        f = self.field if self.months is None else f"{self.field}_{self.months}m"
        tail = "" if self.window is None else f" for {self.window} {self.unit}"
        return f"{f} {self.op} {self.threshold:g}{tail}"


def _parse_field(raw: str, text: str) -> tuple[str, int | None]:
    f = raw.lower()
    if f in ("close", "level", "value"):
        return "level", None
    if f == "z":
        return "z", None
    m = _FIELD_RE.match(f)
    if m:
        k = int(m.group("k"))
        if k <= 0:
            raise RuleSyntaxError(text, f"변화 기간은 1 이상이어야 함 ({raw})")
        months = k * 12 if m.group("u") == "y" else k
        return m.group("kind"), months
    raise RuleSyntaxError(text, f"알 수 없는 필드 {raw!r} (가능: {FIELDS_HELP})")


def parse_rule(text: Any, where: str = "") -> Rule:
    """규칙 문자열을 `Rule` 로. 실패하면 `RuleSyntaxError`."""
    if not isinstance(text, str) or not text.strip():
        raise RuleSyntaxError(str(text), "빈 규칙", where)
    m = _RULE_RE.match(text)
    if not m:
        raise RuleSyntaxError(text, _diagnose(text), where)
    try:
        field, months = _parse_field(m.group("field"), text)
    except RuleSyntaxError as exc:
        raise RuleSyntaxError(text, exc.reason, where) from None
    op = _OP_ALIASES.get(m.group("op"), m.group("op"))
    if op not in OPS:
        raise RuleSyntaxError(
            text, f"연산자 {m.group('op')!r} 는 허용되지 않음 (<, <=, >, >= 만)", where
        )
    threshold = float(m.group("num").replace(",", "").replace("_", ""))
    window = unit = None
    if m.group("n") is not None:
        window = int(m.group("n"))
        if window < 1:
            raise RuleSyntaxError(text, f"for 뒤 기간은 1 이상이어야 함 ({window})", where)
        u = m.group("unit").lower()
        if u not in _UNITS:
            raise RuleSyntaxError(
                text, f"알 수 없는 기간 단위 {m.group('unit')!r} (days|obs|weeks|months)", where
            )
        unit = _UNITS[u]
    return Rule(text.strip(), field, months, op, threshold, window, unit)


def _diagnose(text: str) -> str:
    t = text.strip()
    if not re.match(r"^[A-Za-z_]", t):
        return "필드 이름으로 시작해야 함"
    if not re.search(r"<=|>=|<|>|≤|≥|=", t):
        return "비교 연산자(<, <=, >, >=)가 없음"
    m = re.match(r"^\s*[A-Za-z_][A-Za-z0-9_]*\s*(?:<=|>=|=<|=>|<|>|≤|≥|==|!=|=)\s*(.*)$", t)
    rest = m.group(1) if m else ""
    if not re.match(_NUM, rest):
        return f"연산자 뒤에 숫자가 필요함 ({rest[:20]!r})"
    tail = re.sub(rf"^{_NUM}\s*", "", rest)
    if tail and not tail.lower().startswith("for"):
        return f"숫자 뒤에는 'for <N> <단위>' 만 올 수 있음 ({tail[:20]!r})"
    return "'for <N> <단위>' 형식이 아님 (예: for 5 days)"


# --------------------------------------------------------------------------- 평가
@dataclass
class RuleResult:
    metric: str
    rule: Rule
    triggered: bool | None
    value: float | None = None
    as_of: str | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "rule": self.rule.text,
            "triggered": self.triggered,
            "value": self.value,
            "as_of": self.as_of,
            "reason": self.reason,
        }


def field_series(panel: MacroPanel, metric: str, rule: Rule) -> pd.Series:
    if rule.field == "level":
        return panel.series(metric)
    if rule.field == "z":
        return panel.zstats(metric).z
    assert rule.months is not None
    return panel.changes(metric, rule.months, pct=rule.field == "pct_change")


def evaluate_rule(panel: MacroPanel, metric: str, rule: Rule) -> RuleResult:
    s = field_series(panel, metric, rule).dropna()
    if s.empty:
        why = "지표 결측" if not panel.has(metric) else "값 계산 불가 (이력 부족)"
        return RuleResult(metric, rule, None, reason=why)
    latest = panel.series(metric).index[-1]
    if s.index[-1] != latest:
        # 최신 관측에서 필드를 계산할 수 없으면 더 오래된 값으로 판정하지 않는다
        return RuleResult(
            metric,
            rule,
            None,
            as_of=latest.strftime("%Y-%m-%d"),
            reason=f"최신 관측({latest:%Y-%m-%d})에서 값 계산 불가 — 평가 불가",
        )
    cmp = OPS[rule.op]
    if rule.window is None:
        sample = s.iloc[-1:]
    elif rule.unit == "obs":
        if infer_freq(panel.series(metric)) != "D":
            return RuleResult(
                metric, rule, None, reason="일별 지표가 아니라 'for N days' 평가 불가"
            )
        sample = s.iloc[-rule.window :]
    else:
        code = "W" if rule.unit == "week" else "M"
        sample = s.groupby(s.index.to_period(code), sort=True).last().iloc[-rule.window :]
    last_val, last_ts = float(s.iloc[-1]), s.index[-1]
    as_of = last_ts.strftime("%Y-%m-%d")
    if rule.window is not None and len(sample) < rule.window:
        return RuleResult(
            metric,
            rule,
            None,
            last_val,
            as_of,
            f"관측 {len(sample)}개 < {rule.window} — 평가 불가",
        )
    hits = [bool(cmp(round(float(v), 9), rule.threshold)) for v in sample]
    triggered = all(hits)
    reason = "조건 충족" if triggered else "조건 미충족"
    if rule.window is not None:
        reason += f" ({sum(hits)}/{rule.window})"
    if panel.is_stale(metric):
        reason += " · 오래된 값"
    return RuleResult(metric, rule, triggered, round(last_val, 6), as_of, reason)
