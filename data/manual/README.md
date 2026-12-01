# 수동 CSV (`data/manual/`)

파이프라인은 `config/hammer_rules.yaml` 에서 `source: manual` 인 지표를 이 폴더에서 읽는다.
**현재 수동 입력 지표는 없다** — 신용융자잔고/시총·투자자예탁금(FreeSIS, 클라우드에서 접속 불가)은
사용자 결정(2026-12-01)으로 제외했다. 다시 넣으려면 `hammer_rules.yaml` 에 `{ id: ..., source: manual }` 을 추가하고 아래 형식으로 CSV 를 둔다.

- 파일 이름 = 지표 id (예: `margin_debt_to_mktcap.csv`)
- 형식 (UTF-8, 머리글 필수, 날짜 중복 불가):

```csv
date,value,unit
2026-09-30,0.81,%
2026-10-31,0.85,%
```

- `date` 는 `YYYY-MM-DD` (월 자료는 월말일), `value` 는 숫자. 기준일(asof) 이후 행은 무시한다.
- 형식이 틀린 파일은 그 지표만 "데이터 결측"으로 표시되고 나머지는 계속 진행한다.
- (참고) `margin_debt_to_mktcap` 을 다시 쓸 때는 신용융자잔고 ÷ (KOSPI+KOSDAQ 시가총액) × 100 (%) 로 계산해 넣는다.

## 상장폐지 사유 (`delistings.csv`, 선택 — 백테스트 전용, P6)

`python -m anvil_hammer backtest` 가 상장폐지 종목의 마지막 종가 이후 수익률을 정할 때 쓴다 (docs/backtest.md).
KIND 「상장폐지현황」에서 내려받아 아래 형식으로 둔다. 없으면 모든 폐지 종목에 기본 −30% 를 가정한다.

```csv
ticker,date,reason
005930,2019-05-02,흡수합병
123450,2020-04-10,감사의견 거절
```

- `reason` 은 `config/backtest.yaml` 의 `anvil.delisting.reasons` 키와 **부분 일치**로 비교한다 (예: `합병` → 0%).
