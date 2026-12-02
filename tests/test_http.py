"""HTTP 도우미: 재시도·백오프·호출 간격·키 마스킹."""

from __future__ import annotations

import logging

import pytest
import requests

from anvil_hammer.data.http import (
    HttpClient,
    HttpSettings,
    RedactingFilter,
    install_log_redaction,
    redact,
)
from anvil_hammer.errors import DataSourceError
from fakes import FakeResponse, FakeSession, ok

SECRET = "S3cr3tKeyValue0123456789abcdef"


def client(session, **kw):
    sleeps: list[float] = []
    c = HttpClient(
        "t",
        secrets=[SECRET],
        settings=HttpSettings(timeout=5, max_retries=3, backoff=1.0),
        session=session,
        sleep=sleeps.append,
        **kw,
    )
    return c, sleeps


def test_retries_with_exponential_backoff_then_succeeds():
    seq = iter([FakeResponse(503), requests.ConnectionError("x"), FakeResponse(502), ok({"a": 1})])
    s = FakeSession([("", lambda u, p, h: next(seq))])
    c, sleeps = client(s)
    assert c.get("https://x/api").json() == {"a": 1}
    assert sleeps == [1.0, 2.0, 4.0]
    assert len(s.calls) == 4


def test_retries_on_truncated_body():
    seq = iter([requests.exceptions.ChunkedEncodingError("Connection broken"), ok({"a": 1})])
    s = FakeSession([("", lambda u, p, h: next(seq))])
    c, sleeps = client(s)
    assert c.get("https://x/api").json() == {"a": 1}
    assert sleeps == [1.0] and len(s.calls) == 2


def test_gives_up_after_max_retries():
    s = FakeSession([("", FakeResponse(500))])
    c, sleeps = client(s)
    with pytest.raises(DataSourceError, match="3회 재시도 후 실패"):
        c.get("https://x/api", label="L")
    assert len(s.calls) == 4 and sleeps == [1.0, 2.0, 4.0]


def test_client_errors_are_not_retried():
    s = FakeSession([("", FakeResponse(401, b'{"respMsg":"Unauthorized Key"}'))])
    c, sleeps = client(s)
    with pytest.raises(DataSourceError, match="HTTP 401"):
        c.get("https://x/api")
    assert len(s.calls) == 1 and sleeps == []


def test_429_honours_retry_after():
    seq = iter([FakeResponse(429, headers={"Retry-After": "7"}), ok({})])
    c, sleeps = client(FakeSession([("", lambda u, p, h: next(seq))]))
    c.get("https://x/api")
    assert sleeps == [7.0]  # Retry-After 만큼 기다렸으면 백오프를 더하지 않음


def test_accepted_status_is_returned():
    c, _ = client(FakeSession([("", FakeResponse(404))]))
    assert c.get("https://x/f.csv", accept=(404,)).status_code == 404


def test_throttle_spaces_calls():
    now = [100.0]
    c, sleeps = client(FakeSession([("", ok({}))]), min_interval=0.5, clock=lambda: now[0])
    c.get("https://x")
    c.get("https://x")
    assert sleeps == [0.5]


def test_connection_error_message_never_contains_key():
    url = f"https://opendart.fss.or.kr/api/list.json?crtfc_key={SECRET}"
    err = requests.ConnectionError(f"Max retries exceeded with url: {url}")
    c, _ = client(FakeSession([("", err)]))
    with pytest.raises(DataSourceError) as ei:
        c.get(url, params={"crtfc_key": SECRET}, label="list.json")
    assert SECRET not in str(ei.value)
    assert ei.value.__cause__ is None
    assert ei.value.__context__ is None or ei.value.__suppress_context__  # 원 예외(URL) 미연결
    assert "ConnectionError" in str(ei.value)


def test_http_error_body_is_redacted():
    body = f'{{"error": "bad api_key={SECRET}"}}'.encode()
    c, _ = client(FakeSession([("", FakeResponse(400, body))]))
    with pytest.raises(DataSourceError) as ei:
        c.get("https://x")
    assert SECRET not in str(ei.value)


@pytest.mark.parametrize(
    "text",
    [
        f"https://opendart.fss.or.kr/api/list.json?crtfc_key={SECRET}&bgn_de=1",
        f"https://api.stlouisfed.org/fred/series/observations?series_id=X&api_key={SECRET}",
        f"https://ecos.bok.or.kr/api/StatisticSearch/{SECRET}/json/kr/1/10/722Y001",
        f"{{'AUTH_KEY': '{SECRET}'}}",
        f"AUTH_KEY: {SECRET}",
    ],
)
def test_redact_patterns(text):
    assert SECRET not in redact(text, [SECRET])


def test_redact_patterns_without_known_secret():
    """키 값을 모르는 경우에도 파라미터 이름·ECOS 경로 패턴으로 가린다."""
    assert "abcdef123456" not in redact("x?crtfc_key=abcdef123456&y=1")
    assert "abcdef123456" not in redact(
        "https://ecos.bok.or.kr/api/StatisticSearch/abcdef123456/json"
    )


def test_redact_uses_env_secrets(monkeypatch):
    monkeypatch.setenv("ECOS_API_KEY", "EnvKey987654321")
    assert "EnvKey987654321" not in redact("oops EnvKey987654321 leaked")


def test_log_filter_masks_records(caplog, monkeypatch):
    monkeypatch.setenv("DART_API_KEY", SECRET)
    logger = logging.getLogger("leaky")
    handler = logging.StreamHandler()
    handler.addFilter(RedactingFilter())
    rec = logger.makeRecord(
        "leaky", logging.WARNING, __file__, 1, "GET %s", (f"/api?crtfc_key={SECRET}",), None
    )
    handler.filter(rec)
    assert SECRET not in rec.getMessage()


def test_install_log_redaction_is_idempotent():
    logger = logging.getLogger("idem")
    h = logging.StreamHandler()
    logger.addHandler(h)
    try:
        install_log_redaction(logger)
        install_log_redaction(logger)
        assert sum(isinstance(f, RedactingFilter) for f in h.filters) == 1
    finally:
        logger.removeHandler(h)


def test_parallel_map_keeps_order_and_propagates_errors():
    import time as _time

    from anvil_hammer.data.common import parallel_map

    def slow(x):
        _time.sleep(0.001 * (5 - x))
        if x == 3:
            raise ValueError("boom")
        return x * 10

    assert parallel_map(lambda x: x * 10, range(5), 4) == [0, 10, 20, 30, 40]
    with pytest.raises(ValueError, match="boom"):
        parallel_map(slow, range(5), 4)


def test_throttle_is_thread_safe():
    from anvil_hammer.data.common import parallel_map

    slept: list[float] = []
    c = HttpClient(
        "t",
        session=FakeSession([("", ok({}))]),
        min_interval=0.25,
        sleep=slept.append,
        clock=lambda: 0.0,
    )
    parallel_map(lambda _: c.get("https://x"), range(8), 4)
    assert sorted(slept) == [0.25 * k for k in range(1, 8)]  # 슬롯이 겹치지 않음
    assert c.calls == 8


def test_log_filter_redacts_tracebacks(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", SECRET)
    try:
        raise requests.ConnectionError(f"Max retries exceeded with url: /fred?api_key={SECRET}")
    except requests.ConnectionError:
        import sys

        rec = logging.getLogger("x").makeRecord(
            "x", logging.ERROR, __file__, 1, "boom", (), sys.exc_info()
        )
    RedactingFilter().filter(rec)
    out = logging.Formatter().format(rec)
    assert "ConnectionError" in out and SECRET not in out
