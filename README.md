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
  <a href="#架构">架构</a> ·
  <a href="#开发与验证">开发与验证</a>
</p>

## 在终端里做什么

| 场景 | MCode 的做法 |
| --- | --- |
| 理解一个陌生仓库 | 用 `ls`、`search` 和 `read` 找到入口与调用路径，在终端流式呈现回答 |
| 修复问题并运行测试 | 用 `edit`、`write` 和 `bash` 修改与验证，默认模式下由你逐次审批 |
| 任务进行中改变方向 | 用 Steering 注入新要求，用 Follow-up 排队下一项任务，或按 `Esc` 取消 |
| 从同一段历史试两种方案 | 用 `/fork` 创建分支，用 `/branch` 切换，也可以通过 `/tree` 选择节点回退 |
| 持续处理长会话 | 在模型输入接近预算时生成上下文摘要，会话历史以 JSONL 保存在 `~/.mcode/sessions` |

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

### 权限与工作区

默认 `review` 模式允许工作区内的只读文件操作，写入、编辑、Bash 和工作区外的文件操作需要审批。显式选择 `--mode autonomous` 后，普通 Bash 命令以当前账户权限运行。获批的 Bash 会继承启动环境。

每次运行都会读取工作区根目录的 `AGENTS.md`，并在系统指令中加入可用 Skills 的名称、描述和路径。会话默认保存在 `~/.mcode/sessions`，可通过 `MCODE_SESSION_DIR` 更改目录，也可用 `--no-session` 启动仅在内存中保留的会话。 [运行时说明](docs/runtime.md)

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
| [`mcode/coding/`](python/src/mcode/coding/) | 工作区规则、文件和 Shell 工具、权限与 Skills |
| [`mcode/session/`](python/src/mcode/session/) · [`mcode/context/`](python/src/mcode/context/) | 追加式会话日志、分支回放、上下文预算与摘要 |
| [`my_agent_llm/`](python/src/my_agent_llm/) | 模型提供商适配、流式事件和结构化工具调用 |

## 开发与验证

```bash
(cd python && uv run --locked pytest)
npm --prefix tui test
```

Python 测试覆盖权限审批、Coding 工具、会话持久化与上下文压缩。TUI 测试使用本地模拟 SSE 服务，验证 Node.js 与 Python 的 RPC、取消、恢复，以及 DeepSeek 思考等级是否传到实际请求体。

- [Runtime 设计文档](docs/runtime.md) 包含会话协议、上下文预算、运行诊断和基准方法。
- [第三方声明](docs/THIRD_PARTY_NOTICES.md) 和 [TUI 许可证](tui/LICENSE) 记录了移植代码的来源。MCode 的 TUI Host 参考了 [My-Pi-Agent](https://github.com/zxj-2023/my-pi-agent)，终端组件基于 [Pi TUI](https://github.com/earendil-works/pi/tree/main/packages/tui)。
