#!/usr/bin/env python3
"""LMR smoke test — stdlib only, exercises the core modules without a running engine."""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lmr import adapters, config, discovery, stats

ok = 0
fail = 0

def check(label, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  [OK] {label}")
    else:
        fail += 1
        print(f"  [FAIL] {label} {detail}")

print("== 配置 ==")
cfg = config.load_config()
check("默认配置键完整", all(k in cfg for k in ("gateway", "security", "engines", "models", "routes", "settings")))
check("端口默认 8080", cfg["gateway"]["port"] == 8080)
with tempfile.TemporaryDirectory() as td:
    os.environ["LMR_DATA_DIR"] = td
    config.save_config({"gateway": {"port": 9999}})
    loaded = config.load_config()
    check("配置原子写入/深合并", loaded["gateway"]["port"] == 9999 and "security" in loaded)
    del os.environ["LMR_DATA_DIR"]

print("== 适配器 ==")
check("六个内置引擎", set(adapters.BUILTIN_ADAPTERS) == {"llama.cpp", "ollama", "vllm", "lmstudio", "seppia", "strata"})
llama = adapters.get_adapter("llama.cpp")
cmd = llama.build_command({"exe": "/x/llama-server", "model": "m.gguf", "port": 1234,
                           "host": "127.0.0.1", "ctx": 4096, "ngl": 35})
check("命令模板渲染", cmd == ["/x/llama-server", "-m", "m.gguf", "--port", "1234",
                              "--host", "127.0.0.1", "-c", "4096", "-ngl", "35"], cmd)
custom = adapters.adapter_from_dict({"key": "seppia", "executable": "seppia",
                                     "start_template": "${exe} serve ${model} --drafter ${drafter}"})
cmd2 = custom.build_command({"exe": "seppia", "model": "q.gguf", "drafter": "dflash2"})
check("自定义模板 + extra_vars", cmd2 == ["seppia", "serve", "q.gguf", "--drafter", "dflash2"], cmd2)

print("== GGUF 元数据 ==")
test_model = "/run/media/zhan/d/AIStore/ComfyModels/LLM/models/Llama-3.2-3B-Instruct-uncensored-Q8_0.gguf"
if os.path.exists(test_model):
    meta = discovery.read_gguf_metadata(test_model)
    check("GGUF v3 解析", meta.get("format") == "GGUF v3", meta)
    check("架构字段", meta.get("general.architecture") == "llama", meta)
    check("层数=28", meta.get("llama.block_count") == 28, meta)
    found = discovery.scan_models([os.path.dirname(test_model)])
    check("扫描模型", len(found) >= 1 and any(m["name"].endswith(".gguf") for m in found))
else:
    print("  [SKIP] 本机测试模型不存在")

print("== 统计 ==")
with tempfile.TemporaryDirectory() as td:
    os.environ["LMR_DATA_DIR"] = td
    sc = stats.StatsCollector()
    sc.record("m", "llama.cpp", {"completion_tokens": 10, "prompt_tokens": 5}, 100.0, False)
    snap = sc.snapshot()
    check("统计记录", snap["requests"] == 1 and snap["total_tokens"] == 15, snap)
    del os.environ["LMR_DATA_DIR"]

print(f"\n结果: {ok} 通过, {fail} 失败")
sys.exit(1 if fail else 0)
