# 闭环开发验收记录

按 [交接计划](minitau-self-improvement-agent-handoff.md) 的 M0 → M5 顺序执行。
起点为 d9db464，保留未提交的 P8 搜索和工具注册表及其测试、文档。

2026-12-16 修改前运行 `uv run pytest -q`，374 通过，0 失败，1 跳过
（test_search_tools.py:151，当前环境无法创建符号链接）。历史记录为 372 通过，
test_bash_timeout_kills_process 和 test_bash_timeout_returns_before_child_finishes
两项失败，1 跳过。两项超时测试本次基线均通过，保留原断言。

## 各阶段首次验收

每阶段都运行了 `uv run mypy src` 与 `uv run ruff check src tests`，M5 将 Ruff 范围扩展至 benchmarks。下表记录通过门禁时的结果，命令与用例文件见交接计划第 4 节。

| 阶段 | 阶段检查 | strict mypy | Ruff |
| --- | --- | --- | --- |
| M0 | 17 通过 | 50 个源文件通过 | 通过 |
| M1 | 12 通过 | 54 个源文件通过 | 通过 |
| M2 | 24 通过 | 61 个源文件通过 | 通过 |
| M3 | 21 通过 | 66 个源文件通过 | 通过 |
| M4 | 专项 93 通过，全量 467 通过、1 跳过 | 66 个源文件通过 | 通过 |
| M5 | 40 次计分试验，3 个演示断言通过 | 66 个源文件通过 | 通过 |

## 最终复核

补充 JSON 敏感赋值、轮数耗尽不得触发压缩请求、流式和截断正文拦截共 3 项回归测试后，专项 96 通过。全量 **470 通过，0 失败，1 跳过**。跳过仍是同一项符号链接测试。无原有测试改动，无新增第三方依赖。

离线表格的四组汇总、逐题成功组和主请求次数与 [JSON](../benchmarks/results/offline_eval.json) 一致。重复运行结果的 SHA-256 均为 `0D213D2A5F36B8092866E9BC39D71809F59C3571F402E48DD72ADB7F1DCB75CC`。运行口径和边界见[评测报告](self-improvement-evaluation.md)。
