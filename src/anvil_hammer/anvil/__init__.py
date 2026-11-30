"""모루(Anvil) 엔진 — 버핏식 종목 발굴 (사양서 §4). 구현: P2 (결정 기록: docs/adr/0003-p2-anvil-engine.md).

모듈: universe(§4.1 제외 필터·금융 트랙), metrics(§4.2 Q/C/F/M/V), gates(§4.3 AND 관문, 탈락 사유 기록),
scoring(§4.4 백분위·업종 중립), valuation(§4.5 오너 어닝 DCF 3 시나리오), qualitative(§4.6 정성 상태·자동 근거),
stage(파이프라인 `anvil` 단계, 산출물 저장).
산출물: output/YYYY-MM/tables/anvil_candidates.csv, anvil_gate_failures.csv, anvil_universe.csv, anvil_metrics.csv
"""
