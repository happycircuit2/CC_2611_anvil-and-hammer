# ADR-0008: P7 운영·문서 — 이월 수정, 정기 실행 제안, 환경 setup

상태: 채택 (P7). 기준: 사양서 §8·§11, [ADR-0005](0005-p4-portfolio-report.md), [ADR-0007](0007-p6-validation.md).

## 배경

P0~P6 이 `main` 에 병합돼 기능은 완성됐다. P7 은 (A) 이전 단계에서 미룬 다섯 가지 결함을 고치고, (B) 사용자가 실데이터로 첫 보고서를 만들 수 있게
운영 문서·환경 스크립트를 준비한다. 실데이터 보고서·백테스트는 이 단계에서 만들지 않는다.

## A. 이월 수정

### A1. 직전 호 보유 종목이 이번 호 데이터에 없을 때 거래비용이 "—"

- **원인**: `costs.estimate` 가 매도 종목의 시장(KOSPI/KOSDAQ)을 이번 호 후보 표(`anvil_candidates.csv`)에서만 찾았다. 직전 호 보유 종목이
  이번 호 후보 표에 없으면(관문 탈락·유니버스 제외·시세 결측) 시장을 몰라 거래세율 조회가 실패 → `tax_missing` → 추정 비용 전체가 `None`("—")이 됐다.
- **수정**: ① 포트폴리오 산출물에 보유 종목의 `markets` 를 additive 로 저장하고, 다음 호가 직전 snapshot 의 시장 정보를 대체 원천으로 쓴다
  (이번 호 후보 표 → 직전 호 snapshot 순). ② 그래도 시장을 모르는 매도 종목은 **그 종목만 거래세 추정에서 제외**하고 수수료·회전율에는 포함하며,
  제외한 종목을 주석(`notes`)에 남긴다. 거래세율 자체가 자리표시(null)인 경우의 기존 동작(거래세 "—", 세율 미입력 주석)은 유지.
- 테스트: `tests/test_portfolio_stage.py::test_costs_prev_market_fallback_and_unknown_market`.

### A2. 망치 총량 상한 축소가 가설별 제안 비중에 반영되지 않음

- **원인**: `allocate` 가 망치 합계가 `1 − 현금`을 넘으면 총량(`hammer_weight`)만 줄이고, 표·diff·다음 호 입력에 쓰이는 가설별 `weight` 는 그대로여서
  가설별 비중 합 ≠ 망치 총량이 됐다.
- **수정**: 사양서 §5.6 의 총량 상한 처리(비율 유지 비례 축소)와 같은 규칙으로 **모든 가설 비중에 같은 비율 `hammer_scale`** 을 곱한다
  (`Allocation.hammer_scale`, `portfolio.stage.scale_hammer`). 가설 간 상대 비중은 유지되고 합은 망치 총량과 같다. 축소가 없으면 객체를 그대로 쓴다.
- 테스트: `tests/test_portfolio_stage.py::test_hammer_cap_scales_thesis_weights_proportionally`.

### A3. 해외 기초자산 ETF 괴리율 2% 판정 — P4(통과 10개)와 P6(전부 탈락 가능) 중 어느 쪽이 맞나

- **판단: P4 가 맞고 P6 의 지적은 낡은 설계를 가리킨다. 코드 버그 없음.**
  - 코드(`hammer/instruments.py`): `underlying_market` 이 기초지수명·상품명에서 `overseas_keywords`(미국·S&P·나스닥 등)를 찾으면 "해외",
    `gap_limit_for` 가 해외에 `max_abs_tracking_gap_overseas = 0.02` 를 적용한다. `tests/test_hammer_instruments.py::test_gap_limit_by_underlying_market`
    이 이를 검증한다. 설정은 국내 0.01 / 해외 0.02 로 사용자 결정값 그대로다.
  - "미국 지수 1배 ETF 전부 탈락" 문장은 [ADR-0004](0004-p3-hammer.md) 의 **P3 시점 대안 비교**("전역 1% 유지 시 S&P500·나스닥100 1배 ETF 가
    전부 탈락(시차 착시)")에서 왔다. P3 는 테마별 상한을 두었고 P4 가 상품별 국내/해외 규칙으로 대체했다 (ADR-0005 §6). 전역 1% 로 되돌리면 그 문제가 다시 생긴다는 경고였다.
  - 따라서 2026-11-27 실데이터에서 `us_equity` 10개 통과(P4 보고)는 현재 코드와 일치한다.
- 바꾼 것: ADR-0004 의 해당 표 행에 "P4 에서 대체됨" 표기. **기준값은 바꾸지 않았다.**
- 실데이터 확인 방법(실행은 사용자): [`first_live_run.md` §4.4](../first_live_run.md). 남는 위험은 키워드 규칙 — 새 해외 지수명이 `overseas_keywords` 에
  없으면 국내(1%)로 판정되어 탈락한다 (ADR-0005 에 기록됨, 런북 §5.8 에 점검 절차).

### A4. 6쪽 '테마별 수단 후보' 표 마지막 행이 다음 쪽으로 넘어감

- **원인**: 표 전체에 쪽 나눔 제약이 없었고 `tr` 단위로만 쪽 나눔을 피했다. 마지막 행 하나가 새 쪽으로 밀려 머리행·소제목과 떨어졌다.
- **수정**: 짧은 표(해당 표)는 소제목과 함께 `div.keep` 으로 묶고 `table.short { break-inside: avoid }`, 모든 표에 `thead { display: table-header-group }` 로
  긴 표는 쪽마다 머리행을 반복한다. 표가 통째로 다음 쪽으로 밀리며 생긴 '업종 분포 차트만 남은 쪽'(기존 `test_no_page_holds_only_a_table_tail` 이 잡음)은
  섹션 5 의 퍼널 표와 업종 분포 차트를 두 칸으로 나란히 배치해 없앴다 (12쪽 → 11쪽). 테스트 픽스처로 렌더한 PDF 를 이미지로 확인했다.

### A5. PDF 바이트가 출력 폴더 경로에 의존

- **원인**: WeasyPrint 가 이미지 XObject 이름에 절대 경로를 넣어, 같은 입력을 다른 폴더에서 렌더하면 바이트가 달랐다.
- **수정**: PDF 를 만들기 직전 `report.html` 의 `charts/*.png` 상대 경로를 data URI 로 바꾼 사본으로 렌더한다 (`report.builder.inline_images`).
  디스크의 `report.html` 은 사람이 열어 볼 수 있게 상대 경로를 유지한다. PDF 식별자(내용 해시)는 data URI 포함 HTML 로 계산한다.
- 테스트: `tests/test_report.py::test_pdf_bytes_do_not_depend_on_output_folder`.

## B. 운영 결정

1. **문서**: `README.md`(설치·환경변수 6개·명령·종료 코드·산출물), `docs/runbook.md`(월간 절차·정성/가설 흐름·플래시·장애·연간 점검·정기 실행 제안),
   `docs/first_live_run.md`(첫 실데이터 체크리스트).
2. **환경 setup script**: `scripts/cloud_setup.sh`. 저장소 체크아웃(`CC_2611_anvil-and-hammer`)이 있을 때만 apt 패키지(Pango·HarfBuzz subset·Noto CJK)와
   `pip install -e ".[dev,report]"` 를 수행하고, 없으면 건너뛴다(멱등). 이 스크립트는 파일로만 제공한다 — **환경 설정에 저장하는 것은 사용자 승인 후 부모 세션이 한다.**
   `sources` 엑스트라(pykrx·FDR)는 `ANVIL_EXTRAS=dev,report,sources` 로 켠다.
3. **월간 정기 실행은 만들지 않는다.** 예약 작업·`/loop` 를 생성하지 않고 권장 일정(`CRON_TZ=Asia/Seoul 0 9 2-4 * *`, 이미 이번 달 산출물이 있으면 건너뜀)과
   실행 내용을 `runbook.md` §7 에 **제안**으로만 적었다. 첫 실데이터 실행 확인 뒤 사용자가 결정한다.
4. **산출물은 PR 이 아니라 별도 보관**한다 — 개인 정성 판단·보유 정보가 섞일 수 있고, 클라우드 세션은 종료되면 사라지므로 세션 종료 전에 내려받는다 (`runbook.md` §6.2).
5. 계약 변경은 모두 additive: `artifacts.portfolio.markets`, `Allocation.hammer_scale`, 새 모듈 함수. 설정 키 추가 없음.

## 결과·남는 일

- 쉬워지는 것: 새 세션에서 한 번에 환경 구성, 첫 실데이터 실행의 단계별 검증, 장애 시 원천별 대응.
- 남는 위험: ① 실데이터 첫 실행 전에는 호출량·시간이 추정치다. ② 시장 구분을 둘 다 모르는 매도 종목은 거래세 추정에서 빠진다(주석으로 표시). ③ PDF 바이트 동일성은 같은 폰트·WeasyPrint·harfbuzz 환경 안에서만 보장된다.
