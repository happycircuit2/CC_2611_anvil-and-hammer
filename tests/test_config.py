from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import yaml

from anvil_hammer.config import (
    ThesisCard,
    get_api_key,
    load_config,
    load_qualitative,
    load_theses,
)
from anvil_hammer.errors import ConfigError, MissingCredentialError


def test_repo_config_loads(project: Path):
    cfg = load_config(project)
    assert cfg.settings.asof == date(2026, 11, 30)
    assert cfg.settings.risk_preset == "balanced"
    assert cfg.preset.per_thesis_cap == 0.08
    assert cfg.anvil_rules.gates.roe_mean_min == 0.12
    assert "usdkrw" in cfg.instruments.themes
    assert "us_kr_rate_gap" in cfg.hammer_rules.indicator_ids()


def test_overrides_apply(project: Path):
    cfg = load_config(project, asof=date(2027, 3, 31), risk_preset="conservative")
    assert cfg.settings.asof == date(2027, 3, 31)
    assert cfg.preset.hammer_total_cap == 0.10
    assert cfg.preset.leveraged_cap == 0.0


@pytest.mark.parametrize(
    ("preset", "cap", "loss", "total", "lev", "corr"),
    [
        ("conservative", 0.05, 0.005, 0.10, 0.00, 0.06),
        ("balanced", 0.08, 0.010, 0.20, 0.05, 0.12),
        ("aggressive", 0.12, 0.015, 0.25, 0.10, 0.15),
    ],
)
def test_presets_match_spec_table(project, preset, cap, loss, total, lev, corr):
    p = load_config(project).hammer_rules.sizing.presets[preset]
    assert (p.per_thesis_cap, p.loss_per_thesis, p.hammer_total_cap) == (cap, loss, total)
    assert (p.leveraged_cap, p.correlated_cap) == (lev, corr)


def _edit(path: Path, fn) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def test_weights_must_sum_to_one(project: Path):
    _edit(project / "config/anvil_rules.yaml", lambda d: d["weights"].update(value=0.5))
    with pytest.raises(ConfigError, match="가중치 합"):
        load_config(project)


def test_unknown_key_rejected(project: Path):
    _edit(project / "config/settings.yaml", lambda d: d.update(typo_key=1))
    with pytest.raises(ConfigError, match="typo_key"):
        load_config(project)


def test_missing_file(project: Path):
    (project / "config/instruments.yaml").unlink()
    with pytest.raises(ConfigError, match="설정 파일 없음"):
        load_config(project)


def test_example_thesis_and_template(project: Path):
    cards = load_theses(project / "theses")
    assert [c.id for c in cards] == ["H-EXAMPLE"]
    assert cards[0].status == "draft"
    assert load_qualitative(project / "qualitative") == {}  # _template 은 건너뜀


def _card(**kw) -> dict:
    base = dict(
        id="H-1",
        title="t",
        created="2026-11-30",
        status="active",
        direction="long",
        theme="usdkrw",
        hypothesis="h",
        falsification=[{"metric": "usdkrw", "rule": "x"}],
        entry_ref=100,
        target=130,
        stop=90,
        conviction=2,
        max_holding_weeks=8,
    )
    base.update(kw)
    return base


def test_thesis_price_order():
    ThesisCard.model_validate(_card())
    ThesisCard.model_validate(_card(direction="short", target=80, stop=110))
    with pytest.raises(ValueError, match="stop < entry_ref < target"):
        ThesisCard.model_validate(_card(stop=120))
    with pytest.raises(ValueError):
        ThesisCard.model_validate(_card(falsification=[]))  # 반증 조건 필수


def test_get_api_key(monkeypatch):
    monkeypatch.delenv("DART_API_KEY", raising=False)
    with pytest.raises(MissingCredentialError, match="DART_API_KEY"):
        get_api_key("DART_API_KEY")
    monkeypatch.setenv("DART_API_KEY", " secret ")
    assert get_api_key("DART_API_KEY") == "secret"
