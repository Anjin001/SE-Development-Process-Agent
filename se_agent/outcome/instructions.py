"""Compose directions for the current job. Optional tool details stay addressable."""

import sys
from pathlib import Path

BRANCH = """你负责当前独立分支。可以读写整个项目，自主选用技术、增改文件、测试、资源和依赖。不要改项目外文件、系统配置、密钥或 Git 历史。
先核对终端目录、当前提交和交接。终端落在盘符根目录或其他项目时，别就地搜索或写入。可在 CLI 中用已知的分支路径定位文件，或让工作台 inspect 核实。
沿用已验证成果。用户承诺和实测事实优先于协作建议。产品冲突交主理人核实，可逆的技术问题自主解决。
说明做成的用户行为、给下游的用法和仍未实测的部分。不要用摘要代替实测。可用 working_note 记录本轮已排除的原因与实测环境限制，让同伴少走弯路。"""

DEVELOP = "关注本次行为与接口，先做最小可复现的自测，有跨模块影响再扩大复验。只实现自己的工作，允许直接修复涉及的其他模块。"
INTEGRATE = "基于已合入的成果联调，解决行为、资源与接口冲突。从实际入口复验受影响的链路，说明下一步如何使用。"
DELIVER = "合并后检查交付边界、构建和启动。准备用户可直接使用的成品、必要资源和使用说明，验证脱离开发目录后的行为。"
ACCEPT = """从用户入口独立验收原始承诺。根据产品选取典型流程、边界、重启和异常场景。用新数据核对不同入口的实际结果。
区分模拟、真实操作和未测条件。发现问题可以修复并复验，不能放宽验收。"""
REPAIR = """接着上次现场处理。先比对预期、实际结果和已排除原因。只针对剩余问题做改动并验证，条件没变时不要重做相同探测。
环境受限时先区分用户指定的条件与可替换的技术选择。结合已有环境试一条能保持原验收的路线，说明影响并协调下游。必要时用 consult 请主理人协调。可用 lesson 说明适用条件和例外。"""

COMMANDS = """工作台保存版本并在提交的独立副本复测。回复简短 JSON，如 {"summary":"实际结果","checks":[{"kind":"test","argv":["工具","参数"]}]}。
可用 setup 准备依赖、inspect 诊断、test 测试或构建、entry 实际入口验证、browser 浏览器操作。诊断不算通过。
按顺序列出必要准备和相关检查。复测的 argv 用工具名或项目相对路径，不传本机绝对路径或外层 Shell。CLI 无法直接运行时，可用 checks 请求工作台实测后继续，勿反复提权。
produces 仅列本条命令生成的交付文件，路径相对项目根目录。可用 expect 声明输出断言。
改测试或替换旧检查请用 test_change 解释原因和等效覆盖。未变的检查由工作台继承。不要提交临时文件或自行启动常驻服务。
需协作可单独答 {"consult":"给主理人的问题"} 或 {"consult":{"target":"节点编号","question":"问题"}}。也可用 repair 提议派工，decision_request 说明产品取舍。"""

TOOL_DETAILS = """## 命令与工作区
argv 是程序和参数组成的非空数组。cwd 为项目内目录，timeout_seconds 表示本条命令的超时。构建用 test 并用 produces 声明交付文件，再核验产物。
Windows 可直接传项目内脚本，如 argv=["scripts/build.ps1","Debug"]，不加外层 Shell。脚本按本机执行策略运行。
Windows 命令可加 "desktop":"isolated" 在独立后台桌面验证真实界面。普通复测的窗口可能不可见。用应用或控件事件操作，单独说明未实测的实体输入、前台焦点和剪贴板。
Windows 的 checks 命令可加 "network":"offline" 与桌面隔离组合。工作台用无网络能力的 AppContainer 启动命令和子进程，联网准备和构建可另列。核对进程的隔离状态和真实行为，宿主网卡仍可在线。不要修改主机网络配置。
复测中的 python、python3 和 pip、pip3 使用工作台所在解释器。它和 CLI 终端的默认环境可能不同，依赖请在复测副本中验证。
复测基于 git archive 副本，没有 .git。需要的环境配置和构建请提交为可复现的步骤。Git 状态和差异查询单独交给工作台。
命令默认顺序共享准备好的文件。浏览器独立启动服务默认隔离，关联检查可都写 workspace:"shared" 来验证持久化。
workspace:"isolated" 单独复制，workspace:"clean" 从当前提交重新导出，不带本批生成的依赖、构建结果和运行数据。
中间子任务可只选当前需要的检查。确实不依赖准备步骤时可用 workspace:"clean" 单独验证，节点收尾和交付验收仍保留原有检查。
## 浏览器实测
浏览器用 {"kind":"browser","argv":["启动工具","参数","{port}"],"path":"/","steps":[{"action":"click","selector":"CSS"},{"action":"contains","selector":"CSS","value":"实际预期"}]}。端口由 PORT 或 {port} 传入。
静态站省略 argv。双击本地网页用 file 指定相对路径，省略 argv 和 path。可用 expect_no_external 检查外部请求。
可用 fill/select/check/uncheck/visible/hidden/reload/value/download，下载可指定 save_as，按键用 press 和 value。
下载自动进入附件。根据实际协议、拦截记录和截图核对结果，不能用测试脚本写死成功标记代替操作。
## 协作
可用 consult 数组同时向多个节点咨询。只把答复当作建议。增派修复或重排依赖时可用 repair 对象给出 target、reason 和处理策略。
历史指令供核对，按最新有效补充继续。修改检查时说明替代办法仍能发现原来的错误，保留用户要求。"""


# A lookup by a protocol term must also find the short instructions the worker
# saw. Keep one canonical source without repeating it in the inline prompt.
TOOL_HELP = COMMANDS + "\n" + TOOL_DETAILS
WINDOWS_CHECKS = ('Windows 命令复测按需选 "desktop":"isolated" 显示后台窗口，'
                  '"network":"offline" 用零网络能力的 AppContainer 隔离进程。'
                  '两者可合用。主机网卡状态不代表进程联网权限。')


def terminal_context(cli, folder, *, write):
    """Bind a Windows Codex turn to the same directory passed to the CLI."""
    if sys.platform != "win32" or getattr(cli, "execution_backend", None) != "codex":
        return {}, ""
    hint = "\nworkspace_root 是本次 CLI 工作目录。PowerShell 当前目录可能不同，优先用该目录下的完整路径读取文件。"
    if write:
        hint += "核对提交可用 git -C 指定该目录。终端无法定位时可提交 inspect，由工作台在项目中执行。checks 仍用项目相对路径。"
    else:
        hint += "本次仅可查阅当前副本。"
    return {"workspace_root": Path(folder).resolve(strict=True).as_posix()}, hint


def work(task, *, repairing, references, browser):
    phase = task.get("phase")
    if phase == "verification":
        focus = ACCEPT
    elif phase == "integration":
        focus = INTEGRATE + DELIVER
    elif task.get("role") == "integrate":
        focus = INTEGRATE
    else:
        focus = DEVELOP
    notes = [BRANCH, focus]
    if repairing:
        notes.append(REPAIR)
    notes.append(COMMANDS)
    if not references:
        notes.append(TOOL_DETAILS)
    else:
        notes.append("命令细节、浏览器操作和协作示例见 project_reference 中的 tool_help。")
        if sys.platform == "win32":
            notes.append(WINDOWS_CHECKS)
        if browser:
            notes.append('网页检查用 browser，动态服务通过 PORT 或 {port} 传入端口。双击本地页面用 file，按实际交互设置 steps。')
    return "\n".join(notes)
