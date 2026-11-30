"""망치(Hammer) 엔진 — 소로스식 매크로 (사양서 §5).

indicators(대시보드·Z) → regime(국면) → reflexivity(붐-버스트 단계) → policy(정책 보조) →
rules·theses(가설 카드·반증) → sizing(비중) → instruments(ETF/ETN 후보). 단계 진입점은 `hammer_stage`.
"""

from anvil_hammer.hammer.stage import hammer_stage, run_hammer

__all__ = ["hammer_stage", "run_hammer"]
