# Anvil & Hammer (모루와 망치)

한국 시장 개인투자자를 위한 **"모루 + 망치" 월간 투자 참고 보고서** 파이프라인.

- **모루(Anvil, 수비)** — 버핏식 견고한 개별 종목 발굴 (KOSPI + KOSDAQ 보통주)
- **망치(Hammer, 공격)** — 소로스식 매크로 테마 가설 (유가증권시장 상장 ETF·ETN)
- 산출물: 월간 PDF + 원자료(CSV/Parquet) + 차트

> ⚠️ 자동매매 시스템이 아니며 **투자 권유가 아닙니다.** 데이터 오류가 있을 수 있고, 과거 성과는 미래를 보장하지 않습니다.

## 설치

파이썬 3.11+.

```bash
pip install -e ".[dev,report]"
```

| 엑스트라 | 내용 |
|---|---|
| `report` | WeasyPrint — PDF 렌더링 (필수: 보고서 단계) |
| `sources` | pykrx·FinanceDataReader — KRX 대체 원천, 투자자별 수급 (선택) |
| `dev` | pytest·ruff |
| `llm` | anthropic SDK — 모루 LLM 정성 판정·망치 LLM 가설 (선택, `ANTHROPIC_API_KEY` 또는 `CLAUDE_API_KEY`) |

**시스템 패키지 (PDF)** — Pango·HarfBuzz 와 한글 폰트가 필요하다. 한글 글리프가 없으면 두부 문자 PDF 를 만드는 대신 **실패**한다.

```bash
apt-get install -y libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-noto-cjk fontconfig
```

폰트를 직접 두려면 Noto Sans KR 을 `templates/fonts/` 에 넣는다. Debian 계열 새 환경에서는 한 번에:

```bash
bash scripts/cloud_setup.sh     # 저장소 상위 폴더에서 실행 — 멱등, 저장소가 없으면 건너뜀
```

## 환경변수 (API 키)

키는 환경변수로만 읽는다. **값을 출력·로그·커밋하지 않는다** (존재 여부만 확인).

| 변수 | 용도 |
|---|---|
| `DART_API_KEY` | OpenDART 재무·공시 (일 한도 20,000회) |
| `ECOS_API_KEY` | 한국은행 ECOS 매크로 |
| `FRED_API_KEY` | 미국 매크로 (없으면 공개 CSV 로 대체) |
| `KRX_API_KEY` | KRX Open API (서비스별 이용신청 필요) |
| `KRX_ID`, `KRX_PW` | pykrx 로그인 — 투자자별 수급·KOSPI PER/PBR (없으면 해당 지표 결측) |
| `ANTHROPIC_API_KEY` (또는 `CLAUDE_API_KEY`) | (선택) 모루 정성 판정·망치 가설 카드를 Claude API 로 — `.[llm]` 필요. 없으면 사용자 판정·카드만 ([ADR-0009](docs/adr/0009-llm-qualitative-judge.md), [ADR-0010](docs/adr/0010-llm-hammer-theses.md)) |

원천별 상세·대체 경로: [`docs/data_sources.md`](docs/data_sources.md).

## 사용

`asof` 는 **전월 마지막 거래일**, 호 월은 asof+1개월. 4·6·9·12월호는 모루를 전면 재심사한다.

| 명령 | 하는 일 |
|---|---|
| `python -m anvil_hammer fetch --asof 2026-11-30` | 데이터 수집만 (raw·캐시 저장) |
| `python -m anvil_hammer run --asof 2026-11-30` | fetch → anvil → hammer → portfolio → report 전체 (`--full-rescreen` 으로 전면 재심사 강제) |
| `python -m anvil_hammer render --asof 2026-11-30` | 저장된 산출물로 PDF 만 다시 렌더 |
| `python -m anvil_hammer run --asof 2026-11-30 --flash` | 가설 점검 플래시 1쪽 (`flash_YYYYMMDD.pdf`) |
| `python -m anvil_hammer backtest [--start …] [--end …] [--only anvil\|regime] [--prepare]` | 참고용 검증 ([`docs/backtest.md`](docs/backtest.md)) |

`PYTHONPATH=src python -m anvil_hammer …` 로 설치 없이도 실행된다.

### 종료 코드

| 코드 | 뜻 |
|---|---|
| `0` | 완료 |
| `2` | 설정·인자 오류 |
| `3` | 미구현 단계에서 중단 |
| `4` | 데이터·자격 증명 오류 |

### 산출물 위치

| 경로 | 내용 |
|---|---|
| `output/YYYY-MM/report.pdf` | 월간 PDF (같은 입력이면 같은 바이트) |
| `output/YYYY-MM/report.html`, `charts/` | HTML 원본과 차트 PNG |
| `output/YYYY-MM/tables/*.csv` | 모루 후보·망치·포트폴리오·변경 내역 표 |
| `output/YYYY-MM/snapshot.json` | 단계별 산출물 요약 (다음 호 diff 의 입력 — **보관**) |
| `output/YYYY-MM/hammer/drafts/` | 가설 카드 자동 초안 |
| `output/validation/` | 백테스트 결과 |
| `data/raw/`, `data/cache/` | 원본 응답과 데이터셋 캐시 (재현성) |

## 운영

- 월간 발간 절차·장애 대응·연간 점검: [`docs/runbook.md`](docs/runbook.md)
- 실데이터 첫 실행 체크리스트: [`docs/first_live_run.md`](docs/first_live_run.md)

## 구조

```
config/        설정 (settings, anvil_rules, hammer_rules, instruments, tax)
theses/        망치 가설 카드 (사용자 작성 YAML)
qualitative/   모루 정성 체크리스트 (사용자 작성 YAML, _template.yaml 참고)
src/anvil_hammer/
  data/        DataSource·FallbackChain·공통 스키마·시점 정합성·저장소
  anvil/ hammer/ portfolio/ report/   엔진 (단계별 구현)
  config.py pipeline.py cli.py
docs/          사양서, 설계, ADR, 구현 계획, 데이터 원천
```

## 문서

- [사양서](docs/spec.md) — 단일 기준 사양
- [구현 계획](docs/implementation_plan.md) — P0~P7, 단계별 모델·스킬·커맨드
- [시스템 설계](docs/architecture.md) · [ADR](docs/adr/) (0001~0008) · [운영 런북](docs/runbook.md) · [첫 실행](docs/first_live_run.md)

## 개발

```bash
pytest
```

```bash
ruff check . && ruff format --check .
```
