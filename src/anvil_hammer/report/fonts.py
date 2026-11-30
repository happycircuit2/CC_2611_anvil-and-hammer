"""보고서 한글 폰트 해석 — 차트(matplotlib)와 HTML(WeasyPrint)이 같은 폰트를 쓰게 한다.

우선순위: ① 프로젝트 폰트 폴더 `templates/fonts/*.{ttf,otf}` (있으면 addfont 로 등록, HTML 은 @font-face 로 같은 파일 사용)
② 설치된 선호 폰트(`settings.report.font` → Noto Sans KR → Noto Sans CJK KR → Pretendard → NanumGothic → Malgun Gothic)
③ 그 밖에 한글 글리프를 가진 설치 폰트. 모두 **실제로 한글 글리프가 있는지** 확인한다. 하나도 없으면 두부(□) 글자로
조용히 깨진 PDF 를 만들지 않고 `FontUnavailable` 로 실패한다 (설치 방법은 docs/adr/0005 및 CLAUDE.md).
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path

from matplotlib import font_manager
from matplotlib.ft2font import FT2Font

from anvil_hammer.errors import AnvilHammerError

PREFERRED = [
    "Noto Sans KR", "Noto Sans CJK KR", "Pretendard", "NanumGothic", "Malgun Gothic",
    "Source Han Sans KR", "WenQuanYi Zen Hei",
]  # fmt: skip
#: 서로 다른 글리프 6개를 가진 폰트만 한글 폰트로 본다 (블록 대표 글리프 하나를 전부에 매핑하는 폰트 배제)
HANGUL_PROBE = "가한글모루망"
#: 모든 코드포인트를 '블록 대표 글리프'로 채우는 대체용 폰트 (matplotlib 이 번들) — 실제 글자가 아니다
NOT_REAL_FONTS = ("last resort",)
INSTALL_HINT = (
    "한글 폰트가 필요합니다 — Debian/Ubuntu: apt-get install -y fonts-noto-cjk "
    "(또는 templates/fonts/ 에 NotoSansKR .ttf/.otf 를 둡니다)"
)


class FontUnavailable(AnvilHammerError):
    """한글 글리프를 가진 폰트를 찾지 못함."""


@dataclass(frozen=True)
class FontChoice:
    family: str
    path: str
    bundled: bool  # 프로젝트 templates/fonts 의 파일 (HTML 은 @font-face 로 같은 파일을 쓴다)


def has_hangul(path: str) -> bool:
    try:
        font = FT2Font(path)
        ids = {font.get_char_index(ord(ch)) for ch in HANGUL_PROBE}
        return 0 not in ids and len(ids) == len(HANGUL_PROBE)
    except (OSError, RuntimeError, ValueError):
        return False


@functools.lru_cache(maxsize=8)
def resolve(preferred: str | None = None, extra_dir: str | None = None) -> FontChoice:
    if extra_dir and Path(extra_dir).is_dir():
        for p in sorted(Path(extra_dir).glob("*")):
            if p.suffix.lower() in (".ttf", ".otf") and has_hangul(str(p)):
                font_manager.fontManager.addfont(str(p))
                return FontChoice(
                    font_manager.FontProperties(fname=str(p)).get_name(), str(p), True
                )
    by_name: dict[str, str] = {}
    for f in sorted(
        font_manager.fontManager.ttflist,
        key=lambda f: (f.name, f.weight != 400, f.style != "normal", f.fname),
    ):
        if any(bad in f.name.lower() for bad in NOT_REAL_FONTS):
            continue
        by_name.setdefault(f.name, f.fname)
    for name in ([preferred] if preferred else []) + PREFERRED:
        path = by_name.get(name)
        if path and has_hangul(path):
            return FontChoice(name, path, False)
    for name, path in by_name.items():
        if has_hangul(path):
            return FontChoice(name, path, False)
    raise FontUnavailable(INSTALL_HINT)
