"""참고용 검증 (사양서 §10.3) — 모루 분위 백테스트와 국면 판정 사후 검증.

메인 파이프라인(`pipeline.STAGES`)과 분리된 선택 모듈이다. 실행: `python -m anvil_hammer backtest`.
방법론·산출물 계약·실제 실행 방법은 docs/backtest.md, 결정 기록은 docs/adr/0006-p6-validation.md.
"""
