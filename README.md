# LMR · Local Models Router

> **当前版本：v1.2.1**。v1.0 对应仓库初始 main 快照（commit 3f2b41b），见 GitHub Releases。v1.1 在 v1.0 基础上新增 llama.cpp 并列网关、Strata/SePPia 引擎、运行时面板、路径便携化、单引擎全局约束等能力，并完成 Windows/macOS 适配审查；v1.1.1 将 seppia / Strata 提升为内置预设引擎；v1.2.0 新增软链接管理页、Strata 运行配置在线编辑、路由一键导入模板（含 SePPia），并修复引擎状态不同步与本地代理绕过问题；v1.2.1 新增引擎启动进度弹窗（实时进度条 + 引擎日志尾部），让漫长的模型加载过程可见。

## 版本说明

- **v1.0**：首个正式版，对应仓库 commit `3f2b41b`。功能见 GitHub Release v1.0。
- **v1.1**：Ubuntu 调试版的正式发布，含以下新增与修复：
  - **llama.cpp 并列网关**：8080 总管理入口 + 8005 llama 原生多模型入口；每模型由 llama 分配 5 位端口，切换时强制卸载旧模型（同时只加载一个），启动默认不加载任何模型。WebUI 通过 `8005/?model=<id>` 打开。详见「Llama 路由」节。
  - **Strata / SePPia 引擎适配器 + DFlash2/MTP 调优配置**：见 `examples/` 与「融合调优」节。
- **v1.1.1**：`seppia` 与 `strata` 由自定义适配器提升为**内置预设引擎**（开箱即用，无需导入示例适配器）；示例文件保留作为路由配置参考。
- **v1.2.0**：在 v1.1.1 基础上新增以下能力（均为本机 Web 控制台功能）：
  - **路由一键导入模板（4 个，Linux 专用）**：在「路由配置」页下拉选择即生成新路由/运行配置，**不覆盖**已有路由或 profile，导入后在编辑弹窗确认再保存。模板：①Strata tuned（软连镜像）；②Strata uncensored（软连镜像）；③Strata uncensored（绝对路径）；④SePPia Qwen4 uncensored（DFlash2，内置适配器，无需 profile/软连）。端口自动避开已占用端口；软连模板仅在链接缺失时新建。模板模型路径基于 `/run/media/zhan/d` 挂载点，**Windows/macOS 需自行修改**。
  - **软链接管理页**（侧边栏「软链接管理」）：扫描受管根目录下的软链接并标记断链；支持按「路径替换规则」把旧挂载点批量重指向新目录（一键修复全部断链），也支持新建/删除软链接。目录移动后无需改 profile 路径即可恢复模型。写入仅限受管根目录内，防止越界。
  - **Strata 运行配置在线编辑**：路由编辑弹窗直接显示 `extra_vars.profile` 路径并可打开 JSON 编辑器；编辑页内置「💡 修改指引」，标明常调项（`--spec`、`--draft-conf`、`drafting`）、显存/上下文项与**不要改**的路径/端口/标识字段。保存走白名单（仅已配置的 strata profile）和原子写入。
  - **引擎状态对账**：每次请求都核对内存 `_active` 与实际进程；启动中断后存活的引擎会被自动接管，进程退出则清除状态，修复「显存占用但面板显示未加载」。新增回归测试 `tests/reconcile_test.py`。
  - **本地健康检查绕过代理**：`health_ok` 与请求转发显式禁用环境代理（Python urllib 不识别 `no_proxy` 的 CIDR 写法），避免 `127.0.0.1` 被代理导致健康检查假失败。
  - **启动期扣减**：引擎启动失败/中途退出会停止子进程并清理状态，避免残留「假活跃」路由。
  - **运行时面板**：进程检测、显存统计、精确 PID 停止（Windows 改用 PowerShell CIM，不再依赖已移除的 `wmic`）。
  - **路径便携化**：模型根按平台自动候选、相对路径/旧挂载点重定位、切引擎前等待显存释放。
  - **跨平台适配**：Windows 启动器改用 `python -m lmr`（新增 `lmr/__main__.py`）；Windows 停止外部进程改用 `taskkill`；PEP604 注解改为兼容 Python 3.9+；CUDA 库路径仅 Unix 注入；内置模型根按平台派生。
  - **总览页 llama 已加载模型显示修复**：`/health` 503 时正确解析 body。
- **v1.2.1**：在 v1.2.0 基础上新增以下改进：
  - **引擎启动进度弹窗**：点击「启动/切换」后弹出进度窗口，实时展示阶段（释放旧引擎 → 解析路径 → 启动进程 → 加载模型 → 就绪）、平滑推进的进度条、已用时/超时时间与引擎日志尾部；可随时点「后台运行」关闭窗口，启动在后台继续。新增 `GET /api/startup` 接口供前端轮询，并为进度快照使用独立锁，避免被启动锁阻塞。
  - **回归测试**：`tests/startup_progress_test.py` 用假引擎验证阶段依次出现「加载中→就绪」、进度单调递增并以 100% 结束。

一个给普通用户的**本地大模型多引擎路由网关**。用一张网页管理本机安装的各类推理引擎（llama.cpp / Ollama / vLLM / LM Studio / seppia / Strata 及自定义引擎），配置"模型 → 引擎"路由，统一暴露一个 OpenAI 兼容的 `http://127.0.0.1:8080/v1` 端点。任何支持 OpenAI API 的客户端（聊天应用、代码补全、Agent 工具）填这个地址就能用，切换模型/引擎不用改客户端。

- **纯 Python 3.9+ 标准库**，零 pip 依赖，不锁死 Python 小版本（已在 3.14 验证）。
- **零前端构建**：Web 控制台是原生 HTML/CSS/JS，随网关一起提供。
- **便携模式**：配置、日志、统计都在程序目录的 `data/` 下，整个文件夹拷走即用。
- **跨平台**：Linux / macOS / Windows；同一时刻只运行一个引擎，切换时按精确 PID 停止旧进程（不误杀其它进程）。
- **引擎自带**：用户自行安装引擎，LMR 负责探测、启动和配置；任何暴露 OpenAI 兼容 API 的引擎都能用自定义模板接入。

> `examples/` 目录提供 seppia / Strata 的路由示例；这两个引擎自 v1.1.1 起均为内置预设，开箱即用。该目录同时演示自定义适配器的写法，便于接入其它小众引擎。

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
  "settings": {
    "auto_start": false,
    "default_model": "",
    "log_level": "info",
    "browser_open": true,
    "auto_discover": false,
    "model_roots": [],
    "gpu_wait_enabled": true,
    "gpu_wait_threshold_mib": 2500
  }
}
```

- 路由字段：`name`/`aliases` 是客户端可见的模型名；`engine` 是引擎 key；`port` 是该引擎监听端口；`ctx`/`ngl`/`gpu_mem` 是常用参数；`extra_vars` 可覆盖或补充命令模板里的 `${变量}`。
- **同一时刻只跑一个引擎**：请求带不同的 `model` 时，网关先停旧引擎再启新引擎，按 PID 精确管理。

可以用环境变量 `LMR_DATA_DIR` 把数据目录挪到别处。

#### settings 便携/运维字段（2026-12-10 新增）

这 4 个字段让 LMR 在挂载点变化、多人改配置、频繁切引擎时更稳，均可直接在设置页勾选/填写：

| 字段 | 默认 | 作用 |
| --- | --- | --- |
| `auto_discover` | `false` | 网关启动时扫描 `model_roots`，把尚未登记的模型自动补成路由（按路径/文件名去重，不会重复添加）。也可在「模型库」点「自动发现并补路由」或 `POST /api/models/auto-discover` 手动触发。 |
| `model_roots` | `[]` | 模型候选挂载根目录（数组，每行一个）。留空时按系统使用内置候选：Linux 为 `/mnt`、`/media`、`~/models`；macOS 为 `~/Models`、`/Volumes`、`/Users/Shared/Models`；Windows 为各盘符根目录和 `~\Models`。 |
| `gpu_wait_enabled` | `true` | 切引擎前先等显存释放（轮询 `nvidia-smi`），避免大模型卸载后 CUDA 显存尚未归还导致下一个引擎 OOM。 |
| `gpu_wait_threshold_mib` | `2500` | 显存占用 ≤ 此值（MiB）视为空闲；等待上限 90 秒，超时后仍继续启动。无 `nvidia-smi` 时此功能自动跳过。 |
| `llama_cuda_lib` | `""`（空） | 自动发现的 llama.cpp 路由使用的 CUDA 运行时库目录，默认 `~/app/llama/cuda/lib`。Linux 注入 `LD_LIBRARY_PATH`，macOS 注入 `DYLD_LIBRARY_PATH`（本地构建/未签名二进制；系统签名二进制会被 SIP 剥离）；Windows 的 llama.cpp 构建自带所需 DLL，留空即可。 |

配套能力：

- **配置热重载**：配置页新增「↻ 重载配置」按钮（`POST /api/config/reload`）。网关也会在每次请求时按 `config.json` 的 mtime/size 签名检测外部改动并自动重载，无需重启即可生效；端口变更仍需重启网关。
- **多挂载点解析**：路由的 `model_path` 可以是相对路径（如 `AIStore/ComfyModels/LLM/models/foo.gguf`）或挂载点已变化的绝对路径。启动引擎前会按 `model_roots` 逐个候选根解析为当前存在的绝对路径（相对拼接 → 去掉旧挂载前缀拼接 → 按文件名有界递归搜索），并在日志里记录 `模型路径已重定位：旧 -> 新`。找不到时保持原值，由引擎日志报错。

---

## 4. 内置引擎

| Key | 引擎 | 探测的可执行文件 | 说明 |
|---|---|---|---|
| `llama.cpp` | llama.cpp | `llama-server` | 最常用的 GGUF 引擎 |
| `ollama` | Ollama | `ollama` | 启动 `ollama serve`，代理 `/api/chat` |
| `vllm` | vLLM | `vllm` | 高吞吐 GPU 推理 |
| `lmstudio` | LM Studio | `lms` | LM Studio CLI server |
| `seppia` | seppia | `seppia` | DFlash2/Native MTP 投机解码；`--drafter` 等由 `route.extra_vars` 传入 |
| `strata` | Strata | `strata` | MTP/DFlash2 投机解码；加载 `route.extra_vars.profile` 指向的 run config |

引擎需要你自己安装；LMR 不负责下载引擎或模型。找不到可执行文件时，在"引擎管理"页填绝对路径。Strata 默认端口 8080 与 LMR 网关冲突，路由必须显式设其它端口（示例用 8004）。

---

## 5. 路由一键导入模板与软链接管理（v1.2.0 新增）

### 5.1 路由一键导入模板（Linux 专用）

「路由配置」页顶部下拉框 ⏬ 提供 **4 个模板**，选中即新建路由（**不覆盖**已有路由或 profile），并在编辑弹窗中打开供你确认后再保存：

| 模板 | 引擎 | 说明 |
| --- | --- | --- |
| Strata · tuned（软连镜像） | strata | 模型经 `.strata-mirror` 软链接引用；目录移动后可一键修复软链接 |
| Strata · uncensored（软连镜像） | strata | 同上，uncensored 模型 |
| Strata · uncensored（绝对路径） | strata | profile 直接引用 D 盘绝对路径，不建软链接 |
| SePPia · Qwen4 uncensored（DFlash2） | seppia | 内置适配器，`drafter=dflash2`，无需 profile/软链接 |

- 端口自动避开已占用端口；软连模板仅在链接缺失时新建。
- 模板模型路径基于 `/run/media/zhan/d` 挂载点，**Windows/macOS 需自行修改路径与方式**（每个模板描述和路由页顶部均已标注）。
- 后端：`lmr/route_templates.py` + `GET/POST /api/route-templates[/import]`。

### 5.2 软链接管理（目录移动后快速恢复）

侧边栏「软链接管理」页可扫描受管根目录下的软链接并标出断链：

- **路径替换规则**：把旧挂载点前缀批量换成新目录，一键 `修复全部断链`；模型目录整体移动后无需改 profile 即可恢复。
- 支持新建软链接（含 suggested 目标）与删除；写入严格限制在受管根目录内，防止越界。
- 后端：`lmr/symlinks.py` + `/api/symlinks`（list/fix/fix-all/create/delete）与 `/api/symlinks/rules`。

### 5.3 Strata 运行配置在线编辑

路由编辑弹窗里，凡 `extra_vars.profile` 非空的路由都会显示「运行配置 JSON · 打开/编辑 JSON」按钮，点开即在页内编辑 profile。**编辑页内置「💡 修改指引」**：

- 常调项：`--spec`、`--draft-conf`、`drafting`（投机解码相关）；
- 显存/上下文相关项：按需微调；
- **不要改**：路径/端口/标识等字段（改错会导致引擎加载失败）。

保存走白名单（仅允许已配置的 strata profile 路径）并原子写入；在路由页点「启动」即重启对应引擎使其生效。

### 5.4 引擎启动进度（v1.2.1 新增）

点击「启动/切换」后会弹出进度窗口，实时显示以下阶段与平滑推进的进度条：

1. 释放旧引擎与显存 → 2. 解析引擎与模型路径 → 3. 引擎进程已启动 → 4. 正在加载模型（可能持续数分钟） → 5. 引擎就绪（100%）。

窗口同时显示已用时/超时时间与引擎日志尾部（最近 12 行），加载慢时也能看到真实进展；不想等待可点「后台运行」关闭窗口，启动继续在后台进行，就绪后仍会提示。网关侧通过 `GET /api/startup` 暴露进度快照，前端每 700ms 轮询一次；进度读取使用独立锁，不会被启动期的长锁阻塞。

---

## 6. 自定义引擎与 seppia / Strata 路由示例

任何暴露 OpenAI 兼容 API 的引擎，只要能"用一个命令带参数启动"，就能接入。步骤：

1. 在 `data/config.json` 的 `engines` 数组加入一个适配器对象。关键字段：`key`（唯一标识）、`executable`、`start_template`（用 `${exe}` `${model}` `${port}` `${host}` `${ctx}` 等占位符）、`health_path`、`models_path`、`chat_path`。
2. 在 `routes` 数组加入使用该 `engine` key 的路由；引擎特有参数放进 `extra_vars`。
3. 也可在 Web"引擎管理"页直接添加自定义引擎。

`seppia` 与 `strata` 自 **v1.1.1** 起已是内置预设引擎，无需导入适配器即可直接使用；`examples/seppia-adapter.json`、`examples/strata-adapter.json` 仅作为自定义适配器格式的参考模板保留，`examples/seppia-route.json` + `examples/strata-route.json` 是可直接使用的路由示例。

`examples/seppia-route.json`：演示把 seppia 的 `--drafter dflash2`、`--quant kv=seal2`、`--vram-budget auto` 等特有参数通过 `${drafter}` 和 `extra_vars` 接入。

`examples/strata-route.json`：用 `strata serve --profile ${profile} --port ${port} --host ${host}` 直接加载一份**已准备好的 run config**（`strata launch` 的下载器会强制要求原始 GGUF 分片，D 盘模型没有分片 1，故改走 serve），健康检查走 `/health`。适配器会把路由里残留的未定义 `${var}` 参数（如旧版的 `${size}`/`${drafting}`）连同其前置 flag 一起丢弃，保证命令合法。

### 调优版 Strata run config（备份 + 复用）

针对本机 RTX 3060（12GB）+ D 盘 NVMe 做了两处调优，生成备份：

- 原版：`.strata-mirror/install/strata-qwen4-35b-a3b-ud-iq4_xs.json`
- **调优版**：`.strata-mirror/install/strata-qwen4-35b-a3b-ud-iq4_xs-tuned.json`（`data/config.json` 的 strata 路由已指向它，`config.json.bak-*` 是改动前备份）

调优项与依据（`strata serve --profile <tuned> --plan` 已验证 exit 0）：

| 参数 | 原值 | 调优值 | 依据 |
|---|---|---|---|
| `--vram-reserve-mib` | 512 | 576 | 加载后仅剩 646MiB 空闲，日志告警显存 <512MiB 会掉到个位数 tok/s |
| `--ple-io` | (默认 direct) | mmap | D 盘是 NVMe，direct 实测 22MB/s，mmap 在 NVMe 上可快 40–100× |

手动启动调优版（普通终端，需能访问本机推理引擎与 GPU）：

```bash
strata serve --profile <调优后的 run config 路径> --port 8015 --host 127.0.0.1
```

> 下面「LMR 融合」一节记录的是本机（Ubuntu + RTX 3060）的调优与实测档案；路径为示例，`<...>` 占位符和 `~/...` 表示需按你的机器替换。

该脚本仅设置 `STRATA_DATA_DIR/INSTALL_DIR`、`XDG_STATE_HOME/CONFIG_HOME`、`STRATA_RUNTIME_DIR` 指向 `.strata-mirror`，再 `strata serve --profile <tuned> --port <port> --host 127.0.0.1`。run config 内路径全是绝对路径，无需这些环境变量即可 `--plan`；脚本保留环境变量是为了与既有目录布局一致。

### LMR 融合

`data/config.json` 已把 strata 路由切到调优版（`qwen4-35b-strata-tuned` / id `strata-qwen4-35b-tuned`，端口 8004）：

- `engines[].start_template`（strata）= `${exe} serve --profile ${profile} --port ${port} --host ${host}`
- 路由 `extra_vars.profile` = 调优版 run config 绝对路径；`env` = 上述五个 mirror 目录变量（避免 Strata 写只读的 `~/.local/state`）
- `examples/strata-adapter.json` / `examples/strata-route.json` 是等价的可导入示例

融合测试（在无 GPU 的沙箱里）已验证到命令层：`lmr.cli serve-headless` 起网关 → `/api/routes` 正确加载调优路由 → `POST /use` 生成并拉起正确命令
`strata serve --profile <tuned> --port 8004 --host 127.0.0.1`。引擎成功加载 run config 后，在最后一步因无 GPU 的环境 `nvidia-smi` 无输出、`no CUDA-capable device is detected` 退出——**这是该环境无 GPU 所致，非配置问题**。在有 GPU 的真实终端里按下面步骤即可完成端到端启动。

**完整启动步骤（推荐用 `scripts/start.sh`：它会自动 cd 到项目根目录，避免 `ModuleNotFoundError: No module named 'lmr'`——`lmr` 是项目内的本地包，未 pip 安装，直接 `python3 -m lmr.cli` 必须先手动 cd）：**

```bash
./scripts/start.sh --no-browser
# Windows: scripts\start.bat 或 powershell -File scripts\start.ps1（均默认 8080）
```

等价写法（必须先在根目录）：`python3 -m lmr.cli serve-headless`。两者都起网关 + Web 控制台（`127.0.0.1:8080`）、不开浏览器。`start.sh` 还支持 `--port 8080`、`--host`、`--lan`（绑定 0.0.0.0）；不带 `--no-browser` 则会自动打开浏览器（对应 `serve`）。

另开一个终端切换到调优路由（或直接在 Web 控制台点「启动」）：

```bash
curl -X POST http://127.0.0.1:8080/use \
  -H 'Content-Type: application/json' \
  -d '{"model":"strata-qwen4-35b-tuned"}'
```

验证：

```bash
curl http://127.0.0.1:8004/health           # Strata 后端
curl http://127.0.0.1:8080/health           # active 应显示 qwen4-35b-strata-tuned
curl http://127.0.0.1:8080/v1/models        # 列出路由
```

### Strata + DFlash2 投机解码（调优版的 DFlash2 变体）

在调优版基础上追加 DFlash2 投机解码（小 drafter 先猜多个 token，大模型一次校验），预期进一步提速：

- **DFlash2 主变体 run config**：`.strata-mirror/install/strata-qwen4-35b-a3b-ud-iq4_xs-tuned-dflash2.json`
  - 在调优版基础上设 `"drafting": "dflash2"`，追加
    `"dflash2": {"pack": "<.strata-mirror/data/dflash2/qwen4-35b-a3b-dflash2.q4_0-selq4.pack>", "tap": "block-input"}`，并移除 `qwen4_mtp` / `qwen4_mtp_mode`。
  - **已按真实 GPU 实测把参数调到最优**：`user_args: ["--spec","6","--draft-conf","0.5"]`。修改前备份为 `.strata-mirror/install/strata-qwen4-35b-a3b-ud-iq4_xs-tuned-dflash2.json.bak-20261210-145006`（原值 spec 5）。依据见下方调参矩阵与实测榜。
  - `strata serve --profile <cfg> --plan --output json` 验证：引擎参数含 `--draft dflash2 --draft-model <pack> --draft-fallback none --mtp-draft-vocab <vocab> --spec 6 --draft-conf 0.5 --draft-tap block-input`。
- 单独启动脚本：`launch-strata-qwen4-tuned-dflash2.sh <port>`（默认 8016）。
- 网关路由：`strata-qwen4-35b-tuned-dflash2` / `qwen4-35b-strata-tuned-dflash2`，端口 **8005**。

### DFlash2 调参矩阵与自动择优

DFlash2 只有两个真正影响速度的旋钮（依据 `strata_control/drafting.py` 源码实测常量）：

| 旋钮 | 含义 | 候选值 |
|---|---|---|
| `--spec` | 投机窗口宽度（一次猜几个 token） | 4 / 5 / 6 / 8 |
| `--draft-conf` | 接受阈值（越低越激进） | 0.35 / 0.5 / 0.65 |

**关键发现（2026-12-10 真实 GPU 实测，已推翻早先推测）**：源码/层型推测的 `.strata tier 最优 --spec 5 --draft-conf 0.5` 在 RTX 3060 实测只排第 7（83.69 tok/s）；真正最快的是 **`--spec 6 --draft-conf 0.5`（88.49 tok/s，1.42× baseline）**。所有变体已用 `strata serve --plan --output json` 验证注入正确。由于 `drafting.apply()` 以 `user_args` 为准（person's own `--spec`/`--draft-conf` 覆盖自动值），每个变体都用 `user_args` 显式注入。

`gen_df2_tuning_matrix.py` 生成了 7 个变体 config + 网关路由（端口 8006–8012）+ 清单 `data/df2-tuning-manifest.json`；重复运行是幂等的（端口/矩阵顺序保持不变，`recommended` 由 `RECOMMENDED_ID` 指向实测 winner）：

| 变体 id | --spec | --draft-conf | 实测 tok/s（2 次均值） | 相对 baseline | 端口 |
|---|---|---|---|---|---|
| `strata-df2-s6-c050` | 6 | 0.5 | **88.49**（91.02 / 85.96） | +26.10，**1.42×** | 8011 |
| `strata-df2-s5-c065` | 5 | 0.65 | 86.80（88.19 / 85.41） | +24.41，1.39× | 8012 |
| `strata-qwen4-35b-tuned-dflash2`（原主变体） | 5→6 | 0.5 | 85.92（91.63 / 80.22） | +23.53，1.38× | 8005 |
| `strata-df2-s8-c050` | 8 | 0.5 | 85.52（90.08 / 80.96） | +23.13，1.37× | 8009 |
| `strata-df2-s4-c050` | 4 | 0.5 | 84.97（81.15 / 88.80） | +22.58，1.36× | 8008 |
| `strata-df2-s5-c035` | 5 | 0.35 | 84.13（88.75 / 79.51） | +21.74，1.35× | 8010 |
| `strata-df2-s5-c050`（旧推荐） | 5 | 0.5 | 83.69（85.53 / 81.86） | +21.30，1.34× | 8006 |
| `strata-df2-s6-c035` | 6 | 0.35 | 82.24（83.27 / 81.21） | +19.85，1.32× | 8007 |
| `strata-qwen4-35b-tuned`（无投机 baseline） | — | — | 62.39（63.13 / 61.66） | — | 8004 |

完整权威结果存于 `data/df2-tuning-results.json`（含逐次 runs 与原始 benchmark 响应）。DFlash2 确认生效：引擎日志有 `DFlash2 drafter on (...), drafts accepted 5 of 8`，argv 含 `--draft dflash2 --draft-fallback none`；日志里的 `draft layer is not complete` 只针对未放 MTP 文件的调优 baseline，与 DF2 变体无关。

**一键自动测速择优**（普通终端、真实 GPU、网关已启动）：

```bash
# 在项目根目录执行
./scripts/start.sh --no-browser
python3 auto_tune_df2.py --max-tokens 128 --repeats 2
```

脚本通过 `/api/benchmark` 逐个启动每个路由测 `tokens_per_second`，多次重复取平均，按 tok/s 排序，把 `data/df2-tuning-results.json` 存盘并打印推荐配置。网关会在不同路由间自动切换引擎，无需手动起停。固定提示词 + 较长 `max_tokens`（≥128）+ 多次重复可让速率更稳定；投机解码加速比依赖 prompt 与接受率，短 prompt 差距可能不明显。

本次实测命令：`python3 -u auto_tune_df2.py --max-tokens 128 --repeats 2`（日志 `data/df2-tuning-run.log`），上表即其输出；`--max-tokens 8` 的短探测全在 16–18 tok/s，纯属 prompt 开销、不具参考性，勿用。

简单两版对比仍可用：`bash bench_strata_dflash2.sh 64 "请用三句话介绍一下你自己，并说明你擅长做什么。"`。

> 实测已在看到 RTX 3060 的真实终端完成，结果见上表与 `data/df2-tuning-results.json`。主变体 profile 的 `user_args` 已固化为实测最优的 `--spec 6 --draft-conf 0.5`（备份 `.strata-mirror/install/strata-qwen4-35b-a3b-ud-iq4_xs-tuned-dflash2.json.bak-20261210-145006`）；如引擎仍在用旧参数，重启路由 `strata-qwen4-35b-tuned-dflash2` 即可加载新值。
>
> **调参收尾（2026-12-10）**：7 个 `--spec/--draft-conf` 变体路由（8006–8012）测完后已从网关 `data/config.json` 删除（经 `/api/routes/delete`，逐个 HTTP 200），LMR 总览界面保留 3 个固定路由：`Qwen4-35B-Q4`、`strata-qwen4-35b-tuned`、`strata-qwen4-35b-tuned-dflash2`；原 `llama3-2-3b-llamacpp` 固定路由已删除，改由「通用 llama 入口」自动发现生成 `auto-*` 路由（见下节）。`gen_df2_tuning_matrix.py` 仍是权威的调参矩阵生成器，需要重跑批量基准时执行它即可重新生成 7 个变体路由；`data/df2-tuning-results.json`、`data/df2-tuning-manifest.json` 保留作为实测档案。

### 通用 llama.cpp 入口（2026-12-10 更新：取代固定 llama3 路由）

早期固定路由 `llama3-2-3b-llamacpp`（端口 8016）已删除，取而代之的是**通用 llama.cpp 自动发现入口**：启动网关时扫描 `settings.model_roots`，把每个完整 LLM GGUF 自动补成一条带正确参数的路由，任何新模型丢进目录即可用，无需手写路由。

- **GGUF 元数据解析**（`lmr/discovery.py`）：纯标准库读 GGUF header，两遍扫描 KV（先全读入 raw dict 再挑 `general.*` + arch 前缀结构键），修正了 `_read_array` 的元素类型/计数字节序。能读到 `general.architecture`、`{arch}.expert_count`、`{arch}.expert_used_count`、`{arch}.context_length`、`block_count` 等。
- **参数推断**（`infer_llama_params()`）：MoE（`expert_count` 且 `expert_used_count` 均 > 0）→ `--cpu-moe --moe-cache-mib`（模型 ≥25 GiB 给 6144，≥10 GiB 给 4096，否则 2048）、ctx=8192；dense → 无 MoE flag、ctx=4096(>8 GiB) 或 8192；ctx 再与元数据 context_length 取 min。端口从 51001 起避让已用端口，每个模型独立端口。
- **适配命令**（`lmr/adapters.py`）：llama.cpp 模板加 `${moe_flags}`；`build_command` 会丢弃未替换变量（dense 路由不会有空的 `--cpu-moe`）。引擎可执行文件从 PATH 探测，也查找 `~/app/llama/bin/*/llama-server` 等常见位置；在设置页可填绝对路径。CUDA 库目录 `settings.llama_cuda_lib`（默认 `~/app/llama/cuda/lib`）在 Linux 作为 `LD_LIBRARY_PATH`、macOS 作为 `DYLD_LIBRARY_PATH` 注入路由 env；Windows 的 llama.cpp 构建自带所需 DLL，留空即可。
- **过滤规则**：只收录 `.gguf` 且 ≥500 MiB 的完整模型；跳过 `mmproj*`、`/image/` 目录、`*-00002-of-00002.gguf` 分片、safetensors/bin sidecar。
- **原生 WebUI**：每条自动路由带 `native_webui`（`http://127.0.0.1:<port>`），启动后「启动」按钮会打开引擎自带的 Web UI。
- **前端**：模型库扫描结果的表格新增「llama 参数」列（MoE/dense 标签 + ctx + 缓存 + 端口）；扫描目录留空时按设置里的模型根目录；设置页新增「llama.cpp CUDA 库目录」输入框。
- **API 模型名**：OpenAI 客户端用路由的**显示名**（如 `Llama-3.2-3B-Instruct-uncensored-Q8_0`）作为 `model` 字段；`auto-*` 是内部路由 ID，用于 `POST /use`。
- **验证（端到端，本机档案）**：`auto_discover=true` + 两个模型根（示例 `<模型根目录 A>`、`<模型根目录 B>`）启动后自动补 7 条路由（含 `auto-llama-3-2-3b-...` :51003、`auto-qwen4-35b-a3b-trunk40` :51012 MoE cache4096 等）。`POST /use {"model":"auto-llama-..."}` → 后端就绪（engine llama.cpp，port 51003）；直连 `:51003/v1/chat/completions` → `1+1等于2`，经网关 `http://127.0.0.1:8080/v1/chat/completions`（带 `model` 显示名）→ `5+5等于10`。固定路由 `llama3-2-3b-llamacpp` 已从 `data/config.json` 删除，由通用入口替代。
- **手动补路由**：`POST /api/models/auto-discover`；前端「模型库 → 自动发现并补路由」。删除全部 `auto-*` 路由后重启网关即可按新规则重新生成。

seppia 与 Strata 都不做内置预设，因为是小众定制引擎、几乎没人预先安装，做成自定义示例更有教学价值。

### Llama 路由（并列网关：8080 总管理入口 + 8005 llama 原生入口，2026-12-10 修订）

llama.cpp 原生支持多模型路由：启动一个通用入口后动态扫描模型目录加载 GGUF 列表，用户选模型时由 llama 分配一个 5 位端口（如 33221）给该后端，可用 llama 自带 WebUI 打开。这与上面「一个 GGUF 一条自动路由（51001…）」的模式不同。

**「两层路由」实测结论（用户 m02866）**：原先设想的 `8080 → 8005 → 5 位后端` 两层链路在 Agent 侧不通——

```
Agent 实测：
  base_url = http://127.0.0.1:8080/v1  →  只列出 3 个模型（1 SePPia + 2 Strata），无 llama GGUF
  base_url = http://127.0.0.1:8005/v1  →  列出 llama 识别的全部 GGUF
```

因此按**并列网关**定位，控制台/文档不再宣称两层路由：

```
8080  总管理入口（聚合 SePPia/Strata/llama 三类模型 + 管理 UI；也代理 llama chat）
8005  llama 原生多模型入口（Agent 只要 llama GGUF 时直接指向此端口）
       └─ 每模型 5 位端口（如 33221）由 llama 按需分配，由 8005 路由转发
          WebUI 走 8005/?model=<id> 由路由转发（不能直连 5 位后端端口）
```

> 补充：后续已在网关 `/v1/models` 加入 llama 路由聚合并将 chat 直通 llama 后端（见下「网关代理直通」），本机 curl 验证 8080 已能列出 llama 模型并转发 chat。但 Agent 实测的现象是真实存在的，故保留 8005 作为并列、可直接使用的 llama 入口；两种接法都有效。

**关键不变量（2026-12-10 修正）**：
1. **启动总路由不加载任何引擎**：llama-server 默认 autoload=ENABLED，必须显式加 `--no-models-autoload`；启动后模型列表全为「未加载」、无 5 位后端进程。
2. **同时只能有 1 个模型加载**：`--models-max 1`；`load_model()` 在加载目标前遍历 `/v1/models` 找到所有已加载模型并先 `POST /models/unload`，再 `POST /models/load`，保证切换模型时先卸载旧的。
3. **WebUI 不能直接开 5 位后端端口**：llama 后端对浏览器请求返回 403 `permission_error`「Browser requests must go through the router」；必须用路由页 `http://127.0.0.1:8005/?model=<id>`（本控制台「原生 WebUI」按钮即生成此链接）。`curl` 直连需带 `--compressed`，否则 415 `gzip is not supported by this browser`。
4. **★全局单引擎（m03139，12GB 显存有限）**：LMR 运行时**全场只允许 1 个推理引擎**——llama 路由与 seppia/strata 路由之间严格互斥。实现于 `Gateway._free_engines(keep)`：启动 llama（`/api/llama/start`）、经代理或控制台加载任意 llama 模型（`proxy()`/`POST /api/llama/load`）、或启动任一 seppia/strata 路由（`ensure_route()`）时，**先停掉其它引擎并调用 `portability.wait_gpu_free()` 等显存释放**再启动目标；`stop_active()`（总览「停止」）也统一走该逻辑同时停两族。切换引擎会先卸载/停止当前引擎，绝不会因为残留进程导致 OOM。

- **配置段**：`config.json` 顶层 `llama_router`：`{enabled, port:8005, host, models_max:1, models_roots:[], preset_overrides:{}, extra_args:{}}`。`enabled=true` 后网关启动时自动建 manager；`models_roots` 留空则复用 `settings.model_roots`（独立于全局模型库设置）。
- **端口可改可保存**（m02866）：控制台「Llama 路由」页端口框可编辑；`POST /api/llama/settings {"port":8015}` 写入 `config.json` 并触发自动重启（`gateway._sync_llama_router()` 比对新旧端口，stop 旧 + start 新）。实测 8005→8015→8005 切换成功，无需手动重启。模型根同样可在页面 `<textarea>` 编辑后点「💾 保存设置」写入 `llama_router.models_roots`，再点「重新生成预设」刷新模型列表。
- **独立模型根 + mmproj 多模态识别**（m02866）：预设扫描 `llama_router.models_roots` 下的 `.gguf`（≥500 MiB，跳过 `mmproj-*` 及分片）。`mmproj-*.gguf` **不作为独立模型列出**，而是与同目录主模型**严格配对**（不跨兄弟子目录，避免误配）：配对成功即写成预设的 `mmproj = <path>`、后端命令行自动加 `--mmproj <path>`，`/v1/models` 与控制台列表带 `multimodal/mmproj` 字段。实测 12 个模型中 5 个正确标为多模态、模型列表不再出现 mmproj 条目。
- **预设生成**（`lmr/llama_router.py`）：用 `infer_llama_params` 推断 MoE/ctx，写成 INI 预设 `data/llama-router-preset.ini`，每个模型一个 `[id]` 分节（`model/ctx-size/n-gpu-layers/log-colors=off`，MoE 加 `cpu-moe=true` + `moe-cache-mib`，多模态加 `mmproj`）。叠加 `preset_overrides`。注意 llama-server 的 `--models-dir` 只接受**单个**目录（多个只取最后一个，逗号分隔会报错），所以这里用 `--models-preset` 预设文件统一列举，绕开该限制。
- **启动**：`cmd = [exe, --host, --port, --models-preset, preset, --models-max 1, --no-models-autoload]`；exe 从 PATH / 常见安装位置探测（可在设置页指定绝对路径），Linux `LD_LIBRARY_PATH`、macOS `DYLD_LIBRARY_PATH` 注入 `~/app/llama/cuda/lib`。日志 `data/logs/llama-router.log`，POSIX 用 SIGTERM 进程组、Windows 用 `taskkill /T /F` 停止。
- **按需加载/卸载**：llama-server b13071 有原生 `POST /models/load {"model":"<id>"}` 与 `POST /models/unload {"model":"<id>"}`（不再靠 chat 请求触发）；加载后轮询 `GET /v1/models`，从 `status.args` 的 `--port <5位数>` 提取后端端口。返回 `webui_url = base_url + "/?model=" + urlencode(id)`。
- **API**：`GET /api/llama/status`（含 `models_max`/`autoload`/`models_roots`/`multimodal`）、`GET /api/llama/preset`、`POST /api/llama/start|stop|preset|load|unload|settings`。Web 控制台「Llama 路由」页可一键启动/停止、改端口和模型根并保存、看模型列表与多模态徽章、点「加载」（先卸载旧模型）、点「原生 WebUI」经路由打开、点「卸载」。
- **网关代理直通**：`POST /v1/chat/completions` 带 llama 路由中的模型名时，若该模型不在 `config.routes`，网关会调用 `llama_router.load_model()`（自动卸载当前模型）并直接代理到分配的 5 位端口——因此 Agent/对话页可用任意 GGUF 显示名，无需在路由表登记。同时 `/v1/models` 把 llama 路由模型以 `owned_by=llama-router` 聚合进来，带 `multimodal` 标记。
- **/health 语义**：无引擎加载时仍返回 **HTTP 503 / status=degraded**（`auto_tune_df2.py` 依赖此信号），新增 `gateway_ready:true`、`engine_loaded:false`、`llama_router:{running,base_url,port,loaded[]}` 字段；前端据此显示「网关就绪 · 未加载引擎 / 引擎待命」而非误导性的「后端未运行」。
- **端口编排**：`strata-qwen4-35b-tuned-dflash2` 从 8005 移到 **8012**，把 8005 让给 llama 路由（贴合用户举例）。网关仍 8080。
- **取代扁平 `auto-*` 路由**：llama 路由启用时（`llama_router.enabled=true`），`auto_discover_models()` 直接跳过、不再为目录里每个 GGUF 生成一条 `auto-*` 单模型路由（51001…）。已删除旧的 7 条 `auto-*` 路由并把 `settings.auto_discover` 置 `false`——所有 GGUF 统一由 8005 入口按需加载，路由表保持精简（当前仅 3 条 SePPia/Strata 路由 + 1 个 8005 入口）。
- **运行时表区分**：`lmr/runtime.py` 把带 `--models-preset`/`--models-dir` 的路由进程标记为 `llama.cpp-router`，后端进程仍为 `llama.cpp`，并过滤僵尸/defunct 进程，避免误报"运行中"。
- **★端到端验证**（本机，2026-12-10 18:17）：重启网关→重新生成预设→按 8005 PID 清理孤儿路由→`POST /api/llama/start` → `{ok:true, port:8005, models:12, pid:...}`，命令行含 `--models-max 1 --no-models-autoload`，**无后端进程/无已加载模型**；`GET /api/llama/status` → `loaded:[]`、5 个多模态模型、`/v1/models` via 8080 共 12 条 llama 模型且**无 mmproj 独立条目**；8080 chat `Qwen3-4B-Instruct-2507-Q4_K_M` → `OK 😊`、分配端口 53345，再切 `Ornith-1.5-9B-MTP-Q4_K_M` → `loaded` 仍恰好 1 个（端口 39151）、后端进程树仅 1 router + 1 child 且 child 命令行含 `--mmproj ...mmproj-Ornith-1.5-9B-BF16.gguf`。端口 8005→8015→8005 热切换验证通过。
- **★全局单引擎实测**（本机，2026-12-10 18:44）：网关重启加载新代码后——① `POST /api/llama/start` → 仅 1 个 router 进程、无后端；② `POST /use {"model":"qwen4-35b-strata-tuned"}` → llama 路由被自动停止，只剩 strata 栈（strata.py + strata engine）；③ 再 `POST /api/llama/start` → strata 被自动停止，只剩 llama router；④ `POST /api/llama/load` 连载两模型 → `loaded` 恒为 1（A→33745，切 B→34045），进程树恒为 1 router + 1 child（child 带 `--mmproj`）；⑤ `POST /api/llama/stop` → 无残留引擎进程，`/health` 回到 `gateway_ready:true, engine_loaded:false`。修复过程中发现并修正一处回归：移除局部 `settings` 变量后 `ensure_route()` 仍有引用导致 `NameError: name 'settings' is not defined`，已在调用前重建该变量。
- **★状态展示修复**（2026-12-10 18:56，m03330）：总览/运行时状态错乱的两个根因——① 导航切换回总览时未调用 `refreshAll()`，`useRoute()`（启动引擎）只刷新运行时页不刷新总览，导致运行时已加载 strata、总览却显示「未加载」；② 两页均无「当前引擎链接地址」展示。修复：`app.js` 导航 `page==='overview'` 时 `refreshAll()`；总览与运行时各新增「当前引擎」链接条，读取 `/health` 的 `engine/active_model/native_webui`（加载 llama 路由时回退到 `llama_router.base_url`），显示引擎名+原生 URL 并提供「打开引擎界面 ↗」（Agent 调用仍走网关 `/v1`）。`/health` 本身一直正确返回 `status:ok, engine:strata, active_model:qwen4-35b-strata-tuned-dflash2, port:8012, native_webui:http://127.0.0.1:8012`；静态文件由网关从磁盘实时读取，浏览器刷新即生效，无需重启网关。
- **★对话页与当前引擎对齐**（2026-12-10 19:19，m03420）：此前主界面「对话」固定用 `ROUTES[0].name` 作为模型名，与全局单引擎/当前加载状态脱节。修复：① 对话页新增「当前引擎」链接条（与总览/运行时同源，读取 `/health`，llama 路由回退到 `llama_router.base_url`）；② 模型下拉改为从网关 `/v1/models` 拉取（静态路由 + llama 路由 GGUF 聚合），默认选中 `/health.active_model`（当前已加载模型）；③ 全屏 `/chat` 页同步改造，显示当前引擎标签+链接，选择其它模型会按需切换引擎（全局同时仅 1 个引擎）；④ 两处回复解析兼容 `reasoning_content`（seppia 等推理模型 `content` 为空时回退显示推理文本）；⑤ 每次发送后重新拉取状态，模型/引擎切换后链接条与下拉自动刷新。对话调用始终走网关 `http://127.0.0.1:8080/v1`。
- **★总览不显示 llama 已加载模型 bug**（2026-12-10 19:57，m03511）：现象——运行时页能显示 llama 路由链接及已加载模型，总览却一直显示「未加载引擎 / 活跃模型 —」。根因：`refreshAll()` 用 `api('/health')` 读取健康状态，而 `/health` 在无 seppia/strata 活跃引擎时返回 **HTTP 503**，`api()` 对非 2xx 抛错并丢弃响应体——但 503 的 body 里恰恰带着 `llama_router.loaded`（llama 已加载模型列表）；运行时页用原始 `fetch`+`json()`（忽略状态码）故能读到。修复：`refreshAll()` 改用原始 `fetch('/health')`+`json()` 解析（200/503 均读 body）；`stModel` 在 `health.active_model` 为空时回退显示 `llama_router.loaded`。实测当前 `/health` 为 503 + `llama_router.loaded=['Llama-3.2-3B-Instruct-uncensored-Q8_0']`，修复后总览横幅显示「网关就绪·引擎待命 / Llama 路由…已加载 1 个模型」、链接条与活跃模型均正确显示。静态文件浏览器刷新即生效。

**调优配置备份**：
- `backups/config.tuned-20261210-165609.json`：调优完成后的快照（融合测试前留底/回滚）。
- `backups/config.llama-router-fixed-20261210-1735.json`：修正路由后的快照（`models_max:1`、无 autoload、3 条引擎路由），用于 LMR 融合测试前留底。
- `backups/config.parallel-gateway-20261210-1818.json`：并列网关 + llama 端口可改 + 独立模型根 + mmproj 配对修订后的当前快照。
- `backups/config.single-engine-20261210-184512.json`：全局单引擎互斥实现并端到端验证后的当前快照（LMR 融合测试前留底）。

相关文件：`lmr/llama_router.py`、`lmr/config.py`、`lmr/gateway.py`、`lmr/web/index.html`、`lmr/web/assets/app.js`、上述 3 份 `backups/*.json`。

### 可移植性与运维增强（2026-12-10 新增，逐步实现并调通）

从旧 seppia-router 移植了 4 项能力，落在 `lmr/portability.py`（纯标准库、best-effort）与网关/前端接线：

1. **配置热重载**：`Gateway._config_signature()` 用 `(config.json 的 mtime_ns, size)` 做签名；`maybe_reload_config()` 在每次请求时比对，外部直接改文件也能自动重载。`POST /api/config/reload` 支持手动强制重载，设置页有「↻ 重载配置」按钮。
2. **启动自动发现**：`Gateway.auto_discover_models()` 扫描 `model_roots`（默认 `portability.DEFAULT_MODEL_ROOTS`），按已登记路由的路径/文件名去重，把新模型补成 `llama.cpp` 路由并分配空闲端口（从 51001 起）。`settings.auto_discover=true` 时 `cmd_serve` 启动时自动执行；也可 `POST /api/models/auto-discover` 手动触发。
3. **多挂载点解析**：`portability.resolve_model_path()` 按「绝对路径直取 → 相对路径拼接各根 → 去掉旧挂载前缀拼接 → 按文件名有界递归（深度≤8）」解析；`Gateway.ensure_route()` 启动引擎前调用它，把重定位写进日志。
4. **切引擎前等显存**：`portability.wait_gpu_free()` 轮询 `nvidia-smi --query-gpu=memory.used`，占用 ≤ 阈值即返回；`ensure_route()` 仅在换引擎（旧 `_active != rid`）且 `gpu_wait_enabled` 时等待，超时 90 秒仍继续。无 GPU 环境自动跳过。

**验证结果**（本机 RTX 3060，`nvidia-smi` 可用）：

- `POST /api/config/reload` → `{"status":"ok","reloaded":true,"routes":4}`；自动重载签名随文件写入更新，无误判。
- 路径解析：相对路径（如 `<模型根目录>/AIStore/.../Llama-3.2-3B-...gguf`）按候选根逐个解析；旧挂载绝对路径（如 Linux `/mnt/d/...` 恢复到 Windows 时映射 `D:\...`）→ 新根；不存在路径保持原值。不可访问的根目录会被跳过而不中断扫描。注意：文件名递归搜索在超大盘上较慢，仅用于路径失效兜底，正常相对/绝对匹配是 O(1)。
- `wait_gpu_free(threshold=100, timeout=5)` → 5 秒后 `False`（当前占用 530 MiB，未达阈值，正确超时）；`threshold=64000` → 立即 `True`。
- `auto_discover`（`auto_discover=false`）→ `added: 0`；前端按钮、API 均可用。

相关文件：`lmr/portability.py`（新增）、`lmr/gateway.py`、`lmr/cli.py`、`lmr/config.py`、`lmr/web/index.html`、`lmr/web/assets/app.js`。

---

## 7. 基准测试

"基准测试"页可选择路由 + 引擎，加入多个任务后后台执行。每个任务用同一段提示词做短生成，记录首 token 前的总耗时、生成 token 数和 **tok/s**，结果表格给出推荐（最快引擎）。测试过程会切换引擎，因此请逐个查看结果。

---

## 8. 目录结构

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
│   ├── portability.py    # 可移植性：多挂载点解析 + 显存等待（2026-12-10 新增）
│   ├── stats.py          # 调用统计
│   ├── symlinks.py       # 软链接管理（扫描/修复/新建/删除）＋路径替换规则
│   ├── route_templates.py # 路由一键导入模板（Strata×3 + SePPia×1，Linux 专用）
│   ├── gateway.py        # 路由网关 + Web API + 基准测试 + 启动进度快照
│   └── web/              # Web 控制台（无构建，含引擎启动进度弹窗）
│       ├── index.html
│       ├── chat.html
│       ├── logs.html
│       └── assets/{style.css,app.js}
├── scripts/              # 三平台启动脚本
│   ├── start.sh
│   ├── start.bat
│   └── start.ps1
├── examples/             # 自定义引擎示例（seppia、Strata）
├── data/                 # 便携数据（运行后自动生成，已 gitignore）
├── .gitignore
└── README.md
```

## 9. 隐私与说明

所有数据只存在本机；不上传任何模型或提示词。引擎与模型的安装/许可由用户自行负责。LMR 仅做进程编排与 API 转发。
