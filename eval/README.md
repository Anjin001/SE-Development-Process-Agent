# SE-Agent v2 评测目录

这里既能用同一批离线任务对比系统版本，也能读取工作台一次实际运行的统计。

## 复盘一次工作台运行

在仓库根目录执行，指定当前项目所在的资料库和运行编号。运行编号只在这个资料库里有效。

```powershell
python eval/context_report.py "D:/Studio/workbench.sqlite3" RUN-01
```

工具用一个只读事务查看已提交的记录。它不会启动服务、迁移数据库、调模型或打开产物。输出为 JSON，不输出提示词、检索词、文件内容和对话正文。

- `prompt_records` 统计执行日志中的提示词，含向主理人和其他节点发起的协商请求。`consultation_prompts` 单列其中的协商请求。`snapshots` 是有相应资料快照的条数。企划阶段的调用和工具调用另计。历史版本没有记录某个字段时，相关统计可能为零。
- `characters` 只比较两种长度都已记录的提示词。`sent` 是工作台记录的发送字符数，`equivalent_inline` 是资料展开的对照长度。`moved_to_sources` 是预算整理阶段减少的字符数，已体现在发送长度中。以上都不能直接换算成账单或使用额度。
- `snapshots_with_tool_reads` 统计实际请求资料的快照。`returned_content` 统计返回内容的请求次数，目录、未命中和其他请求另列。一次请求返回多个段落也只计一次。工具返回内容不能证明模型理解或采用了它。
- `check_records` 汇总历次检查的记录，包含失败后已经修复的历史。`checks_not_started` 单列启动前已明确退回的命令，这些记录不计入继承复测。原清单中的检查再次执行时计入 `inherited_plan_rechecks`。同一提交共享已有结果只计入 `shared_batches` 和 `shared_check_references`，不新增一次实测。
- `actions`、`events.manual` 和 `release_receipts` 便于定位介入和交付。判断是否无人值守还需核对确认时间、聊天和写请求、执行器切换、外部文件变更及交付物独立复验。报告本身不作通过判断。

## 结构

```text
eval/
  cases/
    G01-static-todo/
      case.yaml
      requirement.md
      seed/               # 可选，初始仓库
      hidden_tests/       # 系统不可见
      expected/           # 可选
  reports/                # baseline.json / v2.json / compare.html
  runner.py               # Phase 0 实现
```

## case.yaml

```yaml
id: G01
title: 单文件静态待办
runtime_budget_seconds: 900
max_cost_usd: 2.0
auto_gates: true
expected:
  release: true
  files: ["index.html"]
  forbidden: ["app/", "web/"]
checks:
  - hidden_tests/test_static.py
```

## runner 流程

1. 创建临时目录，复制 `seed/`，初始化 Git；
2. 启动隔离的 workbench（独立 DB / workspace / 端口）；
3. 提交 `requirement.md`，按 `auto_gates` 配置门禁；
4. 等待 `completed` / `failed` / 超时；
5. 取出 release / source；
6. 在临时目录运行 `hidden_tests/`；
7. 记录指标和失败分类；
8. 清理进程、容器、临时目录。

## 指标

- Completion：是否生成 release；
- Hidden tests：隐藏验收测试通过率；
- Scope violation：是否改动 `write_paths` 之外的文件；
- Human edits：人工修改产物次数；
- Human approvals：人工确认次数；
- Attempts：平均尝试次数；
- Time：需求到 release 的墙钟时间；
- Cost：单 case 模型费用；
- Recovery：注入故障后的恢复成功；
- Repeatability：同 case 3 次结果一致。

## 失败分类

`MODEL_PROTOCOL`、`MODEL_CAPABILITY`、`RUNTIME_AUTH`、`ENV_MISSING`、`PLAN_MISMATCH`、`SCOPE_VIOLATION`、`TEST_FAILURE`、`EVIDENCE_MISSING`、`GATE_STUCK`、`DB_STATE`、`UI_EVENT`。

每个失败必须归入一类，不能只报“内部错误”。

## 基线

Phase 0 先跑旧系统，生成：

```text
eval/reports/baseline.json
```

Phase 2 起跑 v2，生成：

```text
eval/reports/v2.json
eval/reports/compare.html
```

没有基线数字，不允许宣布“v2 更好”。
