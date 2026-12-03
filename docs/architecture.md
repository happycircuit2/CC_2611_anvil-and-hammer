# 시스템 설계 — Anvil & Hammer

> 기준 사양은 [`spec.md`](spec.md). 이 문서는 구현 관점의 구조와 결정을 요약한다.

## 1. 요구사항

**기능**
- 월 1회(기준일 = 전월 마지막 거래일) 배치로 PDF 보고서와 원자료(CSV/Parquet), 차트(PNG)를 만든다.
- 모루: KOSPI+KOSDAQ 보통주 → 관문(AND) → 점수 → 내재가치 범위 → 상위 20 스코어카드.
- 망치: 매크로 대시보드 → 국면·단계 판정 → YAML 가설 카드 평가 → 사이징 → ETF/ETN 후보.
- 포트폴리오: 현금·망치·모루 배분과 직전 호 대비 변경 표.

**비기능**
| 항목 | 목표 |
|---|---|
| 규모 | 종목 약 2,500개 × 5~10년 재무, 매크로 지표 약 30개. 단일 머신, 메모리 안에서 처리 |
| 실행 시간 | 캐시가 있을 때 수 분 이내. 최초 수집은 API 호출 한도에 좌우 |
| 재현성 | 동일 입력(raw 스냅샷 + 설정) → 동일 출력. 난수·실행 시각을 산출물에 넣지 않음 |
| 견고성 | 원천 하나가 죽어도 대체 경로 또는 "데이터 결측" 표시로 끝까지 진행 |
| 보안 | API 키는 환경변수만, 로그·예외·파일명에 노출 금지 |

**제약**: 단일 사용자, Python 3.11+, 주문 실행·실시간 시세 없음, 투자 권유 아님.

## 2. 상위 구조

```mermaid
flowchart LR
  subgraph Inputs
    CFG[config/*.yaml]
    TH[theses/*.yaml]
    QL[qualitative/*.yaml]
    HD[holdings.csv 선택]
  end
  subgraph Data["Data Layer (P1)"]
    SRC[DataSource 어댑터<br/>KRX·DART·ECOS·FRED·manual] --> FC[FallbackChain]
    FC --> RAW[(data/raw/원본)]
    FC --> CACHE[(data/cache/parquet)]
    FC --> PIT[point_in_time]
  end
  PIT --> AN[Anvil 엔진 P2]
  FC --> HM[Hammer 엔진 P3]
  QL --> AN
  TH --> HM
  AN --> PC[Portfolio Composer P4]
  HM --> PC
  HD --> PC
  PC --> RB[Report Builder P4] --> OUT[(output/YYYY-MM/<br/>report.pdf · tables · charts · snapshot.json)]
  CFG -.-> Data & AN & HM & PC & RB
```

**실행 흐름**: `cli.main` → `config.load_config` → `pipeline.build_context` → `pipeline.run`
(`fetch → anvil → hammer → portfolio → report`). 미구현 단계는 `StageNotImplemented` 로 멈추고 `snapshot.json` 에 `pending_stage` 를 남긴다.

## 3. 핵심 계약

| 모듈 | 계약 |
|---|---|
| `config.py` | 모든 YAML 은 pydantic v2 모델로 검증. 알 수 없는 키 거부. 키 값은 `get_api_key(env)` 로만 |
| `data/base.py` | `DataSource.fetch(asof, **params) -> DataFrame` (공통 스키마로 정규화), `schema_check`. `FallbackChain.fetch` → `FetchResult(source, data, provenance)` |
| `data/schemas.py` | §3.3 다섯 스키마: prices, fundamentals, corp_actions, macro, etp_master. 추가 컬럼 허용 |
| `data/pit.py` | `rcept_dt <= asof` 만, 기간별 최신 정정본 1행 |
| `data/store.py` | `RawStore` 원본 바이트 보존, `ParquetCache` 정규화 결과 (`latest_before` 로 직전 캐시 조회) |
| `data/registry.py`, `data/fetch.py` | 데이터셋별 체인 구성, fetch 단계(이력 병합·요약). 추가 스키마 `listings`·`disclosures` |
| `pipeline.py` | `STAGES` 표의 `_todo` 를 각 단계가 실제 함수로 교체 |

## 4. 오류 처리

| 상황 | 처리 |
|---|---|
| 키 없음 (`MissingCredentialError`) | 체인에서 다음 원천으로. 모두 실패하면 `DataUnavailable` |
| HTTP·형식 오류 (`DataSourceError`) | 어댑터가 감싸서 던짐 → 다음 원천 |
| 스키마 위반 (`SchemaError`) | 다음 원천 (원천 응답 형식 변경 대비) |
| 그 밖의 예외 | 버그로 보고 그대로 전파 (숨기지 않음) |
| `DataUnavailable` | P1~P3 에서 지표 단위로 잡아 "—"(결측)으로 표시. 필수 데이터(가격·재무 전체)면 CLI 종료 코드 4 |

재시도: `data/http.py` 에서 연결 오류·429·5xx 를 지수 백오프(1·2·4초)로 최대 3회 재시도, 원천별 최소 호출 간격. 모든 원천은 같은 asof 의 raw 원본을 먼저 확인한다. 데이터셋 단위 결측은 fetch 단계가 `DataUnavailable` 을 잡아 요약에 기록하고 계속 진행한다 (P1, [ADR-0002](adr/0002-p1-data-layer.md)).

## 5. 저장 배치

```
data/raw/{source}/{YYYYMMDD}/...   원천 응답 원본 (재현성, git 제외)
data/cache/{dataset}/{YYYYMMDD}.parquet
output/{YYYY-MM}/report.pdf, tables/*.csv, charts/*.png, snapshot.json
```

## 6. 트레이드오프

- **배치·파일 기반 vs DB**: 월 1회·단일 사용자라 parquet 파일이면 충분하다. 백테스트(P6)에서 다기간 질의가 무거워지면 DuckDB 를 검토한다.
- **pydantic 엄격 검증**: 설정 오타를 즉시 잡는 대신 YAML 에 새 키를 넣을 때 모델도 같이 고쳐야 한다.
- **키를 URL 에 싣는 API**(DART·ECOS·FRED): 프록시 헤더 주입을 쓸 수 없어 환경변수로 받는다. 로그에 URL 을 남길 때 키를 가린다(P1).
- **WeasyPrint**: HTML/CSS 로 한글 레이아웃이 쉽지만 시스템 라이브러리(Pango)가 필요하다. 설치가 막히면 matplotlib PDF 백엔드로 대체하는 경로를 P4 에서 둔다.

## 7. 커지면 다시 볼 것

- KRX 접근 정책 변화 → 원천 우선순위 조정 (`FallbackChain` 순서만 바꾸면 됨)
- LLM 정성 판정(§4.6, [ADR-0009](adr/0009-llm-qualitative-judge.md)) — 호출 상한(`max_companies`)·비용 추적은 있고 월 예산 한도는 없음. 비용이 커지면 예산 상한 추가
- 망치 LLM 가설(§5.5, [ADR-0010](adr/0010-llm-hammer-theses.md)) — 웹 검색 결과는 재현 불가라 응답 캐시가 기준. 장부(`data/cache/hammer_llm/ledger/`)가 호 사이 상태이므로 보관 저장소 동기화가 빠지면 가설이 끊김
- 보고서 수가 쌓이면 가설 성적표용 별도 저장(현재는 `snapshot.json` 누적)
