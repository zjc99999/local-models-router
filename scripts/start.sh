#!/usr/bin/env bash
# LMR 启动脚本（Linux / macOS）
# 用法: ./scripts/start.sh [--port 8080] [--lan] [--no-browser]
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "错误: 找不到 Python 3，请先安装 Python 3.9+。" >&2
  exit 1
fi

# lmr 包未提供 __main__.py；实际 CLI 入口在 lmr/cli.py:main()。
# 用 -m lmr.cli 启动（cli.py 底部有 if __name__ == "__main__": main()）。
ARGS=(serve)
HOST=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) ARGS+=(--port "$2"); shift 2 ;;
    --host) HOST="$2"; shift 2 ;;
    --lan) HOST="0.0.0.0"; shift ;;
    --no-browser) NO_BROWSER=1; shift ;;
    *) echo "未知参数: $1" >&2; exit 1 ;;
  esac
done

if [[ -n "$HOST" ]]; then
  ARGS+=(--host "$HOST")
fi
if [[ "${NO_BROWSER:-0}" == "1" && "${ARGS[0]}" == "serve" ]]; then
  ARGS[0]="serve-headless"
fi

echo "LMR 目录: $DIR"
exec "$PYTHON" -m lmr.cli "${ARGS[@]}"
