# Terminal-Bench 2.1 正式评测踩坑报告

- 报告日期：2026-12-06
- 评测对象：MCode / Terminal-Bench 2.1
- 代码提交：`24ec62e45f02ff7275465f902df904f8291e07cd`（main，工作区干净）
- 模型路由：阿里云百炼北京，`deepseek/deepseek-v4.1-flash-1017`
- 上下文 / 最大输出：1,000,000 / 65,536
- 数据集：`terminal-bench/terminal-bench-2-1`，89 题
- 数据集 ref：`sha256:7d7bdc1cbedad549fc1140404bd4dc45e5fd0ea7c4186773687d177ad3a0699a`
- Runner：Harbor 0.27.0 + Docker；官方 Verifier、Pass@1、每题 1 次尝试、Harbor retry 0
- 评测墙钟：2026-12-04 16:46 UTC 至 2026-12-06 05:54 UTC（含补测）

> 本报告不是结果宣传页，而是一份“哪里坏了、为什么坏、怎么修、怎么避免再次踩坑”的工程复盘。所有正式结论都必须同时写明统计口径，不能把恢复结果当成首次官方成绩。

---

## 0. 先说明三个统计口径（最重要的报告坑）

这次评测同时存在三组数字。它们都真实，但含义不同，混用会得出错误结论。

| 口径 | Pass / 总数 | 通过率 | 含义 |
|---|---:|---:|---|
| 原始首次运行 | 69 / 89 | 77.53% | 不做任何环境修复、不扩时、不重跑；Fail 17、Invalid 3 |
| 环境修正 Pass@1 | 76 / 89 | 85.39% | 只替换有证据的 8 道环境/框架/Provider 失效题；其中 7 通过、1 失败 |
| 全部恢复结果 | 87 / 89 | 97.75% | 再加上 B 类扩时重跑、依赖修复、四道定向补测；仅作敏感性，不是官方首次成绩 |

**踩坑点：** 最初口头汇报时把“全部恢复”说成了最终成绩，容易被误解为模型真实能力。后续统一为：

- 对外正式成绩必须写 **69/89 = 77.53%**；
- 如果采用“环境修正”口径，必须写 **76/89 = 85.39%**，并列出 8 道替换题及证据；
- **87/89 = 97.75%** 只能标为“全部恢复敏感性”，不能与首次 Pass@1 直接比较。

对应证据：

- `pass_at_1_policy.json`：8 道环境修正的逐题规则、原 trial、替代 trial；
- `final_aggregate.json`：三种口径的机器可读汇总；
- `task_results.csv`：89 题的 `first_*`、`final_*`、`pass_at_1_*` 三套字段。

---

## 1. 启动前的坑

### 1.1 仓库 `.env` 里是 DeepSeek 官方路由，不能用

仓库根目录 `.env` 中存在：

- `MCODE_PROVIDER=deepseek`
- `MCODE_BASE_URL=https://api.deepseek.com`
- `MCODE_MODEL=deepseek-flash`

如果直接 `source .env`，会走错线路，导致模型 ID、计费、区域全部不对。

**解决：**

- 正式评测只使用私有配置 `/home/lls/.config/mcode/tb21-bailian.env`；
- 用 `set -a; . file; set +a` 载入；
- 载入后显式 `unset MCODE_PROVIDER MCODE_MODEL`，强制由 runner 的 `--provider bailian` 决定路由；
- 只设置 `MCODE_BASE_URL`、`MCODE_API_KEY`、`MCODE_WIRE_MODEL=deepseek-v4.1-flash-1017`；
- 私钥不写入报告、不提交仓库、不出现在命令行回显里。

**教训：** 评测前先做“路由断言”，不要假设 `.env` 就是目标线路。

### 1.2 预检 API 连接偶发 TLS 超时

第一次 Runner 预检出现：

```text
api_connectivity: ConnectTimeout
```

手动 `curl` 三次：第一次 7.5 秒，后两次 0.26 秒，HTTP 200，返回 195 个模型，目标模型存在。说明是瞬时网络/TLS 握手问题，不是配置错误。

**解决：**

- 不因单次预检失败就改配置；
- 做有界重试，并手工验证 `/models` 端点和目标模型；
- 第二次预检全部 critical 通过，仅内存项 WARN。

**教训：** 预检要区分“配置错误”和“瞬时网络错误”；后者重试，前者不要盲目重试。

### 1.3 内存预检 WARN，但机器实际可用

预检显示可用内存 8.08–8.11 GiB，低于建议的 9 GiB。实际环境：

- WSL2 总内存约 11 GiB，swap 约 3 GiB；
- 8 CPU；
- 磁盘约 911 GiB 可用；
- 除内存外无瓶颈。

**解决：**

- 初始并发 1；
- 后续按任务内存上限分批：2 GB 任务可并发 3，4 GB 任务最多并发 2，8 GB 任务必须单独跑；
- 全程监控 available、swap、`pswpout`、Docker `OOMKilled`。

**教训：** “预检 WARN”不等于不能跑，但必须把并发策略和内存上限绑定，而不是固定并发数。

### 1.4 旧 Job 和僵尸进程容易造成重复启动

启动前检查到：

- 两个 defunct `[harbor]` 僵尸进程，无害；
- 旧的 dry-run 目录和 `.runner` 清单；
- 旧的 `tb21-deepseek-*` 目录只有 runner 汇总，没有真正 Harbor trial。

**解决：**

- 先查 `pgrep`、`docker ps`、tmux、job 目录，确认没有正式进程；
- 旧目录原样保留，作为历史证据，不覆盖；
- 新 Job 使用独立 `job-name` 和目录。

**教训：** “看到结果文件”不等于“跑过”；要检查 trial 目录和 Harbor 进程。

---

## 2. 主机与持久化相关的坑

### 2.1 主机休眠/重启杀死整个 Job A

Job A `tb21-bailian-formal-20261204T164606Z` 在 2026-12-05 00:56Z 左右因 Windows 主机休眠/重启被杀。后果：

- 正在运行的 trial 全部中断；
- `torch-tensor-parallelism` 的 `result.json` 变成 0 字节；
- 后续出现 6 个空 trial 目录；
- Job A 的 aggregate `result.json` 仍保留 8 completed / 7 errored 等统计。

**解决：**

- 保存现场：`ops/evidence/scene-20261205T005916Z.txt`，并复制 Job A 的 `result.json`、`config.json`；
- 不修改、不删除 Job A；
- 创建 Windows `SetThreadExecutionState` keep-awake 脚本 `ops/keep_awake.ps1`，在 tmux `tb21-awake` 中持续运行；
- 用独立 Job B 继续剩余任务，而不是在原 Job 上 resume。

**教训：** 长跑评测必须防休眠；结果持久化不能只依赖单个 `result.json`。

### 2.2 `result.json` 0 字节 / 空 trial 目录

主机重启后，`torch-tensor-parallelism__wvbmwzZ/result.json` 为 0 字节，`trial.log` 也损坏；另外 6 个 trial 目录完全没有非空文件。

**解决：**

- 不把 0 字节文件当有效结果；
- 从 Job 级 aggregate、`exception.txt`、Agent trace、session、metrics 交叉恢复事实；
- 在最终聚合中排除没有结果/异常/metrics 的 13 个目录（见 `excluded_trial_dirs.json`）；
- 保留原始目录，不做“修复性覆盖”。

**教训：** 结果证据要多层：Job aggregate、Trial result、exception、trace、session、metrics、Verifier 日志。任何单层都可能损坏。

### 2.3 Harbor `jobs resume` 会重跑缺结果的 trial

检查发现：`harbor jobs resume` 会删除没有 `result.json` 的 trial 目录，并对没有有效结果的任务重新跑。

这会造成两个问题：

- 已经判定为超时失败的任务被重跑，违反“不为了提高分数重跑”的规则；
- 新旧结果混在一个 Job，统计口径被污染。

**解决：**

- 不 resume Job A；
- 新建 Job B，只包含尚未评测的 87 题；
- 恢复任务单独建 Job，不覆盖首次记录。

**教训：** “断点续跑”不是默认正确；先读清楚 resume 的删除/重跑语义。

### 2.4 进程管理：`pkill` 可能杀掉自己的 shell

在一次重启 B 类 wrapper 时，使用了过宽的 `pkill` 匹配，结果匹配到当前 shell 自身，命令返回 143，shell 被终止。B wrapper 因为自身有重试循环，反而存活并继续。

**解决：**

- 用精确 PID 或 `flock`，不要用宽泛的 `pkill -f`；
- wrapper 加锁文件，例如 `ops/b_class.lock`；
- 关键编排只允许一个实例。

**教训：** 自动化运维脚本要假设“操作者会误杀自己”，用锁和精确 PID 保护。

---

## 3. 并发与内存的坑

### 3.1 低内存任务并发 3 是安全的，但不能无限加

实测：

- 2 GB 任务并发 3，最坏 6 GB，WSL 11 GiB 可承受；
- 实际容器常只占几十到几百 MB，但任务峰值不可预测；
- 8 CPU、load 很低，CPU 不是瓶颈；
- 真正共享的是 WSL 全局内存/swap、磁盘、网络、Docker/Harbor、Provider 并发。

**解决：**

- 低内存 2 GB 任务：c3；
- 4 GB 任务：先 c2 试跑，失败则回退 c1；
- 8 GB 任务：c1 单独跑；
- 不把 8 GB 和任何大任务并排。

### 3.2 4 GB 任务并发 2 触发 swap 和任务内 OOM

`tb21-bailian-high4g-20261205T094031Z` 以 c2 跑 4 GB 任务时，监控看到：

- available 约 4.25 GiB；
- swap 使用约 1.6 GiB；
- `pswpout` 每 10 秒增加 8,375–17,715 页，连续 6 个采样；
- `train-fasttext` 容器 `OOMKilled=true`。

**解决：**

- 监控触发后停止该 Job，保留原始目录；
- 只清理确认属于该 Job 的残留容器；
- 回退到 c1 的 `tb21-bailian-highfallback-20261205T100814Z`；
- 4 GB 任务全部 c1，8 GB 任务单独 c1。

### 3.3 `train-fasttext` 的 OOM 是“任务自身 4 GB cgroup”，不是宿主全局 OOM

`dmesg` 显示：

```text
Memory cgroup out of memory
constraint=CONSTRAINT_MEMCG
```

容器内 python3 anon-rss 约 2.94 GiB，fasttext 约 0.97 GiB，合计约 4.09 GB，超过任务 `memory_mb=4096` 的 cgroup 限制。

**解决：**

- 不把它归因于“宿主内存不足”或外部服务；
- 保留 OOM 证据；
- 首次 c2 OOM 不计为模型能力失败；
- c1 重跑仍超时后，归入 B 类扩时重跑，最终通过。

**教训：** `OOMKilled=true` 要区分宿主 OOM 与容器 cgroup OOM；后者是任务资源上限，不是机器坏了。

### 3.4 并非所有任务都需要跑满时限

已完成任务的官方预算利用率：

- 9 个通过任务的 Agent 中位数约 125 秒；
- `regex-chess` Agent 用了 3408/3600 秒（95%），但通过；
- `schemelike-metacircular-eval` Agent 2388/2400 秒时触发 AgentTimeout，但 Verifier 仍通过，reward 1.0；
- 多数 Verifier 在预算 20% 内完成，`write-compressor` 的 Verifier 用到 68%。

**教训：**

- 不要因为个别任务接近时限就全局取消/放大官方 timeout；
- 也不要因为“大多数很快”就低估长尾；
- 超时策略应逐题、基于证据。

---

## 4. 超时、Verifier 与网络依赖的坑

### 4.1 官方 timeout 不能随意全局取消

中途曾讨论“是否取消所有 timeout”。结论是不取消：

- 取消官方 timeout 会破坏与官方基准的可比性；
- 无超时可能让单个任务永久占住并发槽；
- 正确做法是：默认保留官方限制；只对有证据的环境/时限问题任务，使用 `max(3× 原值, 1h)` 的恢复预算；B 类模型超时用 x4。

最终采用：

| 任务 | 原 Agent/Verifier | 恢复 Agent/Verifier |
|---|---:|---:|
| compile-compcert | 2400 / 2400 | 10800 / 7200 |
| torch-tensor-parallelism | 900 / 900 | 10800 / 3600 |
| torch-pipeline-parallelism | 900 / 900 | 3600 / 3600 |
| pytorch-model-recovery | 900 / 900 | 3600 / 3600 |
| mteb-retrieve | 1800 / 1800 | 5400 / 5400 |
| pytorch-model-cli | 900 / 900 | 3600 / 3600 |
| query-optimize | 900 / 1800 | 原值（只修输入，不扩时） |
| qemu-startup / qemu-alpine-ssh | 900 / 900 | 3600 / 3600 |
| extract-moves-from-video | 1800 / 1800 | 7200 / 7200 |
| sam-cell-seg | 7200 / 7200 | 10800 / 10800 |
| B 类 | 原值 | x4；financial 最后跑 |

### 4.2 Verifier 安装 uv 的多种失败

出现的错误包括：

```text
curl: (92) HTTP/2 stream 1 was not closed cleanly: PROTOCOL_ERROR
curl: (77) error setting certificate file: /etc/ssl/certs/ca-certificates.crt
/root/.local/bin/env: No such file or directory
uvx: command not found
```

根因分别是：

- HTTP/2 下载被中断；
- Verifier 镜像只有 curl，没有 `ca-certificates`；
- uv 安装脚本失败后仍继续执行，导致 `source env` 和 `uvx` 失败。

**解决：**

- 在 Verifier `test.sh` 中显式安装 `curl ca-certificates`；
- uv 下载改为 `curl --retry 5 --retry-all-errors --connect-timeout 20`，失败即 `exit 1`；
- compile 任务改为 HTTP/1.1 直接下载 uv tarball，解压后安装到 `/usr/local/bin`；
- 对 `source "$HOME/.local/bin/env"` 也加失败退出，避免“错误被吞掉后继续跑”。

**教训：** Verifier 的 bootstrap 必须 fail-fast；否则真正的测试根本没跑，reward 0 会被误判为模型失败。

### 4.3 Debian Bullseye 的 `bullseye-security` 已轮转，apt 404

`qemu-startup`、`qemu-alpine-ssh` 的 Verifier 日志出现：

```text
404  Not Found
curl / libcurl4 / libnghttp2-14 ...
curl: command not found
uvx: command not found
```

根因：任务镜像基于 Debian Bullseye，但官方 `bullseye-security` 源已经轮转/删除旧包，live 源不可复现。

**解决：**

- 在任务副本的 Verifier 中重写 `/etc/apt/sources.list`；
- 固定到 `snapshot.debian.org/archive/debian/20251020T000000Z` 和 `.../debian-security/20251020T000000Z`；
- 加 `Acquire::Check-Valid-Until=false`；
- 安装 `curl` + `expect`（qemu-startup）或 `curl` + `sshpass`（qemu-alpine）；
- 在宿主机原镜像里先验证快照源可安装 curl 7.74.0-1.3+deb11u15 和 sshpass，再跑正式补测。

**结果：**

- `qemu-startup` PASS；
- `qemu-alpine-ssh` PASS，Agent 约 6 分 27 秒，低于原 900 秒。

**教训：** 老发行版的 security 源不是永久可用的；评测环境要固定 snapshot，而不是依赖 live 源。

### 4.4 Ubuntu archive / PyPI / PyTorch 下载太慢

观察到：

- `archive.ubuntu.com` 约 66–130 KB/s；
- PyPI 约 20 KB/s；
- `download.pytorch.org` 约 54 KB/s；
- 阿里云/清华镜像约 1.1 MB/s。

`compile-compcert` 首次 2400 秒几乎全耗在 apt 下载 build-essential/coq/ocaml；`torch-tensor` 首次 900 秒卡在 `apt-get install python3`。

**解决：**

- 在任务副本 Dockerfile 中预装依赖，把下载移到镜像构建阶段；
- apt 源使用阿里云/清华镜像，并做多镜像循环回退；
- Python 包使用阿里云 PyPI；
- `build_timeout_sec` 从 600 提到 3600；
- 不改变任务本身的构建/实现要求。

**注意：** 这不是“把任务变简单”，而是把与任务目标无关的依赖下载从 Agent 计时中移走。CompCert 仍然由 Agent 从源码构建，PyTorch 实现仍由 Agent 写。

### 4.5 Coq 8.18 与 CompCert 3.13.1 不兼容

预装 Ubuntu 24.04 的 Coq 8.18 后，Agent 发现 CompCert 3.13.1 不支持该版本。它自行下载 Debian Coq 8.16.1 到 `/opt/coq816`，验证 `coqc` 版本，然后用：

```sh
COQBIN=/opt/coq816/usr/bin ./configure ...
```

重新构建 CompCert，最终通过。

**教训：** 预装依赖只能解决“下载慢”，不能假设版本一定兼容；要保留 Agent 自行切换版本的能力。

### 4.6 CUDA 版 PyTorch 让 Verifier 下载数 GB，导致 VerifierTimeout

`torch-tensor` 首次恢复时，Verifier 通过 `uvx` 拉取 CUDA 依赖：

- `nvidia-cublas` 约 374.9 MB；
- `nvidia-cudnn` 约 544.5 MB；
- 还有多个 nvidia 包；
- 最终出现解压 I/O 失败 / `network timeout` / `UV_HTTP_TIMEOUT`。

**解决：**

- Verifier 改用 PyTorch CPU 索引：
  `--extra-index-url https://download.pytorch.org/whl/cpu`；
- 安装 `torch==2.7.0+cpu`；
- 设置 `UV_HTTP_TIMEOUT=600`；
- 任务逻辑不变，只是避免 Verifier 下载无用的 CUDA 运行时。

**结果：** `torch-tensor`、`torch-pipeline` 的 Verifier 均通过。

### 4.7 Agent 侧 pip 的 PEP 668 与 CUDA/CPU wheel 选择

`torch-pipeline` 的 Agent 遇到 PEP 668：

```text
externally-managed-environment
```

它使用 `pip3 install --break-system-packages` 继续；先尝试 `torch==2.4.0` 的 CUDA wheel，import 时缺 `typing_extensions` / `libcublas.so`，随后改用 CPU wheel `torch-2.4.0+cpu` 成功。

**教训：**

- 预装 Python 后仍要允许 Agent 自行安装包；
- 任务镜像不应默认塞入 CUDA 大包；
- 对 Agent 的失败输出要区分“依赖选择错误”和“模型能力不足”。

### 4.8 Harbor `trial regrade` 不能复用 SHARED Verifier

原计划对 3 道纯 VerifierTimeout 任务只重跑 Verifier。检查发现：

- 这些任务都是 `VerifierEnvironmentMode.SHARED`；
- 没有声明 artifacts；
- 原容器已删除；
- 没有 `/app` 快照。

`harbor trial regrade` 拒绝 shared-mode Verifier，无法只重放 Verifier。

**解决：**

- 按用户批准的兜底规则，整题重跑；
- 重跑使用扩大后的 Agent/Verifier 预算；
- 在恢复报告中明确记录“无法只重跑 Verifier”的限制。

**教训：** 设计评测时若希望 Verifier-only 重放，必须提前声明独立 Verifier 环境和 artifacts；否则只能整题重跑。

---

## 5. 逐题问题清单

### 5.1 首次非 Pass 的 20 道题

| 任务 | 首次结果 | 根因 | 处理 | 恢复后 |
|---|---|---|---|---|
| adaptive-rejection-sampler | AgentTimeout 900 | 模型/任务超时 | B 类 x4 | Pass |
| compile-compcert | AgentTimeout 2400 | apt 依赖下载极慢 + Verifier uv HTTP/2 | 预装工具链、uv HTTP/1.1、扩时 | Pass |
| configure-git-webserver | AgentTimeout 900 | 模型/任务超时，Verifier 404 是 server 未起 | B 类 x4 | Pass |
| extract-moves-from-video | AgentTimeout 1800 | 首次 Agent 超时；后续 Verifier 缺 CA | B 类扩时 + envfix CA/uv | Pass |
| financial-document-processor | AgentTimeout 1200 | 模型/任务超时 | B 类 x4，最后跑 | Pass |
| gcode-to-text | AgentTimeout 900 | 模型/任务超时 | B 类 x4 | Pass |
| gpt2-codegolf | AgentTimeout 900 | 模型/任务超时，8 GB | B 类 x4 | Pass |
| largest-eigenval | AgentTimeout 900 | 模型/任务超时 | B 类 x4 | Pass |
| make-doom-for-mips | AgentTimeout 900 | 模型/任务超时 | B 类 x4 | Pass |
| mteb-retrieve | VerifierTimeout 1800 | Verifier 超时 | E 类扩时整题重跑 | Pass |
| pytorch-model-cli | VerifierTimeout 900 | 首次 Verifier 超时；修复后是模型正确性 | 预装 curl/ffmpeg、CPU Verifier | **Fail** |
| pytorch-model-recovery | VerifierTimeout 900 | CUDA torch 下载导致 Verifier 超时 | CPU 索引 + 扩时 | Pass |
| qemu-alpine-ssh | AgentTimeout 900 + apt 404 | Debian security 源失效 | snapshot + 扩时 | Pass |
| qemu-startup | Agent 完成，Verifier 404 | Debian security 源失效 | snapshot | Pass |
| query-optimize | Adapter ValueError | instruction 首行空行导致 pinned hash 不匹配 | 隔离 runtime + 规范化输入 | Pass |
| raman-fitting | reward 0 | 模型正确性（峰位超差） | 不重跑 | **Fail** |
| sam-cell-seg | ProviderError + 权重下载失败 | Provider ReadError + MobileSAM 权重 | envfix 双源/重试/校验 | Pass |
| torch-pipeline-parallelism | AgentTimeout 900 | 依赖下载 + 时限 | CPU Verifier + 预装 Python + 扩时 | Pass |
| torch-tensor-parallelism | AgentTimeout 900 | apt python 慢 + 主机重启损坏 result | 预装 Python + CPU Verifier + 扩时 | Pass |
| train-fasttext | AgentTimeout 3600 | 首次 c2 OOM（4 GB cgroup）；c1 超时 | B 类 x4 | Pass |

### 5.2 三个 Invalid 的判定

- `mteb-retrieve`：Agent completed，VerifierTimeout；
- `pytorch-model-recovery`：Agent completed，VerifierTimeout；
- `pytorch-model-cli`：Agent completed，VerifierTimeout。

**判定规则：** Agent 完成、Verifier 自身超时，计为 Invalid，而不是模型 Fail；后续修复 Verifier 后，`pytorch-model-cli` 变成真实模型 Fail。

### 5.3 最终仍失败的两题

| 任务 | 证据 | 结论 |
|---|---|---|
| `raman-fitting` | `trials/.../raman-fitting__NAK3rnu/verifier/ctrf.json`；2D 峰位 1508.11 vs 期望 1239.09 | 模型/任务正确性 |
| `pytorch-model-cli` | `trials/.../pytorch-model-cli__3JzpHsb/verifier/ctrf.json`；5/6 通过，CLI 14 个预测错误 | 模型/任务正确性 |

---

## 6. 几个关键修复的具体做法

### 6.1 query-optimize：不改 Agent Core，只规范化输入

问题：

- 原始 instruction 以空行开头；
- `task_scope.json` 里的 SHA256 按“原始文本”计算；
- Harbor `Task.instruction` 会调用 `strip_canary`，去掉首尾空白；
- Agent 校验时使用“strip 后文本”的 SHA256，二者不等，直接 `ValueError`，Agent 根本没跑。

位置：`python/src/mcode/evaluation/terminal_bench/agent.py` 的 pinned 校验。

处理：

- 不修改 `agent.py`；
- 复制任务到 `ops/recovery_tasks/query-optimize`；
- instruction 使用 `original.strip()`，只去掉首尾空白；
- 记录原始/规范化文本、SHA256、diff；
- 复制隔离 runtime `ops/recovery_runtime/mcode`，只更新该任务的 `task_scope.json` 哈希；
- 用 Harbor `Task` 验证 name、image、stripped hash 全部匹配。

结果：`query-optimize` PASS。

### 6.2 compile-compcert：预装工具链 + 修 Verifier

- 本地任务副本 Dockerfile 使用 Ubuntu 24.04 + 清华镜像；
- 预装 build-essential、opam、Coq、OCaml、menhir、libgmp、libzstd 等；
- `tests/test.sh` 的 uv 安装改为 HTTP/1.1 直接下载 tarball；
- 测试内容和断言不变；
- 本地镜像 `mcode-recovery/compile-compcert:20261206`；
- Agent 仍自行构建 CompCert，最终 PASS。

### 6.3 torch 系列：预装 Python + CPU Verifier

- Dockerfile 预装 python3/pip/venv、curl、ca-certificates；
- `/etc/pip.conf` 指向阿里云 PyPI；
- Verifier 使用 PyTorch CPU 索引，避免 CUDA 依赖；
- `UV_HTTP_TIMEOUT=600`；
- 本地镜像按任务分别构建，避免相互污染；
- 结果：tensor、pipeline、recovery 均 PASS。

### 6.4 四道定向补测

| 任务 | 补测修复 | 预算 | 结果 |
|---|---|---|---|
| qemu-startup | Debian snapshot 源 + curl/expect | 900→3600 | PASS |
| qemu-alpine-ssh | Debian snapshot 源 + curl/sshpass | 900→3600 | PASS |
| extract-moves-from-video | ca-certificates + uv 重试 | 1800→7200 | PASS |
| sam-cell-seg | CA + MobileSAM 双源/重试/体积校验 + 本地 pinned clone | 7200→10800 | PASS |

`sam-cell-seg` 的一个假象：中途 `docker top` 只看到 `sleep infinity`，看起来像卡死；实际 Agent 正在另一个进程上下文里跑 `convert_masks.py`，session 文件持续增长。没有重启、没有覆盖证据，最终 Verifier 9/9 通过。

**教训：** 不要仅凭 `docker top` 判断 Agent 卡死；至少同时看 session mtime、trace、metrics 和 Harbor 进程。

---

## 7. 编排、监控与自动恢复的坑

### 7.1 长时间无人值守需要多层守护

使用：

- tmux：`tb21-awake`、`tb21-monitor`、`tb21-recovery2`、`tb21-bclass`、`tb21-watchdog`、`tb21-finalize` 等；
- `ops/watchdog.sh`：每 60 秒检查 recovery/B 是否完成、是否有进程；用 `flock` 防止重复启动；
- `ops/start_recovery.sh`、`ops/start_b_class.sh`：非零退出时重试；
- `ops/finalize.py`：等待 B 类完成后再聚合。

**踩坑：**

- B wrapper 的中间版本曾出现一次临时语法错误，但当时 B 已跑完；最终 `bash -n` 通过。
- `pkill` 宽匹配曾杀掉自己的 shell，后来改用精确 PID 和锁。

### 7.2 不要在单任务失败时停掉全部评测

规则：

- 单题失败保留证据，继续跑；
- 只有连续 Provider 失败、宿主 OOM/重启、Docker 异常等系统性故障才暂停；
- 不因单个 warning 停止。

实际执行中，`regex-chess` 接近 95% 时限、`schemelike` 触发 AgentTimeout 但 Verifier 通过，都没有导致整批停止。

### 7.3 结果聚合不能重复计费/重复计数

`final_aggregate.py` 的规则：

- 每个任务选“最早的有效首跑”+“最新的有效恢复”；
- 每个 trial 的 Usage 只计一次；
- 缺失 Usage 不按 0 处理，标记 `usage_incomplete_trials`；
- 成本只作为估算，不冒充账单；
- 同任务多次恢复不会重复累加。

最终：113 个有效 trial，墙钟 37.14 小时，累计 trial 39.26 小时；成本 USD 10.12 / CNY 70.65，10 个 trial Usage 不完整。

---

## 8. 结果与经验清单

### 8.1 最终数字

- 原始首次：69/89 = **77.53%**（Fail 17，Invalid 3）
- 环境修正：76/89 = **85.39%**（8 道替换，7 通过 1 失败）
- 全部恢复：87/89 = **97.75%**（敏感性，不可冒充官方）
- 最终仍失败：`raman-fitting`、`pytorch-model-cli`

### 8.2 十條最重要的教训

1. **先锁路由和凭据**：不要让仓库 `.env` 的 DeepSeek 配置混入百炼正式评测。
2. **区分瞬时网络错误和配置错误**：预检 TLS 超时先重试并手工验证。
3. **长跑必须防休眠**：Windows keep-awake + tmux + watchdog。
4. **不要只信一个 result.json**：Job aggregate、trace、session、metrics、Verifier 日志要交叉保存。
5. **不要随意 resume**：先读 Harbor resume 的删除/重跑语义，避免重跑已判定失败的任务。
6. **并发按内存上限，不按“想快”**：2 GB c3、4 GB 先 c2 后 c1、8 GB c1。
7. **OOM 要分 cgroup 和宿主**：`OOMKilled` 不一定是机器内存不足。
8. **Verifier bootstrap 必须 fail-fast**：CA、uv、curl、路径任何一个缺失，都会让 reward 0 伪装成模型失败。
9. **老发行版源要固定 snapshot**：Debian Bullseye security 的 live 源已经不可复现。
10. **统计口径必须写在标题里**：69/89、76/89、87/89 不能混着說。

---

## 9. 证据与复现

主交付目录：

`/home/lls/mcode-terminal-bench-2.1/07_terminal_bench_formal_evaluation/`

关键文件：

| 文件 | 内容 |
|---|---|
| `README.md` | 正式报告（含 8 道环境修正逐题依据） |
| `final_aggregate.json` | 三种口径的机器可读汇总 |
| `task_results.csv` | 89 题首跑/最终/环境修正三套状态 |
| `pass_at_1_policy.json` | 环境修正规则与 8 道替换记录 |
| `run_manifest.json` | 23 个 Job、配置、超时、模型、证据路径 |
| `cost_summary.json` | token 与成本估算 |
| `recovery/` | 恢复配置、超时 diff、Dockerfile diff、query 输入修复 |
| `envfix/` | 四道定向补测的补丁、批次和前置复核 |
| `trials/` | 113 个 trial 的证据副本 |
| `jobs/` | 23 个 Job 的配置和结果 |
| `SHA256SUMS`、`verify.py` | 离线完整性校验与聚合复算 |

离线校验：

```sh
cd /home/lls/mcode-terminal-bench-2.1/07_terminal_bench_formal_evaluation
sha256sum -c --quiet SHA256SUMS
python3 verify.py
```

原始完整运行目录仍在：

- `/home/lls/mcode-terminal-bench-2.1/formal/`
- `/home/lls/mcode-terminal-bench-2.1/ops/logs/`
- `/home/lls/mcode-terminal-bench-2.1/ops/evidence_final/`

原始 Job/Trial 结果、Verifier 日志、Agent Trace、Session、metrics 均未删除或覆盖。

---

## 10. 一句话总结

这次评测真正难的并不是“模型会不会做题”，而是**如何让 89 道题在慢网络、老软件源、有限内存、宿主休眠和 Verifier 依赖故障中，仍然可复现、可归因、可审计地跑完**。最危险的坑不是任务失败，而是把环境失败误判成模型失败，或者把恢复成绩误报成首次成绩。