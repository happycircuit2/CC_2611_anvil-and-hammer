# 데이터 원천과 API 키

| 원천 | 용도 | 환경변수 | 키 전달 방식 | 발급 |
|---|---|---|---|---|
| OpenDART | 재무제표·공시(접수일), 배당·자사주·밸류업 공시 | `DART_API_KEY` | 쿼리 `crtfc_key` | opendart.fss.or.kr → 인증키 신청 |
| 한국은행 ECOS | 기준금리, 국고채, 환율, 경상수지, 외환보유고, 수출, 가계신용, M2, CPI | `ECOS_API_KEY` | URL 경로 | ecos.bok.or.kr/api → 인증키 신청 |
| FRED | 미 금리, 달러지수, CPI, WTI, 구리 | `FRED_API_KEY` | 쿼리 `api_key` | fred.stlouisfed.org → My Account → API Keys |
| KRX Open API | 종목·시세·시가총액, ETF/ETN 일별 정보 | `KRX_API_KEY` | 헤더 `AUTH_KEY` | openapi.krx.co.kr → 인증키 발급 후 서비스별 이용신청 |
| pykrx / FinanceDataReader | KRX 대체 경로 (키 불필요) | — | — | `pip install -e .[sources]` |
| 수동 CSV (`data/manual/`) | 신용융자잔고, 투자자예탁금 (FreeSIS) | — | — | 사용자가 내려받아 배치 |

## 등록 방법

- **클라우드 세션**: 세션 상단 환경 메뉴 → 환경 편집 → *Environment variables* 에 위 이름으로 등록 → 새 세션부터 적용.
- **로컬**: `.env.example` 를 `.env` 로 복사해 채우고 셸에서 불러온다. `.env` 는 git 에서 제외된다.
- DART·ECOS·FRED 는 키를 URL 에 싣기 때문에, 로그·예외·raw 파일명에 URL 을 남길 때 반드시 키를 가린다.

## 접근 확인 결과 (2026-11-30, 클라우드 컨테이너)

| 호스트 | 결과 |
|---|---|
| opendart.fss.or.kr | 접속됨 — 키 없음 응답(`status 010`) |
| ecos.bok.or.kr | 접속됨 |
| api.stlouisfed.org | 접속됨 — 키 없음 응답(400) |
| data-dbg.krx.co.kr (KRX Open API) | 접속됨 — `Unauthorized Key`(401) |
| freesis.kofia.or.kr | **시간 초과** → 수동 CSV 경로로 대체 |
| unipass.customs.go.kr (관세청) | **시간 초과** → 수출 통계는 ECOS 로 대체 |

pykrx·FinanceDataReader 가 키 없이 동작하는지는 아직 확인하지 못했다(P1 에서 확인).
