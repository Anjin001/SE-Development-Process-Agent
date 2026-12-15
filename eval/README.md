# SE-Agent v2 评测目录

这个目录用于**同一批任务对比旧系统与 v2**，不是普通单元测试。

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
