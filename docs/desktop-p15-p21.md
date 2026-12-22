# 从主理人简报追到实际交付

当一个项目同时有几十页企划、多个分支和多轮修改时，先弄清三件事。当前节点接了哪一版任务，用户改过哪些决定，这一次执行到底跑了什么。下面的入口都在工作空间里。桌面预览操作见[桌面使用说明](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/desktop/README.md#预览项目)。

## 在工作台里看一次调用

1. 打开「执行画布」，从任务卡确定任务编号和当前子任务。看清正在编辑的分支，再打开「资料与经验」里的调用记录。选择同一个任务，找到相应的开发、修复或审核调用。
2. 先读简报里的目标和最新处理策略。简报有来源和版本。显示「沿用编排任务」时，这一条取自已有任务定义。需要核对精确约束时，展开完整提示词和用户决定。
3. 「上下文分配」显示字符数和软目标。超出目标时，重点看用户决定、当前任务、待复验内容各占多少。「当时的资料快照」可以搜索这一次可查阅的原文，即使项目后来换过方案。
4. 判断 Agent 查过什么时，区分随提示词发送的文字、工具可用的资料、检索返回的段落和主动读取的原文。目录请求和未命中另计。工具记录能证明返回过什么，无法证明模型理解了每条约束。
5. 出现故障时，先对照工作记忆里的现象、尝试过的方法、实际提交和失败输出。到主理人对话里说清预期与实测。修改技术路线可沿用已验证的工作。需要改变用户目标时，先讨论并记录产品决定。

## P15 至 P20 怎样组织输入

| 阶段 | 做法 | 回看依据 |
| --- | --- | --- |
| P15 角色提示词 | 开发、联调、验收分别带自己的操作重点。可查资料的执行器只随身带常用操作，更长的工具说明可按需读取。缺少查阅能力时，相关说明直接随提示词发送。 | 完整提示词、工具说明、决定原文 |
| P16 主理人简报 | 主理人拆分任务时可顺手写一段给执行者的交接说明。后续协调只把针对该任务及当前子任务的处理意见带入。没有简报也能开工。 | 简报来源、当前子任务、版本、跟进记录 |
| P17 用户决定 | 问题和答复都与同一条决定逐字相同时，重复位置引用原决定。修订通过编号或能唯一定位的旧文对应到原条款，保留其余承诺。后续提到某条决定只表示要一起核对。 | 企划版本、选定父版本的变化、确认的补充决定 |
| P18 工作记忆 | 从当轮日志归并相似症状、已试策略和重复次数。节点通过后，之前的故障退出当前待处理列表。未核实的旧故障在相关失败发生时提示症状。 | 当时的记录编号、经验的来源、复测和适用范围 |
| P19 项目检索 | 从当次分支提交读取普通文件，提供声明名称、行号、资源信息和可能的引用。按文本与路径推断的关联需要再查源码，未提交文件需直接查工作区。 | 提交号、代码与资源索引、检索记录 |
| P20 上下文分配 | 按实际序列化长度缩短较远的协作记录、历史成功项和可回查的长文。保留当前问题、用户要求和待验证证据。材料过长仍可继续，能按引用读取原文。 | 字符分布、移到快照的内容、超出目标的原因 |

默认目标以字符衡量。一般任务约 1.8 万，评审和诊断约 2.4 万。执行器可以提供自己的预算。上下文不足时可缩小目标重新组织输入。CLI 自身附带的系统说明、工具定义、缓存、会话历史和返回内容都会影响真实 Token 用量，费用以「项目用量」里执行器上报的数据为准。

拆任务和复审各自计算剩余篇幅。只有在需求、决定、开放问题和补充说明可以逐字还原综合方案时，工作台才会用原文引用代替副本。人工改写的正文直接保留。修订中的选择只有在全文相同且能指向唯一决定时才会用编号引用。支持查阅的执行器可以从 `specification`、`iteration`、`product` 和 `technology` 核对原文。缺少查阅工具时，编排和复审直接附带原材料。

### 诊断桌面应用的启动问题

- 先核对 CLI 所在的环境和工作台复测副本。两边的当前目录、解释器和可用依赖可能不同。可请工作台用 `inspect` 探测条件，再提交保留原断言的构建和验收命令。探测结果只说明环境情况。
- Windows 项目可直接提交 `["scripts/build.ps1","Debug"]`。工作台通过本机 PowerShell 的 `-File` 运行现有项目脚本，遵守系统执行策略。项目可自行选择其他入口和工具。
- 「检查未启动」表示工作台在启动前退回了命令。例如绝对程序路径无法移植到复测副本。执行者应保留当前分支，修正入口并按原要求复测。涉及越界读写、权限或用户决定时，仍需按实际问题处理。
- 主理人收到求助时可结合已验证的条件建议替代路线，说明对下游和验收的影响。协商在只读副本中进行，未经实测的建议不能作为通过依据。

### 一个需求变更如何流转

假设原先决定导出最后一秒的画面。讨论后用户明确希望 5 秒、每秒 30 帧，首帧编号为 0，最后可编辑的画面就是第 149 帧。

- 主理人修订受影响的决定，保留资源随项目保存等其他约定。后续开发者能看到确认的选择和修改范围。
- 时间轴节点核对可编辑区间，导出节点核对实际帧数，两者可以各自验证。联调在合并后的版本对照预览与输出。若只有文件命名偏差，可以只修相应环节。
- 如果某个测试仍期待 151 张，先查用户决定，再修订断言并记录理由。保留「总计 150 张」「末帧可见」「输出与画布一致」等独立观察方法。测试变绿仍需对照产品行为。

以上是应用示例。帧数、文件格式和特定技术栈都由项目需求或技术规划决定。

## P21 如何做一次可信的无人值守实验

- 记录工作台提交号、执行器和模型、项目库、自然语言需求、资源上限和有条件才能进行的测试。提前区分本轮交付与正式发布的验收范围，缺失的设备和系统环境要明确列出。
- 从新建项目进入讨论。记录反问、用户答复及修订原因。阅读产品企划与技术规划，再确认开工。以最终确认时间作为观察起点。
- 之后观察进度和事件。单独记录人工消息、暂停恢复、手改文件、补额度、切换执行器、主理人自动改派。若有人介入，说明在哪个时刻、改变了什么、从哪一步继续。
- 到交付时核对归档和候选提交，在新目录启动交付版。按照真实使用路径检查结果，既测标准流程也测异常恢复。用独立方法复核输出，例如重新打开迁移后的项目并对照导出画面。不要只看测试名称、退出码或回执数。
- 用只读的[单轮统计工具](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/eval/README.md#复盘一次工作台运行)复核请求、证据共享和重复检查。把自动交付、成品质量、环境未测项分别写进结论。单个样例只能说明该次运行的表现。

## 维护和排查

| 想改进的地方 | 对应模块 |
| --- | --- |
| 不同角色实际收到的说明 | [角色说明](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/outcome/instructions.py)、[简报与范围版本](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/assignment.py)、[任务编排](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/outcome/planning.py) |
| 需求修订、引用与交接 | [决定视图](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/obligations.py)、[修订](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/revisions.py)、[交接](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/transfer.py) |
| 以前遇到过什么问题 | [工作记忆](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/working_memory.py)、[经验库](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/lessons.py) |
| 搜索来源、控制长度、恢复原文 | [代码索引](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/source_map.py)、[资料选取](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/briefing.py)、[长度分配](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/context_budget.py)、[归档](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/studio/knowledge.py) |
| 核对调用及查阅详情 | [界面](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/prototypes/studio/knowledge.js)、[资料工具](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/se_agent/outcome/references.py)、[统计](https://github.com/Anjin001/SE-Development-Process-Agent/blob/main/eval/context_report.py) |

代码索引只读绑定的 Git 提交，按工作台已有项目隔离与隐私规则筛选。二进制和大文件通常只记录路径、大小和对象摘要。达到索引资源上限会提示覆盖不全。索引失败仍可直接读源码，索引范围不限制 Agent 修改项目。资料按项目单独归档，跨项目经验需要显式共享和启用。
