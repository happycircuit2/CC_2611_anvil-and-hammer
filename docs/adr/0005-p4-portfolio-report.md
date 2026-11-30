# ADR-0005: P4 포트폴리오 구성기와 PDF 보고서 — 상한 처리, 회전율 억제, 괴리율 기준, 결정성

**Status:** Accepted
**Date:** 2026-11-30
**Deciders:** 프로젝트 소유자

## Context

사양서 §6(배분·diff·비용)과 §7(PDF)을 P1~P3 산출물 위에 구현한다. 모루는 `tables/anvil_candidates.csv`, 망치는
`artifacts.hammer`(+ 초안 YAML)를 계약으로 읽는다. `render` 는 저장된 산출물만으로 PDF 를 다시 만들어야 한다.

## Decision

1. **배분 순서(§6.1).** 현금 = `cash_target[label_for_allocation]`(국면 결측이면 Neutral) → 망치 = `hammer.proposed_weight`
   (`1 − 현금` 초과분은 줄임) → 모루 = 나머지. 모루 후보 = 관문 통과 ∩ 안전마진 ≥ 0 ∩ 정성 매도 조건 미발동.
   안전마진·AnvilScore 결측은 제외(사유 기록). **사전 기록 매도 조건이 발동한 종목은 제안에서 뺀다**(사양서 §4.7 경고를 제안에 반영한 해석).
2. **정성 검토 미완료는 제외가 아니라 감액**: 원점수 비중 × (1 − `unreviewed_qualitative_haircut`).
3. **상한은 포트폴리오 전체 대비**이며 워터필링으로 초과분을 다른 종목에 재배분한다. 종목·업종 상한 때문에 다 채우지
   못한 몫은 **현금으로 둔다**(`unallocated`, 보고서에 표시). 업종 결측 종목은 모두 하나의 **'업종 미상' 묶음**으로 보고 같은
   업종 상한을 적용한다(보수적 — 업종을 모른다고 분산이 된 것으로 보지 않는다).
4. **회전율 억제(§6.2).** 편입 = 순위 ≤ top_n ∪ (직전 호 보유 ∧ 순위 ≤ top_n×1.5), 8종목에 못 미치면 순위 순으로 보충.
   직전 호 보유라도 안전마진 < 0 이면 유지하지 않는다(§6.1 후보 조건이 우선). 직전 호는 `output/<전달>/snapshot.json` 의
   `artifacts.portfolio`(종목별 비중 `anvil`, 가설 상태 `hammer`) — 이번 호가 다음 호의 입력이 되도록 같은 형식으로 남긴다.
5. **비용(§6.3).** 회전율(편도) = (매수+매도)/2, 비용 = 수수료율 × (매수+매도) + (거래세율이 `tax.yaml` 에 있으면) 매도 × 세율. 세율이
   자리표시(null)면 거래세는 합계에서 빼고 그 사실을 적는다. 금액이 아니라 포트폴리오 대비 %p. 세무 판단 없음.
6. **괴리율 기준은 상품별 기초자산 시장으로 정한다.** KRX ETF/ETN 일별매매정보에는 국내/해외 구분 필드가 없고 기초지수명(`IDX_IND_NM`)뿐이어서,
   `selection_rules.domestic_keywords`(먼저)·`overseas_keywords` 에 정규화한 기초지수명·상품명이 걸리면 그 순서로 판정(기본 국내).
   국내 ≤ 1%, 해외 ≤ 2%. 테마별 `max_abs_tracking_gap` 과 `us_equity` 예외(3%)는 삭제. `미국달러선물`·`엔선물` 은 KRX 상장 선물이라 국내.
   키워드 부분 문자열 오탐(`PLUS` 의 `US`)은 키워드에서 빼서 피했다. 후보 표에 `underlying_market` 열 추가(additive).
7. **보고서 렌더.** Jinja2 → WeasyPrint(A4). 한글 폰트는 설치된 `Noto Sans KR`/`Noto Sans CJK KR` 를 CSS 폰트 스택으로 지정하면
   WeasyPrint 가 사용 글리프만 서브셋 임베드한다. 차트는 matplotlib PNG 300dpi(Agg, 한글 폰트 자동 탐색). 차트·표마다 `기준일 … · 출처: …` 줄.
   색: 모루 `#1F3A5F`, 망치 `#D9622B`, 현금 회색.
8. **결정성.** PDF 의 생성·수정 시각을 기준일 자정(UTC)으로 고정(`dcterms.created/modified`), PDF 식별자를 HTML 해시로 고정,
   PNG `Software` 메타 제거, 입력 순서·정렬 고정 → 같은 입력·같은 환경(폰트·라이브러리 버전)에서 **바이트 동일**.
   라이브러리/폰트가 바뀌면 바이트는 달라질 수 있으므로 텍스트 비교도 함께 검증한다.
9a. **폰트는 한 곳에서 해석한다** (`report/fonts.py`). 프로젝트 `templates/fonts/*.{ttf,otf}` → 설치된 선호 폰트(`report.font`, Noto Sans KR, Noto Sans CJK KR, Pretendard, NanumGothic, Malgun Gothic)
    → 한글 글리프를 가진 그 밖의 설치 폰트 순이며, 후보마다 한글 글리프(`모루와망치한글`)를 실제로 확인한다. 차트(matplotlib `font.family`)와 HTML(`font-family`, 프로젝트 폰트면 `@font-face`)이 같은 결과를 쓴다.
    한글 폰트가 하나도 없으면 두부(□) 글자 PDF 를 조용히 만들지 않고 `FontUnavailable` 로 실패한다.
    **설치**: `apt-get install -y fonts-noto-cjk` (Debian/Ubuntu, WeasyPrint 경고 제거용으로 `libharfbuzz-subset0` 도 권장) 또는 `templates/fonts/` 에 Noto Sans KR `.ttf/.otf` 를 둔다.
9b. **PDF 바이트는 시계에 의존하지 않는다**: 렌더 동안 `SOURCE_DATE_EPOCH` 를 기준일로 고정해 fontTools 가 서브셋 폰트 `head.modified` 에 현재 시각을 쓰지 않게 한다(호출 후 복원, 프로세스 전역이라 단일 스레드 전제).
9. **`render` 는 산출물을 지우지 않는다.** 단독 `render` 는 읽은 `fetch/anvil/hammer/portfolio` 산출물을 `ctx.artifacts` 에 되돌려
   snapshot.json 이 그대로 보존되게 한다.
10. **데이터 계층 최소 수정 1건.** pykrx 는 `import` 시점에 KRX 로그인을 하므로 로그인 응답이 깨지면(실제로 한 번 발생: JSON 디코드 오류)
    ImportError 가 아닌 예외로 fetch 전체가 중단됐다. `SourceEnv.import_optional` 이 이를 `DataSourceError`(예외 형식만, 메시지 제외)로 바꿔
    FallbackChain 이 다음 원천으로 넘어가게 했다.

## 산출물 (P5 이후가 읽는 계약)

`tables/portfolio_proposal.csv`: `kind(모루/망치/헤지 제안/현금), id, name, sector, weight, rank, anvil_score, margin_of_safety,
qualitative_status, haircut, retained, binding, instruments, note`. `tables/portfolio_diff.csv`: `kind, id, name, change, prev_weight, weight, delta, note`.
`artifacts.portfolio`: `weights, anvil(비중 맵), hammer(가설 상태), positions, sector_weights, excluded, hedge, costs, previous, diff_counts, notes`.
`report.pdf`(+ `report.html`, `charts/*.png`).

## Consequences

- 쉬워지는 것: `render` 로 데이터 재수집 없이 PDF 만 다시 만든다. 다음 호가 diff 를 바로 만든다.
- 어려워지는 것: 후보가 적으면(실제 40종목 표본에선 1개) 상한 때문에 현금이 크다 — 의도된 결과다. 국내/해외 판정이 키워드 규칙이라
  새 해외 지수명은 `overseas_keywords` 에 추가해야 한다. 바이트 동일성은 환경(폰트·WeasyPrint 버전·harfbuzz-subset)에 의존한다.
- 다시 볼 것: 스코어카드 페이지 수(top_n 20 → 약 7쪽), 사용자 보유 점검(P5), 분기 TTM·금융 자본적정성 등 P2 후속.
