# 실제 데이터 첫 실행 체크리스트

P0~P6 은 녹화된 응답(오프라인 테스트)과 일부 실호출로 검증했다. **전체 파이프라인을 실데이터로 처음 끝까지 돌리는** 이 절차는 사용자가 직접 수행한다
(이 저장소의 세션은 실데이터로 보고서·백테스트를 만들지 않는다). 이후 반복 운영은 [`runbook.md`](runbook.md).

> 값(키·토큰)은 어디에도 출력하지 않는다. 존재 여부만 확인한다.

```mermaid
flowchart TD
  A["1. 사전 점검<br/>키 6개 · 시스템 · pytest -m network"] --> B["2. fetch"]
  B --> C["3. run (모루 → 망치 → 포트폴리오 → 보고서)"]
  C --> D["4. 결과 검증<br/>행 수 · 결측 · P5 최대주주 · 해외 ETF 괴리율 · PDF"]
  D --> E{"이상 없음?"}
  E -- 예 --> F["5. 백테스트 (이틀 이상)"]
  E -- 아니오 --> G["runbook §5 장애 대응"]
  F --> H["6. 정기 실행 결정<br/>runbook §7"]
```

## 1. 사전 점검

### 1.1 환경 구성

```bash
bash scripts/cloud_setup.sh          # 클라우드/Debian 계열: Pango·HarfBuzz·한글 폰트·pip install (저장소 상위 폴더에서 실행)
# 로컬이면: pip install -e ".[dev,report,sources,llm]"  +  시스템 패키지(README 설치 절)
fc-list :lang=ko | head -n 3         # 한글 폰트 확인
python -m anvil_hammer --version
pytest                               # 오프라인 전체 통과 (약 570+ 개)
ruff check . && ruff format --check .
```

### 1.2 환경변수 6개 — 존재만 확인 (값 출력 금지)

| 변수 | 용도 | 비고 |
|---|---|---|
| `DART_API_KEY` | OpenDART 재무·공시·최대주주 | 일 한도 20,000회 |
| `ECOS_API_KEY` | 한국은행 매크로 12개 지표 | |
| `FRED_API_KEY` | 미국 지표 5개 | 없으면 공개 CSV 로 대체(빈티지 아님) |
| `KRX_API_KEY` | KRX Open API | **서비스별 이용신청 승인** 필요 (파생상품지수 포함) |
| `KRX_ID`, `KRX_PW` | pykrx 로그인 (외국인·개인 수급, KOSPI PER/PBR) | 없으면 4개 지표 결측 |
| `ANTHROPIC_API_KEY` 또는 `CLAUDE_API_KEY` | (선택) 모루 LLM 정성 판정·망치 LLM 가설(웹 검색) (`.[llm]`) | 없으면 사용자 판정·카드만. 사용료 발생 (ADR-0009·0010) |

```bash
python - <<'EOF'
import os
for k in ("DART_API_KEY","ECOS_API_KEY","FRED_API_KEY","KRX_API_KEY","KRX_ID","KRX_PW","ANTHROPIC_API_KEY","CLAUDE_API_KEY"):
    print(f"{k:14s}", "설정됨" if os.environ.get(k) else "없음")   # 값은 출력하지 않는다
EOF
```

### 1.3 네트워크 테스트 (실호출, 키 없는 항목은 건너뜀)

```bash
pytest -m network -v
```

모두 통과하거나 키 없음으로 skip 이어야 한다. 실패하면 [`runbook.md` §5](runbook.md#5-장애-대응) 의 원천별 표를 본다.
이 테스트는 기준일 2026-10-30 으로 소량만 호출한다 (DART 한도를 거의 쓰지 않는다).

### 1.4 데이터·설정 점검

- [ ] `config/tax.yaml` 은 자리표시(null) 상태가 맞다 — 세율을 확인해 직접 입력하기 전까지 보고서는 "거래세 미포함" 이라고 표시한다.
- [ ] `config/settings.yaml` 의 `calendar`(금통위·FOMC·공시 마감) 를 해당 연도로 채웠는지 (비어 있어도 동작).
- [ ] `theses/` 에는 예시 카드(`H-EXAMPLE`, draft) 뿐이어도 된다. 활성 가설이 없으면 망치는 비중 0, 자동 초안만 나온다.

## 2. fetch

```bash
python -m anvil_hammer -v fetch --asof 2026-11-30 2>&1 | tee fetch.log     # 기준일은 전월 마지막 거래일
echo "exit=$?"                                                             # tee 때문에 PIPESTATUS 확인: ${PIPESTATUS[0]}
```

| 항목 | 예상 (2026-11-30 첫 실측 반영) |
|---|---|
| 시간 | 첫 실행 **약 3.5시간** — 실측: DART 재무 2,572종목 × 평균 약 4.9회 ≈ 12,600회를 분당 약 50회로 받았다 (작업자 4개여도 응답 대기가 길다). 클라우드 세션의 백그라운드 명령은 최대 2시간에 끊기므로 **같은 명령을 다시 실행하면 raw 에 저장된 응답은 건너뛰고 이어서 받는다**. 같은 `asof` 재실행은 raw 로 몇 분 |
| KRX Open API | 일별매매·종목기본정보·ETF/ETN·지수 수백 회 이하 |
| OpenDART | 재무 약 (보통주 ≈ 2,500~3,000 종목 × 연간 2회 + 분기 1~2회), 공시 월 단위 창 — **일 한도 20,000회 이내여야 한다**. 초과하면 상태 `020` 으로 중단되니 다음 날 같은 명령을 재실행 |
| ECOS / FRED | 각 수십 회 |
| 디스크 | `data/raw` 수백 MB, `data/cache` 수십 MB |

**fetch 가 `max_tickers` 로 줄이는 점검 실행**: 처음에는 `config/settings.yaml` 의 `fetch.max_tickers: 100` 처럼 제한해 흐름만 확인하고
`null` 로 되돌려 전체를 받는 것도 방법이다 (되돌리는 것을 잊지 않는다).

## 3. run

```bash
python -m anvil_hammer -v run --asof 2026-11-30 2>&1 | tee run.log
# 12월호이므로 모루 전면 재심사가 자동으로 켜진다. 그 외의 달에 전면을 강제하려면 --full-rescreen
```

| 단계 | 예상 시간 | 비고 |
|---|---|---|
| anvil | 몇 분 | 후보 종목 수 × `holders_years`(기본 3) 번 DART `hyslrSttus` 추가 호출 (최대주주, P5) |
| hammer | 1분 미만 | |
| portfolio | 수 초 | |
| report | 30초~2분 | WeasyPrint, 차트 수십 장 |

## 4. 결과 검증

산출물: `output/2026-11/` — `report.pdf`, `report.html`, `snapshot.json`, `tables/*.csv`, `charts/`, `hammer/drafts/`.

### 4.1 데이터셋 행 수·상태

```bash
python - <<'EOF'
import json
snap = json.load(open("output/2026-11/snapshot.json", encoding="utf-8"))
f = snap["artifacts"]["fetch"]
print(json.dumps(f, ensure_ascii=False, indent=1)[:4000])
EOF
```

| 데이터셋 | 기대 (2026-11-27 실호출 기준 참고값) |
|---|---|
| `listings`/`prices` | 유가 약 935 + 코스닥 약 1,836 종목 (보통주 필터 전) |
| `etp_master` | ETF 약 1,191 + ETN 약 360 |
| `fundamentals` | 수천 종목 × 최근 6년 연간 + 분기. 행 수가 직전 실행의 80% 미만이면 한도 중단 의심 |
| `corp_actions`·`disclosures` | 최근 12개월 |
| `macro` | 12(ECOS) + 5(FRED) + KRX 계열 + manual 지표 |

각 줄에서 원천(`source`)과 상태가 `ok` 인지, 대체 원천이 쓰였다면 메모에 이유가 있는지 본다.

### 4.2 결측 지표 목록

`artifacts.fetch` 의 결측 지표(macro)와 PDF 의 "데이터 상태"(부록)를 대조한다. 허용되는 결측: `KRX_ID`/`KRX_PW` 가 없다면 외국인·개인 순매수·KOSPI PER/PBR. 그 밖의 지표가 결측이면 §runbook 5.1.

### 4.3 P5 최대주주(`hyslrSttus`) 실호출 형식 확인

이 호출은 P5 에서 **녹화 응답으로만** 검증됐다. 실제 응답 형식이 어긋나면 `summarize_holders` 가 행을 못 만들어 근거 표가 빈다.

```bash
python - <<'EOF'
import pandas as pd, glob
for p in sorted(glob.glob("data/cache/holders/*.parquet"))[-1:]:
    df = pd.read_parquet(p); print(p, df.shape); print(df.head(10).to_string())
EOF
ls data/raw/dart/20261130 | grep hyslr | head -3        # raw 응답 파일 이름 (키는 이름에 없다)
```

확인: ① `holders` 캐시가 비어 있지 않다 ② 지분율 값이 0~100 사이이고 삼성전자(005930) 최대주주 합계가 상식적(약 20% 안팎)이다
③ `tables/anvil_evidence.csv` 에 최대주주 지분율 추이 열이 채워진다 ④ 로그에 "최대주주 조회 전부 실패" 가 없다.
어긋나면 raw 응답 한 개(`hyslr_*.json`)를 열어 필드명(`nm`(합계 행은 "계"), `relate`("본인"), `stock_knd`(보통주 등), `trmend_posesn_stock_qota_rt`)을
`data/dart_evidence.py` 의 `summarize_holders` 와 비교한다.

### 4.4 해외 기초자산 ETF 괴리율 통과 수

기준값(국내 1% / 해외 2%)은 바꾸지 않는다. 판정이 의도대로인지만 본다 ([ADR-0008 §A3](adr/0008-p7-operations.md)).

```bash
python - <<'EOF'
import pandas as pd
c = pd.read_csv("output/2026-11/tables/instrument_candidates.csv")
print(c.groupby(["theme","underlying_market"])["eligible"].agg(["size","sum"]).to_string())
us = c[c["theme"]=="us_equity"]
print(us[["ticker","name","underlying_market","tracking_gap","tracking_gap_limit","eligible"]].head(20).to_string())
EOF
```

기대: `us_equity` 에 `underlying_market == 해외`, `tracking_gap_limit == 0.02`, 통과가 1개 이상(2026-11-27 실데이터에서 10개 통과 보고).
0개이면 `tracking_gap` 분포(해당 날 시차)와 `underlying`(기초지수명)이 `overseas_keywords` 에 걸리는지 확인한다.

### 4.5 PDF 점검

```bash
python - <<'EOF'
import pypdf
r = pypdf.PdfReader("output/2026-11/report.pdf")
print("쪽수", len(r.pages))
t = "\n".join(p.extract_text() or "" for p in r.pages)
for w in ("투자 권유", "데이터 오류", "과거 성과"): print(w, w in t)
EOF
```

- [ ] 쪽수가 직전 샘플과 비슷하다 (표 한 줄만 다음 쪽으로 넘어간 곳이 없다 — P7 에서 수정).
- [ ] PDF 를 열어 차트 한글이 깨지지 않았다 (`pdftoppm -r 70 -png output/2026-11/report.pdf /tmp/pg` 로 이미지 확인 가능).
- [ ] 표지 기준일 2026-11-30·호 월 2026-12, 국면·현금 목표, 모루 종목 수.
- [ ] 같은 명령을 다시 실행해도 `report.pdf` 바이트가 같다 (`sha256sum`) — 폴더가 달라도 같다.
- [ ] 매수·매도 지시 표현 없음.

## 5. 백테스트 실제 실행 (선택 · 이틀 이상)

정기 호가 정상 확인된 **뒤에** 시작한다. 상세·호출량 추정은 [`backtest.md` §6](backtest.md).

| 단계 | 명령 | 시간 | 주의 |
|---|---|---|---|
| 1 | `python -m anvil_hammer backtest --prepare --start 2018-05-01 --end 2025-11-30` | **이틀 이상** (재무 약 30,000~45,000 호출) | DART 일 한도 20,000회 → 중단되면 **다음 날 같은 명령** 재실행(raw 로 이어 받음). 이 기간엔 정기 `fetch` 와 DART 한도를 나눠 쓰지 않는다 |
| 2 | `python -m anvil_hammer backtest --start 2018-05-01 --end 2025-11-30` | 10~30분 (네트워크 없음) | 결과 `output/validation/` |
| 3 | `python -m anvil_hammer backtest --only regime --start 2016-01-01` | | 국면만, 더 긴 기간 |
| 4 | `python -m anvil_hammer render --asof 2026-11-30` | 1분 | `manifest.data_end ≤ asof` 이면 부록 B 자동 포함 |

해석: `anvil_coverage.csv`(폐지 종목 포함 여부, 건너뛴 기준일)와 manifest `notes` 부터 보고, 스프레드는 평균·중앙값·적중률·NW t 를 함께 본다.
결과로 매매 판단을 하지 않는다.

## 6. 끝난 뒤

- [ ] 4번 항목이 모두 확인되면, 정기 실행([`runbook.md` §7](runbook.md#7-월간-정기-실행--제안-아직-만들지-않음)) 생성 여부를 결정한다.
- [ ] 이상 발견 사항은 이슈로 남긴다 (원천, 증상, `artifacts.fetch` 요약 — 키·URL 제외).
- [ ] 산출물 보관 ([`runbook.md` §6.2](runbook.md#62-산출물-보관-제안)).
