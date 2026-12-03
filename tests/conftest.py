from __future__ import annotations

import shutil
import socket
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

#: 기본 테스트는 실제 키·네트워크 없이 돌아야 한다 (@pytest.mark.network 테스트만 예외)
KEY_ENVS = (
    "DART_API_KEY",
    "ECOS_API_KEY",
    "FRED_API_KEY",
    "KRX_API_KEY",
    "KRX_ID",
    "KRX_PW",
    "ANTHROPIC_API_KEY",
    "CLAUDE_API_KEY",
)


@pytest.fixture(autouse=True)
def offline(request, monkeypatch):
    """키 환경변수를 지우고 소켓 연결을 막는다. 재시도 백오프 sleep 도 없앤다."""
    if request.node.get_closest_marker("network"):
        yield
        return
    for name in KEY_ENVS:
        monkeypatch.delenv(name, raising=False)

    def blocked(*args, **kwargs):
        raise OSError("테스트 중 네트워크 차단 (@pytest.mark.network 로 표시하세요)")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    yield


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """config/, theses/, qualitative/ 를 복사한 임시 프로젝트 루트 (출력이 저장소를 더럽히지 않게)."""
    for name in ("config", "theses", "qualitative"):
        shutil.copytree(REPO / name, tmp_path / name)
    return tmp_path
