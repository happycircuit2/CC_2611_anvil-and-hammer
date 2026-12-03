# 운영 런북 — 월간 발간 절차와 장애 대응

기준: 사양서 §8(발간 주기), 결정 기록 [ADR-0008](adr/0008-p7-operations.md). 처음 실데이터를 돌릴 때는
[`first_live_run.md`](first_live_run.md) 체크리스트를 먼저 따른다. 이 문서는 그 이후의 **반복 운영**용이다.

> 보고서는 투자 참고 자료다. 문구는 "후보 / 검토 대상 / 조건 충족 여부"를 지키고, 매수·매도 지시로 읽히는 표현을
> 추가하지 않는다 (`tests/` 의 금지어 검사가 PDF 본문을 점검한다).

```mermaid
flowchart LR
  A["① 기준일 확인<br/>전월 마지막 거래일"] --> B["② 정성·가설 입력<br/>qualitative/ · theses/"]
  B --> C["③ fetch"]
  C --> D["④ run"]
  D --> E["⑤ 산출물 점검<br/>PDF·표·결측"]
  E --> F["⑥ 보관·발간"]
  D -. 가설 반증·손절 도달 .-> G["수시 점검 플래시<br/>run --flash"]
```

## 1. 월간 발간 절차 (§8.3)

### 1.1 캘린더 규칙

| 항목 | 규칙 | 예 (2026-12월호) |
|---|---|---|
| 기준일 `asof` | **전월 마지막 거래일** (달력상 말일이 아니라 휴장일 제외) | 2026-11-30 |
| 발간일 | 매월 **첫 영업일 이후 첫 주말** (전월 말 데이터 + 당월 1일 수출 통계 반영) | 2026-12-05(토) |
| 호(號) 월 | `asof` + 1개월 (`utils/dates.issue_month`) | 2026-12 |
| 전면 재심사 호 | 호 월이 **4·6·9·12월**이면 모루 전면 재심사 (`full_rescreen_months`). 그 밖의 달은 가격·밸류에이션·주주환원 공시만 갱신 | 12월호 = 전면 |
| 강제 전면 재심사 | `--full-rescreen` | |

전면 재심사 호의 근거: 4월호(사업보고서, 3월 말 마감) · 6월호(1분기, 5월 중순) · 9월호(반기, 8월 중순) · 12월호(3분기, 11월 중순).
기준일 직전 거래일이 휴장·공휴일로 헷갈리면 KRX 휴장일 캘린더를 확인한다. 당일 KRX 자료는 **다음 날 08시 이후** 제공되므로
기준일 다음 영업일 오전 이후에 fetch 한다 (당일이 비면 코드가 직전 거래일을 쓰고 메모를 남긴다 — `docs/data_sources.md`).

### 1.2 단계별 절차

| # | 시점 | 작업 | 명령·파일 |
|---|---|---|---|
| 1 | 기준일 다음 영업일 | 기준일 확인, 환경변수 6개 존재 확인 (값은 출력하지 않는다) | [`first_live_run.md` §1.2](first_live_run.md#12-환경변수-6개--존재만-확인-값-출력-금지) 의 확인 스크립트(first_live_run.md#1-사전-점검) |
| 2 | — | (수동 CSV 입력 없음 — 신용융자잔고·투자자예탁금은 2026-12-01 제외) | — |
| 3 | 발간 3~5일 전 | **정성 체크리스트** 갱신 (§2) | `qualitative/{ticker}.yaml` |
| 4 | 발간 3~5일 전 | **가설 카드** 작성·점검 (§3) | `theses/*.yaml` |
| 5 | 발간 2~3일 전 | 데이터 수집 | `python -m anvil_hammer fetch --asof YYYY-MM-DD` |
| 6 | 〃 | 전체 실행 (4·6·9·12월호는 자동 전면 재심사) | `python -m anvil_hammer run --asof YYYY-MM-DD` |
| 7 | 〃 | 산출물 점검 (§1.3) | `output/YYYY-MM/` |
| 8 | 정성·가설 수정 후 | 반영해 다시 실행 (raw 재사용, 네트워크 없음). 문구·레이아웃만 바뀌었다면 PDF 만 | `python -m anvil_hammer run --asof YYYY-MM-DD` / `render --asof YYYY-MM-DD` |
| 9 | 발간일 | `report.pdf` 와 `tables/`·`snapshot.json` 보관 (§6) | 보관 위치 |

`run` 은 같은 `asof` 면 raw 를 먼저 읽어 **네트워크 없이 같은 결과**를 낸다 (재현성). 값을 새로 받으려면 §5.7 캐시 초기화를 본다.

### 1.3 산출물 점검 체크 (매월)

`output/YYYY-MM/snapshot.json` 의 `artifacts.fetch` 와 PDF 를 열어 확인한다.

- [ ] 종료 코드 0 (`echo $?`). 3(미구현 단계)·4(데이터/자격 증명)이면 §5.
- [ ] `artifacts.fetch` 에서 각 데이터셋 상태 `ok`·행 수가 전월과 비슷하다. "—"(결측) 지표 목록을 전월과 비교한다.
- [ ] PDF 쪽수·차트 한글(깨짐 없음), 표지 기준일·호 표기.
- [ ] 국면(Risk-On/Neutral/Risk-Off)과 현금 목표 — 직전 호와 달라졌다면 사유가 보고서에 설명되어 있다.
- [ ] 변경 내역 표(`portfolio_diff.csv`): 신규 편입·제외 사유가 이해된다.
- [ ] 해외 기초자산 ETF 괴리율 통과 수 (`instrument_candidates.csv` 의 `underlying_market == 해외`, 통과 여부) — 0개이면 §5.8.
- [ ] 정성 검토 미완료 종목은 비중 감액 표시가 붙어 있다 (제외가 아님).
- [ ] 문구: 매수·매도 지시 표현 없음, 하단 고지문 존재.

## 2. 정성 체크리스트 작성 흐름 (모루, §4.6)

2026-12-03 부터 판정은 **사용자 → LLM** 순서다 ([ADR-0009](adr/0009-llm-qualitative-judge.md)). 사용자 파일이 있으면 항상 그 값이 이기고,
빈 칸만 LLM(Claude API)이 사업보고서 원문을 읽고 채운다. 키(`ANTHROPIC_API_KEY` 또는 `CLAUDE_API_KEY`)가 없으면 아래 수동 흐름 그대로다.

```mermaid
flowchart LR
  P[PDF 후보 표] --> U{"qualitative/{ticker}.yaml<br/>완료?"}
  U -- 예 --> D["상태 '완료' (감액 없음)"]
  U -- 아니오 --> L["LLM 판정<br/>(원문 인용, 캐시)"]
  L --> C{"모든 칸 판정?"}
  C -- 예 --> M["'LLM 판정(사람 미검토)'<br/>비중 25% 감액"]
  C -- 아니오 --> N["'정성 검토 미완료'<br/>비중 50% 감액"]
  M --> V["§9 'LLM 판정 확인 권장'<br/>qualitative_llm/{ticker}.yaml 검토"]
  V -- 동의 --> T
  N --> T["qualitative/{ticker}.yaml 로 복사·수정"]
  T --> W["판정 필드 확인·기입"]
  W --> R["run 재실행"]
  R --> S{"sell_triggers 발동?"}
  S -- 예 --> X["후보에서 제외 (정성 매도 조건)"]
  S -- 아니오 --> K["정성 '완료' → 원점수 비중 유지"]
```

1. 이번 호 후보(관문 통과) 표에서 검토할 종목을 고른다.
2. `qualitative/_template.yaml` 을 `qualitative/{6자리 종목코드}.yaml` 로 복사하고 `ticker` 를 채운다.
3. 필드: 능력범위(3문장 설명 가능?), 사업 요약, 해자 유형·10년 지속성, 가격결정력, 경영진 솔직성, 자본배분, 지배구조 위험,
   `sell_triggers`(미리 적어 두는 매도 조건), `reviewed_at`(검토일).
4. **검토 완료 기준**: `reviewed_at` 이 채워지고 판정 필드가 비어 있지 않다 → 상태 "완료". 미완료는 `unreviewed_qualitative_haircut`
   (기본 50%) 만큼 비중이 줄지만 후보에서 빠지지는 않는다.
5. 파일에는 개인 판단이 담긴다. 저장소 공개 범위를 확인하고, 필요하면 `qualitative/` 를 별도 보관한다.
6. 분기 재심사 호(4·6·9·12월)에는 `reviewed_at` 이 오래된 파일부터 갱신한다.

### 2.1 LLM 판정 확인 (선택, 키가 있을 때)

1. 보고서 §9 "LLM 판정 확인 권장" 표에서 비중이 큰 종목부터 `output/YYYY-MM/qualitative_llm/{ticker}.yaml` 을 연다.
   판정마다 근거(rationale)와 원문 인용이 주석으로 붙어 있다. 인용 확인에 실패한 칸은 null(판단 불가)이다.
2. 동의하면 파일을 `qualitative/{ticker}.yaml` 로 복사하고(필요하면 고쳐서) 다시 실행 → 상태 "완료", 감액 해제.
3. 주석의 "제안" 매도 조건은 기록되지 않은 제안이다. `qualitative/` 의 `sell_triggers` 에 옮겨 적으면 **발동으로 보아 배분에서 빠지므로**
   (ADR-0005) 실제로 조건이 충족됐을 때만 옮긴다.
4. 판정은 `data/cache/qualitative_llm/` 에 저장돼 같은 사업보고서·같은 이후 공시면 다시 부르지 않는다(결정성). 이 캐시도
   `scripts/archive.sh push` 로 보관한다. 판정을 새로 받고 싶으면 그 종목 폴더만 지운다.
5. 비용·실패: snapshot 의 `artifacts.anvil.llm_judge` — `est_cost_usd`(판정 기록 기준 추정), `failures`(종목별 사유), `downgraded`(인용 강등 수).
   키 없음·SDK 미설치(`pip install -e ".[llm]"`)·DART 한도·거절은 종목별로 기록되고 보고서는 사용자 판정만으로 나온다.
   끄려면 `config/settings.yaml` 의 `llm_judge.enabled: false`.

## 3. 가설 카드 작성 흐름 (망치, §5.5)

1. `theses/H-EXAMPLE.yaml` 을 복사해 새 id(`H-YYYY-MM-NN`)로 저장한다. 초안은 `status: draft`(사이징·비중에서 제외).
2. 필수: `hypothesis`, `evidence`(근거 지표), `falsification`(반증 조건 — metric·rule), `entry_ref`·`target`·`stop`
   (롱은 `stop < entry_ref < target`, 숏은 반대), `conviction`(1~3), `max_holding_weeks`, `theme`, `instrument_candidates`.
   설정 검증(pydantic)이 형식 오류를 종료 코드 2로 알려 준다.
3. 파이프라인이 불균형(|Z|≥2) 지표로 만든 **자동 초안**은 `output/YYYY-MM/hammer/drafts/` 에 쌓인다. 마음에 들면 `theses/` 로 옮겨 다듬는다.
4. 확신이 서면 `status: active` — 이때부터 사이징에 들어가고 수단 후보(ETF/ETN)가 표시된다. 수단은 종목코드가 아니라
   `config/instruments.yaml` 키워드·선정 규칙으로 고른다.
5. 매월: `review_log` 에 점검 기록을 남기고 반증 조건·손절선 도달 여부를 확인한다. 끝난 가설은 `status: closed`.
6. 보유 내역 연결: `holdings.csv` 의 `thesis_id` 열 ([`holdings.md`](holdings.md)).

### 3.1 LLM 가설 확인 (선택, 키가 있을 때 — [ADR-0010](adr/0010-llm-hammer-theses.md))

2026-12-03 부터 사용자 카드가 없는 테마는 LLM 이 웹 검색 조사 → 판정으로 가설을 열고·유지하고·닫는다(사용자 카드와 같은 사이징 규칙).

1. 보고서 §9 "LLM 가설 확인 권장" 표와 §3 카드(근거·출처)를 본다. 조사 메모는 `output/YYYY-MM/hammer/llm/research.md`,
   판정 원문·버린 가설 사유는 `hammer/llm/decision.json`.
2. 동의하면 `hammer/llm/theses/L-*.yaml` 을 `theses/` 로 복사하고 id 를 `H-YYYY-MM-NN` 으로 바꾼다 → 사용자 카드가 되고,
   그 테마의 LLM 가설은 다음 실행에서 "사용자 카드 우선"으로 닫힌다. 동의하지 않으면 같은 테마에 사용자 카드(`status: active`, 비중 0 을 원하면 `conviction: 0`)를 두면 된다.
3. LLM 가설의 목표·손절·반증 조건은 열린 뒤 바뀌지 않는다. 반증·손절·기간 초과·목표 도달이면 코드가 자동 종료한다.
4. 장부(`data/cache/hammer_llm/ledger/`)와 응답 캐시(`data/cache/hammer_llm/{asof}/`)는 다음 호가 이어 읽으므로 반드시
   `scripts/archive.sh push` 로 보관한다. 장부를 잃으면 열린 LLM 가설이 끊긴다(다음 호에 새로 판정).
5. 비용·실패: snapshot 의 `artifacts.hammer.hammer_llm` — `est_cost_usd`, `web_searches`, `failure`. 키가 없으면 직전 장부만 이어 쓴다.
   끄려면 `config/settings.yaml` 의 `hammer_llm.enabled: false`(사용자 카드만), 웹 검색만 끄려면 `web_search: false`.

## 4. 수시 점검 플래시

```bash
python -m anvil_hammer run --asof YYYY-MM-DD --flash
```

사용 조건 (§8.3, 정규 호가 아닌 1쪽짜리 가설 점검): 활성 가설의 **반증 조건이 충족**됐거나 **가격 손절선에 도달**했을 때
사용자가 수동으로 실행한다. 매크로 지표만 새로 받아(실패하면 기존 캐시로 계속) 활성 가설을 점검하고
`output/YYYY-MM/flash_YYYYMMDD.pdf` 1쪽을 만든다. 정규 호 산출물(`snapshot.json`·`tables/`·`report.pdf`)은 건드리지 않는다
(작업 폴더 `flash_YYYYMMDD/` 분리). 정규 호를 대체하지 않으며, 플래시도 "조건 충족 여부" 표현만 쓴다.

## 5. 장애 대응

일반 원칙: 원천 하나가 실패해도 `FallbackChain` 이 다음 원천으로 넘어가고, 전부 실패하면 해당 데이터셋만 보고서에 "—" 로 표시된다
(`fetch` 단계는 `DataUnavailable` 로 중단하지 않는다). 상태는 `snapshot.json` 의 `artifacts.fetch` 에 남는다.
**키·URL 은 로그에서 마스킹**되지만, 로그를 공유하기 전에 한 번 더 확인한다.

### 5.1 원천별 증상과 대체 경로

| 원천 | 증상 | 확인 방법 | 대체·조치 |
|---|---|---|---|
| KRX Open API (`KRX_API_KEY`) | 종료 코드 4, `MissingCredentialError`, 401/403, 응답 비어 있음 | `artifacts.fetch` 의 `prices`·`listings`·`etp_master` 상태와 메모. 서비스별 이용신청 승인 여부 (§5.2) | 대체: FDR 캐시 → pykrx (`fetch.priority` 로 순서 변경). ETF 마스터는 네이버 ETF 목록(asof 가 7일 이내일 때만) |
| KRX 로그인 (`KRX_ID`/`KRX_PW`, pykrx) | 외국인·개인 순매수, KOSPI PER/PBR 4개 지표 결측, 국면 coverage 하락 | `fetch` 메모 "pykrx 빈 응답", 국면 구성요소 표의 결측 | 자격 증명 확인. 없으면 해당 지표는 "—" 이고 국면은 나머지 지표로 판정 |
| OpenDART (`DART_API_KEY`) | `DartFatal`: 상태 `010/011/012/901`(키·권한) 또는 `020`(한도 초과) | 메모의 상태 코드. 재무·공시 행 수 급감 | 키 확인(§5.3 한도). 한도면 **다음 날** 같은 명령 재실행 — raw 캐시로 이어 받음. 그 사이 직전 캐시(`data/cache/fundamentals/`)가 쓰임 |
| ECOS (`ECOS_API_KEY`) | `INFO-100` 인증키 오류(원천 전체 실패), `INFO-200` 자료 없음(그 지표만 결측) | 매크로 결측 지표 목록 | 키 재발급. 일부 지표는 `hammer_rules.yaml` 의 `series:` 로 통계표 코드 덮어쓰기 |
| FRED (`FRED_API_KEY`) | 키 없음/오류 | 매크로 provenance 에 `fred` 대신 `fred_csv` | 키 없으면 공개 CSV 로 대체(현재 값, **빈티지 아님** → 재현성 약함) |
| FreeSIS (신용융자잔고·투자자예탁금) | 접속 불가 | — (2026-12-01 지표에서 제외) | 다시 쓰려면 지표를 `source: manual` 로 추가하고 `data/manual/*.csv` 배치 |
| 관세청(unipass) | 접속 불가 | — | 수출은 ECOS 로 대체 (이미 기본) |
| FDR 캐시 (GitHub raw) | 404 (약 1년치 일자별 파일만 있음) | `fetch` 메모 "업종 … 결측" | 업종 결측은 P2 가 재무제표 구조·회사명 규칙으로 금융업 판정 |
| 네트워크 전체 | 타임아웃 반복 | `HttpClient` 재시도 로그(지수 백오프 1·2·4초) | 잠시 후 재실행. 같은 `asof` 는 받은 raw 부터 이어짐 |

### 5.2 KRX 이용신청 만료

- 증상: 특정 서비스(예: `idx/drvprod_dd_trd` 파생상품지수=VKOSPI, ETF/ETN 일별매매)만 401/403, 나머지는 정상.
  인증키가 있어도 **서비스별 이용신청이 승인·유효**해야 한다.
- 확인: openapi.krx.co.kr 로그인 → 「마이페이지 > API 이용현황」에서 서비스별 승인·만료일 확인.
- 조치: 재신청(승인 대기 있음 — **발간 일정 전에 여유 있게**). 승인 전에는 VKOSPI 가 결측 → 국면에서 해당 지표만 빠지고,
  ETF 마스터는 네이버 목록 대체(7일 이내만)로 제한된다. 만료일은 연간 점검(§6)에 적어 둔다.

### 5.3 DART 일 한도

- 일 한도 **20,000회**. 정기 호의 `fetch` 는 한도 안이지만, 첫 실행과 **`backtest --prepare` 는 한도를 넘는다**.
- 증상: 상태 `020`. 코드는 즉시 중단(나머지도 실패하므로)하고 그 날 받은 raw 는 보존한다.
- 조치: 다음 날(한도는 자정 갱신) 같은 명령을 다시 실행. 재무 요청은 `fetch.http.workers`(기본 4)·`min_interval_sec.dart`(0.1) 로 조절.
  같은 날 정기 호와 백테스트 준비를 겹치지 않는다.

### 5.4 폰트 누락

- 증상: `render`/`run` 이 "한글 글리프 없음" 오류로 **실패**한다 (두부 문자 PDF 를 만들지 않도록 의도된 동작).
- 조치: `apt-get install -y fonts-noto-cjk` (필요하면 `libharfbuzz-subset0`) 또는 Noto Sans KR 을 `templates/fonts/` 에 둔다 →
  `fc-cache -f`. `scripts/cloud_setup.sh` 가 이를 설치한다. 확인: `fc-list :lang=ko`.
- 폰트·WeasyPrint·harfbuzz 버전이 바뀌면 PDF 바이트가 달라질 수 있다 (같은 환경에서는 같은 바이트).

### 5.5 WeasyPrint 시스템 라이브러리

- 증상: `OSError: cannot load library 'libpango-1.0-0'` 등. 조치: `apt-get install -y libpango-1.0-0 libpangoft2-1.0-0`.

### 5.6 종료 코드별 첫 확인

| 코드 | 뜻 | 먼저 볼 것 |
|---|---|---|
| 2 | 설정/인자 오류 | YAML 오타·형식(pydantic 메시지에 키 이름이 나온다), `--asof` 형식 |
| 3 | 미구현 단계에서 중단 | 현재는 모든 단계가 구현되어 있어 나오면 안 된다 — 나오면 버그 |
| 4 | 데이터/자격 증명 오류 | 환경변수 6개, `artifacts.fetch` 상태, §5.1 |

### 5.7 캐시 초기화

| 하고 싶은 일 | 방법 |
|---|---|
| 같은 `asof` 를 **새로 받기** | `rm -r data/raw/*/YYYYMMDD data/cache/*/YYYYMMDD.parquet` 후 `fetch` (raw 를 지우지 않으면 raw 를 재사용한다) |
| 한 원천만 새로 받기 | `rm -r data/raw/{원천}/YYYYMMDD` (캐시 parquet 은 덮어써진다) |
| 이력형 데이터셋(fundamentals·corp_actions·disclosures·macro) 병합 이력 초기화 | `data/cache/{데이터셋}/` 비우기 — 직전 캐시와의 병합·정정본 이력이 사라지니 **백업 후** |
| 직전 호 비교(diff) 초기화 | `output/{직전 월}/snapshot.json` 의 `artifacts.portfolio` 가 입력이다. 지우면 "최초 구성"으로 계산 |

`data/` 와 `output/` 은 git 에서 제외된다. 지우기 전에 `output/` 의 발간본을 §6.2 위치에 보관했는지 확인한다.

### 5.8 해외 기초자산 ETF 괴리율 통과 수가 0 일 때

기준값(국내 1% / 해외 2%)은 사용자 결정이므로 바꾸지 않는다. 먼저 판정이 맞는지 본다:
`output/YYYY-MM/tables/instrument_candidates.csv` 에서 `underlying_market`, `tracking_gap`, `tracking_gap_limit`, 탈락 사유를 확인한다
(해외 지수명이 `overseas_keywords` 에 없으면 국내(1%)로 판정된다 → 키워드 추가). 시차가 큰 날(미국 휴장·급변)에는 정당하게 탈락할 수 있다.
배경: [ADR-0008 §A3](adr/0008-p7-operations.md).

## 6. 보관 위치와 연간 점검

### 6.1 연간 점검 (매년 1월호 준비 때)

| 항목 | 위치 | 확인 |
|---|---|---|
| 증권거래세율·ETF 분배금 과세·ETN 과세 | `config/tax.yaml` (`verified_at`) | 법령·세율 확인 후 갱신, `verified_at` 기입. 보고서는 세무 판단을 하지 않는다 |
| 레버리지 ETP 진입·교육 요건 | `docs/hammer.md`, `config/hammer_rules.yaml` | 금융당국 요건(기본예탁금·사전교육) 변경 여부 확인 후 보고서 안내 문구 점검 |
| 금통위·FOMC 일정, 공시 마감일 | `config/settings.yaml` → `calendar.bok_mpc`, `fomc`, `disclosure_deadlines` | 한국은행·연준 공표 일정을 `YYYY-MM-DD` 로 입력 (현재 빈 목록) |
| KRX Open API 서비스 이용신청 만료일 | openapi.krx.co.kr | §5.2 |
| API 키 유효기간 | DART·ECOS·FRED·KRX | 재발급 후 환경변수 갱신 |
| 시스템 패키지·파이썬 의존성 | `scripts/cloud_setup.sh`, `pyproject.toml` | 업데이트 뒤 `pytest` 통과, PDF 레이아웃 확인 |
| 수수료율·위험 선호 | `config/settings.yaml` (`costs.commission`, `risk_preset`) | 증권사 수수료 변경 반영 |

### 6.2 산출물 보관 — 비공개 저장소 `anvil-hammer-archive` (2026-12-01 사용자 결정)

- `output/YYYY-MM/` 의 `report.pdf`, `snapshot.json`, `tables/*.csv`, `charts/` 는 **공개 저장소 PR 이 아니라 비공개 보관 저장소**에 둔다
  (개인 보유·정성 판단이 섞일 수 있고, `snapshot.json` 은 다음 호 diff 의 입력이므로 잃으면 안 된다).
- 클라우드 컨테이너는 세션이 끝나면 사라진다. `data/cache`(매크로 Z 창·재무 정정 이력, 백테스트 진행 기록 `backtest_prepare_done.json`)도
  함께 보관해야 다음 호·다음 날 이어 갈 수 있다. `data/raw`(원천 응답, 수백 MB)는 보관하지 않는다 — 같은 기준일 재수집이 필요하면 다시 받는다.
- 보관 저장소는 이 저장소 폴더 옆(`../anvil-hammer-archive`, 또는 `ANVIL_ARCHIVE_DIR`)에 clone 하고 `scripts/archive.sh` 로 동기화한다:

```bash
bash scripts/archive.sh pull                       # 실행 전: 보관본 → data/cache·output (있는 파일은 덮어쓰지 않음)
bash scripts/archive.sh push "2027-01호 (asof 2026-12-30)"   # 실행 후: data/cache·output → 보관본 커밋·푸시
```

| 보관 저장소 경로 | 작업 폴더 | 내용 |
|---|---|---|
| `cache/` | `data/cache/` | 데이터셋별 날짜 parquet, `backtest_prepare_done.json` |
| `output/YYYY-MM/` | `output/YYYY-MM/` | 발간본 (PDF·snapshot·표·차트·정성 초안) |
| `output/validation/` | `output/validation/` | 백테스트 산출물 (보고서 부록 B) |

## 7. 월간 정기 실행

> **설정됨 (2026-12-01, 사용자 결정)**: 클라우드 예약 작업 "Anvil & Hammer 월간 정기 실행" — `CRON_TZ=Asia/Seoul 42 8 2 * *`
> (매월 2일 08:42, 정시 몰림을 피해 09:00 에서 18분 앞당김). 실행마다 새 세션을 만들고 푸시 알림을 보낸다. 보관은 §6.2 비공개 저장소.
> 실행 절차는 아래 초안을 구체화한 것이다: 저장소·보관본 준비 → 환경변수 확인 → `archive.sh pull` → 이미 발간된 호면 건너뜀 →
> `fetch`(2시간 제한에 끊기면 재실행으로 이어받기) → `run` → 점검(결정성·KRX_ID 미노출·문구) → `archive.sh push` → PDF·요약 알림.
> 일시적 실패는 다음 날 1회만 재시도하고, 메인 저장소에는 커밋·PR 을 만들지 않는다. 일정·내용을 바꾸려면 claude.ai 의 예약 작업 화면에서 고친다.

아래 표는 설정 전 제안 기록이다 (일정은 사용자 결정으로 매월 2일 1회가 됐다 — 2일이 주말·공휴일이어도 전월 자료는 이미 나와 있으므로 문제없다).

| 항목 | 제안 |
|---|---|
| 일정 (cron, `CRON_TZ=Asia/Seoul`) | 매월 첫 영업일을 cron 만으로 알 수 없으므로 매월 **2·3·4일 09:00** 에 시도하고, 이미 이번 달 산출물(`output/YYYY-MM/report.pdf`)이 있으면 건너뛴다: `CRON_TZ=Asia/Seoul 0 9 2-4 * *`. 09시인 이유: KRX 당일 자료는 다음 날 08시 이후 제공 |
| 기준일 계산 | 전월 마지막 거래일 — 직접 계산하지 말고 `utils.dates` 의 거래일 규칙을 쓰거나, 휴장일 목록을 확인해 `--asof` 로 넘긴다 |
| 실행 내용 | ① 환경변수 6개 확인 → ② `fetch --asof …` → ③ `run --asof …` (4·6·9·12월호는 자동 전면 재심사) |
| 정성·가설 | 사용자 입력은 자동화하지 않는다 — 사용자가 §2·§3 을 발간 전 갱신. 키가 있으면 빈칸은 LLM 이 채운다(정성 ADR-0009, 가설 ADR-0010). 실행 후 `data/cache` 를 보관 저장소로 push 해야 다음 호가 LLM 가설 장부를 이어 읽는다 |
| 실패 시 알림 | 종료 코드 ≠ 0 이면 사용자에게 알림(푸시·이메일)과 `artifacts.fetch` 요약(키·URL 제외)을 보낸다. 2회 연속 실패하면 재시도를 멈춘다 |
| 산출물 보관 | PR 을 만들지 않는다. §6.2 보관 위치로 `output/YYYY-MM/` 복사 (또는 사용자가 내려받을 수 있게 세션에 남기고 알림) |
| DART 한도 | 정기 호는 한도 안이라 문제없다. 백테스트(`--prepare`)는 정기 실행에 넣지 않는다 |
| 플래시 | 자동 예약하지 않는다 — 사용자가 반증·손절 도달을 보고 수동 실행 |

예약 작업의 프롬프트 초안:

```
Anvil & Hammer 월간 정기 실행. docs/runbook.md §1 절차대로: 환경변수 6개 존재 확인(값 출력 금지) →
fetch → run (asof = 전월 마지막 거래일). 종료 코드가 0 이 아니면 원인(artifacts.fetch 요약, 키·URL 제외)을
알리고 중단. 성공하면 output/YYYY-MM 요약(쪽수, 국면, 모루 종목 수, 결측 지표)을 알린다. PR 은 만들지 않는다.
```
