# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Anvil & Hammer (모루와 망치): a monthly batch pipeline that produces a PDF investment *reference* report for Korean retail investors. **Anvil** = Buffett-style stock screening over KOSPI+KOSDAQ common stocks; **Hammer** = Soros-style macro theses expressed only through KRX-listed ETFs/ETNs. Not an auto-trader and not investment advice — report wording must stay "후보 / 검토 대상 / 조건 충족 여부", never buy/sell instructions.

`docs/spec.md` is the single source of truth (section numbers like §4.3 in code/comments refer to it). Phase plan and per-phase model/skill/slash-command assignments: `docs/implementation_plan.md`. Design and ADRs: `docs/architecture.md`, `docs/adr/`. Docs and user-facing strings are in Korean.

## Commands

```bash
pip install -e ".[dev]"            # extras: report (weasyprint), sources (pykrx, finance-datareader)
pytest                             # pythonpath=src is set in pyproject; no install needed to test
pytest tests/test_pit.py::test_uses_latest_amendment_known_at_asof
pytest -m network                  # real-API tests (@pytest.mark.network); excluded by default via addopts
ruff check . && ruff format --check .
python -m anvil_hammer run --asof 2026-11-30 [--full-rescreen] [--flash]   # or PYTHONPATH=src without install
python -m anvil_hammer fetch --asof 2026-11-30
python -m anvil_hammer render --asof 2026-11-30
python -m anvil_hammer backtest [--start …] [--end …] [--only anvil|regime] [--prepare]   # P6 참고용 검증, docs/backtest.md
bash scripts/cloud_setup.sh        # 새 클라우드 세션: apt(Pango·Noto CJK) + pip install -e ".[dev,report]" (멱등)
```

CLI exit codes: 0 done, 2 config/arg error, 3 stopped at an unimplemented stage, 4 data/credential error.

## Architecture

Flow: `cli.main` → `config.load_config(root, **overrides)` → `pipeline.build_context` → `pipeline.run(command, ctx)`, which runs stages `fetch → anvil → hammer → portfolio → report` from the `pipeline.STAGES` table. Unbuilt stages are `_todo("P<n>", ...)` placeholders raising `StageNotImplemented`; the run stops there and still writes `output/YYYY-MM/snapshot.json` with `pending_stage`. **Implementing a phase means replacing its `_todo` entry with a real `Stage` (a `Callable[[RunContext], None]` that puts results in `ctx.artifacts`).**

Contracts that later phases build on (change only with justification in the PR):
- `config.py` — every YAML in `config/`, `theses/*.yaml`, `qualitative/*.yaml` is a pydantic v2 model with `extra="forbid"`, `frozen=True`. Adding a YAML key requires adding the model field. Cross-field rules live in validators (anvil weights sum to 1, regime weights sum to 1, thesis `stop < entry_ref < target` for long / reversed for short, `g_term < r_floor`). Risk-preset sizing limits (§5.6 table) are `hammer_rules.sizing.presets`, exposed as `AppConfig.preset`.
- `data/base.py` — each source is a `DataSource` subclass (`name`, `dataset`, `schema`, implement `_fetch`) returning a frame normalized to a common schema. `FallbackChain` tries sources in priority order and only falls through on `MissingCredentialError`, `DataSourceError`, `SchemaError`; any other exception is treated as a bug and propagates. Adapters must wrap HTTP/format failures in `DataSourceError`. All-fail → `DataUnavailable` (report shows "—").
- `data/schemas.py` — the five §3.3 schemas (prices, fundamentals, corp_actions, macro, etp_master). Extra columns allowed. `fundamentals` primary key includes `rcept_dt` so every amendment is stored.
- `data/pit.py` — `point_in_time(df, asof)` is the only sanctioned way to read fundamentals: keeps `rcept_dt <= asof` and the latest amendment per (ticker, fiscal_year, fiscal_q). Never key financials by fiscal period end.
- `data/store.py` — `RawStore` keeps raw responses at `data/raw/{source}/{YYYYMMDD}/` for reproducibility; `ParquetCache` at `data/cache/{dataset}/{YYYYMMDD}.parquet`.
- P1 data layer (ADR-0002): adapters `data/krx.py`, `dart.py`, `ecos.py`, `fred.py`, `manual.py`; all HTTP goes through `data/http.HttpClient` (retry/backoff, throttle, `redact()` key masking) created via `common.SourceEnv.client`; `common.raw_cached` reads same-asof raw before calling. `data/registry.py` builds chains (macro is split into per-source indicator groups); `data/fetch.fetch_stage` is `STAGES["fetch"]` — records per-dataset status in `ctx.artifacts["fetch"]`, never raises `DataUnavailable`, merges history datasets with the previous cache. Later stages read with `data.fetch.load_dataset(ctx, name)`. Extra schemas `listings`, `disclosures` are additive.

- P4 (ADR-0005): `portfolio/` (`allocate`·`diff`·`costs`·`stage`) writes `tables/portfolio_*.csv` and `artifacts.portfolio` (also the next issue's diff input); `report/` (`data`·`charts`·`builder`·`stage`, templates in `templates/`) renders `report.pdf` deterministically (fixed PDF dates/id). `render` re-renders from saved snapshot/tables. Needs `.[report]`, Pango, and a Korean font — `apt-get install -y fonts-noto-cjk` (optionally `libharfbuzz-subset0`) or drop Noto Sans KR into `templates/fonts/`; `report/fonts.py` verifies Hangul glyphs for both charts and HTML and fails instead of rendering tofu.

- P6 (ADR-0007): `backtest/` is a separate CLI subcommand, not a pipeline stage. It reuses `anvil.stage.screen` and `regime.assess` on `history.slice_asof(bundle, t)` (every dataset cut to ≤ t; only `forward_returns` reads later prices). Outputs `output/validation/` (contract in `docs/backtest.md`); the report shows optional 부록 B only if `manifest.data_end ≤ asof`. §10 test map: `docs/validation_matrix.md`.

- P5 (ADR-0006): 모루 근거·정성 초안(`anvil_evidence.csv`, `qualitative_drafts/`, DART `hyslrSttus` 최대주주), 보유 내역 점검(`paths.holdings`, `docs/holdings.md`), 가설 점검 플래시(`run --flash`, `report/flash.py`).
- P7 (ADR-0008): 운영 문서 `docs/runbook.md`(월간 절차·장애·연간 점검·정기 실행), `docs/first_live_run.md`. 정기 실행은 첫 실데이터 실행 확인 후 사용자 결정으로 2026-12-01 예약 작업으로 설정 (runbook §7). `report.builder.write_pdf` 는 PDF 용 HTML 의 차트를 data URI 로 인라인해 출력 폴더와 무관하게 같은 바이트를 낸다. `artifacts.portfolio.markets`(보유 종목 시장)는 다음 호 거래비용 추정의 대체 원천.

- P8 (ADR-0009): 모루 정성 판정을 Claude API 로 (`anvil/llm_judge.py`, DART 원문 `data/dart_document.py`, `settings.llm_judge`, extra `.[llm]`, key `ANTHROPIC_API_KEY` or `CLAUDE_API_KEY`, first set wins). 사용자 `qualitative/*.yaml` 이 항상 우선(`qualitative.merge_review`), LLM 판정은 상태 "LLM 판정"·감액 `llm_qualitative_haircut` 25%, 부정 판정은 경고만, LLM 제안 매도 조건은 `llm_sell_triggers` 로만(사용자 `sell_triggers` 는 배분 제외 규칙). 결정성은 `data/cache/qualitative_llm/` 판정 캐시로 확보; 백테스트에는 쓰지 않는다. 테스트는 가짜 클라이언트(`llm_judge.CLIENT_FACTORY`).

- P9 (ADR-0010): 망치 가설 카드도 LLM 이 작성·유지·종료 (`hammer/llm_theses.py`, `settings.hammer_llm`, 공통 클라이언트 `llm.py`). 두 번 호출: 웹 검색 조사(출처 표시) → 구조화 판정(도구 없음; citation 과 구조화 출력은 함께 못 씀). 사용자 active 카드가 있는 테마에는 열지 않음(나중에 생기면 닫음), `entry_ref` 는 코드가 현재값으로, 열린 뒤 목표·손절·반증 불변, 철수 조건은 코드가 자동 종료. 사이징은 사용자 카드와 같은 규칙. 장부 `data/cache/hammer_llm/ledger/{asof}.yaml`(이전 asof 최신을 이어 읽음)·응답 캐시 `data/cache/hammer_llm/{asof}/`; 플래시는 호출·장부 쓰기 없음. 산출물 `hammer/llm/`, `hammer_status.source`, `artifacts.hammer.hammer_llm`·`theses[].source/llm`·`policy[].llm_judgment`. 테스트 `llm_theses.CLIENT_FACTORY`.

Dates: `asof` is the last trading day of the previous month; the issue month is asof+1 month (`utils/dates.issue_month`). Full Anvil re-screen happens when the issue month is in `full_rescreen_months` (4, 6, 9, 12) or `--full-rescreen` is passed.

## Rules specific to this repo

- Determinism is an acceptance criterion: same inputs → same outputs. No randomness, no run timestamps in artifacts, stable sorts (`kind="mergesort"`), key-sorted JSON.
- Default test runs must pass offline: put recorded API responses under `tests/fixtures/`; tests use the `project` fixture (copies config/theses/qualitative into tmp) so they never write into the repo's `output/`. An autouse fixture in `tests/conftest.py` unsets API-key env vars, blocks sockets and no-ops `time.sleep` for non-network tests; use `tests/fakes.py` (`FakeSession`, `make_env`) to serve fixtures.
- API keys come only from env vars `DART_API_KEY`, `ECOS_API_KEY`, `FRED_API_KEY`, `KRX_API_KEY` (and optional `ANTHROPIC_API_KEY`/`CLAUDE_API_KEY`) via `config.get_api_key`. DART/ECOS/FRED put the key in the URL, so mask it in any logged URL, exception, or raw-file name. KRX Open API uses the `AUTH_KEY` header.
- FreeSIS (margin debt, investor deposits) and the customs site were unreachable from the cloud container. The two FreeSIS indicators were dropped (user decision 2026-12-01, no manual inputs); exports come from ECOS. The `source: manual` CSV mechanism remains for future indicators. See `docs/data_sources.md`.
- pykrx prints the KRX login ID to stdout on import/re-login; `data.common.quiet_stdout` wraps every pykrx import/call so credentials never reach logs.
- Persistence: cloud containers are ephemeral and `data/`, `output/` are git-ignored in this public repo. Issues and `data/cache` (incl. `backtest_prepare_done.json`, the `--prepare` resume record) live in the private repo `happycircuit2/anvil-hammer-archive`, synced with `scripts/archive.sh pull|push` (runbook §6.2). The monthly run is a cloud scheduled task (2nd of each month 08:42 KST, runbook §7) — it never commits to this repo.
- Instruments are never hard-coded by ticker; Hammer picks ETFs/ETNs from the KRX ETP master by `config/instruments.yaml` keywords and selection rules.
- Tax values in `config/tax.yaml` are placeholders to be verified at publication time; the report never gives tax judgments.
- Branching: integration branch is `main`; each phase works on `claude/p<N>-<slug>` and opens a draft PR into `main`. When a phase finishes, update its status in `docs/implementation_plan.md`.
