# MCode Terminal-Bench 2.1 评测环境准备报告

**阶段一通过，可以进入阶段二的 Adapter 接入与验收。** 正式 89 题评测仍待模型请求配置、Trace 接入和计量完整性验收。

执行日期为 2026-12-03，时区 Asia/Shanghai。

## 环境与运行方式

- Ubuntu 22.04.5 LTS、WSL 2.7.11.0、Docker Desktop 4.93.0、Docker Client / Engine 29.8.1、Compose v5.5.1。复查发现 Docker Desktop 已停止，启动后 Ubuntu 可直接访问 Docker socket。当前 `.wslconfig` 为 8 处理器、10 GB 上限、镜像网络。此次沿用该配置。
- Harbor 0.27.0 通过 uv 0.13.10 安装在独立 Python 3.12.16 工具环境，三个 CLI 验证均通过。Ubuntu 系统 Python 为 3.10.12。
- 官方数据集固定为 `terminal-bench/terminal-bench-2-1@sha256:7d7bdc1cbedad549fc1140404bd4dc45e5fd0ea7c4186773687d177ad3a0699a, tasks=89`。下载并核对了 89 个任务包，任务文件占 59.7 MiB。冒烟先运行官方第 3 题，再按官方顺序运行其余四题，并发始终为 1。Harbor 0.27.0 的包级过滤使用 `terminal-bench/<task>`，首次使用短名在初始化前被拒绝，改用全名后通过。

## Oracle 和 Verifier

五个试验均正常完成，奖励均为 1.0，试验异常数为 0。验证了镜像拉取、容器启动、Oracle 执行、Verifier 判分及结果落盘。时长为 Harbor trial 的完整时长，容器用量为 Docker stats 采样峰值。

1. `write-compressor`，奖励 1.0，Verifier 3/3，160.83 秒，容器峰值 348.50 MiB。 [试验结果](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/jobs/remaining/write-compressor__aJicHtg/result.json)
2. `torch-tensor-parallelism`，奖励 1.0，Verifier 3/3，427.78 秒，容器峰值 1875.97 MiB。 [试验结果](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/jobs/remaining/torch-tensor-parallelism__suVAbsf/result.json)
3. `schemelike-metacircular-eval`，奖励 1.0，Verifier 1/1，171.03 秒，容器峰值 78.61 MiB。 [试验结果](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/jobs/light/schemelike-metacircular-eval__caMpkmf/result.json)
4. `kv-store-grpc`，奖励 1.0，Verifier 7/7，41.33 秒，容器峰值 126.40 MiB。 [试验结果](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/jobs/remaining/kv-store-grpc__VWcm7nL/result.json)
5. `pypi-server`，奖励 1.0，Verifier 1/1，418.52 秒，容器峰值 198.40 MiB。 [试验结果](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/jobs/remaining/pypi-server__Uk2fJid/result.json)

## Docker 和 WSL 资源

- Docker 共增加五个所需镜像，镜像总占用从约 4.989 GB 增至 6.393 GB，增量约 1.404 GB。五个新增镜像的独占层合计 1.106 GB。下列共享层是每个镜像相对于引擎中其他镜像的数值，相加会重复计算同一层。
  - `write-compressor`，共享 111.88 MiB，独占 924.55 MiB。
  - `torch-tensor-parallelism`，共享 111.88 MiB，独占 0.00 MiB。
  - `schemelike-metacircular-eval`，共享 172.31 MiB，独占 0.19 MiB。
  - `kv-store-grpc`，共享 172.31 MiB，独占 0.01 MiB。
  - `pypi-server`，共享 172.30 MiB，独占 130.24 MiB。
- Docker 数据盘为 `C:\Users\Lenovo\AppData\Local\Docker\wsl\disk\docker_data.vhdx`。运行结束后 VHDX 大小约 33.3 GiB，Docker 数据盘内部剩余约 927.6 GiB，宿主 C: 剩余约 44.9 GiB。PyTorch 题运行时曾观察到容器内约 5.1 GiB 的依赖缓存，临时容器随后释放，VHDX 文件仍占用宿主盘空间。
- WSL 总内存约 9.71 GiB。评测前可用约 7.0 GiB，运行期间最低约 5.77 GiB，结束约 6.7 GiB，30 秒后约 6.76 GiB。按 `MemTotal-MemAvailable` 推算的 WSL 峰值约 3.95 GiB，最大容器采样峰值约 1.83 GiB。Swap 采样峰值低于 1 MiB。
- 当前 WSL 版本支持 `autoMemoryReclaim`，配置没有显式覆盖默认值。Windows `vmmemWSL` 工作集在 30 秒内均约 8.92 GiB，短窗口内未观测到明显的宿主工作集下降。 [Microsoft WSL 配置](https://learn.microsoft.com/en-us/windows/wsl/wsl-config#experimental-settings)
- 核对运行前后的资源 ID，评测残留容器和网络均为 0，原有镜像均保留。仅执行了 Harbor 本次试验的自动清理。

## 日志、结果和第二阶段边界

- [五题汇总 JSON](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/smoke-summary.json)、[首题日志](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/light.log)、[其余四题日志](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/remaining.log)。每题目录包含 Verifier 的 `reward.txt`、`ctrf.json` 与测试输出。
- [运行前资源审计](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/preflight.txt)、[运行后 Docker 详细占用](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/docker-df-after.txt)、[运行后内存复查](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/memory-follow-up.txt)、[Windows 数据盘记录](artifacts/02_terminal_bench_phase1/smoke-20261203-173310/windows-disk-after.txt)。首次故障定位仍可查阅 [resource-audit.txt](artifacts/02_terminal_bench_phase1/resource-audit.txt) 和 [follow-up-audit.txt](artifacts/02_terminal_bench_phase1/follow-up-audit.txt)。
- [数据集版本与顺序](artifacts/02_terminal_bench_phase1/full-dataset-selection.txt)。
- [模型与统计兼容性检查](03_terminal_bench_model_trace.md)。仅运行 Oracle 和离线测试。正式 MCode 评测、真实模型 Usage、费用与 89 题结果尚无运行数据。
