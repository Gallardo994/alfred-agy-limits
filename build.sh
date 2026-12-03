#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_FILE="${1:-$ROOT_DIR/Antigravity-Limits.alfredworkflow}"

rm -f "$OUT_FILE"
(
  cd "$ROOT_DIR/workflow"
  zip -r -X "$OUT_FILE" . -x '*.DS_Store' '__pycache__/*' '*.pyc'
)
echo "Built $OUT_FILE"
