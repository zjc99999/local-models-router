#!/usr/bin/env bash
# 用 D 盘模型启动 Strata (Qwen4-35B-A3B UD-IQ4_XS)，供测速对比。
# 在普通终端运行（需要能访问 /dev/nvidia*，不要在受限沙箱里跑）。
set -euo pipefail

STRATA=/home/zhan/.local/bin/strata
M=/home/zhan/projects/dsh/ubuntuSet/local-models-router/.strata-mirror
PORT="${1:-8015}"

mkdir -p "$M/data" "$M/install" "$M/state" "$M/config/strata/profiles" "$M/runtime"

export STRATA_DATA_DIR="$M/data"
export STRATA_INSTALL_DIR="$M/install"
export XDG_STATE_HOME="$M/state"
export XDG_CONFIG_HOME="$M/config"
export STRATA_RUNTIME_DIR="$M/runtime"

# 直接用已生成的 run config 启动，绕过 launch 的下载器（下载器非要原始 shard1，D 盘没有）。
# 这份 config 是在无 GPU 的沙箱里由 adopt 路径从 D 盘模型生成的，引用文件已全部验证存在。
PROFILE="$M/install/strata-qwen4-35b-a3b-ud-iq4_xs.json"
if [ ! -f "$PROFILE" ]; then
  echo "缺少 run config: $PROFILE" >&2
  exit 1
fi

exec "$STRATA" serve --profile "$PROFILE" --port "$PORT" --host 127.0.0.1
