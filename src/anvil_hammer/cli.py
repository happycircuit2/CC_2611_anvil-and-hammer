"""명령행 인터페이스 (사양서 §2.2).

    python -m anvil_hammer run    --asof 2026-11-30 --cadence monthly [--full-rescreen]
    python -m anvil_hammer fetch  --asof 2026-11-30
    python -m anvil_hammer render --asof 2026-11-30
    python -m anvil_hammer run    --asof 2026-11-30 --flash     # 가설 점검 플래시 (§8.3)
    python -m anvil_hammer backtest [--start …] [--end …] [--only anvil|regime] [--no-sweep] [--prepare]
                                    # 참고용 검증 (§10.3, 메인 파이프라인과 분리 — docs/backtest.md)

종료 코드: 0 완료, 2 설정·인자 오류, 3 미구현 단계에서 중단, 4 데이터/자격 증명 오류.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from anvil_hammer import __version__
from anvil_hammer.config import load_config
from anvil_hammer.data.http import install_log_redaction
from anvil_hammer.errors import ConfigError, DataUnavailable, MissingCredentialError
from anvil_hammer.pipeline import build_context, run
from anvil_hammer.utils.dates import parse_asof

EXIT_OK, EXIT_CONFIG, EXIT_PENDING, EXIT_DATA = 0, 2, 3, 4


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="anvil_hammer",
        description="Anvil & Hammer — 모루+망치 월간 투자 참고 보고서 (투자 권유 아님)",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument(
        "--root", default=".", help="프로젝트 루트 (config/ 가 있는 곳, 기본: 현재 폴더)"
    )
    p.add_argument("-v", "--verbose", action="store_true", help="상세 로그")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--asof", required=True, help="기준일 YYYY-MM-DD (전월 마지막 거래일)")

    run_p = sub.add_parser("run", help="정기 보고서 전체 파이프라인 실행")
    common(run_p)
    run_p.add_argument("--cadence", choices=["monthly"], default="monthly")
    run_p.add_argument(
        "--full-rescreen", action="store_true", help="모루 유니버스 전면 재계산 강제"
    )
    run_p.add_argument("--flash", action="store_true", help="1쪽 가설 점검 플래시 (§8.3)")

    common(sub.add_parser("fetch", help="데이터만 갱신"))
    common(sub.add_parser("render", help="저장된 결과로 보고서만 재렌더"))
    bt = sub.add_parser("backtest", help="참고용 검증: 모루 분위 백테스트·국면 사후 검증 (§10.3)")
    bt.add_argument("--start", help="첫 기준일 하한 YYYY-MM-DD (기본: config/backtest.yaml)")
    bt.add_argument("--end", help="마지막 기준일 상한 YYYY-MM-DD")
    bt.add_argument("--only", choices=["anvil", "regime"], help="한쪽만 실행")
    bt.add_argument("--no-sweep", action="store_true", help="파라미터 탐색 변형 생략 (기본값만)")
    bt.add_argument(
        "--prepare",
        action="store_true",
        help="실제 API 로 과거 시세·재무·매크로를 캐시에 모은다 (네트워크·키 필요, 수 시간)",
    )
    return p


def _backtest(args: argparse.Namespace) -> int:
    from datetime import date

    from anvil_hammer.backtest.config import load_backtest_config
    from anvil_hammer.backtest.run import prepare_history, run_backtest

    try:
        start = parse_asof(args.start) if args.start else None
        end = parse_asof(args.end) if args.end else None
        config = load_config(args.root)
        bt = load_backtest_config(args.root, start=start, end=end)
        if args.no_sweep:
            sweep = bt.anvil.sweep.model_copy(update={"enabled": False})
            bt = bt.model_copy(update={"anvil": bt.anvil.model_copy(update={"sweep": sweep})})
    except (ValueError, ConfigError) as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        if args.prepare:
            if bt.start is None or bt.end is None:
                print("설정 오류: --prepare 에는 --start·--end 가 필요합니다", file=sys.stderr)
                return EXIT_CONFIG
            info = prepare_history(config, bt, bt.start, bt.end, today=date.today())
            print(f"수집 기준일 {len(info['dates'])}개 · 재무 대상 {info.get('tickers', 0)}종목")
        manifest = run_backtest(config, bt, only=args.only)
    except ConfigError as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except (DataUnavailable, MissingCredentialError) as exc:
        print(f"데이터 오류: {exc}", file=sys.stderr)
        return EXIT_DATA
    print(
        f"참고용 검증 산출물: {config.path(bt.output_dir)} (데이터 마지막 날짜 {manifest.get('data_end')})"
    )
    for part in ("anvil", "regime"):
        info = manifest.get(part)
        if info:
            print(f"  {part:<7} {info['status']} · {'; '.join(info.get('notes', [])[:2])}")
    return EXIT_OK


def _print_fetch_summary(summary: dict | None) -> None:
    if not summary:
        return
    for name, info in summary["datasets"].items():
        if info["status"] == "unavailable":
            print(f"  {name:<13} 결측 — 모든 원천 실패 (보고서에 '—' 표시)")
            continue
        src = info.get("source") or ",".join(
            sorted({g.get("source", "") for g in info.get("groups", {}).values()} - {""})
        )
        extra = ""
        if info.get("series_missing"):
            extra = f" · 결측 지표 {len(info['series_missing'])}개"
        fb = " (대체 원천)" if info.get("used_fallback") else ""
        print(f"  {name:<13} {info['status']:<7} {info['rows']:>8}행 · {src}{fb}{extra}")


def _run_flash(ctx) -> int:
    """`run --flash` — 정규 호 단계는 돌리지 않고 활성 가설 점검 1쪽만 만든다 (§8.3)."""
    from anvil_hammer.errors import AnvilHammerError
    from anvil_hammer.report.flash import run_flash

    try:
        path = run_flash(ctx)
    except ConfigError as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except (DataUnavailable, MissingCredentialError, AnvilHammerError) as exc:
        print(f"데이터 오류: {exc}", file=sys.stderr)
        return EXIT_DATA
    print(f"기준일 {ctx.asof} · 가설 점검 플래시 (정규 호 산출물은 건드리지 않음)")
    print(f"플래시: {path}")
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    install_log_redaction()  # 로그에 API 키가 섞이지 않게 (DART·ECOS·FRED 는 키가 URL 에 있음)
    if args.command == "backtest":
        return _backtest(args)
    try:
        asof = parse_asof(args.asof)
    except ValueError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    cadence = "flash" if getattr(args, "flash", False) else getattr(args, "cadence", "monthly")
    try:
        config = load_config(args.root, asof=asof, cadence=cadence)
    except ConfigError as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    ctx = build_context(
        config, asof, cadence, force_full_rescreen=getattr(args, "full_rescreen", False)
    )
    if cadence == "flash":
        return _run_flash(ctx)
    try:
        result = run(args.command, ctx)
    except ConfigError as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except (DataUnavailable, MissingCredentialError) as exc:
        print(f"데이터 오류: {exc}", file=sys.stderr)
        return EXIT_DATA

    print(f"기준일 {asof} · 주기 {cadence} · 전면 재심사 {'예' if ctx.full_rescreen else '아니오'}")
    print(f"출력 폴더: {result.output_dir}")
    print(f"완료 단계: {', '.join(result.completed) or '없음'}")
    _print_fetch_summary(ctx.artifacts.get("fetch"))
    if not result.ok:
        print(f"중단: {result.message}", file=sys.stderr)
        return EXIT_PENDING
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
