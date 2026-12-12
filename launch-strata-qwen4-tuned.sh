#!/usr/bin/env bash
# 调优版：用 D 盘模型启动 Strata (Qwen4-35B-A3B UD-IQ4_XS)，供测速对比。
# 基于 launch-strata-qwen4.sh，但：
#   1) --vram-reserve-mib 512 -> 576（RTX 3060 仅 12GB，加载后空闲 646MiB，避免掉速）
#   2) 追加 --ple-io mmap（D 盘是 NVMe，mmap 通常比 direct 快很多）
# 在普通终端运行（需要能访问 /dev/nvidia*，不要在受限沙箱里跑）。
set -euo pipefail

STRATA=/home/zhan/.local/bin/strata
M=/home/zhan/projects/dsh/ubuntuSet/local-models-router/.strata-mirror
PORT="${1:-8015}"
PROFILE="$M/install/strata-qwen4-35b-a3b-ud-iq4_xs-tuned.json"

mkdir -p "$M/data" "$M/install" "$M/state" "$M/config/strata/profiles" "$M/runtime"

export STRATA_DATA_DIR="$M/data"
export STRATA_INSTALL_DIR="$M/install"
export XDG_STATE_HOME="$M/state"
export XDG_CONFIG_HOME="$M/config"
export STRATA_RUNTIME_DIR="$M/runtime"

if [ ! -f "$PROFILE" ]; then
  echo "缺少调优版 run config: $PROFILE" >&2
  exit 1
fi

exec "$STRATA" serve --profile "$PROFILE" --port "$PORT" --host 127.0.0.1
