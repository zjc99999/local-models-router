# LMR · Local Models Router

一个给普通用户的**本地大模型多引擎路由网关**。用一张网页管理本机安装的各类推理引擎（llama.cpp / Ollama / vLLM / LM Studio 及自定义引擎），配置"模型 → 引擎"路由，统一暴露一个 OpenAI 兼容的 `http://127.0.0.1:8080/v1` 端点。任何支持 OpenAI API 的客户端（聊天应用、代码补全、Agent 工具）填这个地址就能用，切换模型/引擎不用改客户端。

- **纯 Python 3.9+ 标准库**，零 pip 依赖，不锁死 Python 小版本（已在 3.14 验证）。
- **零前端构建**：Web 控制台是原生 HTML/CSS/JS，随网关一起提供。
- **便携模式**：配置、日志、统计都在程序目录的 `data/` 下，整个文件夹拷走即用。
- **跨平台**：Linux / macOS / Windows；同一时刻只运行一个引擎，切换时按精确 PID 停止旧进程（不误杀其它进程）。
- **引擎自带**：用户自行安装引擎，LMR 负责探测、启动和配置；任何暴露 OpenAI 兼容 API 的引擎都能用自定义模板接入。

> 仓库里还有一个 `examples/` 目录，演示如何用**自定义适配器**接入小众引擎（seppia，含 DFlash2/MTP 投机解码参数）。

---

## 1. 快速开始

```bash
# 1. 进入目录
cd local-models-router

# 2. 启动（Linux / macOS）
./scripts/start.sh
# Windows: 双击 scripts\start.bat  或  powershell -File scripts\start.ps1
```

浏览器会自动打开 `http://127.0.0.1:8080`。首次使用：

1. **环境检测**：确认引擎是否已安装、GPU/内存情况。
2. **引擎管理**（可选）：如果引擎装在非标准位置，点"配置路径"填可执行文件绝对路径。
3. **模型库**：填入模型目录（每行一个），点"扫描模型"，看到 GGUF 等模型和参数量。
4. **路由配置**：点"添加路由"，选引擎、填模型路径和端口（默认 51000 起），保存。
5. **总览**或**路由配置**页点"启动"，或直接去**对话**页发消息——首次调用会自动拉起对应引擎。
6. **运行时**页列出本机所有正在运行的推理引擎进程（含非 LMR 启动的原生窗口），显示每个进程的显存/内存占用，可一键停止释放显存；网关重启后会自动认领仍在运行的引擎。

命令行也可做同样的事：

```bash
python3 -m lmr status                    # 状态
python3 -m lmr engines                   # 探测引擎
python3 -m lmr discover /path/to/models  # 扫描模型
python3 -m lmr routes                    # 列出路由
python3 -m lmr use <模型名>              # 启动/切换到某路由
python3 -m lmr stop                      # 停止后端
python3 -m lmr env                       # 环境详情
python3 -m lmr serve-headless            # 只起网关不开浏览器
```

---

## 2. 接入客户端

网关地址：`http://127.0.0.1:8080/v1`，API Key 任意填（未启用鉴权时）。`model` 填路由名或别名。

```python
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:8080/v1", api_key="none")
print(client.chat.completions.create(
    model="llama-test",
    messages=[{"role": "user", "content": "你好"}],
).choices[0].message.content)
```

支持 `/v1/chat/completions`、`/v1/completions`、`/v1/embeddings`、`/v1/responses`（透明转发给后端引擎，含流式）。

局域网使用：设置页打开"允许 LAN"，重启网关（会绑定 `0.0.0.0`）；建议同时设置访问令牌。

---

## 3. 配置

全部配置在 `data/config.json`（便携模式），也可在 Web 设置页编辑/导入导出。结构：

```json
{
  "gateway": { "host": "127.0.0.1", "port": 8080, "request_timeout": 600 },
  "security": { "token": "", "allow_lan": false },
  "engines": [],
  "models": [],
  "routes": [
    {
      "id": "llama-3b",
      "name": "llama-test",
      "engine": "llama.cpp",
      "port": 5199,
      "ctx": 8192,
      "ngl": 99,
      "model_path": "/path/to/model.gguf",
      "aliases": ["llama", "3b"],
      "extra_vars": {}
    }
  ],
  "settings": { "auto_start": false, "default_model": "", "log_level": "info", "browser_open": true }
}
```

- 路由字段：`name`/`aliases` 是客户端可见的模型名；`engine` 是引擎 key；`port` 是该引擎监听端口；`ctx`/`ngl`/`gpu_mem` 是常用参数；`extra_vars` 可覆盖或补充命令模板里的 `${变量}`。
- **同一时刻只跑一个引擎**：请求带不同的 `model` 时，网关先停旧引擎再启新引擎，按 PID 精确管理。

可以用环境变量 `LMR_DATA_DIR` 把数据目录挪到别处。

---

## 4. 内置引擎

| Key | 引擎 | 探测的可执行文件 | 说明 |
|---|---|---|---|
| `llama.cpp` | llama.cpp | `llama-server` | 最常用的 GGUF 引擎 |
| `ollama` | Ollama | `ollama` | 启动 `ollama serve`，代理 `/api/chat` |
| `vllm` | vLLM | `vllm` | 高吞吐 GPU 推理 |
| `lmstudio` | LM Studio | `lms` | LM Studio CLI server |

引擎需要你自己安装；LMR 不负责下载引擎或模型。找不到可执行文件时，在"引擎管理"页填绝对路径。

---

## 5. 自定义引擎与 seppia 示例

任何暴露 OpenAI 兼容 API 的引擎，只要能"用一个命令带参数启动"，就能接入。步骤：

1. 在 `data/config.json` 的 `engines` 数组加入一个适配器对象（字段见 `examples/seppia-adapter.json`）。关键字段：`key`（唯一标识）、`executable`、`start_template`（用 `${exe}` `${model}` `${port}` `${host}` `${ctx}` 等占位符）、`health_path`、`models_path`、`chat_path`。
2. 在 `routes` 数组加入使用该 `engine` key 的路由；引擎特有参数放进 `extra_vars`。
3. 也可在 Web"引擎管理"页直接添加自定义引擎。

`examples/seppia-adapter.json` + `examples/seppia-route.json` 是完整示例：演示把 seppia 的 `--drafter dflash2`、`--quant kv=seal2`、`--vram-budget auto` 等特有参数通过 `${drafter}` 和 `extra_vars` 接入。seppia 不做内置预设，因为它是小众定制引擎、几乎没人预先安装，做成自定义示例更有教学价值。

---

## 6. 基准测试

"基准测试"页可选择路由 + 引擎，加入多个任务后后台执行。每个任务用同一段提示词做短生成，记录首 token 前的总耗时、生成 token 数和 **tok/s**，结果表格给出推荐（最快引擎）。测试过程会切换引擎，因此请逐个查看结果。

---

## 7. 目录结构

```
local-models-router/
├── lmr/                  # Python 包（纯标准库）
│   ├── __init__.py
│   ├── cli.py            # 命令行入口
│   ├── config.py         # 便携配置
│   ├── adapters.py       # 引擎适配器层（内置 + 自定义）
│   ├── environment.py    # 环境/硬件探测
│   ├── runtime.py        # 运行时进程枚举 + GPU 显存检测
│   ├── discovery.py      # 模型文件扫描 + GGUF 元数据
│   ├── process.py        # 跨平台进程管理（精确 PID）
│   ├── stats.py          # 调用统计
│   ├── gateway.py        # 路由网关 + Web API + 基准测试
│   └── web/              # Web 控制台（无构建）
│       ├── index.html
│       ├── chat.html
│       ├── logs.html
│       └── assets/{style.css,app.js}
├── scripts/              # 三平台启动脚本
│   ├── start.sh
│   ├── start.bat
│   └── start.ps1
├── examples/             # 自定义引擎示例（seppia）
├── data/                 # 便携数据（运行后自动生成，已 gitignore）
├── .gitignore
└── README.md
```

## 8. 隐私与说明

所有数据只存在本机；不上传任何模型或提示词。引擎与模型的安装/许可由用户自行负责。LMR 仅做进程编排与 API 转发。
