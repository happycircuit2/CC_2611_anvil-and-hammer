"""HTTP 도우미 — 타임아웃, 지수 백오프 재시도, 호출 간격 제한, API 키 마스킹 (사양서 §3.1).

키 노출 방지 규칙
- DART(`crtfc_key`)·FRED(`api_key`)는 쿼리, ECOS 는 URL 경로, KRX 는 `AUTH_KEY` 헤더에 키를 싣는다.
- 이 모듈 밖으로 나가는 모든 문자열(예외 메시지, 로그)은 `redact()` 를 거친다.
- requests 예외는 메시지에 전체 URL(=키)을 담으므로, 원 예외를 연결하지 않고(`from None`)
  마스킹한 메시지로 `DataSourceError` 를 새로 만든다.
- `response.url` 은 저장·로그하지 않는다. raw 파일 이름은 호출자가 논리적 이름으로 정한다.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import requests

from anvil_hammer.errors import DataSourceError

log = logging.getLogger(__name__)

#: 키를 싣는 것으로 알려진 쿼리·헤더 이름. 값이 무엇이든 가린다.
_KEY_PARAM_RE = re.compile(
    r"(?i)\b(crtfc_key|api_key|apikey|serviceKey|AUTH_KEY|auth_key)(['\"]?\s*[=:]\s*['\"]?)([^&\s'\",}]+)"
)
#: ECOS 는 키가 경로에 들어간다: /api/{Service}/{KEY}/json/...
_ECOS_PATH_RE = re.compile(r"(ecos\.bok\.or\.kr/api/[A-Za-z]+/)([^/\s]+)(/)")
MASK = "***"

#: 키 값 자체를 가리기 위해 참조하는 환경변수 (config.Settings.api_keys_env 기본값과 같다)
KEY_ENV_NAMES = ("DART_API_KEY", "ECOS_API_KEY", "FRED_API_KEY", "KRX_API_KEY")


def _env_secrets() -> list[str]:
    return [v for v in (os.environ.get(n, "").strip() for n in KEY_ENV_NAMES) if len(v) >= 4]


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """문자열에서 API 키를 가린다.

    1) 알려진 키 값(인자 + 환경변수)을 그대로 치환, 2) 키 파라미터 패턴, 3) ECOS 경로 키.
    """
    out = str(text)
    for s in sorted({*secrets, *_env_secrets()}, key=len, reverse=True):
        if s and len(s) >= 4:
            out = out.replace(s, MASK)
    out = _KEY_PARAM_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", out)
    out = _ECOS_PATH_RE.sub(lambda m: f"{m.group(1)}{MASK}{m.group(3)}", out)
    return out


class RedactingFilter(logging.Filter):
    """로그 레코드의 메시지·인자에서 키를 가린다 (urllib3 DEBUG 로그 등 방어)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 — 포맷 실패 시 원문 그대로 두지 않는다
            msg = str(record.msg)
        record.msg = redact(msg)
        record.args = None
        if record.exc_info:
            # exc_text 는 핸들러가 포맷할 때 채워지므로, 여기서 미리 만들어 가린 뒤 exc_info 를 비운다
            record.exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_info = None
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


def install_log_redaction(logger: logging.Logger | None = None) -> None:
    """루트(또는 지정) 로거의 모든 핸들러에 `RedactingFilter` 를 붙인다 (중복 설치 안 함)."""
    target = logger or logging.getLogger()
    for handler in target.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())


def default_sleep(seconds: float) -> None:
    """`time.sleep` 를 호출 시점에 찾는다 (테스트에서 바꿔 끼울 수 있게)."""
    time.sleep(seconds)


@dataclass(frozen=True)
class HttpSettings:
    timeout: float = 30.0  #: 연결·읽기 각각의 초
    max_retries: int = 3  #: 재시도 횟수 (최초 1회 + 최대 3회)
    backoff: float = 1.0  #: 1, 2, 4초 … (지수 백오프)
    max_backoff: float = 30.0


RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class HttpClient:
    """원천 하나에 대한 HTTP 클라이언트.

    - `min_interval` 초 간격으로 호출을 제한한다 (원천별 호출 한도 대응). 여러 스레드가 함께 써도
      호출 시각 슬롯을 잠금으로 배정하므로 간격이 지켜진다.
    - 연결 오류·타임아웃·429·5xx 는 지수 백오프로 재시도, 그 밖의 4xx 는 바로 실패.
    - 실패는 모두 마스킹된 메시지의 `DataSourceError` 로 바뀐다.
    - `session` 을 주면 그것을 공유하고, 아니면 스레드마다 `session_factory()` 로 세션을 만든다.
    """

    def __init__(
        self,
        source: str,
        *,
        secrets: Iterable[str] = (),
        settings: HttpSettings | None = None,
        min_interval: float = 0.0,
        session: Any | None = None,
        session_factory: Callable[[], Any] = requests.Session,
        sleep: Callable[[float], None] = default_sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.source = source
        self._secrets = tuple(s for s in secrets if s)
        self.settings = settings or HttpSettings()
        self.min_interval = min_interval
        self._shared = session
        self._factory = session_factory
        self._local = threading.local()
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._next_slot = float("-inf")
        self.calls = 0

    @property
    def session(self) -> Any:
        if self._shared is not None:
            return self._shared
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = self._local.session = self._factory()
        return sess

    def redact(self, text: str) -> str:
        return redact(text, self._secrets)

    def _fail(self, what: str, detail: str) -> DataSourceError:
        return DataSourceError(self.source, self.redact(f"{what}: {detail}"))

    def _throttle(self) -> None:
        with self._lock:
            self.calls += 1
            if self.min_interval <= 0:
                return
            now = self._clock()
            start = max(now, self._next_slot)
            self._next_slot = start + self.min_interval
        if start > now:
            self._sleep(start - now)

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        label: str = "",
        accept: Iterable[int] = (),
    ) -> requests.Response:
        """GET 요청. `label` 은 로그·오류에 URL 대신 쓰는 논리적 이름 (키 없음).

        `accept` 에 든 상태 코드(예: 파일 없음 404)는 오류로 보지 않고 응답을 그대로 돌려준다.
        """
        accepted = frozenset(accept)
        what = label or "요청"
        s = self.settings
        last_reason = ""
        waited = False  # 직전 응답의 Retry-After 만큼 이미 기다렸으면 백오프를 건너뛴다
        for attempt in range(s.max_retries + 1):
            if attempt and not waited:
                delay = min(s.backoff * (2 ** (attempt - 1)), s.max_backoff)
                log.info(
                    "%s: %s 재시도 %d/%d (%.1fs 후)",
                    self.source,
                    what,
                    attempt,
                    s.max_retries,
                    delay,
                )
                self._sleep(delay)
            waited = False
            self._throttle()
            try:
                resp = self.session.get(
                    url,
                    params=dict(params) if params else None,
                    headers=dict(headers) if headers else None,
                    timeout=(s.timeout, s.timeout),
                )
            except (
                requests.Timeout,
                requests.ConnectionError,
                # 본문을 받다 연결이 끊긴 경우 — 일시 장애라 재시도한다 (2026-12 백테스트 수집에서 발생)
                requests.exceptions.ChunkedEncodingError,
            ) as exc:
                # 메시지에는 URL(키)·프록시 주소 등 실행마다 달라지는 값이 섞이므로 예외 종류만 남긴다
                last_reason = type(exc).__name__
                log.debug("%s: %s 연결 실패: %s", self.source, what, self.redact(str(exc)))
                continue
            except requests.RequestException as exc:
                raise self._fail(what, type(exc).__name__) from None
            if resp.status_code in accepted:
                return resp
            if resp.status_code in RETRY_STATUS:
                last_reason = f"HTTP {resp.status_code}"
                retry_after = resp.headers.get("Retry-After", "") if resp.headers else ""
                if retry_after.isdigit() and attempt < s.max_retries:
                    self._sleep(min(float(retry_after), s.max_backoff))
                    waited = True
                continue
            if resp.status_code >= 400:
                body = (resp.text or "")[:200].replace("\n", " ")
                raise self._fail(what, f"HTTP {resp.status_code} {body}")
            return resp
        raise self._fail(what, f"{s.max_retries}회 재시도 후 실패 ({last_reason})")

    def get_json(self, url: str, **kw: Any) -> tuple[Any, bytes]:
        """JSON 응답과 원본 바이트를 함께 돌려준다 (raw 저장용)."""
        resp = self.get(url, **kw)
        try:
            return resp.json(), resp.content
        except ValueError:
            snippet = (resp.text or "")[:120].replace("\n", " ")
            raise self._fail(kw.get("label") or "요청", f"JSON 이 아닌 응답: {snippet}") from None
