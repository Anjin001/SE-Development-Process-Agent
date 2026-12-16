# SE-Development-Process-Agent

第五组多智能体软件开发工作台。用户从「项目主理人」提出需求，经过小组讨论、关键反问和产品方案确认后，团队并行开发、合并复验、交付并保留版本。原版工作台支持查看节点的完整提示词、运行中文件、命令输出和历史记录，也可以接管单个节点。

**新建 CodeBuddy / Codex 项目请先读 [项目主理人工作台说明](docs/outcome-workbench.md)。** 服务绑定本机 CLI 时新流程默认采用 `outcome-v1`。原有记录、纯 API 和模拟流程保留旧策略。下面的专用构建工具和经典流程参数仍供历史项目使用。

## Windows 桌面工作台

[桌面版使用与构建说明](desktop/README.md)涵盖独立应用的启动、自检、项目列表、双文档、执行画布、用量统计和迭代。开发阶段可从本机工作台的 `/desktop` 预览相同界面。

## 本地启动与检查

离线演示使用 Python 3.10+ 标准库。运行完整自动化测试前安装测试依赖，CI 采用 Python 3.11。

```bash
python -m se_agent.workbench --port 8008
```

在另一个终端检查代码。

```bash
python -m pip install -r requirements-smoke.txt
python -m unittest discover -s tests -v
```

打开 http://127.0.0.1:8008，在左侧进入「方案讨论」。可输入新需求，也可沿用当前项目已提交的草案，单独保存一次讨论。点版本节点展开右侧详情，可查看组间追问、回应、牌面和版本差异，也能给全项目或指定小组发建议。从历史版本开分支，比较共同议题后选择合入哪些决定。默认自动推进，可勾选每轮同步后暂停。定案后，主理人继续发布需求规格并编排任务。

## 经典流程与专用 Windows 构建工具

经典流程会对校验失败的赛马草案定向修复最多三次，保留其他组已经通过的草案。仍然失败时，运行记录会显示组别、主张和允许的需求编号。

使用旧版专用 Windows 交付器且需求注明具名 Windows EXE 时，最终交付目录须包含该 EXE、`README.md`、`build.log`、`self-test.log`、`gui-verification.md` 和 `acceptance.json`。由实际构建和验收步骤写入这些文件。`acceptance.json` 使用 `build_command`、`build_exit_code`、`self_test_exit_code`、`gui_verified` 和 `sha256` 字段，其中 `sha256` 是文件名到小写 SHA-256 的映射。工作台校验这些文件及哈希，实跑和图形操作记录由验收人员核对。

在 Windows 上，用安装了 PyInstaller 和 ReportLab 的 Python 从仓库根目录运行 `python -m se_agent.windows_build "<已审查的源码目录>" "<交付目录>" MathExamGenerator --gui-test --export-format pdf`。工具使用 `desktop_main.py` 构建 EXE，执行自测和图形界面测试，验证并归档两次导出的 PDF，再复制 EXE 并写入验收记录。对只导出文本的试卷使用 `--export-format txt`。

使用 Anaconda 时，可将上述 `python` 替换为对应的 `python.exe` 完整路径，并先用同一个解释器执行 `-m PyInstaller --version` 确认构建依赖可用。

工作台先使用当前或可用的 Anaconda 解释器。首次构建缺少 PyInstaller 或 ReportLab 时，会在当前 Windows 用户的 `%LOCALAPPDATA%\SE-Agent\windows-build` 下准备并复用独立环境，只从 PyPI 安装工作台固定版本的工具。安装故障会记录日志路径，可以在恢复连接后从原验收任务继续。可用 `SE_AGENT_BUILD_PYTHON` 指定已有环境，或用 `SE_AGENT_BUILD_CACHE` 调整缓存目录。

任务分解页直接显示甘特图，以分钟呈现开始时间、持续时间、依赖连线与关键路径。编辑估时、依赖或并发上限并保存后，会调用 ZXQ 排期器重算。点击时间条可定位任务编辑区。开发工作台的进度页也显示运行所绑定计划的甘特图。

默认数据库为 `data/workbench.sqlite3`，可用 `--db` 指定。顶部项目菜单可恢复历史项目，数据库中保存评审版本、计划、运行记录与经验。运行绑定启动时的计划版本，后续计划编辑可形成新版本。页面样式库随项目提供。

团队联调请统一启动 `python -m se_agent.workbench --port 8008`，并访问 `http://127.0.0.1:8008/`。`web/` 是独立的 V2 前端，启动方式见 web/README.md，完整流程请使用 8008 工作台。端口 8003 的联动预览只运行到任务分解。

接入本机 Qwen 时，先启动 Ollama，再启动本机 OpenAI 兼容桥接（若使用 `D:/Qwen_Local` 的方案，桥接默认在 11435）。先检查 `http://127.0.0.1:11435/v1/models` 是否列出实际模型，然后把工作台的基础地址设为 `http://127.0.0.1:11435/v1`，模型 ID 填列表中的名称。使用本机配置文件时，把路径和密钥留在未跟踪的 `.env`，修改后重启工作台。

## 用本机 Codex 执行主流程

先安装 requirements-workbench.txt 中的依赖，并在同一账户完成 Codex CLI 登录。

```powershell
python -m se_agent.workbench --codex --port 8008
```

从左栏「CLI 配置」重新检测程序，或填写本机可执行文件的绝对路径。Codex 和 CodeBuddy 支持连接测试与主流程。WorkBuddy、DeepSeek、Qwen 只登记路径。配置按数据库保存，不记录登录密钥。选择默认执行器后用相同数据库重启，显式 --codex 或 --codebuddy 优先。切换执行器前先结束当前运行。

在「项目主理人」高级设置选择「只确认方案，之后自动交付」。确认后，正常路径自动编排、分支开发、自测、合并复验和发布。遇到产品取舍、环境授权、预算耗尽或缺少新的处理策略时会保留现场。Codex 分析阶段使用只读模式，开发阶段使用工作区写入模式。可在节点内查看提示词、返回记录和追加要求。

Codex 连接测试仅验证模型能回复。新流程用「项目能力自检」核对真实文件读写、工作台代执行命令和本地浏览器。缺少本轮必需能力时，工作台保留现场和诊断。经典流程仍支持单独复查读写权限及其原有的文件回复方式。

## 用本机 CodeBuddy 执行主流程

在同一个 Windows 账户下先登录 CodeBuddy，再启动工作台。工作台从 PATH 查找 CLI，也可以通过环境变量指定桌面安装目录内的启动脚本。

```powershell
python -m pip install -r requirements-workbench.txt
$env:SE_AGENT_CODEBUDDY_EXECUTABLE = 'E:/CodeBuddy CN/bin/buddycn.cmd'
python -m se_agent.workbench --codebuddy --port 18090 --db data/codebuddy.sqlite3
```

在「项目主理人」点击「查看编排」，选中节点后点击「进入对话」查看提示词、CLI 输出与人工操作。可追加要求，也可点击「接管节点」，停稳后在该分支内编辑文件、执行项目命令，完成后点击「交还并复验」。

工作台保留 LangGraph 与 AutoGen 接入。新流程按真实需求审查方案，开发人员自行选择项目命令，集成时复验上游成果。终端和浏览器由工作台执行，日志、实测证据与交付物绑定到本次提交。请在可信项目内使用。

## CLI 试跑记录

从原版工作台左栏进入「CLI 试跑记录」。在产品版本图中选定已交付的运行，点击「从当前版本继续迭代」，下一轮会从该提交创建独立工作区。试运行可以用独立数据库启动。

```powershell
python -m se_agent.workbench --port 18089 --db data/cli-pilot.sqlite3
```

执行器默认从 PATH 查找 Codex CLI，使用 CLI 自己的登录状态。安装了多个版本时，可以在启动进程前用 `SE_AGENT_CODEX_EXECUTABLE` 指定可执行文件的绝对路径。Windows 可用 `SE_AGENT_CODEX_WINDOWS_SANDBOX` 选择所用 CLI 支持的沙箱后端。

每次运行的仓库与日志保存在数据库旁的独立目录。节点可查看原始提示词和命令输出。追加要求在本次 CLI 调用结束后生效。接管后等待页面显示可操作，完成本地工作区内的修改后点击「交还并继续」。验收通过的 PDF 可从版本图打开。集成 CLI 提前退出时，已有实跑记录会保留。合并工作区无未提交改动时，可以核对记录并在页面上人工确认交付。

详细启动与模块交接说明见 [整合运行说明](docs/整合运行说明.md)。

- [六人并行开发对接文档](docs/对接文档.md)
- [现有 v1 接口样例](examples/)
- [下一轮 v2 联调契约](docs/接口契约-v2.md) · [v2 正常与异常样例](examples/v2/scenario.json)

默认使用离线模拟。点击顶部「配置 API」或左侧「高低配模型路由」，可填写 API 基础地址、API Key 和模型 ID，测试连接后保存。保存后重启同一工作台会自动加载地址、密钥和三个模型；Windows 使用当前账户加密保存。启用真实代码执行还需要配置目标 Git 仓库。QLM 分解器按结构化需求生成确定性任务，估时和建议文件路径需要负责人核对。

启动时会自动读取项目根目录的 `.env`（模板见下方「阿里云百炼」一节），这样密钥和模型配置可以固化在本地，不必每次开窗口设环境变量。用 `SE_AGENT_ENV_FILE` 可指向别的密钥文件。界面保存的设置优先，点击「恢复启动配置」可清除界面保存的设置并恢复启动时的配置。

## 赛马、评审与任务分解联动预览

```bash
python -m se_agent.workbench_preview --port 8003
```

打开 http://127.0.0.1:8003，确认需求快照，设置提示词并启动赛马。草案齐备后点击「进入评审与整合」，同版需求与所有参赛组草案会自动交接。再生成独立评价、选定任一组或融合，人工检查并确认，确认后可下载规格 JSON 或 Markdown，也可点击「进入任务分解」把确认版直接交给 QLM 分解器。

左侧目录可在赛马和评审之间切换，保留本次页面上的输入。赛马主理人可以暂停派发、给指定组补充指令并单独重跑。评审主理人可以检查当前编辑、定位未决事项，也能把返工指令送回指定小组，由人工确认是否应用。同一需求快照的返工会递增评审轮次，在「版本与记录」中保留旧方案、原草案和本轮主张差异。不同候选做法会列成议题。采用选项或填写人工答复并写入决策后，保存时由服务端生成正文。评审和任务计划存于内存，重启前可将计划导出。

任务页可修改名称、执行角色、分钟级估时、前置依赖和人工审核要求，也可新增任务。每项任务关联需求编号，适用时带上决策编号和未决项编号。保存时检查规格版本、前置任务编号和循环依赖。保存后可查看依赖图，或下载同版的 `workflow.json` 与 `task.md`。这两个文件用于后续编排交接。当前预览止于任务分解与计划导出。

### 接入生成与评审模型

默认是离线模拟。配置兼容 Chat Completions JSON 模式的服务后，独立构思、组内质疑、草案、评分与整合都使用模型。每组调用只接收自己的提示词，评审独立接收一份草案。出错后显示失败并支持重试。

以下示例中的模型名需替换成你自己的模型。

```powershell
$env:SE_AGENT_BASE_URL = "http://127.0.0.1:11434/v1"
$env:SE_AGENT_MODEL = "<已安装或可调用的模型名>"
python -m se_agent.workbench_preview --port 8003
```

需要鉴权时在本机配置 `SE_AGENT_API_KEY`。配置地址后，当前需求与草案会发送给该模型服务。接口格式参考 [Ollama 官方兼容文档](https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx)。

## HSX · 评审与方案整合原型

负责人：洪少炫，开发分支 `HSX`。接收同版本需求和至少两份不同小组草案，完成独立评价、方案取舍、人工编辑确认与交接导出。使用离线回调，无需依赖和模型密钥，原 v1 演示保持可用。

```bash
python -m se_agent.synthesis_preview --port 8002
```

打开 http://127.0.0.1:8002，加载取舍演示或导入 CLY 交接 JSON。详见 [运行、接口与验收说明](docs/评审与方案整合.md)。

Windows 可双击 start-local.cmd，然后在浏览器打开 http://127.0.0.1:8008。关闭启动窗口可停止服务。

Windows 双击 start-local.cmd 后打开 http://127.0.0.1:8008。右上角按钮可选择「本地模拟」或「真实使用 / 配置 API」。本地模拟使用新版 HTML 的内置案例，模式切换会重新加载页面。真实使用连接本机工作台及 SQLite 项目数据；请在配置表单测试并保存模型设置。实际 Git 执行还需要按整合运行说明配置目标仓库。内置案例的自动审查与回退是模拟数据。

### 执行档案、经验卡与恢复

- 工作台为新项目初始化角色档案，并在读取旧项目档案时补齐缺项。人工填写的档案和角色绑定会保留，已绑定档案的检查结果可在档案页查看。
- 内置经验会自动进入项目基线。工作台将检查结果记录到项目运行记忆。已知检查在相同条件下由失败转为通过时，实际通过的候选提交批准后会升级对应经验。Windows 打包以构建及实跑证据为准。共享卡仅保留通用做法和累计结果。
- 在「数字人档案」绑定规划、开发、集成、复核或文档角色。保存后，后续调用使用新版本的档案。
- 发布经过验证的经验卡后，将它加入当前项目的记忆基线。规划、执行和复核会按任务、需求与失败反馈匹配相关卡片。任务详情和 SQLite 事件可查看实际送给模型的档案版本、卡片版本和模型档位。
- 「Worker 检查点恢复」适用于默认执行器和可选 AutoGen 执行器。租约超时或模型连接中断后，输入和工作区相同的已校验文件可从 SQLite 恢复，中断请求从头调用。复用的源码仍须通过当前工作区的校验和正式验收。

### 运行生成项目的模块测试

需要容器验证时，工作台按任务语言选取本地 Docker 镜像。可以为项目准备带所需依赖的镜像，并登记为 `se-agent-test-<项目ID>-python:local` 或 `se-agent-test-<项目ID>-node:local`。可用 `SE_AGENT_TEST_IMAGE_PYTHON`、`SE_AGENT_TEST_IMAGE_NODE` 或 `SE_AGENT_TEST_IMAGE_NODE_PYTHON` 显式覆盖对应运行时。没有项目镜像时，工作台依次查找 `SE_AGENT_TEST_IMAGE`、本地通用测试镜像和受支持的基础镜像。工作台在无网络、只读挂载的容器中执行测试和入口检查，并把结果与候选提交绑定。必需环境不可用时，界面会说明原因，环境恢复后可从检查点继续。

需要复跑开发、失败修复、交付和增量迭代时，可用本地 Python 镜像执行下面的独立验收。它会创建临时仓库，用固定的本地模型响应驱动流程，并在 Docker 容器里实际执行样例的单元测试和命令行验收。

```powershell
$env:SE_AGENT_RUN_DOCKER_E2E = '1'
$env:SE_AGENT_TEST_IMAGE_PYTHON = 'python:3.12'
python -m unittest discover -s tests -p test_live_delivery.py -v
```
