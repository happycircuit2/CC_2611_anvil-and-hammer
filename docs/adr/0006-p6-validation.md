# ADR-0006: P6 검증 — 테스트 보강, 모루 분위 백테스트, 국면 판정 사후 검증

**Status:** Accepted
**Date:** 2026-11-30
**Deciders:** 프로젝트 소유자

## Context

사양서 §10 은 단위·통합 테스트, 선택 모듈인 백테스트(모루 분위 수익률, 국면 판정 사후 유효성), 수용 기준을 정한다. P0~P4 가
`main` 에 있고 P5(보강)가 동시에 진행 중이라 `pipeline.STAGES`·보고서 템플릿과 충돌하면 안 된다. 사용자는 **실제 데이터로
백테스트를 돌리는 일은 프로젝트가 끝난 뒤** 하기로 했다 — 이번 단계는 정확성을 합성 데이터로 증명하고 실행 방법만 남긴다.
요청된 스킬 `data:statistical-analysis`, `engineering:testing-strategy` 는 이 세션에 없어 원칙(알려진 정답 픽스처, 돌연변이 검사,
결정적 통계)을 직접 적용했다.

## Decision

1. **백테스트는 별도 패키지·CLI 하위 명령** (`anvil_hammer/backtest/`, `python -m anvil_hammer backtest`). 파이프라인 단계가 아니다.
   설정은 별도 파일 `config/backtest.yaml` + 별도 pydantic 모델(`backtest/config.py`, `extra="forbid"`, `frozen=True`, 파일 없으면 기본값) —
   `config.py`/`AppConfig` 는 바꾸지 않는다(P5 충돌 방지).
2. **기존 순수 함수를 그대로 쓴다.** 모루는 P2 `anvil.stage.screen()`, 국면은 P3 `MacroPanel` + `regime.assess()`. 백테스트용으로 다시 구현한
   점수·국면 계산이 없으므로 "백테스트한 규칙 = 보고서 규칙" 이 보장된다.
3. **미래 정보 누출은 구조로 막는다**: 기준일 t 의 계산에는 `history.slice_asof(bundle, t)` 결과만 넘긴다(모든 데이터셋 ≤ t, 상장 목록은
   t 이하 최신 스냅샷, 시세 창·기준점은 P1 캐시 모양으로 재구성). t 이후 시세를 읽는 곳은 결과 변수 함수(`forward_returns`) 하나다.
   테스트는 t 이후 정보를 독살해도 결과가 같음을 보이고, 절단을 지우면 테스트가 실패함을 돌연변이 검사로 확인했다.
4. **점수 기준**: 기본은 유니버스 전체의 **비관문 AnvilScore**(그룹 점수 가중 평균 — 관문 통과 종목에서 `anvil_score` 와 같음)로 분위를 나눈다.
   관문 통과 종목만으로는 실데이터 표본(P4 에서 40종목 중 1개 통과)이 분위를 만들기 어렵다. 관문의 효과는 통과/탈락/판정 불가 버킷 표로 따로
   본다. `score_basis: gate_pass` 로 바꿀 수 있다.
5. **분위·통계는 결정적**: 1분위 = 상위, `⌊i·Q/n⌋+1`, 동점 ticker 순. 겹치는 12개월 창 때문에 스프레드 t 는 Newey-West(Bartlett, 지연
   horizon/간격 − 1). 부트스트랩·난수 없음.
6. **생존 편향**: t 창에 시세가 있던 종목은 모두 표본(폐지 예정 포함). 청산일 단면에 없고 뒤에도 없으면 폐지 → 마지막 종가 × (1 + 사유별 수익률,
   기본 −30%). 사유는 선택 입력 `data/manual/delistings.csv`. 폐지 회사 재무가 빠졌는지(`n_delisted_priced` 대비 `n_delisted_universe`)를
   기준일마다 기록하고 0 이면 경고.
7. **과최적화 방지**: 보고서에는 기본값 결과만. 미리 정한 변형 4개(가중치 3·업종 중립 끔)는 점수 집계만 바꿔 `anvil_param_sweep.csv` 에 둔다.
   관문 기준·n_years·내재가치 가정·RiskScore 는 탐색하지 않는다 (docs/backtest.md §3).
8. **실제 수집(`--prepare`)**: 기준일마다 시세·상장 목록, **해마다 5월 말에 그해 사업보고서 1건**(`fundamentals_years=1`, 분기 제외) —
   P1 의 3년 간격 호출은 비교기 값을 *나중 보고서의 접수일*로 기록하므로 과거 시점에서는 연도가 비어 보이기 때문이다(현재 호에는 문제없음).
   매크로는 같은 연 1회 기준일마다 600거래일(P1 상한)씩 받아 이력 병합. 설정 상한(`FetchConfig`)은 검증을 유지한 채 쓰고, 공시 스캔 기간은
   어댑터의 `months` 인자로 넘긴다. 재무 대상은 시세에 한 번이라도 나온 모든 보통주(폐지 포함).
9. **보고서 연결은 부록 B 하나**: `report/validation.py` + `builder.build_context` 한 줄 + 템플릿 `{% if validation %}` 섹션. 산출물이 없거나
   검증 데이터 마지막 날짜가 기준일보다 늦으면 생략(지난 호 재렌더에 미래 결과가 섞이지 않게). `SECTIONS` 목록은 바꾸지 않았다.
10. **§10 빈틈 보강**: 파이프라인 전 구간 PIT(모든 캐시 독살 → 표·요약·PDF 바이트 동일), 금융 트랙 관문 경계, 원천 하나 강제 실패로 PDF 까지,
    §10.4 대조표(`docs/validation_matrix.md`)와 그 참조가 실제 테스트인지 확인하는 테스트.

## Options Considered

| 쟁점 | 채택 | 대안 | 이유 |
|---|---|---|---|
| 백테스트 위치 | 별도 CLI 하위 명령 | `pipeline.STAGES` 에 단계 추가 | 월간 실행과 주기가 다르고 P5 와 충돌 |
| 설정 | 별도 `backtest.yaml`·모델 | `settings.yaml` 키 추가 | `config.py` 계약·P5 충돌 회피, 선택 모듈 |
| 분위 모집단 | 유니버스 비관문 점수(기본) | 관문 통과 종목만 | 통과 종목이 적어 분위가 안 만들어짐; 관문은 버킷 표로 따로 검증 |
| 유의성 | Newey-West t | 부트스트랩 | 난수 없음·결정성, 겹침 보정 |
| 폐지 수익률 | 사유별 표 + 기본 −30% | 0%(마지막 종가) | 0% 는 실적 악화 폐지를 과소평가 — 보수적 가정 |
| 과거 재무 수집 | 해마다 1건 | P1 3년 간격 | 비교기 값의 접수일 때문에 과거 시점 창이 비어 보임 |
| 매크로 장기 이력 | 연 1회 600거래일씩 이어 받기 | `krx_index_lookback_days` 상한 해제 | P1 설정 계약(상한 검증) 유지 |

## Consequences

- 쉬워지는 것: 실제 데이터가 준비되면 명령 두 개로 검증 산출물과 부록 B 가 생긴다. 점수·국면 규칙을 바꾸면 같은 코드로 바로 재검증된다.
- 어려워지는 것: 실제 수집은 DART 일 한도 때문에 이틀 이상 걸린다(docs/backtest.md §6 추정). 표본(2018~2025, 분기 31개)이 작아 결론은 약하다.
- 확인된 기존 동작: PDF 바이트 동일성은 같은 폴더 기준 — 폴더가 다르면 WeasyPrint 이미지 XObject 이름(절대 경로 기반) 때문에 바이트가
  달라진다(텍스트·HTML·차트는 동일). P6 는 보고서 계층을 고치지 않았다.
- 계약 변경(모두 추가형): 새 패키지 `backtest/`, 새 설정 파일 `config/backtest.yaml`, CLI 하위 명령 `backtest`, 새 모듈 `report/validation.py`,
  `builder.build_context` 의 `validation` 키, 템플릿 부록 B 선택 섹션, 선택 입력 `data/manual/delistings.csv`. 기존 공개 인터페이스 변경 없음.
- 다시 볼 것: OpenDART 응답의 정정본 `rcept_no`, `corpCode.xml` 의 폐지 회사 종목코드 유지 여부, KRX 종목기본정보의 과거 `basDd` 지원,
  수정주가 원천, 이미지 data URI 로 PDF 경로 의존 제거(P7).
