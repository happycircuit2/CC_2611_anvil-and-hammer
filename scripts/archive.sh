#!/usr/bin/env bash
# 비공개 보관 저장소(anvil-hammer-archive)와 data/cache · output 동기화 (docs/runbook.md §6.2)
#
#   bash scripts/archive.sh pull            # 보관본 → 작업 폴더 (이미 있는 파일은 덮어쓰지 않음)
#   bash scripts/archive.sh push "메시지"   # 작업 폴더 → 보관본, 커밋·푸시
#
# 클라우드 컨테이너는 세션이 끝나면 사라지고 data/·output/ 은 공개 저장소에서 git 제외다. 직전 호 snapshot
# (다음 호 diff 입력)·이력 캐시(매크로 Z 창·재무 정정 이력)·백테스트 수집 진행(backtest_prepare_done.json)을
# 잃지 않도록 비공개 저장소에 보관한다. data/raw(원천 응답, 수백 MB)는 보관하지 않는다.
# 보관 폴더: $ANVIL_ARCHIVE_DIR (기본: 이 저장소 옆의 anvil-hammer-archive). 값·키는 출력하지 않는다.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ARCHIVE="${ANVIL_ARCHIVE_DIR:-$ROOT/../anvil-hammer-archive}"
cmd="${1:-}"

if [ ! -d "$ARCHIVE/.git" ]; then
  echo "보관 저장소가 없습니다: $ARCHIVE (anvil-hammer-archive 를 이 저장소 옆에 clone)" >&2
  exit 2
fi

case "$cmd" in
  pull)
    if git -C "$ARCHIVE" rev-parse --verify -q HEAD >/dev/null; then
      git -C "$ARCHIVE" pull -q --ff-only || echo "경고: 보관본 pull 실패 — 로컬 보관본으로 진행" >&2
    fi
    mkdir -p "$ROOT/data/cache" "$ROOT/output"
    [ -d "$ARCHIVE/cache" ] && cp -a --update=none "$ARCHIVE/cache/." "$ROOT/data/cache/"
    [ -d "$ARCHIVE/output" ] && cp -a --update=none "$ARCHIVE/output/." "$ROOT/output/"
    echo "보관본 복원: cache $(find "$ROOT/data/cache" -type f | wc -l)개 · output $(find "$ROOT/output" -mindepth 1 -maxdepth 1 -type d | wc -l)개 폴더"
    ;;
  push)
    msg="${2:-archive: data/cache · output 갱신}"
    mkdir -p "$ARCHIVE/cache" "$ARCHIVE/output"
    cp -a "$ROOT/data/cache/." "$ARCHIVE/cache/"
    cp -a "$ROOT/output/." "$ARCHIVE/output/"
    rm -f "$ARCHIVE/cache/.gitkeep" "$ARCHIVE/output/.gitkeep"
    git -C "$ARCHIVE" add -A
    if git -C "$ARCHIVE" diff --cached --quiet; then
      echo "보관본 변경 없음"
      exit 0
    fi
    git -C "$ARCHIVE" commit -q -m "$msg"
    branch="$(git -C "$ARCHIVE" symbolic-ref --short HEAD)"
    for i in 1 2 3 4; do
      git -C "$ARCHIVE" push -q -u origin "$branch" && { echo "보관본 푸시 완료 ($branch)"; exit 0; }
      sleep $((2 ** i))
    done
    echo "보관본 푸시 실패 — 커밋은 로컬 보관 폴더에 남아 있음" >&2
    exit 1
    ;;
  *)
    echo "사용법: bash scripts/archive.sh pull | push [메시지]" >&2
    exit 2
    ;;
esac
