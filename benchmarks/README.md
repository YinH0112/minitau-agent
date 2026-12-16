# 离线复现 MiniTau 的反馈回路

从仓库根目录执行以下命令。需要 Python 3.12+ 与已按 `uv.lock` 安装的开发环境。首次准备可用 `uv sync --locked --dev`。评测本身无需 API key 或远程模型。

```powershell
uv run python -m benchmarks.demo_guard
uv run python -m benchmarks.demo_memory
uv run python -m benchmarks.demo_verify
uv run python -m benchmarks.run_eval --mode offline
```

第一段比较 A/B，找第三次错误后的 LG-02。第二段比较 B/C，检查第二个会话的首条命令。第三段比较 C/D，比较轨迹里的候选次数与 stdout 的实际输出。每个演示都会断言前一组验收失败、后一组成功。

最后一条命令逐组输出汇总并重写 [results/offline_eval.json](results/offline_eval.json)。每个组包含 `summary` 和十条 `trials`。以 `D.trials[3]` 为例，`trace` 可见写文件后原有结果变为 stale，`signals` 记录每个主请求中实际出现的提示标记。`warmup` 只在 T02、T08 存在，单独记账。

[scenarios.py](scenarios.py) 把脚本决策和验收状态分开。Provider 只读实际模型输入，读写工具操作临时文件，bash 模拟可控的导入故障和测试摘要。全套夹具成功时取文件快照，评测结束再与磁盘比对。每次试验释放临时目录，项目已有记忆不会参与。指标分母、逐题验收条件与真实模型待测协议见[消融评测报告](../docs/self-improvement-evaluation.md)。
