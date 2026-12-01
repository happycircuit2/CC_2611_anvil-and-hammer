# 망치(Hammer) 엔진 — 사용 안내와 산출물 형식 (P3)

기준 사양: [`spec.md`](spec.md) §5. 결정 기록: [ADR-0004](adr/0004-p3-hammer.md). 코드: `src/anvil_hammer/hammer/`.

```mermaid
flowchart LR
  M[(macro 캐시)] --> I[indicators<br/>수준·변화·10년 Z]
  I --> R[regime<br/>RiskScore]
  I --> S[reflexivity<br/>테마 단계 0~3]
  I --> P[policy<br/>정책-여건 보조]
  T[theses/*.yaml] --> E[theses + rules<br/>R·반증·상태 제안]
  I --> E
  S --> E
  E --> Z[sizing<br/>확신 × 비대칭 × 단계]
  X[(etp_master 캐시)] --> N[instruments<br/>ETF/ETN 후보]
  E --> N
  R & S & P & E & Z & N --> O[(output/YYYY-MM/<br/>tables · hammer/ · snapshot.json)]
```

## 1. 가설 카드 작성 (`theses/*.yaml`)

필드는 사양서 §5.5 와 같고, P3 에서 `ref_metric`·`ref_sign` 이 추가됐다(선택).

| 필드 | 뜻 |
|---|---|
| `status` | `draft`(비중 0) · `active`(비중 산정) · `closed`(종료 검토, 비중 0) |
| `direction` | `long` · `short` (short 은 인버스 수단만 → 최대 보유는 `leveraged_max_holding_weeks` 로 단축) |
| `theme` | `config/instruments.yaml` 의 테마 키 (수단 후보·단계 판정에 쓰임) |
| `ref_metric` | `entry_ref`·`target`·`stop` 이 표시된 지표 id. 없으면 `theme` 이 지표 id 일 때 그것, 아니면 첫 `close` 반증 규칙의 지표 |
| `ref_sign` | 기준 지표가 수단과 같은 방향이면 `1`(기본), 반대면 `-1`. 예: 국고채 10년 **금리**로 표시한 채권 롱(`kr_duration`) 가설은 `-1` 이고 가격 순서는 `target < entry_ref < stop`. 테마 가격 시리즈의 `price_sign` 과 다르면 설정 오류 |
| `instrument_candidates` | `instruments.yaml` 테마 키 목록 (없는 키는 설정 오류). 비우면 `theme` 사용 |
| `falsification` | `{metric, rule}` 목록 — 하나라도 충족하면 '철수 검토' |
| `conviction` | 0~3 (0 이면 비중 0) |

카드 파일은 코드가 고치지 않는다. 매 호 `output/YYYY-MM/hammer/review_log.yaml` 에 카드별 추가 항목이 나오며,
확인 후 직접 `review_log` 에 붙인다(`date`·`status` 필수 — `config.ReviewLogEntry`).

## 2. 반증 규칙 문법

```
rule   := field op number [ "for" N unit ]
field  := close | level | value            지표 수준
        | change_<K>m | change_<K>y        K개월(년) 절대 변화 (지표 단위, 예: %p)
        | pct_change_<K>m | pct_change_<K>y K개월(년) 변화율 (%, -3 = −3%)
        | z                                10년 롤링 Z-점수
op     := <  <=  >  >=   (≤ ≥ =< => 도 허용, == != = 는 오류)
number := [+|-]숫자[.숫자]  (1,350 · 1_350 허용)
unit   := days | obs   최근 N개 관측 (일별 지표 전용)
        | weeks | months  주말·월말 표본 N개
```

| 예 | 뜻 |
|---|---|
| `close < 1350 for 5 days` | 최근 5개 일별 관측이 모두 1350 미만 |
| `change_3m <= -0.5` | 3개월 변화가 −0.5 이하 (금리차면 −0.5%p) |
| `pct_change_1m <= -5 for 2 months` | 최근 두 월말의 1개월 변화율이 모두 −5% 이하 |
| `z >= 2.5` | 10년 롤링 Z 가 2.5 이상 |

- `<` 는 같으면 거짓, `<=` 는 같으면 참. 자료가 모자라면 결과는 "—"(평가 불가)이고 '충족'으로 보지 않는다.
- 지표의 **최신 관측**에서 필드 값을 계산할 수 없으면(예: 직전 월 값 결측으로 1개월 변화 없음) 더 오래된 값으로 판정하지 않고 "—".
- 잘못된 규칙·알 수 없는 지표 id 는 실행을 멈추고(종료 코드 2) 카드 id·규칙 원문·이유·문법을 알려 준다.

## 3. 판정 정의 요약

| 항목 | 정의 (상세는 각 모듈 docstring) |
|---|---|
| Z-점수 | 창 (t − 3,652일, t], 표본 std. 관측 8개·이력 1년 미만이면 "—", 10년 미만이면 `short_history` |
| N개월 변화 | 수준 − (N개월 전, 월말 기준일은 월말로 맞춤) 이하 마지막 값. 10일보다 오래된 값이면 "—" |
| RiskScore | Σ wᵢ·clip(50 + 25·Zᵢ, 0, 100) / Σ wᵢ (사용 가능 구성요소만). < 40 Risk-On, 40~60 Neutral, > 60 Risk-Off |
| 단계 | 200일선 추세 · 3개월 변화 Z(급등) · 쏠림 Z 최대값 · 펀더멘털 3개월 변화로 0~3 추정. **확정 신호 아님** |
| R | s·(target − current) / s·(current − stop), s = (long +1 / short −1) × ref_sign |
| 손익 | `pnl` = s·(current / entry_ref − 1) (기준 지표·entry_ref 가 양수일 때만), `pnl_points` = s·(current − entry_ref) |
| 비중 | min(base × conv × asym × stage, risk_cap, per_thesis_cap) → 같은 테마 합산 상한 → 망치 총량 상한. asym = clip(R / `min_asymmetry_R`, 0, 1), R < 1 → 0. risk_cap 은 기준 지표가 양수 가격일 때만. 최종 비중은 소수 6자리 내림(합계 ≤ 상한) |
| 최대 보유 | 숏(인버스) 가설, 또는 통과한 수단 후보가 레버리지·인버스뿐인 가설은 min(카드 값, `leveraged_max_holding_weeks`) |
| 수단 | 키워드·제외어·배율 일치 → 순자산·거래대금·괴리율 필터 → 총보수↑·거래대금↓·코드 순 |

## 4. 산출물 형식 (P4 가 읽는 계약)

CSV 는 UTF-8(BOM 없음), 줄바꿈 `\n`, **결측은 `—`** (`pd.read_csv(path, na_values=["—"])`), 실수는 소수 6자리 반올림.
불리언은 `True`/`False`. 행 순서는 결정적이다.

| 파일 | 행 | 주요 열 |
|---|---|---|
| `tables/macro_dashboard.csv` | 설정 지표 (블록·지표 순) | `block, id, label, unit, freq, level, level_date, chg_1m, chg_3m, chg_12m, z, z_mean, z_std, z_obs, z_years, imbalance, direction(up/down/flat), arrow(↑↓→—), stale, short_history, status(ok/missing), note` |
| `tables/hammer_status.csv` | 가설 카드 (id 순) | `id, title, card_status, direction, theme, ref_metric, current, pnl, pnl_points, R, stop_hit, target_hit, falsified, falsification, stage, stage_label, stage_confidence, suggestion(maintain/reduce/exit-review/close), suggestion_label, reasons, base…weight, binding, instruments, notes` |
| `tables/instrument_candidates.csv` | 테마·배율·순위 순 | `theme, leverage, rank(통과만), eligible, preset_allowed, ticker, name, type, underlying, aum, avg_value_20d, tracking_gap, underlying_market(국내/해외), tracking_gap_limit(국내 1%·해외 2%), issuer, maturity, max_holding_weeks, fail_reasons, warnings` |
| `tables/theme_stages.csv` | 테마 (이름순) | `theme, stage, label, hint, confidence, trend_gap_pct, surge_z, crowding_z, fundamental_score, evidence, missing` |
| `tables/regime_components.csv` | 구성요소 (이름순) | `component, weight, available, stress_z, score, as_of, note` |
| `tables/policy_checks.csv` | 질문 × 보조 수치 | `key, question, metric, label, value, unit, as_of, aux_flag, aux_rule, user_judgment(빈칸)` |
| `hammer/review_log.yaml` | 카드 id → 항목 | `date, status, card_status, ref_metric, current, pnl, pnl_points, R, falsified, triggered, stage, weight` |
| `hammer/drafts/*.yaml` | 자동 초안 카드 | `ThesisCard` 형식 그대로 (`status: draft`, `conviction: 0`) |

`ctx.artifacts["hammer"]` (→ `snapshot.json` 의 `artifacts.hammer`, 키 정렬·NaN 없음):

| 키 | 내용 |
|---|---|
| `regime` | `label`(None 가능), `label_for_allocation`(결측이면 Neutral), `score`, `coverage`, `thresholds`, `components`, `excluded`, `notes`, `hedge_suggested` |
| `themes` | 테마 → 단계 추정 (`stage`, `label`, `hint`, `confidence`, `evidence`, `missing`, `signals`) |
| `theses` | 카드별 평가 전체 (가설·근거·반증 결과·R·단계·상태 제안·`weight`·`sizing`·`instruments`) — 보고서 가설 카드·성적표용 |
| `active_theses`, `proposed_weight`, `sizing` | 활성 가설 id, 제안 망치 합계(1배 수단 기준 노출), 한도·테마별 합계 |
| `dashboard` | 행 수, `imbalance_flags`, `missing`, `short_history`, `stale` |
| `policy` | 질문별 보조 수치·`aux_flag` (`user_judgment` 는 None) |
| `instruments` | 테마별 일치·통과 수, `notices`(레버리지 ETP 요건·ETN 안내 문구) |
| `drafts`, `draft_files`, `review_log`, `tables`, `notes` | 초안 id·파일, review_log 항목, 표 경로, 실행 메모 |

## 5. 알려진 한계 (2026-11-30 실제 데이터 기준)

- pykrx 는 `KRX_ID`/`KRX_PW` 로그인이 필요하다(2026-11-30 실호출로 투자자별 매매·KOSPI PER/PBR 조회 확인, 국면 coverage 1.0). 로그인은 `import pykrx` 시점에 일어나 응답이 깨지면 import 가 실패하므로 `import_optional` 이 이를 `DataSourceError` 로 바꿔 다음 원천으로 넘긴다. 자격 증명이 없으면 이 네 지표는 결측이고 `foreign_selling_z` 가 빠진다.
  국면에서 `foreign_selling_z`(가중 0.15)가 빠지고 남은 가중치로 재정규화된다(coverage 0.85).
  쏠림 대리 지표(개인 순매수 집중도·레버리지 ETF 거래대금 비중) 중 개인 순매수 집중도가 빠지면 단계 판정 신뢰도는 모두 low.
- 신용융자잔고/시총·투자자예탁금(FreeSIS)은 수동 CSV 입력이 필요해 사용자 결정(2026-12-01)으로 지표에서 뺐다. 쏠림 대리 지표는 KRX 2개만 쓴다.
- KRX 지수 계열은 수집 기간이 짧다(약 260거래일): VKOSPI Z 는 약 1년 이력(`short_history`), 200일선 괴리·레버리지 ETF 비중은 Z "—".
  macro 캐시가 매월 병합되므로 이력은 호를 거듭할수록 길어진다.
- 금·미국 지수·반도체 가격 시리즈는 수집하지 않아 해당 테마 단계는 "—" (지표를 추가하고 `stages.themes` 에 `price` 를 지정하면 된다).
- KRX Open API 는 총보수·ETN 만기를 주지 않는다 → 정렬은 사실상 거래대금 순, 만기 "—".
- 상품명 배율 추정(P1)은 3배 상품을 ±2 로 표시한다 → 후보 표 경고에 "3배" 를 표시.
- ETP 대체 원천(네이버)은 기초지수·ETN 이 없다 → 'KODEX 200'·'KODEX 인버스' 처럼 이름에 키워드가 없는 상품은 빠지며, 이때 요약 `notes` 에 그 사실을 남긴다.
- 파생 지표는 피연산자 하나가 '오래된 값' 기준을 넘으면 그 시점에서 끝난다 → 대시보드에 오래된 값으로 표시.
