# 참고용 검증 — 모루 분위 백테스트 · 국면 판정 사후 검증 (P6)

기준 사양 §10.3, 결정 기록 [ADR-0007](adr/0007-p6-validation.md), 테스트 대조표 [`validation_matrix.md`](validation_matrix.md).

> 이 모듈은 **선택 모듈**이다. 메인 파이프라인(`pipeline.STAGES`)과 분리돼 있고, 결과는 보고서 부록 B 에
> "참고용 검증"으로만 실린다. 과거 성과는 미래를 보장하지 않으며, 검증 결과로 매매 판단을 내리지 않는다.

```mermaid
flowchart LR
  H[(과거 이력<br/>data/history 또는<br/>data/cache 날짜별 합집합)] --> S["slice_asof(t)<br/>모든 데이터셋 ≤ t"]
  S --> SC["anvil.stage.screen()<br/>(P2 순수 함수 그대로)"]
  SC --> Q["분위 배정<br/>(t 시점 정보만)"]
  H -->|t 이후 시세: 결과 변수만| R["이후 12개월 수익률<br/>폐지·정지·분할·비용"]
  Q --> A[분위별 집계·스프레드·NW t]
  R --> A
  H --> M["월말 m 마다 macro ≤ m<br/>→ MacroPanel → regime.assess()"]
  M --> F["KOSPI m→m+h<br/>수익률·최대 낙폭"]
  A --> O[(output/validation/<br/>CSV · PNG · manifest.json)]
  F --> O
  O -.선택.-> B[보고서 부록 B]
```

## 1. 모루 분위 백테스트

| 단계 | 규칙 |
|---|---|
| 기준일 t | `rebalance_months`(기본 3·5·8·11월 — 전면 재심사 호 4·6·9·12월호의 기준일 월)의 시세 달력상 마지막 거래일. 캐시 합집합이면 **기준점(asof−k년)만 있는 날짜는 후보에서 뺀다**. 최근 거래일 창이 45일 넘게 퍼져 있으면(시세 창 불완전) 그 기준일은 사유를 남기고 건너뛴다 |
| 입력 | `slice_asof(bundle, t)`: 시세 `date ≤ t`(최근 20거래일 창 + t−k년 기준점 재구성), 재무·공시 `rcept_dt ≤ t`(정정본 포함 → `point_in_time` 이 그 시점 최신본), 기업 행위 `date ≤ t`, 매크로 `date ≤ t`, 상장 목록 = **t 이하 가장 최근 스냅샷**(없으면 시세 표로 대신, 현재 목록은 절대 쓰지 않음; 캐시 파일 날짜가 휴일인 달 말일이면 그 이하 마지막 거래일로 맞춤) |
| 점수 | P2 `screen()` 을 그대로 호출. 기본 `score_basis: universe` = 유니버스 포함 종목 전체의 **비관문 AnvilScore**(그룹 점수 가중 평균, 관문 통과 종목에서는 `anvil_score` 와 같음). `gate_pass` 면 관문 통과 종목만 |
| 분위 | 점수 내림차순(동점 ticker 오름차순) `⌊i·Q/n⌋+1`, **1분위 = 상위**. 분위당 최소 `min_per_quantile` 미달 기준일은 사유를 남기고 제외 |
| 청산일 | t 가 속한 달 + `horizon_months` 의 말일 이하 마지막 거래일 (말일보다 `exit_tolerance_days` 넘게 이르면 미완료 → 제외) |
| 상장폐지 | t 창에 시세가 있던 종목이 청산일 단면에 없고 그 뒤에도 없으면 폐지 — 단, 청산일이 데이터 마지막 날이면 '그 뒤'를 알 수 없으므로 폐지 표가 확인할 때만 폐지, 아니면 정지로 본다. 마지막 종가까지 수익률 × (1 + 사유별 수익률). 사유는 `data/manual/delistings.csv`(ticker, date, reason)에서 부분 일치(`합병` 등 0%), 없으면 **−30%** |
| 거래정지 | 청산일 단면에 없지만 뒤에 다시 나오면 청산일 이하 마지막 종가, `exit_stale` 표시 |
| 분할·병합 | `adj_close` 가 없으면 주식 수 1.5배 이상·2/3 이하 변화 종목은 표본 제외(`split_suspect`), 있으면 수정주가 사용 |
| 비용 | 순수익률 = (1+총수익률)·(1−매도 비용)/(1+매수 비용) − 1. 매수 = 수수료+슬리피지, 매도 = 수수료+슬리피지+거래세(값이 있을 때만). 배당 제외(가격 수익률) |
| 집계 | 기준일 × 분위 동일가중 평균·중앙값 → 분위별 '기준일 평균의 평균'(큰 기준일이 지배하지 않게), 전체 관측 중앙값, 유니버스 대비 초과수익, **유니버스 대비 우위 비율**(종목 수익률 > 같은 기준일 유니버스 평균), **적중률**(기준일 분위 평균 > 유니버스 평균인 기준일 비율, 스프레드 행은 Q1−Q5 > 0 인 기준일 비율), 표본 수, 폐지 비율 |
| 유의성 | 스프레드 평균의 **Newey-West t** (Bartlett, 지연 = horizon/간격 − 1 = 3). 12개월 수익률을 분기마다 재면 4개 중 3개 분기가 겹친다 |
| 관문 점검 | 관문 통과/탈락/판정 불가별 이후 수익률 (`anvil_gate_buckets.csv`) |

정성 체크리스트는 과거 기록이 없어 쓰지 않는다 — AnvilScore 는 정성 입력과 무관하므로 점수 검증에는 영향이 없지만,
포트폴리오 구성(감액·매도 조건)은 백테스트하지 않는다. **검증 대상은 점수의 순위 정보이지 포트폴리오 성과가 아니다.**

## 2. 국면 판정 사후 검증

- 벤치마크(`kospi`)의 월 마지막 관측일 m 마다 macro 를 `date ≤ m` 으로 잘라 P3 `MacroPanel` → `regime.assess()` 를
  그대로 호출 (보고서와 같은 코드·설정, 그 시점 데이터만).
- 결과: m 종가 → (m 이 속한 달 + h 개월 말일 이하 마지막 관측) 수익률과 그 구간 경로의 **최대 낙폭**(시작 종가를 첫 고점으로),
  h = 1·3·6개월. 구간 끝 시세가 없으면 결측.
- 요약(국면 × 기간): 표본 수, 평균·중앙값 수익률, 평균·중앙값·최악 낙폭, 낙폭 ≤ −10% 비율.
- **이력 부족 표시**: 국면 입력(kospi·vkospi·국고채 3/10년·원/달러·외국인 수급) 중 관측 이력이 Z 창(10년)보다 짧은
  시리즈를 `short_history` 열에 적는다(예: KRX VKOSPI ≈ 1년). coverage < 0.5 이거나 이력 부족 시리즈가 있는 달은
  `history_ok = false` 이고, 요약에는 `전체` 와 `이력 충분` 두 부분집합을 함께 싣는다. 아예 없는 구성요소는
  `components_missing` 에 남고 가중치 재정규화(ADR-0004 #3)로 빠진다.

## 3. 과최적화 방지 — 파라미터 탐색 범위

보고서 부록에는 **기본값(baseline)** 결과만 싣는다. 아래 변형은 미리 정한 것이며 결과는 `anvil_param_sweep.csv` 에만 남는다
(부록에는 "탐색 N개 변형 별도 표"라고만 적는다). 변형을 추가·변경하면 이 표와 `config/backtest.yaml` 을 함께 고친다.

| 파라미터 | 기본값 (사양서) | 탐색한 값 | 탐색하지 않는 이유 / 비고 |
|---|---|---|---|
| 그룹 가중치 (질·현금·안전·경영·가치) | 0.35·0.15·0.10·0.15·0.25 (§4.4) | `quality_heavy` 0.50·0.15·0.10·0.10·0.15, `value_heavy` 0.20·0.15·0.10·0.15·0.40, `equal_weights` 0.2×5 | 점수 집계만 바뀜 (지표·관문 동일) |
| 업종 중립 백분위 | 켬 (§9) | `no_sector_neutral` 끔 | 과거 업종 자료가 없으면 기본값도 사실상 끔 |
| 관문 기준값 (§4.3) | 사양서 값 | **탐색 안 함** | 버핏 원칙에서 정한 값 — 결과로 고르면 과최적화 |
| n_years, 내재가치 가정(§4.5) | 5년, 사양서 값 | 탐색 안 함 | 같은 이유 |
| 분위 수·보유 기간·리밸런싱 월 | 5분위, 12개월, 3·5·8·11월 | 탐색 안 함 | §10.3 정의 그대로 |
| 비용·폐지 가정 | 수수료 0.015%, 슬리피지 0.1%, 폐지 −30% | 탐색 안 함 | 가정은 manifest 에 기록 |
| RiskScore 가중치·경계 (§5.3) | hammer_rules 값 | 탐색 안 함 | 사후 검증은 현재 규칙을 점검할 뿐 조정하지 않는다 |

규칙: (1) 변형 수(현재 4개)를 함께 보고해 다중 비교를 감안하게 한다. (2) 변형이 더 좋게 나와도 이 결과만으로 기본값을 바꾸지
않는다 — 바꾸려면 표본 밖 근거와 ADR 이 필요하다. (3) 난수·부트스트랩은 쓰지 않는다(전부 결정적 계산).

## 4. 산출물 계약 (`output/validation/`, 보고서 부록 B 가 읽음)

| 파일 | 행 | 주요 열 |
|---|---|---|
| `manifest.json` | — | `kind`(`anvil_hammer.validation`), `version`, `notice`, `data_end`(검증에 쓴 데이터 마지막 날짜), `requested`, `config`(backtest.yaml 전체), `settings`(점수·관문·국면 설정 스냅샷), `sources`(상대 경로), `tables`, `charts`, `anvil`{status, cohorts_ok/skipped, first, last, newey_west_lags, costs, return_basis, notes, headline}, `regime`{status, months, labeled, label_counts, history_ok_months, notes}, `notes`. 키 정렬·실행 시각 없음 |
| `tables/anvil_quantile_summary.csv` | Q1…Q5, 유니버스 평균, 스프레드 Q1−Q5 | row, n_cohorts, n_obs, mean_ret, median_ret, mean_excess, win_rate, hit_rate, std, nw_t, delisted_share |
| `tables/anvil_quantile_by_period.csv` | 기준일 × 분위 | rebalance_date, exit_date, quantile, n, n_valid, n_delisted, mean_ret, median_ret, win_rate, universe_mean |
| `tables/anvil_by_year.csv` | 연도 | year, n_cohorts, top_mean, bottom_mean, universe_mean, spread_mean |
| `tables/anvil_gate_buckets.csv` | 관문 통과/탈락/판정 불가 | gate_status, n_cohorts, n_obs, mean_ret, median_ret, delisted_share |
| `tables/anvil_param_sweep.csv` | baseline + 변형 | variant, description, is_default, n_cohorts, top_mean, bottom_mean, spread_mean, spread_median, hit_rate, nw_t |
| `tables/anvil_coverage.csv` | 기준일 | rebalance_date, exit_date, status(ok/skipped), listings_snapshot, n_priced, n_universe, n_scored, n_gate_pass, n_valid, n_delisted_priced, n_delisted_universe, n_split_excluded, n_exit_stale, note |
| `tables/anvil_observations.csv` | 종목 × 기준일 (감사용) | 기준일·청산일·종목·관문·점수·분위·진입/청산 가격·총/순수익률·폐지·정지·분할 표시, `q_<변형>` |
| `tables/regime_monthly.csv` | 월말 | date, score, label, coverage, components_used, components_missing, short_history, history_ok, score_<구성요소>, ret_{h}m, mdd_{h}m |
| `tables/regime_summary.csv` | 부분집합 × 국면 × 기간 | subset(전체/이력 충분), label, horizon_m, n, mean_return, median_return, mean_mdd, median_mdd, worst_mdd, p_mdd_breach |
| `charts/anvil_quantiles.png`, `charts/anvil_spread.png`, `charts/regime_forward.png` | — | 300dpi, 한글 폰트(보고서와 같은 해석), Software 메타 없음 |

형식: UTF-8, 쉼표, 결측은 빈 칸, 수익률·비율은 소수(0.05 = 5%), 실수 유효숫자 10자리, 날짜 ISO. 같은 입력 → 같은 바이트.
실행이 만들지 않은 계약 파일(예: `--only regime` 의 모루 표)은 지워 manifest 와 어긋나지 않게 한다.

**보고서 연결 (부록 B, 선택)**: `report/validation.py` 가 manifest 를 읽어 표 2개·차트 3개·한계 메모를 부록 B 로 싣는다.
산출물이 없거나 `data_end` 가 이번 호 기준일보다 늦으면(지난 호를 다시 렌더할 때 그 시점에 없던 결과가 섞이지 않게) 섹션을 생략한다.

## 5. 한계 (부록 B 와 manifest `notes` 에도 자동 기재)

1. **표본이 짧다.** OpenDART 재무 API 는 2015 사업연도부터 → 5년 재무 창이 처음 차는 기준일은 약 2018-05. 2018-05~2025-11
   분기 기준일 ≈ 31개, 12개월 겹침을 감안한 독립 표본은 약 8년치 — 통계적 검정력이 낮다(NW t 를 함께 본다).
2. **정정 전 원본 부재.** OpenDART 재무 API 는 조회 시점의 최종 제출본만 준다(ADR-0002). 응답의 접수번호가 정정본이면 정정일 전에는
   그 연도가 비어 보이고(제외 쪽 편향), 원본 접수번호로 정정 값이 오면 사후 수정 값이 섞인다. 실제 실행 때 `rcept_no` 를 확인한다.
   XBRL 원문 복원은 범위 밖.
3. **폐지 회사 재무.** `corpCode.xml` 에 폐지 회사의 종목코드가 남지 않으면 폐지 종목은 재무 미완비로 유니버스에서 빠진다(생존 편향).
   `anvil_coverage.csv` 의 `n_delisted_priced`(시세상 폐지) 대비 `n_delisted_universe`(유니버스 안 폐지)로 드러나며, 후자가 0 이면 manifest 에 경고.
4. **폐지 사유.** KRX Open API 에 사유가 없다(KIND 는 클라우드에서 403). 사유 CSV 가 없으면 −30% 가정 — KIND 「상장폐지현황」을 받아
   `data/manual/delistings.csv` 로 두면 반영된다.
5. **수정주가·배당 없음.** KRX 일별 종가는 수정 전 가격 → 분할 의심 종목 제외, 배당 미포함(고배당 종목에 불리). `adj_close` 열을 준비하면 사용.
6. **과거 업종·관리종목.** FDR 업종(desc)은 최근 약 1년만 → 과거 기준일은 업종 중립이 트랙 전체 백분위로 떨어진다. 관리종목·거래정지는
   P1 처럼 소속부·거래량 추정.
7. **비용 고정.** 거래세율은 시기별로 달랐다. 한 값(또는 미반영)으로 계산한다.
8. **국면 입력.** 매크로는 관측일 기준(발표 시차·빈티지 미반영 — 국면 입력은 모두 일별 시장 자료라 영향은 작다). 외국인 수급(pykrx)은 로그인
   없이 결측이라 coverage ≤ 0.65. VKOSPI 는 KRX 파생지수 이력이 짧아 대부분 기간 `short_history`. 1·3·6개월 구간이 겹쳐 월별 관측은 독립이 아니다.

## 6. 실제 실행 방법 (프로젝트 완료 후 — 이번 단계에서는 실행하지 않음)

```bash
# 0) 키: DART_API_KEY, ECOS_API_KEY, FRED_API_KEY, KRX_API_KEY (KRX 파생상품지수 이용신청 포함)
pip install -e ".[report,sources]"

# 1) 과거 이력 수집 → data/cache/{prices,listings}/<기준일>.parquet, fundamentals·macro·corp_actions·disclosures 이력 병합
python -m anvil_hammer backtest --prepare --start 2018-05-01 --end 2025-11-30
#    (DART 일 한도 20,000회를 넘으면 그 해부터는 직전 캐시로 대체된다 — 다음 날 같은 명령을 다시 실행하면 이어 받는다.
#     원천에서 실제로 받은 단계만 data/cache/backtest_prepare_done.json 에 기록되어 건너뛰고, 대체됐던 해는 다시 받는다.
#     컨테이너가 바뀌어도 runbook §6.2 보관본(archive.sh pull)으로 캐시·기록을 복원하면 이어진다)

# 2) 검증 실행 (네트워크 없음) → output/validation/
python -m anvil_hammer backtest --start 2018-05-01 --end 2025-11-30
python -m anvil_hammer backtest --only regime --start 2016-01-01   # 국면만, 더 긴 기간

# 3) 다음 정기 호 보고서에 부록 B 로 자동 포함 (data_end ≤ 기준일일 때)
python -m anvil_hammer render --asof 2026-11-30
```

장기 이력을 직접 준비했다면(예: 수정주가 일별 시세) `data/history/{prices,listings,fundamentals,macro,…}.parquet` 에 두면
캐시보다 우선한다 (`listings` 는 `snapshot_date` 열 필수).

**호출량·시간 추정** (2018-05~2025-11, 분기 4회 → 수집 기준일 약 35개, 보통주 약 3,000종목 — 실측 아님, 추정):

| 단계 | 원천 | 호출 수 | 예상 시간 | 비고 |
|---|---|---|---|---|
| 시세·상장 목록 (기준일당 20거래일 × 2시장 + 기준점 5개 + 종목기본정보) | KRX Open API | 약 2,200 | 15~25분 | 원천 간격 0.05초 + 응답 지연 |
| 재무 (2016~2025 매년 5월 말 × 종목당 1~2회) | OpenDART | 약 30,000~45,000 | 2~4시간, **이틀 이상** | 일 한도 20,000회 → 나눠 실행 |
| 기업 행위·공시 (약 150개월 × 2유형 × 쪽수, 상세) | OpenDART | 약 5,000~13,000 | 30분~1.5시간 | 같은 날 한도에 합산 |
| 매크로 (매년 600거래일 × KOSPI·파생지수 + ECOS·FRED) | KRX·ECOS·FRED | KRX 약 12,000 · ECOS/FRED 약 300 | 1~1.5시간 | `fetch.priority.macro` 로 KOSPI 를 FDR(1회)로 돌리면 절반 |
| 검증 계산 (기준일 약 31개 × screen + 변형 4개 재점수, 월말 약 120개 국면) | — | 0 | 10~30분 | 단일 코어, 메모리 2GB 이하 예상 |
| 디스크 | — | — | — | 시세 캐시 약 50~150MB, raw 원본 약 1~3GB |

결과를 해석할 때: 먼저 `anvil_coverage.csv`(폐지 종목이 유니버스에 들어왔는지, 건너뛴 기준일)와 manifest `notes` 를 보고,
스프레드는 평균·중앙값·적중률·NW t 를 함께 본다. 국면은 `이력 충분` 부분집합의 표본 수가 작으면 결론을 내리지 않는다.
