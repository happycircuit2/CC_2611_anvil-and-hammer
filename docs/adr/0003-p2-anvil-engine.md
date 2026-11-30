# ADR-0003: P2 모루 엔진 — 결측 처리, 점수 모집단, 오너 어닝 하한, 산출물 형식

**Status:** Accepted
**Date:** 2026-11-30
**Deciders:** 프로젝트 소유자

## Context

사양서 §4(유니버스·지표·관문·점수·내재가치·정성)를 P1 데이터 위에 구현한다. 실데이터 확인 결과:
DART 재무의 감가상각비는 현금흐름표에 따로 없는 회사가 많아 대부분 결측이고, KRX Open API 종목정보에는
업종이 없으며, 금융업(은행·보험)의 전체 재무제표 API 는 FY2023 사업보고서부터만 응답한다.
파이프라인 계약상 P2 는 `pipeline.STAGES["anvil"]` 만 바꿀 수 있고 `run()` 의 예외 처리는 건드리지 않는다.

## Decision

1. **필수 데이터 결측은 단계 실패가 아니라 `status: "unavailable"`.** 가격·재무 캐시가 없으면 헤더만 있는
   표를 남기고 다음 단계로 간다 (`run()` 이 `DataUnavailable` 을 잡지 않아 종료 코드 4로 끝나면 snapshot 이
   남지 않기 때문). 그 밖의 결측은 지표 NaN + `why`(사유) → 관문 "판정 불가".
2. **관문 판정은 3값**(pass/fail/na). fail 이 하나라도 있으면 "탈락", 아니면 na 가 있으면 "판정 불가".
   경계값은 포함(≥, ≤)이고 부동소수 오차 1e-12 를 허용한다. 순현금이면 F1 자동 통과, 순차입인데
   EBITDA ≤ 0 이면 F1 탈락.
3. **오너 어닝 보수적 하한.** 감가상각비·CAPEX 결측 시 `min` 규칙(및 k ≤ 1)에서는 OE ≥ 순이익이므로
   순이익을 하한으로 쓰고 `oe_lower_bound` 로 표시한다. k > 1 이면 하한이 없어 NaN.
   EBITDA 도 같은 이유로 영업이익을 하한으로 써 F1 을 보수적으로 키운다.
4. **비율 정의.** C2 = Σ영업현금흐름/Σ순이익(연도별 비율 평균은 적자 연도에서 폭주), Q2 는 모표준편차,
   F2 이자비용 0 은 상한 1000(CSV 에 inf 금지), M2 는 주식 수 1.5배 이상 또는 분할·무상증자 공시가 있으면
   액면분할과 구분할 수 없어 판정 불가, M1·M2 기준점은 N년이 없으면 가장 긴 가용 기간.
5. **점수 모집단 = 트랙별 유니버스 포함 종목**(관문 통과 여부 무관 — 통과 종목 수에 점수가 흔들리지 않게).
   업종 중립은 업종 종목 수 ≥ `sector_min_group` 일 때만, 아니면 **트랙 전체** 모집단 백분위.
   백분위 = 100·(순위−0.5)/n, 동순위 평균. 지표 방향은 `scoring.METRIC_SPECS` 에 명시.
   구조상 해당 없는 그룹(금융 트랙의 cash·safety)은 가중치 재정규화, 데이터 결측 그룹은 중립 50.
6. **금융 트랙.** 업종명(은행·보험·증권·금융·신탁·저축; KRX 분류상 지주회사는 "기타 금융업")으로 판정,
   업종이 없으면 종목명 규칙. V1 은 순이익 수익률, V3 은 PBR. 자본적정성은 데이터가 없어 미적용.
7. **DCF 시나리오**는 기준 (g, r) 에 `anvil_rules.valuation_scenarios` 이동폭(비관 g−3%p·r+1%p, 낙관
   g+2%p·r−1%p). r 은 `g_term + 1%p` 아래로 내려가지 않는다. CAGR 계산 불가 시 g = 0. 금융 트랙도 같은
   식(오너 어닝 ≈ 순이익)으로 계산한다(P4 후보 조건 "안전마진 ≥ 0" 이 금융주를 일괄 배제하지 않게).
8. **새 설정은 `anvil_rules.yaml` 에만 추가**(`metrics`, `scoring`, `valuation_scenarios`, pydantic 모델 동시
   추가, 모두 기본값 있음) — 병렬 작업 중인 P3 와 `settings.yaml` 충돌을 피한다.
9. **P1 어댑터 버그 수정 2건** (공개 API 변화 없음): (a) 과거 사업보고서가 비면 한 해 뒤 보고서를 한 번 더
   부른다 — 금융업은 FY2023 보고서가 2021~2023 을 채움. (b) 소유주지분 태그가 자본금과 같은 값이면
   잘못된 태그(납입자본 행)로 보고 자본총계를 쓴다. 모루 쪽에는 정보용 `data_flags`(자기자본 5배 급변,
   |ROE| > 100%)를 둬 비슷한 매핑 오류가 표에 드러나게 한다.
10. **전면 재심사 호와 정기 호의 계산은 같다.** 재무는 PIT(접수일) 기준이고 연간 재무만 쓰므로 재무 입력은
    사실상 4월호(사업보고서)에만 바뀐다. 매월 바뀌는 것은 가격 의존 지표(V1~V4, M1)와 공시 근거다.
    `full_rescreen` 값은 요약에 기록만 한다.

## 산출물 형식 (P4 가 읽는 계약)

`output/YYYY-MM/tables/` (UTF-8, 쉼표, 결측은 빈 칸, 금액은 원, 비율은 소수)

| 파일 | 행 | 주요 열 |
|---|---|---|
| `anvil_candidates.csv` | 관문 통과 종목, `rank` 순 | rank, ticker, name, market, industry, track, anvil_score, score_{quality,cash,safety,steward,value}, close, mktcap, shares, iv_{bear,base,bull}, iv_per_share_{…}, margin_of_safety(=V4, mos_base), mos_bear, mos_bull, price_badge, badges("가격 매력"), qualitative_status("완료"/"정성 검토 미완료"), qualitative_complete, reviewed_at, sell_trigger_count, sell_triggers(" \| " 구분), in_top_n, fy_start, latest_fy, 지표 열(`metrics.METRIC_COLUMNS`), data_flags, oe_lower_bound, g_base, roe_by_year("연도:값;…" 스파크라인용), ev_*(자동 근거), score_note, valuation_note |
| `anvil_gate_failures.csv` | (종목, 관문) 탈락·판정 불가 | ticker, name, track, gate, code, label, value, threshold, result("탈락"/"판정 불가"), reason |
| `anvil_universe.csv` | 상장 종목 전체 | ticker, name, market, industry, track, track_basis, included, exclusion_reason("; " 구분), gate_status … |
| `anvil_metrics.csv` | 유니버스 포함 종목 | 후보 표 열 + gate_status, pct_<지표>, code_<코드> |
| `anvil_holdings_review.csv` | `paths.holdings` 있을 때 | ticker, gate_status, gate_reasons, rank, flags |

`snapshot.json` 의 `artifacts.anvil`: `status`, `funnel`(listed→universe→gate_pass, 트랙별), `exclusions`(사유별
건수), `gate_failures_by_gate`, `top`(상위 top_n: 점수·그룹 점수·주당 내재가치 범위·안전마진·배지·정성 상태),
`assumptions`(r·g·시나리오·유지 CAPEX·세율·국고채 기준일·오너 어닝 하한 종목 수), `scoring`, `inputs`, `notes`,
`tables`, `holdings_review`.

## Consequences

- 쉬워지는 것: P4 는 CSV 와 요약만으로 깔때기·스코어카드·부록 표를 만들 수 있다. 모든 탈락·결측에 사유가 있다.
- 어려워지는 것: 감가상각비 결측이 많아 오너 어닝이 대부분 순이익(하한)과 같다 → 자본 경량성(Q5 CAPEX/감가상각)
  점수도 결측이 많다. KRX Open API 를 1순위로 쓰면 업종이 없어 업종 중립·금융 판정이 종목명 규칙으로 떨어진다.
- 다시 볼 것: DART 현금흐름표 감가상각 계정 매핑 보강, KRX 종목정보에 FDR 업종 병합(P1), 분기 TTM 오너 어닝,
  금융 자본적정성(BIS·RBC·NCR) 원천, 투자경고·위험 종목(KIND 403).
