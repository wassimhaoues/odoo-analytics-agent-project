#!/usr/bin/env bash
# =============================================================================
# Build the academic report (report/rapport.tex) to report/build/rapport.pdf with a
# pinned TeX Live image (no LaTeX install on the host). Re-runnable; latexmk only
# rebuilds what changed.
#
#   ./scripts/report.sh          build the PDF
#   ./scripts/report.sh clean    remove report/build
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/../report"
IMAGE="texlive/texlive:TL2025-historic"

if [ "${1:-}" = "clean" ]; then
  rm -rf build
  exit 0
fi

docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work" -w /work "$IMAGE" \
  latexmk -interaction=nonstopmode -halt-on-error -file-line-error rapport.tex
echo "PDF: report/build/rapport.pdf"
