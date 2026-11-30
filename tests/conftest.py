from __future__ import annotations

import shutil
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """config/, theses/, qualitative/ 를 복사한 임시 프로젝트 루트 (출력이 저장소를 더럽히지 않게)."""
    for name in ("config", "theses", "qualitative"):
        shutil.copytree(REPO / name, tmp_path / name)
    return tmp_path
