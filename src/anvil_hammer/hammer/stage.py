"""파이프라인 `hammer` 단계 (P3) — 대시보드 → 국면 → 단계 → 정책 보조 → 가설 평가 → 사이징 → 수단 후보.

입력: fetch 캐시의 `macro`·`etp_master`(·`disclosures`, 선택), `theses/*.yaml`, 설정.
결측 데이터셋은 "—" 로 두고 끝까지 진행한다. 설정·가설 카드 오류(`ConfigError`)만 멈춘다(종료 코드 2).

산출물 (`output/YYYY-MM/`, P4 가 읽는 형식 — CSV 는 UTF-8, 결측은 "—")
- `tables/macro_dashboard.csv`       지표별 수준·변화·Z·불균형·방향
- `tables/hammer_status.csv`         가설 카드별 평가·상태 제안·사이징
- `tables/instrument_candidates.csv` 테마별 ETF/ETN 일치 상품 (통과 여부·탈락 사유·경고·순위)
- `tables/theme_stages.csv`          테마별 붐-버스트 단계 추정·근거
- `tables/regime_components.csv`     RiskScore 구성요소
- `tables/policy_checks.csv`         정책-여건 충돌 체크 보조 수치 (user_judgment 빈칸)
- `hammer/review_log.yaml`           카드별 review_log 추가 항목 (카드 파일은 고치지 않음)
- `hammer/drafts/*.yaml`             자동 가설 초안 (status: draft, 활성화는 사용자만)
- `ctx.artifacts["hammer"]`          요약 (국면·활성 가설·제안 비중 …) → snapshot.json
"""

from __future__ import annotations

import logging
import math
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import yaml

from anvil_hammer.config import AppConfig, load_theses
from anvil_hammer.errors import ConfigError, DataUnavailable
from anvil_hammer.hammer import instruments as inst
from anvil_hammer.hammer import llm_theses as llm
from anvil_hammer.hammer import policy, regime
from anvil_hammer.hammer.indicators import AUX_SERIES, MacroPanel, dashboard, dashboard_frame
from anvil_hammer.hammer.reflexivity import theme_stages
from anvil_hammer.hammer.sizing import SizingInput, size_all
from anvil_hammer.hammer.theses import (
    SUGGESTION_LABELS,
    card_yaml,
    drafts_for,
    evaluate_card,
    hedge_draft,
    review_log_entry,
    rule_summary,
)

if TYPE_CHECKING:
    from anvil_hammer.pipeline import RunContext

log = logging.getLogger(__name__)

TABLES = {
    "macro_dashboard": "tables/macro_dashboard.csv",
    "hammer_status": "tables/hammer_status.csv",
    "instrument_candidates": "tables/instrument_candidates.csv",
    "theme_stages": "tables/theme_stages.csv",
    "regime_components": "tables/regime_components.csv",
    "policy_checks": "tables/policy_checks.csv",
}
REVIEW_LOG = "hammer/review_log.yaml"
DRAFTS_DIR = "hammer/drafts"
NA = "—"


# --------------------------------------------------------------------------- 도우미
def jsonable(v: Any) -> Any:
    """snapshot.json 에 넣을 수 있게 (NaN → None, numpy·Timestamp → 기본 타입)."""
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [jsonable(x) for x in v]
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if isinstance(v, bool | np.bool_):
        return bool(v)
    if isinstance(v, int | np.integer):
        return int(v)
    if isinstance(v, float | np.floating):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else round(f, 6)
    if isinstance(v, pd.Timestamp | date):
        return v.strftime("%Y-%m-%d")
    return v


def write_csv(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_float_dtype(out[c]):
            out[c] = out[c].round(6)
    out.to_csv(path, index=False, na_rep=NA, encoding="utf-8", lineterminator="\n")


def _load(ctx: RunContext, name: str, notes: list[str]) -> pd.DataFrame | None:
    from anvil_hammer.data.fetch import load_dataset  # fetch 모듈은 무겁고 테스트에서 주입 가능

    try:
        return load_dataset(ctx, name)
    except DataUnavailable as exc:
        notes.append(f"{name} 결측: {exc}")
        log.warning("hammer: %s", exc)
        return None


def validate_config(cfg: AppConfig) -> None:
    """데이터를 읽기 전에 잡을 수 있는 설정 오류 (지표 id 오타 등)."""
    hr = cfg.hammer_rules
    regime.validate(hr.regime)
    known = set(hr.indicator_ids()) | set(AUX_SERIES)
    for theme, sig in sorted(hr.stages.themes.items()):
        ids = ([sig.price] if sig.price else []) + list(sig.crowding) + list(sig.fundamentals)
        bad = sorted(set(ids) - known)
        if bad:
            raise ConfigError(f"hammer_rules.stages.themes.{theme}: 알 수 없는 지표 {bad}")


# --------------------------------------------------------------------------- 단계
def hammer_stage(ctx: RunContext) -> None:
    """`pipeline.STAGES["hammer"]` 구현."""
    run_hammer(ctx)


def run_hammer(
    ctx: RunContext,
    macro: pd.DataFrame | None | str = "load",
    etp: pd.DataFrame | None | str = "load",
    disclosures: pd.DataFrame | None | str = "load",
) -> dict[str, Any]:
    cfg = ctx.config
    st, hr = cfg.settings, cfg.hammer_rules
    validate_config(cfg)
    notes: list[str] = []
    window, imb = st.hammer.zscore_window_years, st.hammer.imbalance_z
    if (window, imb) != (hr.zscore.window_years, hr.zscore.imbalance_abs_z):
        notes.append(
            f"Z 창·불균형 기준은 settings.hammer 값 사용 ({window}년, |Z| ≥ {imb:g}) — "
            "hammer_rules.zscore 와 다름"
        )
    if isinstance(macro, str):
        macro = _load(ctx, "macro", notes)
    if isinstance(etp, str):
        etp = _load(ctx, "etp_master", notes)
    if isinstance(disclosures, str):
        disclosures = _load(ctx, "disclosures", [])

    # 1. 대시보드 (§5.2)
    panel = MacroPanel(macro, ctx.asof, hr, window, hr.zscore.min_history_years)
    notes += panel.notes
    windows = list(hr.zscore.change_windows_months)
    rows = dashboard(panel, hr, imb, windows)
    dash = dashboard_frame(rows, windows)

    # 2. 국면 (§5.3 a)
    reg = regime.assess(panel, hr.regime, hr.stages)

    # 3. 테마 단계 (§5.3 b)
    theme_keys = set(cfg.instruments.themes)
    stages = theme_stages(panel, sorted(theme_keys | set(hr.stages.themes)), hr.stages)

    # 4. 정책-여건 보조 (§5.4)
    pol = policy.checks(panel, imb, disclosures, ctx.asof)

    # 5. 수단 후보 (§5.7) — 가설 평가가 '1배 후보 없음'(최대 보유 단축)을 알아야 하므로 먼저 계산
    lev_weeks = st.hammer.leveraged_max_holding_weeks
    preset = cfg.preset
    notes += inst.coverage_notes(etp)
    cands = inst.screen(etp, cfg.instruments, lev_weeks, preset.leveraged_cap)
    cards = load_theses(cfg.path(st.paths.theses))
    picks = {
        c.id: inst.for_thesis(cands, list(c.instrument_candidates) or [c.theme], c.direction)
        for c in cards
    }

    # 6. 가설 카드 (§5.5)
    evals = [
        evaluate_card(
            c,
            panel,
            hr.stages,
            ctx.asof,
            lev_weeks,
            theme_keys=theme_keys,
            leveraged_only=bool(picks[c.id]) and all(p.leverage != 1 for p in picks[c.id]),
        )
        for c in cards
    ]

    # 6b. LLM 가설 (ADR-0010) — 사용자 카드 평가 뒤, 같은 규칙으로 평가·사이징한다
    draft_themes = {
        k
        for k in theme_keys
        if (sig := hr.stages.themes.get(k)) is None or sig.price != k or sig.price_sign == 1
    }
    llm_res = _run_llm(
        ctx, panel, rows, reg, stages, pol, cands, cards, evals, theme_keys, draft_themes, notes
    )
    if llm_res is not None:
        for lc in llm_res.cards:
            c = lc.card
            picks[c.id] = inst.for_thesis(cands, list(c.instrument_candidates), c.direction)
            evals.append(
                evaluate_card(
                    c,
                    panel,
                    hr.stages,
                    ctx.asof,
                    lev_weeks,
                    theme_keys=theme_keys,
                    leveraged_only=bool(picks[c.id]) and all(p.leverage != 1 for p in picks[c.id]),
                )
            )
    llm_cards = [] if llm_res is None else [lc.card for lc in llm_res.cards]

    # 7. 사이징 (§5.6) — 비대칭 분모는 settings.hammer.min_asymmetry_R (§9)
    divisor = st.hammer.min_asymmetry_R
    if divisor != hr.sizing.asym_divisor:
        notes.append(
            f"비대칭 분모는 settings.hammer.min_asymmetry_R({divisor:g}) 사용 — "
            f"hammer_rules.sizing.asym_divisor({hr.sizing.asym_divisor:g}) 와 다름"
        )
    sizing_rows, sizing_summary = size_all(
        [
            SizingInput(
                e.card.id,
                e.card.theme,
                e.card.status,
                e.suggestion,
                e.card.conviction,
                e.R,
                None if e.stage is None else e.stage.stage,
                e.current,
                e.card.stop,
            )
            for e in evals
        ],
        preset,
        hr.sizing,
        enabled=st.hammer.enabled,
        asym_divisor=divisor,
    )
    sizing = {s.id: s for s in sizing_rows}

    # 8. 초안 (§5.5 선택, §6.1 헤지)
    open_cards = cards + [c for c in llm_cards if c.status == "active"]
    drafts = drafts_for(rows, open_cards, ctx.asof, draft_themes)
    hedged = any(
        c.status != "closed" and c.theme == "kospi_beta" and c.direction == "short"
        for c in open_cards
    )
    if reg.label == regime.RISK_OFF:
        hedge = None if hedged else hedge_draft(panel, ctx.asof, lev_weeks, theme_keys)
        if hedge is not None:
            drafts.append(hedge)
        elif hedged:
            notes.append("Risk-Off: kospi_beta 숏 가설 카드가 이미 있어 헤지 초안은 만들지 않음")
        else:
            notes.append("Risk-Off 헤지 가설 초안을 만들지 못함 (KOSPI 결측)")

    # 9. 저장
    out = ctx.output_dir
    write_csv(dash, out / TABLES["macro_dashboard"])
    llm_ids = {c.id for c in llm_cards}
    status = _status_frame(evals, sizing, picks, llm_ids)
    write_csv(status, out / TABLES["hammer_status"])
    write_csv(cands, out / TABLES["instrument_candidates"])
    write_csv(_stages_frame(stages), out / TABLES["theme_stages"])
    write_csv(_regime_frame(reg), out / TABLES["regime_components"])
    write_csv(policy.checks_frame(pol), out / TABLES["policy_checks"])
    review = {e.card.id: review_log_entry(e, ctx.asof, sizing[e.card.id].weight) for e in evals}
    _write_text(out / REVIEW_LOG, _review_yaml(review))
    draft_files = _write_drafts(out / DRAFTS_DIR, drafts)

    summary = _summary(
        ctx, reg, stages, evals, sizing, sizing_summary, picks, rows, pol, cands, drafts, review
    )
    summary["draft_files"] = [f"{DRAFTS_DIR}/{n}" for n in draft_files]
    _llm_summary(summary, llm_res, ctx)
    summary["notes"] = notes
    ctx.artifacts["hammer"] = jsonable(summary)
    return ctx.artifacts["hammer"]


# --------------------------------------------------------------------------- LLM 가설 (ADR-0010)
def _run_llm(
    ctx, panel, rows, reg, stages, pol, cands, cards, evals, theme_keys, draft_themes, notes
) -> llm.HammerLlmResult | None:
    """LLM 가설 장부를 이어 쓰고 이번 호 판정을 받는다. 비활성이면 None (사용자 카드만).

    플래시(`--flash`)는 새로 부르지 않고 그날까지의 장부를 기계적 규칙으로만 평가한다 (장부도 쓰지 않음).
    """
    cfg = ctx.config
    lcfg = cfg.settings.hammer_llm
    if not lcfg.enabled:
        return None
    hr = cfg.hammer_rules
    cache_root = cfg.path(cfg.settings.paths.cache)
    flash = ctx.cadence == "flash"
    lev_weeks = cfg.settings.hammer.leveraged_max_holding_weeks
    prior = llm.load_prior(cache_root, ctx.asof, inclusive=flash)
    prior_evals = {}
    for lc in prior:
        c = lc.card
        picks = inst.for_thesis(cands, list(c.instrument_candidates), c.direction)
        prior_evals[c.id] = evaluate_card(
            c,
            panel,
            hr.stages,
            ctx.asof,
            lev_weeks,
            theme_keys=theme_keys,
            leveraged_only=bool(picks) and all(p.leverage != 1 for p in picks),
        )
    env = llm.Env(ctx.asof, panel, hr.stages, theme_keys, lev_weeks, list(cards))
    if flash:
        res = llm.HammerLlmResult()
        res.cards, res.rejected = llm.apply(prior, prior_evals, None, None, env, 0)
        res.info = {"status": "flash", "active": sorted(c.card.id for c in res.cards if c.active)}
        return res
    summary = inst.theme_summary(cands, sorted(theme_keys))
    themes = {}
    for t in sorted(theme_keys):
        sig = hr.stages.themes.get(t)
        td = cfg.instruments.themes[t]
        themes[t] = {
            **summary.get(t, {}),
            "price": None if sig is None else sig.price,
            "price_sign": 1 if sig is None else sig.price_sign,
            "keywords": list(td.underlying_keywords),
        }
    regime_view = {
        "label": reg.label,
        "score": reg.score,
        "coverage": reg.coverage,
        "components": {c.name: c.score for c in reg.components},
    }
    inputs = llm.Inputs(
        asof=ctx.asof,
        rows=rows,
        regime=jsonable(regime_view),
        stages={t: jsonable(e.to_dict()) for t, e in sorted(stages.items())},
        policy=pol,
        themes=themes,
        user_cards=list(cards),
        llm_cards=prior,
        llm_evals=prior_evals,
        drafts=drafts_for(rows, list(cards) + [lc.card for lc in prior], ctx.asof, draft_themes),
    )
    res = llm.run(
        cfg=lcfg,
        inputs=inputs,
        env=env,
        prior=prior,
        prior_evals=prior_evals,
        cache_root=cache_root,
    )
    if res.cards:
        llm.save_ledger(cache_root, ctx.asof, res.cards)
    if res.info.get("failure"):
        notes.append(f"LLM 가설 판정 건너뜀: {res.info['failure']} — 직전 장부만 이어 씀")
    return res


def _llm_summary(summary: dict[str, Any], res: llm.HammerLlmResult | None, ctx) -> None:
    """요약에 LLM 가설 출처·근거·정책 답을 additive 로 붙인다."""
    by = {} if res is None else {lc.card.id: lc for lc in res.cards}
    for t in summary["theses"]:
        lc = by.get(t["id"])
        t["source"] = "user" if lc is None else "llm"
        if lc is not None:
            t["llm"] = {
                "opened": lc.opened,
                "rationale": lc.rationale,
                "sources": lc.sources,
                "history": lc.history,
                "closed": lc.closed,
                "close_reason": lc.close_reason,
            }
    pol = {} if res is None else res.policy
    for p in summary["policy"]:
        p["llm_judgment"] = pol.get(p["key"])
    if res is None:
        summary["hammer_llm"] = {"status": "disabled"}
        return
    files = [] if ctx.cadence == "flash" else llm.write_outputs(ctx.output_dir, res)
    summary["hammer_llm"] = {**res.info, "files": files}
    summary["hammer_llm"]["sources"] = [] if res.memo is None else list(res.memo["sources"])


# --------------------------------------------------------------------------- 표
def _status_frame(evals, sizing, picks, llm_ids=frozenset()) -> pd.DataFrame:
    recs = []
    for e in sorted(evals, key=lambda x: x.card.id):
        c, s = e.card, sizing[e.card.id]
        stg = e.stage
        recs.append(
            {
                "id": c.id,
                "title": c.title,
                "source": "llm" if c.id in llm_ids else "user",
                "card_status": c.status,
                "direction": c.direction,
                "theme": c.theme,
                "ref_metric": e.ref_metric,
                "ref_source": e.ref_source or None,
                "created": c.created.isoformat(),
                "elapsed_weeks": e.elapsed_weeks,
                "max_holding_weeks": e.max_weeks,
                "entry_ref": c.entry_ref,
                "target": c.target,
                "stop": c.stop,
                "current": e.current,
                "current_date": e.current_date,
                "pnl": e.pnl,
                "pnl_points": e.pnl_points,
                "R": e.R,
                "stop_hit": e.stop_hit,
                "target_hit": e.target_hit,
                "falsified": e.falsified,
                "falsification": rule_summary(e.results),
                "stage": None if stg is None else stg.stage,
                "stage_label": None if stg is None else stg.label,
                "stage_confidence": None if stg is None else stg.confidence,
                "conviction": c.conviction,
                "suggestion": e.suggestion,
                "suggestion_label": SUGGESTION_LABELS[e.suggestion],
                "reasons": "; ".join(e.reasons),
                "base": s.base,
                "conv_mult": s.conv_mult,
                "asym_mult": s.asym_mult,
                "stage_mult": s.stage_mult,
                "raw_weight": s.raw,
                "risk_cap": s.risk_cap,
                "per_thesis_cap": s.per_thesis_cap,
                "theme_scale": s.theme_scale,
                "total_scale": s.total_scale,
                "weight": s.weight,
                "binding": s.binding,
                "sizing_notes": "; ".join(s.reasons),
                "instruments": "; ".join(
                    f"{p.ticker} {p.name} ({p.leverage:+d}x)" for p in picks[c.id]
                ),
                "notes": "; ".join(e.notes),
            }
        )
    cols = [
        "id", "title", "source", "card_status", "direction", "theme", "ref_metric", "ref_source", "created",
        "elapsed_weeks", "max_holding_weeks", "entry_ref", "target", "stop", "current",
        "current_date", "pnl", "pnl_points", "R", "stop_hit", "target_hit", "falsified", "falsification",
        "stage", "stage_label", "stage_confidence", "conviction", "suggestion", "suggestion_label",
        "reasons", "base", "conv_mult", "asym_mult", "stage_mult", "raw_weight", "risk_cap",
        "per_thesis_cap", "theme_scale", "total_scale", "weight", "binding", "sizing_notes",
        "instruments", "notes",
    ]  # fmt: skip
    df = pd.DataFrame(recs, columns=cols)
    df["stage"] = df["stage"].astype("Int64")
    return df


def _stages_frame(stages) -> pd.DataFrame:
    recs = [
        {
            "theme": t,
            "stage": e.stage,
            "label": e.label,
            "hint": e.hint,
            "confidence": e.confidence,
            "trend_gap_pct": e.signals.get("trend_gap_pct"),
            "surge_z": e.signals.get("surge_z"),
            "crowding_z": e.signals.get("crowding_z"),
            "fundamental_score": e.signals.get("fundamental_score"),
            "evidence": "; ".join(e.evidence),
            "missing": "; ".join(e.missing),
        }
        for t, e in sorted(stages.items())
    ]
    df = pd.DataFrame(recs)
    if len(df):
        df["stage"] = df["stage"].astype("Int64")
    return df


def _regime_frame(reg: regime.RegimeResult) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "component": c.name,
                "weight": c.weight,
                "available": c.available,
                "stress_z": c.stress_z,
                "score": c.score,
                "as_of": c.as_of,
                "note": c.note,
            }
            for c in reg.components
        ]
    )


def _review_yaml(review: dict[str, Any]) -> str:
    header = (
        "# 이번 호 가설 카드 review_log 추가 항목 (자동 생성). 카드 파일은 고치지 않았다.\n"
        "# 확인 후 각 카드의 review_log 에 붙여 넣는다. status 는 상태 제안(검토 대상)이다.\n"
    )
    body = yaml.safe_dump(jsonable(review), allow_unicode=True, sort_keys=True, width=100)
    return header + (body if review else "{}\n")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_drafts(folder: Path, drafts) -> list[str]:
    """이전 실행의 초안을 지우고 다시 쓴다 (같은 입력 → 같은 폴더 내용)."""
    if folder.is_dir():
        for p in folder.glob("*.yaml"):
            p.unlink()
    names = []
    for card in sorted(drafts, key=lambda c: c.id):
        name = f"{card.id}.yaml"
        _write_text(folder / name, card_yaml(card))
        names.append(name)
    return names


# --------------------------------------------------------------------------- 요약
def _summary(
    ctx, reg, stages, evals, sizing, sizing_summary, picks, rows, pol, cands, drafts, review
):
    active = [e for e in evals if e.card.status == "active"]
    flags = [{"id": r.id, "z": r.z} for r in rows if r.imbalance]
    return {
        "asof": ctx.asof.isoformat(),
        "enabled": ctx.config.settings.hammer.enabled,
        "risk_preset": ctx.config.settings.risk_preset,
        "regime": {
            "label": reg.label,
            "label_for_allocation": reg.label_for_allocation,
            "score": reg.score,
            "coverage": reg.coverage,
            "thresholds": reg.thresholds,
            "scale": "구성요소 점수 = clip(50 + "
            f"{ctx.config.hammer_rules.regime.score_per_z:g} × 스트레스 Z, 0, 100), 가중 평균",
            "components": {
                c.name: {
                    "weight": c.weight,
                    "stress_z": c.stress_z,
                    "score": c.score,
                    "available": c.available,
                    "as_of": c.as_of,
                    "note": c.note,
                }
                for c in reg.components
            },
            "excluded": reg.excluded,
            "notes": reg.notes,
            "hedge_suggested": reg.label == regime.RISK_OFF,
        },
        "themes": {t: e.to_dict() for t, e in sorted(stages.items())},
        "theses": [
            {
                "id": e.card.id,
                "title": e.card.title,
                "card_status": e.card.status,
                "direction": e.card.direction,
                "theme": e.card.theme,
                "hypothesis": e.card.hypothesis.strip(),
                "evidence": list(e.card.evidence),
                "catalysts": list(e.card.catalysts),
                "ref_metric": e.ref_metric,
                "entry_ref": e.card.entry_ref,
                "target": e.card.target,
                "stop": e.card.stop,
                "current": e.current,
                "current_date": e.current_date,
                "pnl": e.pnl,
                "pnl_points": e.pnl_points,
                "ref_sign": e.card.ref_sign,
                "R": e.R,
                "falsified": e.falsified,
                "falsification": [r.to_dict() for r in e.results],
                "elapsed_weeks": e.elapsed_weeks,
                "max_holding_weeks": e.max_weeks,
                "stage": None if e.stage is None else e.stage.to_dict(),
                "conviction": e.card.conviction,
                "suggestion": e.suggestion,
                "suggestion_label": SUGGESTION_LABELS[e.suggestion],
                "reasons": e.reasons,
                "notes": e.notes,
                "weight": sizing[e.card.id].weight,
                "sizing": sizing[e.card.id].to_dict(),
                "instruments": [p.to_dict() for p in picks[e.card.id]],
            }
            for e in sorted(evals, key=lambda x: x.card.id)
        ],
        "active_theses": [e.card.id for e in sorted(active, key=lambda x: x.card.id)],
        "proposed_weight": sizing_summary["total_weight"],
        "sizing": sizing_summary,
        "dashboard": {
            "rows": len(rows),
            "imbalance_flags": flags,
            "missing": [r.id for r in rows if r.status == "missing"],
            "short_history": [r.id for r in rows if r.short_history],
            "stale": [r.id for r in rows if r.stale],
        },
        "policy": [p.to_dict() for p in pol],
        "instruments": {
            "themes": inst.theme_summary(cands, sorted(ctx.config.instruments.themes)),
            "notices": [inst.LEVERAGED_ETP_NOTICE, inst.ETN_NOTICE],
        },
        "drafts": [d.id for d in sorted(drafts, key=lambda c: c.id)],
        "review_log": review,
        "tables": dict(TABLES),
        "review_log_file": REVIEW_LOG,
    }
