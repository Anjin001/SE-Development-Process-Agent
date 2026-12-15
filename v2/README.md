# SE-Agent v2

> 重写进行中。旧 UI 不保留；v2 UI 见 `docs/UI_REWRITE.md`。

## 已完成

- `v2/domain/models.py`：Requirement / Specification / Decision / OpenItem / TaskContract / Plan / Evidence / Release；
- `v2/domain/validation.py`：依赖、循环、需求覆盖、写路径冲突、规格待决项；
- `v2/runtime/base.py`：`TaskExecutor`、`ExecutionContext`、`ExecutionResult`、路径越界；
- `v2/runtime/claude_code.py`：Claude Code 子进程适配器，支持 DeepSeek 的 Anthropic 兼容端点；
- `v2/execution/task_runner.py`：执行 → 验收 → 反馈 → 重试；
- `v2/workflow/task_graph.py`：LangGraph 状态图 + InMemory/SQLite checkpoint；
- `v2/runtime/aider.py`：Aider + DeepSeek 执行器；
- 19 个 v2 测试通过（模型、执行器、TaskRunner、LangGraph）。

## 命令

```powershell
python -m unittest discover -s v2\tests -t . -v
```

Aider 依赖较重，建议放在独立虚拟环境；它可能与 LangChain 的 openai/certifi 版本冲突。

真实 Claude Code 运行需要：

```powershell
$env:ANTHROPIC_BASE_URL="https://api.deepseek.com/anthropic"
$env:ANTHROPIC_API_KEY="sk-..."
```

## 真实 Aider 结果（G01）

Aider + DeepSeek 已一次通过：

- 只写 `index.html`；
- hidden tests 通过；
- 成本约 $0.0018；
- 无 scope violation。

LangGraph + Aider + DeepSeek 也已端到端跑通：

- 第一次执行器返回成功但没产物，验收失败；
- TaskRunner 带“标题缺失”反馈重试；
- 第二次通过 hidden tests，图进入 deliver。

报告：

- `eval/reports/v2-aider-G01.json`
- `eval/reports/v2-aider-graph-G01.json`

## Worker v2 桥（进行中）

已在 `worker._real_artifacts` 增加：

```text
SE_AGENT_ENGINE=v2
  → _run_v2_artifacts
  → AiderExecutor
  → 产物返回给原有校验/测试/提交
```

已跑通完整 WorkerRequest：

```text
worktree + Aider + Node 测试 + Git commit
```

关键修复：Aider 默认只回复、不编辑；把 `task.write_paths` 中已存在的文件作为 CLI 参数显式加入会话后，Aider 实际编辑了 `index.html`。

结果：

- commit `898b9fce10ab719c60b0bc78c70661179ce6e7d1`
- `node --test tests/site.test.mjs` passed
- hidden G01 test on commit passed
- 1 attempt

报告：`eval/reports/v2-worker-full-G01.json`。

同一套 Worker v2 + Aider 又通过了：

- G02 Node CLI：commit `2903409f...`，hidden passed；
- G03 Python CLI：commit `a19588c7...`，hidden passed。

汇总：`eval/reports/v2-summary.json`。

## 真实 Claude Code 结果（G01）

已用 Claude Code 2.1.296 + DeepSeek Anthropic endpoint 跑通“启动、写文件、退出”：

- 配置：`ANTHROPIC_AUTH_TOKEN` + `--model sonnet`；
- 产物：`index.html`；
- 执行器：`succeeded`；
- 但隐藏验收失败：模型把标题改成品牌名，并添加了完成/删除/筛选/持久化等未要求功能；
- 上一轮还写了 `readme.md`，被 `scope_violation` 拦截。

后续复跑（禁用 Bash、最多 3 轮、每轮 180s）仍出现超时：第一次无产物，第二次写出 `index.html` 和 `preview-desktop.png`，但任务仍超时/缺产物。结论：

> **执行器接口可用，但 Claude Code 2.1.296 的无头工具循环在当前环境下不稳定；不能作为唯一执行器。**
> 需要容器化、限制工具、缩短超时，或切换到 Aider/OpenHands。TaskRunner 的“验收失败→反馈→重试”机制已经可用，不依赖具体执行器。

## 下一步

- 接 `worker` 的 `TaskExecutor`，强制执行验收测试；
- 增加“失败反馈 → 重试修复”；
- 再评估 Claude Code 的契约遵循度；
- LangGraph 编排；
- 新 UI。

## 边界

- 不修改旧 `prototypes/studio.js`；
- 不保留旧 UI 路由/状态；
- 领域语义以 `docs/产品流程与框架落地设计.md` 为准。
