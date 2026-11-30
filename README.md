# Anvil & Hammer (모루와 망치)

한국 시장 개인투자자를 위한 **"모루 + 망치" 월간 투자 참고 보고서** 파이프라인.

- **모루(Anvil, 수비)** — 버핏식 견고한 개별 종목 발굴 (KOSPI + KOSDAQ 보통주)
- **망치(Hammer, 공격)** — 소로스식 매크로 테마 가설 (유가증권시장 상장 ETF·ETN)
- 산출물: 월간 PDF + 원자료(CSV/Parquet) + 차트

> ⚠️ 자동매매 시스템이 아니며 **투자 권유가 아닙니다.** 데이터 오류가 있을 수 있고, 과거 성과는 미래를 보장하지 않습니다.

## 설치

```bash
pip install -e ".[dev]"
```

PDF 렌더링(`report`)과 키 없는 KRX 대체 원천(`sources`)은 추가 설치:

```bash
pip install -e ".[dev,report,sources]"
```

## 사용

```bash
python -m anvil_hammer run --asof 2026-11-30 --cadence monthly
```

```bash
python -m anvil_hammer run --asof 2026-11-30 --full-rescreen
```

```bash
python -m anvil_hammer fetch --asof 2026-11-30
```

```bash
python -m anvil_hammer render --asof 2026-11-30
```

종료 코드: `0` 완료 · `2` 설정/인자 오류 · `3` 미구현 단계에서 중단 · `4` 데이터/자격 증명 오류.

## API 키

`DART_API_KEY`, `ECOS_API_KEY`, `FRED_API_KEY`, `KRX_API_KEY` — 자세한 내용은 [`docs/data_sources.md`](docs/data_sources.md).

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
- [시스템 설계](docs/architecture.md) · [ADR-0001](docs/adr/0001-p0-foundations.md)

## 개발

```bash
pytest
```

```bash
ruff check . && ruff format --check .
```
