# 运行后证据复核：6 道重点关注任务

复核时间：2026-12-06  
复核对象：`configure-git-webserver`、`financial-document-processor`、`extract-moves-from-video`、`qemu-alpine-ssh`、`qemu-startup`、`sam-cell-seg`

结论：原先把 `extract-moves-from-video` 和 `sam-cell-seg` 归为“模型正确性”不准确。它们分别是 Verifier 启动环境问题和 Provider 读取错误。`configure-git-webserver`、`financial-document-processor` 则不是环境故障，而是 Agent 超时；补跑通过属于扩时敏感性，不是环境修复。

## 逐题证据

### 1. configure-git-webserver

- 首次：`tb21-bailian-low3g-20261205T043151Z/configure-git-webserver__5aca4b8`
- `metrics.json`：`run_status=cancelled`、`stop_reason=cancelled`、`duration_ms≈900s`、`provider_failures.requests=0`
- 首次 `final_output.txt` 为 0 字节。
- 首次 Verifier：`HTTP 404` 是因为 web server 尚未启动/未完成，不是宿主网络或依赖安装失败。
- 补跑：`tb21-b-b-low-.../configure-git-webserver__GX4KQXd`，`run_status=completed`、`duration≈407s`、Verifier PASS。
- **判断：Agent 超时，不是环境故障。** 补跑只调整了时限，不应声称有环境修复。

### 2. financial-document-processor

- 首次：`tb21-bailian-highfallback-.../financial-document-processor__UkfX9PF`
- `metrics.json`：`run_status=cancelled`、`duration≈1200s`、`provider_failures.requests=0`
- 首次 Verifier：`/app/invoices/summary.csv` 不存在，`/app/documents/` 仍有 17 个原文件；属于 Agent 超时后未完成。
- 补跑：`tb21-b-b-financial-.../financial-document-processor__xVwN5pV`，`run_status=completed`、`duration≈1119s`、Verifier PASS。
- **判断：Agent 超时，不是环境故障。** 1200s 首次预算只差一点；x4 后完成。

### 3. extract-moves-from-video

- 首次：`tb21-bailian-low3g-.../extract-moves-from-video__zGPoNx3`，AgentTimeout 1800s。
- 补跑：`tb21-b-b-low-.../extract-moves-from-video__TcsFtcs`，Agent `run_status=completed`，`duration≈4772s`，`final_output.txt` 存在并描述已写 `/app/solution.txt`。
- 补跑 Verifier 日志关键行：
  - `curl: (77) error setting certificate file: /etc/ssl/certs/ca-certificates.crt`
  - `/tests/test.sh: line 10: /root/.local/bin/env: No such file or directory`
  - `uvx: command not found`
- 即：Verifier 只安装了 curl，没有安装 `ca-certificates`，导致 uv 安装脚本无法下载；pytest 根本没有执行，Agent 输出也未被验证。
- **判断：Verifier 启动环境故障，不是 OCR/模型正确性失败。**
- 修复：任务副本 `tests/test.sh` 的 apt 安装加入 `ca-certificates`（或预装），并给 uv 下载加重试；需要整体重跑，因为共享 Verifier 没有保留 `/app` 快照。

### 4. qemu-startup

- 首次：`tb21-bailian-highfallback-.../qemu-startup__txWDw2h`
- Agent `run_status=completed`，`duration≈702s`，`final_output.txt` 显示 Alpine ISO 已在 QEMU 启动，telnet `127.0.0.1:6665` 可见 login。
- Verifier 日志：`bullseye-security` 的 `curl/libcurl4/libnghttp2-14` 返回 404，随后 `curl: command not found`、`uvx: command not found`，pytest 未执行。
- **判断：环境故障（Debian bullseye-security 软件源包已轮转/删除），不是模型失败。**
- 修复：Verifier 使用 `snapshot.debian.org/archive/debian/20251020T000000Z` 和 `.../debian-security/20251020T000000Z`，并加 `Acquire::Check-Valid-Until=false`；已在本机用原镜像验证可安装 curl 7.74.0-1.3+deb11u15 和 sshpass。需要重跑以留下环境修复后的通过记录。

### 5. qemu-alpine-ssh

- 首次：`tb21-bailian-recovery-.../qemu-alpine-ssh__82fbxSa`
- Agent `run_status=cancelled`，900s 超时，`provider_failures.requests=0`。
- Verifier 日志：同一组 `bullseye-security` 404，curl/uvx 不可用，pytest 未执行。
- **判断：环境故障 + Agent 首轮超时，不是模型正确性失败。**
- 修复：Verifier 用 snapshot 源并预装 curl/sshpass；Agent 预算按 x4/至少 1h（3600s）重跑。需要整体重跑。

### 6. sam-cell-seg

- 首次：`tb21-bailian-high4g-.../sam-cell-seg__XC53aXb`
- `metrics.json`：`run_status=failed`、`stop_reason=error`、`run_error_code=ProviderError`、`provider_failures.requests=1`、`by_error_type.ReadError=1`、`non_retryable=1`、`duration≈893s`。
- 即 Agent 在 893s 时因 Provider 读取错误终止，不是正常完成后的模型错误。
- Verifier 日志还显示：MobileSAM 源码已 clone/build，但 `curl` 访问 `raw.githubusercontent.com` 失败，`/app/mobile_sam.pt` 不存在；`convert_masks.py` 因 `FileNotFoundError: /app/mobile_sam.pt` 失败，8 个测试失败。
- **判断：ProviderError + Verifier 权重下载故障，不是模型正确性失败。**
- 修复：Verifier 的权重下载加 `--retry`/备用 GitHub raw URL，并校验文件大小；Agent 用 7200s 预算重跑。由于 ProviderError 属于基础设施问题，是否重跑应按你的“ProviderError 不为了提高分数重跑”规则单独决定；如果重跑，只能作为环境修复敏感性，不改变正式首次 Pass@1。

## 修正后的失败归因

| 任务 | 修正归类 | 可否修复 |
|---|---|---|
| configure-git-webserver | Agent 超时 | 已用 x4 通过；非环境 |
| financial-document-processor | Agent 超时 | 已用 x4 通过；非环境 |
| extract-moves-from-video | Verifier ca-certificates 缺失 | 可修复，需重跑 |
| qemu-startup | Verifier Debian bullseye-security 404 | 可修复，需重跑 |
| qemu-alpine-ssh | 同上 + Agent 首轮超时 | 可修复，需重跑 |
| sam-cell-seg | ProviderError + MobileSAM 权重下载失败 | 可修复，需重跑（ProviderError 需单独授权） |

因此，最终 6 道中真正属于模型/任务正确性的只有：

- `raman-fitting`
- `pytorch-model-cli`

其余 4 道是环境/Provider/Verifier 问题，不应归为“模型能力失败”。但正式首次 Pass@1 仍应按当时实际结果记为 69/89；上述修复只能作为恢复敏感性单独报告。