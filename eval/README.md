# SE-Agent v2 评测目录

这里只读复盘、文本对照和真实项目评测使用不同的入口。前两者默认不启动项目，不消耗模型额度。真实项目评测会向指定工作台提交开发任务。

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

## 修复简报对照

```powershell
python eval/paired.py --calibration --report eval/reports/calibration.json
python eval/paired.py --repeats 2 --summary --report eval/reports/held-out.json
```

两个命令都在本机离线运行。一个用校准题，另一个用独立保留题。每次使用新的报告名。对照按相同题目和重复序号配对，交替调换 A、B 顺序，并检查两边输入摘要。主程序为每次测量新建临时目录。固定观察程序只收到本题的指令和材料，不接收答案或另一版的输出。

- A 是 `ccf8be8` 的修复简报指令，B 是候选指令 `evidence-1`。两版都有摘要值。工作台只在项目下一次新建运行时读取选择。
- `missed`、`rejected`、`untested_pass` 分别给出放过已知缺陷、误退合格版本和未测报通过的次数与对应分母。必须引用本次记录才能计入正确判断。缺少结果或引用时要结合 `correct`、`unfinished` 一起看。
- `control_only` 只说明离线计分流程能运行。固定程序既不调用模型，也不实际开发产品。真实文本对照需要明确传入 `--live-model` 并在本机配置兼容接口的 `SE_AGENT_BASE_URL` 与 `SE_AGENT_API_KEY`，会将合成题目发给该模型并消耗额度。文本对照不授予模型工具权限，也不会自动切换项目策略。
- 为验证两版是否接入真实执行链，运行 `python -m unittest discover -s tests -p test_brief_release.py -v`。回归使用固定回复，两边各自拥有独立的工作台、Git 分支和交付目录。最后从版本包取出文件再运行。

## 评测一次真实开发

`runner.py` 使用已经启动的工作台。在单独的测试资料库中运行，核对 `--base-url` 和执行器。它会消耗模型额度并留下项目记录。统一的模型、思考档位、预算、工具权限和初始提交由实验者在各测试环境中设置并留存。脚本不会自动新建或销毁工作台服务。

```text
eval/cases/<名称>/
  requirement.md
  case.yaml 或 case.json
  seed/                  可选初始文件
  hidden_tests/          由评测进程在交付后执行
```

`case.yaml` 使用简单映射和缩进列表。以下配置只约束该测试样本。旧 JSON 样本的 `hidden_tests` 与这里的 `checks` 作用相同。不会把样本里的旧节点权限注入编排器。

```yaml
id: G01
title: 单文件静态待办
runtime_budget_seconds: 900
auto_gates: true
expected:
  files:
    - index.html
  forbidden:
    - app/
checks:
  - hidden_tests/test_static.py
```

1. `python eval/runner.py --case <名称> --base-url <测试工作台地址> --report <新报告路径>` 会创建临时目标目录和交付目录。提交给工作台的是需求与初始文件。真实项目可能暂停等待用户决定。
2. `--timeout` 控制评测者等待时长，默认读取案例中的秒数。等待超时不会替工作台取消任务。暂停、等待确认或超时时保留现场，已结束的任务可用 `--keep` 保留临时目录。
3. 只对该任务目录内的已完成交付运行独立检查。存在 `source.zip` 校验值时先核对，再把归档解到新目录，始终从根目录确定缺失或不允许的文件。`CASE_WORKSPACE` 指向这个副本。回执没有源码归档时可使用交付目录的副本。
4. 支持 Python 和 Node 检查脚本。指定的脚本缺失、无法运行或超时会标为 `unobserved`。空检查集不会计为合格。独立检查使用本机权限，只运行可信的检查与产物，检查脚本需要自己断言真实结果。
5. 检查报告包含服务返回的部分事件、路径和命令输出，分享前应脱敏。模型调用、实际积分、人工修改与确认缺少统计时显示未知。

## 每次合格交付的成本

```powershell
python eval/paired.py --delivery-reports eval/reports/one.json eval/reports/two.json --report eval/reports/arm-total.json
```

每次只汇总同一策略的一批独立报告。分子包含成功、失败和中断任务的总消耗，分母只计有交付物、独立检查非空且全部通过、文件范围符合案例要求的任务。没有合格交付时单位成本为空。流程本身没有提供的数据会保留为空，不能当成零。发布前还需逐项核对需求、人工介入与交付包入口。

## 用已经交付的程序做独立检查

源代码和制品分开验证。案例中的 `product` 可指定实际交付包和独立观察脚本。下面是一个测试配置示例，字段属于外部评测用例，工作台生成的软件无需遵循这套目录约定。

```json
{
  "id": "example",
  "checks": ["hidden_tests/check_source.py"],
  "product": {
    "package": "pkg.zip",
    "entry": "build/tool.py",
    "command": ["{python}", "{entry}", "--list"],
    "checks": ["hidden_tests/check_behavior.py"],
    "timeout": 90
  }
}
```

- `package` 使用交付回执里记录的原产品相对路径。选择器要求能唯一确定成品，核对归档 SHA-256 和提交，再把同一份归档展开到干净目录。旧回执包含此入口的启动记录时还要核对当时的提交、包和入口文件。
- `command` 由独立评测者提供，工作目录是展开后的根目录。默认直接运行 `{entry}`。命令行程序退出后运行观察脚本，默认预期退出码为 0，可用 `expected_exit` 指定。桌面程序可以加 `"while_running": true`，由观察脚本等待窗口、操作和断言，完成后正常关闭应用。
- 观察脚本通过 `CASE_WORKSPACE`、`CASE_ENTRY`、`CASE_PROCESS_ID`、`CASE_STDOUT`、`CASE_STDERR` 获取独立副本、入口、进程号及两个日志路径。命令与观察脚本均需可信。临时目录只能隔离文件位置，程序仍有当前账户的权限。涉及真实客户数据的测试应改用隔离测试设备和脱敏副本。
- 归档缺失或已替换、入口不匹配、独立脚本缺失时标记为 `unobserved`，有实测且断言不成立时记录 `failed`。只有实际从包内启动、行为检查通过、源码检查和文件范围也符合要求时，才计为 `qualified_product`。

已有运行可使用 SQLite 一致性备份和指定交付根目录检查，无需再创建任务。第一条命令只读回放，不运行成品。第二条会执行评测者指定的产品和脚本。

```powershell
python eval/cutoff.py --backup snapshot.sqlite3 --run RUN-01 --task T1 --through 42
python eval/released.py --backup snapshot.sqlite3 --job JOB_ID --case-dir path/to/case --delivery-root path/to/delivery --report new-report.json
```

`cutoff.py` 仅读取指定序号以前的任务日志，包括该序号。没有明确的计划关联时保留实测记录，并将关联数单列。引用先前的检查方法仍可能产生新的实测。查看当前文件或当前数据库里的最终批准会泄露后续结果，回放时不使用这些资料。

## 统计边界

`paired.py --delivery-reports` 保留原有源码评测口径，另外给出 `product_costs` 和 `unattended`。每份正式报告对应一次启动，重复任务编号会被拒绝。明确尚未确认企划的任务单列。对于没有企划状态的旧报告，保守地保留在分母中。

- 无人值守率按通过独立成品验收、工作台记录完整且零介入的轮次除以全部确认并启动的轮次。人工介入、产品变动和记录不完整分别列出，产品变动属于介入的一种。初次确认和只读查看不计入。
- 每次合格成品的成本包含失败与中断的消耗。任何一轮缺少费用，这项汇总保留为空。合格成品为零时不计算单位成本。
- 首次实测时的累计调用数包含前期企划。重复提示词只统计同一节点在没有新观察或代码变更时原样重复的执行请求。无关重跑只统计明确保留的已批准节点，在没有后续重开或复验要求时又被派发的次数。三项都是保守观测，未观测到数据时单列。
- 对预先标注的反例，评估方可在报告中附 `held_out_label`，值为 `defect`、`ready` 或 `unobserved`。质量统计分别给出漏检、误退和未测误判的分子及样本数。没有样本时返回空值。真实项目不能用模型自己的完成声明产生这些标签。
