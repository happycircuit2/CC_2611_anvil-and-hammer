"""테스트용 가짜 HTTP 세션 — 녹화 응답(tests/fixtures)을 URL 규칙으로 돌려준다 (네트워크 없음)."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import requests

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_bytes(rel: str) -> bytes:
    return (FIXTURES / rel).read_bytes()


def fixture_json(rel: str) -> Any:
    return json.loads(fixture_bytes(rel))


def corp_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("CORPCODE.xml", fixture_bytes("dart/CORPCODE.xml"))
    return buf.getvalue()


@dataclass
class FakeResponse:
    status_code: int = 200
    content: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content)


def ok(obj: Any) -> FakeResponse:
    payload = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
    return FakeResponse(200, payload)


Handler = Callable[[str, dict[str, Any], dict[str, str]], Any]


class FakeSession:
    """routes: [(URL 에 포함될 문자열, 응답 | 예외 | handler(url, params, headers))]. 첫 일치 규칙 사용."""

    def __init__(self, routes: list[tuple[str, Any]] | None = None):
        self.routes = list(routes or [])
        self.calls: list[dict[str, Any]] = []

    def add(self, needle: str, response: Any) -> FakeSession:
        self.routes.append((needle, response))
        return self

    def get(self, url: str, params: Any = None, headers: Any = None, timeout: Any = None) -> Any:
        params = dict(params or {})
        headers = dict(headers or {})
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        for needle, resp in self.routes:
            if needle in url:
                if callable(resp) and not isinstance(resp, FakeResponse):
                    resp = resp(url, params, headers)
                if isinstance(resp, Exception):
                    raise resp
                return resp
        raise requests.ConnectionError(f"no fake route for {url}")


def single_session(session: FakeSession) -> Callable[[], FakeSession]:
    """SourceEnv.session_factory 용: 모든 클라이언트가 같은 가짜 세션을 쓰게 한다."""
    return lambda: session


def make_env(tmp_path: Path, session: FakeSession, **kw: Any) -> Any:
    """가짜 세션·임시 raw/cache 를 쓰는 SourceEnv."""
    from anvil_hammer.config import FetchConfig
    from anvil_hammer.data.common import SourceEnv
    from anvil_hammer.data.store import ParquetCache, RawStore

    kw.setdefault(
        "fetch", FetchConfig(price_lookback_days=2, price_anchor_years=1, krx_index_lookback_days=3)
    )
    return SourceEnv(
        raw=RawStore(tmp_path / "raw"),
        cache=ParquetCache(tmp_path / "cache"),
        manual_dir=kw.pop("manual_dir", FIXTURES / "manual"),
        session_factory=single_session(session),
        sleep=kw.pop("sleep", lambda s: None),
        today=kw.pop("today", lambda: date(2026, 12, 4)),
        **kw,
    )


def all_raw_names(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
