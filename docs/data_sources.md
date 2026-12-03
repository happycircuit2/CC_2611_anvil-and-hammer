# 데이터 원천과 API 키

| 원천 | 용도 | 환경변수 | 키 전달 방식 | 발급 |
|---|---|---|---|---|
| OpenDART | 재무제표·공시(접수일), 배당·자사주·밸류업 공시 | `DART_API_KEY` | 쿼리 `crtfc_key` | opendart.fss.or.kr → 인증키 신청 |
| 한국은행 ECOS | 기준금리, 국고채, 환율, 경상수지, 외환보유고, 수출, 가계신용, M2, CPI | `ECOS_API_KEY` | URL 경로 | ecos.bok.or.kr/api → 인증키 신청 |
| FRED | 미 금리, 달러지수, CPI, WTI, 구리 | `FRED_API_KEY` | 쿼리 `api_key` | fred.stlouisfed.org → My Account → API Keys |
| KRX Open API | 종목·시세·시가총액, ETF/ETN 일별 정보, 지수 | `KRX_API_KEY` | 헤더 `AUTH_KEY` | openapi.krx.co.kr → 인증키 발급 후 **서비스별 이용신청** |
| Anthropic Claude API | (선택) 모루 정성 판정·망치 가설(웹 검색 도구 포함) — 원천 데이터가 아니라 판정 도구 (ADR-0009·0010) | `ANTHROPIC_API_KEY` (또는 `CLAUDE_API_KEY`) | SDK (`.[llm]`) | console.anthropic.com → API Keys |
| FDR KRX 캐시 | KRX 대체 (일자별 시세·종목 설명) | — | — | 키 불필요 |
| pykrx | KRX 대체, 투자자별 매매·지수 PER/PBR | (`KRX_ID`/`KRX_PW`, pykrx 가 직접 읽음) | — | `pip install -e .[sources]` |
| FinanceDataReader | KOSPI 지수 이력 대체 | — | — | `pip install -e .[sources]` |
| 네이버 금융 ETF 목록 | ETF 마스터 대체 (현재 시점 스냅샷) | — | — | 키 불필요 |
| 수동 CSV (`data/manual/`) | (현재 없음) — 신용융자잔고·투자자예탁금(FreeSIS)은 2026-12-01 사용자 결정으로 제외 | — | — | 필요하면 지표를 `source: manual` 로 추가하고 CSV 배치 (`data/manual/README.md`) |

## 등록 방법

- **클라우드 세션**: 세션 상단 환경 메뉴 → 환경 편집 → *Environment variables* 에 위 이름으로 등록 → 새 세션부터 적용.
- **로컬**: `.env.example` 를 `.env` 로 복사해 채우고 셸에서 불러온다. `.env` 는 git 에서 제외된다.
- DART·ECOS·FRED 는 키를 URL 에 싣는다. 코드는 `data/http.py` 의 `redact()` 로 예외·로그를 가리고
  (`crtfc_key=`/`api_key=`/`AUTH_KEY` 패턴, ECOS 경로, 환경변수의 키 값 자체), requests 예외는 원문을 연결하지 않고
  예외 종류만 남긴다. CLI 는 루트 로거 핸들러에 `RedactingFilter` 를 붙인다. raw 파일 이름은 논리적 이름만 쓴다.

## 데이터셋 → 원천 우선순위 (`data/registry.py`)

| 데이터셋 | 1순위 | 대체 | 비고 |
|---|---|---|---|
| `listings` (추가 스키마) | KRX Open API 종목기본정보 | FDR 캐시 (desc+krx) | Open API 에는 **업종이 없음** → 같은 거래일 FDR desc 로 industry 보강 (아래) |
| `prices` | KRX Open API 일별매매정보 | FDR 캐시 → pykrx | 최근 20거래일 + asof−k년 기준점(k=1..5) |
| `etp_master` | KRX Open API ETF·ETN 일별매매정보 | 네이버 ETF 목록 (asof 가 7일 이내일 때만) | 총보수·ETN 만기 미제공 → 결측 |
| `fundamentals` | OpenDART `fnlttSinglAcntAll` | 직전 캐시 | 정정본은 캐시 병합으로 누적 |
| `corp_actions` | OpenDART 공시검색 + 상세 | 직전 캐시 | |
| `disclosures` (추가 스키마) | OpenDART 공시검색 | 직전 캐시 | 밸류업(`value_up`) 공시 여부 |
| `macro` | 지표 그룹별 체인 (아래) | | |

`settings.yaml` 의 `fetch.priority.{데이터셋}` 로 순서를 바꾸거나 원천을 뺄 수 있다(알 수 없는 이름은 설정 오류, 종료 코드 2).

## 엔드포인트 (확정)

### KRX Open API — `https://data-dbg.krx.co.kr/svc/apis/{경로}?basDd=YYYYMMDD`, 헤더 `AUTH_KEY`

openapi.krx.co.kr 「개발 명세서」 페이지에 내장된 서비스 정의(출력 블록 `OutBlock_1`)로 필드를 확인했다(2026-11-30).
응답의 숫자는 문자열, 값 없음은 `"-"`. **당일 자료는 다음 날 08시 이후 제공**(명세서 SQL 조건) → asof 당일이 비면 직전 거래일을 쓰고 메모를 남긴다.

| 경로 | 용도 | 주요 출력 필드 |
|---|---|---|
| `sto/stk_bydd_trd`, `sto/ksq_bydd_trd` | 유가·코스닥 일별매매 | BAS_DD, ISU_CD(6자리), ISU_NM, MKT_NM, SECT_TP_NM(소속부), TDD_CLSPRC, TDD_OPNPRC, ACC_TRDVOL, ACC_TRDVAL, MKTCAP, LIST_SHRS |
| `sto/stk_isu_base_info`, `sto/ksq_isu_base_info` | 종목기본정보 | ISU_CD(표준), ISU_SRT_CD, ISU_ABBRV, LIST_DD, MKT_TP_NM, SECUGRP_NM, SECT_TP_NM, KIND_STKCERT_TP_NM |
| `etp/etf_bydd_trd` | ETF 일별 | NAV, INVSTASST_NETASST_TOTAMT(순자산총액), IDX_IND_NM(기초지수) |
| `etp/etn_bydd_trd` | ETN 일별 | PER1SECU_INDIC_VAL(지표가치), INDIC_VAL_AMT, IDX_IND_NM |
| `idx/kospi_dd_trd` | KOSPI 시리즈 지수 | IDX_NM(`코스피`), CLSPRC_IDX |
| `idx/drvprod_dd_trd` | 파생상품지수 | `코스피 200 변동성지수` = VKOSPI (별도 이용신청 필요 — 승인됨, 2026-11-30 실호출 확인) |

Open API 에 **없는 것**: 업종, 투자자별 매매(외국인·개인), 지수 PER/PBR, 투자경고·위험 종목. 관리종목·투자주의환기·SPAC 은 소속부(SECT_TP_NM)로, 거래정지는 기준일 거래량 0 으로 추정한다.

**업종 보강**: `KrxOpenApiListings` 는 종목기본정보를 받은 거래일(asof 이전 마지막 거래일)과 **같은 날짜**의 FDR 캐시
`desc/YYYY-MM-DD.csv` 를 읽어 `Industry` 열을 단축코드로 붙인다(`FdrCache.csv("desc", d, asof)` 재사용 → raw 는
`data/raw/fdr_cache/{asof}/desc_{d}.csv`, 재실행은 raw 로 네트워크 없이 같은 결과).
- 성공: 메모 `업종(industry)은 FDR 캐시 desc(YYYY-MM-DD) Industry 열로 보강 (채운 수/전체 종목)`. desc 에 없는 코드(주로 우선주)와
  빈 칸은 결측으로 남는다. desc 에만 있는 코드는 행을 만들지 않는다.
- 실패: FDR 접속 실패·파일 없음(404)·형식 오류 어느 경우에도 **KRX 원천은 실패하지 않는다** — industry 는 결측,
  메모 `업종(industry)은 KRX Open API 에 없음 — FDR 캐시 desc(…) 접근 실패/파일 없음/형식 오류 → 결측`.
  이때 P2 는 업종 대신 재무제표 구조·회사명 규칙으로 금융업을 가른다.
  실패한 응답(접속 실패, 최근 3일 이내 날짜의 404)은 raw 에 저장하지 않으므로, 같은 asof 재실행은 FDR 을 다시 시도해
  업종이 채워질 수 있다.

### OpenDART — `https://opendart.fss.or.kr/api/...?crtfc_key=`

| API | 용도 |
|---|---|
| `corpCode.xml` | 고유번호 ZIP(약 3.6MB). 컨테이너에서 약 4분 걸려 raw 캐시를 먼저 본다 |
| `fnlttSinglAcntAll.json` (`fs_div=CFS`, 없으면 `OFS`) | 전체 재무제표. 사업보고서는 당기·전기·전전기 → **3년 간격 호출**로 6년 확보. 과거 보고서가 비면(금융업은 FY2023 보고서부터 응답) 한 해 뒤 보고서로 대신 (P2) |
| `list.json` (`pblntf_ty=B`, `I`) | 주요사항보고·거래소공시 검색 (corp_code 없이 월 단위 창) |
| `tsstkAqDecsn.json` | 자기주식 취득 결정 (주식수·금액) |
| `piicDecsn.json` | 유상증자 결정 (신주 수·자금조달액) |
| `document.xml?rcept_no=` | 공시서류원본파일 ZIP — 사업보고서 본문 XML(`SECTION-1/2/3`·`TITLE`)에서 7개 장만 텍스트로 바꿔 LLM 정성 판정 입력으로 (`data/dart_document.py`, ADR-0009). 판정 대상 종목당 1회, raw `document_{접수번호}.zip`, 판정 캐시가 맞으면 받지 않는다 |

- `rcept_no` 앞 8자리 = 접수일(`rcept_dt`). 비교기 값도 그 보고서 접수일로 행을 만든다.
- 상태 `013`(자료 없음)은 정상, `010/011/012/020/901` 은 즉시 중단(`DartFatal`).
- 계정 매핑은 IFRS·DART 표준계정 id 우선, `-표준계정코드 미사용-` 행은 계정명으로 보조(`dart.FIELD_RULES`).
  `total_debt` = 차입금·사채 합(리스부채 제외), `interest_expense` 는 이자비용이 없으면 현금흐름표 "이자의 지급"
  (`interest_expense_src = cf_paid`). 감가상각비는 현금흐름표에 따로 없는 회사가 많아 결측이 흔하다.
  `shares_out` 은 재무제표에 없어 결측 → `prices.shares`(KRX 상장주식수) 사용.
- 소유주지분 태그(`EquityAttributableToOwnersOfParent`)가 자본금과 같은 값이면 '납입자본' 행에 잘못 붙은 태그로 보고
  자본총계를 쓴다 (P2 실데이터 검증에서 발견).
- 흐름 값은 연초 누적(YTD, `flow_basis = ytd`).
- 공시 분류(`dart.CATEGORY_RULES`): 자기주식취득결정→buyback, 자기주식취득신탁계약체결결정→buyback,
  주식소각결정→cancel, 유상증자결정→issue, 무상증자결정·주식분할결정→split, 현금ㆍ현물배당결정→dividend,
  기업가치제고계획→value_up(공시만). `[기재정정]` 등 정정공시는 corp_actions 에서 제외, disclosures 에는 `is_amendment` 로 남김.

### ECOS — `https://ecos.bok.or.kr/api/StatisticSearch/{KEY}/json/kr/{시작}/{끝}/{통계표}/{주기}/{시작시점}/{종료시점}/{항목}`

`StatisticTableList`·`StatisticItemList` 로 2026-11-30 확정, 12개 지표 모두 실제 호출로 확인.

| 지표 id | 통계표 | 주기 | 항목 | 변환 | 단위 |
|---|---|---|---|---|---|
| `bok_base_rate` | 722Y001 한국은행 기준금리 및 여수신금리 | D | 0101000 | 수준 | % |
| `ktb_3y` | 817Y002 시장금리(일별) | D | 010200000 국고채(3년) | 수준 | % |
| `ktb_10y` | 817Y002 시장금리(일별) | D | 010210000 국고채(10년) | 수준 | % |
| `usdkrw` | 731Y001 주요국 통화의 대원화환율 | D | 0000001 원/미국달러(매매기준율) | 수준 | 원 |
| `jpykrw` | 731Y001 | D | 0000002 원/일본엔(100엔) | 수준 | 원 |
| `current_account_12m` | 301Y013 국제수지 | M | 000000 경상수지 | 12개월 합 | 백만달러 |
| `fx_reserves` | 732Y001 외환보유액 | M | 99 합계 | 수준 | 천달러 |
| `exports_yoy` | 901Y092 성질별 수출입 | M | E100 수출금액 합계 | YoY % | |
| `semis_exports_yoy` | 403Y001 수출금액지수 | M | 3091AA 반도체 | YoY % | (금액지수 기준) |
| `kr_cpi_yoy` | 901Y009 소비자물가지수 | M | 0 총지수 | YoY % | |
| `household_credit_yoy` | 151Y001 가계신용(업권별, 분기) | Q | 1000000 가계신용 | YoY % | |
| `m2_yoy` | 161Y006 M2 상품별 구성내역(평잔, 원계열) | M | BBHA00 M2 | YoY % | |

- `hammer_rules.yaml` 의 지표에 `series: "통계표/주기/항목"` 을 적으면 위 표를 덮어쓴다.
- 관세청 수출입(unipass)은 접속 불가 → 수출은 ECOS 로 대체. 반도체 수출은 품목별 금액(달러)이 ECOS 에 없어 **수출금액지수(반도체)** YoY 로 대신한다.
- 응답 `INFO-200`(자료 없음)은 그 지표만 결측, `INFO-100`(인증키 오류)은 원천 전체 실패.

### FRED — `https://api.stlouisfed.org/fred/series/observations?series_id=&api_key=&file_type=json`

| 지표 id | 시리즈 | 주기 | 변환 |
|---|---|---|---|
| `fed_funds` | FEDFUNDS | M | 수준 (%) |
| `dxy` | DTWEXBGS (광의 달러지수) | D | 수준 |
| `copper` | PCOPPUSDM | M | 수준 (USD/t) |
| `us_cpi_yoy` | CPIAUCSL | M | YoY % |
| `wti` | DCOILWTICO | D | 수준 (USD/bbl) |

- `realtime_start = realtime_end = asof` 로 **asof 시점 빈티지**를 받는다(시점 정합성). 결측 값은 `"."`
  (예: 2025-10 CPI 는 미 정부 셧다운으로 결측 → 2026-10 YoY 는 계산하지 않음).
- 키가 없으면 `https://fred.stlouisfed.org/graph/fredgraph.csv?id=..&cosd=..&coed=..`(현재 값, 빈티지 아님)로 대체.

### KRX 계열 매크로 지표 (그룹별 체인)

| 그룹 | 지표 | 1순위 | 대체 |
|---|---|---|---|
| `krx_index` | `kospi`(보조), `kospi_200dma_gap`, `vkospi` | KRX Open API 지수(260거래일) | FDR `DataReader('KS11')` (VKOSPI 없음) |
| `krx_etf` | `leveraged_etf_value_share` | KRX Open API ETF 일별 (레버리지·인버스 거래대금 ÷ 전체 ETF 거래대금 %) | — |
| `krx_flows` | `foreign_net_buy_20d`, `retail_net_buy_concentration` | pykrx (KOSPI, 20일 누적; 개인 순매수 ÷ KOSPI 거래대금 %) | — |
| `krx_valuation` | `kospi_per`, `kospi_pbr` | pykrx `get_index_fundamental('1001')` | — |
| `manual` | (현재 없음 — 2026-12-01 제외) | `data/manual/*.csv` | — |

날짜 규칙: 월·분기 자료는 기간 말일(ECOS `202610`, FRED `2026-10-01` → `2026-10-31`). 발표 시차는 아직 반영하지 않는다(P3 검토).

## 저장·재현성

- raw: `data/raw/{원천}/{asof:%Y%m%d}/{논리적 이름}` — 같은 asof 로 다시 돌리면 **raw 를 먼저 읽어** 네트워크 없이 같은 결과.
  다시 받으려면 그 폴더를 지운다.
- 캐시: `data/cache/{데이터셋}/{asof:%Y%m%d}.parquet`. 이력형(fundamentals·corp_actions·disclosures·macro)은 직전 캐시와
  병합(기본키 같으면 이번 값 우선) → 정정공시 전·후 값이 모두 남고 `point_in_time` 이 asof 별로 고른다.
- 요약은 `snapshot.json` 의 `artifacts.fetch` (원천, provenance, 행 수, 메모, 결측 지표).

## 접근 확인 결과 (2026-11-30, 클라우드 컨테이너)

| 호스트 | 결과 |
|---|---|
| opendart.fss.or.kr | 접속됨 — 키로 실제 호출 확인 (corpCode.xml 은 약 4분 소요) |
| ecos.bok.or.kr | 접속됨 — 키로 12개 지표 실제 호출 확인 |
| api.stlouisfed.org / fred.stlouisfed.org | 접속됨 — API(빈티지)·CSV 모두 확인 |
| data-dbg.krx.co.kr (KRX Open API) | 접속됨 — 키로 실제 호출 확인 (2026-11-27 기준 유가 935·코스닥 1,836·ETF 1,191·ETN 360행, 종목기본정보·KOSPI 지수 포함). 파생상품지수(`idx/drvprod_dd_trd`, VKOSPI)는 서비스별 이용신청이 필요하며 **승인됨(2026-11-30 실호출 확인)** — 미승인이면 401 `Unauthorized API Call` 이고 KOSPI 시리즈는 유지 |
| raw.githubusercontent.com (FDR 캐시) | 접속됨 — 최근 약 1년치 일자별 파일만 있음(2025-12 이전 404) |
| data.krx.co.kr (pykrx) | 접속되나 **로그인 없으면 빈 응답** (pykrx 1.2: `KRX_ID`/`KRX_PW` 필요) |
| finance.naver.com | 접속됨 (ETF 목록) |
| kind.krx.co.kr | 403 — 투자경고·위험 종목 미수집 |
| freesis.kofia.or.kr | **시간 초과** → 수동 CSV 경로 |
| unipass.customs.go.kr (관세청) | **시간 초과** → 수출 통계는 ECOS 로 대체 |
