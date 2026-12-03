"""DART 사업보고서 원문 — LLM 정성 판정의 입력 (사양서 §4.6, ADR-0009).

`document.xml?rcept_no=` (공시서류원본파일): ZIP 안에 본문 `{rcept_no}.xml` 과 감사보고서 등 첨부 XML 이 들어 있다.
본문은 `SECTION-1/2/3` 과 `TITLE` 로 장·절이 나뉘는 DART XML(dart4.xsd)이다 (2026-12-03 실제 응답으로 확인).
재무제표·주석·상세표(수십만 자)는 판정에 쓰지 않고, 아래 장만 골라 텍스트로 바꾼다.

- 키는 쿼리 `crtfc_key` 에 실린다 → `DartApi` 클라이언트(키 마스킹)를 쓰고 raw 파일 이름은 접수번호만 쓴다.
- 호출은 종목당 1회(같은 asof 재실행은 raw 재사용). 판정 캐시가 맞으면 원문을 받지 않는다.
- 장 길이가 상한을 넘으면 앞부분만 쓰고 그 사실(원래 길이)을 함께 돌려준다 — 몰래 자르지 않는다.
"""

from __future__ import annotations

import html
import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import date

from anvil_hammer.data.common import raw_cached
from anvil_hammer.data.dart import DART_BASE, DartApi
from anvil_hammer.errors import DataSourceError

#: (표시 이름, 제목에 들어 있어야 할 글자, 수준) — 기업공시서식의 장·절 제목
SECTIONS: tuple[tuple[str, str, int], ...] = (
    ("자본금 변동사항", "자본금 변동", 2),
    ("사업의 내용", "사업의 내용", 1),
    ("배당에 관한 사항", "배당에 관한 사항", 2),
    ("이사의 경영진단 및 분석의견", "경영진단", 1),
    ("주주에 관한 사항", "주주에 관한 사항", 1),
    ("대주주 등과의 거래내용", "대주주 등과의 거래", 1),
    ("제재 등과 관련된 사항", "제재 등", 2),
)
#: 장 이름 → 길이 상한 키 ("main" 은 사업의 내용, 나머지는 "other")
MAIN_SECTION = "사업의 내용"

_TITLE = re.compile(r"<TITLE[^>]*>(.*?)</TITLE>", re.S)
_SECTION_OPEN = re.compile(r"<SECTION-(\d)[ >]")


@dataclass(frozen=True)
class Section:
    name: str
    text: str
    original_chars: int

    @property
    def truncated(self) -> bool:
        return len(self.text) < self.original_chars


def fetch_document(api: DartApi, rcept_no: str, run_asof: date) -> bytes:
    """원본파일 ZIP 바이트 (raw 캐시 우선). ZIP 이 아니면 DART 상태 메시지로 실패."""

    def call() -> bytes:
        label = f"document.xml rcept_no={rcept_no}"
        resp = api._client().get(
            f"{DART_BASE}/document.xml",
            params={"crtfc_key": api.key, "rcept_no": rcept_no},
            label=label,
        )
        payload = resp.content
        if not payload.startswith(b"PK"):
            try:
                obj = json.loads(payload)
            except ValueError:
                status = re.search(rb"<status>(\d+)</status>", payload)
                obj = {
                    "status": status.group(1).decode() if status else "?",
                    "message": "document 응답이 ZIP 아님",
                }
            api._status(obj, label)  # 키·한도 문제면 DartFatal
            raise DataSourceError(api.source, f"{label}: ZIP 이 아닌 응답")
        return payload

    return raw_cached(api.env, api.source, run_asof, f"document_{rcept_no}.zip", call)


def main_xml(payload: bytes, rcept_no: str) -> str:
    """ZIP 에서 본문 XML(`{rcept_no}.xml`)을 꺼낸다. 없으면 가장 큰 XML."""
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
            if not names:
                raise DataSourceError("dart", f"document {rcept_no}: XML 없음")
            name = f"{rcept_no}.xml" if f"{rcept_no}.xml" in names else None
            if name is None:
                name = max(names, key=lambda n: (zf.getinfo(n).file_size, n))
            raw = zf.read(name)
    except zipfile.BadZipFile as exc:
        raise DataSourceError("dart", f"document {rcept_no}: ZIP 손상 ({exc})") from None
    for enc in ("utf-8", "euc-kr"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def to_text(fragment: str) -> str:
    """DART XML 조각 → 읽을 수 있는 평문 (표는 셀을 ' | ' 로 잇는다)."""
    x = re.sub(r"<(TABLE|TABLE-GROUP)[^>]*>", "\n", fragment)
    x = re.sub(r"</(P|TR|TITLE|TABLE)>|<PGBRK[^>]*>|<BR\s*/?>", "\n", x)
    x = re.sub(r"</(TD|TH|TE|TU)>", " | ", x)
    x = re.sub(r"<[^>]+>", "", x)
    x = html.unescape(x)
    x = re.sub(r"[ \t 　]+", " ", x)
    x = re.sub(r" *\n[ \n]*", "\n", x)
    return x.strip()


def split_sections(xml: str) -> list[tuple[int, str, str]]:
    """(수준, 제목, 본문 XML) 목록. 각 절은 다음 같은 수준 이상의 절이 시작되기 전까지."""
    starts = [(m.start(), int(m.group(1))) for m in _SECTION_OPEN.finditer(xml)]
    out = []
    for i, (pos, lvl) in enumerate(starts):
        end = len(xml)
        for pos2, lvl2 in starts[i + 1 :]:
            if lvl2 <= lvl:
                end = pos2
                break
        body = xml[pos:end]
        m = _TITLE.search(body)
        title = " ".join(to_text(m.group(1)).split()) if m else ""
        out.append((lvl, title, body))
    return out


def select_sections(xml: str, main_chars: int, other_chars: int) -> list[Section]:
    """판정에 쓰는 장만 골라 평문으로 (정해진 순서, 장마다 길이 상한). 찾지 못한 장은 빠진다."""
    found = split_sections(xml)
    picked: list[Section] = []
    for name, needle, level in SECTIONS:
        hit = next((b for lvl, t, b in found if lvl == level and needle in t), None)
        if hit is None:  # 서식 차이(예: 금융업) — 수준을 가리지 않고 한 번 더 찾는다
            hit = next((b for _, t, b in found if needle in t), None)
        if hit is None:
            continue
        text = to_text(hit)
        cap = main_chars if name == MAIN_SECTION else other_chars
        picked.append(Section(name, text[:cap], len(text)))
    return picked
