# ADR-0001: P0 기반 결정 — 데이터 원천 추상화, 설정 검증, 시점 정합성, 렌더링

**Status:** Accepted
**Date:** 2026-11-30
**Deciders:** 프로젝트 소유자

## Context

사양서(`docs/spec.md`)는 여러 공공·민간 원천(KRX, OpenDART, ECOS, FRED)에서 데이터를 받아 월간 PDF 를 만든다. 원천은 접근 정책이 자주 바뀌고(특히 KRX), 키가 없거나 응답 형식이 바뀌는 일이 생긴다. 보고서는 동일 입력이면 동일 출력이어야 하고(§7), 재무는 공시 접수일 기준이어야 한다(§3.2). 이후 단계(P1~P7)는 하위 세션이 나눠 구현하므로 P0 에서 계약을 고정해야 한다.

## Decision

1. **DataSource + FallbackChain**: 원천마다 `DataSource` 하위 클래스를 두고, 같은 데이터셋을 제공하는 원천을 우선순위대로 `FallbackChain` 에 묶는다. 예상된 실패(`MissingCredentialError`, `DataSourceError`, `SchemaError`)만 다음 원천으로 넘기고, 나머지 예외는 버그로 전파한다. 결과에는 원천과 시도 내역(provenance)을 남긴다.
2. **설정 검증은 pydantic v2 (`extra="forbid"`, `frozen=True`)**.
3. **시점 정합성**: fundamentals 기본키에 `rcept_dt` 를 포함해 정정본을 모두 저장하고, 사용 시점에 `point_in_time(df, asof)` 로 거른다.
4. **렌더링은 Jinja2 → WeasyPrint**, 산출물은 결정적으로(난수·실행 시각 없음, 정렬 고정).

## Options Considered

### (1) 원천 추상화

| 옵션 | 복잡도 | 견고성 | 비고 |
|---|---|---|---|
| A. 원천별 함수 직접 호출 | 낮음 | 낮음 | 대체 경로를 호출부마다 중복 구현 |
| **B. DataSource + FallbackChain** | 중간 | 높음 | 우선순위 변경이 설정 수준 작업 |
| C. 플러그인 레지스트리(entry points) | 높음 | 높음 | 단일 사용자 규모에 과함 |

### (2) 설정 검증

| 옵션 | 장점 | 단점 |
|---|---|---|
| **A. pydantic v2** | 타입·범위·교차 검증, 친절한 오류 | 의존성 1개 |
| B. dataclass + 수동 검증 | 의존성 없음 | 검증 코드가 늘고 빠뜨리기 쉬움 |
| C. JSON Schema | 언어 중립 | 교차 검증(가중치 합, 가격 순서) 표현이 번거로움 |

### (3) 시점 정합성 저장

| 옵션 | 장점 | 단점 |
|---|---|---|
| **A. 정정본 전부 저장 + 조회 시 필터** | 어떤 asof 로도 재구성 가능 (백테스트 필수 조건) | 저장량 약간 증가 |
| B. 최신본만 저장 | 단순 | 과거 asof 재현 불가 → 미래 정보 누출 |

### (4) PDF

| 옵션 | 장점 | 단점 |
|---|---|---|
| **A. Jinja2 + WeasyPrint** | HTML/CSS 레이아웃, 한글 폰트 임베드 쉬움 | Pango 시스템 라이브러리 필요 |
| B. ReportLab | 순수 파이썬 | 레이아웃 코드가 장황 |
| C. matplotlib PdfPages | 의존성 최소 | 표·문단 조판이 약함 (대체 경로로만 유지) |

## Trade-off Analysis

견고성과 재현성이 이 프로젝트의 핵심 위험이라 B·A·A·A 를 골랐다. 추가 복잡도는 작은 기반 모듈 몇 개에 국한되고, 하위 세션이 같은 계약 위에서 병렬로 작업할 수 있게 해 준다.

## Consequences

- 쉬워지는 것: 원천 교체·우선순위 변경, 키 없이도 부분 실행, 과거 asof 재현(백테스트).
- 어려워지는 것: 새 설정 키를 넣을 때 모델도 수정해야 함. 어댑터는 반드시 공통 스키마로 정규화해야 함.
- 다시 볼 것: WeasyPrint 설치가 막히는 환경(P4), 다기간 질의가 무거워질 때 DuckDB 도입(P6).

## Action Items

1. [x] `data/base.py`, `data/schemas.py`, `data/pit.py`, `data/store.py`, `config.py` 구현과 테스트 (P0)
2. [x] 원천 어댑터와 체인 구성 (P1, [ADR-0002](0002-p1-data-layer.md))
3. [ ] WeasyPrint 설치 확인과 대체 렌더 경로 (P4)
