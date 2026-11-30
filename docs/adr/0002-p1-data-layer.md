# ADR-0002: P1 데이터 계층 — 원천 구성, 이력 병합, 키 마스킹, 추가 스키마

**Status:** Accepted
**Date:** 2026-11-30
**Deciders:** 프로젝트 소유자

## Context

P0 계약(`DataSource`, `FallbackChain`, §3.3 스키마, `point_in_time`) 위에 실제 원천을 붙인다. 확인된 제약:
KRX Open API 는 업종·투자자별 매매·지수 PER/PBR 을 주지 않고, pykrx 는 2025년 이후 KRX 로그인이 없으면 빈 표를
돌려주며, OpenDART 재무 API 는 조회 시점의 최종 제출본만 돌려준다. 하루 호출 한도(DART 20,000회)도 있다.

## Decision

1. **데이터셋별 체인 + macro 는 지표 그룹별 체인** (`data/registry.py`). macro 는 원천마다 지표가 달라 하나의
   체인으로 묶으면 1순위가 성공하는 순간 나머지 지표가 버려진다.
2. **raw 우선 조회**: 같은 asof 재실행은 `data/raw` 원본을 먼저 읽는다 → 결정성 + 호출 한도 절약.
3. **이력형 데이터셋은 직전 캐시와 병합** (fundamentals·corp_actions·disclosures·macro). fundamentals 기본키에
   `rcept_dt` 가 있으므로 정정 전·후 값이 모두 남는다. 실패 시 직전 캐시를 대체 원천(`cache`)으로 쓴다.
4. **DART 사업보고서는 3년 간격 호출** (당기·전기·전전기를 담으므로). 비교기 값은 그 보고서 접수일로 기록 —
   그 시점에 공개된 재작성 값이라 시점 정합성을 지킨다. 최신 보고서가 비면 한 해 앞 보고서를 추가로 부른다.
5. **키 마스킹은 HTTP 계층 한 곳에서**: `redact()` (알려진 키 값·파라미터 패턴·ECOS 경로), requests 예외는
   원문을 연결하지 않고 예외 종류만, CLI 로그 핸들러에 `RedactingFilter`, raw 파일명은 논리적 이름.
6. **추가 스키마** `listings`(유니버스 제외 필터 입력), `disclosures`(밸류업 등 공시 분류)를 `schemas.SCHEMAS` 에
   덧붙인다. §3.3 다섯 스키마와 `ALLOWED_VALUES` 는 바꾸지 않는다.
7. **설정**: `settings.fetch` (수집 범위·HTTP·원천 우선순위), `paths.manual` 추가 (pydantic 모델 동시 수정).

## Options Considered

| 쟁점 | 채택 | 대안 | 이유 |
|---|---|---|---|
| DART 정정본 보존 | 캐시 병합 | XBRL 원문(`fnlttXbrl.xml`)으로 과거 원본 복원 | XBRL 파싱 비용이 커서 P6(백테스트)로 미룸 |
| KRX 대체 경로 | FDR 일자별 캐시 CSV 직접 조회 | FDR `StockListing('KRX')` | 라이브러리 함수는 "최신일"만 줘 시점 정합성이 깨짐 |
| 거래정지·관리종목 | 소속부·거래량으로 추정 | KIND 스크래핑 | KIND 403 |
| 밸류업 여부 | `disclosures` 별도 데이터셋 | corp_actions.type 에 추가 | P0 허용값 계약을 바꾸지 않기 위해 |

## Consequences

- 쉬워지는 것: 키 없이도 FDR·FRED CSV·수동 CSV 로 부분 실행, 재실행 오프라인 재현, 원천 순서 설정 변경.
- 어려워지는 것: 첫 전체 수집은 DART 호출이 많아(종목당 약 4~6회) 수십 분 걸린다. 업종은 FDR desc 가 없으면 결측.
- 다시 볼 것: KRX 파생상품지수(VKOSPI) 이용신청, 실제 응답으로 KRX 픽스처 교체, pykrx 로그인 정책, DART 일 한도 초과 시 이어받기.
