"""Claude API 공통 — 키 읽기와 클라이언트 생성 (ADR-0009·0010).

키는 환경변수에서만 읽는다(`config.get_api_key`). 여러 이름(ANTHROPIC_API_KEY, CLAUDE_API_KEY)을 앞에서부터 본다.
SDK 는 선택 의존성 `.[llm]` 이라 여기서 늦게 import 한다 (없으면 ImportError).
"""

from __future__ import annotations

from typing import Any

from anvil_hammer.config import get_api_key
from anvil_hammer.errors import MissingCredentialError

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def resolve_key(envs: list[str]) -> str:
    for name in envs:
        try:
            return get_api_key(name)
        except MissingCredentialError:
            continue
    raise MissingCredentialError(" / ".join(envs))


def anthropic_client(envs: list[str], timeout: float) -> Any:
    key = resolve_key(envs)
    import anthropic  # 선택 의존성 (.[llm])

    return anthropic.Anthropic(api_key=key, timeout=timeout, max_retries=2)


def is_sdk_error(exc: BaseException) -> bool:
    """anthropic SDK 가 던진 오류인지 (우리 코드의 버그와 구분)."""
    return type(exc).__module__.startswith("anthropic")


def is_auth_error(exc: BaseException) -> bool:
    return type(exc).__name__ in ("AuthenticationError", "PermissionDeniedError")
