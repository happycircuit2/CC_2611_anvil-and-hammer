"""보고서 숫자 서식 (사양서 §7): 금액은 억 원, 비율은 소수 1자리 %, 결측은 "—"."""

from __future__ import annotations

import math
from typing import Any

from anvil_hammer.hammer.stage import NA


def is_na(v: Any) -> bool:
    if v is None:
        return True
    try:
        return math.isnan(float(v))
    except (TypeError, ValueError):
        return False


def pct(v: Any, digits: int = 1, signed: bool = False) -> str:
    """비율(0.123) → '12.3%'. signed 면 부호를 붙인다."""
    if is_na(v):
        return NA
    x = float(v) * 100
    return f"{x:+.{digits}f}%" if signed else f"{x:.{digits}f}%"


def pctp(v: Any, digits: int = 1, signed: bool = False) -> str:
    """이미 % 단위인 값(예: 괴리율 2.3) → '2.3%'."""
    return NA if is_na(v) else pct(float(v) / 100, digits, signed)


def eok(v: Any, digits: int = 0) -> str:
    """원 → 억 원 (천 단위 쉼표)."""
    if is_na(v):
        return NA
    return f"{float(v) / 1e8:,.{digits}f}억"


def num(v: Any, digits: int = 1, signed: bool = False) -> str:
    if is_na(v):
        return NA
    return f"{float(v):+,.{digits}f}" if signed else f"{float(v):,.{digits}f}"


def numc(v: Any, digits: int = 1, signed: bool = False) -> str:
    """`num` 과 같되 절댓값 1조 이상은 '조' 단위로 줄인다 (예: 외국인 순매수 원 단위 누적 → 표 폭 넘침 방지)."""
    if is_na(v) or abs(float(v)) < 1e12:
        return num(v, digits, signed)
    x = float(v) / 1e12
    return f"{x:+,.2f}조" if signed else f"{x:,.2f}조"


def won(v: Any) -> str:
    return NA if is_na(v) else f"{float(v):,.0f}원"


def text(v: Any) -> str:
    return NA if is_na(v) or str(v).strip() == "" else str(v)


FILTERS = {"pct": pct, "pctp": pctp, "eok": eok, "num": num, "numc": numc, "won": won, "text": text}
