"""공통 예외 계층."""

from __future__ import annotations


class AnvilHammerError(Exception):
    """프로젝트 최상위 예외."""


class ConfigError(AnvilHammerError):
    """설정 파일 누락·파싱·검증 실패."""


class MissingCredentialError(AnvilHammerError):
    """필요한 API 키 환경변수가 없음. 값은 메시지에 절대 넣지 않는다."""

    def __init__(self, env_name: str):
        self.env_name = env_name
        super().__init__(
            f"환경변수 {env_name} 가 설정되지 않았습니다. "
            "클라우드 환경 설정의 Environment variables 또는 로컬 .env 에 등록하세요."
        )


class DataSourceError(AnvilHammerError):
    """단일 원천의 조회 실패 (네트워크, 인증, 응답 형식)."""

    def __init__(self, source: str, reason: str):
        self.source = source
        self.reason = reason
        super().__init__(f"[{source}] {reason}")


class SchemaError(AnvilHammerError):
    """DataFrame 이 공통 스키마(§3.3)를 만족하지 않음."""


class DataUnavailable(AnvilHammerError):
    """대체 경로까지 모두 실패. 보고서에는 '데이터 결측'으로 표시한다."""

    def __init__(self, dataset: str, attempts: list[tuple[str, str]]):
        self.dataset = dataset
        self.attempts = attempts
        detail = "; ".join(f"{s}: {r}" for s, r in attempts) or "시도한 원천 없음"
        super().__init__(f"{dataset} 데이터를 가져오지 못했습니다 ({detail})")


class StageNotImplemented(AnvilHammerError):
    """아직 구현되지 않은 파이프라인 단계. 메시지에 담당 단계(P1~P7)를 적는다."""
