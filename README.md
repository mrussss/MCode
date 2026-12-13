<h1 align="center">
  <img src="docs/assets/mcode.svg" alt="MCode" width="100%">
</h1>

<p align="center"><strong>在终端里读代码、改文件、跑测试的 Coding Agent，支持会话恢复与分支探索。</strong></p>

<p align="center">
  <a href="python/pyproject.toml"><code>Python 3.15</code></a> ·
  <a href="tui/package.json"><code>Node.js 22.19+</code></a> ·
  <code>TypeScript</code> · <a href="https://github.com/earendil-works/pi"><code>Pi TUI 1.7.0</code></a>
</p>

<p align="center">
  <a href="#演示">🎬 实机演示</a> ·
  <a href="#快速开始">🚀 快速开始</a> ·
  <a href="#设计">🎯 核心设计</a> ·
  <a href="#评测">📊 实验与评测</a> ·
  <a href="#架构">🧩 系统架构</a> ·
  <a href="docs/README.md">📖 文档</a>
</p>

<a name="演示"></a>

## 🎬 实机演示

**“帮我找一下 MCode 的终端启动入口。”** 先用 `ls` 查看目录，再用 `read` 读取入口文件，最后在终端里给出答案。

[![MCode 在终端中查看 tui 目录、读取启动脚本并定位 AgentApp](docs/assets/tour.gif)](docs/assets/terminal.png)

[查看静态截图](docs/assets/terminal.png) · 录制时使用本地模拟模型响应，MCode 在终端中实际执行文件操作。播放节奏已调整。

<a name="设计"></a>

## 🎯 核心设计

### 01 · 执行中的任务也能补充指令

让 Agent 排查故障时，可能刚读完日志就发现了新线索。按 **Enter** 可以把线索补给当前任务（Steering），按 **Ctrl+Q** 则把下一项工作排到本轮之后（Follow-up）。

这两种消息由三层协作处理。Core 在双层 ReAct 循环里安排模型请求和工具调用，Harness 管理每轮运行与会话，Coding Runtime 提供文件、命令和审批能力。[查看运行时设计](docs/architecture/runtime.md)

### 02 · 长会话的上下文压缩与缓存复用

一次测试就可能产生几千行输出。MCode 把过长的工具结果写到磁盘，保留可回看的路径。对话接近上下文预算时，较早的记录压缩成结构化摘要，近期对话继续保留原文。

每次压缩的边界都会随会话保存。下一次压缩前，新消息只追加到末尾，让后续请求能复用相同的输入前缀。[查看上下文管理](docs/architecture/context-management.md)

### 03 · 从同一个问题尝试两种解法

排查完一个问题，想分别尝试修改调用方和修改接口，可以用 `/fork` 从作出选择前的消息分叉。两个分支共享此前的对话，之后各自追加记录。用 `/tree` 可以回到原来的路径。

会话历史以追加方式写入 JSONL。**切换分支只改变对话上下文**，工作区里的文件改动仍然保留。[查看会话操作](#终端操作)

### 04 · 测试在后台跑，前台继续读代码

耗时命令可以在后台启动，工具先返回 Job ID。Agent 能继续检查代码，再根据任务状态、输出和退出码判断测试结果。前台和后台命令遵循相同的审批规则。[查看后台任务与权限](#后台任务)

<a name="评测"></a>
<a name="terminal-bench-21-评测"></a>

## 📊 实验与评测

| 项目 | 版本与统计口径 | 结果 |
| --- | --- | --- |
| [Terminal-Bench 2.1](docs/terminal-bench/results/FINAL_REPORT.md) | `24ec62e` · DeepSeek V4.1 Flash（百炼北京）· 按环境修复规则复核 89 题 | Pass@1 **77/89（86.52%）** |
| [输入缓存](docs/terminal-bench/results/FINAL_REPORT.md#输入-token-缓存命中率) | 同次评测的 113 次有效试验，按约 3.90 亿输入 Token 加权 | 命中率 **97.91%** |
| [上下文摘要](docs/archive/context-management/real-model-evaluation.md) | 历史真实模型实验，六段 JSON 摘要与近期原文组成的完整视图 | 事实召回率 **95.00%** |
| [运行时可靠性](docs/architecture/runtime.md#运行时可靠性验证) | `9426298` · 12 项本地模拟场景，每项重复 10 轮 | **120/120** 通过 |

[逐题证据](docs/terminal-bench/results/summary.md) · [评分与复现步骤](docs/terminal-bench/results/SCORING_AND_REPRODUCTION.md) · [离线核验](docs/terminal-bench/README.md#离线核验)

<a name="架构"></a>

## 🧩 系统架构

终端通过 JSON-RPC 把请求发给 Python 内核。内核调度模型与工具，再将流式回复、工具结果和审批请求传回终端。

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

<a name="快速开始"></a>

## 🚀 快速开始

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

在 MCode 仓库根目录执行以下命令。

```bash
source "$HOME/.config/mcode/deepseek.env"
./tui/bin/mcode.js
```

试一条任务，看看模型回复、工具调用和结果如何出现在同一个会话里。

> 用 `ls` 和 `read` 找到这个项目的启动入口，告诉我从 CLI 到模型请求经过了哪些文件。

使用 `--fullscreen` 可以在全屏视口中滚动历史，`--continue` 会恢复最近一次会话，`--help` 会显示完整的启动参数。

### 在其他项目中使用

从 MCode 仓库启动时，`--workspace` 可以指向其他代码库。后续的文件查找、Bash 工作目录和项目指令都使用你选定的路径。

```bash
./tui/bin/mcode.js --workspace "$HOME/projects/my-app" --fullscreen
```

<details>
<summary>模型、环境变量与诊断配置</summary>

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

</details>

<a name="终端操作"></a>

## ⌨️ 终端操作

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

### 用会话分支保留探索路径

用 `--continue` 续接最近一次会话，也可以用 `/resume` 搜索并恢复指定会话。想从某条历史输入尝试另一种解法时，用 `/fork` 选择起点。两个分支可以共享起点之前的历史，再各自追加后续消息。

- `/branch` 会列出当前会话的分支 ID 和活动分支。用 `/branch <branch_id>` 切换。
- `/tree` 展示消息与压缩条目的历史树。选中节点回退会保留原有分支。
- `--no-session` 适合一次性问题，会话只保存在内存里。

<a name="后台任务"></a>

## ⚙️ 后台任务

前台 Bash 默认 120 秒，可用 `timeout` 指定最多 600 秒。为构建、测试或服务设置 `run_in_background: true` 时，启动后马上返回 Job ID。用 `background_status` 查询状态、退出码和输出，或传 `wait_seconds`（最多 20 秒）等待完成。用 `background_kill` 停止该任务。

> 在后台运行 `pytest -q`。运行期间查看最近修改的代码，等待测试退出后再汇报结果。

正常结束 Run 后，同一 Runtime 中的后台任务还可继续运行。取消 Run 会回收该 Run 新启动的任务，退出或重新绑定 Runtime 会清理旧实例持有的任务。 [后台状态、输出和生命周期](docs/architecture/runtime.md#后台进程)

### 权限与工作区

默认 `review` 模式允许工作区内的只读文件操作，写入、编辑、Bash 和工作区外的文件操作需要审批。显式选择 `--mode autonomous` 后，普通 Bash 命令直接运行。获准的 Bash 在两种模式下均使用当前账户权限并继承启动环境，审批提供应用层门禁，Bash 无 OS 沙箱。

后台启动经过同一套 Bash 审批。状态查询是只读操作，`review` 模式下停止任务也会请求审批。Job ID 只在创建它的 Coding Runtime 内有效。

每次运行都会读取工作区根目录的 `AGENTS.md`，并在系统指令中加入可用 Skills 的名称、描述和路径。 [运行时说明](docs/architecture/runtime.md)

## 📚 项目结构与源码导读

| 目录 | 职责 |
| --- | --- |
| [`tui/`](tui/) | CLI、输入编辑、流式渲染、会话选择和审批 |
| [`mcode/harness/`](python/src/mcode/harness/) · [`mcode/core/`](python/src/mcode/core/) | RPC、运行生命周期、模型与工具循环、消息队列 |
| [`mcode/coding/`](python/src/mcode/coding/) | 工作区规则、文件与 Bash 工具、后台进程生命周期、权限与 Skills |
| [`mcode/session/`](python/src/mcode/session/) · [`mcode/context/`](python/src/mcode/context/) | 追加式会话日志、分支回放、上下文预算与摘要 |
| [`my_agent_llm/`](python/src/my_agent_llm/) | 模型提供商适配、流式事件和结构化工具调用 |

### 跟着一次请求读源码

1. [CLI 和 AgentApp](tui/src/app.ts) 启动 Python 内核并挂载终端界面。 [KernelBridge](tui/src/bridge/kernel-bridge.ts) 在界面和 JSON-RPC 之间映射请求与事件。
2. [RPC Kernel](python/src/mcode/harness/rpc.py) 绑定工作区、模型和会话，调用 [Harness](python/src/mcode/harness/run.py) 完成本轮。
3. [Core Loop](python/src/mcode/core/loop.py) 消费模型事件、调度工具并将已提交消息交给会话层。 [Coding Runtime](python/src/mcode/coding/agent.py) 组装实际工具及其权限策略。
4. [BackgroundRunner](python/src/mcode/coding/background.py) 持有后台进程。Core 在工具返回 Job ID 后继续处理模型和工具的交互。

## 📖 技术文档

[文档导航](docs/README.md) · [运行时与工具审批](docs/architecture/runtime.md) · [上下文管理](docs/architecture/context-management.md) · [评测指南](docs/terminal-bench/runner.md) · [实验归档](docs/archive/README.md)

<a name="开发与验证"></a>

## ✅ 开发与验证

完整离线测试需要系统安装 ripgrep（`rg`），以同时覆盖正则搜索和 Python 回退路径。

```bash
(cd python && uv sync --locked --group eval)
(cd python && uv run --no-sync ruff check src/mcode)
(cd python && uv run --no-sync ruff format --check src/mcode)
(cd python && uv run --no-sync pytest)
npm --prefix tui test
```

### 测试覆盖范围

- **工具执行**。验证 Bash 的真实退出码、写入与审批、后台任务的输出上限，以及取消后是否还存在子进程。
- **会话与运行边界**。验证正常完成后仍可查询后台任务，取消 Follow-up 时保留前一轮任务，并在重新绑定工作区或关闭内核时回收剩余进程。
- **终端到模型**。TUI 测试使用本地模拟 SSE 服务，验证 Node.js 和 Python 的 RPC、流式响应、取消、恢复及 DeepSeek 思考等级请求参数。

遇到工具或会话问题时，可用 `MCODE_TRACE=1 ./tui/bin/mcode.js` 重现，再检查 `~/.mcode/logs` 下对应 Run 的记录。

## 📄 第三方声明

MCode 的 TUI Host 改造自 My-Pi-Agent，模型 SDK 与相关测试复制自同一上游，Core 沿用并改造了其中部分机制。终端组件依赖 Pi TUI。[第三方声明](docs/THIRD_PARTY_NOTICES.md) · [TUI 许可证](tui/LICENSE) · [My-Pi-Agent](https://github.com/zxj-2023/my-pi-agent) · [Pi TUI](https://github.com/earendil-works/pi/tree/main/packages/tui)
