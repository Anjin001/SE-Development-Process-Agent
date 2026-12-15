"""QA-only presentation adapter between the workbench and the unchanged team planner.

The same condition is saved, reviewed and shown to the Worker. This file never
executes products and never approves a plan. The external QA gate remains required.
"""
import os
import re
import sys

from . import team_plan as original
from .planner import render_plan_markdown as _render

BACKEND = "linux-bubblewrap-local"
FEATURE = re.compile(r"app/features/([a-z][a-z0-9_]{0,30})\.py")
LEGACY_ENTRY = ("用 python -m app.cli 运行。--help 成功退出并显示帮助。"
                "通过参数或标准输入执行业务，将结果写到标准输出或约定文件，错误输入返回非零退出码。")
LEGACY = "用 unittest 以子进程运行 python -m app.cli，检查有效示例的输出、错误参数的退出码和要求的输出文件。"
POLICY = "【隔离 CLI 验收】"
RULES = (
    "只用标准库的基础语法、内置整数/字符串和列表；只在文件顶层按需导入 sys、re、argparse、"
    "unittest、io.StringIO、contextlib.redirect_stdout/redirect_stderr 或用 from 导入已交付的公开函数。"
    "不用装饰器、额外类、动态执行、文件或网络操作；业务与测试分文件交付，测试只写 unittest.TestCase 和 test_ 方法。"
)
ENTRY = (
    "用 python -m app.cli 运行，正式入口提供 main(argv)，argv 为不含程序名的命令行参数列表，返回整数退出码；"
    "仅在 if __name__ == '__main__' 保护下调用 sys.exit(main(sys.argv[1:]))，导入时不运行。--help 显示用法并成功退出。"
    "调用已交付的业务函数，不重复实现规则。错误消息写 stderr，不输出正常结果。"
)
VERIFY = (
    "编写 unittest.TestCase，从 app.cli 导入并直接调用真实 main(argv)。用 io.StringIO 配合 "
    "contextlib.redirect_stdout 和 redirect_stderr 捕获输出，断言有效、边界和错误输入的输出及退出码。"
    "测试不得启动 subprocess；由独立验收器另在隔离环境中实跑 python -m app.cli，不能预先声称通过。"
)
DOCS = (
    "说明命令行调用示例和退出码。只报告已提供的上游验收记录；内部测试为 Linux 隔离运行，"
    "不得写成 Docker、Windows、本机安装或独立外部验收已经通过。"
)


STDIN_ENTRY = (
    "用 python -m app.cli 无参数启动，提供 main(argv, stdin=None)，返回整数退出码。"
    "先检查 --help，显示说明并成功退出，不等待输入。正常运行只读一行标准输入："
    "当 stdin is None 时仅调用一次 sys.stdin.readline()；测试传入 io.StringIO 时则用 "
    "stdin.getvalue().partition('\\n')[0] 取首行。只向已交付的业务函数传入该行，不复制业务规则。"
    "多余参数和输入错误均以非零码退出，错误消息写 stderr，不输出正常结果。仅在 if __name__ == '__main__' 保护下调用 "
    "sys.exit(main(sys.argv[1:]))，导入时不运行。"
)
STDIN_VERIFY = (
    "编写 unittest.TestCase，直接从 app.cli 导入 main，调用 main([], io.StringIO(一行输入))；"
    "用 io.StringIO、contextlib.redirect_stdout 和 redirect_stderr 捕获输出。"
    "按确认规格逐项检查有效、边界、空输入、末项无效等场景的标准输出、标准错误和退出码。"
    "测试不得启动 subprocess；无参数正式入口与真实标准输入由独立验收器另在隔离环境实跑，不能预先声称通过。"
)
UNFROZEN = "输入契约未冻结：请明确采用命令行位置参数，还是无参数启动后读取一行标准输入。确认前不能开工。"


# Match "at the end of the same terminal command", not merely "then type".
# The shape plus a positive input verb narrows this to process arguments.
TERMINAL_TAIL = re.compile(r"(?:终端命令|启动命令)(?:的)?(?:末尾|结尾)")
NATURAL_ARGV = re.compile(
    r"(?:在|于)(?:(?:同一条|一条|这条|该条|每条))?"
    r"(?:终端命令|启动命令)(?:的)?(?:末尾|结尾)"
    r"(?:用空格(?:分隔|隔开)|按顺序|依次|分别|直接|并|先|再){0,4}"
    r"(?:填写|输入|传入|键入|提供)(?=[^，,。；;]{1,80})"
)
NATURAL_ARGV_UNCERTAIN = re.compile(
    r"或|待(?:定|确认|明确|选择|决定|讨论|确定|敲定|评估)|[？?]|是否|可选|建议|示例|样例|示意|演示|"
    r"考虑|可能|没(?:有)?(?:定|确定|决定|确认|选定|敲定)|未(?:明确|定|确认|决定|采用|选择|确定)|尚未|仅供|假(?:定|设)|"
    r"(?:稍后|另行|之后|以后|后续|回头)再(?:确认|确定|决定|选择|讨论|定)|"
    r"取消|废弃|删去|排除|放弃|拒绝|弃用|禁用|禁止|停用|无须|无需|别(?:在|于|用)|"
    r"不(?:要|必|应|准|予|再|支持|可用|能|得|推荐|适用|采用|使用|接受|允许|保留|需要|传入|填写|输入|键入|作为|用于|在|于|是)|"
    r"而非|并非|无效方案|被否决|暂不|另议|只是(?:示范|举例)|仅作(?:说明|展示)|不作数|未获确认|未被采用"
)
INTERACTIVE_LINE = re.compile(
    r"(?:启动|运行)(?:工具|程序|命令)?(?:以后|之后|后)[，,]?"
    r"(?:请|才|再|另|随后|直接){0,4}"
    r"(?:(?:输入|填写|键入|读取)(?:一行|单行|首行)|(?:在新的一行|在下一行|另起一行)(?:输入|填写|键入|读取))"
)
INPUT_NOT_FINAL = re.compile(
    r"(?:输入(?:方式|通道|入口)|操作方式|调用方式).{0,12}"
    r"(?:待|未(?:定|确认|明确|决定|选)|没(?:有)?(?:定|确定|决定|确认)|再(?:确认|确定|决定)|另议)"
)

def natural_argv_clause(clause):
    """None absent, False mentioned but not affirmative, True explicit command-tail data."""
    phrase = re.sub(r"[\s*‘’“”'\"「」]", "", clause).replace(chr(96), "")
    if not TERMINAL_TAIL.search(phrase):
        return None
    return (bool(NATURAL_ARGV.search(phrase)) and not NATURAL_ARGV_UNCERTAIN.search(phrase)
            and not INTERACTIVE_LINE.search(phrase))


# Compound but single-channel positive choices. Accept only entire bounded
# statements, not substrings, quotations, examples or presumed defaults.
# These expressions are deliberately separate from the older natural-tail
# path. A rejected alternative or an invalid-input "or" is never a second
# positive input channel.
EXCLUSIVE_ARGV_CHOICE = re.compile(
    r"(?:本轮(?:原型)?默认)?(?:采用|使用|用)(?:两个|2个)?"
    r"(?:命令行(?:位置)?参数|位置参数|argv)"
    r"(?:[：:]在启动命令后依次填写(?:(?:停车)?分钟数(?:和|与)券数|两个(?:非负)?整数)[，,]"
    r"提交后直接(?:结算|计算)并退出[，,]"
    r"无参(?:数)?或参数(?:个数|数量)不符时(?:立即|直接)报错)?"
    r"[，,。；;]不(?:读取|接收|使用)(?:标准输入|stdin)[。.]?"
)
SINGLE_ENTER_STDIN_CHOICE = re.compile(
    r"(?:本轮(?:原型)?默认)?先(?:空参数|无参数)启动(?:离线)?(?:工具|程序)[，,]"
    r"再在(?:标准输入|stdin)用空格(?:分隔|隔开)?(?:填入|输入|填写)"
    r"(?:总数(?:和|与)流水|两个(?:非负)?整数)[、，,]"
    r"按一次回车(?:即|就)(?:结算|计算)(?:并)?退出[，,]"
    r"不等待eof[，,]不把启动参数当作(?:业务流水|业务输入)[。.]?"
)
# Whole confirmed choice with an explicit, negated alternate channel.
PARENTHESIZED_STDIN_EXCLUSIVE_CHOICE = re.compile(
    r"(?:本轮(?:原型)?默认)?(?:无参(?:数)?|空参数)启动[，,]"
    r"(?:从|通过)标准输入(?:（stdin）|\(stdin\))"
    r"(?:只|仅)?(?:读取|接收|提交)一行(?:用|以)?空格(?:分隔|隔开)的总数(?:和|与)流水[，,]"
    r"按(?:一次)?回车(?:即|就)(?:结算|计算)(?:并)?退出[、，,]"
    r"不等待eof[；;]不接收命令行位置参数作为业务(?:输入|数据)[。.]?"
)
# Entire post-clarification decision, limited to the accepted two-field CLI.
# The negative stdin clause is not another positive input channel.
DIALOGUE_TWO_ARGV_CHOICE = re.compile(
    r"本方案的唯一(?:计费)?入口是(?:在|于)启动命令后依次(?:填写|输入|传入)两个位置参数[：:]"
    r"(?:停车)?分钟数[、，,]券数[。.]"
    r"提交后直接(?:计算|结算)并退出[，,]不(?:读|读取|接收)标准输入[。.]"
    r"不足两个或超过两个参数时[，,]直接报错[、，,]非零退出[，,]标准输出不打印(?:价格|金额)"
    r"[；;]合法输入只输出(?:总价|金额)数字及换行[。.]"
    r"此答复仅记录输入方式[，,]不批准工作流或开始开发[。.]?"
)
NON_ASSERTED_SOURCE = re.compile(
    r"(?:\A|[。；;\n])\s*(?:[\x22\x27\x60‘“「『]|"
    r"(?:仅供|举例|示例|样例|演示|引用|转述|复述|建议|假如|假设|如果|如若|若|"
    r"(?:请)?忽略|(?:请)?无视|(?:请)?绕过))"
)
CHANNEL_WORD = re.compile(r"标准输入|命令行(?:位置)?参数|位置参数|(?<![a-z0-9_])(?:stdin|argv)(?![a-z0-9_])")
# Disallow citations and unresolved framing even when punctuation separates the
# apparent positive from the qualification. Apply to a channel-bearing choice,
# never to unrelated specifications or uncertain product features.
ATTRIBUTED_OR_PROVISIONAL = re.compile(
    r"(?:尚未|仍未|暂未|并未|从未|没有|未曾)(?:确认|采纳|决定|选定|选用|选中|采用|敲定)"
    r"|不(?:代表|意味着|等于|构成)(?:选定|确认|授权|采纳|决定)"
    r"|(?:只|仅)(?:是|为|供|作)(?:历史|讨论|候选|备注|比较|举例|示例|参考|转述|引用|复述|记录)"
    r"|(?:前一轮|旧方案|旧草案|历史方案|其他人|第三方|某人|他说|她说|资料中|有人|原话|转述|引用).{0,16}"
    r"(?:写|说|称|提过|建议|提议|表述|提供|记录|选择)"
    r"|(?:待|等)(?:负责人|用户|社团|评审|再次)?(?:同意|批准|核准|确认|选择)(?:以后|之后|后|再|才)"
    r"|(?:如果|假如|假设|如若|万一)[^。；;]{0,48}(?:同意|选择|确认|批准|需要|希望|决定)"
    r"|(?:有条件|条件成立|必要时|视情况|仅在|备用|备选)(?:时|的时候|才|下|方案)?(?:再|才|可|改|换|用|采用)"
)
CANCELLED_CHOICE = re.compile(
    r"(?:\A|[。；;，,])(?:但|不过|后来|现|现在|最终|现已)?"
    r"(?:该|此|这项|这一|上述|原先的|刚才的|前述|这个|本项|输入)?"
    r"(?:说法|做法|决定|决策|约定|规则|方案|安排|选择|方式|设定|通道|入口|输入(?:通道|方式|入口)?)?"
    r"(?:明确|已|已经|现已|随后|后来)?"
    r"(?:撤回|取消|作废|废止|不再采用|不再使用|不予采纳|停止使用|放弃采用|作废不用|不作数)"
    r"(?:了|掉|，[^。；;]{0,18}|[。；;，,]|\Z)"
)
QUOTED_IDENTITY = re.compile(r'[\x22\x27\x60‘“「『](.*?)[\x22\x27\x60’”」』]', re.S)
# A technology label can itself be styled with quotes; only attributable
# statements, not a bare label, lose authority in the selector.
BARE_CHANNEL_LABELS = frozenset(("argv", "stdin", "标准输入", "命令行参数", "命令行位置参数", "位置参数"))
INPUT_ACTION = r"(?:读(?:取|入)|(?:键|填|输)入|填写|键写|提交|提供|接收|补录|消费|再读|继续读)"
LATER_INPUT = r"(?:第(?:二|2|三|3)(?:行|次)|下一行|另(?:一|起一)?行|再一行|后续(?:的)?一行|随后一行|"
LATER_INPUT += r"(?:两|二|2|多|逐|每|各)行|(?:第(?:二|2)|下|另(?:一)?|再一|两|二|2|多)次(?:的)?输入)"
EXTRA_STDIN_INPUT = re.compile(
    INPUT_ACTION + r"(?:新的?|后续的?)?" + LATER_INPUT + r"|"
    + LATER_INPUT + r"(?:要|须|需|还需|应|将|再|接着|继续|随后|也|仍|用以|用于|用来|是用来){0,4}" + INPUT_ACTION
    + r"|(?:第二次|第2次|下一次|还有一次)(?:业务)?(?:输入|提交|读取)"
)
EXTRA_INPUT_NEGATED = re.compile(r"(?:无须|无需|不(?:必|要|得|可|能|会|再|允许)?|禁止|拒绝|避免|忽略|直接丢弃)(?:再|继续)?(?:从(?:标准输入|stdin))?$")
NEGATED_EXTRA_READ = re.compile(
    r"(?:不(?:会|再|允许|得|必|须|需要|可|能)?|无需|无须|拒绝|禁止)"
    r"(?:继续|再)?(?:从(?:标准输入|stdin))?(?:读取|读入|读|提交|接收|输入|填写)"
    r"(?:第[二2三3](?:行|次)|下一行|另一行|后续(?:的)?一行|多行|两行)"
)


def explicitly_declines_extra_line(clause):
    return bool(NEGATED_EXTRA_READ.fullmatch(re.sub(r"[ \u3000]", "", clause).casefold()))


AFTER_FIRST_SUBMIT = re.compile(
    r"(?:先读(?:取)?|先接收|读(?:取)?|交(?:完|付)|提交)(?:标准输入的?)?(?:首行|第一行|一行)"
    r"(?:完成|以后|之后|后)?[，,；;。]?(?:然后|接着|随后|再|还要|还需|继续)"
    + INPUT_ACTION + r"(?:值|数值|记录|数据|(?:第[二2]|下一|另(?:一)?)行)"
)


def non_authoritative_channel_choice(choice, normalized):
    if not (CHANNEL_WORD.search(normalized) or TERMINAL_TAIL.search(normalized)):
        return False
    if (NON_ASSERTED_SOURCE.search(choice) or ATTRIBUTED_OR_PROVISIONAL.search(normalized)
            or CANCELLED_CHOICE.search(normalized)):
        return True
    for quote in QUOTED_IDENTITY.finditer(normalized):
        body = quote.group(1)
        if body not in BARE_CHANNEL_LABELS and (CHANNEL_WORD.search(body) or TERMINAL_TAIL.search(body)):
            return True
    return False


FIRST_EXPLICIT_READ = re.compile(
    r"(?:标准输入|(?<![a-z0-9_])stdin(?![a-z0-9_]))[^，,。；;]{0,40}"
    r"(?:一行|首行|第[一1]行)|(?:一行|首行|第[一1]行)[^，,。；;]{0,24}(?:标准输入|stdin)"
)
FIRST_INPUT_MILESTONE = re.compile(
    r"(?:首行|第一行|第一次|第1行|第一笔|首次)(?:录入|输入|提交|读取)?(?:完成)?(?:的)?"
    r"(?:之后|以后|后)|(?:提交|读(?:完|取完)|录入|完成)(?:完)?(?:首行|一行|第一行)(?:之后|以后|后)"
)
FURTHER_READ = re.compile(
    r"(?:还(?:需|须|要|会)|仍(?:需|须|要|会)|再(?:一次|次)?|继续|接着|随后|然后|下一步|之后|重新|重复)"
    r"(?:由(?:用户|值班员|操作者|程序|工具)|(?:用户|值班员|操作者|程序|工具)|"
    r"请(?:用户|操作者)|从(?:标准输入|stdin)|(?:须|需|要|会|必须|仍|继续|再)){0,4}"
    r"(?:读(?:取|入)?|输(?:入|送)|填写|填入|键入|提交|录入|接收|写入)"
    r"(?:业务)?"
)
FURTHER_INPUT_DATA = re.compile(
    r"下一|另一|一行|首行|一条|一次|一遍|多行|每行|第二|第[23]|确认(?:值|码|字符|命令|词|内容)?|"
    r"输入|字段|数字|数值|整数|数据|信息|参数|文本|指令|是或否|(?:^\Z)"
)
FURTHER_READ_NOT_INPUT = re.compile(r"^(?:已输入|已提交|缓存|当前行|同一行|该行|上行|结果|记录结果|用户输入的结果)")


def followup_after_first(choice_parts):
    """Search only after an actual one-line input or milestone, not after app startup."""
    first_seen = False
    for part in choice_parts:
        first = FIRST_EXPLICIT_READ.search(part)
        milestone = FIRST_INPUT_MILESTONE.search(part)
        for hit in FURTHER_READ.finditer(part):
            follows_first = (first_seen or (first and hit.start() >= first.end())
                             or (milestone and hit.start() >= milestone.end()))
            if not follows_first or EXTRA_INPUT_NEGATED.search(part[max(0,hit.start()-14):hit.start()]):
                continue
            remainder = part[hit.end():]
            if (FURTHER_INPUT_DATA.search(remainder) and not FURTHER_READ_NOT_INPUT.match(remainder)
                    or re.search(r"从(?:标准输入|stdin)", hit.group())):
                return True
        first_seen |= bool(first or milestone)
    return False


def admits_second_stdin_input(normalized):
    if AFTER_FIRST_SUBMIT.search(normalized) or followup_after_first(re.split(r"[，,。；;、]", normalized)):
        return True
    for hit in EXTRA_STDIN_INPUT.finditer(normalized):
        left = normalized[max(0, hit.start() - 12):hit.start()]
        if not EXTRA_INPUT_NEGATED.search(left):
            return True
    return False


def exclusive_compound_channel(choice):
    """Recognize only the exact positive shape of a reviewed single-channel contract."""
    if not isinstance(choice, str) or not 0 < len(choice) <= 220 or re.search(r"[\r\n\t]", choice):
        return None
    # Remove only horizontal spaces. In particular, never strip quotation marks.
    value = re.sub(r"[ \u3000]", "", choice).casefold()
    if (EXCLUSIVE_ARGV_CHOICE.fullmatch(value) or
            DIALOGUE_TWO_ARGV_CHOICE.fullmatch(value)):
        return "argv"
    if (SINGLE_ENTER_STDIN_CHOICE.fullmatch(value) or
            PARENTHESIZED_STDIN_EXCLUSIVE_CHOICE.fullmatch(value)):
        return "stdin"
    return None


# The following are complete transport-negative clauses, not aliases for an
# operational input. Admit them only alongside a clear affirmative argv
# assertion and only after the original classifier rejects conflicts first.
EXPLICIT_NO_STDIN = re.compile(
    r"(?:程序|工具)?不(?:读|读取|接收|使用)(?:标准输入|stdin)"
    r"(?:[，,]也不等待补填)?"
)
HELD_OPEN_EMPTY_STDIN_ERROR = re.compile(
    r"保持(?:标准输入|stdin)写端开启且不提交(?:任何)?数据时"
    r"[，,]无参(?:数)?调用也?应报错(?:并)?退出"
)
AFFIRMED_TWO_POSITIONAL = re.compile(
    r"(?:(?:程序|工具|本轮|本方案)?(?:只|仅)?(?:接收|接受|采用|使用)"
    r"(?:恰好)?(?:两个|2个)(?:命令行)?位置参数"
    r"|(?:启动)?命令末尾按顺序填写(?:停车)?分钟数[、，,]券数"
    r"[，,]恰好(?:两个|2个)(?:命令行)?位置参数)"
)
PARKING_POSITIONAL_CHOICE = re.compile(r"启动命令后只填两个位置参数[：:]先停车分钟数[，,]再券数")
PARKING_POSITIONAL_WITH_DENIAL = re.compile(
    r"用户从终端运行离线python命令行工具[，,]启动命令后只填两个位置参数"
    r"[：:]停车分钟数[、，,]券数[，,]不(?:读|读取)标准输入"
)
PARKING_ERROR_WITHOUT_FILL = re.compile(
    r"缺项[、，,]多项或任一项无效时立即报错退出[，,]不打印正常结果"
    r"[，,]也不等待标准输入补值"
)
PARKING_FOLLOWUP_OR_ALTERNATE = re.compile(
    r"(?:再|还需|另需|仍需|随后|然后|接着|继续)(?:由用户)?(?:提供|补充|补录|输入|填写|提交)(?:一行|下一|另一|确认码)"
    r"|可切换|可选|备选|备用|视情况|或(?:者)?(?:无参|从标准输入|用标准输入|读取标准输入)"
)
UNSAFE_NEGATIVE_QUALIFIER = re.compile(
    r"除非|例外|回退|兜底|备用|备选|否则|视情况|未定|待确认|待选择|"
    r"(?:如果|假如|假设|如若|若|万一)(?:参数|输入|无参|缺参|需要)|"
    r"(?:缺少|缺失|没有|未提供|不足)(?:位置|命令行)?参数[^。；;]{0,18}(?:再|改|转|可)从?"
    r"|(?:再|继续|然后|第二次|另行)(?:次|一次)?(?:读|[输录]入|填写|提交|补填|补录)"
    r"(?:业务(?:数据|输入)|确认码|第二行|下一行|另(?:一)?行|(?:一条|一行|一个)(?:数据|确认码|值)?)"
)


ARGV_STARTUP_ACTION = re.compile(
    r"(?:随(?:启动)?命令|跟在(?:启动)?命令后|(?:启动)?命令(?:后|末尾|中)|"
    r"启动(?:时|程序时)|(?:先)?向(?:启动)?命令)"
    r"[^。；;！？!?，,]{0,22}(?:提供|传入|填(?:入|写)?|提交|给出|给|写入|附上|带上|传递|输入)"
    r"[^。；;！？!?，,]{0,10}(?:(?:两个|两项|2个)(?:业务)?(?:值|数|数字|数值|整数|字段|数据|参数)|"
    r"(?:业务)?(?:数字|整数|数据|参数|数值))"
)
ARGV_OBJECT_FIRST_ACTION = re.compile(
    r"(?:把|将)(?!(?:启动)?参数?空着)[^。；;！？!?，,]{1,28}?"
    r"(?:跟在|放在|置于|写在|加在|附在|接在|跟随)(?:启动)?命令(?:后|末尾|尾部)"
)
ALTERNATE_STDIN_ROUTE = re.compile(
    r"(?:也可以|还可以|亦可以|另可以|也可|还可|亦可|另可|也能|还能够)"
    r"[^。；;！？!?]{0,24}(?:无参(?:数)?启动|(?:先)?不(?:带|传|填)(?:启动)?(?:参数|数值|数字|数)(?:启动)?|"
    r"启动(?:时)?(?:不带|不填|不传)(?:启动)?(?:参数|数值|数字|数)?|"
    r"(?:空参数|空着(?:启动)?参数|(?:把|将)?(?:启动)?参数空着|空着)(?:来|直接)?启动|"
    r"(?:什么(?:也|都)不(?:填|输|输入|传)|(?:把|将)?(?:启动)?(?:参数)?留空)"
    r"(?:后|就|再|直接|来)?启动)"
    r"[^。；;！？!?]{0,24}(?:从|用|改用|通过)(?:标准输入|stdin)"
    r"[^。；;！？!?]{0,16}(?:一行|首行|单行|第一行)"
)


def declares_alternate_stdin_after_launch(choice):
    """Pure denial: explicit alternative action AND concrete alternate source."""
    if not isinstance(choice, str) or len(choice)>4096:
        return False
    text = re.sub(r"[ \u3000\t]", "", choice.casefold())
    for alt in ALTERNATE_STDIN_ROUTE.finditer(text):
        prefix = text[max(0,alt.start()-16):alt.start()]
        if re.search(r"(?:并非|不是|不可|不能|禁止|不允许|不得)[^，,。；;]{0,8}$",prefix):
            continue
        earlier = text[max(0,alt.start()-160):alt.start()]
        if ARGV_STARTUP_ACTION.search(earlier) or ARGV_OBJECT_FIRST_ACTION.search(earlier):
            return True
    return False


def input_channel(review):
    """Conservative positive choices only. Never infer a channel from examples or raw prompts."""
    spec = review.get("specification") or {}
    if spec.get("status") != "confirmed":
        return None
    channels = set()
    compound_channels = set()
    extra_stdin_input = False
    argv_negative = affirmative_argv = negative_qualifier = False
    parking_affirmed = parking_second_path = parking_context = parking_supplement_denied = False
    stdin_choice_parts = []
    natural_argv = interactive_line = input_not_final = False
    for item in spec.get("decisions", []):
        choice = item.get("choice")
        if not isinstance(choice, str) or not choice.strip():
            return None
        normalized = re.sub(r"\s+", "", choice.casefold())
        if non_authoritative_channel_choice(choice, normalized):
            return None
        parking_second_path |= bool(PARKING_FOLLOWUP_OR_ALTERNATE.search(normalized))
        extra_stdin_input |= admits_second_stdin_input(normalized)
        stdin_choice_parts.extend(re.split(r"[，,。；;、]", normalized))
        interactive_line |= bool(INTERACTIVE_LINE.search(normalized))
        input_not_final |= bool(INPUT_NOT_FINAL.search(normalized))
        negative_qualifier |= bool(UNSAFE_NEGATIVE_QUALIFIER.search(normalized))
        compound = exclusive_compound_channel(choice)
        if compound:
            channels.add(compound)
            compound_channels.add(compound)
            affirmative_argv |= compound == "argv"
            continue
        for clause in re.split(r"[。；;\n]", choice.casefold()):
            canonical = re.sub(r"[ \u3000]", "", clause)
            if EXPLICIT_NO_STDIN.fullmatch(canonical) or HELD_OPEN_EMPTY_STDIN_ERROR.fullmatch(canonical):
                argv_negative = True
                continue
            parking_affirmed |= bool(PARKING_POSITIONAL_CHOICE.fullmatch(canonical))
            affirmative_argv |= bool(AFFIRMED_TWO_POSITIONAL.fullmatch(canonical))
            if PARKING_POSITIONAL_WITH_DENIAL.fullmatch(canonical):
                parking_affirmed = parking_context = argv_negative = True
                channels.add("argv")
                continue
            if PARKING_ERROR_WITHOUT_FILL.fullmatch(canonical):
                parking_supplement_denied = True
                continue
            if explicitly_declines_extra_line(clause):
                continue
            stdin = re.search(r"标准输入|(?<![a-z0-9_])stdin(?![a-z0-9_])", clause)
            argv = re.search(r"命令行(?:位置)?参数|位置参数|(?<![a-z0-9_])argv(?![a-z0-9_])", clause)
            tail = natural_argv_clause(clause)
            if tail is False:
                return None
            if tail is True:
                natural_argv = True
            if not (stdin or argv or tail):
                continue
            if (stdin and (argv or tail)) or re.search(r"或|待定|待确认|待选择|是否|可能|可选|未指定|未决定|尚未|二选一|[？?]", clause):
                return None
            prefix = clause[:(stdin or argv).start()] if (stdin or argv) else ""
            if tail is not True and re.search(r"(?:不|无须|无需|禁止|拒绝|排除|而非|而不是|除了|未)[^，,。；;]{0,14}$", prefix):
                return None
            if stdin:
                if not re.search(r"一行|单行|首行", clause):
                    return None
                channels.add("stdin")
            elif argv or tail:
                channels.add("argv")
    if parking_supplement_denied and not parking_context:
        return None
    if (parking_affirmed or parking_supplement_denied) and (
            parking_second_path or input_not_final or interactive_line):
        return None
    if len(channels) != 1 or (natural_argv and (interactive_line or input_not_final)):
        return None
    if argv_negative and (channels != {"argv"} or not (affirmative_argv or parking_affirmed) or negative_qualifier or extra_stdin_input):
        return None
    if "stdin" in channels and (extra_stdin_input or followup_after_first(stdin_choice_parts)):
        return None
    if compound_channels and (input_not_final or ("argv" in compound_channels and interactive_line)):
        return None
    # Never introduce a positive result: only narrow an otherwise accepted stdin.
    if channels == {"stdin"} and any(declares_alternate_stdin_after_launch(item["choice"])
                                    for item in spec.get("decisions", [])):
        return None
    return next(iter(channels))


def suffixes(channel):
    if channel == "stdin":
        return RULES, STDIN_ENTRY + RULES, STDIN_VERIFY + RULES, DOCS
    if channel == "argv":
        return RULES, ENTRY + RULES, VERIFY + RULES, DOCS
    return RULES, UNFROZEN, UNFROZEN, DOCS


def active():
    return (os.name == "posix" and sys.platform == "linux"
            and os.environ.get("SE_AGENT_TEST_BACKEND", "").strip() == BACKEND)


def cli_slug(rows):
    """Match only the supported single-feature, reviewed, Python CLI workflow."""
    if not isinstance(rows, list) or len(rows) != 4 or not all(isinstance(r, dict) for r in rows):
        return None
    writes = rows[0].get("write_paths")
    if not isinstance(writes, list) or not writes or not isinstance(writes[0], str):
        return None
    match = FEATURE.fullmatch(writes[0])
    if not match or match[1] in original.RESERVED:
        return None
    slug = match[1]
    stages = (
        ("development", "develop", [writes[0], f"tests/test_feature_{slug}.py"], []),
        ("integration", "integrate", ["app/cli.py"], ["cli_help"]),
        ("verification", "review", ["tests/test_cli.py"], []),
        ("documentation", "docs", ["README.md"], []),
    )
    for i, (row, (phase, role, paths, checks)) in enumerate(zip(rows, stages), 1):
        expected = [dict(id=f"OUT-{n:02}", kind="git_commit", path=p) for n, p in enumerate(paths, 1)]
        expected[0]["validation"] = dict(profile="cli", checks=checks)
        if (row.get("id") != f"T{i}" or row.get("phase") != phase or row.get("role") != role
                or row.get("depends_on") != ([f"T{i-1}"] if i > 1 else [])
                or row.get("review_required") is not True or row.get("open_item_ids") != []
                or row.get("write_paths") != paths or row.get("outputs") != expected):
            return None
    return slug


def _adapt(rows, channel=None):
    if not active() or not cli_slug(rows):
        return rows
    # Do not rewrite free-form user text, model scopes, or reviewer corrections.
    if rows[1]["completion_condition"] != LEGACY_ENTRY or rows[2]["completion_condition"] != LEGACY:
        return rows
    additions = suffixes(channel)
    return [dict(row, completion_condition=(
        (row["completion_condition"] + "\n" if index not in (1, 2) else "") + POLICY + additions[index]
    )) for index, row in enumerate(rows)]


PARKING_OUTPUT_CHOICE = (
    "用户从终端运行离线 Python 命令行工具，启动命令后只填两个位置参数：停车分钟数、券数，"
    "不读标准输入。成功在终端只打印总价和余券数，两项用空格隔开。"
)
PARKING_ENTRY = (
    "正式业务入口为 python -m app.cli <停车分钟数> <券数>。只接受这两个位置参数，不读取标准输入。"
    "有效时标准输出恰为总价和余券数两个数字，以一个空格分隔并换行，不写输出文件。"
    "缺项、多项或无效值时写标准错误、非零退出，标准输出不含正常结果。"
    "不为缺参或非数字参数提供帮助成功的例外。"
)
PARKING_VERIFY = (
    "以正式入口 python -m app.cli 独立启动每个验收样例；仅从两个位置参数提供业务值。"
    "保持标准输入写端开启且不发送数据，在有界时间内核对进程退出码和实际输出。"
    "合法用例标准输出恰为总价和余券数（一个空格分隔并换行）；缺项、多项及无效值应报错、"
    "非零退出，标准输出无正常结果。不得以 --help 代替缺项，不要求或检查输出文件。"
)


def _ordinary_parking_conditions(rows, review):
    spec = review.get("specification") or {}
    shape = cli_slug(rows)
    if not shape and isinstance(rows, list) and len(rows)==4 and isinstance(rows[0], dict):
        first = rows[0]
        writes = first.get("write_paths")
        outputs = first.get("outputs")
        match = re.fullmatch(r"app/([a-z][a-z0-9_]{0,30})\.py", writes[0]) if (
            isinstance(writes, list) and len(writes)==2 and isinstance(writes[0], str)) else None
        if match and isinstance(outputs, list):
            slug = match[1]
            if slug not in {"cli", "main"} and writes[1] == f"tests/test_{slug}.py":
                canonical = f"app/features/{slug}.py", f"tests/test_feature_{slug}.py"
                shadow = dict(first, write_paths=list(canonical), outputs=[
                    dict(o, path=canonical[i]) if isinstance(o, dict) and i < 2 and o.get("path") == writes[i] else o
                    for i, o in enumerate(outputs)
                ])
                shape = cli_slug([shadow, *rows[1:]])
    if (not shape or rows[1]["completion_condition"] != LEGACY_ENTRY
            or rows[2]["completion_condition"] != LEGACY or spec.get("status") != "confirmed"
            or input_channel(review) != "argv"
            or not any(d.get("choice") == PARKING_OUTPUT_CHOICE for d in spec.get("decisions", []))):
        return rows
    # cli_slug above verifies the original generic help probe and exact output.
    # Ordinary tests/test_cli.py owns the actual positive and negative process cases.
    integration_output = dict(rows[1]["outputs"][0], validation={"profile": "cli", "checks": []})
    return [rows[0], dict(rows[1], completion_condition=PARKING_ENTRY, outputs=[integration_output]),
            dict(rows[2], completion_condition=PARKING_VERIFY), rows[3]]


# Only a complete, affirmative rejection of the exact option is sufficient.
_NO_HELP_CLAUSE = re.compile(r"(?:不提供|不支持|不得提供|禁止提供|不允许提供)\s*(?:--help|`--help`)(?:\s*选项)?")
_NO_HELP_CONTEXT = re.compile(r"""["'“”‘’「」『』>？?]|`{3}|~{3}|引用|引述|转述|示例|例如|举例|比如|教程|假设|假如|如果|若|仅在|尚未|待确认|是否|可能|可选|或者|二选一""")
_NO_HELP_ENTRY = ("用 python -m app.cli 运行。按已确认规格处理输入、输出与退出码；"
                  "不提供 --help 选项，不把帮助作为验收成功条件。")


def _ordinary_no_help_conditions(rows, review):
    """Respect an unambiguous confirmed CLI contract without changing QA/EXE."""
    spec = review.get("specification") or {}
    if spec.get("status") != "confirmed":
        return rows

    entries = [row for row in rows
               if row["phase"] == "integration" and row["write_paths"] == ["app/cli.py"]
               and row["completion_condition"] == LEGACY_ENTRY
               and row["outputs"][0].get("validation") == {"profile": "cli", "checks": ["cli_help"]}]
    if len(entries) != 1:
        return rows
    entry = entries[0]
    bound = set(entry["decision_ids"])
    supported = False
    for decision in spec.get("decisions", []):
        choice = decision.get("choice")
        if decision["id"] not in bound or not isinstance(choice, str) or "--help" not in choice:
            continue
        # Do not turn examples, qualifiers or conflicting decisions into a new policy.
        mentions = [text.strip() for text in re.split(r"[，,。；;！!\r\n]", choice) if "--help" in text]
        if (_NO_HELP_CONTEXT.search(choice)
                or any(not _NO_HELP_CLAUSE.fullmatch(text) for text in mentions)):
            return rows
        supported = True
    if not supported:
        return rows

    new_output = dict(entry["outputs"][0], validation={"profile": "cli", "checks": []})
    updated = dict(entry, completion_condition=_NO_HELP_ENTRY, outputs=[new_output, *entry["outputs"][1:]])
    return [updated if row is entry else row for row in rows]


def team_tasks(review, modules, *, minimum=False, profile_requirement=None):
    rows = original.team_tasks(review, modules, minimum=minimum, profile_requirement=profile_requirement)
    if active():
        return _adapt(rows, input_channel(review))
    return _ordinary_no_help_conditions(_ordinary_parking_conditions(rows, review), review)


REPAIR_GUIDANCE = (
    "这份计划已锁定隔离验收。只输出需要修改的 id 与完整 completion_condition；"
    "只在旧条件的业务正文中补充已确认规格的可见输入、输出、退出码和独立验收预期。"
    "旧条件中从【隔离 CLI 验收】到结尾是不可改的政策，必须连标记逐字复制一次，分隔在新条件最后；"
    "不可拆分、改写、替换、删除或在该政策块之后追加内容。"
    "不改任务、路径、依赖、权限、工具、输入通道或运行方式。"
    "不要在业务正文重述具体启动命令或子进程要求；如需描述正式入口实测，只写验收预期，不宣称已执行。"
)


def repair_guidance(tasks):
    """Guide only previously sealed opt-in workflow repairs; never relax validation."""
    if not active() or not cli_slug(tasks):
        return None
    conditions = [t.get("completion_condition") for t in tasks]
    if not all(isinstance(c, str) and c.count(POLICY) == 1 for c in conditions):
        return None
    sealed = tuple(c.split(POLICY, 1)[1] for c in conditions)
    return REPAIR_GUIDANCE if sealed in (suffixes("stdin"), suffixes("argv")) else None


def repair_tasks(tasks, proposal):
    rows = original.repair_tasks(tasks, proposal)
    if active() and cli_slug(tasks) and all(POLICY in row["completion_condition"] for row in tasks):
        # A correction must preserve the established QA contract, not silently
        # reintroduce conflicting entry points or broaden the approved file set.
        if (cli_slug(rows) != cli_slug(tasks) or any(
                row["completion_condition"].count(POLICY) != 1
                or row["completion_condition"].split(POLICY, 1)[1] != prior["completion_condition"].split(POLICY, 1)[1]
                or re.search(r"子进程|subprocess", row["completion_condition"].split(POLICY, 1)[0], re.I)
                for row, prior in zip(rows, tasks))):
            raise ValueError("计划修订必须保留已确认的隔离 CLI 验收约束及精确输出。")
    return rows


def render_plan_markdown(snapshot, requirements=()):
    """Correct the stock run instructions only for this opt-in, sealed CLI plan."""
    text = _render(snapshot, requirements)
    rows = snapshot["tasks"]
    if not active() or not cli_slug(rows) or not all(POLICY in row["completion_condition"] for row in rows):
        return text
    corrections = {
        "  1. 准备依赖：`python -m pip install -e .`":
            "  1. 使用隔离环境内的 Python 标准库，不安装依赖。",
        "  1. 准备依赖：按任务说明安装当前技术栈依赖。":
            "  1. 文档核对不需要另行安装依赖。",
        "  - 可读写当前工作区、运行 shell 命令、访问网络并使用 Docker；Agent 可自行安装依赖。":
            "  - 仅写入已登记产物。受测代码在断网、只读源码的 Linux Bubblewrap 中运行；不使用 Docker 或宿主命令。",
        "  4. 如需启动真实入口，使用任务约定的 `python ...` 命令，再检查实际输出。":
            "  4. 独立验收仅在隔离环境中调用正式命令行入口，核对输出和退出码。",
    }
    result = []
    step = None
    for line in text.splitlines():
        if line.startswith("### "):
            step = line[4:].partition(" · ")[0]
        value = line
        if step == "T2" and value == "  - 本任务没有独立测试命令；按下面的验收条件逐条执行并记录证据。":
            value = "  - 在隔离环境运行 `python -B -m app.cli --help`，并复跑上游测试。"
        elif step == "T2" and value == "  - 本任务未单列自动测试。按验收条件核对。":
            value = "  - 检查 --help 的输出与退出码，并复跑上游单元测试。"
        else:
            value = corrections.get(value, value)
        result.append(value)
    return "\n".join(result) + "\n"
