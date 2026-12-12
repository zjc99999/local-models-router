#!/usr/bin/env bash
# DFlash2 变体：调优版 Strata (Qwen4-35B-A3B UD-IQ4_XS) + DFlash2 投机解码。
# 基于 launch-strata-qwen4-tuned.sh，但 run config 换成：
#   .strata-mirror/install/strata-qwen4-35b-a3b-ud-iq4_xs-tuned-dflash2.json
# 该 config 在调优版基础上追加：
#   "drafting": "dflash2",
#   "dflash2": {"pack": "<qwen4 dflash2 selq4 pack>", "tap": "block-input"}
# strata serve --plan 已验证引擎参数含 --draft dflash2 / --draft-model / --draft-tap block-input。
# 在普通终端运行（需要能访问 /dev/nvidia*，不要在受限沙箱里跑）。
set -euo pipefail

STRATA=/home/zhan/.local/bin/strata
M=/home/zhan/projects/dsh/ubuntuSet/local-models-router/.strata-mirror
PORT="${1:-8016}"
PROFILE="$M/install/strata-qwen4-35b-a3b-ud-iq4_xs-tuned-dflash2.json"

mkdir -p "$M/data" "$M/install" "$M/state" "$M/config/strata/profiles" "$M/runtime"

export STRATA_DATA_DIR="$M/data"
export STRATA_INSTALL_DIR="$M/install"
export XDG_STATE_HOME="$M/state"
export XDG_CONFIG_HOME="$M/config"
export STRATA_RUNTIME_DIR="$M/runtime"

if [ ! -f "$PROFILE" ]; then
  echo "缺少 DFlash2 变体 run config: $PROFILE" >&2
  exit 1
fi

exec "$STRATA" serve --profile "$PROFILE" --port "$PORT" --host 127.0.0.1
