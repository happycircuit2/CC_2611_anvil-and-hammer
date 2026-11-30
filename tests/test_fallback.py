from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from anvil_hammer.data.base import DataSource, FallbackChain
from anvil_hammer.data.schemas import MACRO
from anvil_hammer.errors import DataSourceError, DataUnavailable, MissingCredentialError

ASOF = date(2026, 11, 30)


def _macro() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.to_datetime([ASOF]),
            "series_id": ["usdkrw"],
            "value": [1430.0],
            "source": ["x"],
        }
    )


class Fake(DataSource):
    dataset = "macro"
    schema = MACRO

    def __init__(self, name: str, behavior):
        self.name = name
        self.behavior = behavior
        self.calls = 0

    def _fetch(self, asof, **params):
        self.calls += 1
        if isinstance(self.behavior, Exception):
            raise self.behavior
        return self.behavior


def test_primary_success_skips_fallback():
    a, b = Fake("a", _macro()), Fake("b", _macro())
    res = FallbackChain("macro", [a, b]).fetch(ASOF)
    assert res.source == "a" and not res.used_fallback and b.calls == 0


def test_falls_back_on_source_error_and_schema_error():
    bad_schema = Fake("broken", pd.DataFrame({"x": [1]}))
    down = Fake("down", DataSourceError("down", "HTTP 503"))
    ok = Fake("ok", _macro())
    res = FallbackChain("macro", [down, bad_schema, ok]).fetch(ASOF)
    assert res.source == "ok"
    assert [a.source for a in res.provenance] == ["down", "broken", "ok"]
    assert res.used_fallback
    assert "HTTP 503" in res.provenance[0].reason
    assert "SchemaError" in res.provenance[1].reason


def test_missing_credential_falls_back():
    res = FallbackChain(
        "macro", [Fake("keyed", MissingCredentialError("FRED_API_KEY")), Fake("free", _macro())]
    ).fetch(ASOF)
    assert res.source == "free"


def test_all_fail_raises_data_unavailable():
    chain = FallbackChain("macro", [Fake("a", DataSourceError("a", "timeout"))])
    with pytest.raises(DataUnavailable, match="timeout") as ei:
        chain.fetch(ASOF)
    assert ei.value.attempts == [("a", "DataSourceError: [a] timeout")]


def test_unexpected_errors_propagate():
    with pytest.raises(ZeroDivisionError):
        FallbackChain("macro", [Fake("a", ZeroDivisionError())]).fetch(ASOF)


def test_chain_validation():
    with pytest.raises(ValueError):
        FallbackChain("macro", [])
    other = Fake("p", _macro())
    other.dataset = "prices"
    with pytest.raises(ValueError, match="섞임"):
        FallbackChain("macro", [other])
