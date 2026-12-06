# 01 · 全量回归补充执行摘要

执行于 2026-12-03T17:01:44+08:00，代码基线为 `e770081df3a7438f94fd28c847c33e532b7be726`。这是报告修订期间独立补跑的回归，单独于 120 轮场景矩阵计数。

| 范围 | 执行命令（从仓库根目录） | 运行环境 | 退出码 | 通过 | 失败 | 跳过 |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Python 全量回归 | `(cd python && uv run --locked pytest -q)` | Python 3.15.2 | 0 | 223 | 0 | 0 |
| TUI 构建与测试 | `npm --prefix tui test` | Node.js 22.22.1，npm 10.9.4 | 0 | 4 | 0 | 0 |

执行输出摘录。

```text
223 passed in 14.49s
```

```text
> mcode-tui@0.1.0 build
> tsc
1..4
# tests 4
# pass 4
# fail 0
# cancelled 0
# skipped 0
# todo 0
# duration_ms 10040.559818
```
