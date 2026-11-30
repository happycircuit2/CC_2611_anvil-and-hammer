# ADR-0006: P5 보강 — 정성 근거 자동 수집, 보유·체크리스트 섹션, 가설 점검 플래시, 레이아웃 정리

**Status:** Accepted
**Date:** 2026-11-30
**Deciders:** 프로젝트 소유자

## Context

사양서 §4.6(정성 근거), §4.7·§7(섹션 8·9), §8.3(플래시)을 P4 보고서 위에 더한다. 부모 세션의 테스트 PDF 확인에서 5쪽
'정책-여건 점검' 표가 같은 질문을 행마다 반복하고, 6쪽 가설 성적표의 마지막 행 하나가 7쪽으로 넘어가 한 쪽이 거의 비는 문제가 나왔다.
P6(검증·백테스트)가 동시에 진행되므로 `pipeline.STAGES`·`implementation_plan.md`(P5 행 외)는 건드리지 않는다.

## Decision

1. **근거는 코드가, 판정은 사람이.** `anvil/evidence.py` 가 종목별 근거 표 `tables/anvil_evidence.csv` 를 만든다: 사업보고서 DART 링크
   (fundamentals 의 최신 사업보고서 `rcept_no` — 새 호출 없음), 최대주주 지분율 추이, 자사주 취득(건수·금액·최근일)·소각, 밸류업 공시,
   유상증자, 회사분할 결정, 분할·무상증자. 대상은 상위 `top_n` 후보 ∪ 보유 종목. 미완료 종목의 초안은
   `output/YYYY-MM/qualitative_drafts/{ticker}.yaml` — 근거는 **주석**, 판정 필드는 전부 null(`QualitativeReview` 로 그대로 읽힘).
   `value_up_disclosure` 도 null 로 둔다(근거 줄에 사실만 적고 기입은 사용자). 사용자의 `qualitative/` 는 읽기만 한다.
2. **새 엔드포인트는 기존 어댑터 패턴으로.** `data/dart_evidence.py` 의 `DartHolders`(`hyslrSttus.json`, 사업보고서 기준 최근 `fetch.holders_years` 개 연도)는
   `DartApi.json` 을 거쳐 키 마스킹·raw 저장(`hyslr_{corp}_{year}.json`)·같은 asof raw 재사용을 따르고, `CachedHolders` 와
   `FallbackChain` 으로 묶는다. 후보 종목에만 조회하므로(수십 건) fetch 단계(전 종목)가 아니라 anvil 단계 끝에서 실행하며, 모두 실패하면
   근거가 "—" 로 남고 단계는 계속된다(키 없는 환경·오프라인 테스트 안전). `SCHEMAS`(§3.3 공통 스키마) 레지스트리에는 넣지 않았다 — 넣으면
   fetch 가 매 호 받아야 하는 데이터셋이 되기 때문. 응답 항목 이름은 개발가이드 기준이며 실호출 확인은 `network` 테스트로 한다.
3. **공시 분류 추가(additive).** `CATEGORY_RULES` 에 `spin_off`(`회사분할결정`)를 더했다. `ACTION_TYPE`·`corp_actions` 는 그대로다.
   제목만으로 물적/인적 분할을 가를 수 없어 보고서는 "회사분할 결정 N건 (물적·인적 구분은 원문 확인)"으로 적는다.
   공시 근거 기간은 이미 수집된 공시 범위(`corp_actions_lookback_months`)까지이며 표에 `evidence_from` 으로 밝힌다.
4. **특수관계자 거래 비중은 값을 만들지 않는다.** DART 에 정형 API 가 없고 연결재무제표 주석 서술이라 추정하면 오해를 낳는다.
   "정형 API 없음 — 사업보고서 주석 확인" 과 사업보고서 링크만 제공한다(사양서의 "가능 범위").
5. **섹션 8·9 는 순수 함수**(`report/review.py`)로 만들어 단위 테스트한다. 반증·손절 상태는 가설 카드의 `falsified`·`stop_hit` 에 더해
   **손절 근접**(진입 기준→손절 거리 중 남은 비율 ≤ `report.stop_proximity`, 기본 0.3)을 계산한다. 보유 CSV 의 선택 열 `thesis_id`
   (형식: `docs/holdings.md`)로 ETF/ETN 보유를 가설 경고와 연결한다 — 연결된 보유는 "상장 정보 없음" 경고를 내지 않는다.
   매도 조건 발동 여부·반증의 의미는 코드가 판정하지 않고 "점검 대상"으로 표시한다.
6. **플래시(§8.3).** `run --flash` 는 CLI 에서 분기해 `report/flash.py` 를 호출한다(STAGES·COMMAND_STAGES 불변). macro 만 새로 받고
   `flash_YYYYMMDD/` 작업 폴더에서 망치 단계를 돌려 활성 가설의 반증 규칙·기준 지표 대비 손절 상태를 1쪽 PDF
   `output/YYYY-MM/flash_YYYYMMDD.pdf` 로 만든다. 정규 호의 snapshot.json·tables·report.pdf 는 쓰지 않는다.
   기준일이 정규 호 asof 와 같으면 macro 캐시(같은 날짜 parquet)는 새 값으로 갱신될 수 있다.
7. **레이아웃.** 정책-여건 표는 질문별 그룹 헤더 행 + 보조 지표 행으로 묶는다(`tr.group` 은 `break-after: avoid`). 4번 성적표는
   `section.keep`(`break-inside: avoid`)으로 한 덩어리로 다루고 5번 스크리닝 요약은 쪽을 새로 시작하지 않고 이어 붙인다 — 성적표가
   다음 쪽으로 넘어가도 한 행만 남지 않고, 그 쪽을 5번이 채운다. `h2`·`h3` 은 `break-after: avoid`.
   표지의 `@page :first` 규칙은 `report.css` 에서 `report.html.j2` 로 옮겼다(플래시가 같은 CSS 를 쓰되 첫 쪽에 여백·바닥글을 갖도록).

## Consequences

- 계약 변경은 모두 additive: 설정 키 `fetch.holders_years`·`report.stop_proximity`, 산출물 `tables/anvil_evidence.csv`·`qualitative_drafts/`·
  `artifacts.anvil.evidence`, 공시 분류 `spin_off`, 모듈 `holdings.py`(`anvil.stage.read_holdings` 는 이를 위임 호출). 기존 열·키는 그대로.
- anvil 단계가 DART 키가 있으면 후보 종목 수 × `holders_years` 번 추가 호출한다(오프라인·키 없음은 영향 없음).
- 보유 CSV 의 수량·평단가는 읽지 않는다 — 비중·손익 계산은 범위 밖.
- 플래시는 결측 데이터에서도 1쪽 PDF 를 만든다(손절선까지 "—", 반증 "판정 불가").
