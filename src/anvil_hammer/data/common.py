"""어댑터 공통 도우미: 실행 환경(`SourceEnv`), raw 캐시 우선 조회, 숫자 정규화."""

from __future__ import annotations

import contextlib
import io
import logging
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import requests

from anvil_hammer.config import FetchConfig, get_api_key
from anvil_hammer.data.http import HttpClient, HttpSettings, default_sleep
from anvil_hammer.data.store import ParquetCache, RawStore
from anvil_hammer.errors import DataSourceError

log = logging.getLogger(__name__)

#: 숨긴 표준출력에 이 낱말이 있으면 (내용은 빼고) 경고만 남긴다
_STDOUT_ALERT = ("실패", "비밀번호", "오류", "error", "Error")


@contextlib.contextmanager
def quiet_stdout(source: str) -> Iterator[None]:
    """서드파티 라이브러리의 print 출력을 숨긴다.

    pykrx 는 KRX 로그인(import 시점·세션 만료 시) 때 로그인 ID 를 표준출력에 그대로 찍는다. 자격 증명이
    로그·터미널에 남지 않도록 출력을 버리고, 실패 신호가 있으면 내용 없이 경고만 남긴다.
    pykrx 호출은 순차 실행이므로 전역 sys.stdout 교체로 충분하다.
    """
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            yield
    finally:
        text = buf.getvalue()
        if text:
            if any(w in text for w in _STDOUT_ALERT):
                log.warning(
                    "%s: 라이브러리 출력에 실패 신호가 있음 (자격 증명 보호를 위해 내용 생략)",
                    source,
                )
            else:
                log.debug("%s: 라이브러리 표준출력 %d줄 숨김", source, text.count("\n"))


#: 원천 이름 → 키 환경변수 (`config.Settings.api_keys_env` 로 덮어쓸 수 있다)
DEFAULT_KEY_ENV = {
    "dart": "DART_API_KEY",
    "ecos": "ECOS_API_KEY",
    "fred": "FRED_API_KEY",
    "krx": "KRX_API_KEY",
}


@dataclass
class SourceEnv:
    """어댑터가 공유하는 실행 환경. 테스트에서는 가짜 세션·sleep 을 주입한다."""

    raw: RawStore | None = None
    cache: ParquetCache | None = None
    fetch: FetchConfig = field(default_factory=FetchConfig)
    manual_dir: Path | None = None
    key_env: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_KEY_ENV))
    session_factory: Callable[[], Any] = requests.Session
    sleep: Callable[[float], None] = default_sleep
    #: 스냅샷형 원천(현재 시점 자료만 주는 원천)이 asof 와 맞는지 판단할 때만 쓴다
    today: Callable[[], date] = date.today
    #: 선택 의존성 모듈 로더 (테스트에서 가짜 pykrx·FinanceDataReader 주입)
    importer: Callable[[str], Any] | None = None
    _clients: dict[str, HttpClient] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def http_settings(self) -> HttpSettings:
        h = self.fetch.http
        return HttpSettings(timeout=h.timeout_sec, max_retries=h.max_retries, backoff=h.backoff_sec)

    def api_key(self, api: str) -> str:
        """키 환경변수를 읽는다. 없으면 `MissingCredentialError` (체인이 다음 원천으로 넘어감)."""
        return get_api_key(self.key_env.get(api, DEFAULT_KEY_ENV[api]))

    def client(self, api: str, secrets: Sequence[str] = ()) -> HttpClient:
        """원천(api)별 HTTP 클라이언트 (호출 간격 제한을 공유하기 위해 재사용)."""
        with self._lock:
            return self._client_locked(api, secrets)

    def _client_locked(self, api: str, secrets: Sequence[str]) -> HttpClient:
        c = self._clients.get(api)
        if c is None:
            c = HttpClient(
                api,
                secrets=secrets,
                settings=self.http_settings,
                min_interval=self.fetch.http.min_interval_sec.get(api, 0.0),
                session_factory=self.session_factory,
                sleep=self.sleep,
            )
            self._clients[api] = c
        return c

    def import_optional(self, module: str, source: str) -> Any:
        """선택 의존성(pykrx, FinanceDataReader)을 불러온다. 없으면 `DataSourceError`."""
        try:
            with quiet_stdout(source):  # pykrx 는 import 시점에 로그인하며 로그인 ID 를 print 한다
                if self.importer is not None:
                    return self.importer(module)
                import importlib

                return importlib.import_module(module)
        except ImportError as exc:
            raise DataSourceError(
                source, f"{module} 미설치 ({exc.name}) — pip install -e '.[sources]'"
            ) from None
        except (ValueError, OSError) as exc:
            # pykrx 는 import 시점에 KRX 로그인을 시도한다 — 응답이 깨지면 JSON 오류 등이 import 에서 난다.
            # 메시지에 자격 증명이 섞일 수 있어 예외 형식만 남기고 다음 원천으로 넘어가게 한다.
            raise DataSourceError(
                source, f"{module} 불러오기 실패 ({type(exc).__name__}) — KRX 로그인 응답 확인"
            ) from None


def parallel_map(fn: Callable[[Any], Any], items: Iterable[Any], workers: int) -> list[Any]:
    """순서를 지키는 병렬 map. 첫 예외는 남은 작업을 취소하고 그대로 올린다.

    결과 순서가 입력 순서와 같으므로 병렬 여부와 관계없이 산출물은 결정적이다.
    """
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(fn, x) for x in items]
        try:
            return [f.result() for f in futures]
        except BaseException:
            for f in futures:
                f.cancel()
            raise


def raw_cached(
    env: SourceEnv, source: str, asof: date, name: str, fetch: Callable[[], bytes]
) -> bytes:
    """raw 저장소에 같은 asof·이름의 원본이 있으면 그것을, 없으면 호출 후 저장해 돌려준다.

    재실행을 결정적으로 만들고(같은 원본 → 같은 결과) 호출 한도를 아낀다.
    실패한 응답은 저장하지 않는다(호출자가 성공 판정 후 바이트를 돌려줄 때만 저장).
    """
    if env.raw is not None:
        hit = env.raw.load_bytes(source, asof, name)
        if hit is not None:
            return hit
    payload = fetch()
    if env.raw is not None:
        env.raw.save_bytes(source, asof, name, payload)
    return payload


def to_number(values: pd.Series) -> pd.Series:
    """'1,234', '-', '', None → float. 원천의 문자열 숫자를 정규화한다."""
    s = values.astype("object").where(values.notna(), None)
    s = s.map(lambda v: v.replace(",", "").strip() if isinstance(v, str) else v)
    s = s.replace({"": None, "-": None, ".": None})
    return pd.to_numeric(s, errors="coerce").astype("float64")


def weekdays_back(asof: date, limit: int) -> Iterator[date]:
    """asof 부터 거꾸로 평일을 최대 `limit` 개 (휴장일은 원천의 빈 응답으로 판별)."""
    d, n = asof, 0
    while n < limit:
        if d.weekday() < 5:
            yield d
            n += 1
        d -= timedelta(days=1)


def years_before(asof: date, k: int) -> date:
    try:
        return asof.replace(year=asof.year - k)
    except ValueError:  # 2월 29일
        return asof.replace(year=asof.year - k, day=28)


def sort_frame(df: pd.DataFrame, keys: Sequence[str]) -> pd.DataFrame:
    """결정적 정렬 (안정 정렬 + 인덱스 초기화)."""
    return df.sort_values(list(keys), kind="mergesort").reset_index(drop=True)


def add_note(df: pd.DataFrame, note: str) -> None:
    """fetch 요약에 실릴 원천 메모를 DataFrame.attrs 에 남긴다."""
    notes = list(df.attrs.get("notes", []))
    if note not in notes:
        notes.append(note)
    df.attrs["notes"] = notes
