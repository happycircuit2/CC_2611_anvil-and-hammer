#!/usr/bin/env bash
# 클라우드 세션(Debian/Ubuntu 컨테이너)용 setup script 초안 — 새 컨테이너에서 한 번 실행한다.
# - 시스템 패키지: WeasyPrint 용 Pango/HarfBuzz, 한글 폰트(Noto CJK)
# - 파이썬 의존성: pip install -e ".[dev,report]"  (실데이터 수집 어댑터까지 쓰려면 ".[dev,report,sources]",
#   모루 LLM 정성 판정까지 쓰려면 ".[dev,report,sources,llm]" — ANVIL_EXTRAS 로 지정)
# 저장소 체크아웃이 없으면 아무것도 하지 않고 성공 종료한다. 비밀값(API 키)은 다루지 않는다.
# 멱등: 여러 번 실행해도 안전하다. 저장소 상위 디렉터리에서 실행하는 것을 전제로 한다.
set -euo pipefail

REPO_DIR="CC_2611_anvil-and-hammer"
EXTRAS="${ANVIL_EXTRAS:-dev,report}"

if [ -d "$REPO_DIR" ]; then
  apt-get update -y
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-noto-cjk fontconfig
  fc-cache -f >/dev/null
  (cd "$REPO_DIR" && python -m pip install -q -e ".[${EXTRAS}]")
  # 확인: 한글 폰트와 임포트 (실패하면 스크립트도 실패)
  fc-list :lang=ko family | head -n 1
  (cd "$REPO_DIR" && python -c "import anvil_hammer, weasyprint, pyarrow; print('import ok')")
else
  echo "저장소 $REPO_DIR 없음 — 건너뜀"
fi
