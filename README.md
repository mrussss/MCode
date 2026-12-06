<h1 align="center">
  <img src="docs/assets/mcode-banner.webp" alt="MCode — Terminal Coding Agent" width="100%">
</h1>

<p align="center">
  <strong>一个运行在终端里的 Coding Agent，能读代码、改文件、跑测试，也能接着上次的会话继续做。</strong>
</p>

<p align="center">
  <a href="python/pyproject.toml"><img src="https://img.shields.io/badge/Python-3.15-79C5AA?style=flat-square&amp;logo=python&amp;logoColor=white&amp;labelColor=192326" alt="Python 3.15"></a>
  <a href="tui/package.json"><img src="https://img.shields.io/badge/Node.js-22.19%2B-79C5AA?style=flat-square&amp;logo=node.js&amp;logoColor=white&amp;labelColor=192326" alt="Node.js 22.19+"></a>
  <a href="https://github.com/earendil-works/pi"><img src="https://img.shields.io/badge/Pi%20TUI-1.7.0-79C5AA?style=flat-square&amp;labelColor=192326" alt="Pi TUI 1.7.0"></a>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#终端操作">终端操作</a> ·
  <a href="#后台任务">后台任务</a> ·
  <a href="#架构">架构</a> ·
  <a href="#terminal-bench-21-评测">评测</a> ·
  <a href="#开发与验证">开发与验证</a> ·
  <a href="docs/README.md">文档</a>
</p>

## 在终端里做什么

| 场景 | MCode 的做法 |
| --- | --- |
| 理解一个陌生仓库 | 用 `ls`、`search` 和 `read` 找到入口与调用路径，在终端流式呈现回答 |
| 修复问题并运行测试 | 用 `edit`、`write` 和 `bash` 修改与验证，默认模式下由你逐次审批 |
| 任务进行中改变方向 | 用 Steering 注入新要求，用 Follow-up 排队下一项任务，或按 `Esc` 取消 |
| 从同一段历史试两种方案 | 用 `/fork` 创建分支，用 `/branch` 切换，也可以通过 `/tree` 选择节点回退 |
| 持续处理长会话 | 在模型输入接近预算时生成上下文摘要，会话历史以 JSONL 保存在 `~/.mcode/sessions` |
| 让构建、测试或开发服务器继续跑 | 后台 Bash 返回 Job ID，Agent 可以同时查代码，之后再查状态、退出码和日志尾部 |

### 🏆 一次修复怎么推进

从失败现象出发，把同一条任务从定位推进到验证。刚进入仓库时，可以先从这条提示词开始。

> 定位这个项目的测试入口，找出与当前改动最相关的测试，先说明要检查什么，再运行检查并报告实际结果。

1. **定位**。用 `ls` 获取模块轮廓，用 `search` 找入口或报错位置，再用 `read` 查看上下文。
2. **修改**。确认要改的范围以后，用 `edit` 做精确替换。审批会展示工具和目标，你可以逐次批准。
3. **验证**。短检查直接在前台运行。预计耗时较长的测试或构建可以在后台启动，期间继续读代码，再通过 Job ID 回看结果。
4. **继续探索**。通过会话树回到某一步，分叉尝试另一种方案。会话分支管理的是对话历史。工作区文件的版本和回退由 Git 管理。

## 快速开始

在 Linux、macOS 或 WSL 的 Bash 中从源码启动。准备 **Node.js 22.19+** 和 **uv**，由 `uv` 为内核准备 Python 3.15 和项目依赖。 [uv 的 Python 管理文档](https://docs.astral.sh/uv/guides/install-python/)

### 1. 构建终端界面

```bash
git clone https://github.com/mrussss/MCode.git
cd MCode
npm --prefix tui ci
npm --prefix tui run build
```

### 2. 配置 DeepSeek 官方 API

先创建一个 API Key。示例使用 DeepSeek 官方的 `deepseek-flash` 模型。 [API Key 管理](https://platform.deepseek.com/api_keys) · [DeepSeek 官方模型](https://api-docs.deepseek.com/quick_start/pricing/)

在仓库外创建配置文件，再用编辑器填入下面的内容。

```bash
mkdir -p "$HOME/.config/mcode"
(umask 077; touch "$HOME/.config/mcode/deepseek.env")
```

```bash
export MCODE_PROVIDER=deepseek
export MCODE_BASE_URL=https://api.deepseek.com
export MCODE_MODEL=deepseek-flash
export MCODE_API_KEY='替换为你的 DeepSeek API Key'
```

### 3. 启动 MCode

在 MCode 仓库根目录执行。

```bash
source "$HOME/.config/mcode/deepseek.env"
./tui/bin/mcode.js
```

试一条任务，看看模型回复、工具调用和结果如何出现在同一个会话里。

> 用 `ls` 和 `read` 找到这个项目的启动入口，告诉我从 CLI 到模型请求经过了哪些文件。

启动其他项目时，追加 `--workspace /path/to/project`。追加 `--fullscreen` 可以在全屏视口中滚动历史，`--continue` 会恢复最近一次会话，`--help` 会显示完整的启动参数。

### 📂 把 MCode 放在工具目录里

从 MCode 仓库启动时，`--workspace` 可以指向其他代码库。后续的文件查找、Bash 工作目录和项目指令都使用你选定的路径。

```bash
./tui/bin/mcode.js --workspace "$HOME/projects/my-app" --fullscreen
```

### 🧠 模型和配置

| 配置项 | 用途 |
| --- | --- |
| `MCODE_PROVIDER` | 选择供应商，例如 `deepseek`、`openai` 或 `anthropic` |
| `MCODE_MODEL` / `--model` | 设置启动模型。命令行参数覆盖环境变量 |
| `MCODE_API_KEY` | 供应商凭据。也可以使用供应商对应的变量，例如 `DEEPSEEK_API_KEY` |
| `MCODE_BASE_URL` | 指定 API 地址，可以指向官方服务或所用的兼容服务 |
| `MCODE_THINKING` / `--thinking` | 设置 DeepSeek 启动档位。命令行参数覆盖环境变量 |
| `MCODE_SESSION_DIR` | 自定义会话目录，默认是 `~/.mcode/sessions` |
| `MCODE_TRACE=1` | 为本次运行启用本地诊断，输出到 `~/.mcode/logs` |

终端命令继承当前 shell 的环境变量。启动前用 `source` 加载配置文件。模型请求在提交任务时发出。

## 终端操作

| 命令 | 用途 |
| --- | --- |
| `/new [title]` · `/resume [id]` | 创建会话，或打开选择器恢复历史会话 |
| `/session` · `/tree` | 查看会话统计，或浏览历史树并选择节点回退 |
| `/fork [entry_id]` · `/branch [branch_id]` | 从历史节点分叉，或列出并切换分支 |
| `/model <name>` | 在当前供应商下切换模型 |
| `/thinking [off\|low\|high\|max]` | 查看或切换 DeepSeek 思考等级，在后续任务中生效 |
| `/help` · `/hotkeys` · `/quit` | 查看命令、快捷键或退出 |

执行中按 **Enter** 插入 Steering，按 **Ctrl+Q** 提交 Follow-up，按 **Alt+Q** 召回待发消息。**Ctrl+O** 展开思考内容和工具结果，**Esc** 取消当前任务，审批界面里的 **Esc** 会拒绝本次调用。

想让 DeepSeek 每次启动时使用同一档，可以在配置文件里加入 `export MCODE_THINKING=low`。单次启动时用 `--thinking max` 覆盖，交互中用 `/thinking` 查看当前档位。

### 🌿 用会话分支保留探索路径

用 `--continue` 续接最近一次会话，也可以用 `/resume` 搜索并恢复指定会话。想从某条历史输入尝试另一种解法时，用 `/fork` 选择起点。两个分支可以共享起点之前的历史，再各自追加后续消息。

- `/branch` 会列出当前会话的分支 ID 和活动分支。用 `/branch <branch_id>` 切换。
- `/tree` 展示消息与压缩条目的历史树。选中节点回退会保留原有分支。
- `--no-session` 适合一次性问题，会话只保存在内存里。

## 后台任务

### ⚙️ 长命令启动后，先做别的

前台 `bash` 会等待命令结束。后台 `bash` 在进程启动后就返回 Job ID，测试、构建或开发服务器可以继续运行。可以用下面的提示词试一下。

> 在后台运行 `pytest -q`，把 Job ID 告诉我。运行期间先检查最近改动涉及的代码。然后查测试状态，等拿到实际退出码再汇报。

Agent 通过三个工具操作同一份后台任务记录。

| 工具 | 参数示例 | 返回 |
| --- | --- | --- |
| `bash` | `{"command":"pytest -q","run_in_background":true}` | Job ID 和启动状态 |
| `background_status` | `{"job_id":"<刚返回的 Job ID>"}` | 当前状态、退出码、stdout 和 stderr 尾部 |
| `background_kill` | `{"job_id":"<刚返回的 Job ID>"}` | 停止指定进程组并返回更新后的状态 |

状态为 `running`、`completed`、`failed` 或 `cancelled`。运行中的退出码为空。每个输出流保留最近 **4 KiB**，截断字段会标明输出是否超过了这个范围。长时间运行的开发服务器也可以用同样的方式启动和停止。

| 发生了什么 | 后台任务怎么处理 |
| --- | --- |
| 启动命令的工具调用返回，或本次 Run 正常完成 | 继续运行。后续 Run 可用同一个 Job ID 查询 |
| 用户取消当前 Run | 回收这个 Run 启动的后台进程组 |
| 指定 Job ID 停止任务 | 回收指定任务的进程组 |
| 切换工作区或重新绑定权限模式 | 回收旧 Coding Runtime 持有的任务 |
| 正常退出 CLI 或关闭 RPC 输入 | 回收所有活动进程组 |

前台 Bash 默认最多运行 120 秒。后台启动使用同一个 Bash 工具入口，任务本身会运行到自行结束或被取消。状态保存在当前 Python 内核的内存中，Agent 主动查询结果。默认允许 16 个活动任务，并保留最近的有界任务记录。 [后台进程生命周期](docs/architecture/runtime.md#后台进程)

### 🛡️ 权限与工作区

默认 `review` 模式允许工作区内的只读文件操作，写入、编辑、Bash 和工作区外的文件操作需要审批。显式选择 `--mode autonomous` 后，普通 Bash 命令以当前账户权限运行。获批的 Bash 会继承启动环境。

后台启动经过同一套 Bash 审批。状态查询是只读操作，`review` 模式下停止任务也会请求审批。Job ID 只在创建它的 Coding Runtime 内有效。

每次运行都会读取工作区根目录的 `AGENTS.md`，并在系统指令中加入可用 Skills 的名称、描述和路径。 [运行时说明](docs/architecture/runtime.md)

## 架构

```mermaid
flowchart LR
    TUI["Terminal UI<br/>TypeScript · Pi TUI"] <-->|"stdio · JSON-RPC"| RPC["RPC Kernel<br/>Python"]
    RPC --> H["Harness & Core"]
    H --> MODEL["Model providers<br/>DeepSeek · OpenAI · Anthropic"]
    H --> TOOLS["Coding Runtime<br/>Tools · Permissions · Skills"]
    H --> SESSION["Session & Context<br/>Branch history · Compaction"]
```

| 目录 | 职责 |
| --- | --- |
| [`tui/`](tui/) | CLI、输入编辑、流式渲染、会话选择和审批 |
| [`mcode/harness/`](python/src/mcode/harness/) · [`mcode/core/`](python/src/mcode/core/) | RPC、运行生命周期、模型与工具循环、消息队列 |
| [`mcode/coding/`](python/src/mcode/coding/) | 工作区规则、文件与 Bash 工具、后台进程生命周期、权限与 Skills |
| [`mcode/session/`](python/src/mcode/session/) · [`mcode/context/`](python/src/mcode/context/) | 追加式会话日志、分支回放、上下文预算与摘要 |
| [`my_agent_llm/`](python/src/my_agent_llm/) | 模型提供商适配、流式事件和结构化工具调用 |

[运行时设计](docs/architecture/runtime.md) · [上下文管理](docs/architecture/context-management.md)

### 🔍 从一个 Prompt 读懂代码

1. [CLI 和 AgentApp](tui/src/app.ts) 启动 Python 内核并挂载终端界面。 [KernelBridge](tui/src/bridge/kernel-bridge.ts) 在界面和 JSON-RPC 之间映射请求与事件。
2. [RPC Kernel](python/src/mcode/harness/rpc.py) 绑定工作区、模型和会话，调用 [Harness](python/src/mcode/harness/run.py) 完成本轮。
3. [Core Loop](python/src/mcode/core/loop.py) 消费模型事件、调度工具并将已提交消息交给会话层。 [Coding Runtime](python/src/mcode/coding/agent.py) 组装实际工具及其权限策略。
4. [BackgroundRunner](python/src/mcode/coding/background.py) 持有后台进程。Core 在工具返回 Job ID 后继续处理模型和工具的交互。

## Terminal-Bench 2.1 评测

MCode 使用 DeepSeek V4.1 Flash（阿里云百炼北京路由）评测了 89 道题。按报告的环境修复规则计算，正式 **Pass@1 为 77/89（86.52%）**。

[阅读最终报告](docs/terminal-bench/results/FINAL_REPORT.md) · [逐题证据与离线核验](docs/terminal-bench/README.md)

## 开发与验证

```bash
(cd python && uv run --locked pytest)
npm --prefix tui test
```

### 🧪 验证哪些行为

- **工具执行**。验证 Bash 的真实退出码、写入与审批、后台任务的输出上限，以及取消后是否还存在子进程。
- **会话与运行边界**。验证正常完成后仍可查询后台任务，取消 Follow-up 时保留前一轮任务，并在重新绑定工作区或关闭内核时回收剩余进程。
- **终端到模型**。TUI 测试使用本地模拟 SSE 服务，验证 Node.js 和 Python 的 RPC、流式响应、取消、恢复及 DeepSeek 思考等级请求参数。

遇到工具或会话问题时，可用 `MCODE_TRACE=1 ./tui/bin/mcode.js` 重现，再检查 `~/.mcode/logs` 下对应 Run 的记录。

MCode 的 TUI Host 参考了 My-Pi-Agent，终端组件基于 Pi TUI。[第三方声明](docs/THIRD_PARTY_NOTICES.md) · [TUI 许可证](tui/LICENSE) · [My-Pi-Agent](https://github.com/zxj-2023/my-pi-agent) · [Pi TUI](https://github.com/earendil-works/pi/tree/main/packages/tui)
