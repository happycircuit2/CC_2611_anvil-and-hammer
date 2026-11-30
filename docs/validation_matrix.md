# 사양서 §10 ↔ 테스트 대조표 (P6)

사양서 §10.1~§10.4 의 각 항목을 검증하는 테스트를 적는다. **굵게** 표시한 것이 P6 에서 새로 채운 빈틈이다.
이 문서에 적힌 `tests/…::test_…` 이름은 `tests/test_spec_validation.py::test_validation_matrix_references_existing_tests`
가 실제로 존재하는지 확인한다 (문서가 낡으면 테스트가 깨진다). 기본 `pytest` 는 모두 오프라인이다.

## P6 착수 시 빈틈 목록

| # | §10 항목 | P6 착수 전 상태 | P6 조치 |
|---|---|---|---|
| G1 | 시점 정합성 — asof 이후 공시가 결과에 섞이지 않음 | 단위 수준(`point_in_time`, 지표 계산)만 | 모든 캐시(재무·기업 행위·공시·매크로·시세)에 asof 이후 행을 넣고 표·요약·**PDF 바이트**까지 같음을 확인 |
| G2 | 관문 경계값 | 일반 트랙 6개 관문만 직전/직후 | 금융 트랙 4개 관문 직전/직후 |
| G3 | 원천 하나 강제 실패 → 대체/결측 | 체인 단위·fetch 단독·전부 결측 보고서 | 원천 하나(ECOS)만 죽인 채 fetch → … → report 한 번 실행 |
| G4 | 백테스트 미래 정보 누출 | 해당 모듈 없음 | 기준일 이후 정보를 독살해도 점수·분위·관문·국면이 같음 (돌연변이 검사로 테스트가 실제로 잡는지 확인) |
| G5 | §10.4 수용 기준 매핑 | 문서 없음 | 이 표 |

돌연변이 검사(수동, PR 에 기록): `data/pit.py` 의 `rcept_dt <= asof` 필터를 지우면 G1 테스트가, `backtest/history.py` 의 상장 목록·매크로
절단을 지우면 G4 테스트가 실패하는 것을 확인했다.

## §10.1 단위 테스트

| 항목 | 테스트 |
|---|---|
| ROE 수기 계산 | `tests/test_anvil_metrics.py::test_roe_mean_and_std_hand_calculated` |
| 오너 어닝 수기 계산 | `tests/test_anvil_metrics.py::test_owner_earnings_and_cash_conversion`, `tests/test_anvil_metrics.py::test_owner_earnings_rules` |
| 1달러 테스트 | `tests/test_anvil_metrics.py::test_one_dollar_and_dilution` |
| R (비대칭) | `tests/test_hammer_theses.py::test_compute_r`, `tests/test_hammer_theses.py::test_maintain_with_hand_calculated_values`, `tests/test_hammer_theses.py::test_short_sign_reversal_equals_generic_formula` |
| 내재가치·안전마진 | `tests/test_anvil_valuation.py::test_dcf_zero_growth_hand_value`, `tests/test_anvil_valuation.py::test_margin_of_safety_and_badge_boundary` |
| 시점 정합성 (단위) | `tests/test_pit.py::test_excludes_filings_after_asof`, `tests/test_pit.py::test_uses_latest_amendment_known_at_asof`, `tests/test_pit.py::test_filing_on_asof_is_known`, `tests/test_anvil_metrics.py::test_point_in_time_excludes_future_filings`, `tests/test_anvil_metrics.py::test_latest_macro_ignores_future`, `tests/test_dart.py::test_amendment_history_and_point_in_time`, `tests/test_dart.py::test_cached_snapshot_fallback_drops_future_rows` |
| **시점 정합성 (파이프라인 전 구간, G1)** | **`tests/test_spec_validation.py::test_future_rows_in_every_cache_do_not_change_any_output`** |
| 관문 경계값 (일반) | `tests/test_anvil_gates.py::test_boundaries_inclusive`, `tests/test_anvil_gates.py::test_owner_earnings_must_be_strictly_positive`, `tests/test_anvil_gates.py::test_computed_boundary_roe_passes_despite_float_error` |
| **관문 경계값 (금융, G2)** | **`tests/test_spec_validation.py::test_financial_gate_boundaries`** |
| 사이징: 한도 초과 → 상한 | `tests/test_hammer_sizing.py::test_per_thesis_cap_truncates`, `tests/test_hammer_sizing.py::test_risk_cap_binds`, `tests/test_hammer_sizing.py::test_same_theme_cap_scales_proportionally`, `tests/test_hammer_sizing.py::test_total_cap_scales_after_theme_cap`, `tests/test_hammer_sizing.py::test_rounded_total_never_exceeds_cap`, `tests/test_hammer_sizing.py::test_conservative_preset_limits` |
| 사이징: R < 1 → 0, 단계 2 → 신규 0 | `tests/test_hammer_sizing.py::test_r_below_one_is_zero_and_stage_two_is_zero` |

## §10.2 통합 테스트

| 항목 | 테스트 |
|---|---|
| 고정 스냅샷 → PDF, 쪽수(8~40, A4)·필수 섹션 제목 | `tests/test_report.py::test_pdf_created_a4_with_sections` |
| 고지문·기준일/출처 | `tests/test_report.py::test_disclaimer_and_sources_present`, `tests/test_report.py::test_every_table_and_chart_is_followed_by_source_line` |
| 동일 입력 → 동일 출력 | `tests/test_report.py::test_same_input_same_pdf_bytes`, `tests/test_report.py::test_pdf_bytes_do_not_depend_on_wall_clock`, `tests/test_cli.py::test_snapshot_is_deterministic` |
| 원천 실패 → 대체 경로 | `tests/test_fallback.py::test_falls_back_on_source_error_and_schema_error`, `tests/test_fallback.py::test_missing_credential_falls_back`, `tests/test_krx.py::test_missing_key_falls_back_to_fdr_cache`, `tests/test_krx.py::test_schema_violation_falls_back` |
| 원천 실패 → "데이터 결측" | `tests/test_fetch_stage.py::test_without_keys_everything_degrades_gracefully`, `tests/test_report.py::test_report_with_all_data_missing`, `tests/test_cli.py::test_run_completes_with_missing_data` |
| **원천 하나만 강제 실패, 같은 실행에서 PDF 까지 (G3)** | **`tests/test_spec_validation.py::test_one_source_forced_down_still_produces_report`** |

## §10.3 백테스트·사후 검증 (P6 신규)

| 항목 | 테스트 |
|---|---|
| 분위 = 설계한 정답 순서 | `tests/test_backtest_anvil.py::test_quantiles_match_designed_ranking` |
| 이후 12개월 수익률·거래비용 수기 계산 | `tests/test_backtest_anvil.py::test_forward_returns_and_costs_match_hand_calculation`, `tests/test_backtest_anvil.py::test_sell_tax_from_backtest_config_is_applied` |
| 분위별 평균·중앙값·스프레드·적중률·표본 수 | `tests/test_backtest_anvil.py::test_period_table_means_and_spread`, `tests/test_backtest_anvil.py::test_by_year_table` |
| 상장폐지 포함 (생존 편향) | `tests/test_backtest_anvil.py::test_delisted_stock_stays_in_sample`, `tests/test_backtest_anvil.py::test_delisting_reason_table_overrides_default`, `tests/test_backtest_anvil.py::test_listings_snapshot_is_never_from_the_future` |
| 거래정지·분할 처리 | `tests/test_backtest_anvil.py::test_trading_halt_uses_last_price_without_delisting`, `tests/test_backtest_anvil.py::test_split_suspect_is_excluded_unless_adjusted_prices` |
| **미래 정보 누출 없음 (G4)** | **`tests/test_backtest_anvil.py::test_no_future_information_leaks_into_scores`**, **`tests/test_backtest_anvil.py::test_slice_asof_cuts_every_dataset`**, **`tests/test_backtest_regime.py::test_no_future_information_leaks_into_regime`** |
| 비관문 점수 = 관문 통과 종목의 AnvilScore | `tests/test_backtest_anvil.py::test_ungated_score_equals_anvil_score_for_gate_passers` |
| 과최적화 방지 (기본값 표시·변형 분리) | `tests/test_backtest_anvil.py::test_sweep_reports_baseline_flag_and_all_variants`, `tests/test_backtest_outputs.py::test_no_sweep_keeps_only_baseline` |
| 겹치는 기간의 t (Newey-West) | `tests/test_backtest_stats.py::test_newey_west_matches_hand_calculation`, `tests/test_backtest_anvil.py::test_newey_west_lag_default_follows_overlap` |
| 국면 재계산 = 보고서 경로, 이후 수익률·낙폭 | `tests/test_backtest_regime.py::test_labels_equal_assess_on_truncated_data`, `tests/test_backtest_regime.py::test_forward_path_hand_calculation`, `tests/test_backtest_regime.py::test_summary_matches_monthly_rows` |
| 지표 이력 부족 표시 | `tests/test_backtest_regime.py::test_short_vkospi_history_is_flagged_and_excluded`, `tests/test_backtest_regime.py::test_long_vkospi_history_is_not_flagged` |
| 산출물 계약·결정성·부록 B | `tests/test_backtest_outputs.py::test_cli_backtest_writes_contract_files`, `tests/test_backtest_outputs.py::test_cli_backtest_is_byte_deterministic`, `tests/test_backtest_anvil.py::test_backtest_is_deterministic`, `tests/test_backtest_regime.py::test_regime_backtest_is_deterministic`, `tests/test_backtest_outputs.py::test_report_appendix_b_included_when_outputs_exist`, `tests/test_backtest_outputs.py::test_report_appendix_b_omitted_for_future_data_and_when_absent` |
| 실제 수집 계획 (네트워크 없이) | `tests/test_backtest_outputs.py::test_prepare_history_call_plan_with_fake_sources`, `tests/test_backtest_outputs.py::test_prepare_dates_and_yearly_fundamentals_plan`, `tests/test_backtest_outputs.py::test_prepare_dates_include_exit_months_for_non_annual_horizon` |
| 캐시 합집합 경계 (/code-review 반영) | `tests/test_backtest_outputs.py::test_listing_snapshot_cached_on_weekend_month_end_aligns_to_trading_day`, `tests/test_backtest_outputs.py::test_anchor_only_dates_are_not_rebalance_dates`, `tests/test_backtest_outputs.py::test_cohort_with_sparse_price_window_is_skipped`, `tests/test_backtest_outputs.py::test_missing_on_last_data_date_is_not_assumed_delisted` |

## §10.4 수용 기준 (MVP 완료 조건)

| 수용 기준 | 검증 테스트 |
|---|---|
| `run --asof` 한 번으로 PDF 생성 | `tests/test_spec_validation.py::test_one_source_forced_down_still_produces_report` (실제 fetch 단계 포함 한 번 실행), `tests/test_report.py::test_pdf_created_a4_with_sections`, `tests/test_cli.py::test_run_completes_with_missing_data` |
| 모루: 유니버스 → 관문 → 점수 → 상위 20 스코어카드 | `tests/test_anvil_stage.py::test_universe_exclusion_reasons`, `tests/test_anvil_stage.py::test_gate_failures_csv`, `tests/test_anvil_stage.py::test_candidates_csv`, `tests/test_anvil_scoring.py::test_anvil_score_is_weighted_group_sum`, `tests/test_report.py::test_pdf_created_a4_with_sections` (6. 상위 후보 스코어카드) |
| 망치: 매크로 대시보드 + YAML 가설 카드 평가 + 사이징 | `tests/test_hammer_stage.py::test_stage_writes_tables_summary_and_snapshot`, `tests/test_hammer_indicators.py::test_dashboard_keeps_missing_indicators_and_writes_dash`, `tests/test_hammer_theses.py::test_maintain_with_hand_calculated_values`, `tests/test_hammer_sizing.py::test_formula_hand_calculation` |
| 포트폴리오 제안과 직전 호 대비 변경 표 | `tests/test_portfolio_stage.py::test_stage_wired_and_outputs`, `tests/test_portfolio_stage.py::test_diff_against_previous_issue` |
| 모든 표·차트에 기준일·출처, 고지문 | `tests/test_report.py::test_every_table_and_chart_is_followed_by_source_line`, `tests/test_report.py::test_disclaimer_and_sources_present`, `tests/test_backtest_outputs.py::test_report_appendix_b_included_when_outputs_exist` |
| 동일 입력 → 동일 출력 | `tests/test_report.py::test_same_input_same_pdf_bytes`, `tests/test_cli.py::test_snapshot_is_deterministic`, `tests/test_anvil_stage.py::test_deterministic_outputs`, `tests/test_hammer_stage.py::test_stage_is_deterministic`, `tests/test_portfolio_allocate.py::test_deterministic`, `tests/test_backtest_outputs.py::test_cli_backtest_is_byte_deterministic` |

**결정성 범위 메모 (P6 에서 확인)**: PDF 바이트 동일성은 "같은 프로젝트 폴더·같은 폰트·라이브러리" 기준이다. 같은 입력을 다른 폴더에서
렌더하면 WeasyPrint 가 이미지 XObject 이름을 절대 경로에서 만들어 바이트가 달라진다(표·HTML·차트 PNG 는 같음). 보고서 계층(P4/P5 담당)의
기존 동작이며 P6 는 고치지 않았다 — 필요하면 이미지를 data URI 로 넣는 방안을 P7 에서 검토.
