"""데이터 계층 (사양서 §3).

P0: 인터페이스(`DataSource`, `FallbackChain`), 공통 스키마, 시점 정합성, 저장소.
P1: 어댑터 구현 — `krx.py`(KRX Open API → pykrx/FinanceDataReader 대체), `dart.py`(OpenDART),
    `ecos.py`(한국은행 ECOS), `fred.py`(FRED), `manual.py`(수동 CSV: 신용융자잔고 등).
"""

from anvil_hammer.data.base import Attempt, DataSource, FallbackChain, FetchResult
from anvil_hammer.data.pit import point_in_time
from anvil_hammer.data.schemas import SCHEMAS, Schema, validate
from anvil_hammer.data.store import ParquetCache, RawStore

__all__ = [
    "Attempt",
    "DataSource",
    "FallbackChain",
    "FetchResult",
    "ParquetCache",
    "RawStore",
    "SCHEMAS",
    "Schema",
    "point_in_time",
    "validate",
]
