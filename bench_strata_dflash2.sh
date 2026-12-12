#!/usr/bin/env bash
# 对比测速：调优版 Strata（无投机）vs 调优版 + DFlash2 投机解码。
# 必须在能看到 RTX 3060 的真实终端运行（本沙箱无 /dev/nvidia*，引擎无法启动）。
# 两版都通过 LMR 网关路由启动，网关负责起停引擎；用网关内置 benchmark 统计 tok/s。
#
# 用法：bash bench_strata_dflash2.sh [max_tokens] [prompt]
#   max_tokens 默认 64，prompt 默认一段固定中文（两版完全一致，便于对比）。

set -euo pipefail
GW=http://127.0.0.1:8080
MAX="${1:-64}"
PROMPT="${2:-请用三句话介绍一下你自己，并说明你擅长做什么。}"

A=strata-qwen4-35b-tuned            # 无投机（MTP off）
B=strata-qwen4-35b-tuned-dflash2    # DFlash2

bench() {
  local id="$1" label="$2"
  echo "===== $label ($id) ====="
  # /api/benchmark 是异步批处理接口，先提交任务再轮询结果。
  curl -s -X POST "$GW/api/benchmark" \
    -H 'Content-Type: application/json' \
    -d "{\"tasks\":[{\"route_id\":\"$id\",\"engine_key\":\"strata\",\"prompt\":$(python3 -c 'import json,sys;print(json.dumps(sys.argv[1]))' "$PROMPT"),\"max_tokens\":$MAX}]}" >/dev/null
  for _ in $(seq 1 120); do
    state=$(curl -s "$GW/api/benchmark")
    running=$(python3 -c 'import json,sys;print(json.loads(sys.stdin.read()).get("running",False))' <<<"$state" 2>/dev/null || echo "?")
    if [ "$running" = "False" ] || [ "$running" = "false" ]; then
      echo "$state" | python3 -m json.tool 2>/dev/null || echo "$state"
      return
    fi
    sleep 2
  done
  echo "超时：benchmark 120*2s 未结束"; curl -s "$GW/api/benchmark"
}

echo "注意：两版会先后切换引擎，确保 $GW 网关已启动（scripts/start.sh --no-browser）。"
echo "结果看每个 result 的 tokens_per_second 字段，DFlash2 版应明显高于无投机版。"

bench "$A" "基线：调优版（无投机）"
# 让网关切回并释放基线引擎，再启动 DFlash2 版；/use 返回后 /api/benchmark 会再次 ensure_route。
curl -s -X POST "$GW/use" -H 'Content-Type: application/json' -d "{\"model\":\"$B\"}" >/dev/null
sleep 3
bench "$B" "对比：调优版 + DFlash2"
