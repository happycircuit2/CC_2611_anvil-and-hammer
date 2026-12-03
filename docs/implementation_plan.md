# 구현 계획 (P0 ~ P9)

기준 사양: [`docs/spec.md`](spec.md). 설계 요약: [`docs/architecture.md`](architecture.md). 결정 기록: [`docs/adr/`](adr/).

```mermaid
flowchart LR
  P0[P0 골격·설계] --> P1[P1 데이터 계층]
  P1 --> P2[P2 모루 MVP]
  P1 --> P3[P3 망치 MVP]
  P2 --> P4[P4 포트폴리오·PDF]
  P3 --> P4
  P4 --> P5[P5 보강]
  P4 --> P6[P6 검증·백테스트]
  P5 --> P7[P7 운영·문서]
  P6 --> P7
  P7 --> P8[P8 LLM 정성 판정]
  P8 --> P9[P9 망치 LLM 가설]
```

## 단계별 모델 · 추론 수준 · 스킬 · 슬래시 커맨드

| 단계 | 범위 (사양서 §) | 모델 / 추론 | 스킬 | 슬래시 커맨드 | 상태 |
|---|---|---|---|---|---|
| **P0 골격·설계** | 디렉터리, config 스키마, `DataSource`·`FallbackChain`, 공통 스키마, PIT, CLI 뼈대 | Opus / high | `engineering:system-design`, `engineering:architecture` | Plan 모드, `/init` | ✅ 완료 |
| **P1 데이터 계층** | KRX·DART·ECOS·FRED·수동 CSV 어댑터, raw 저장, 캐시, PIT (§3) | Opus / high | `data:validate-data`, `engineering:testing-strategy` | `/security-review`, `/code-review high` | ✅ 완료 |
| **P2 모루 MVP** | 유니버스, Q·C·F·M·V 지표, 관문, 백분위 점수, 오너 어닝 DCF (§4) | Opus / high | `engineering:testing-strategy`, `data:statistical-analysis` | `/code-review high` | ✅ 완료 ([ADR-0003](adr/0003-p2-anvil-engine.md)) |
| **P3 망치 MVP** | 매크로 Z, 국면, 붐-버스트 단계, 가설 카드·반증 규칙 파서, 사이징, 수단 선별 (§5) | Opus / xhigh | `data:statistical-analysis`, `engineering:testing-strategy` | `/code-review xhigh` | ✅ 완료 (KRX ETP 실데이터 검증, pykrx 수급·PER/PBR 결측) |
| **P4 포트폴리오·보고서** | 배분·제약·diff (§6), Jinja2→WeasyPrint, 차트, 한글 폰트 (§7) | Sonnet / medium | `dataviz`, `anthropic-skills:pdf`, `pdf-viewer:view-pdf` | `/run`, `/simplify` | ✅ 완료 ([ADR-0005](adr/0005-p4-portfolio-report.md)) |
| **P5 보강** | 정성 근거 자동 수집, 보유 점검, 플래시 리포트 (§4.6, §8.3) | Sonnet / medium | `engineering:code-review` | `/simplify`, `/code-review medium` | ✅ 완료 ([ADR-0006](adr/0006-p5-enhancements.md)) |
| **P6 검증** | 테스트 보강, 모루 분위 백테스트, 국면 판정 사후 검증 (§10) | Opus / high | `data:statistical-analysis`, `engineering:testing-strategy` | `/code-review high` | ✅ 완료 ([ADR-0007](adr/0007-p6-validation.md), [`backtest.md`](backtest.md), [`validation_matrix.md`](validation_matrix.md); 실데이터 실행은 프로젝트 종료 후) |
| **P7 운영·문서** | README·런북, 환경 setup script, 월간 정기 실행 | Haiku / low | `engineering:documentation`, `engineering:deploy-checklist` | `/loop` 또는 예약 작업, `/compact` | ✅ 완료 ([ADR-0008](adr/0008-p7-operations.md), [`runbook.md`](runbook.md), [`first_live_run.md`](first_live_run.md), `scripts/cloud_setup.sh`; 정기 실행은 제안만 — 첫 실데이터 실행 확인 후 사용자 결정) |
| **P8 LLM 정성 판정** | 모루 정성 판정을 Claude API 로 (사용자 판정 우선, LLM 판정 25% 감액, 부정 판정은 경고만) — §4.6 개정 | Opus / high | `claude-api`, `engineering:architecture`, `engineering:testing-strategy` | `/code-review high` | ✅ 완료 ([ADR-0009](adr/0009-llm-qualitative-judge.md); 실제 호출은 키가 있는 세션의 첫 실행에서 확인) |
| **P9 망치 LLM 가설** | 망치 가설 카드 작성·유지·종료와 정책-여건 질문을 Claude API 로 (웹 검색 조사 → 구조화 판정 → 코드 검증 → 장부; 사용자 카드 우선, 같은 사이징 규칙) — §5.4·§5.5 개정 | Opus / high | `claude-api`, `engineering:architecture`, `engineering:testing-strategy` | `/code-review high` | 🔶 PR 검토 중 ([ADR-0010](adr/0010-llm-hammer-theses.md); 실제 호출은 키가 있는 세션의 첫 실행에서 확인) |

## 위임 규칙 (하위 세션 공통)

1. **기준 브랜치는 `main`.** 하위 세션은 `claude/p<N>-<slug>` 브랜치에서 작업하고 `main` 대상 draft PR 을 연다.
2. **계약을 깨지 않는다.** `src/anvil_hammer/data/base.py`·`schemas.py`·`config.py`·`pipeline.py` 의 공개 인터페이스를 바꿔야 하면 PR 본문에 이유를 적는다.
3. **단계 연결.** 구현이 끝난 단계는 `pipeline.STAGES` 의 `_todo(...)` 항목을 실제 함수로 바꾼다.
4. **네트워크 없는 테스트.** 기본 `pytest` 는 외부 API 없이 통과해야 한다. 녹화한 응답은 `tests/fixtures/` 에 두고, 실제 호출 테스트는 `@pytest.mark.network` 로 분리한다.
5. **비밀 값 금지.** API 키는 환경변수(`DART_API_KEY`, `ECOS_API_KEY`, `FRED_API_KEY`, `KRX_API_KEY`, `ANTHROPIC_API_KEY`/`CLAUDE_API_KEY`)로만 읽고, 로그·예외·raw 저장 파일 이름에 키가 섞이지 않게 한다.
6. **재현성.** 난수 금지, 정렬은 `kind="mergesort"`, 산출물은 키 정렬.
7. **마무리.** 지정 스킬을 쓰고 지정 슬래시 커맨드(리뷰)를 실행한 뒤, 이 표의 상태를 갱신한다.

## 단계별 완료 조건

- **P1** `python -m anvil_hammer fetch --asof 2026-11-30` 이 키가 있으면 5개 데이터셋을 저장하고, 키가 없으면 대체 원천 또는 "데이터 결측"으로 우아하게 끝난다. 각 어댑터의 녹화 응답 기반 테스트가 있다.
  - 결과: [ADR-0002](adr/0002-p1-data-layer.md), [`data_sources.md`](data_sources.md). DART·ECOS·FRED·KRX Open API 모두 실제 키로 확인(`pytest -m network` 7 passed). KRX 파생상품지수(VKOSPI) 이용신청 승인됨(2026-11-30 실호출 확인). 추가 데이터셋 `listings`·`disclosures`.
- **P2** 고정 스냅샷으로 `anvil_candidates.csv` 생성, 지표 수기 계산값과 일치, 관문 경계값 테스트.
- **P3** 고정 스냅샷으로 `hammer_status.csv` 생성, 사이징 한도·R<1·단계 2 규칙 테스트, 반증 규칙 파서 테스트.
- **P4** `run --asof` 한 번으로 PDF 생성, 필수 섹션·고지문·기준일/출처 표기, 동일 입력 → 동일 PDF(바이트 또는 텍스트 비교).
- **P5~P7** 사양서 §10.4 수용 기준 전체 충족, 운영 문서.
- **P8** 키 없이 기본 테스트 통과(가짜 응답), 키가 없으면 사용자 판정만으로 이전과 같은 보고서, 같은 캐시 → 같은 산출물, 사용자 판정이 항상 우선.
- **P9** 키 없이 기본 테스트 통과(가짜 응답), 키가 없으면 직전 장부의 LLM 가설만 이어 쓰고 기계적 종료 규칙 적용, 같은 캐시 → 같은 산출물, 사용자 카드가 있는 테마에는 LLM 가설을 열지 않음, 열린 가설의 목표·손절·반증 조건 불변.
