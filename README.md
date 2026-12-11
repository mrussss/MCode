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

## 核心能力与验证

- **三层 Agent Harness**。Core 执行双层 ReAct 循环，Harness 负责运行与会话生命周期，Coding Runtime 装配工具和权限。Steering 和 Follow-up 分别处理执行中指令和后续任务。只读 Events 用于观测，Hooks 用于受控干预。基线 `9426298` 的 12 项受控场景各运行 10 轮，共 **120/120** 通过。 [运行时验证](docs/architecture/runtime.md#运行时可靠性验证)
- **缓存友好的上下文与树状会话**。追加式 JSONL 保存完整历史，Fork/Rewind 管理对话分支。模型视图使用工具输出落盘和结构化摘要，持久化压缩边界划分 Epoch，保留同一 Epoch 的稳定前缀。历史真实模型实验中，六段 JSON 摘要的事实召回为 **95.00%**。正式评测记录约 **3.90 亿输入 Token**，加权缓存命中率为 **97.91%**。 [摘要实验](docs/archive/context-management/real-model-evaluation.md) · [缓存统计](docs/terminal-bench/results/FINAL_REPORT.md#输入-token-缓存命中率)
- **可追溯的 Terminal-Bench 2.1 评测**。历史版本 `24ec62e` 使用 Harbor、Docker 和 DeepSeek V4.1 Flash 百炼北京路由完成 89 题评测。按环境修复规则复核，正式 Pass@1 为 **77/89（86.52%）**。 [正式报告](docs/terminal-bench/results/FINAL_REPORT.md) · [逐题证据与离线核验](docs/terminal-bench/README.md)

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

在仓库外创建配置文件，再用编辑器填入下面的内容。提交任务发起真实模型请求，供应商可能收费。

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

终端命令继承当前 shell 的环境变量。启动前用 `source` 加载配置文件。 [完整配置、优先级与超时](docs/architecture/runtime.md#配置与请求预算)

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

前台 Bash 默认 120 秒，可用 `timeout` 指定最多 600 秒。为构建、测试或服务设置 `run_in_background: true` 时，启动后马上返回 Job ID。用 `background_status` 查询状态、退出码和输出，或传 `wait_seconds`（最多 20 秒）等待完成。用 `background_kill` 停止该任务。

> 在后台运行 `pytest -q`。运行期间查看最近修改的代码，等待测试退出后再汇报结果。

正常结束 Run 后，同一 Runtime 中的后台任务还可继续运行。取消 Run 会回收该 Run 新启动的任务，退出或重新绑定 Runtime 会清理旧实例持有的任务。 [后台状态、输出和生命周期](docs/architecture/runtime.md#后台进程)

### 🛡️ 权限与工作区

默认 `review` 模式允许工作区内的只读文件操作，写入、编辑、Bash 和工作区外的文件操作需要审批。显式选择 `--mode autonomous` 后，普通 Bash 命令直接运行。获准的 Bash 在两种模式下均使用当前账户权限并继承启动环境，审批提供应用层门禁，Bash 无 OS 沙箱。

后台启动经过同一套 Bash 审批。状态查询是只读操作，`review` 模式下停止任务也会请求审批。Job ID 只在创建它的 Coding Runtime 内有效。

每次运行都会读取工作区根目录的 `AGENTS.md`，并在系统指令中加入可用 Skills 的名称、描述和路径。 [运行时说明](docs/architecture/runtime.md)

## 架构

```mermaid
flowchart LR
    TUI["Terminal UI<br/>TypeScript · Pi TUI"] <-->|"stdio · JSON-RPC"| RPC["RPC Kernel<br/>Python"]
    RPC --> H["Generic Harness<br/>Run lifecycle"]
    RPC --> TOOLS["Coding Runtime<br/>Tools · Permissions · Skills"]
    H --> C["Core<br/>ReAct · events · hooks"]
    H --> SESSION["Session & Context<br/>Branch history · Compaction"]
    C --> MODEL["Model SDK<br/>DeepSeek · OpenAI · Anthropic"]
    TOOLS -->|"tool and policy contracts"| C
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

完整离线测试需要系统安装 ripgrep（`rg`），以同时覆盖正则搜索和 Python 回退路径。

```bash
(cd python && uv sync --locked --group eval)
(cd python && uv run --no-sync ruff check src/mcode)
(cd python && uv run --no-sync ruff format --check src/mcode)
(cd python && uv run --no-sync pytest)
npm --prefix tui test
```

### 🧪 验证哪些行为

- **工具执行**。验证 Bash 的真实退出码、写入与审批、后台任务的输出上限，以及取消后是否还存在子进程。
- **会话与运行边界**。验证正常完成后仍可查询后台任务，取消 Follow-up 时保留前一轮任务，并在重新绑定工作区或关闭内核时回收剩余进程。
- **终端到模型**。TUI 测试使用本地模拟 SSE 服务，验证 Node.js 和 Python 的 RPC、流式响应、取消、恢复及 DeepSeek 思考等级请求参数。

遇到工具或会话问题时，可用 `MCODE_TRACE=1 ./tui/bin/mcode.js` 重现，再检查 `~/.mcode/logs` 下对应 Run 的记录。

MCode 的 TUI Host 改造自 My-Pi-Agent，模型 SDK 与相关测试复制自同一上游，Core 沿用并改造了其中部分机制。终端组件依赖 Pi TUI。[第三方声明](docs/THIRD_PARTY_NOTICES.md) · [TUI 许可证](tui/LICENSE) · [My-Pi-Agent](https://github.com/zxj-2023/my-pi-agent) · [Pi TUI](https://github.com/earendil-works/pi/tree/main/packages/tui)
