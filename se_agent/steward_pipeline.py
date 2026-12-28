"""Durable, chat-led orchestration for the integrated workbench."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from contextvars import copy_context
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
from threading import Lock, Thread, Timer
from time import sleep, time
from uuid import uuid4

from .arbitration import failed_test_cases, failure_key
from .agent_client import AgentConfigurationError, AgentError, ChatAgent, TransientAgentError, with_project_tools
from .request_metrics import observe_requests
from .artifact_review import ReviewEvidenceError, review_candidate
from .browser_probe import FILE_SCENARIO, admit_file_browser
from .cli_delivery_contract import cli_contract, cli_plan_conflict
from .cli_invocation import paired_cli_invocation_issue, paired_cli_review_context
from .cli_work_partition import SPLIT_REPLY, alternative_modules, partition_hint
from .decomposition_evidence import GUIDANCE as DECOMPOSITION_GUIDANCE, plan_proof, preserve_proof, validate_dynamic
from . import reviewed_plan_amendment as plan_amendment
from .candidate_checks import test_paths
from .execution_context import context_refs
from .plan_rules import task_validation
from .project_profile import (desktop_toolkit_conflict, exam_export_format, planning_profile_requirement,
                              static_plan_conflict, static_site)
from .limits import MAX_INPUT_BYTES, MODEL_TIMEOUT_SECONDS
from .contracts import DomainError, InvalidReference, InvalidState, NotFound, VersionConflict
from .decision_readiness import require_ready_decisions, unresolved_rule
from .discussion_workflow import DiscussionWorkflow, MAX_ROUNDS
from .clarification_intake import ASK_FIRST, TEXT_ONLY, classify_process_cue, intake_open_items
from .intake import DraftValidationError, build_snapshot, default_group_prompts, run_group
from .synthesis import _cancellation_suggestion, render_spec_markdown
from .issue_grounding import legacy_unbound_rows, local_options, read_issue_choices, reopen_payload
from .synthesis_preview import PreviewError, goal_text
from .team_plan import (boundary_tasks, fallback_modules, is_windows_desktop, profile_support_issue, project_profile, requires_windows_exe, static_page_assets,
                        bundled_font_decisions, system_font_decisions, validate_modules)
from .linux_bwrap_contract import active as linux_qa_active, repair_guidance, repair_tasks, team_tasks
from .qa_returned_plan import eligible as fresh_returned_plan_eligible
from .qa_cli_plan_frontcheck import guidance as qa_cli_plan_hint, require_ready as require_qa_cli_plan
from .windows_build import BuildEnvironmentError, BuildStepError, DesktopWiringError, ExportVerificationError, build_commit
from .workflow_graph import build_workflow_graph
from subprocess import TimeoutExpired

STAGES = {
    "intake": "先澄清业务边界", "goal": "整理首轮目标", "groups": "设计讨论路线", "race": "多组独立出案", "evaluate": "独立评审",
    "merge": "整合草稿", "discussion": "小组讨论与收敛", "decisions": "主理人补齐决策", "confirm": "发布需求规格",
    "plan": "拆任务与排期", "start": "启动开发", "develop": "开发与复核", "delivery": "整理交付",
}
GATES = {"spec": "方案确认", "plan": "开工确认", "verification": "集成验收确认", "delivery": "交付确认"}
RUNNING = {"running", "pausing"}
STEP_RETRY_DELAY_SECONDS = 1
MAX_STAGE_RETRIES = 5
DEFAULT_RACE_PARALLEL = 3
MAX_DEVELOPMENT_PARALLEL = 6
MAX_DEVELOPMENT_RETRIES = 5
CHAT_QUESTION = re.compile(r"为什么|为何|为啥|什么意思|有(?:什么|啥)(?:意义|用|作用)|怎么回事|如何|怎么办|怎么做|怎么改|怎么解决|是不是|是否|[吗呢][。！!？?\s]*$|[？?]")
CHAT_FOLLOWUP_ACTION = re.compile(r"(?:[，,。；;！!？?\n]|然后|顺便|同时)\s*(?:请|麻烦你|帮我|你来)")
CHAT_INTENTS = ("ask", "status", "pause", "continue", "retry", "revise", "redo", "replan", "replan_manual", "font_system",
                "upstream_return", "task_repair", "rerace", "inherit_spec", "product_goals", "new_repository",
                "update_locations")


# Deliberately narrow process directions, not a classifier for general requirements.
_CLARIFICATION_ONLY = re.compile(
    r"(?:请|麻烦你?)?(?:先(?:问清楚|澄清清楚)(?:再(?:动手|开工|开发))?"
    r"|(?:现在|暂时|先)?(?:别|不要|不必)(?:开始|着手)?(?:开发|开工|写代码))")
_CLARIFICATION_REPLY_NOT_DECISION = re.compile(
    r"(?:继续|重试|开始|同意|确认|通过|确认方案|同意开工|直接做|可以|好的?|收到|"
    r"不知道|不清楚|先不定|还没定|待确认|稍后再说)[。！! ]*")


_CLARIFICATION_HUMAN_SOURCE = "用户在当前待确认项中提交，未由模型补全。"


# Text may only answer this held, version-bound conversation. These checks
# deliberately request clarification rather than infer a different issue.
_CLARIFICATION_ADDRESS = re.compile(
    r"^(?:(?P<edit>更正|修改|修正|更新|改一下)\s*)?(?P<id>OPEN-[0-9]+)\s*[:：]\s*(?P<text>[\s\S]+)$", re.I)
_CLARIFICATION_OTHER_ISSUE = re.compile(
    r"OPEN-[0-9]+|第[一二三四五六七八九十0-9]+(?:题|项|个问题)", re.I)
_CLARIFICATION_REVISION = re.compile(
    r"^(?:关于|把|我要|我想|请|更正|修改|修正|更新|改一下)*\s*"
    r"(?:刚才|上一(?:题|项|个问题)|前面|之前的答复|那个问题|原回答|上个)|"
    r"^(?:更正|修改|修正|更新|改一下)(?:之前|刚才|回答|答案|为|成|：|:)")
_CLARIFICATION_UNCERTAIN = re.compile(
    r"^(?:我(?:现在|目前|暂时)?\s*)?(?:还不(?:知道|清楚|确定)|不(?:知道|清楚|确定)|"
    r"(?:暂时|目前|现在|暂)不(?:知道|清楚|确定|决定)|以后再|稍后|等我|先不(?:决定|确定|答|选)|"
    r"还没(?:想好|定|拿到|确认)|(?:可能|大概|似乎|好像|也许|估计|待确认|尚未确认))|"
    r"(?:[，,；;。]\s*)(?:现在|目前|暂时|仍|还)?(?:不能确定|不确定|没想好|还没定|尚未确认|以后再说|稍后再说)|"
    r"^(?:按|照|用|还是按)(?:之前的|原来的|以前的|老|旧|现行的)?(?:规定|规则|规矩|办法|老样子)"
    r"(?:算|计费|做)?(?:就行|就好|即可)?[。！! ]*$|^(?:都行|随便|你决定|你选|由你决定|待定|先不答|有空再说)[。！! ]*$")
_CLARIFICATION_CONTROL = re.compile(
    r"^(?:(?:请|麻烦|那就|就|现在|先|直接|可以|同意|要不要|别|不要|暂时不要|暂不|拒绝|停止|不许|确认)\s*)*"
    r"(?:开始(?:开发|干活|做|编排)?|开始动手|开工|继续(?:开发|开工|做|推进|编排)?|"
    r"执行(?:计划|任务)?|动手|开发|派发|部署|交付|确认(?:方案|并继续|开工)?|建(?:个|一个|立)?新项目|"
    r"新建(?:一个|个)?项目|重新(?:开始|创建|规划|编排)|切换(?:一个|个)?项目)"
    r"(?=$|[。！!，,；;？?、\s]|(?:吧|了|即可|就行|结算|开发))")
_CLARIFICATION_ACK = re.compile(r"^(?:是|不是|否|是的|不是的|没问题|你好|谢谢|嗯|行|好呀|ok|okay|yes|no)[。！! ]*$", re.I)


# Decision-free holds and context checks. The first group is procedural text,
# not an answer to a product question. When in doubt, keep a draft only.
_CLARIFICATION_PAUSE = re.compile(
    r"(?:^|[。！!，,；;：:\n])\s*(?:(?:请|麻烦|现在|先|暂时|这轮|本轮|我|我们|我的决定是|我的要求是)\s*){0,6}"
    r"(?:[先暂]?\s*稍等|等等|等一下|先放一放|停一下|暂停(?:一下|开发|项目|当前步骤)?|"
    r"(?:暂不|先不|不(?:要|用|想)?|别(?:着急|急着)?)(?:现在|马上|着手|直接|先)?"
    r"(?:开始(?:开发)?|开发|开工|执行|编排|动手|写代码|派发))(?=$|[。！!，,；;？?、\s吧了])")
_CLARIFICATION_DELAY = re.compile(
    r"(?:^|[。！!，,；;：:\n])\s*(?:(?:我|还|目前|现在|暂时|这轮|本轮)\s*){0,6}"
    r"(?:没(?:有)?(?:确定|定下来|敲定|决定|确认|想好|资料|答复)|不能确定|拿不准|等(?:我|负责人|资料)|"
    r"(?:以后|晚点|稍后|等会儿)再说|先(?:考虑|想想|查一下)|再核对(?:一下|后再答))")
_CLARIFICATION_SKIP = re.compile(
    r"^(?:请|先|暂时|暂且|这道题|这(?:一)?[题项问]|这个问题|\s){0,7}"
    r"(?:跳过|略过|先放一放|稍后答|晚点答)(?:这(?:一道题|个问题|一[题项])|这一项|一下|吧)?[。！! ]*$")
_CLARIFICATION_MULTI = re.compile(
    r"(?:前|这|那|上面|以下|上述)?(?:[两二三四五六七八九十0-9]+|多个)"
    r"(?:个问题|道题|条问题|题|问)(?:一起|分别|都|依次|一并)?(?:回答|回复|答)|"
    r"(?:回复|回答)(?:前|这|那|上述|以下|全部)(?:[两二三四五六七八九十0-9]+|几|多)?(?:个问题|道题|题|问)|"
    r"第[一二三四五六七八九十0-9]+(?:个问题|题|问)")
_CLARIFICATION_PRIOR = re.compile(
    r"(?:上(?:一|个|一条|一个|一次|轮|回)(?:条|个|次)?(?:答复|回答|答案|回复|题|问题|问)|"
    r"刚才(?:那条|的)?(?:答复|回答|答案|回复)|先前的答复|之前的答复)|"
    r"^(?:退回|返回|重答|重新回答|更正|修改)(?:刚才|上|前|第)")
_CLARIFICATION_FILLER = re.compile(r"^(?:嗯|好呀|好|行|收到|可以)[，, ]*(?:先|暂时)?(?:这样|就这样|等等|不决定)[。！! ]*$")
_CLARIFICATION_NON_ANSWER = re.compile(
    r"(?:^|[。！!，,；;：:\n])\s*(?:(?:我|我只|我只是|暂时|目前|现在|本轮|这轮|这里|都|在)\s*){0,6}"
    r"(?:没(?:有)?(?:决定|确认|想好|确定)|(?:还)?不能(?:决定|确定|确认|回答|定)|不(?:能|方便)?(?:确定|确认|回答)|"
    r"(?:不要|先别|暂不)(?:记录|保存|确定|确认)|(?:等候|等待|等)通知|"
    r"(?:只|仅|只是|仅是)?(?:复述|转述|引用|援引|举例)(?:旧稿|建议|草案|旧方案|以前的说法|他人想法|别人的话)|"
    r"(?:旧|原|先前的|之前的)(?:草案|方案)(?:里|上)?(?:写|是|提到|说)|"
    r"(?:这|那|上述)(?:不(?:是|代表)|并非|不作为)(?:我(?:的|同意的)?(?:答复|回答|决定|承诺|意见)|已定规则|结论))|"
    r"(?:以后|稍后|晚点|回头|等(?:通知|主任|负责人)|再核对)再(?:答复|回答|决定|确认)"
)
_CLARIFICATION_RULE_POINTER = re.compile(
    r"^\s*(?:(?:我|本轮|这次|还是|先|就|直接|继续|统一|请|照样|手续费|费用|收费|计费|按|依|遵照|依照|参照|照|沿用|维持|使用|用)\s*){0,14}"
    r"(?:原来(?:的)?|之前(?:的)?|以前(?:的)?|原有(?:的)?|既有(?:的)?|现行(?:的)?|现有(?:的)?|旧有(?:的)?|旧|老|原)"
    r"(?:费用|收费|计费|业务)?(?:规则|规定|收费表|收费标准|标准|办法|规矩|政策|口径)"
    r"(?:(?:计算|算|收费|计费|办理|执行|做|为准|就行|办|就好|目前|即可|他们也一样)\s*){0,6}[。！! ]*$"
)
_CLARIFICATION_MIXED = re.compile(
    r"(?:[。！!；;，,]|\n)(?:另外|顺便|然后|同时|接着)(?:也|再|一起|请|帮我|麻烦|要|还要|你|我们|开始)*"
    r"(?:新建(?:一个|个)?项目|开工|开发|执行|派发|部署|发版|修改(?:另一|前一|上一个|全部)|回答(?:另一|第二|所有))")
_CLARIFICATION_STOP_WORDS = {
    "是否","还是","哪些","什么","怎么","如何","这些","这个","一项","问题","哪一","需要","请确","确认",
    "现有","现行","规定","需要","要求","应该","当前","可以","只能","以及","分别","一种","哪些","的人","进行",
}


def _clarification_bigrams(text):
    runs = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text.casefold())
    return {part[i:i+2] for part in runs for i in range(len(part)-1)} - _CLARIFICATION_STOP_WORDS


def _clarification_affinity(reply, item, items):
    """Identify a strongly matched question, or avoid an authoritative write."""
    answer = _clarification_bigrams(reply)
    scores = {o["id"]: len(answer & _clarification_bigrams(o["question"])) for o in items}
    current = scores.get(item["id"], 0)
    other = max((v for k, v in scores.items() if k != item["id"]), default=0)
    if other >= current + 2 and (other >= 3 or current == 0):
        return "other"
    return "current" if current >= 2 and current > other else "weak"


def _clarification_pending(row, spec):
    pending = {o["id"]:o for o in spec["open_items"] if o["resolution"] is None
               and (row.get("clarification_scope") != "issue_grounding" or o["blocking"])}
    deferred = [o for o in dict.fromkeys(row.get("clarification_deferred", [])) if o in pending]
    return [v for k, v in pending.items() if k not in deferred] + [pending[k] for k in deferred]


def _clarification_reply_kind(message):
    words = message.strip()
    if (_CLARIFICATION_PAUSE.search(words) or any(_CLARIFICATION_CONTROL.search(part.strip())
            for part in re.split(r"[。！!；;：:\n]", words))):
        return "confirmation_required"
    if (words.endswith(("？", "?")) or re.match(r"^(?:请问|能否|能不能|可不可以|什么叫|什么意思|什么意思啊|你能解释)", words)
            or (CHAT_QUESTION.search(words) and not CHAT_FOLLOWUP_ACTION.search(words))):
        return "question"
    if (_CLARIFICATION_REPLY_NOT_DECISION.fullmatch(words) or _CLARIFICATION_ACK.fullmatch(words)
            or _CLARIFICATION_NON_ANSWER.search(words) or _CLARIFICATION_RULE_POINTER.fullmatch(words)
            or _CLARIFICATION_UNCERTAIN.search(words) or _CLARIFICATION_DELAY.search(words)
            or _CLARIFICATION_FILLER.fullmatch(words) or re.search(r"(?:还是|或是).{0,45}(?:没想好|不确定|待定|再说)", words)):
        return "needs_answer"
    return "answer"


_CLARIFICATION_NO_START_FOOTER = "这条只回答输入方式，先别开始开发。"
# Fail closed for a footer that may be quoted, fenced, embedded, or attributed.
_CLARIFICATION_FOOTER_UNSAFE_FORM = frozenset("“”‘’「」『』《》〈〉\"'`~>［］[]（）()【】\r\n\t？?")
# Exact footer is the only procedural phrase this prototype allows to fall away.
# Conservative veto on workflow language anywhere else in the proposed answer.
_CLARIFICATION_FOOTER_CONTROL_WORDS = (
    "开发", "开工", "动手", "开始", "执行", "实施", "继续", "运行",
    "确认", "批准", "同意", "授权", "保存", "推进", "派发", "部署", "任务", "流程", "立项", "触发", "调度", "发起",
    "编排", "发布", "交付", "新建", "项目", "代码", "做吧", "干活",
    "复述", "转述", "引用", "原话", "据说", "示例", "举例", "样例",
    "示范", "草案", "旧稿", "据他", "他说", "她说", "他们说",
    "不确定", "没决定", "没选", "未决定", "不作数", "不当作", "等通知",
)


def _clarification_business_text(raw):
    """Extract only the explicit no-start footer. This is never an authorization."""
    if not isinstance(raw, str) or not raw.endswith(_CLARIFICATION_NO_START_FOOTER):
        return raw
    candidate = raw.removesuffix(_CLARIFICATION_NO_START_FOOTER)
    if not candidate.endswith("。") or candidate != candidate.strip() or len(raw) > 2000:
        return raw
    if any(c in _CLARIFICATION_FOOTER_UNSAFE_FORM or ord(c) < 32 or c in "\u200b\u200c\u200d\u202e\ufeff" for c in candidate):
        return raw
    if (any(w in candidate for w in _CLARIFICATION_FOOTER_CONTROL_WORDS) or
            re.search(r"启动(?!命令)", candidate) or
            not re.search(r"输入|位置参数|启动命令|命令行|参数", candidate)):
        return raw
    return candidate if _clarification_reply_kind(candidate) == "answer" else raw


def _clarification_requested(markdown):
    text = re.sub(r"(?ms)^[ \t]*([\x60~])\1{2,}[^\n]*\n.*?(?:^[ \t]*\1{3,}[^\n]*|\Z)", "", markdown)
    text = re.sub(r'(?s)“.*?”|「.*?」|『.*?』|《.*?》|".*?"|\x60[^\n\x60]*\x60', "", text)
    text = re.sub(r"(?m)^[ \t]*>[^\n]*", "", text)
    return any(_CLARIFICATION_ONLY.fullmatch(clause.strip().removeprefix("- ").strip())
               for clause in re.split(r"[。！!？?；;，,\n]", text)
               if not clause.lstrip().startswith((">", '"', "“", "「", "《")))

def options(body, previous=None):
    result = dict(gates=[], group_count=0, prompts=[], parallel=0, race_parallel=DEFAULT_RACE_PARALLEL,
                  engine="auto", max_calls=160, max_seconds=14400, studio=False, quota_fallback=None,
                  guidance="", directory="", delivery_directory="", repository_intent=None, ui_preview="auto", skill_network=False,
                  mode="auto", discussion_mode="classic", research_mode="local", task_models=None,
                  discussion_rounds=3, discussion_pause=False, delivery_strategy="full", goal_only=False,
                  auto_iterations=0, feedback_seconds=90)
    if previous:
        result.update(previous)
    if not isinstance(body, dict):
        raise InvalidReference("流程设置格式无效。")
    for field in result:
        if field in body:
            result[field] = body[field]
    if result["task_models"] is not None:
        from .outcome.task_models import validate
        result["task_models"] = validate(result["task_models"])
    if result["research_mode"] not in ("local", "read", "acquire"):
        raise InvalidReference("请选择本轮公开资料与资源使用范围。")
    if type(result["skill_network"]) is not bool:
        raise InvalidReference("请确认是否允许检索公开技能目录。")
    if result["ui_preview"] not in ("adaptive", "auto", "on", "off", "concept", "art", "skills"):
        raise InvalidReference("请选择界面试用方式。")
    if result["engine"] not in ("auto","classic","outcome"):
        raise InvalidReference("请选择可用的编排策略")
    for k in ("max_calls","max_seconds"):
        if type(result[k]) is not int or not 0 < result[k] <= 2147483647:
            raise InvalidReference("运行预算需要填写正整数")
    gates = result["gates"]
    if not isinstance(gates, list) or any(not isinstance(x, str) or x not in GATES for x in gates):
        raise InvalidReference("确认点无效。")
    result["gates"] = list(dict.fromkeys(gates))
    count = result["group_count"]
    if type(count) is not int or count < 0 or count == 1:
        raise InvalidReference("可留空由主理人决定。需要小组互评时请安排至少两组。")
    if count > result["max_calls"] and (previous is None or count != previous.get("group_count")):
        raise InvalidReference("讨论组数超过本轮调用预算，请调整组数或预算。")
    parallel = result["parallel"]
    if type(parallel) is not int or not 0 <= parallel <= MAX_DEVELOPMENT_PARALLEL:
        raise InvalidReference(f"开发并发数应为自动，或 1 到 {MAX_DEVELOPMENT_PARALLEL}。")
    race_parallel = result["race_parallel"]
    if type(race_parallel) is not int or not 1 <= race_parallel <= 5:
        raise InvalidReference("出案并发数应为 1 到 5。")
    prompts = result["prompts"]
    if (not isinstance(prompts, list) or any(not isinstance(p, str) for p in prompts)
            or sum(len(p.encode("utf8")) for p in prompts) > MAX_INPUT_BYTES):
        raise InvalidReference("请提供各组提示词，合计不超过本轮消息大小上限。")
    if not isinstance(result["guidance"], str) or len(result["guidance"].encode("utf8")) > MAX_INPUT_BYTES:
        raise InvalidReference("流程偏好应为文本，大小不超过本轮消息上限。")
    if any(not isinstance(result[k], str) for k in ("directory", "delivery_directory", "mode")):
        raise InvalidReference("请选择产物目录和执行模式。")
    if result["repository_intent"] not in (None, "new", "existing"):
        raise InvalidReference("请选择仓库绑定方式。")
    if result["mode"] not in ("auto", "mock", "real"):
        raise InvalidReference("代码执行模式无效。")
    if result["delivery_strategy"] not in ("full","minimum"):
        raise InvalidReference("交付策略无效。")
    if result["discussion_mode"] not in ("classic", "poker"):
        raise InvalidReference("讨论模式无效。")
    if type(result["discussion_rounds"]) is not int or not 1 <= result["discussion_rounds"] <= MAX_ROUNDS:
        raise InvalidReference(f"讨论轮数须介于 1 和 {MAX_ROUNDS}。")
    for field, minimum, maximum in (("auto_iterations",0,5),("feedback_seconds",10,600)):
        if type(result[field]) is not int or not minimum <= result[field] <= maximum:
            raise InvalidReference(f"{field} 须介于 {minimum} 和 {maximum}。")
    if result["quota_fallback"] is not None:
        from .outcome.executors import fallback_policy
        result["quota_fallback"] = fallback_policy(result["quota_fallback"])
    if type(result["studio"]) is not bool:
        raise InvalidReference("文档工作区设置须为布尔值。")
    if type(result["goal_only"]) is not bool:
        raise InvalidReference("目标卡设置须为布尔值。")
    if type(result["discussion_pause"]) is not bool:
        raise InvalidReference("讨论暂停设置须为布尔值。")
    return result


def markdown_for(text):
    text = text.strip()
    if not text:
        raise InvalidReference("请先告诉主理人要做什么。")
    # A lone Markdown heading is also a valid request in the conversation.
    if not any(line.strip() and not re.match(r"^\s*#+(?:\s|$)", line) for line in text.splitlines()):
        title = re.sub(r"^\s*#+\s*", "", text.splitlines()[0]).strip()
        return f"# 项目需求\n\n- {title}" if title else text
    return text


def _group_label(index):
    value = ""
    while index:
        index, offset = divmod(index - 1, 26)
        value = chr(65 + offset) + value
    return value


def group_profiles(requirement, settings, agent):
    forced = settings["group_count"]
    if agent:
        from .outcome.dialog import discussion_groups
        value = agent("steward_groups", dict(requirement=requirement, count=forced or None,
                                             guidance=settings["guidance"], budget=settings["max_calls"]))
        try:
            profiles = discussion_groups(value, forced)
        except ValueError as exc:
            raise AgentError(str(exc)) from exc
    else:
        pool = [("最小交付", default_group_prompts()["A"]),
                ("用户体验与异常", default_group_prompts()["B"]),
                ("工程成本与扩展", "优先降低依赖和交付成本，说明性能、数据和可维护性取舍。"),
                ("可测试性", "围绕边界条件和可复现的验收步骤给出独立方案。"),
                ("运营与可访问性", "围绕运行维护、错误提示和可访问性给出独立方案。")]
        count = forced or (3 if len(requirement["items"]) > 4 else 2)
        profiles = [dict(focus=focus, prompt=prompt) for focus, prompt in pool[:count]]
        size = sum(len(group["prompt"].encode("utf8")) for group in profiles)
        for n in range(len(profiles), count):
            item = requirement["items"][n % len(requirement["items"])]
            prompt = f"独立核对需求 {item['id']} 的使用前提和验收。"
            size += len(prompt.encode("utf8"))
            if size > MAX_INPUT_BYTES:
                raise InvalidReference("本地模拟讨论超出单次可处理的材料大小，请减少分组。")
            profiles.append(dict(focus=f"用户场景 {n+1}", prompt=prompt))
    for idx, group in enumerate(profiles):
        group["id"] = _group_label(idx + 1)
        override = settings["prompts"][idx].strip() if idx < len(settings["prompts"]) else ""
        group["prompt"] = override or group["prompt"]
    return profiles


def decisions_for(requirement, spec, agent, guidance="", *, issue_evidence=None):
    pending = [item for item in spec["open_items"] if item["resolution"] is None]
    if not pending:
        return {}
    if agent and issue_evidence is not None:
        candidates = {key:[opt for opt in options if not _cancellation_suggestion(requirement,opt)]
                      for key,options in issue_evidence.items()}
        scoped = [item for item in pending if candidates.get(item["id"])]
        if not scoped:
            return {}
        context = dict(requirements=requirement["items"], current_decisions=spec["decisions"],
                       issues=scoped, issue_evidence={i["id"]:candidates[i["id"]] for i in scoped},
                       guidance=guidance)
        for _ in range(2):
            result = read_issue_choices(agent("steward_decisions",context),scoped,candidates)
            if result is not None:
                return result
            context["validation"] = "每个给定编号仅返回一次；没有可直接回答原问题的候选时返回 needs_user。"
        return {}
    if agent:
        context = dict(requirements=requirement["items"], current_decisions=spec["decisions"],
                       issues=pending, guidance=guidance)
        if project_profile(requirement) == "desktop" and not profile_support_issue(requirement):
            context["desktop_runtime"] = "未指定框架时使用内置 Tkinter 桌面运行、验证及打包流程。"
        deferred = []
        for _ in range(2):
            result = agent("steward_decisions", context)
            rows = result.get("decisions") if isinstance(result, dict) else None
            ids = {item["id"] for item in pending}
            if (isinstance(rows, list) and len(rows) == len(ids)
                    and all(isinstance(r, dict) and isinstance(r.get("id"), str)
                            and (r.get("status") == "needs_user" or (isinstance(r.get("choice"), str) and r["choice"].strip()))
                            and isinstance(r.get("reason"), str) and r["reason"].strip() for r in rows)
                    and {r["id"] for r in rows} == ids):
                deferred = [r["id"] for r in rows if r.get("status")!="needs_user" and unresolved_rule(r["choice"])]
                if not deferred:
                    return {r["id"]:dict(choice=r["choice"].strip()[:1000],reason=r["reason"].strip()[:500])
                            for r in rows if r.get("status")!="needs_user"}
                context["validation"] = ("下列议题仍是确认后再做等占位，请给出可执行的具体业务选择。"
                                         "不得假称用户已答复：" + "、".join(deferred))
                continue
            context["validation"] = "请严格返回每一个问题的原编号，而且每个问题只能有一条具体决定。"
        if deferred:
            raise InvalidState("这些议题仍无具体业务决定，请先澄清再继续：" + "、".join(deferred),
                               failure_code="SPEC_UNRESOLVED_DECISIONS", open_item_ids=deferred)
        raise AgentError("主理人未能为每个待决问题生成有效决定，未发布不完整规格。")
    from .workspace_experience import steward_question
    result = {}
    for item in pending:
        suggestion = steward_question(item["id"], item, [], requirement)
        original = item["question"]
        candidate = next((choice["value"] for choice in suggestion["options"]
                          if not re.search(r"自动取消|自动删除|公开隐私", choice["value"])), "")
        default = (suggestion["default"] or
                   ("保留已存在的预约，不允许对停用设备新增预约。"
                    if "自动取消" in original and "预约" in original else "") or candidate or
                   "按原需求的明确行为实现首版；尚未明确的扩展功能默认关闭，参数保留为本地可配置。")
        if suggestion["note"]:
            default += " " + suggestion["note"]
        result[item["id"]] = dict(choice=default, reason="离线模拟按最小范围和可撤销默认值处理。")
    return result


def sync_revised_resolutions(spec, decisions):
    """Keep resolved issues attached to the decisions revised by the steward."""
    revised = {decision["id"]: decision for decision in decisions}
    items = deepcopy(spec["open_items"])
    for item in items:
        if item["resolution"] is None:
            continue
        linked = item.get("decision_id")
        if not linked:
            # Early snapshots stored only the answer. Recover the link only
            # when the previous choice and requirement coverage identify it.
            candidates = [decision["id"] for decision in spec["decisions"]
                          if decision["choice"].strip() == item["resolution"].strip()
                          and set(item["affected_requirement_ids"]) <= set(decision["requirement_ids"])]
            if len(candidates) != 1:
                continue
            linked = candidates[0]
        if linked in revised:
            item.update(decision_id=linked, resolution=revised[linked]["choice"])
    return items


def resolve_spec(review, agent, guidance="", *, issue_evidence=None):
    spec = review["specification"]
    resolutions = decisions_for(review["requirement"], spec, agent, guidance, issue_evidence=issue_evidence)
    decisions, items = deepcopy(spec["decisions"]), deepcopy(spec["open_items"])
    occupied = {decision["id"] for decision in decisions}
    groups = [draft["id"] for draft in review["drafts"]]
    for item in items:
        if item["id"] not in resolutions:
            continue
        resolution = resolutions[item["id"]]
        n = next(i for i in range(1, len(occupied)+2) if f"DEC-{i:02d}" not in occupied)
        id_ = f"DEC-{n:02d}"
        occupied.add(id_)
        refs = item["affected_requirement_ids"]
        sources = list(dict.fromkeys(o["draft_id"] for o in item.get("options", [])))
        if not sources:
            sources = [draft["id"] for draft in review["drafts"]
                       if any(set(refs).intersection(c["requirement_ids"]) for c in draft["claims"])]
        decisions.append(dict(id=id_, scope="主理决定 · " + item["question"][:100], **resolution,
                              requirement_ids=refs, draft_ids=sources or groups))
        item.update(resolution=resolution["choice"], decision_id=id_)
    return dict(markdown=spec["markdown"], decisions=decisions, open_items=items,
                expected_version=spec["version"],
                notes_markdown=(spec.get("notes_markdown", "") + "\n\n主理人代为处理本轮未决选择；每项决定保留来源和理由。").strip())


def _plan_delivery_conflict(profile_requirement, specification, tasks, *, assets=(), require_file_browser=False):
    return (static_plan_conflict(profile_requirement, tasks, assets=assets, require_file_browser=require_file_browser)
            or (cli_plan_conflict(specification, tasks) if project_profile(profile_requirement) == "cli" else ""))


def _needs_file_browser(assets, agent, *, real):
    return (assets[:1] == ("index.html",) and real and os.name == "nt"
            and getattr(agent, "execution_backend", "") in ("codebuddy", "codex"))


class StewardPipeline:
    def __init__(self, workspace, agent, review_lock, output_root=None, *, clarification_judge=None):
        self.workspace = workspace
        self.db = workspace.database
        self.agent = agent
        self.review_lock = review_lock
        self.clarification_judge = clarification_judge
        self.clarification_model_lock = Lock()
        self.text_draft_orderer = None
        self.text_draft_inflight = set()
        self.clarification_model_inflight = set()
        self.discussions = DiscussionWorkflow(self)
        self.output_root = Path(output_root).resolve() if output_root else None
        self.worker_lock = Lock()
        self.threads = set()
        self.workflow_graph = build_workflow_graph((*STAGES, "pause"), self._graph_stage, self._advance_stage)
        self.db.db.execute("CREATE TABLE IF NOT EXISTS steward_jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        with self.db.tx():
            for record in self._all():
                if record["status"] in RUNNING:
                    if (record.get("execution_policy")=="outcome-v1" and record["status"]=="running"
                            and record["stage"] in ("plan","start","develop","delivery")
                            and not record.get("manual_debug")):
                        record["recover_after_restart"]=True
                    record.update(status="paused", activity="服务重启，等待从上次检查点继续。")
                    if record["run_id"]:
                        run = self.db.snapshot(record["run_id"])
                        if run["state"] == "active" and run["dispatch"] == "active":
                            self.db.set_dispatch(run["id"], True, origin="system")
                        elif run["state"] == "active":
                            record.pop("recover_after_restart",None)
                    for route in record.get("race_progress", {}).values():
                        if route["status"] == "running":
                            route.update(status="queued", step="服务重启，等待继续出案。")
                    self._save(record)
        for record in self._all():
            if record["status"] == "completed" and record.get("next_iteration_at"):
                self._schedule_iteration(record)

    def _schedule_iteration(self, row):
        deadline = row["next_iteration_at"]
        timer = Timer(max(0, deadline-time()), self._suggest_iteration, args=(row["id"], deadline))
        timer.daemon = True
        timer.start()

    def _suggest_iteration(self, key, deadline):
        with self.db._lock:
            row = self._read(key)
            if row["status"] != "completed" or row.get("next_iteration_at") != deadline:
                return
            scope = row.get("delivery_scope") or {}
            coordination = self.db.arbitration.read(row["run_id"])
        backlog = [*scope.get("backlog", []),
                   *(item["decision"]["reason"] for item in coordination["issues"]
                     if (item.get("decision") or {}).get("outcome") == "defer")]
        agent = self.agent()
        goal = backlog[0] if backlog else None
        try:
            if agent:
                with observe_requests(self.db, key, "steward"):
                    result = agent("next_iteration", {"requirements":row["markdown"], "delivered":scope,
                        "backlog":backlog, "last_goal":(row.get("spec_return") or {}).get("reason")})
                if isinstance(result, dict) and isinstance(result.get("goal"),str) and result["goal"].strip():
                    goal = result["goal"].strip()[:1500]
                elif isinstance(result,dict) and result.get("finished") is True:
                    goal = None
            if goal:
                self._begin_project_revision(key,goal,deadline=deadline)
                return
        except (DomainError, PreviewError, AgentError, ValueError, OSError) as error:
            with self.db.tx():
                current = self._read(key)
                if current.get("next_iteration_at") == deadline:
                    self._message(key,"steward",f"上一轮已交付。下一轮建议未能生成：{str(error)[:300]}")
        with self.db.tx():
            current = self._read(key)
            if current.get("next_iteration_at") == deadline:
                self._update(key,next_iteration_at=None)

    def _all(self):
        return [json.loads(row["payload"]) for row in self.db.db.execute("SELECT payload FROM steward_jobs ORDER BY rowid DESC")]

    def _read(self, key):
        row = self.db.db.execute("SELECT payload FROM steward_jobs WHERE id=?", (key,)).fetchone()
        if row is None:
            raise NotFound("找不到这次主理流程。")
        return json.loads(row["payload"])

    def _save(self, record):
        from .studio.timeline import compact
        compact(self.db.db, record)
        self.db.db.execute("INSERT INTO steward_jobs VALUES (?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                           (record["id"], json.dumps(record, ensure_ascii=False)))

    def _update(self, key, **fields):
        with self.db.tx():
            data = self._read(key)
            if fields.get("delivery", data.get("delivery")) is None and data.get("delivery"):
                self.workspace.delivery.remember_release(data["project_id"], data["run_id"], data["delivery"])
            feedback = fields.get("spec_return")
            if feedback:
                history = data.setdefault("spec_handoffs", [])
                previous = data.get("spec_return")
                if previous and not previous.get("handoff_id"):
                    previous = {**previous, "handoff_id": uuid4().hex}
                    history.append(previous)
                    if "handoff_id" not in feedback:
                        feedback = {**feedback, "handoff_id": previous["handoff_id"]}
                if not feedback.get("handoff_id"):
                    feedback = {**feedback, "handoff_id": uuid4().hex, "created_at": time()}
                if history and history[-1]["handoff_id"] == feedback["handoff_id"]:
                    history[-1] = feedback
                else:
                    history.append(feedback)
                data["spec_handoffs"] = history[-50:]
                fields["spec_return"] = feedback
            data.update(fields)
            self._save(data)
            return data

    def _event(self, key, title, info=None, timeout=0):
        with self.db.tx():
            data = self._read(key)
            now = time()
            changes = dict(time=now, title=title, stage=data["stage"])
            if info:
                changes["detail"] = info
            data["events"].append(changes)
            data.update(activity=title, activity_at=now, timeout=timeout)
            self._save(data)

    def _message(self, key, role, text, *, topic=None):
        with self.db.tx():
            data = self._read(key)
            entry = dict(role=role, text=text, time=time())
            if topic:
                entry["topic"] = topic
            data["messages"].append(entry)
            self._save(data)

    def public(self, key):
        with self.db._lock:
            record = self._read(key)
            output = {k: record[k] for k in ("id", "markdown", "phase", "stage", "status", "error", "activity",
                      "activity_at", "timeout", "events", "messages", "settings", "gate",
                      "project_id", "run_id", "summary", "target", "delivery")}
            output["execution_backend"] = getattr(self.agent(), "execution_backend", "api")
            output["execution_policy"] = record.get("execution_policy","classic")
            output["bound_provider"] = record.get("outcome_provider")
            if record["settings"].get("studio") and not record.get("run_id"):
                from .studio import before_run
                conflict = before_run.mismatch(record, self.agent())
                if conflict:
                    output["executor_conflict"] = conflict
                previous = before_run.can_reopen(self, record)
                if previous:
                    output["return_visual"] = previous
            refs = (record.get("confirmed_versions") or {}).get("spec") or record.get("prior_visual_confirmation") or {}
            if (refs.get("documents") or {}).get("interface"):
                output["interface_revision"] = refs["documents"]["interface"]
            if record.get("design") and record["stage"]=="confirm":
                from .studio.visual_chat import overview
                from .studio.before_run import discussion_client
                output["visual_chat"] = overview(record, discussion_client(self, record))
                if record.get("gate") == "design":
                    from .studio.visual_history import missing
                    output["visual_chat"]["unlisted"] = len(missing(self.db.db, record))
            if record.get("deliberations"):
                output["deliberations"] = list(record["deliberations"].values())
            if output["execution_policy"]=="outcome-v1":
                from .outcome import interventions, sourcing

                output["source_summary"] = sourcing.summary(self.db, record)
                output["can_route_models"] = record.get("outcome_provider") == "codex" and not record.get("switched_executor")

                output["individual_models"] = sum(
                    c.get("tier") == "custom" and c.get("run") == record.get("run_id")
                    for c in (record.get("task_choices") or {}).values()
                )
                output["operator_activity"] = interventions.report(
                    self.db.db, key, record.get("run_id"),
                    detail=record["status"] in ("failed", "completed", "paused", "cancelled"))
                info = self.db.board.info(record["run_id"]) if record["run_id"] else None
                if info:
                    from .studio.decisions import summary
                    output["decisions_waiting"] = summary(self.db, record["run_id"])
                    output["decision_wait"] = bool(record.get("decision_wait") and output["decisions_waiting"])
                output["resource_usage"] = (
                    {name:info[name] for name in ("calls","seconds","max_calls","max_seconds")} if info else
                    dict(calls=record.get("planning_calls",0),
                         seconds=record.get("planning_seconds",0)+self.db.board.clock.elapsed(("plan",key)),
                         max_calls=record["settings"]["max_calls"],max_seconds=record["settings"]["max_seconds"]))
            if record.get("revision_base_commit"):
                output["iteration_base"] = {"commit":record["revision_base_commit"],
                                            "run_id":record.get("revision_base_run")}
                if (record.get("source_update") or {}).get("commit") == record["revision_base_commit"]:
                    output["iteration_base"]["source_update"] = record["source_update"]
            output["settings"].setdefault("race_parallel", DEFAULT_RACE_PARALLEL)
            output["settings"].setdefault("discussion_mode", "classic")
            output["settings"].setdefault("discussion_rounds", 3)
            output["settings"].setdefault("discussion_pause", False)
            output["settings"].setdefault("delivery_directory", "")
            output["settings"].setdefault("repository_intent", None)
            review = self.workspace.reviews.projects.get(record["project_id"])
            other_flow = record["status"] in ("completed","cancelled") and any(
                job["id"] != key and job["project_id"] == record["project_id"]
                and job["status"] not in ("completed","cancelled") for job in self._all())
            if review and not other_flow and record["status"] in ("failed","paused","completed","gate","cancelled"):
                latest = (review["versions"] or [{}])[-1]
                output["restart"] = {"run_id":record["run_id"],"stage":record["stage"],"status":record["status"],
                                     "spec_version":latest.get("version"),"can_replan":latest.get("status") == "confirmed"}

            if record.get("clarification_hold") and review and record["stage"] == "confirm":
                spec = review["versions"][-1]
                waiting = [dict(id=item["id"], question=item["question"]) for item in _clarification_pending(record, spec)]
                awaiting = waiting[0]["id"] if waiting else None
                draft = record.get("clarification_pending_answer")
                decisions = {d["id"]: d for d in spec["decisions"]}
                items = []
                for item in spec["open_items"]:
                    if record.get("clarification_scope")=="issue_grounding" and not item["blocking"]:
                        continue
                    decision = decisions.get(item.get("decision_id"))
                    answered = item["resolution"] is not None
                    items.append(dict(id=item["id"], question=item["question"], answer=item["resolution"],
                                      status="answered" if answered else "pending",
                                      decision_id=item.get("decision_id"),
                                      editable=bool(decision and answered and
                                                    decision["reason"] == _CLARIFICATION_HUMAN_SOURCE)))
                output["clarification"] = dict(questions=waiting, ready=not waiting and not draft, active_question_id=awaiting,
                                               items=items,
                                               pending_answer=({**{k:draft[k] for k in ("id", "issue_id", "text")},
                                                                "compatible": draft.get("origin") == (
                                                                    "project" if self.clarification_judge is not None else "manual")}
                                                               if draft else None),
                                               interpretation="project" if self.clarification_judge else "manual",
                                               last_exchange=record.get("clarification_exchange"))
                if record.get("intake_stage") == "pending":
                    output["clarification"].update(pre_groups=True)
                if record.get("clarification_scope") == TEXT_ONLY:
                    generated = self._current_text_draft(record, spec)
                    output["clarification"].update(scope=TEXT_ONLY,
                        text_draft=generated["text"] if generated else spec.get("markdown", ""),
                        text_draft_id=generated["id"] if generated else None,
                        text_draft_status=generated["status"] if generated else "summary",
                        text_draft_uses_project_model = self.text_draft_orderer is not None,
                        text_draft_accepted=record.get("text_draft_accepted_version") == spec["version"])
            amendment = self._amendment_view(record)
            if amendment:
                output["plan_amendment"] = amendment
            if record["status"] == "gate":
                output["confirmation"] = self._confirmation_ref(record, record["gate"])
            if record.get("boundary") or record.get("boundary_answers"):
                output.update(boundary=record.get("boundary"),boundary_answers=record.get("boundary_answers",[]))
            discussion = self.discussions.view(record)
            if discussion is not None:
                output["discussion"] = discussion
            feedback = record.get("spec_return")
            keys = ("handoff_id", "created_at", "reason", "spec_id", "source_version", "version",
                    "pending", "question", "revised_version", "confirmed_version", "changes", "kind",
                    "source_plan", "source_run", "result_plan")
            if feedback:
                output["spec_return"] = {k: feedback[k] for k in keys if k in feedback}
                history = record.get("spec_handoffs") or [feedback]
                output["spec_handoffs"] = [
                    {k: entry[k] for k in keys if k in entry} for entry in history
                ]
            output["next_iteration_at"] = record.get("next_iteration_at")
            output["failure"] = record.get("failure")
            output["delivery_scope"] = record.get("delivery_scope")
            output["proposal_room"] = self.discussions.room(record)
            progress = record.get("race_progress", {})
            output["groups"] = []
            for group in record["groups"]:
                id_ = group["id"]
                finished = id_ in record["drafts"]
                baseline = {"status":"done" if finished else "queued", "step":"已提交" if finished else "待派发"}
                live = progress.get(id_, {}) if not finished else {}
                output["groups"].append(dict(id=id_, focus=group["focus"], prompt=group["prompt"],
                                             finished=finished, **(baseline | live)))
            if record["project_id"]:
                output["target"] = self.workspace.delivery.target(record["project_id"])
                output["runs"] = []
                for entry in self.db.db.execute(
                        "SELECT r.id, r.plan_id, r.plan_version, r.state, e.payload FROM runs r"
                        " LEFT JOIN events e ON e.run_id=r.id AND e.type='run.started'"
                        " WHERE r.project_id=? ORDER BY r.rowid DESC", (record["project_id"],)):
                    run = dict(entry)
                    start = json.loads(run.pop("payload") or "{}")
                    run["product_version"] = start.get("product_version")
                    run["parent_run"] = (run["product_version"] or {}).get("parent") or (
                        start.get("revision_source") or {}).get("run_id")
                    output["runs"].append(run)
                output["releases"] = self.workspace.delivery.releases(record["project_id"])
                current_delivery = record.get("delivery")
                if current_delivery and current_delivery.get("release_id") and not output["releases"]:
                    output["releases"] = [current_delivery]
            if record["run_id"]:
                if record["status"]=="failed" and record["stage"] == "develop":
                    evidence = self._evidence(record)
                    # A failed executor self-check is newer than the worker error
                    # that triggered the switch. Keep its actionable diagnosis visible.
                    capability_error = (record.get("failure") or {}).get("category") == "capability"
                    if evidence and evidence[0]["reason"] and not (capability_error and record.get("error")):
                        item = evidence[0]
                        output["error"] = f"{item['task']}：{item['reason']}"
                run = self.workspace.run(record["project_id"], record["run_id"])
                tasks = list(run["tasks"].values())
                plan = self.db.get_plan(record["project_id"], run["plan_ref"]["id"], run["plan_ref"]["version"])
                if record["status"] == "failed" and record["stage"] == "develop" and run["state"] == "active":
                    failed = [task["task_id"] for task in tasks if task["state"] == "failed"]
                    desktop = self._requires_desktop_replan(record, plan["plan"])
                    failure_code = (record.get("failure") or {}).get("failure_code")
                    if failure_code == "WINDOWS_BUILD_FAILED":
                        verification_ids = {task["id"] for task in plan["plan"]["tasks"]
                                            if task["phase"] == "verification"}
                        failed.extend(task["task_id"] for task in tasks
                                      if task["state"] == "review" and task["task_id"] in verification_ids)
                    if desktop or failed or failure_code == "ARBITRATION_REQUIRED":
                        output["execution_recovery"] = {
                            "kind": "desktop_replan" if desktop else "workbench_fault"
                                    if failure_code == "WORKBENCH_EXECUTION_FAULT" else "task_repair",
                            "run_id": run["id"], "task_ids": failed,
                        }
                if record["stage"] == "develop" and record["status"] in ("running", "gate"):
                    verification = {task["id"] for task in plan["plan"]["tasks"] if task["phase"] == "verification"}
                    waiting = next((task["task_id"] for task in tasks if task["state"] == "review"
                                    and task["task_id"] in verification and plan["plan"]["base_commit"]), None)
                    if waiting and (run["mode"] == "manual" or record["status"] == "gate"
                                    or record.get("manual_verification") == waiting):
                        output["waiting_for_verification"] = waiting
                    elif run["mode"] == "manual" and any(task["state"] == "ready" for task in tasks):
                        output["waiting_for_dispatch"] = True
                # A plan without all task estimates has no schedule, but still has a readable run.
                pending = [s for s in (plan["schedule"] or ()) if run["tasks"][s["task_id"]]["state"] != "done"]
                planned = (max(p["early_finish_seconds"] for p in pending)-min(p["early_start_seconds"] for p in pending)) if pending else None
                output["execution"] = dict(done=sum(t["state"] == "done" for t in tasks), total=len(tasks),
                    running=[dict(id=t["task_id"], step=(t.get("activity") or [{"label":"执行任务"}])[-1]["label"])
                             for t in tasks if t["state"] == "running"],
                    estimated_seconds=planned if run["dispatch"] == "active" and any(t["state"] == "running" for t in tasks) else None)
                calls = {r["stage"]: r["count"] for r in self.db.db.execute(
                    "SELECT stage, COUNT(*) AS count FROM model_requests WHERE scope IN (?,?) GROUP BY stage",
                    (key, run["id"]))}
                rejected = self.db.db.execute(
                    "SELECT COUNT(*) FROM review_records WHERE run_id=? AND decision='reject'", (run["id"],)).fetchone()[0]
                titles = {item["id"]:item["title"] for item in plan["plan"]["tasks"]}
                output["execution"]["nodes"] = [
                    dict(id=t["task_id"],title=titles.get(t["task_id"]), state=t["state"],
                         attempts=len(t["attempts"]), step=(t.get("activity") or [{}])[-1].get("label",""))
                    for t in tasks]
                output["execution"]["metrics"] = dict(model_http_requests=sum(calls.values()), by_stage=calls,
                    task_attempts=sum(len(t["attempts"]) for t in tasks), review_returns=rejected,
                    first_attempt_approved=sum(t["state"] == "done" and len(t["attempts"]) == 1 for t in tasks),
                    partial=not record.get("metrics_enabled", False))
            return output

    def list(self):
        with self.db._lock:
            return [dict(id=row["id"], title=row["title"], status=row["status"], created=row["created"],
                         project_id=row.get("project_id"), discussion_mode=row["settings"].get("discussion_mode", "classic"),
                         execution_mode=(row.get("summary") or {}).get("mode"))
                    for row in self._all()][:25]

    def start(self, markdown, settings, project_id=None, *, phase=1, prior_messages=None, source_project_id=None,
              defer_revision=False):
        config = options(settings or {})
        native = getattr(self.workspace.dispatch.worker, "native_cli", None)
        use_outcome = (config["mode"]!="mock" and config["engine"]!="classic"
                       and native is not None and callable(getattr(native,"run",None)))
        if config["engine"]=="outcome" and not use_outcome:
            raise InvalidState("自主编排需要项目执行器。请检查服务实际绑定的 CLI。")
        if use_outcome and "spec" not in config["gates"]:
            config["gates"].append("spec")
        if not project_id and "discussion_mode" not in (settings or {}):
            config["discussion_mode"] = "poker"
        source = None
        if source_project_id is not None:
            if not isinstance(source_project_id, str) or not source_project_id or project_id is not None or markdown is not None:
                raise InvalidReference("请只选择一个已有草案的项目作为讨论来源。")
            with self.review_lock:
                source = self.workspace.reviews.snapshot(self.workspace.reviews.get(source_project_id))
            if len(source["drafts"]) < 2:
                raise InvalidState("至少需要两组已提交的草案才能开始讨论。")
            config["discussion_mode"] = "poker"
            markdown = source["requirement"]["markdown"]
            stage = "evaluate"
        elif project_id:
            with self.review_lock, self.db._lock:
                project = self.workspace.project(project_id)
                if project["run"] and project["run"]["state"] == "active":
                    raise InvalidState("请先暂停并结束旧的手动运行，或把需求作为新一轮交给主理人。")
                review = project["review"]
                markdown = review["requirement"]["markdown"]
                spec = review["specification"]
                if spec and spec["status"] == "confirmed" and any(i["blocking"] and i["resolution"] is None for i in spec["open_items"]):
                    raise InvalidState("这份旧规格已确认且有待决项，请作为新一轮交给主理人。")
                stage = "plan" if spec and spec["status"] == "confirmed" else "decisions" if spec else "merge" if review["evaluations"] else "evaluate"
        else:
            if not isinstance(markdown, str) or not markdown.strip() or len(markdown.encode("utf-8")) > MAX_INPUT_BYTES:
                raise InvalidReference("请提供需求正文（最多 1 MB（UTF-8））。")
            markdown = markdown_for(markdown)
            stage = "goal" if config["goal_only"] else "groups"

        if project_id and self.workspace.reviews.get(project_id).get("clarification_job"):
            raise InvalidState("这个需求仍等待原对话答复，请回到原主理人对话。")
        if source_project_id and self.workspace.reviews.get(source_project_id).get("clarification_job"):
            raise InvalidState("原需求仍等待澄清，不能绕过原对话创建开发流程。")
        clarification_scope = classify_process_cue(markdown) if project_id is None and source is None else None
        clarification_hold = clarification_scope in (ASK_FIRST, TEXT_ONLY) or (project_id is None and _clarification_requested(markdown))
        if clarification_hold:
            stage = "intake" if clarification_scope == ASK_FIRST else "groups"
            config["goal_only"] = False
        id_ = uuid4().hex
        requirement = source["requirement"] if source else build_snapshot(markdown, "REQ-" + id_[:8], 1)
        now = time()
        review_guard = self.review_lock if source else nullcontext()
        with review_guard, self.db.tx():
            if source:
                project_id = self.workspace.reviews.create(dict(requirement=requirement, drafts=source["drafts"]))["id"]
            if project_id and any(job["project_id"] == project_id and job["status"] not in ("completed","cancelled")
                                  for job in self._all()):
                raise InvalidState("这份方案已有主理流程，可在主理人对话中继续。")
            drafts = {draft["id"]:draft for draft in source["drafts"]} if source else {}
            groups = [dict(id=draft["id"], focus=draft["title"], prompt="") for draft in drafts.values()]
            self._save(dict(id=id_, title=requirement["items"][0]["title"], markdown=markdown, phase=phase, created=now,
                            stage=stage, status="running", error=None,
                            activity="已载入小组草案" if source else "收到需求", activity_at=now, timeout=0,
                            metrics_enabled=True,
                            events=[], messages=prior_messages or [dict(role="user", text=markdown, time=now)],
                            settings=config, gate=None, accepted=[], project_id=project_id, run_id=None,
                            execution_policy="outcome-v1" if use_outcome else "classic",
                            outcome_provider=native.execution_backend if use_outcome else None,
                            clarification_hold=clarification_hold, clarification_scope=clarification_scope,
                            intake_stage="pending" if stage == "intake" else None, summary=None, target=None, delivery=None, groups=groups, drafts=drafts, resolutions={}, retries={}))
        if defer_revision:
            self._update(id_,status="paused")
            return self.public(id_)
        self._message(id_, "steward", "已载入原项目的小组草案。我会从评审开始，讨论结果会保存在新项目中。"
                      if source else "收到。本轮只在这里整理文字草案，不编排也不开发软件。"
                      if clarification_scope == TEXT_ONLY else "收到。我会先整理要问的问题。答完并确认前不会编排或开发。"
                      if clarification_hold else "收到。我会按所选流程推进，并在这里更新进度。")
        if config["discussion_mode"] == "poker" and project_id and stage == "decisions":
            with self.review_lock:
                self.discussions.initialize(id_, review, self.agent())
        self._spawn(id_)
        return self.public(id_)

    def _spawn(self, id_):
        with self.worker_lock:
            if id_ in self.threads:
                return
            self.threads.add(id_)
            Thread(target=self._background, args=(id_,), daemon=True).start()

    def _background(self, key):
        try:
            with observe_requests(self.db, key, "steward"):
                self._advance(key)
        except (DomainError, PreviewError, AgentError, ValueError, OSError) as err:
            with self.db._lock:
                record = self._read(key)
            if record["status"] != "running":
                return
            message = getattr(err, "message", str(err))
            if record.get("execution_policy")=="outcome-v1":
                from .outcome.recovery import stage_failure
                return stage_failure(self,record,err)
            if isinstance(err, AgentError) and "your workspace is out of credits" in message.lower():
                self._pause_run(record)
                notice = "执行器工作区额度已用完。请工作区管理员补充额度后，从当前检查点继续。已保留本轮进度。"
                self._update(key, status="failed", error=notice, timeout=0,
                             failure={"failure_code":"PROVIDER_CREDITS_EXHAUSTED"})
                self._event(key, "额度用完，已停止重复请求", message[:700])
                self._message(key, "steward", notice)
                return
            if isinstance(err, AgentError) and not isinstance(err, AgentConfigurationError) and record["stage"] not in ("start", "delivery"):
                with self.db.tx():
                    current = self._read(key)
                    if current["status"] != "running":
                        return
                    attempts = current.setdefault("stage_retries", {})
                    stage = current["stage"]
                    count = attempts.get(stage, 0) + 1
                    attempts[stage] = count
                    self._save(current)
                    if count <= MAX_STAGE_RETRIES:
                        self._event(key, f"自动重试当前步骤 · 第 {count} 次", message[:400])
                    else:
                        self._event(key, f"自动重试已达上限 · 第 {count} 次失败", message[:400])
                if count <= MAX_STAGE_RETRIES:
                    delay = min(60, 2 ** min(count, 6)) if isinstance(err, TransientAgentError) else STEP_RETRY_DELAY_SECONDS
                    for _ in range(delay):
                        if self._current_status(key) != "running":
                            break
                        sleep(1)
                    return
                message = f"自动重试 {MAX_STAGE_RETRIES} 次仍失败：{message}"
            self._pause_run(record)
            self._update(key, status="failed", error=message[:700], timeout=0,
                         failure=getattr(err, "details", None))
            self._event(key, "主理流程未能推进", message[:700])
            if (getattr(err, "details", None) or {}).get("failure_code") == "SPEC_UNRESOLVED_DECISIONS":
                self._message(key, "steward", message[:700])
        except Exception:
            logging.exception("Unexpected steward pipeline error (%s)", key)
            with self.db._lock:
                record = self._read(key)
            if record["status"] != "cancelled":
                self._pause_run(record)
                self._update(key, status="failed", error="主理流程遇到内部错误，使用「重试」从当前检查点继续。", timeout=0)
        finally:
            # Keep the job registered until the worker's last database read. A
            # shutdown observes this set before closing the shared connection.
            with self.db._lock:
                state = self._read(key)["status"]
                with self.worker_lock:
                    self.threads.discard(key)
                if state in RUNNING:
                    self._spawn(key)

    def _confirmation_ref(self, row, name):
        if name=="boundary" and row.get("boundary"):
            from .outcome.questions import ref
            return ref(row)
        if name not in ("spec", "plan") or not row["project_id"]:
            return None
        pid = row["project_id"]
        if name == "spec":
            versions = self.workspace.reviews.get(pid)["versions"]
            artifact = versions[-1] if versions else None
        else:
            latest = self.workspace.plans.latest(pid)
            artifact = latest["plan"] if latest else None
        if artifact:
            ref = dict(project_id=pid, gate=name, id=artifact["id"], version=artifact["version"])
            if name == "spec" and row["settings"].get("studio"):
                from .studio.documents import pin
                docs = pin(self.db,row,artifact)
                if docs:
                    ref["documents"] = docs["revisions"]
                    from .outcome.toolchain import for_document
                    choice = for_document(row, docs["binding"], docs["revisions"].get("technology"))
                    if choice.get("token"):
                        ref["tools"] = choice["token"]
            return ref

    def save_settled_clarification_draft(self, project_id, payload):
        """Save decision wording only through the owner of a settled issue gate."""
        required_fields = {"expected_version", "markdown", "notes_markdown", "open_items", "decisions", "draft_guard"}
        guard = payload.get("draft_guard")
        spec_ref = guard.get("spec") if isinstance(guard, dict) else None
        if (not required_fields <= payload.keys() <= required_fields | {"progress_id"}
                or not isinstance(guard, dict) or set(guard) != {"job_id", "spec"}
                or not isinstance(guard["job_id"], str) or not isinstance(spec_ref, dict)
                or spec_ref.get("project_id") != project_id or spec_ref.get("gate") != "spec"
                or type(spec_ref.get("version")) is not int
                or type(payload.get("expected_version")) is not int
                or payload["expected_version"] != spec_ref["version"]):
            raise PreviewError("INVALID_STATE", "只能保存当前主理人对话的这份待确认草稿。")

        key = guard["job_id"]
        with self.review_lock, self.db.tx():
            reviews = self.workspace.reviews
            project = reviews.get(project_id)
            if project.get("clarification_job") != key or project.get("clarification_blocking_only") is not True:
                raise PreviewError("INVALID_STATE", "这份草稿不属于当前主理人澄清。")
            try:
                row = self._read(key)
            except NotFound as error:
                raise PreviewError("INVALID_STATE", "原主理人对话已不存在。") from error
            if (row.get("project_id") != project_id or row.get("clarification_hold") is not True
                    or row.get("clarification_scope") != "issue_grounding"
                    or (row["status"], row["stage"], row.get("gate")) != ("gate", "confirm", "spec")
                    or row.get("run_id") or row.get("plan_checkpoint")
                    or "spec" in (row.get("accepted") or ()) or (row.get("confirmed_versions") or {}).get("spec")
                    or row.get("clarification_pending_answer") is not None
                    or any(self.db.db.execute(f"SELECT 1 FROM {table} WHERE project_id=? LIMIT 1",
                                              (project_id,)).fetchone() for table in ("plans", "runs"))):
                raise PreviewError("INVALID_STATE", "请先保存全部答复；已确认或已编排的方案不能在此更改。")
            current = project["versions"][-1] if project["versions"] else None
            if (not current or current["status"] != "draft" or current.get("confirmed_at")
                    or current.get("confirmed_by") or self._confirmation_ref(row, "spec") != spec_ref):
                raise PreviewError("VERSION_CONFLICT", "待确认版本已变化，请刷新后核对。")

            old = current["decisions"]
            by_id = {item["id"]: item for item in old}
            required = [item for item in current["open_items"] if item["blocking"]]
            linked_ids = {item.get("decision_id") for item in current["open_items"]}
            if not required or any(
                not isinstance(item["resolution"], str) or not item["resolution"].strip()
                or (linked := by_id.get(item.get("decision_id"), {})).get("choice") != item["resolution"]
                or linked.get("reason") != _CLARIFICATION_HUMAN_SOURCE for item in required
            ):
                raise PreviewError("INVALID_STATE", "仅可编辑已在本对话逐项保存人工答复的草稿。")
            intake_answers = {item["answer"] for item in project.get("intake_answers", [])}
            changed = payload["decisions"]
            if (payload["markdown"] != current["markdown"] or payload["notes_markdown"] != current["notes_markdown"]
                    or payload["open_items"] != current["open_items"] or not isinstance(changed, list)
                    or len(changed) != len(old) or changed == old):
                raise PreviewError("INVALID_STATE", "这里只能修改已有决定内容，不能更改原回复、来源或补充说明。")
            for before, after in zip(old, changed, strict=True):
                if before == after:
                    continue
                if (before["id"] in linked_ids or before["choice"] in intake_answers
                        or before["scope"].startswith("用户答复 · ") or before["reason"] == _CLARIFICATION_HUMAN_SOURCE
                        or not isinstance(after, dict) or not isinstance(after.get("choice"), str)
                        or after != {**before, "choice": after.get("choice")}):
                    raise PreviewError("INVALID_STATE", "不能覆盖已保存答复、调整决定顺序或修改来源。")
            return reviews.clarification_change(project_id, key, "save", payload)

    def _gate(self, row, name, *, required=False):
        with self.db.tx():
            current = self._read(row["id"])
            if current["status"] != "running":
                return True
            if required or name in current["settings"]["gates"]:
                ref = self._confirmation_ref(current, name)
                accepted = name in current["accepted"]
                if accepted and (ref is None or current.get("confirmed_versions", {}).get(name) == ref):
                    return False
                current["accepted"] = [gate for gate in current["accepted"] if gate != name]
                current.update(status="gate", gate=name, timeout=0)
                self._save(current)
                version = f" 当前待确认版本为 v{ref['version']}。" if ref else ""
                hint = ("可以直接提问、请我补图或调整企划。正式开工请在企划页确认。"
                        if name == "spec" and current["settings"].get("studio")
                        else "可以告诉我继续，或说要改哪里。")
                self._message(row["id"], "steward", f"已到「{GATES[name]}」。{version}{hint}")
                return True
        return False

    def _graph_stage(self, key):
        with self.db._lock:
            row = self._read(key)
        if row["status"] == "pausing":
            return "pause"
        return row["stage"] if row["status"] == "running" else ""

    def _advance(self, key):
        if self.workflow_graph and self._graph_stage(key):
            with self.db.tx():
                row = self._read(key)
                if row.get("workflow_engine") != "langgraph":
                    self._update(key, workflow_engine="langgraph")
                    self._event(key, "LangGraph 已从当前检查点接管流程")
        while stage := self._graph_stage(key):
            if self.workflow_graph is None:
                self._advance_stage(key)
            else:
                self.workflow_graph.invoke({"job": key, "stage": stage}, config={"recursion_limit": 64})

    def _advance_stage(self, key):
        from .codebuddy_runtime import cli_node

        from .outcome.dialog import stage_context

        with self.db._lock:
            row = self._read(key)
        with stage_context(self, row), cli_node("workflow", key, row["stage"]):
            return self._advance_stage_active(key)

    def _advance_stage_active(self, key):
        with self.db._lock:
            row = self._read(key)
        if row["status"] == "pausing":
            run_id = row["run_id"]
            if run_id:
                with self.workspace.dispatch.lock:
                    active_batch = run_id in self.workspace.dispatch.busy
                if active_batch:
                    sleep(1)
                    return
            with self.db.tx():
                current = self._read(key)
                if current["status"] == "pausing":
                    self._pause_run(current)
                    current.update(status="paused", timeout=0)
                    self._save(current)
            return
        if row["status"] != "running":
            return
        stage = row["stage"]
        pid = row["project_id"]
        cfg = row["settings"]
        agent = self.agent()
        if row.get("switched_executor") and not row.get("run_id"):
            from .outcome.executors import for_job
            agent = for_job(self, row)
        if row["settings"].get("studio") and not row.get("run_id"):
            from .studio.before_run import require_binding
            require_binding(row, agent)
        budget = MODEL_TIMEOUT_SECONDS if agent else 0
        event = lambda title, sec=0: self._event(key, title, timeout=sec)
        forward = lambda following, **fields: self._update(key, stage=following, **fields)
        req = None
        if stage in ("groups", "race"):
            req = (deepcopy(self.workspace.reviews.get(pid)["requirement"])
                   if row.get("rerace") or row.get("intake_stage") == "answered" else
                   build_snapshot(row["markdown"], "REQ-" + key[:8], row["phase"]))
        inputs = {**req, "confirmed_intake_answers": row["intake_answers"]} if req and row.get("intake_answers") else req
        if inputs and row.get("revision_intake"):
            inputs = {**inputs, "iteration_context": row["revision_intake"]}
        if inputs and row.get("boundary_answers"):
            inputs = {**inputs, "user_decisions":row["boundary_answers"]}
            req = {**req, "user_decisions":row["boundary_answers"]}
        if stage == "intake":
            self._begin_intake_clarification(row, agent)
        elif stage == "goal":
            requirement = build_snapshot(row["markdown"], "REQ-" + key[:8], row["phase"])
            decisions = [dict(id=f"DEC-{n:02d}", scope=item["title"], choice=goal_text(item["text"]),
                              reason="来自用户目标，具体实现由本轮执行者选择。",
                              requirement_ids=[item["id"]], draft_ids=[])
                         for n, item in enumerate(requirement["items"], 1)]
            content = dict(expected_version=0, decisions=decisions, open_items=[],
                           notes_markdown="", markdown=row["markdown"])
            with self.review_lock, self.db.tx():
                if self._read(key)["status"] != "running":
                    return
                project = self.workspace.reviews.create(dict(requirement=requirement, drafts=[]), goal_only=True)
                spec = self.workspace.reviews.change(project["id"], "publish-goal", content,
                                                    actor="steward")["specification"]
                forward("confirm", project_id=project["id"], summary=self._summary(spec))
        elif stage == "groups":
            event("主理人设计有差异的讨论路线", budget)
            groups = group_profiles(inputs, cfg, agent)
            event(f"已确定 {len(groups)} 条讨论路线")
            forward("race", groups=groups)
        elif stage == "race":
            if row.get("execution_policy") == "outcome-v1":
                from .outcome.questions import resume_drafts
                row = resume_drafts(self, row)
            drafts = self._race(row, inputs, agent)
            if drafts is None:
                return
            if row.get("execution_policy")=="outcome-v1":
                from .outcome.questions import review_drafts
                if review_drafts(self,row,agent,inputs,drafts):
                    return
            with self.review_lock, self.db.tx():
                if self._read(key)["status"] != "running":
                    return
                if row.get("rerace") or row.get("intake_stage") == "answered":
                    review = self.workspace.reviews.get(pid)
                    self.workspace.reviews.change(pid,"update-drafts",
                        {"requirement":req,"drafts":drafts,"expected_round":review["round"],"new_round":True},
                        actor="steward")
                    forward("evaluate", rerace=False,
                            intake_stage="discussing" if row.get("intake_stage") == "answered" else row.get("intake_stage"))
                else:
                    content = dict(requirement=req, drafts=drafts)
                    project = (self.workspace.reviews.create(content, clarification_job=key)
                               if row.get("clarification_hold") else self.workspace.reviews.create(content))
                    forward("evaluate",project_id=project["id"])
        elif stage == "evaluate":
            event("开始独立评审各组的可行性、价值和成本", budget)
            with self.review_lock:
                self.workspace.reviews.change(pid, "evaluate", {}, progress=event, actor="steward")
                forward("merge")
        elif stage == "merge":
            event("主理人比较方案并整合取舍", budget)
            with self.review_lock:
                review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
                payload = {"selection":"merge", "expected_version":review["latest_version"]}
                if row.get("revision_intake"):
                    payload["iteration_context"] = row["revision_intake"]
                if cfg.get("discussion_mode") == "poker":
                    with self.db._lock:
                        notes = self._read(key).get("discussion", {}).get("notes", [])
                    payload["poker_suggestions"] = [note["text"] for note in notes[-16:]]
                merged = self.workspace.reviews.change(pid, "propose", payload, progress=event, actor="steward")
                if cfg.get("discussion_mode") == "poker" and not row.get("clarification_hold"):
                    self.discussions.initialize(key, merged, agent)
                else:
                    forward("decisions")
        elif stage == "discussion":
            if row.get("execution_policy")=="outcome-v1" and not cfg["discussion_pause"]:
                from .outcome.deliberation import converge
                return converge(self,row,agent)
            self.discussions.run(row, agent)
        elif stage == "decisions":
            if row.get("clarification_hold"):
                self._hold_clarification(row)
                return
            if (row.get("spec_return") or {}).get("pending"):
                self._repair_returned_spec(row, agent)
                return
            if row.get("execution_policy")=="outcome-v1" and not cfg["discussion_pause"]:
                from .outcome.deliberation import converge
                return converge(self,row,agent)
            event("主理人处理开放项，形成可执行的原型规则", budget)
            with self.review_lock:
                review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
            guidance = cfg["guidance"]
            rounds = (row.get("discussion") or {}).get("rounds", [])
            if rounds:
                pending_ids = {i["id"] for i in review["specification"]["open_items"] if i["resolution"] is None}
                for result in rounds[-1]["results"]:
                    if result["id"] in pending_ids:
                        guidance += "\n" + result["id"] + " 各组公开依据：" + "；".join(
                            v["group_id"] + "组支持" + str(v["option_id"]) + "，" + v["reason"] for v in result["votes"])
            grounded = bool(agent and cfg["mode"]!="mock" and (row.get("discussion") or {}).get("mode")=="model")
            evidence = local_options(review["specification"], review["drafts"]) if grounded else None
            payload = resolve_spec(review, agent, guidance, issue_evidence=evidence)
            with self.review_lock:
                if any(o["resolution"] is None for o in review["specification"]["open_items"]):
                    if (payload["decisions"] != review["specification"]["decisions"]
                            or payload["open_items"] != review["specification"]["open_items"]):
                        review = self.workspace.reviews.change(pid, "save", payload, actor="steward")
            spec = review["specification"]
            if agent and cfg["mode"]!="mock" and any(o["blocking"] and o["resolution"] is None for o in spec["open_items"]):
                self._open_issue_questions(row,spec)
                return
            forward("confirm", summary=self._summary(spec))
        elif stage == "confirm":
            if row.get("clarification_hold"):
                self._hold_clarification(row)
                return
            from .studio import documents
            if documents.enabled(row) and not documents.create_pair(self, row, agent):
                return
            with self.review_lock, self.db._lock:
                review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
                disc = row.get("discussion") or {}
                if documents.enabled(row) and not documents.TITLES.keys() <= documents.pin(self.db,row,review["specification"]).get("revisions",{}).keys():
                    return
                spec = review["specification"]
                if (row.get("execution_policy")!="outcome-v1" or cfg["discussion_pause"]) and cfg["mode"]!="mock" and disc.get("mode") == "model":
                    reopened = legacy_unbound_rows(spec,disc.get("topics"))
                    if reopened and self._open_issue_questions(row,spec,reopened=reopened):
                        return
                if row.get("execution_policy")!="outcome-v1":
                    require_ready_decisions(spec)
                if self._gate(row, "spec", required=bool(row.get("design"))):
                    return
                event("规格已整理，主理人发布确认版")
                if review["specification"]["status"] != "confirmed":
                    self.workspace.reviews.change(pid, "confirm", {
                        "expected_version":review["latest_version"]}, actor="steward")
                feedback = row.get("spec_return")
                version = review["latest_version"]
                if feedback and not feedback.get("confirmed_version") and version > feedback["source_version"]:
                    forward("plan", spec_return={**feedback, "confirmed_version": version, "pending":False})
                else:
                    forward("plan")
        elif stage == "plan":
            if row.get("execution_policy")=="outcome-v1":
                from .outcome.planning import plan_job
                return plan_job(self,row,agent)
            if (row.get("plan_checkpoint") or {}).get("amendment_review"):
                return self._amendment_only(key,agent)
            event("生成任务、连接依赖并计算排期")
            self._prepare_plan(key, pid, cfg, agent)
            with self.db.tx():
                current = self._read(key)
                if current["status"] == "running" and current["stage"] == "plan":
                    if not self.workspace.plans.latest(pid):
                        raise InvalidState("编排没有保存可执行的任务计划。可以从任务编排检查点继续。")
                    forward("start")
        elif stage == "start":
            with self.review_lock, self.db.tx():
                if self._read(key)["status"] != "running":
                    return
                latest = self.workspace.plans.latest(pid)
                if not latest:
                    forward("plan")
                    return
                plan = latest["plan"]
                spec = self.workspace.reviews.get(pid)["versions"][-1]
                if spec["status"] != "confirmed" or plan["spec_ref"] != {
                    "id": spec["id"], "version": spec["version"],
                }:
                    event("方案版本已更新，主理人将用当前方案重新编排")
                    forward("confirm", plan_checkpoint=None,
                            accepted=[gate for gate in row["accepted"] if gate != "plan"])
                    return
                if row.get("execution_policy")!="outcome-v1":
                    require_ready_decisions(spec)
                review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
                interface = (row.get("spec_return") or {}).get("interface")
                outcome = row.get("execution_policy")=="outcome-v1"
                effective = {} if outcome else planning_profile_requirement(review["requirement"], spec, interface=interface)
                assets = static_page_assets(effective) if not outcome and static_site(effective) else ()
                conflict = "" if outcome else _plan_delivery_conflict(effective, spec, plan["tasks"], assets=assets,
                    require_file_browser=_needs_file_browser(assets, agent, real=bool(plan["base_commit"])))
                if conflict:
                    self._event(key, "当前交付规格与旧计划不兼容，先重新编排", conflict)
                    forward("plan", plan_checkpoint=None,
                            accepted=[gate for gate in row["accepted"] if gate != "plan"])
                    return
                invocation = (paired_cli_invocation_issue(spec, plan["tasks"])
                              if not outcome and project_profile(effective) == "cli" and plan["base_commit"] else "")
                if invocation:
                    if not (agent and plan["base_commit"]):
                        raise InvalidState(invocation, failure_code="CLI_INVOCATION_INCOMPLETE")
                    ref = {k:plan[k] for k in ("id","version")}
                    self._event(key, "开工前先核对双输入命令", invocation)
                    new_settings = options({"gates":list(dict.fromkeys([*row["settings"]["gates"],"plan"]))},row["settings"])
                    forward("plan", settings=new_settings,
                        plan_checkpoint=dict(spec_version=spec["version"], source_plan=ref, tasks=plan["tasks"],
                                             feedback=invocation, require_change=True, paired_cli_only=True),
                        accepted=[gate for gate in row["accepted"] if gate!="plan"],
                        confirmed_versions={k:v for k,v in (row.get("confirmed_versions") or {}).items() if k!="plan"})
                    return
                if self._gate(row, "plan", required=bool(row.get("qa_fresh_return_requires_plan_gate"))):
                    return
                if plan["base_commit"] and not agent:
                    raise InvalidState("任务清单已保存。请先配置模型 API，再继续开工，避免启动空的真实执行。")
                ref = {"id":plan["id"], "version":plan["version"]}
                if plan["base_commit"] and row.get("reviewed_plan") != ref:
                    event(f"主理人检查工作流 v{plan['version']} 的任务与验收条件")
                    forward("plan", plan_checkpoint=dict(spec_version=spec["version"], source_plan=ref,
                                                         tasks=plan["tasks"], feedback=""))
                    return
                event("按依赖和并发上限自动派发任务")
                revision = ({"run_id":row["revision_base_run"], "git_commit":row["revision_base_commit"]}
                            if row.get("revision_base_run") and row.get("revision_base_commit") else None)
                if revision and (row.get("source_update") or {}).get("commit") == revision["git_commit"]:
                    revision.update(git_commit=row["source_update"]["parent"], source_update=row["source_update"])
                run = self.db.create_run(pid, plan["id"], plan["version"],
                                         "manual" if row.get("manual_debug") else "auto", revision_source=revision,
                                         delivery_scope=row.get("delivery_scope"), git_workflow=True,
                                         product_version={"number":row["phase"],
                                             "goal":(row.get("spec_return") or {}).get("reason")
                                                    or (row.get("delivery_scope") or {}).get("path")
                                                    or row["title"],
                                             "parent":(row.get("spec_return") or {}).get("source_run")})
                reused = [task["task_id"] for task in run["tasks"].values() if task.get("reused_from")]
                if reused:
                    self._event(key, "沿用上一轮已批准的产物",
                                "、".join(reused) + "。受影响任务和集成验收继续执行。")
                if row.get("switched_executor"):
                    self.workspace.dispatch.project_runtimes[run["id"]] = agent
                forward("develop", run_id=run["id"])
        elif stage == "develop":
            if self._development(row, agent):
                forward("delivery")
            else:
                sleep(.6)
        elif stage == "delivery":
            if self._gate(row, "delivery"):
                return
            event("整理最终交付清单")
            with self.review_lock, self.db._lock:
                data = self.workspace.delivery_project(pid, row["run_id"])
                target = data["target"]
                if target["path"]:
                    if row.get("execution_policy")!="outcome-v1" and requires_windows_exe(data["review"]["requirement"]) and row.get("windows_build_signature"):
                        run = data["run"]
                        readme = next((artifact for task in run["tasks"].values()
                                       for artifact in task["artifacts"] if artifact["status"] == "approved"
                                       and "README.md" in artifact["changed_paths"]), None)
                        verifier = self.db.verifier_for(pid)
                        if readme and verifier:
                            directory = Path(target["path"]) / self.workspace.delivery.delivery_name(pid)
                            if directory.is_symlink() or directory.resolve().parent != Path(target["path"]).resolve():
                                raise InvalidState("交付目录不能指向其他位置。")
                            file = directory / "README.md"
                            if file.is_symlink():
                                raise InvalidState("交付 README 不能是符号链接。")
                            document = verifier._git("show", readme["commit_sha"] + ":README.md")
                            executables = self.workspace.delivery.windows_delivery_names(
                                data["review"]["requirement"]["markdown"])
                            references = set(re.findall(r"(?i)\b[a-z0-9][a-z0-9_-]*\.exe\b", document))
                            if len(executables) == 1 and len(references) == 1:
                                documented = next(iter(references))
                                document = re.sub(r"(?i)\b" + re.escape(documented) + r"\b",
                                                  executables[0], document)
                            file.write_text(document, encoding="utf-8")
                    try:
                        artifact = self.workspace.delivery.export(data, require_delivery_evidence=True,
                                                                  expected_commit=row.get("windows_build_commit"))
                    except InvalidState as error:
                        details = error.details
                        if details.get("failure_code") == "DELIVERY_EVIDENCE_INVALID" and data["run"]:
                            run = data["run"]
                            tasks = self.db.plan_tasks(pid, run["plan_ref"]["id"], run["plan_ref"]["version"])
                            paths = set(details["paths"])
                            owners = [task["id"] for task in tasks
                                      if any(Path(output["path"] or "").name in paths for output in task["outputs"])]
                            if not owners and details["responsible_stage"] == "verification":
                                owners = [task["id"] for task in tasks if task["phase"] == "verification"]
                            details["responsible_task_ids"] = owners
                            if owners:
                                error.message += " 对应任务：" + "、".join(owners) + "。"
                        raise
                else:
                    if self.workspace.delivery.windows_delivery_names(data["review"]["requirement"]["markdown"]):
                        raise InvalidState("交付未完成，请先选择 EXE 的交付位置。",
                                           failure_code="DELIVERY_TARGET_MISSING")
                    artifact = None
            release = {}
            if artifact and artifact.get("git_commit"):
                release = {"revision_base_commit":artifact["git_commit"], "revision_base_run":row["run_id"]}
            auto = cfg.get("auto_iterations",0)
            deadline = time()+cfg["feedback_seconds"] if auto and row["phase"] <= auto else None
            mode = "真实代码保存在目标 Git 仓库的任务分支。" if target["repo"] else "本轮为模拟执行，没有生成真实源代码。"
            branch = (artifact or {}).get("git_branch")
            if branch:
                mode = f"交付源码已保存到 {branch}，下一轮从这个版本继续。"
            with self.db.tx():
                finished = self._update(key, delivery=artifact, target=target, status="completed", timeout=0,
                                        next_iteration_at=deadline, **release)
                self._message(key, "steward", "本轮已经交付。"+mode+" 可以告诉我要改哪里，我会创建下一轮。")
            if deadline:
                self._schedule_iteration(finished)
            return

    @staticmethod
    def _intake_goal_decisions(requirement):
        return [dict(id=f"DEC-{n:02d}", scope=item["title"], choice=goal_text(item["text"]),
                     reason="用户目标摘录，尚未形成讨论后的方案", requirement_ids=[item["id"]], draft_ids=[])
                for n,item in enumerate(requirement["items"],1)]

    def _begin_intake_clarification(self, row, agent):
        key = row["id"]
        revision = row.get("revision_intake")
        if revision:
            with self.review_lock:
                base_review = self.workspace.reviews.snapshot(self.workspace.reviews.get(row["project_id"]))
            requirement = base_review["requirement"]
            spec = base_review["specification"]
        else:
            requirement = build_snapshot(row["markdown"], "REQ-" + key[:8], row["phase"])
        self._event(key, "先识别需要用户确认的业务问题，尚未分组", timeout=MODEL_TIMEOUT_SECONDS if agent else 0)
        context = dict(requirement=requirement)
        if revision:
            context["iteration_context"] = revision
        response = self._agent_stage(agent, "steward_intake_questions", context) if agent else None
        try:
            if (revision and agent and isinstance(response,dict) and isinstance(response.get("questions"),list)
                    and len(response["questions"]) <= 12):
                known = {item["id"] for item in requirement["items"]}
                new_refs = set(revision["delta_requirement_ids"])
                def belongs(item):
                    refs = item.get("requirement_ids") if isinstance(item,dict) else None
                    if not isinstance(refs,list) or not refs or not all(isinstance(ref,str) for ref in refs):
                        return True  # Preserve invalid data for normal shape checking.
                    return bool(set(refs) - known or new_refs.intersection(refs))
                response = dict(questions=[item for item in response["questions"] if belongs(item)])
            opened = intake_open_items(requirement, response, from_model=bool(agent))
            if revision and not agent and opened:
                opened[0]["affected_requirement_ids"] = revision["delta_requirement_ids"]
                opened[0]["question"] = "本轮新增或修改的行为，有哪一条关键规则需要先确认？"
        except ValueError as exc:
            raise AgentError(str(exc)) from exc
        decisions = self._intake_goal_decisions(requirement)
        with self.review_lock, self.db.tx():
            current = self._read(key)
            if current["status"] != "running" or current["stage"] != "intake":
                return
            if revision:
                pid = row["project_id"]
                prior = deepcopy(self.workspace.reviews.get(pid))
            else:
                project = self.workspace.reviews.create(dict(requirement=requirement, drafts=[]),
                                                        goal_only=True, clarification_job=key)
                pid = project["id"]
                prior = None
            try:
                if revision:
                    if not spec or spec["requirement_ref"]["version"] != requirement["version"]:
                        raise InvalidState("本轮需求草稿已变化，请重新核对。")
                    if opened:
                        spec = self.workspace.reviews.clarification_change(pid,key,"save",dict(
                            **{**spec,"open_items":opened},expected_version=spec["version"]))["specification"]
                else:
                    spec = self.workspace.reviews.clarification_change(pid, key, "publish-intake", dict(
                        expected_version=0, decisions=decisions, open_items=opened, notes_markdown="",
                        markdown=requirement["markdown"]))["specification"]
                note = self._clarification_notice(spec, pre_groups=True)
                self._update(key, stage="confirm", status="gate", gate="spec", project_id=pid, timeout=0,
                             summary=self._summary(spec), activity="等你核对前置澄清，尚未分组")
                self._event(key, "自动处理已停在人工澄清", note)
                self._message(key, "steward", note)
            except BaseException:
                if prior is None:
                    self.workspace.reviews.projects.pop(pid, None)
                else:
                    self.workspace.reviews.projects[pid] = prior
                raise

    @staticmethod
    def _clarification_notice(spec, pending=None, *, pre_groups=False):
        if pending is None:
            pending = [item for item in spec["open_items"] if item["resolution"] is None]
        if not pending:
            if pre_groups:
                return ("前置答复已保存。核对后可进入小组讨论；不会直接编排或开工。" if spec["open_items"]
                        else "没有发现必须先答的业务问题。请确认后进入小组讨论；不会直接编排或开工。")
            return "待确认问题已答完。请核对当前方案并明确确认后再继续。"
        first = pending[0]
        return f"还有 {len(pending)} 项待确认，不会开始开发。\n{first['question']}"

    def _open_issue_questions(self,row,spec,*,reopened=()):
        key,pid=row["id"],row["project_id"]
        with self.review_lock,self.db.tx():
            current=self._read(key)
            if current["status"]!="running" or current["stage"] not in ("decisions","confirm") or current.get("run_id"):
                return False
            previous=deepcopy(self.workspace.reviews.get(pid))
            try:
                saved=self.workspace.reviews.begin_issue_clarification(
                    pid,key,spec["version"],reopened=reopen_payload(spec,reopened) if reopened else None)
                updated=dict(clarification_hold=True,clarification_scope="issue_grounding",
                             issue_grounding_previous_scope=current.get("clarification_scope"),
                             clarification_deferred=[],clarification_pending_answer=None,
                             stage="confirm",status="gate",gate="spec",timeout=0,error=None,failure=None,
                             accepted=[],confirmed_versions={},summary=self._summary(saved),
                             activity="讨论完成，具体议题仍待答复")
                self._update(key,**updated)
                note=self._clarification_notice(saved,_clarification_pending(updated,saved))
                self._event(key,"讨论保留未决分歧，先由你答复",note)
                self._message(key,"steward",note)
                return True
            except BaseException:
                self.workspace.reviews.projects[pid]=previous
                raise

    def _hold_clarification(self, row):
        key, pid = row["id"], row["project_id"]
        with self.review_lock, self.db.tx():
            current = self._read(key)
            if current["status"] != "running" or not current.get("clarification_hold"):
                return
            review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
            spec = review["specification"]
            if not spec["open_items"]:
                item = dict(id="OPEN-01", question="开工前还有哪些规则需要核实？如果都已核实，请说明确认的范围。",
                            blocking=True, affected_requirement_ids=[x["id"] for x in review["requirement"]["items"]],
                            resolution=None)
                spec = self.workspace.reviews.clarification_change(pid, key, "save", dict(
                    **{**spec, "open_items":[item]}, expected_version=spec["version"]))["specification"]
            note = self._clarification_notice(spec)
            if current.get("clarification_scope") == TEXT_ONLY:
                note = "本轮只整理文字草案，不会开发。\n" + note
            self._update(key, stage="confirm", status="gate", gate="spec", timeout=0,
                         summary=self._summary(spec), activity="先澄清，再开工")
            self._event(key, "自动处理已停在人工澄清", note)
            self._message(key, "steward", note)

    def _clarification_feedback(self, key, message, status, active, note, *, preview=None, spec=None):
        if preview is not None and not self.db.db.in_transaction:
            raise InvalidState("拟答来源必须在当前澄清事务中记录。")
        self._message(key, "user", message)
        if preview is not None:
            current = self._read(key)
            # Called only inside _clarification_tx. _message/_update nest using
            # Store.tx savepoints; never publish the chat row or the preview
            # separately. The event is a local observation, not an identity.
            if current.get("clarification_scope") == "ask_first" and spec is not None:
                source = current["messages"][-1]
                if source.get("role") != "user" or source.get("text") != message:
                    raise InvalidState("拟答原始消息未能在当前事务中核对。")
                packed_spec = json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",",":"))
                preview = {**preview, "source_event": {
                    "id": uuid4().hex,
                    "kind": "local_clarification_observation",
                    "job": key,
                    "confirmation": dict(preview["confirmation"]),
                    "issue_id": preview["issue_id"],
                    "preview_id": preview["id"],
                    "raw_sha256": sha256(source["text"].encode("utf-8")).hexdigest(),
                    "projected_sha256": preview["text_sha256"],
                    "spec_sha256": sha256(packed_spec.encode("utf-8")).hexdigest(),
                    "issued_at": source["time"],
                    "expires_at": source["time"] + 300,
                }}
            self._update(key, clarification_pending_answer=preview)
        self._message(key, "steward", note)
        self._update(key, clarification_exchange=dict(status=status, issue_id=active, applied=False))
        return self.public(key)

    @contextmanager
    def _clarification_tx(self, key):
        # ProjectReviews caches versions in memory. Keep it consistent with the
        # SQLite rollback even if a subsequent chat receipt cannot be written.
        with self.review_lock:
            previous = None
            try:
                with self.db.tx():
                    row = self._read(key)
                    pid = row["project_id"]
                    project = self.workspace.reviews.projects.get(pid)
                    if row.get("clarification_hold") and project is not None:
                        previous = deepcopy(project)
                    yield row
            except BaseException:
                if previous is not None:
                    self.workspace.reviews.projects[pid] = previous
                raise

    @staticmethod
    def _clarification_stamp(row, reference, item, reply, active, raw_message):
        # Local version/speaker binding, never part of the model's context.
        raw = json.dumps([row["id"], reference, item["id"], item["question"], raw_message, reply, active,
                          row.get("clarification_deferred", []), row.get("clarification_pending_answer"),
                          row["messages"][-1:] ], ensure_ascii=False, sort_keys=True, separators=(",",":"))
        return sha256(raw.encode("utf-8")).hexdigest()

    def _judge_clarification_reply(self, key, message, command, settings, confirmation):
        judge = self.clarification_judge
        if judge is None or command not in (None, "answer_clarification") or len(message) > 2000:
            return None
        if command is None and _CLARIFICATION_SKIP.fullmatch(message):
            return None
        with self.review_lock, self.db._lock:
            row = self._read(key)
            if not (row.get("clarification_hold") and row["status"] == "gate" and row["gate"] == "spec"):
                return None
            reference = self._confirmation_ref(row, "spec")
            if confirmation != reference:
                return None
            project = self.workspace.reviews.get(row["project_id"])
            spec = project["versions"][-1]
            pending = _clarification_pending(row, spec)
            active = pending[0]["id"] if pending else None
            issue = settings.get("issue_id") if isinstance(settings, dict) else None
            reply, editing = message, command == "answer_clarification"
            if command is None:
                address = _CLARIFICATION_ADDRESS.fullmatch(message)
                if address:
                    selected = address["id"].upper()
                    if issue and issue != selected:
                        return None
                    issue, reply = selected, address["text"].strip()
                    editing = bool(address["edit"])
                else:
                    if ((row.get("clarification_deferred") and issue != active) or
                            _CLARIFICATION_REVISION.search(message) or _CLARIFICATION_PRIOR.search(message)):
                        return None
                    issue = issue or active
                    if issue == active and active:
                        reply = _clarification_business_text(reply)
                if editing and not address:
                    return None
            if (_clarification_reply_kind(reply) != "answer" or _CLARIFICATION_OTHER_ISSUE.search(reply) or
                    _CLARIFICATION_MULTI.search(reply) or _CLARIFICATION_MIXED.search(reply) or
                    _CLARIFICATION_PRIOR.search(reply)):
                return None
            item = next((o for o in spec["open_items"] if o["id"] == issue), None)
            if (not item or (issue != active and (not editing or item["resolution"] is None)) or
                    (_clarification_affinity(reply, item, spec["open_items"]) == "other")):
                return None
            if item["resolution"] is not None and not any(d["id"] == item.get("decision_id") and
                    d["reason"] == _CLARIFICATION_HUMAN_SOURCE for d in spec["decisions"]):
                return None
            draft = row.get("clarification_pending_answer")
            if draft and draft["issue_id"] != issue:
                return None
            question = item["question"]
            stamp = self._clarification_stamp(row, reference, item, reply, active, message)
            with self.clarification_model_lock:
                if key in self.clarification_model_inflight:
                    raise InvalidState("上一条答复仍在核对，请稍候或先重新选定问题。")
                self.clarification_model_inflight.add(key)
        try:
            # Never hold a database/review lock during configured model I/O.
            kind = "unavailable"
            try:
                result = judge(question, reply)
                if type(result) is dict and set(result) == {"kind", "quote"} and isinstance(result["kind"], str):
                    label = result["kind"]
                    quote = result["quote"]
                    if label == "answer" and isinstance(quote, str) and quote == reply:
                        kind = label
                    elif label in {"uncertain", "old_rule", "pause", "mixed", "other", "question", "revision"} and quote is None:
                        kind = label
            except Exception:
                # Never leak arbitrary provider output or use it to fill a rule.
                pass
            return dict(kind=kind, stamp=stamp, issue_id=issue, reply=reply)
        finally:
            with self.clarification_model_lock:
                self.clarification_model_inflight.discard(key)

    @staticmethod
    def _current_text_draft(row, spec):
        result = row.get("text_generation")
        return result if result and result["version"] == spec["version"] else None

    def _text_generation_state(self, key, confirmation):
        row = self._read(key)
        if not (row.get("clarification_scope") == TEXT_ONLY and row.get("clarification_hold")
                and row["status"] == "gate" and row["gate"] == "spec"
                and confirmation == self._confirmation_ref(row, "spec")):
            raise InvalidState("只能在当前文字草案对话中整理本版已确认答复。")
        project = self.workspace.reviews.get(row["project_id"])
        if project.get("clarification_job") != key:
            raise InvalidState("文字草案不属于当前对话。")
        spec = project["versions"][-1]
        items = spec["open_items"]
        if not items or _clarification_pending(row, spec) or row.get("clarification_pending_answer"):
            raise InvalidState("请先保存所有答复，不会补写未答的事项。")
        human = {d["id"] for d in spec["decisions"] if d["reason"] == _CLARIFICATION_HUMAN_SOURCE}
        if any(o.get("decision_id") not in human for o in items):
            raise InvalidState("只使用本对话人工保存的答复。")
        answers = [{"question":o["question"],"answer":o["resolution"]} for o in items]
        return row, spec, answers

    def _generate_text_draft(self, key, confirmation, settings):
        if (type(settings) is not dict or set(settings) != {"draft_mode"}
                or settings["draft_mode"] not in ("local", "project")):
            raise InvalidState("请明确选择在本机整理或用项目模型排序。")
        orderer = self.text_draft_orderer if settings["draft_mode"] == "project" else None
        if settings["draft_mode"] == "project" and orderer is None:
            raise InvalidState("当前未启用项目模型排序，可在本机整理。")
        with self.review_lock, self.db._lock:
            before, spec, answers = self._text_generation_state(key, confirmation)
            if self._current_text_draft(before, spec) or before.get("text_draft_accepted_version") == spec["version"]:
                return self.public(key)
            with self.clarification_model_lock:
                if key in self.text_draft_inflight:
                    raise InvalidState("本版答复正在整理，请稍候。")
                self.text_draft_inflight.add(key)
        try:
            status = "local"
            order = list(range(len(answers)))
            if orderer and len(answers) <= 32 and len(json.dumps(answers, ensure_ascii=False).encode("utf-8")) <= 25000:
                try:
                    result = orderer(deepcopy(answers))
                    choices = result.get("order") if type(result) is dict and set(result) == {"order"} else None
                    if (type(choices) is not list or len(choices) != len(order)
                            or any(type(i) is not int for i in choices) or sorted(choices) != order):
                        raise ValueError("unsupported output")
                    order = choices
                    status = "project_order"
                except Exception:
                    # No arbitrary model content is retained or displayed.
                    status = "local_fallback"
            text = "文字草案 · 已确认答复\n以下仅整理用户已保存的原话；缺失资料未补写，不是完整排程或软件交付。"
            text += "".join("\n\n" + str(n) + ". " + answers[i]["question"] +
                            "\n答复原文：" + answers[i]["answer"] for n,i in enumerate(order,1))
            with self._clarification_tx(key):
                current, spec, checked = self._text_generation_state(key, confirmation)
                if current != before or answers != checked:
                    raise InvalidState("整理期间文字草案已变化，请用当前已保存答复重新整理。")
                self._update(key, text_generation=dict(id=uuid4().hex, version=spec["version"],
                                                       status=status, text=text))
                self._event(key, "已整理人工答复为文字草案；未开工")
                return self.public(key)
        finally:
            with self.clarification_model_lock:
                self.text_draft_inflight.discard(key)

    def _clarification_chat(self, key, message, command, settings, confirmation):
        if command == "generate_text_draft":
            return self._generate_text_draft(key, confirmation, settings)
        judgement = self._judge_clarification_reply(key, message, command, settings, confirmation)
        with self._clarification_tx(key) as row:
            if not (row.get("clarification_hold") and row["status"] == "gate" and row["gate"] == "spec"):
                raise InvalidState("当前项目的澄清检查点已变化，请刷新。")
            pid = row["project_id"]
            review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
            spec = review["specification"]
            pending = _clarification_pending(row, spec)
            draft = row.get("clarification_pending_answer")
            deferred = row.get("clarification_deferred", [])
            current = pending[0] if pending else None
            active = current["id"] if current else None
            pre_groups = row.get("intake_stage") == "pending"
            question = self._clarification_notice(spec, pending, pre_groups=pre_groups)
            reference = self._confirmation_ref(row, "spec")
            if judgement is not None:
                checked = next((o for o in spec["open_items"] if o["id"] == judgement["issue_id"]), None)
                if (not checked or judgement["stamp"] !=
                        self._clarification_stamp(row, reference, checked, judgement["reply"], active, message)):
                    raise InvalidState("核对时当前问题或方案版本已改变，请重新作答。")
            if command == "status":
                return self.public(key)
            settings = settings if isinstance(settings, dict) else {}
            implicit_defer = command is None and _CLARIFICATION_SKIP.fullmatch(message)
            if implicit_defer:
                command = "defer_clarification"
            if command not in (None, "ask", "answer_clarification", "continue", "defer_clarification",
                                "confirm_clarification_answer", "clear_clarification_preview", "accept_text_draft"):
                raise InvalidState("还在人工澄清。在当前主理人对话中答复，不能从其他步骤继续。")
            if confirmation is not None and confirmation != reference:
                raise InvalidState("待确认版本已变化，请刷新再提交。")
            if command == "ask":
                note = "可以直接用一句话回答当前问题；不确定也可以先留空，我不会代填或开工。\n" + question
                return self._clarification_feedback(key, message, "question", active, note)
            if command in ("defer_clarification", "clear_clarification_preview"):
                if confirmation != reference:
                    raise InvalidState("待确认版本已变化，请刷新再提交。")
                if command == "clear_clarification_preview":
                    if not draft or settings.get("preview_id") != draft["id"]:
                        raise InvalidState("这条待核对答复已变化，请刷新。")
                    self._update(key, clarification_pending_answer=None)
                    return self._clarification_feedback(key, message, "preview_cleared", active,
                                                        "没有保存这条拟答。\n"+question)
                if not active or settings.get("issue_id", active if implicit_defer and not deferred else None) != active:
                    raise InvalidState("当前问题已变化，请重新选择需要稍后回答的一项。")
                if draft and draft["issue_id"] != active:
                    raise InvalidState("还有另一项拟答未处理，请先保存或取消。")
                order = [item for item in deferred if item != active] + [active]
                self._update(key, clarification_deferred=order, clarification_pending_answer=None)
                waiting = _clarification_pending({**row,"clarification_deferred":order}, spec)
                self._event(key, "已暂缓人工澄清，尚未答复", current["question"])
                return self._clarification_feedback(key, message, "deferred", active,
                       "这项留到稍后回答，未计为完成。\n"+self._clarification_notice(spec, waiting))
            text_only = row.get("clarification_scope") == TEXT_ONLY
            if text_only and command == "continue":
                raise InvalidState("本对话只处理文字草案。需要开发时，请另行创建明确授权的软件任务。")
            if command == "accept_text_draft":
                if not text_only or confirmation != reference or pending or draft:
                    raise InvalidState("只能在当前文字草案所有问题答完后确认本版文字。")
                generated = self._current_text_draft(row, spec)
                if settings.get("text_draft_id") != (generated["id"] if generated else None):
                    raise InvalidState("文字草案内容已经改变，请核对当前版本。")
                if row.get("text_draft_accepted_version") != spec["version"]:
                    self._message(key, "user", message)
                    self._update(key, text_draft_accepted_version=spec["version"])
                    self._event(key, "已接受文字草案；未开工")
                    self._message(key, "steward", "已接受这版文字草案。本对话只记录文字，未确认软件规格、未编排或开工。")
                return self.public(key)
            if command == "continue":
                if confirmation != reference:
                    raise InvalidState("待确认版本已变化，请刷新再提交。")
                words = message.strip("。！! ")
                allowed = {"确认澄清，进入讨论", "确认并继续", "确认方案"} if pre_groups else {
                    "确认方案", "确认并继续", "确认开工", "同意开工"}
                if pending or draft or words not in allowed:
                    raise InvalidState(question)
                self._message(key, "user", message)
                if pre_groups:
                    self.workspace.reviews.clarification_change(pid, key, "finish-intake", dict(
                        expected_version=spec["version"]))
                    answers = self.workspace.reviews.get(pid)["intake_answers"]
                    self._update(key, clarification_hold=False, intake_stage="answered", intake_answers=answers,
                                 stage="groups", status="running", gate=None, activity="前置澄清已核对，接下来进行小组讨论")
                    self._event(key, "前置澄清已核对，未确认后续方案或开工")
                else:
                    spec = self.workspace.reviews.clarification_change(pid, key, "confirm", dict(
                        expected_version=spec["version"]))["specification"]
                    scope_options = ({"clarification_scope":row.get("issue_grounding_previous_scope"),
                                      "issue_grounding_previous_scope":None}
                                     if row.get("clarification_scope")=="issue_grounding" else {})
                    self._update(key, clarification_hold=False, stage="plan", status="running", gate=None,
                                 accepted=["spec"], summary=self._summary(spec), activity="人工澄清与确认已完成",
                                 **scope_options)
                    self._event(key, "人工明确确认后才进入编排")
            else:
                if len(message) > 2000:
                    raise InvalidReference("澄清答复最多 2000 字，可只回答当前这一项。")
                committing = command == "confirm_clarification_answer"
                explicit = command == "answer_clarification" or committing
                id_ = settings.get("issue_id")
                reply, editing = message, False
                projected = False
                if committing:
                    if (confirmation != reference or not draft or settings.get("preview_id") != draft["id"]
                            or draft.get("confirmation") != reference or not isinstance(draft.get("text"), str)
                            or draft.get("origin") not in ("manual", "project")
                            or (self.clarification_judge is not None and draft.get("origin") != "project")
                            or (self.clarification_judge is None and draft.get("origin") != "manual")
                            or draft.get("text_sha256") != sha256(draft["text"].encode("utf-8")).hexdigest()):
                        raise InvalidState("这条待核对答复已变化，请刷新。")
                    id_, reply = draft["issue_id"], draft["text"]
                    if "raw_reply" in draft or "raw_reply_sha256" in draft:
                        raw = draft.get("raw_reply")
                        if (draft.get("origin") != "project" or not isinstance(raw, str) or raw == reply
                                or draft.get("raw_reply_sha256") != sha256(raw.encode("utf-8")).hexdigest()
                                or _clarification_business_text(raw) != reply):
                            raise InvalidState("这条待核对答复的原文已变化，请重新答复。")
                elif not explicit:
                    address = _CLARIFICATION_ADDRESS.fullmatch(message)
                    if address:
                        target, reply = address["id"].upper(), address["text"].strip()
                        editing = bool(address["edit"])
                        if id_ and id_ != target:
                            target = None
                        id_ = target
                    else:
                        id_ = id_ if id_ else active
                    ambiguous = (_CLARIFICATION_OTHER_ISSUE.search(reply) or _CLARIFICATION_MULTI.search(reply) or
                                 _CLARIFICATION_MIXED.search(reply) or
                                 (address is None and (_CLARIFICATION_REVISION.search(message)
                                                       or _CLARIFICATION_PRIOR.search(message))))
                    addressed = next((i for i in spec["open_items"] if i["id"] == id_), None)
                    if (ambiguous or (deferred and not address and settings.get("issue_id") != active) or
                            (id_ is not None and not addressed) or
                            (address and not addressed) or
                            (id_ != active and (not editing or not addressed or addressed["resolution"] is None)) or
                            (editing and addressed and addressed["resolution"] is None)):
                        note = "这条消息没有明确对应一个可答复的问题。请只回答当前项；要改以前的答复，可从已答问题中选中要更正的那一项。\n" + question
                        return self._clarification_feedback(key, message, "needs_target", active, note)
                    if command is None and address is None and id_ == active and active and self.clarification_judge is not None:
                        reply = _clarification_business_text(reply)
                        projected = reply != message
                kind = _clarification_reply_kind(reply) if reply else "needs_answer"
                if explicit:
                    if confirmation != reference:
                        raise InvalidState("待确认版本已变化，请刷新再提交。")
                    if (kind != "answer" or _CLARIFICATION_OTHER_ISSUE.search(reply) or
                            _CLARIFICATION_MULTI.search(reply) or _CLARIFICATION_MIXED.search(reply) or
                            _CLARIFICATION_PRIOR.search(reply)):
                        raise InvalidReference("请给出这项业务规则的具体答复；不确定时可暂留待确认。")
                elif kind != "answer" or not id_:
                    if kind == "question":
                        note = "这项是在请你确认下面的实际规则。可用一句话回答，不必提供真实姓名或凭证；不确定可以先留着。\n" + question
                    elif kind == "confirmation_required":
                        note = "聊天里的文字不会开始开发。先答完待确认问题，再通过明确的方案确认操作继续。\n" + question
                    else:
                        kind = "needs_answer"
                        note = "这句话还不足以确定当前规则，未保存为答案。可以说明确定的做法，或先保留待确认。\n" + question
                    if draft and draft["issue_id"] == active and kind in ("needs_answer", "confirmation_required"):
                        self._update(key, clarification_pending_answer=None)
                    return self._clarification_feedback(key, message, kind, active, note)
                if confirmation != reference:
                    raise InvalidState("答复前请刷新，确认仍在同一个问题和方案版本。")
                item = next((i for i in spec["open_items"] if i["id"] == id_), None)
                if not item or (item["resolution"] is None and id_ != active):
                    raise InvalidState("请回答当前显示的待确认项，或更正已答项。")
                if draft and draft["issue_id"] != id_:
                    raise InvalidState("请先处理另一项尚未核对的拟答。")
                affinity = _clarification_affinity(reply, item, spec["open_items"])
                if affinity == "other":
                    if committing:
                        raise InvalidReference("这条拟答看起来在回答另一项，未写入方案。请按当前问题重新作答。")
                    note = ("这句话更像在回答另一项，我没有把它记入方案。"
                            "请只答下面这项，或从问题列表中明确选择要处理的一项。\n"
                            + item["question"])
                    return self._clarification_feedback(key, message, "needs_target", id_, note)
                if not committing:
                    origin = "manual"
                    note = ("这是一条人工录入的拟答，系统没有替你核对规则或保存。"
                            "请看是不是在回答下面这项，再选择保存或稍后。\n" + item["question"])
                    if self.clarification_judge is not None:
                        if judgement is not None and judgement["stamp"] != self._clarification_stamp(row, reference, item, reply, active, message):
                            raise InvalidState("核对时当前问题或方案版本已改变，请重新作答。")
                        verdict = judgement["kind"] if judgement else "unavailable"
                        if verdict != "answer":
                            if draft and draft["issue_id"] == id_:
                                self._update(key, clarification_pending_answer=None)
                            labels = {"question":"question", "pause":"confirmation_required",
                                      "revision":"needs_target","mixed":"needs_target","other":"needs_target"}
                            notices = {
                              "question":"可以先确认这项在问什么；目前没有收到可以保存的规则。",
                              "pause":"本轮保持暂停，不把这条消息当成答复。",
                              "revision":"请从已答问题中选中要更正的一项，再写出新的规则。",
                              "mixed":"这段话可能涉及多个问题或操作，请只回答下面这一项。",
                              "other":"这段话像是在回答另一项，请确认当前题。",
                              "old_rule":"请写出现行规则的具体内容，只有“按以前的规矩”还不能用于确认。",
                              "uncertain":"这项暂未明确。请把已确认的具体做法写成一句话；不确定可以先留着。",
                              "unavailable":"这次无法核对自然答复，未保存。可以稍后重答，或先保留未决。"}
                            return self._clarification_feedback(key, message, labels.get(verdict,"needs_answer"),
                                                                id_, notices[verdict]+"\n"+item["question"])
                        origin = "project"
                        note = ("先确认这项是不是你的答案。点保存后才会写入方案；"
                                "也可以改写或稍后再答。\n" + item["question"])
                    elif not explicit:
                        return self._clarification_feedback(key, message, "needs_answer", id_,
                            "当前未启用对话语义核对，未把聊天内容当作规则。请选择「回答当前问题」并写出具体答复。\n"
                            +item["question"])
                    # Topic heuristics can ask a better question, never authorize a business write.
                    # This applies to normal chat and the legacy explicit issue-id endpoint alike.
                    preview = dict(id=uuid4().hex, issue_id=id_, text=reply, confirmation=reference,
                                   text_sha256=sha256(reply.encode("utf-8")).hexdigest(), origin=origin)
                    if projected:
                        preview.update(raw_reply=message, raw_reply_sha256=sha256(message.encode("utf-8")).hexdigest())
                    return self._clarification_feedback(key, message, "preview", id_, note,
                                                        preview=preview, spec=spec if id_ == active else None)
                decisions, opened = deepcopy(spec["decisions"]), deepcopy(spec["open_items"])
                reason = _CLARIFICATION_HUMAN_SOURCE
                previous = next((d for d in decisions if d["id"] == item.get("decision_id")), None)
                old = item["resolution"]
                if old is not None:
                    if not previous or previous["reason"] != reason:
                        raise InvalidState("此项不是当前澄清中的人工答复。")
                    if old == reply:
                        self._update(key, clarification_pending_answer=None)
                        return self._clarification_feedback(key, message, "preview_cleared", id_,
                            "原答复已经是这句话，未修改方案。\n"+question)
                    ref = previous["id"]
                    previous["choice"] = reply
                else:
                    used = {d["id"] for d in decisions}
                    ref = next(f"DEC-{n:02d}" for n in range(1, len(used)+2) if f"DEC-{n:02d}" not in used)
                    cases = set(item["affected_requirement_ids"])
                    drafts = [d["id"] for d in review["drafts"] if any(
                        cases.intersection(c["requirement_ids"]) for c in d["claims"])]
                    decisions.append(dict(id=ref, scope="用户答复 · " + item["question"][:110],
                        choice=reply, reason=reason, requirement_ids=item["affected_requirement_ids"],
                        draft_ids=drafts or [d["id"] for d in review["drafts"]]))
                next(i for i in opened if i["id"] == item["id"]).update(resolution=reply, decision_id=ref)
                spec = self.workspace.reviews.clarification_change(pid, key, "save", dict(
                    **{**spec, "decisions":decisions, "open_items":opened},
                    expected_version=spec["version"]))["specification"]
                self._message(key, "user", message)
                action = "edited" if old is not None else "saved"
                self._update(key, summary=self._summary(spec), clarification_pending_answer=None,
                             clarification_exchange=dict(status=action, issue_id=item["id"], applied=True))
                self._event(key, "已更正人工答复" if old is not None else "已保存人工答复", item["question"])
                label = "已更正" if old is not None else "已保存"
                self._message(key, "steward", f"{label}这项答复。\n"+self._clarification_notice(
                    spec, _clarification_pending(row, spec), pre_groups=pre_groups))
        if command == "continue":
            self._message(key, "steward", "已核对前置澄清，开始小组讨论。方案与开工的确认仍依照本轮设置。"
                          if pre_groups else "已确认当前方案，开始编排任务。")
            self._spawn(key)
        return self.public(key)

    def _race_progress(self, key, group_id, status, step, timeout=0, draft=None):
        with self.db.tx():
            row = self._read(key)
            trail = row.setdefault("race_progress", {})
            trail[group_id] = dict(status=status, step=step, since=time(), timeout=timeout)
            if draft is not None:
                row["drafts"][group_id] = draft
            self._save(row)
            self._event(key, step, timeout=timeout)

    def _race(self, row, requirement, agent):
        key = row["id"]
        pending = iter(group for group in row["groups"] if group["id"] not in row["drafts"])
        limit = row["settings"].get("race_parallel", DEFAULT_RACE_PARALLEL)
        active, failures, invalid_drafts = {}, {}, {}
        exhausted = False

        def from_group(group):
            id_ = group["id"]
            self.discussions.material(key, id_, None, None, reset=True)
            kwargs = {"publish": lambda kind, artifact: self.discussions.material(key, id_, kind, artifact)}
            if agent:
                def call(stage, context):
                    with self.db._lock:
                        data = self._read(key).get("discussion") or {}
                        notes = [item["text"] for item in data.get("group_turns", []) if item["group_id"] == id_]
                    from .codebuddy_runtime import cli_node
                    with cli_node("workflow", key, "race:" + id_):
                        return agent(stage, {**context, "group_messages":notes[-8:]})
                kwargs["agent"] = call
                if row.get("execution_policy") == "outcome-v1" and row["settings"].get("studio"):
                    from .outcome.questions import focused_draft
                    self._race_progress(key,id_,"running",id_+" 组核对需求、风险与可验证的结果")
                    return focused_draft(row,group,requirement,call)
            return run_group(deepcopy(requirement), id_, prompt=group["prompt"], repair_draft=bool(agent), **kwargs,
                progress=lambda label, seconds=0: self._race_progress(key, id_, "running", label, seconds))["draft"]

        with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="steward-race") as pool:
            while True:
                while len(active) < limit and not exhausted:
                    with self.db.tx():
                        if self._read(key)["status"] != "running":
                            break
                        group = next(pending, None)
                        if not group:
                            exhausted = True
                            break
                        id_ = group["id"]
                        self._race_progress(key, id_, "running", id_+" 组开始出案")
                        active[pool.submit(copy_context().run, from_group, group)] = id_
                if not active:
                    break
                done, _ = wait(active, timeout=.2, return_when=FIRST_COMPLETED)
                for future in done:
                    id_ = active.pop(future)
                    try:
                        draft = future.result()
                    except AgentConfigurationError:
                        raise
                    except DraftValidationError as err:
                        invalid_drafts[id_] = str(err)[:650]
                        self._race_progress(key, id_, "failed", id_+" 组："+invalid_drafts[id_])
                    except (AgentError, DomainError, TypeError, ValueError) as err:
                        message = getattr(err, "message", str(err))[:400]
                        failures[id_] = message
                        self._race_progress(key, id_, "failed", id_+" 组："+message)
                    except Exception:
                        logging.exception("Unable to generate draft for group %s", id_)
                        failures[id_] = "执行遇到内部错误"
                        self._race_progress(key, id_, "failed", id_+" 组执行遇到内部错误")
                    else:
                        self._race_progress(key, id_, "done", id_+" 组已交案", draft=draft)
        if self._current_status(key) != "running":
            return None
        if invalid_drafts:
            detail = "；".join(f"{group} 组：{error}" for group, error in sorted(invalid_drafts.items()))
            raise InvalidState("草案定向修复后仍未通过：" + detail,
                               failure_code="DRAFT_VALIDATION_FAILED", groups=invalid_drafts)
        if failures:
            detail = "；".join(id_+" 组："+failures[id_] for id_ in sorted(failures))
            raise AgentError(detail+"。重试只会处理未交案的小组。")
        with self.db._lock:
            record = self._read(key)
            return [record["drafts"][group["id"]] for group in record["groups"]]

    def _summary(self, spec):
        return dict(version=spec["version"], markdown=spec["markdown"],
                    decisions=[dict(scope=d["scope"], choice=d["choice"], reason=d["reason"]) for d in spec["decisions"]])

    def _current_status(self, key):
        with self.db._lock:
            return self._read(key)["status"]

    def _project_guidance(self, key, project_id, role, text, stage):
        guidance = self.workspace.execution_context(project_id, role, text, stage)
        refs = context_refs(guidance)
        labels = [f"{item['id']}@v{item['version']}" for item in refs["experiences"]]
        if refs["profile"]:
            item = refs["profile"]
            labels.insert(0, f"{item['id']}@v{item['version']} {item['name']}")
        if labels:
            self._event(key, f"{'评审' if stage == 'review' else '规划'}使用项目档案或经验", "、".join(labels))
        return guidance

    @staticmethod
    def _font_bundle_problem(assets):
        if not assets:
            return "缺少 assets/fonts 下的字体与许可证"
        if not any(asset.get("kind") == "license" for asset in assets):
            return "缺少有效的字体许可证（LICENSE/LICENSE.txt/COPYING）"
        fonts = [asset for asset in assets if asset.get("kind") == "font"]
        if not fonts:
            return "缺少 TTF/OTF/TTC 字体文件"
        if not any(asset.get("cjk") for asset in fonts):
            return "字体缺少常用中文字形覆盖"
        return ""

    def _plan_baseline(self, key, pid, cfg, target, review, *, release_commit=None, profile_requirement=None):
        """Validate baseline font assets and bind the plan to the commit that contains them."""
        spec = review["specification"]
        font_ids = bundled_font_decisions(spec["decisions"])
        verifier = self.db.verifier_for(pid) if target["repo"] else None
        head = verifier.head() if verifier else ""
        if release_commit and verifier:
            if not verifier.exists(release_commit):
                raise InvalidState("找不到上一次交付的源码提交，无法建立迭代基线。")
            if head and verifier.is_ancestor(release_commit, head):
                release_commit = head
            elif head and not verifier.is_ancestor(head, release_commit):
                raise InvalidState("当前仓库与交付版本出现分歧。请先选择已合并这些改动的项目基线。")
            head = release_commit
        font_assets = []
        if font_ids:
            if not verifier:
                if cfg["mode"] == "mock":
                    self._event(key, "模拟模式跳过真实字体基线检查", "绑定真实 Git 仓库后再校验字体资源。")
                else:
                    raise InvalidState("确认规格要求随项目交付中文字体，但当前没有绑定 Git 仓库。"
                                       "请先绑定仓库并提交字体与许可证，或回到方案确认环节调整字体交付方式。",
                                       failure_code="REQUIRED_FONT_BASELINE_NO_REPO", decision_ids=font_ids)
            elif not head:
                raise InvalidState("确认规格要求随项目交付中文字体，但仓库还没有任何提交。"
                                   "请先提交字体与许可证，再重试。",
                                   failure_code="REQUIRED_FONT_ASSETS_MISSING", decision_ids=font_ids)
            else:
                font_assets = verifier.bundled_fonts(head)
                problem = self._font_bundle_problem(font_assets)
                if problem:
                    raise InvalidState(
                        f"确认规格要求随项目交付中文字体。当前 Git 基线 {head[:8]} {problem}。"
                        "请把有权分发的中文 TTF/OTF/TTC 与许可证（LICENSE、LICENSE.txt 等）提交到 "
                        "assets/fonts，或点「改为系统字体（保留当前方案）」调整字体交付方式，再继续编排。",
                        failure_code="REQUIRED_FONT_ASSETS_MISSING", decision_ids=font_ids,
                        baseline=head, assets=[asset["path"] for asset in font_assets])
        with self.db.tx():
            plan = self.workspace.plans.generate(
                review, spec["version"], profile_requirement=profile_requirement)["plan"]
            if (font_ids or release_commit) and verifier and head and plan["base_commit"] != head:
                others = []
                if plan["base_commit"]:
                    try:
                        others = [path for path in verifier.changed_paths(head, plan["base_commit"])
                                  if not path.startswith("assets/fonts/")]
                    except Exception:
                        others = []
                plan = self.db.create_plan(pid, plan["spec_ref"], head, plan["max_parallel"],
                                           plan["tasks"], plan_id=plan["id"])
                self._event(key, f"计划基线更新到 {head[:8]}",
                            ("同时包含其他改动：" + "、".join(others[:6])) if others else "基线仅包含字体资源")
        return font_assets, plan

    def _manual_spec_edit(self, key, settings, *, apply):
        settings = settings if isinstance(settings, dict) else {}
        project_id = settings.get("project_id")
        with self.review_lock, self.db.tx():
            row = self._read(key)
            if not project_id or row["project_id"] != project_id:
                raise InvalidState("当前对话与所选项目不一致。请重新选择项目。")
            project = self.workspace.project(project_id)
            spec = project["review"]["specification"]
            if not spec:
                raise InvalidState("当前项目还没有可编辑的方案。")
            if not apply:
                return self.public(key)
            expected = settings.get("expected_version")
            if type(expected) is not int or spec["version"] != expected:
                raise InvalidState("当前方案版本已变化。请重新打开编辑器，核对新版后再应用。")
            content = {name: settings.get(name, spec[name]) for name in ("decisions", "notes_markdown")}
            if all(spec[name] == value for name, value in content.items()):
                return self.public(key)
            if row["status"] in RUNNING:
                raise InvalidState("当前运行仍在推进。请暂停并等正在执行的任务收尾后，再应用这份草稿。")
            run = project["run"]
            if run and run["state"] == "active" and any(task["state"] == "running" for task in run["tasks"].values()):
                raise InvalidState("还有任务正在收尾。请等它结束后，再应用这份草稿。")
            changed_decisions = content["decisions"]
            if (changed_decisions != spec["decisions"] and isinstance(changed_decisions,list)
                    and all(isinstance(d,dict) and "id" in d and "choice" in d for d in changed_decisions)):
                content["open_items"] = sync_revised_resolutions(spec, changed_decisions)
            draft = self.workspace.reviews.change(
                project_id, "save", {**spec, **content, "expected_version":expected})["specification"]
            confirmed = self.workspace.reviews.change(
                project_id, "confirm", {"expected_version":draft["version"]}, actor="human")["specification"]
            if run and run["state"] == "active":
                self.db.stop_run(run["id"])
            delivered_commit = (row.get("delivery") or {}).get("git_commit") if row["status"] == "completed" else None
            release_commit = delivered_commit or row.get("revision_base_commit")
            release_run = row["run_id"] if delivered_commit else row.get("revision_base_run")
            previous = (project["planning"] or {}).get("plan")
            from_plan = ((run or {}).get("plan_ref") or {"id":previous["id"], "version":previous["version"]}) if previous else None
            seed = row.get("returned_plan")
            if previous and not seed:
                seed = dict(spec_version=previous["spec_ref"]["version"], tasks=previous["tasks"],
                            max_parallel=previous["max_parallel"])
            cfg = options({"gates":list(dict.fromkeys([*row["settings"]["gates"], "plan"]))}, row["settings"])
            original_decisions = {decision["id"]:decision for decision in spec["decisions"]}
            changes = [decision["id"] + " · " + decision["choice"] for decision in confirmed["decisions"]
                       if decision != original_decisions.get(decision["id"])]
            if confirmed["notes_markdown"] != spec["notes_markdown"]:
                changes.append("已更新方案补充说明。")
            feedback = dict(kind="manual_revision", reason="人工确认了编辑后的方案。",
                spec_id=spec["id"], source_version=spec["version"], version=draft["version"],
                revised_version=confirmed["version"], confirmed_version=confirmed["version"],
                source_plan=from_plan, source_run=row["run_id"], pending=False, changes=changes,
                handoff_id=uuid4().hex, created_at=time())
            self._update(key, stage="plan", status="running", gate=None, accepted=[], error=None, failure=None,
                         run_id=None, delivery=None, plan_checkpoint=None, summary=self._summary(confirmed), timeout=0,
                         revision_base_commit=release_commit, revision_base_run=release_run, settings=cfg,
                         activity="方案变更已确认，正在核对受影响的任务",
                         phase=row["phase"] + (row["status"] == "completed"),
                         planning_calls=0 if row["status"]=="completed" else row.get("planning_calls",0),
                         planning_seconds=0 if row["status"]=="completed" else row.get("planning_seconds",0), returned_plan=seed,
                         spec_return=feedback, retries={}, stage_retries={}, verification_reviews={},
                         windows_build_signature=None, windows_build_commit=None, manual_verification=None)
            self._message(key, "steward", f"已确认新版方案 v{confirmed['version']}，正在核对受影响的任务。")
        self._spawn(key)
        return self.public(key)

    def _switch_to_system_fonts(self, key):
        """Rewrite bundled-font decisions to system fonts and replan without restarting the race."""
        with self.review_lock, self.db.tx():
            row = self._read(key)
            if row["status"] != "failed" or row["stage"] != "plan":
                raise InvalidState("只有任务分解失败时才能改为系统字体。")
            pid = row["project_id"]
            if not pid:
                raise InvalidState("这一轮还没有关联项目，不能修改字体交付方式。")
            review = self.workspace.reviews.snapshot(self.workspace.reviews.get(pid))
            spec = review["specification"]
            if not spec or spec["status"] != "confirmed":
                raise InvalidState("当前没有可修改的确认版方案。")
            decisions, changed = system_font_decisions(spec["decisions"])
            if not changed:
                raise InvalidState("当前方案没有随包字体决策，可直接重试。")
            items = sync_revised_resolutions(spec, decisions)
            content = dict(
                markdown=render_spec_markdown(review["requirement"], decisions, items,
                                               spec.get("notes_markdown", "")),
                decisions=decisions,
                open_items=items,
                notes_markdown=spec.get("notes_markdown", ""),
                expected_version=spec["version"])
            saved = self.workspace.reviews.change(pid, "save", content, actor="steward")
            new_spec = saved["specification"]
            if new_spec["status"] != "confirmed":
                self.workspace.reviews.change(pid, "confirm",
                                              {"expected_version": new_spec["version"]}, actor="steward")
            row.update(stage="plan", status="running", gate=None, error=None, failure=None,
                       plan_checkpoint=None, summary=None, timeout=0,
                       activity="已改为系统字体，重新编排")
            self._save(row)
        self._message(key, "steward", "已把字体交付改为系统字体，并生成新的方案版本。正在重新编排。")
        self._spawn(key)
        return self.public(key)

    def _return_spec(self, key, pid, version, reason, tasks, *, source_plan=None, parallel=None):
        with self.review_lock, self.db.tx():
            row = self._read(key)
            if row["status"] != "running":
                return
            if source_plan and not self._review_source_current(key, pid, source_plan):
                return
            project = self.workspace.project(pid)
            spec = project["review"]["specification"]
            if spec["version"] != version:
                raise InvalidState("复核期间方案已变化，请按新版重新编排。")
            notes = (spec.get("notes_markdown") or "") + f"\n\n### 任务分解退回方案 v{version}\n\n{reason}"
            draft = self.workspace.reviews.change(pid, "save", {**spec, "expected_version":version,
                "notes_markdown":notes.strip()}, actor="steward")["specification"]
            count = (row.get("spec_return") or {}).get("count", 0) + 1
            manual = count > 2
            saved_plan = (project["planning"] or {}).get("plan")
            if not source_plan and saved_plan and saved_plan["spec_ref"]["version"] == version:
                source_plan = {"id": saved_plan["id"], "version": saved_plan["version"]}
            feedback = dict(reason=reason, tasks=[{k:t[k] for k in ("id","title","completion_condition") if k in t}
                for t in tasks], source_version=version, spec_id=spec["id"], version=draft["version"],
                source_plan=source_plan, count=count, pending=not manual,
                handoff_id=uuid4().hex, created_at=time())
            if manual and "spec" not in row["settings"].get("gates", []):
                confirmed = self.workspace.reviews.change(
                    pid, "confirm", {"expected_version": draft["version"]}, actor="steward")["specification"]
                self._update(key, spec_return=None, stage="plan", status="running", gate=None,
                             returned_plan=dict(spec_version=confirmed["version"], tasks=tasks,
                                                max_parallel=parallel),
                             plan_checkpoint=dict(spec_version=confirmed["version"], source_plan=source_plan,
                                                  tasks=tasks, feedback=reason, require_change=True),
                             accepted=[], summary=self._summary(confirmed), timeout=0)
                self._event(key, "自动确认修订方案，转为计划修复", reason)
                self._message(key, "steward",
                              f"方案 v{draft['version']} 已自动确认；任务分解的冲突转为计划修复，不再等待人工确认。")
                self._spawn(key)
                return
            self._update(key, spec_return=feedback, stage="confirm" if manual else "decisions",
                         status="gate" if manual else "running", gate="spec" if manual else None,
                         returned_plan=dict(spec_version=version, tasks=tasks, max_parallel=parallel),
                         plan_checkpoint=None, accepted=[], summary=self._summary(draft), timeout=0)
            self._event(key, "任务分解已将具体问题交回方案主理人", reason)
            next_step = "请在方案页调整后确认。" if manual else "我会按这条意见修改方案，再交回任务分解复核。"
            self._message(key, "steward", f"任务分解退回了方案 v{version}。{reason}\n{next_step}")

    def _begin_project_revision(self, key, message, *, deadline=None, follow_gates=False, interface=None,
                                expected_spec=None, steward_context=None):
        with self.review_lock, self.db.tx():
            row = self._read(key)
            if expected_spec is not None and (row.get("gate") != "spec" or row["status"] != "gate"
                                              or self._confirmation_ref(row, "spec") != expected_spec):
                raise VersionConflict("该方案已有更新，已保留新稿。请在当前版本核对要修改的内容。")
            if deadline is not None and (row["status"] != "completed" or row.get("next_iteration_at") != deadline):
                return self.public(key)
            if row["status"] in RUNNING:
                raise InvalidState("请先暂停当前流程，等正在运行的任务收尾后再修改方案。")
            project = self.workspace.project(row["project_id"])
            run = project["run"]
            asks_first = deadline is None and classify_process_cue(message) == ASK_FIRST
            if asks_first and run and run["state"] == "active":
                raise InvalidState("本项目已有活动运行，暂不能另起带前置澄清的下一轮。")
            if run and run["state"] == "active":
                if any(task["state"] == "running" for task in run["tasks"].values()):
                    raise InvalidState("还有任务正在收尾。请等到任务停止后再提交修改。")
                self.db.stop_run(run["id"])
            spec = project["review"]["specification"]
            feedback = dict(reason=message, tasks=[], source_version=spec["version"], spec_id=spec["id"],
                            version=spec["version"], source_run=row["run_id"], count=0, pending=True,
                            kind="revision", requested_by="steward" if deadline is not None else "user",
                            handoff_id=uuid4().hex, created_at=time())
            if steward_context is not None:
                self._message(key, "user", message)
                if steward_context:
                    feedback["discussion_context"] = steward_context
            if run:
                feedback["source_plan"] = run["plan_ref"]
            elif project["planning"]:
                previous = project["planning"]["plan"]
                feedback["source_plan"] = {"id": previous["id"], "version": previous["version"]}
            delivered_commit = (row.get("delivery") or {}).get("git_commit") if row["status"] == "completed" else None
            release_run, release_commit = self._iteration_base(row, row["run_id"])
            if delivered_commit:
                release_run, release_commit = row["run_id"], delivered_commit
            if interface in ("web","cli"):
                feedback["interface"] = interface
            if release_run and release_commit:
                feedback["source_run"] = release_run
            settings = row["settings"]
            if asks_first:
                return self._begin_revision_ask_first(row, project, message, feedback=feedback,
                    release_run=release_run, release_commit=release_commit)
            if row.get("execution_policy")=="outcome-v1":
                settings = options({"gates":list(dict.fromkeys([*settings["gates"],"spec"]))},settings)
            elif not settings.get("goal_only") and not follow_gates and deadline is None:
                settings = options({"gates": list(dict.fromkeys([*settings["gates"], "spec", "plan"]))},settings)
            self._update(key, stage="decisions", status="running", gate=None, error=None, failure=None,
                         revision_intake=None, intake_stage=None, clarification_hold=False, clarification_scope=None,
                         spec_return=feedback, settings=settings, accepted=[], run_id=None, delivery=None, next_iteration_at=None,
                         phase=row["phase"] + (row["status"] == "completed"),
                         planning_calls=0 if row["status"]=="completed" else row.get("planning_calls",0),
                         planning_seconds=0 if row["status"]=="completed" else row.get("planning_seconds",0),
                         returned_plan=None,
                         revision_base_commit=release_commit, revision_base_run=release_run,
                         plan_checkpoint=None, retries={}, stage_retries={}, verification_reviews={}, recovery_replans=0,
                         windows_build_signature=None, windows_build_commit=None, manual_verification=None,
                         activity="正在根据你的要求修订当前项目方案", timeout=0)
            self._message(key, "steward", f"从交付版本继续，下一轮目标：{message}" if deadline is not None
                          else f"已收到修改。我会从本项目方案 v{spec['version']} 继续。")
        self._spawn(key)
        return self.public(key)

    def _begin_revision_ask_first(self, row, project, request, *, feedback, release_run, release_commit):
        key, pid = row["id"], row["project_id"]
        base = project["review"]["specification"]
        if row["status"] != "completed" or not base or base["status"] != "confirmed":
            raise InvalidState("请从已交付的这一轮发起需要前置澄清的下一版。")
        if project["target"]["repo"]:
            verifier = self.db.verifier_for(pid)
            if not (release_run and release_commit and verifier and verifier.exists(release_commit)):
                raise InvalidState("暂时找不到已交付的父运行和提交，未开始新一轮。")
        if release_run:
            ref = self.workspace.run(pid, release_run)["plan_ref"]
            plan = self.db.get_plan(pid, ref["id"], ref["version"])["plan"]
            anchor = plan["spec_ref"]
            base = self.workspace.reviews.version(pid, anchor["id"], anchor["version"])
            if base["status"] != "confirmed":
                raise InvalidState("交付所绑定的规格并未确认，未开始下一版。")
            feedback.update(source_plan=ref, source_version=base["version"], spec_id=base["id"])
        current = project["review"]["requirement"]
        markdown = current["markdown"] + "\n\n## 本轮新增或覆盖的要求\n\n" + request
        if len(markdown.encode("utf-8")) > MAX_INPUT_BYTES:
            raise InvalidReference("迭代需求超过 1 MB（UTF-8），请简化本轮修改。")
        requirement = build_snapshot(markdown, current["id"], current["version"] + 1)
        if requirement["items"][:len(current["items"])] != current["items"]:
            raise InvalidState("上一版需求无法原样继承，已保留交付记录。")
        delta = [item["id"] for item in requirement["items"][len(current["items"]):]]
        if not delta:
            raise InvalidReference("请先写出本轮想改的内容，再说明需要先澄清。")
        context = dict(base_version=base["version"], base_run=release_run, delta_requirement_ids=delta,
            request=request, base_decisions=[{k:d[k] for k in ("id","scope","choice","requirement_ids")}
                                            for d in base["decisions"]])
        cfg = options({"gates":list(dict.fromkeys([*row["settings"]["gates"],"spec","plan"])),
                       "goal_only":False,"discussion_mode":"poker"},row["settings"])
        archive = row.get("discussion_archive") or []
        if row.get("discussion"):
            archive = [*archive,row["discussion"]]
        prior = deepcopy(self.workspace.reviews.get(pid))
        try:
            draft = self.workspace.reviews.begin_revision_intake(pid, key, requirement, context,
                self._intake_goal_decisions(requirement))["specification"]
            self._update(key, stage="intake", status="running", gate=None, error=None, failure=None,
                         settings=cfg, phase=row["phase"]+1, markdown=markdown,
                         spec_return={**feedback,"version":draft["version"],"pending":False},
                         clarification_hold=True, clarification_scope=ASK_FIRST, intake_stage="pending",
                         revision_intake=context, intake_answers=[], clarification_deferred=[],
                         clarification_pending_answer=None, clarification_exchange=None,
                         accepted=[], confirmed_versions={}, reviewed_plan=None,
                         run_id=None, delivery=None, next_iteration_at=None, returned_plan=None, plan_checkpoint=None,
                         revision_base_commit=release_commit, revision_base_run=release_run, summary=self._summary(draft),
                         discussion=None, discussion_archive=archive, groups=[], drafts={}, race_progress={},
                         retries={}, stage_retries={}, verification_reviews={}, recovery_replans=0, manual_debug=False,
                         windows_build_signature=None, windows_build_commit=None, manual_verification=None,
                         activity="从已交付版本继续：先澄清本轮改动", timeout=0)
            self._event(key,"从已交付版本继续，先澄清本轮改动",f"保留已有交付，父规格 v{base['version']}。")
            self._message(key,"steward","我会先问这次改动中仍需要你决定的规则，之前已确认且没改的不用重答。"
                          "答完后重新分组讨论，方案和开工分别确认。")
        except BaseException:
            self.workspace.reviews.projects[pid] = prior
            raise
        self._spawn(key)
        return self.public(key)

    def _iteration_base(self, row, source_run=None):
        pid = row["project_id"]
        if not pid:
            return None, None
        verifier = self.db.verifier_for(pid)
        if not verifier:
            return None, None
        candidates = [(row.get("revision_base_run"), row.get("revision_base_commit"))]
        candidates.extend((release["run_id"], release.get("git_commit"))
                          for release in self.workspace.delivery.releases(pid))
        for run_id, commit in candidates:
            if commit and verifier.exists(commit):
                return run_id, commit
        if not source_run:
            return None, None
        commits = [item["commit_sha"] for item in self.db.db.execute(
            "SELECT DISTINCT commit_sha FROM artifacts WHERE run_id=? AND status='approved' AND commit_sha IS NOT NULL",
            (source_run,))]
        if commits and all(verifier.exists(commit) for commit in commits):
            for commit in commits:
                if all(verifier.is_ancestor(previous, commit) for previous in commits):
                    return source_run, commit
        return None, None

    def _inherit_project_spec(self, key, message, *, goals_only=False):
        with self.review_lock, self.db.tx() as db:
            row = self._read(key)
            restart = self.public(key).get("restart")
            if not restart:
                raise InvalidState("请等本轮任务收尾后，再从上一版继续迭代。")
            pid = row["project_id"]
            versions = self.workspace.reviews.get(pid)["versions"]
            base = next((spec for spec in reversed(versions) if spec["status"] == "confirmed"), None)
            if base is None:
                raise InvalidState("这个项目还没有确认过方案。可以先在方案页确认当前草稿。")
            previous = row.get("spec_return") or {}
            kind = "product_goals" if goals_only else "inheritance"
            user_goals = []
            if goals_only:
                user_messages = {entry["text"].strip() for entry in row["messages"] if entry["role"] == "user"}
                user_goals = list(dict.fromkeys(
                    entry["reason"] for entry in row.get("spec_handoffs", []) if entry.get("kind") == "revision"
                    and (entry.get("requested_by") == "user" or entry.get("reason","").strip() in user_messages)))
            if (previous.get("kind") == kind and previous.get("source_version") == base["version"]
                    and (not goals_only or previous.get("user_goals", []) == user_goals)
                    and previous.get("revised_version") == restart["spec_version"]
                    and row["gate"] == "spec"):
                run_id, commit = self._iteration_base(row, previous.get("source_run"))
                self._update(key, revision_base_run=run_id, revision_base_commit=commit)
                note = f"后续编排接着 {run_id} 的源码提交 {commit[:7]} 做。" if commit else "本项目还未找到可直接接续的代码提交。"
                self._message(key, "steward", f"草稿 v{restart['spec_version']} 等待方案确认。{note}")
                return self.public(key)

            latest_run = self.workspace.project(pid)["run"]
            if latest_run and latest_run["state"] == "active":
                if any(task["state"] == "running" for task in latest_run["tasks"].values()):
                    raise InvalidState("还有任务正在收尾，结束后即可沿用上一版。")
                self.db.stop_run(latest_run["id"])

            plan_row = db.execute(
                "SELECT id, version FROM plans WHERE project_id=? AND spec_id=? AND spec_version=? "
                "ORDER BY rowid DESC LIMIT 1", (pid, base["id"], base["version"])).fetchone()
            source_plan = dict(plan_row) if plan_row else None
            source_run = None
            plan_seed = None
            if source_plan:
                parent = db.execute(
                    "SELECT runs.id, runs.plan_id, runs.plan_version FROM runs JOIN plans ON "
                    "plans.project_id=runs.project_id AND plans.id=runs.plan_id AND plans.version=runs.plan_version "
                    "WHERE runs.project_id=? AND plans.spec_id=? AND plans.spec_version=? ORDER BY runs.rowid DESC LIMIT 1",
                    (pid, base["id"], base["version"])).fetchone()
                if parent:
                    source_run = parent["id"]
                    source_plan = dict(id=parent["plan_id"], version=parent["plan_version"])
                plan = self.db.get_plan(pid, source_plan["id"], source_plan["version"])["plan"]
                plan_seed = dict(spec_version=base["version"], tasks=plan["tasks"], max_parallel=plan["max_parallel"])
            action = "product-goals" if goals_only else "inherit-version"
            spec = self.workspace.reviews.change(pid, action, {
                "expected_version": restart["spec_version"], "spec_id": base["id"], "base_version": base["version"],
                "user_goals": user_goals,
            }, actor="steward")["specification"]
            archive = row.get("discussion_archive") or []
            if row.get("discussion"):
                archive = [*archive, row["discussion"]]
            base_run, base_commit = self._iteration_base(row, source_run)
            overrides = {"gates": list(dict.fromkeys([*row["settings"]["gates"], "spec", "plan"]))}
            if goals_only:
                overrides.update(goal_only=True, delivery_strategy="minimum")
            cfg = options(overrides, row["settings"])
            feedback = dict(kind=kind, handoff_id=uuid4().hex, created_at=time(), reason=message,
                            spec_id=spec["id"], source_version=base["version"], version=spec["version"],
                            revised_version=spec["version"], pending=False, source_plan=source_plan,
                            source_run=base_run or source_run, user_goals=user_goals,
                            changes=["保留原始需求与用户追加的迭代要求"] if goals_only else ["沿用已确认方案的需求和决定"])
            self._update(key, stage="confirm", status="gate", gate="spec", phase=row["phase"] + 1,
                         accepted=[], confirmed_versions={}, settings=cfg, spec_return=feedback,
                         discussion=None, discussion_archive=archive, returned_plan=None if goals_only else plan_seed,
                         plan_checkpoint=None, run_id=None, delivery=None, next_iteration_at=None, error=None,
                         failure=None, retries={}, stage_retries={}, verification_reviews={}, recovery_replans=0,
                         windows_build_signature=None, windows_build_commit=None, manual_verification=None,
                         revision_base_commit=base_commit, revision_base_run=base_run,
                         summary=self._summary(spec), activity="已沿用上版方案，等待确认新草稿", timeout=0)
            run_note = f"后续编排接着 {base_run} 的源码提交 {base_commit[:7]} 做。" if base_commit else (
                "项目仓库里尚未找到可直接接续的产物提交。" if self.db.verifier_for(pid) else "")
            receipt = (f"已从原需求整理目标卡 v{spec['version']}。" if goals_only else
                       f"已沿用确认版 v{base['version']} 创建草稿 v{spec['version']}。")
            self._event(key, receipt, run_note)
            self._message(key, "steward", receipt +
                          f"{run_note}请在「约束规格」查看并确认草稿，再进入编排。")
        return self.public(key)

    def _repair_returned_spec(self, row, agent):
        key, pid, feedback = row["id"], row["project_id"], row["spec_return"]
        with self.review_lock:
            review = self.workspace.project(pid)["review"]
        spec = review["specification"]
        if spec["version"] != feedback["version"]:
            raise InvalidState("退回的草稿已被编辑，请确认最新方案后重新编排。")
        if (feedback.get("kind") == "revision" and row["settings"].get("studio")
                and row.get("execution_policy")=="outcome-v1"):
            from .studio.revisions import revise
            return revise(self,row,agent,review)
        if feedback.get("kind") == "revision" and row["settings"].get("goal_only"):
            with self.review_lock, self.db.tx():
                if self._current_status(key) != "running":
                    return
                used = {item["id"] for item in spec["decisions"]}
                id_ = next(f"DEC-{n:02d}" for n in range(1,len(used)+2) if f"DEC-{n:02d}" not in used)
                addition = dict(id=id_, scope="本轮改进", choice=feedback["reason"],
                                reason="用户选择的本轮目标", draft_ids=[],
                                requirement_ids=[review["requirement"]["items"][0]["id"]])
                saved = self.workspace.reviews.change(pid, "save", {**spec, "expected_version":spec["version"],
                    "decisions":[*spec["decisions"],addition]}, actor="steward")["specification"]
                self._update(key,stage="confirm",summary=self._summary(saved), spec_return={
                    **feedback,"pending":False,"revised_version":saved["version"],"changes":[feedback["reason"]]})
            return
        if not agent:
            raise InvalidState("方案退回意见已保存，请配置模型后重试，或在方案页修改。")
        revision = feedback.get("kind") == "revision"
        self._event(key, "主理人正在修订当前项目方案" if revision else "主理人正在按任务分解意见修改方案",
                    feedback["reason"], MODEL_TIMEOUT_SECONDS)
        result = agent("spec_repair", dict(request_kind="user_revision" if revision else "plan_feedback",
            review_feedback=feedback["reason"], tasks=feedback["tasks"],
            requirement=review["requirement"], specification=spec, user_choice=feedback.get("user_choice"),
            existing_product=self._existing_product(row) if revision else None,
            current_iteration_goal=feedback["reason"] if revision else None,
            guidance="本轮以 current_iteration_goal 为准。历史理由是背景，勿重复上一轮改动。只需修订产品目标与验收结果。" if revision else ""))
        question = result.get("question") if isinstance(result, dict) else None
        changes = result.get("changes") if isinstance(result, dict) else None
        decisions = [dict(d) for d in spec["decisions"]]
        by_id = {d["id"]:d for d in decisions}
        requirements = {item["id"] for item in review["requirement"]["items"]}
        applied = []
        if not (isinstance(question,str) and question.strip()):
            if not isinstance(changes,list) or not changes:
                raise InvalidState("方案修订没有给出可应用的修改，退回意见已保留。")
            for change in changes:
                if not isinstance(change,dict):
                    raise InvalidState("方案修订格式有误。")
                decision = by_id.get(change.get("id"))
                choice, why = change.get("choice"), change.get("reason")
                if revision and change.get("id") is None:
                    scope, refs = change.get("scope"), change.get("requirement_ids")
                    if (not isinstance(scope, str) or not scope.strip() or not isinstance(refs, list)
                            or not refs or any(not isinstance(ref, str) or ref not in requirements for ref in refs)):
                        raise InvalidState("新增决定需要条目名称和有效的需求来源。")
                    number = next(n for n in range(1, len(by_id) + 2) if f"DEC-{n:02d}" not in by_id)
                    decision_id = f"DEC-{number:02d}"
                    sources = [draft["id"] for draft in review["drafts"]
                               if any(set(refs).intersection(claim["requirement_ids"]) for claim in draft["claims"])]
                    decision = dict(id=decision_id, scope=scope.strip(), choice="", reason="",
                                    requirement_ids=list(dict.fromkeys(refs)),
                                    draft_ids=sources or [draft["id"] for draft in review["drafts"]])
                    decisions.append(decision)
                    by_id[decision_id] = decision
                if (not decision or decision["id"] in applied or not all(isinstance(v,str) and v.strip() for v in (choice,why))
                        or choice.strip() == decision["choice"]):
                    raise InvalidState("方案修订必须引用现有决定，并给出实际变化和理由。")
                decision.update(choice=choice.strip(), reason=why.strip())
                applied.append(decision["id"])
        with self.review_lock, self.db.tx():
            current = self._read(key)
            if current["status"] != "running" or current["stage"] != "decisions":
                return
            if self.workspace.project(pid)["review"]["specification"]["version"] != spec["version"]:
                raise InvalidState("修订期间方案已变化，请确认最新方案。")
            if not applied:
                self._update(key, stage="confirm", status="gate", gate="spec",
                             spec_return={**feedback,"pending":False,"question":question.strip()})
                self._message(key,"steward",f"{feedback['reason']}\n{question}")
                return
            saved = self.workspace.reviews.change(pid, "save", {**spec, "decisions":decisions,
                "open_items":sync_revised_resolutions(spec, decisions),
                "expected_version":spec["version"]}, actor="steward")["specification"]
            plan_seed = current.get("returned_plan")
            if revision and not current.get("revision_base_commit") and set(applied) <= {decision["id"] for decision in spec["decisions"]}:
                latest = self.workspace.plans.latest(pid)
                if latest:
                    plan = latest["plan"]
                    plan_seed = dict(spec_version=plan["spec_ref"]["version"], tasks=plan["tasks"],
                                     max_parallel=plan["max_parallel"])
            self._update(key, stage="confirm", returned_plan=plan_seed,
                         spec_return={**feedback,"pending":False, "revised_version":saved["version"],
                         "changes":[f"{i}：{by_id[i]['choice']}" for i in applied]},
                         summary=self._summary(saved))
            self._message(key,"steward",f"已将修改写入方案 v{saved['version']}。\n" +
                          "\n".join(f"{i}：{by_id[i]['choice']}" for i in applied))

    def _review_source_current(self, key, pid, source_plan):
        with self.db.tx():
            current = self._read(key)
            if current["status"] != "running" or current["stage"] != "plan":
                return False
            latest = self.workspace.plans.latest(pid)
            plan = latest["plan"] if latest else None
            spec = self.workspace.reviews.get(pid)["versions"][-1]
            if plan and (plan["id"], plan["version"]) == (source_plan["id"], source_plan["version"]):
                if spec["status"] == "confirmed" and plan["spec_ref"] == {"id":spec["id"], "version":spec["version"]}:
                    return True
            self._event(key, "复审期间工作流或方案已更新，等待当前版本")
            self._update(key, stage="start", plan_checkpoint=None)
            return False

    @staticmethod
    def _rebind_returned_tasks(tasks, spec):
        decisions = {item["id"]:set(item["requirement_ids"]) for item in spec["decisions"]}
        pending = {item["id"]:set(item["affected_requirement_ids"]) for item in spec["open_items"]
                   if item["blocking"] and item["resolution"] is None}
        rebound = []
        for task in tasks:
            req_ids = set(task["requirement_ids"])
            decision_ids = [id_ for id_ in task["decision_ids"] if id_ in decisions]
            decision_ids.extend(id_ for id_, refs in decisions.items() if id_ not in decision_ids and refs & req_ids)
            open_ids = [id_ for id_ in task["open_item_ids"] if id_ in pending]
            if task["phase"] == "development":
                open_ids.extend(id_ for id_, refs in pending.items() if id_ not in open_ids and refs & req_ids)
            rebound.append(dict(task, decision_ids=decision_ids, open_item_ids=open_ids))
        return rebound

    def _delivery_scope(self, key, review, agent):
        spec = review["specification"]
        requirements = review["requirement"]["items"]
        with self.db._lock:
            row = self._read(key)
        existing = row.get("delivery_scope")
        if existing and existing["spec_version"] == spec["version"]:
            return existing
        known = {item["id"]:item for item in requirements}
        revision = row.get("spec_return") or {}
        if row["settings"].get("goal_only"):
            kept = {item["id"]: item["text"] for item in requirements}
            goal = revision.get("reason") if revision.get("kind") == "revision" else None
            if goal:
                first = requirements[0]["id"]
                kept[first] += "\n本轮追加目标：" + goal
            scope = {"spec_version": spec["version"], "path": (goal or requirements[0]["text"])[:300],
                     "items": kept, "backlog": []}
            self._update(key, delivery_scope=scope)
            return scope
        choice = agent("minimum_delivery", {"requirements":requirements,"confirmed_decisions":spec["decisions"],
                      "iteration_goal":revision.get("reason") if revision.get("kind")=="revision" else None,
                      "prior_delivery_scope":existing}) if agent else {}
        choice = choice if isinstance(choice,dict) else {}
        items = choice.get("items")
        kept = {}
        if isinstance(items,list):
            for item in items:
                if (isinstance(item,dict) and isinstance(item.get("id"),str) and item["id"] in known
                        and isinstance(item.get("scope"),str) and item["scope"].strip()):
                    kept[item["id"]] = item["scope"].strip()[:1200]
        if not kept:
            first = requirements[0]
            kept = {first["id"]:first["text"]}
        for item in requirements:
            if re.search(r"首版必须|首轮必须|必须首版|必须首轮",item["text"]):
                kept[item["id"]] = item["text"]
        backlog = [f'{item["id"]} · {item["title"]}' for item in requirements if item["id"] not in kept]
        if isinstance(choice.get("backlog"),list):
            backlog.extend(item.strip()[:300] for item in choice["backlog"] if isinstance(item,str) and item.strip())
        path = choice.get("path")
        path = path.strip()[:300] if isinstance(path,str) and path.strip() else next(iter(kept.values()))[:300]
        scope = {"spec_version":spec["version"],"path":path,"items":kept,"backlog":list(dict.fromkeys(backlog))[:30]}
        self._update(key,delivery_scope=scope)
        return scope

    def _repo_brief(self, pid, target):
        """Give planning/review the real repository shape, not just task prose."""
        repo = (target or {}).get("repo")
        if not repo:
            return None
        root = Path(repo)
        if not (root / ".git").exists():
            return None
        try:
            files = self.db.verifier_for(pid)._git("-c", "core.quotepath=false",
                                                  "ls-files", "-z").split("\0")
        except Exception:
            files = []
        files = [path for path in files if path][:120]
        tests = [path for path in files if path.startswith(("tests/", "test/"))
                 or ".test." in path or path.endswith("_test.py")]
        snippets = {}
        for name in ("package.json", "requirements.txt", "pyproject.toml", "README.md"):
            path = root / name
            if path.is_file():
                snippets[name] = path.read_text(encoding="utf-8", errors="replace")[:4000]
        try:
            log = self.db.verifier_for(pid)._git("log", "--oneline", "-5")
        except Exception:
            log = ""
        return dict(root=str(root), files=files, tests=tests[:40], snippets=snippets,
                    git_log=log[-3000:],
                    instruction="优先复用已有接口、脚本和测试；只对本轮改动安排必要回归。")

    def _agent_stage(self, agent, stage, context):
        if stage == "steward_plan_repair":
            guidance = repair_guidance(context.get("tasks"))
            if guidance:
                context = {**context, "qa_repair_contract": guidance}
        if (isinstance(agent, ChatAgent) or getattr(agent, "supports_project_tools", False)) and stage in (
                "steward_plan", "steward_plan_repair", "steward_review"):
            return agent.call_with_tools(stage, context)
        return agent(stage, context)

    def _fresh_returned_plan_request(self, job, pid, data, agent):
        # Only isolated test supervisors set this variable. A client cannot request it.
        authorization = os.environ.get("SE_AGENT_QA_RETURNED_PLAN")
        if (not authorization or not linux_qa_active() or not job.get("returned_plan")
                or job.get("plan_checkpoint") or not authorization.startswith(pid + ":")):
            return False
        feedback = job.get("spec_return") or {}
        ref = feedback.get("source_plan") or {}
        saved = self.db.db.execute(
            "SELECT project_id,id,version,spec_id,spec_version FROM plans WHERE project_id=? AND id=? AND version=?",
            (pid, ref.get("id"),ref.get("version"))).fetchone()
        source = (dict(project_id=saved["project_id"],id=saved["id"],version=saved["version"],
                       spec_ref=dict(id=saved["spec_id"],version=saved["spec_version"])) if saved else None)
        old_confirmed = bool(source and any(
            s["status"] == "confirmed" and {"id":s["id"],"version":s["version"]} == source["spec_ref"]
            for s in self.workspace.reviews.get(pid)["versions"]))
        runs = bool(self.db.db.execute("SELECT 1 FROM runs WHERE project_id=? LIMIT 1",(pid,)).fetchone())
        releases = bool(self.workspace.delivery.releases(pid))
        historic_approval = any(r.get("project_id")==pid and (
            r.get("reviewed_plan") or (r.get("confirmed_versions") or {}).get("plan") or "plan" in r.get("accepted",[])
            or any(e.get("title")=="计划复核通过" for e in r.get("events",[])))
            for r in self._all())
        result = fresh_returned_plan_eligible(job,data,source,authorization,runs=runs,
            releases=releases, agent_ready=bool(agent and data["target"]["repo"] and not historic_approval),
            old_confirmed=old_confirmed)
        if not result["propose_replan"]:
            raise InvalidState("隔离复验不能证明旧退回草稿可重新编排；保留原计划及门禁。")
        return True

    def _amendment_snapshot(self, row, wanted):
        pid = wanted["project_id"]
        if row.get("project_id") != pid or row.get("run_id") or self.db.db.execute(
                "SELECT 1 FROM runs WHERE project_id=? AND state='active'", (pid,)).fetchone():
            raise InvalidState("只能复核当前项目尚未开工的计划。")
        gate = row.get("decomposition_gate") or {}
        spec = self.workspace.reviews.get(pid)["versions"][-1]
        if (gate.get("spec_ref") != wanted["spec_ref"] or gate.get("plan_id") != wanted["source_plan"]["id"]
                or gate.get("verified_plan") != wanted["source_plan"] or row.get("reviewed_plan") != wanted["source_plan"]
                or spec.get("status") != "confirmed" or plan_amendment.ref(spec) != wanted["spec_ref"]):
            raise VersionConflict("原计划、复核记录或确认规格已变化。")
        latest = self.workspace.plans.latest(pid)
        if not latest or plan_amendment.ref(latest["plan"]) != wanted["draft_plan"]:
            raise VersionConflict("当前草稿已变化，请重新核对。")
        old = self.db.get_plan(pid, wanted["source_plan"]["id"], wanted["source_plan"]["version"])["plan"]
        new = latest["plan"]
        delta = plan_amendment.completion_delta(old,new)
        signature = plan_amendment.digest([spec,old,new])
        return spec,delta,signature

    def _amendment_view(self, row):
        record = row.get("plan_amendment") or {}
        gate = row.get("decomposition_gate") or {}
        if row.get("run_id") or not row.get("project_id") or not gate.get("verified_plan"):
            return None
        if row["stage"] == "plan" and record.get("state") in ("queued", "reviewing"):
            return {"state":"reviewing"}
        if (row["status"],row["stage"],row["gate"]) != ("gate","start","plan"):
            return None
        latest = self.workspace.plans.latest(row["project_id"])
        if not latest:
            return None
        draft, old = plan_amendment.ref(latest["plan"]), gate["verified_plan"]
        if draft["id"] != old["id"] or draft["version"] <= old["version"]:
            return None
        bind = dict(project_id=row["project_id"],spec_ref=gate["spec_ref"],source_plan=old,draft_plan=draft)
        try:
            _,changes,_ = self._amendment_snapshot(row,bind)
        except DomainError as exc:
            return {"state":"blocked", "message":str(exc)}
        if record.get("binding") == bind and record.get("state") == "rejected":
            return {"state":"rejected", "message":record["message"]}
        return {"state":"ready", "binding":bind, "changed_tasks":[r["task_id"] for r in changes]}

    def request_plan_amendment(self, key, payload):
        wanted = plan_amendment.parse(payload)
        with self.review_lock, self.db.tx():
            row = self._read(key)
            if row.get("project_id") != wanted["project_id"]:
                raise InvalidState("草稿不属于这次主理工作。")
            status = row.get("plan_amendment") or {}
            latest = self.workspace.plans.latest(row["project_id"])
            if (status.get("binding") == wanted and latest
                    and plan_amendment.ref(latest["plan"]) == wanted["draft_plan"]):
                spec=self.workspace.reviews.get(row["project_id"])["versions"][-1]
                if (row.get("run_id") or spec.get("status")!="confirmed"
                        or plan_amendment.ref(spec)!=wanted["spec_ref"]):
                    raise VersionConflict("运行或规格已更新，不能复用过期的复核请求。")
                return self.public(key)
            if (row["status"],row["stage"],row["gate"]) != ("gate","start","plan"):
                raise InvalidState("仅在当前待开工门复核已保存的修改。")
            if not self.agent():
                raise InvalidState("请先配置独立规划复核所用模型；不会从草稿开工。")
            _,_,signature = self._amendment_snapshot(row,wanted)
            settings = options({"gates":list(dict.fromkeys([*row["settings"]["gates"],"plan"]))},row["settings"])
            self._update(key, settings=settings, status="running", stage="plan", gate=None,
                         accepted=[g for g in row["accepted"] if g!="plan"],
                         confirmed_versions={k:v for k,v in row.get("confirmed_versions",{}).items() if k!="plan"},
                         plan_checkpoint={"amendment_review":True},
                         plan_amendment=dict(binding=wanted, signature=signature, state="queued"),
                         activity="只复核已保存的任务验收修改", activity_at=time(), timeout=0)
        self._spawn(key)
        return self.public(key)

    def _amendment_only(self, key, agent):
        def close(row, record, ok=False, reason=""):
            fields=dict(stage="start", status="gate", gate="plan", plan_checkpoint=None,
                        plan_amendment={**record,"state":"verified" if ok else "rejected", "message":reason},
                        activity="复核通过，等待另行确认开工" if ok else reason,
                        activity_at=time(), timeout=0)
            if ok:
                draft=record["binding"]["draft_plan"]
                fields.update(reviewed_plan=draft, decomposition_gate={**row["decomposition_gate"],"verified_plan":draft})
            self._update(key,**fields)
            self._event(key,"只复核计划修改通过，未开工" if ok else "计划修改复核未通过，未开工",reason or None)
        with self.review_lock, self.db.tx():
            row=self._read(key)
            if row["stage"]!="plan" or row["status"]!="running" or not (row.get("plan_checkpoint") or {}).get("amendment_review"):
                return
            op=row["plan_amendment"]
            if op["state"]!="queued" or not agent:
                close(row,op,reason="原复核未完成，未自动重发。请核对并保存新的草稿后再复核。")
                return
            try:
                spec,delta,signature=self._amendment_snapshot(row,op["binding"])
                if signature!=op["signature"]:
                    raise VersionConflict("复核内容已变化。")
            except DomainError:
                close(row,op,reason="草稿或确认规格已变化，未覆盖原复核记录。")
                return
            op={**op,"state":"reviewing"}
            self._update(key,plan_amendment=op)
        self._event(key,"独立复核仅比较任务验收差异",timeout=MODEL_TIMEOUT_SECONDS)
        reason="独立复核未证明所有修改符合确认规格；草稿未获开工资格。"
        try:
            verdict=self._agent_stage(agent,"steward_review",dict(
                task={"title":"仅复核本次行级任务验收修改", "completion_condition":
                    "逐项对照确认决定、原完成条件和新完成条件，验证实际行为、输入、写边界和可观测验收语义是否一致。"
                    "不能仅匹配关键词，区分实际操作或时序语义。拒绝无来源新规则、入口或权限。"
                    "仅审阅，不改变规格、计划、任务、产物或审批，不启动工作。"
                    "必须返回 approved、reason、amendment_checks；amendment_checks 必须覆盖每个改动任务一次，"
                    "每项只含 task_id、consistent 布尔、reason 和 decision_ids（引用当前确认决定的真实编号）。"
                    "对于矛盾或不足的条目返回 false，不得代为补写。"},
                confirmed_spec_ref=plan_amendment.ref(spec), decisions=spec["decisions"],
                changes=delta, review_mode="completion_only"))
            ok=plan_amendment.has_reviewed_delta(verdict,delta,spec["decisions"])
        except (AgentError, TypeError, ValueError, OSError):
            ok=False
            reason="独立复核未完成或未返回有效审阅记录；已保留草稿，不会自动重拆或开工。"
        with self.review_lock, self.db.tx():
            row=self._read(key)
            if row.get("plan_amendment")!=op or row["stage"]!="plan" or row["status"] not in ("running","pausing","paused"):
                return
            try:
                _,_,latest=self._amendment_snapshot(row,op["binding"])
                if latest!=op["signature"]:
                    raise VersionConflict("复核内容已变化。")
            except DomainError:
                ok=False
                reason="复核期间草稿或确认方案变化，未覆盖原复核记录。"
            if row["status"]!="running":
                ok=False
                reason="复核已暂停，未晋升新草稿。"
            close(row,op,ok=ok,reason="" if ok else reason)

    def _prepare_plan(self, key, pid, cfg, agent):
        baseline = None
        with self.review_lock:
            with self.db.tx():
                job = self._read(key)
                checkpoint = job.get("plan_checkpoint")
                source_plan = checkpoint.get("source_plan") if checkpoint else None
                if source_plan and not self._review_source_current(key, pid, source_plan):
                    return
                if source_plan and not agent:
                    raise InvalidState("请配置模型 API 后继续，主理人会复审已保存的工作流。")
                data = self.workspace.project(pid)
                fresh_return = self._fresh_returned_plan_request(job, pid, data, agent)
                if fresh_return:
                    self._update(key, qa_fresh_return_requires_plan_gate=True)
                    self._event(key,"隔离复验：只按当前确认规格重新生成待审计划",
                                "保留原退回计划和快照；新计划仍需独立复核及开工确认。")
                review = data["review"]
                require_ready_decisions(review["specification"])
                issue = profile_support_issue(review["requirement"])
                if issue:
                    raise InvalidState(issue, failure_code="PROJECT_PROFILE_UNSUPPORTED")
                interface = (job.get("spec_return") or {}).get("interface")
                profile_requirement = planning_profile_requirement(review["requirement"], review["specification"],
                                                                    interface=interface)
                profile = project_profile(profile_requirement)
                static_only = static_site(profile_requirement)
                static_assets = static_page_assets(profile_requirement) if static_only else ()
                if source_plan:
                    previous_issue = _plan_delivery_conflict(profile_requirement, review["specification"], checkpoint["tasks"], assets=static_assets,
                        require_file_browser=_needs_file_browser(static_assets, agent, real=bool(data["target"]["repo"])))
                    if previous_issue:
                        raise InvalidState(previous_issue + " 请按当前确认的交付合同重新编排。",
                                           failure_code="CLI_REPLAN_REQUIRED" if profile == "cli" else "STATIC_REPLAN_REQUIRED")
                if profile == "desktop":
                    issue = desktop_toolkit_conflict(review["specification"]["decisions"])
                    if issue:
                        raise InvalidState(issue, failure_code="DESKTOP_TOOLKIT_CONFLICT")
                target = data["target"]
                real = cfg["mode"] != "mock" and bool(agent or target["repo"])
                if cfg["mode"] == "real" and not real:
                    raise InvalidState("你选择了真实开发，请配置模型 API，然后对主理人说「重试」。",
                                       failure_code="REAL_MODEL_REQUIRED")
                if real and not target["repo"]:
                    path = cfg["directory"].strip()
                    if not path:
                        if target["path"]:
                            raise InvalidState("方案已保留。请在「代码仓库与交付位置」选择本项目的仓库和交付目录。",
                                               failure_code="PROJECT_LOCATION_REQUIRED")
                        output_root = self.output_root or Path.home() / "Documents" / "Codex" / "SE-Agent-Projects"
                        path = str(output_root / pid[:12])
                    self._event(key, "自动创建项目工作区", path)
                    data = self.workspace.configure_target(
                        pid, path, real=True, intent=cfg.get("repository_intent") or "new",
                        delivery_path=cfg.get("delivery_directory") or None)
                    target = data["target"]
                elif not real and not target["path"] and (cfg.get("delivery_directory") or cfg["directory"]):
                    data = self.workspace.configure_target(pid, cfg.get("delivery_directory") or cfg["directory"])
                    target = data["target"]
                if not real and target["repo"]:
                    raise InvalidState("这份方案绑定了真实 Git 仓库；要模拟时请从对话新建一轮。")
                spec_ref = {k:review["specification"][k] for k in ("id","version")}
                scope_gate = job.get("decomposition_gate")
                if scope_gate and scope_gate["spec_ref"] == spec_ref and not agent:
                    raise InvalidState("当前任务编排仍需要模型复核，暂不能从备用草稿开工。",
                                       failure_code="DECOMPOSITION_REVIEW_REQUIRED")
                dynamic = bool(agent and target["repo"] and profile in ("web","service","generic","cli")
                               and not static_only and interface is None and cfg["delivery_strategy"]!="minimum"
                               and not linux_qa_active() and not fresh_return and not source_plan
                               and not job.get("revision_base_commit") and not job.get("revision_base_run")
                               and not job.get("returned_plan") and not job.get("spec_return")
                               and not target.get("takeover") and not data.get("run")
                               and (not checkpoint or bool((scope_gate or {}).get("spec_ref")==spec_ref)))
                if dynamic:
                    existing = self.workspace.plans.latest(pid)
                    same = existing and existing["plan"]["spec_ref"]==spec_ref and existing["plan"]
                    managed = same and scope_gate and scope_gate["spec_ref"]==spec_ref and scope_gate["plan_id"]==same["id"]
                    if same and not managed:
                        # An existing manual or historical plan must never
                        # become guarded retroactively.
                        dynamic = False
                    else:
                        baseline = self._plan_baseline(key,pid,cfg,target,review,profile_requirement=profile_requirement)
                        ref = {k:baseline[1][k] for k in ("id","version")}
                        if not managed:
                            # The baseline and same-family guard commit together.
                            history=list(job.get("decomposition_gate_history",[]))
                            if scope_gate:
                                history.append(scope_gate)
                            self._update(key,decomposition_gate=dict(spec_ref=spec_ref,plan_id=ref["id"],
                                                                    baseline=ref,verified_plan=None),
                                         decomposition_gate_history=history,reviewed_plan=None)
            font_assets, plan = baseline or self._plan_baseline(key, pid, cfg, target, review,
                                                                release_commit=job.get("revision_base_commit"),
                                                                profile_requirement=profile_requirement)
        iteration_base = None
        if target["repo"] and job.get("revision_base_commit"):
            verifier = self.db.verifier_for(pid)
            commit = job["revision_base_commit"]
            iteration_base = dict(commit=commit, run_id=job.get("revision_base_run"),
                                  files=verifier.tracked_paths(commit)[:100],
                                  instruction="沿用已有源码和可用功能。只安排新增改动、未完成工作及必要回归。")
        if target.get("takeover") and not source_plan:
            self._event(key, "读取接手版本，在隔离环境检查原有测试")
            self.workspace.delivery.measure_baseline(pid, target)
        requirements = review["requirement"]["items"]
        scoped = cfg.get("delivery_strategy") == "minimum"
        planning_review = review
        if scoped:
            scope = self._delivery_scope(key,review,agent)
            requirements = [dict(item,text=scope["items"][item["id"]]) for item in requirements
                            if item["id"] in scope["items"]]
            planning_review = {**review,"requirement":{**review["requirement"],"items":requirements}}
        modules = fallback_modules(requirements,minimum=scoped)
        needs_file_browser = _needs_file_browser(static_assets, agent, real=bool(target["repo"]))
        spec_version = review["specification"]["version"]
        previous_issue = (job.get("spec_return") or {}).get("reason")
        if source_plan and not self._review_source_current(key, pid, source_plan):
            return
        if checkpoint and checkpoint["spec_version"] != spec_version:
            checkpoint = None
        if checkpoint and not source_plan:
            export_format = exam_export_format(review["requirement"], review["specification"]["decisions"])
            checkpoint_tasks = checkpoint["tasks"]
            reason = _plan_delivery_conflict(profile_requirement, review["specification"], checkpoint_tasks, assets=static_assets,
                                         require_file_browser=needs_file_browser)
            if reason:
                checkpoint = None
                self._update(key, plan_checkpoint=None)
                self._event(key, "交付合同检查点不兼容，重新编排", reason)
            if export_format and (
                any(task["phase"] == "integration" and task["write_paths"] == ["docs/build.md"]
                    for task in checkpoint_tasks)
                or not any(f"app/export_{export_format}.py" in task["write_paths"] for task in checkpoint_tasks)
            ):
                checkpoint = None
                self._update(key, plan_checkpoint=None)
                self._event(key, "按确认的导出格式更新待复核的桌面工作包")
        returned = None if fresh_return else job.get("returned_plan")
        if returned and returned["spec_version"] >= spec_version:
            returned = None
        if returned:
            reason = _plan_delivery_conflict(profile_requirement, review["specification"], returned["tasks"], assets=static_assets,
                                         require_file_browser=needs_file_browser)
            if reason:
                returned = None
                self._event(key, "不沿用与确认版交付合同冲突的旧任务", reason)
        minimum_modules = 1 if scoped or static_only else min(len(modules),4)
        requirements_text = "\n".join(r["text"] for r in requirements)
        proposed_tasks = None
        typed_split = False
        dynamic_proof = (checkpoint or {}).get("decomposition_proof")
        if returned and not checkpoint:
            proposed_tasks = self._rebind_returned_tasks(returned["tasks"], review["specification"])
            self._event(key, "沿用上一版任务和依赖，核对新版方案",
                        f"方案 v{returned['spec_version']} → v{spec_version}，保留 {len(proposed_tasks)} 项任务。")
        if agent and not checkpoint and not returned and profile in ("web", "service", "generic", "cli"):
            self._event(key,"按功能划分工作包、对齐接口和文件所有权",timeout=MODEL_TIMEOUT_SECONDS)
            context = dict(profile=profile, requirements=requirements, decisions=review["specification"]["decisions"],
                previous_spec_review=previous_issue, guidance=cfg["guidance"], suggested=[dict(slug=m["slug"],scope=m["scope"]) for m in modules],
                minimum_modules=minimum_modules, baseline_assets=font_assets,
                repository=self._repo_brief(pid, target))
            if dynamic:
                # These are evidence requirements, not user-set role counts, paths or runtime flags.
                context.update(minimum_modules=1, suggested=[])
                context["guidance"] += " " + DECOMPOSITION_GUIDANCE + (
                    "只列业务源码与本模块自测。工作台另行负责 README.md、集成、复验和产物归档。"
                    "不要将 README.md、生成的样本二进制或交付包列作业务源码或开发前置。")
            if static_only:
                context["guidance"] += (
                    "这是明确的纯离线静态网页；登录等如被明确要求，也只按已确认本地规则实现。"
                    "所有逻辑工作包 kind 均为 web，不设计服务端、API、监听端口或后端文件。"
                    "根据实际需求决定逻辑工作包数量，不为凑数拆分。按需求编号追踪职责及可操作的测试，"
                    "单文件入口归同一个开发任务，工作包不分别声明该入口的写权限。"
                )
                context["suggested"] = []
            if profile == "web" and not static_only and interface != "web" and dynamic:
                context["guidance"] += (
                    "本机动态网页需要真实浏览器验收。请为前端和后端分别安排可独立开发和自测的业务模块，"
                    "用共享的最小接口样例解除不必要的依赖。由业务模块交付实际入口，"
                    "工作台根据合并提交中的 Python 服务模块启动，服务读取 PORT 环境变量并在回环地址提供首页。"
                    "工作台另行安排 docs/integration-evidence.md、tests/test_integration.py 和 tests/browser.json。")
            if interface == "web":
                context["guidance"] += ("本轮在原产品上新增网页，保留原入口。请拆分独立的前端和后端工作包，各自单测。"
                    "使用 file_paths 指明模块产物与自测文件，明确双方交互样例，允许独立分支用样例开发。"
                    "工作台另行追加集成 app/main.py 和 web/index.html、浏览器验收及文档，模块不要重复声明这些文件。"
                    "前端模块交付 web 下独立脚本和样式，由集成页加载。后端复用已有能力，以本机 Python 运行。")
            split_hint = None
            if profile == "cli":
                policy = cli_contract(review["specification"])
                context["cli_contract"] = policy.context()
                if policy.path_roles and not policy.windows_exe:
                    context["guidance"] += " 本轮使用确认规格明示的两个分别有角色的文件路径；正式验收保持两份文件各自哈希和目录，" \
                                           "不新增 EXE、安装器、SE_AGENT_TEST_EXE、输出文件或标准输入替代入口。"
                if not dynamic and not scoped and not linux_qa_active() and cfg["parallel"] != 1:
                    split_hint = partition_hint(review["specification"],policy)
                    if split_hint:
                        context["cli_work_partition"] = split_hint
                context["guidance"] += ("只规划独立开发模块及各自的单测。业务模块路径以 app/ 开头，单测路径为 tests/test_*.py，不在仓库根目录。工作台随后自动追加命令行入口 app/cli.py、"
                    "合并复验 tests/test_cli.py 和 README.md，请勿在模块中重复安排这些文件。"
                    "按已有代码识别能独立开发、分别自测的改动，用样例输入解除不必要的串行依赖。"
                    "复用已有模块时在 file_paths 给出原源码和对应单测，分别保留原有功能。"
                    "previous_spec_review 是本轮最新目标，优先于历史文案。")
                qa_hint = qa_cli_plan_hint(mode_enabled=linux_qa_active(), profile=profile, review=planning_review)
                if qa_hint:
                    context["guidance"] += "\n" + qa_hint
            if scoped:
                context.update(delivery_path=scope["path"], deferred=scope["backlog"],
                    implementation_defaults="按真实用户路径纵向拆分。一个工作包能交付时只提交一个；"
                    "仅当确实存在独立交付边界才增设工作包。正式入口和该入口的首条实跑测试放在最早能完成它的任务。"
                    "独立发布框架、自动探测端口、浏览器启动和额外运维只有在首版明确要求时才进入本轮。"
                    "沿用已有代码时保留已发布接口。extra_output_paths 只列本轮必需文件。")
            if target.get("takeover"):
                baseline = target["takeover"]
                context["existing_project"] = dict(commit=baseline["commit"], tests=baseline["test_files"][:80],
                    files=baseline.get("source_paths", []), baseline_status=baseline["test_status"],
                    instruction="保留现有接口与数据行为，为变更模块指定应复跑的既有测试，明确测试尚未实跑的部分。")
            if iteration_base:
                context["iteration_base"] = iteration_base
            context["project_guidance"] = self._project_guidance(key, pid, "plan", requirements_text, "execution")
            try:
                if dynamic:
                    def check_proposal(value):
                        if isinstance(value,dict) and isinstance(value.get("modules"),list):
                            for module in value["modules"]:
                                if not isinstance(module,dict):
                                    continue
                                for field in ("file_paths","extra_output_paths"):
                                    paths = module.get(field)
                                    if isinstance(paths,list) and "README.md" in paths and (
                                            field=="extra_output_paths" or len(paths)>1):
                                        module[field] = [p for p in paths if p!="README.md"]
                                        self._event(key, "使用说明由交付节点统一汇总，已消除重复文件分工")
                        checked = validate_dynamic(value, lambda modules:
                            validate_modules(modules, requirements, 1, cli=profile == "cli"),
                            review["specification"])
                        if profile=="cli":
                            candidate = team_tasks(planning_review,checked,profile_requirement=profile_requirement)
                        else:
                            from .team_plan import team_tasks as model_team_tasks
                            candidate = model_team_tasks(planning_review,checked,profile_requirement=profile_requirement,
                                                         model_owned=True)
                        conflict = _plan_delivery_conflict(profile_requirement, review["specification"], candidate,
                                                           assets=static_assets, require_file_browser=needs_file_browser)
                        if conflict:
                            raise ValueError(conflict)
                        return candidate, plan_proof(candidate, checked)
                    try:
                        proposed_tasks, dynamic_proof = check_proposal(self._agent_stage(agent, "steward_plan", context))
                    except (AgentError, TypeError, ValueError, AttributeError) as exc:
                        with self.db.tx():
                            row = self._read(key)
                            ticket = (row["status"] == "running" and row["stage"] == "plan"
                                      and row.get("decomposition_review_attempted") != spec_version)
                            if ticket:
                                self._update(key, decomposition_review_attempted=spec_version)
                        if not ticket:
                            raise
                        self._event(key, "只复核一次真实职责和产物交接", str(exc)[:300], MODEL_TIMEOUT_SECONDS)
                        proposed_tasks, dynamic_proof = check_proposal(self._agent_stage(agent, "steward_plan",
                            dict(context, review_feedback=str(exc)[:300] + "。" + DECOMPOSITION_GUIDANCE)))
                    validated = None
                    self._event(key, "已保留模型的实际产物和直接交接，待独立复核",
                                f"{len(dynamic_proof['owners'])} 个开发责任；不是并行实跑或验收通过的证明。")
                else:
                    proposed = self._agent_stage(agent, "steward_plan", context)
                    validated = validate_modules(proposed.get("modules"), requirements, minimum_modules,
                                                 static_only=static_only, cli=profile == "cli")
                    proposed_tasks = team_tasks(planning_review, validated, minimum=scoped,
                                                profile_requirement=profile_requirement)
                if split_hint and len(validated) == 1:
                    with self.db.tx():
                        current = self._read(key)
                        ticket = (current["status"] == "running" and current["stage"] == "plan"
                                  and current.get("cli_partition_attempted") != spec_version)
                        if ticket:
                            current["cli_partition_attempted"] = spec_version
                            self._save(current)
                    if ticket:
                        self._event(key, "仅一次复核是否有独立的 CLI 业务分工",
                                    "初案只有一个业务责任人；按已确认的输入与比对检查能否各自单测。",
                                    MODEL_TIMEOUT_SECONDS)
                        try:
                            second = self._agent_stage(agent, "steward_plan", dict(context,
                                review_feedback=SPLIT_REPLY,
                                previous_module=dict(slug=validated[0]["slug"], scope=validated[0]["scope"])))
                            def check(value):
                                return validate_modules(value,requirements,minimum_modules,cli=True)
                            split = alternative_modules(second, check, split_hint)
                            staged = team_tasks(planning_review, split, minimum=scoped,
                                                profile_requirement=profile_requirement)
                            conflict = cli_plan_conflict(review["specification"], staged)
                            if conflict:
                                raise ValueError(conflict)
                        except (AgentError, TypeError, ValueError, AttributeError) as exc:
                            self._event(key, "未证明两块业务可独立开发，保留一个责任人", str(exc)[:300])
                        else:
                            proposed_tasks = staged
                            typed_split = True
                            self._event(key, "分开输入校验与纯业务核对，仍待计划复核",
                                        "两块代码与单测分别有所有者，正式入口必须等两者；不是实跑并行证据。")
                if static_only:
                    self._event(key, "已采用模型的离线前端工作包",
                                f"{len(validated)} 个逻辑工作包；单一入口只保留一个写入者。")
            except (AgentError, TypeError, ValueError, AttributeError) as exc:
                if dynamic:
                    raise InvalidState("模型未补足可核对的职责或交接证据：" + str(exc)[:300]
                                       + "。未发布通过复核的工作流，也未开工。",
                                       failure_code="DECOMPOSITION_UNPROVEN") from None
                if fresh_return:
                    raise InvalidState("隔离复验未得到新的有效模型计划；保留原草稿及开工门禁。") from None
                self._event(key, "模型拆分未通过结构检查，生成备用工作包", str(exc)[:600])
        tasks = checkpoint["tasks"] if checkpoint else proposed_tasks or team_tasks(
            planning_review, modules, minimum=scoped, profile_requirement=profile_requirement)
        if interface == "web" and not checkpoint and not returned:
            from .browser_probe import browser_tasks
            tasks = browser_tasks(tasks,previous_issue)
        elif profile == "web" and dynamic_proof and not static_only and not checkpoint and not returned:
            from .browser_probe import SCENARIO, DYNAMIC_GUIDE
            from .team_plan import _repair_outputs
            for verifier_task in tasks:
                if verifier_task["phase"] == "verification":
                    if SCENARIO not in verifier_task["write_paths"]:
                        _repair_outputs(verifier_task,[SCENARIO],{t["id"]:t for t in tasks})
                    verifier_task["completion_condition"] += DYNAMIC_GUIDE
        if dynamic_proof:
            preserve_proof(dynamic_proof,tasks)
        if scoped and not checkpoint and not returned:
            tasks = boundary_tasks(tasks)
        file_browser_owner = next((t["id"] for t in tasks if t["phase"] == "verification"
                                   and FILE_SCENARIO in t["write_paths"]), None)
        if needs_file_browser and not file_browser_owner and not checkpoint and not returned:
            file_browser_owner = admit_file_browser(tasks)
        conflict = _plan_delivery_conflict(profile_requirement, review["specification"], tasks, assets=static_assets,
                                        require_file_browser=needs_file_browser)
        if conflict:
            raise InvalidState(conflict, failure_code="CLI_REPLAN_REQUIRED" if profile == "cli" else "STATIC_REPLAN_REQUIRED")
        require_qa_cli_plan(tasks, planning_review, profile=profile,
                            generated=bool(agent and target["repo"] and (checkpoint or returned or proposed_tasks)))
        parallel = plan["max_parallel"] if source_plan else (
            (returned or {}).get("max_parallel") or cfg["parallel"] or max(1,min(3, sum(t["phase"] == "development" for t in tasks))))
        if checkpoint and checkpoint.get("require_change") and not (agent and target["repo"]):
            raise InvalidState("自动重编排需要可用的规划模型和项目仓库，已保留实跑诊断与计划草稿。",
                               failure_code="REPLAN_MODEL_UNAVAILABLE")
        invocation = (paired_cli_invocation_issue(review["specification"], tasks)
                      if profile == "cli" and plan["base_commit"] else "")
        paired_cli_only = bool(invocation or (checkpoint or {}).get("paired_cli_only"))
        if invocation and not (agent and target["repo"]):
            raise InvalidState(invocation, failure_code="CLI_INVOCATION_INCOMPLETE")
        if paired_cli_only:
            cfg = options({"gates":list(dict.fromkeys([*cfg["gates"],"plan"]))},cfg)
            with self.db.tx():
                gate_row = self._read(key)
                self._update(key, settings=cfg, accepted=[g for g in gate_row["accepted"] if g!="plan"],
                             confirmed_versions={k:v for k,v in (gate_row.get("confirmed_versions") or {}).items() if k!="plan"})
        if agent and target["repo"]:
            review_input = dict(task={"title": "开工前复核任务编排",
                                      "completion_condition": f"逐条核对 {profile} 项目的业务入口、真实依赖和交付目标。"
                                                              "检查每项用户需求是否有责任模块和可执行的验收路径。"
                                                              "单元测试可用本地样例或替身隔离尚未合并的模块，合并后复跑单测和真实流程。"
                                                              "验收使用正式入口及实际交付物。只有测试确实依赖其他模块的实际实现时才增加依赖。"},
                                requirements=requirements, decisions=review["specification"]["decisions"],
                                baseline_assets=font_assets, previous_spec_review=previous_issue,
                                specification_notes=review["specification"].get("notes_markdown", ""),
                                repository=self._repo_brief(pid, target))
            if dynamic_proof:
                review_input["task"]["completion_condition"] += (
                    " 可以通过 add_output_paths 给原负责人增加尚无人负责的依赖清单等文本文件，系统同步登记路径与产物。"
                    " 不把后续集成验收提前到独立开发分支。非明确要求打包项目不要安排 EXE 验收。"
                    " 核查模型按确认业务分工是否有各自产物和可见结果；"
                    "只检查实际需要等待的已声明产物，不加无依据边、不为了节点数拆同一个产品文件。")
            if profile == "cli":
                policy = cli_contract(review["specification"])
                review_input["cli_contract"] = policy.context()
                if call_contract := paired_cli_review_context(review["specification"]):
                    review_input["paired_cli_invocation"] = call_contract
                if policy.path_roles and not policy.windows_exe:
                    review_input["task"]["completion_condition"] += (
                        " 两个文件角色应分别清晰保留，验收逐一断言原文件哈希及输入和运行目录；"
                        "按正式源码命令行验收，不新增 EXE、安装器或二进制测试挂钩。")
                if typed_split:
                    review_input["task"]["completion_condition"] += (
                        " 本计划采用两份不共享写入的业务源码；输入校验只读两种路径，核对仅消费已验记录。"
                        "两块分别从固定数据单测，真实入口连接两块，复核阶段不撤掉该边界。")
            if static_only:
                review_input["delivery_contract"] = dict(entry=static_assets[0], runtime="file://",
                    server=False, scope="已确认的离线交付；不需要服务、端口、健康检查或后端任务。")
                review_input["file_browser_acceptance"] = (
                    dict(owner=file_browser_owner, test_script=FILE_SCENARIO,
                         runtime="工作台在候选树执行 Edge file://，不启动服务，截图属于运行证据",
                         boundary="不能把 node:vm 或计划当成真实浏览器证据；使用已有验收任务，不另加任务。")
                    if file_browser_owner else
                    dict(status="not_admitted", boundary="此计划当前不具备内置 file:// 浏览器验收路径；"
                         "node:vm 仅是本地行为测试，不是实跑浏览器。若明确要求真实浏览器验收，"
                         "需标为另行验收，禁止计划承诺未接入的运行器。"))
            if iteration_base:
                review_input["iteration_base"] = iteration_base
            if target.get("takeover"):
                baseline = target["takeover"]
                review_input["existing_project"] = dict(commit=baseline["commit"], tests=baseline["test_files"][:80],
                    files=baseline.get("source_paths", []), baseline_status=baseline["test_status"],
                    instruction="检查本次任务是否覆盖受影响的既有行为。基线文件清单不能证明测试已通过。")
            review_input["project_guidance"] = self._project_guidance(key, pid, "review", requirements_text, "review")
            review_input["scheduling_rules"] = {
                "fixed_dependencies": {t["id"]: t["depends_on"] for t in tasks if t["phase"] != "development"},
                "instruction": (
                    "以上依赖是调度器保留的阶段验收顺序，依赖已传递，不要求改成直接依赖。"
                    "早期任务只负责自己的可验证行为，禁止要求早期任务等待后续说明或端到端验收。"
                    "若出现隐式循环，请调整相应 completion_condition，把联调、样例实跑留给下游，"
                    "文档根据已验证步骤汇总。修订时非开发任务省略 depends_on。"
                    "只评审用户可观察结果是否有落实和验证路径，具体命令、参数、实现选型可由开发时决定。"
                    "不把建议性改进、环境假设或未要求的错误场景当成否决条件。"
                )}

            from .cli_sample import wants_sample
            if profile == "cli" and wants_sample(requirements_text):
                review_input["sample_delivery"] = (
                    "若需求确认无参数出卷，工作台将从验收通过的合并提交在独立副本运行 python -m app.cli，"
                    "校验新生成 PDF 可解析且有页面，并作为独立文件附到版本归档。禁止把归档记录或归档后的检查放在发布前的节点。只需程序默认在当前目录或其子目录生成一份 PDF。"
                    "开发任务自测公开接口，验收任务实跑正式命令核对内容、排版和可打印性，文档记录已验证的用法。"
                    "实跑记录由工作台传递。通过自动渲染与文字位置检查核对可读性，无须另写验收报告、打包器、提交二进制文件、人工目视或到场打印。")
            if cfg.get("goal_only"):
                review_input["task"]["completion_condition"] += (
                    " 本轮以用户原文为准。模型提出的文件名、技术框架和发布脚本不是用户约束。"
                    " 工作台生成的实际 EXE 和样卷通过构建与验收日志追踪，不能要求将二进制登记为源码任务输出。")
            if source_plan:
                review_input["plan_version"] = source_plan
                self._event(key, f"开工前复审工作流 v{source_plan['version']}")
            if returned:
                review_input["retained_workflow"] = {
                    "previous_spec_version": returned["spec_version"], "current_spec_version": spec_version,
                    "revised_decisions": (job.get("spec_return") or {}).get("changes", []),
                    "instruction": "按用户目标核对原工作包。保留无关工作，不把历史实现建议当成新的产品约束。",
                }
            feedback = invocation or ((checkpoint or {}).get("feedback") or "")
            repair_error = ""
            require_change = bool(checkpoint and checkpoint.get("require_change"))
            native_flow = getattr(agent,"execution_backend",None) in ("codebuddy","codex")
            if native_flow:
                review_input["review_policy"] = (
                    "只在用户明确要求未覆盖、真实依赖循环、验收不可执行时否决。"
                    "文件名、实现细节、测试框架、报告格式均为建议。开发与合并分支可以增改其他源码。"
                    "缺少说明或优化建议请在 reason 中备注并批准，交主理人跟进。"
                    "否决时附 blocking=true，建议附 blocking=false。")
            for round_ in range(4):
                if self._current_status(key) != "running":
                    return
                if source_plan and not self._review_source_current(key, pid, source_plan):
                    return
                self._update(key, plan_checkpoint=dict(spec_version=spec_version, source_plan=source_plan,
                                                       tasks=tasks, feedback=feedback, require_change=require_change,
                                                       paired_cli_only=paired_cli_only, decomposition_proof=dynamic_proof))
                if feedback:
                    self._event(key, f"按退回意见修复已有任务 · 第 {round_+1} 次", feedback, MODEL_TIMEOUT_SECONDS)
                    guidance = self._project_guidance(key, pid, "plan", requirements_text + "\n" + feedback, "execution")
                    correction = self._agent_stage(agent, "steward_plan_repair", dict(review_input, tasks=tasks, review_feedback=feedback,
                                                                  previous_repair_error=repair_error,
                                                                  project_guidance=guidance))
                    try:
                        # A model may echo an alternative ordering alongside valid scope edits.
                        # Keep scheduler-owned dependencies and independently review the result.
                        fixed = review_input["scheduling_rules"]["fixed_dependencies"]
                        if isinstance(correction, dict) and isinstance(correction.get("changes"), list):
                            for change in correction["changes"]:
                                if (isinstance(change, dict) and isinstance(change.get("id"), str)
                                        and change["id"] in fixed and "depends_on" in change
                                        and change["depends_on"] != fixed[change["id"]]):
                                    self._event(key, f"保留 {change['id']} 的阶段验收顺序，单独复核其他修改")
                                    change.pop("depends_on")
                        repaired = repair_tasks(tasks, correction)
                        if scoped:
                            repaired = boundary_tasks(repaired)
                        if paired_cli_only:
                            # A checkpoint can outlive the missing invocation. Only
                            # a fresh candidate can move to its developer's own
                            # acceptance after the exact entry/help is already valid.
                            # A repair bound to a published version stays narrow.
                            fresh_development_review = (source_plan is None and not
                                paired_cli_invocation_issue(review["specification"], tasks))
                            originals = {t["id"]:t for t in tasks}
                            for t in repaired:
                                orig = originals[t["id"]]
                                editable = (orig["phase"] == "development" if fresh_development_review else
                                            (orig["phase"] == "integration" and "app/cli.py" in orig["write_paths"]
                                             or orig["phase"] == "verification" and "tests/test_cli.py" in orig["write_paths"]))
                                if ((not editable and t != orig) or (editable and
                                      {k:v for k,v in t.items() if k!="completion_condition"} !=
                                      {k:v for k,v in orig.items() if k!="completion_condition"})):
                                    if fresh_development_review:
                                        raise ValueError("调用已核对：只修正开发任务完成条件，不改变现有任务、路径、依赖或入口验收记录")
                                    raise ValueError("本次只修正入口/验收命令与帮助说明，不改变现有任务、路径或依赖")
                            paired_error = paired_cli_invocation_issue(review["specification"], repaired)
                            if paired_error:
                                raise ValueError(paired_error)
                        if dynamic_proof:
                            from .decomposition_evidence import restore_handoff_text, extend_review_outputs
                            restore_handoff_text(dynamic_proof, repaired)
                            revised_proof = extend_review_outputs(dynamic_proof,repaired)
                        if typed_split:
                            owners = {t["id"]:(set(t["write_paths"]),tuple(t["depends_on"]))
                                      for t in tasks if t["phase"]=="development"}
                            updated = {t["id"]:(set(t["write_paths"]),tuple(t["depends_on"]))
                                       for t in repaired if t["phase"]=="development"}
                            if owners != updated:
                                raise ValueError("保留两份独立业务源码、各自单测和已复核的并行边界")
                        if file_browser_owner and not any(t["id"] == file_browser_owner
                                and FILE_SCENARIO in t["write_paths"] and "tests/site.test.mjs" in t["write_paths"]
                                and FILE_SCENARIO in {o["path"] for o in t["outputs"]} for t in repaired):
                            raise ValueError(f"{file_browser_owner} 必须保留已接入的 file:// 验收脚本和 Node 测试")
                        static_error = _plan_delivery_conflict(profile_requirement, review["specification"], repaired, assets=static_assets,
                                         require_file_browser=needs_file_browser)
                        if static_error:
                            raise ValueError(static_error)
                        if require_change and repaired == tasks:
                            raise ValueError("重复故障需要调整完成条件或实际依赖")
                    except ValueError as exc:
                        repair_error = str(exc)[:500]
                        continue
                    require_qa_cli_plan(repaired, planning_review, profile=profile)
                    if dynamic_proof:
                        dynamic_proof = revised_proof
                    tasks = repaired
                    repair_error = ""
                    require_change = False
                    self._update(key, plan_checkpoint=dict(spec_version=spec_version, source_plan=source_plan,
                                                           tasks=tasks, feedback="", paired_cli_only=paired_cli_only,
                                                           decomposition_proof=dynamic_proof))
                self._event(key, "复核任务覆盖、接口责任与验收依赖", timeout=MODEL_TIMEOUT_SECONDS)
                verdict = self._agent_stage(agent, "steward_review", dict(review_input,tasks=tasks,
                    minimum_delivery=scope if scoped else None,
                    plan_review_focus=("确认首条真实用户路径尽早可执行，并核对独立任务确实是这条路径的前置。"
                                       "后续增强下一轮再排，保留明确规定的首版要求。" if scoped else "")))
                if source_plan and not self._review_source_current(key, pid, source_plan):
                    return
                if not isinstance(verdict, dict) or type(verdict.get("approved")) is not bool:
                    feedback = ""
                    reason = "模型连续未提供有效的复核结论"
                    continue
                reason = str(verdict.get("reason") or "没有说明理由")
                if (native_flow and verdict["approved"] is False and verdict.get("blocking") is False
                        and not verdict.get("return_to") and not require_change and not invocation):
                    self._event(key,"主理人保留非阻塞建议，继续派发",reason)
                    break
                if verdict["approved"]:
                    self._event(key, "计划复核通过", reason)
                    break
                if verdict.get("return_to") == "specification" and paired_cli_only:
                    raise InvalidState("本次只核对调用命令，未修改确认规格。独立复核要求另行核对：" + reason,
                                       failure_code="CLI_INVOCATION_REVIEW_REQUIRED")
                if verdict.get("return_to") == "specification" and not cfg.get("goal_only"):
                    if not isinstance(verdict.get("reason"), str) or not verdict["reason"].strip():
                        feedback = ""
                        reason = "复核没有说明方案中哪条约束冲突，不能据此退回。"
                        review_input["clarification"] = reason
                        continue
                    reason = verdict["reason"].strip()
                    self._return_spec(key, pid, spec_version, reason, tasks, source_plan=source_plan, parallel=parallel)
                    return
                feedback = reason
                self._event(key, "计划被退回，自动修复相关任务", feedback)
            else:
                if source_plan and not self._review_source_current(key, pid, source_plan):
                    return
                self._update(key, plan_checkpoint=dict(spec_version=spec_version, source_plan=source_plan,
                                                       tasks=tasks, feedback=feedback, require_change=require_change,
                                                       paired_cli_only=paired_cli_only, decomposition_proof=dynamic_proof))
                detail = f"自动修复仍有问题：{repair_error}。最近的复核意见：{feedback}" if repair_error else feedback or reason
                raise InvalidState(f"计划复核达到上限，已保留最新草稿：{detail}")
        if self._current_status(key) != "running":
            return
        with self.review_lock, self.db.tx():
            current = self._read(key)
            if current["status"] != "running" or current["stage"] != "plan":
                return
            if source_plan and not self._review_source_current(key, pid, source_plan):
                return
            spec = self.workspace.reviews.get(pid)["versions"][-1]
            if spec["status"] != "confirmed" or spec["version"] != spec_version:
                self._event(key, "编排期间方案已更新，主理人将使用当前方案")
                self._update(key, stage="confirm", plan_checkpoint=None,
                             accepted=[gate for gate in current["accepted"] if gate != "plan"])
                return
            self.workspace.plans.require_compatible_tasks(review, tasks, profile_requirement=profile_requirement,
                                                          require_invocation=bool(plan["base_commit"]))
            require_qa_cli_plan(tasks, {"specification": spec}, profile=profile)
            if not source_plan or tasks != plan["tasks"]:
                saved = self.workspace.plans.save(review, plan["version"], tasks, parallel,
                                                  preserve_scope=bool(source_plan))
                plan = saved["plan"]
            plan_ref = {"id": plan["id"], "version": plan["version"]}
            fields = dict(reviewed_plan=plan_ref if agent and target["repo"] else None, returned_plan=None)
            if dynamic_proof:
                gate = current.get("decomposition_gate")
                if not gate or gate["spec_ref"]!=plan["spec_ref"] or gate["plan_id"]!=plan["id"]:
                    raise InvalidState("候选工作流的规格审阅凭据已过期。", failure_code="DECOMPOSITION_REVIEW_REQUIRED")
                preserve_proof(dynamic_proof,plan["tasks"])
                fields["decomposition_gate"] = {**gate,"verified_plan":plan_ref}
            feedback = current.get("spec_return")
            if feedback and feedback.get("confirmed_version") == spec_version and not feedback.get("result_plan"):
                fields["spec_return"] = {**feedback, "result_plan": plan_ref}
            self._update(key, **fields)
        if source_plan and source_plan["version"] != plan["version"]:
            self._message(key, "steward", f"已按复审意见修复工作流 v{source_plan['version']}，保存为 v{plan['version']}。")
        if returned:
            before = {task["id"]:task for task in self._rebind_returned_tasks(returned["tasks"], spec)}
            changed = [task["id"] for task in plan["tasks"] if task != before.get(task["id"])]
            self._event(key, "新版方案已同步到工作流",
                        "调整任务 " + "、".join(changed) if changed else "沿用原任务设置，已更新方案版本。")
        self._event(key,"计划已发布：技术交接 → 功能开发 → 集成 → 验收 → 交付")
        self._update(key, target=target, plan_checkpoint=None, summary={**self._summary(review["specification"]),
            "tasks": [dict(id=t["id"], title=t["title"], depends_on=t["depends_on"],
                           estimate_seconds=t["estimate_seconds"],outputs=[a["path"] for a in t["outputs"]])
                      for t in plan["tasks"]],
            "mode":"real" if plan["base_commit"] else "mock", "plan_version":plan["version"]})

    @staticmethod
    def _requires_desktop_replan(row, plan):
        return is_windows_desktop({"markdown": row["markdown"]}) and not any(
            "desktop_main.py" in task["write_paths"] for task in plan["tasks"])

    def _development(self, row, agent):
        key, pid, rid = row["id"], row["project_id"], row["run_id"]
        with self.db._lock:
            run = self.workspace.run(pid, rid)
            plan = self.db.get_plan(pid, run["plan_ref"]["id"], run["plan_ref"]["version"])["plan"]
        if row.get("execution_policy")=="outcome-v1":
            from .outcome.recovery import advance
            return advance(self,row,agent,run,plan)
        if self._requires_desktop_replan(row, plan):
            raise InvalidState("当前运行仍绑定旧版 Web 计划。请按桌面模板重新编排后再构建 EXE。",
                               failure_code="DESKTOP_REPLAN_REQUIRED")
        verification_ids = {task["id"] for task in plan["tasks"] if task["phase"] == "verification"}
        if run["state"] == "completed":
            return True
        if run["state"] != "active":
            raise InvalidState("开发运行已结束，可在对话中发起新一轮。")
        if plan.get("spec_ref") and project_profile({"markdown": row["markdown"]}) == "desktop":
            with self.db._lock:
                decisions = [dict(item) for item in self.db.db.execute(
                    "SELECT id,choice FROM spec_decisions WHERE project_id=? AND spec_version=?",
                    (pid, plan["spec_ref"]["version"]))]
            issue = desktop_toolkit_conflict(decisions)
            if issue:
                raise InvalidState(issue, failure_code="DESKTOP_TOOLKIT_CONFLICT")
        if (row.get("summary") or {}).get("mode") == "real" and not agent:
            raise InvalidState("真实开发已暂停。配置模型 API 后，可以从当前开发任务继续。")
        if run["dispatch"] == "paused" and run["mode"] != "manual":
            with self.db.tx():
                self.db.set_dispatch(rid, False, origin="system")
        can_advance = any(task["state"] in ("ready", "running", "review") for task in run["tasks"].values())
        environment_failures = []
        workbench_failures = []
        stalled_repairs = []
        exhausted_failures = []
        for task in run["tasks"].values():
            if self._current_status(key) != "running":
                return False
            id_ = task["task_id"]
            if task["state"] == "failed":
                if run["mode"] == "manual":
                    continue
                detail = self._failure_reason(rid,id_,task,limit=3000) or "没有记录详细失败原因"
                if "your workspace is out of credits" in detail.lower():
                    raise AgentError(f"{id_}：{detail}")
                details = self._attempt_error_details(task)
                attempt = (task["attempts"] or [{}])[-1]
                if details.get("workbench_fault"):
                    workbench_failures.append((id_, detail))
                    continue
                if '"CONTRACT_UPDATED"' in str(attempt.get("error", "")):
                    with self.db.tx():
                        if self._current_status(key) != "running":
                            return False
                        self.db.retry(rid,id_,note="读取刚发布的契约后复核本节点。")
                    can_advance = True
                    continue
                if details.get("merge_conflict"):
                    stalled_repairs.append({"task_id":id_, "attempt_id":attempt.get("id"), "diagnostic":detail})
                    continue
                # A report-only integrator cannot reconcile incompatible product code.
                # Ask arbitration before spending the retry budget rewriting its report.
                integration = next((t for t in plan["tasks"] if t["id"]==id_ and t["phase"]=="integration"),None)
                if (agent and getattr(agent,"execution_backend",None) not in ("codebuddy","codex") and plan.get("base_commit") and integration and integration["write_paths"]
                        and all(p.lower().endswith(".md") for p in integration["write_paths"])
                        and any(a.get("status")=="rejected" and a.get("attempt_id")==attempt.get("id")
                                for a in task.get("artifacts",[]))):
                    stalled_repairs.append({"task_id":id_, "attempt_id":attempt.get("id"), "diagnostic":detail})
                    continue
                recent = task["attempts"][-3:]
                verification_stalled = (id_ in verification_ids and len(recent) == 3 and all(
                    a.get("state") == "failed" and "OUTPUT_INVALID" in str(a.get("error", ""))
                    for a in recent))
                cases = failed_test_cases(detail)
                previous_attempt = next(iter(task["attempts"][-2:-1]), {})
                repeated_tests = (bool(cases) and previous_attempt.get("state") == "failed"
                                  and cases == failed_test_cases(self._failure_reason(rid,id_,
                                      {"attempts":[previous_attempt]},limit=3000)))
                unchanged = False
                if (previous_attempt.get("state") == "failed" and previous_attempt.get("error")
                        and attempt.get("error") and not details.get("transport_interrupted")):
                    previous_reason = self._failure_reason(rid,id_,{"attempts":[previous_attempt]},limit=3000)
                    unchanged = bool(previous_reason and failure_key(previous_reason)==failure_key(detail))
                if (plan.get("base_commit") and not details.get("upstream_repair_path") and not details.get("environment_blocked") and not details.get("transport_interrupted")
                        and (unchanged or repeated_tests or verification_stalled or self.db.repeated_repair(rid, id_).get("consecutive_failures", 0) >= 3)):
                    stalled_repairs.append({"task_id": id_, "attempt_id": attempt.get("id"), "diagnostic": detail})
                    continue
                upstream_path = details.get("upstream_repair_path")
                if upstream_path:
                    definitions = {item["id"]: item for item in plan["tasks"]}
                    owner = next((item["id"] for item in plan["tasks"] if item["id"] != id_
                                  and upstream_path in item["write_paths"]
                                  and run["tasks"][item["id"]]["state"] == "done"
                                  and id_ in self.db._descendants(definitions, item["id"])), None)
                    stalled_repairs.append({"task_id":id_,"attempt_id":attempt.get("id"),
                                            "diagnostic":detail,"owner":owner})
                    continue
                if details.get("environment_blocked") is True:
                    environment_failures.append(f"{id_}：{detail}")
                    continue
                if details.get("plan_dependency_conflict") is True:
                    stalled_repairs.append({"task_id": id_, "attempt_id": attempt.get("id"), "diagnostic": detail})
                    continue
                retries = row["retries"]
                if plan.get("base_commit") and retries.get(id_, 0) >= MAX_DEVELOPMENT_RETRIES:
                    if details.get("transport_interrupted"):
                        exhausted_failures.append(f"{id_}：{detail}")
                    else:
                        stalled_repairs.append({"task_id": id_, "attempt_id": attempt.get("id"), "diagnostic": detail})
                    continue
                with self.db.tx():
                    if self._current_status(key) != "running":
                        return False
                    self.db.retry(rid, id_)
                    retries[id_] = retries.get(id_, 0) + 1
                    if id_ in verification_ids:
                        self._update(key, retries=retries,
                                     accepted=[gate for gate in row["accepted"] if gate != "verification"])
                    else:
                        self._update(key, retries=retries)
                can_advance = True
                self._event(key, f"{id_} 失败，自动重试 · 第 {retries[id_]} 次", detail)
            elif task["state"] == "review":
                acceptance = id_ in verification_ids
                real_acceptance = acceptance and bool(plan["base_commit"])
                if acceptance and not real_acceptance and self._gate(row, "verification"):
                    return False
                if run["mode"] != "manual":
                    drafts = [a for a in task["artifacts"] if a["status"] == "draft"]
                    signature = [[a["attempt_id"], a["output_id"], a["version"]] for a in drafts]
                    packaging = real_acceptance and requires_windows_exe({"markdown": row["markdown"]})
                    if packaging and row.get("windows_build_signature") != signature:
                        self._build_desktop_candidate(row, drafts, signature, verification_id=id_)
                    elif not real_acceptance or row.get("verification_reviews", {}).get(id_) != signature:
                        self._review_task(row, task, agent, require_evidence=real_acceptance)
                    else:
                        versions = {a["output_id"]: a["version"] for a in drafts}
                        with self.db.tx():
                            current = self._read(key)
                            if current["status"] != "running" or current.get("run_id") != rid:
                                return False
                            checks = self.db.validation_checks(rid, id_, versions)
                            executed = [c["check_id"] for c in checks if c["status"] == "passed"
                                        and c["kind"] == "unit_tests" and c.get("exit_code") == 0]
                            if packaging:
                                executed.append("EXE 构建与启动测试")
                            from .candidate_checks import test_paths
                            planned_tests = [path for item in plan["tasks"]
                                             for path in test_paths(item.get("outputs", []))]
                            if not executed and not planned_tests:
                                self.db.review(rid, id_, "approve", versions,
                                               note="计划未声明自动化测试；验收文档与产物复核通过，按类型规则自动放行。",
                                               actor_id="steward")
                                self._update(key, manual_verification=None)
                                self._event(key, f"{id_} 自动验收通过", "无自动化测试；按文档/产物复核证据放行。")
                            elif not executed and current["settings"].get("goal_only"):
                                self.db.review(rid,id_,"reject",versions,
                                               note="缺少可核对的实跑记录。补齐正式入口的测试并重新提交。",
                                               actor_id="steward")
                            elif not executed or "verification" in current["settings"]["gates"]:
                                if current.get("manual_verification") != id_:
                                    self._update(key, manual_verification=id_)
                                    self._event(key, f"{id_} 等待人工验收",
                                                "已开启人工确认。" if executed else "此版本缺少可核对的实跑记录。")
                            else:
                                self.db.review(rid, id_, "approve", versions,
                                               note="已核对当前版本的实跑记录：" + "、".join(executed), actor_id="steward")
                                self._update(key, manual_verification=None)
                                self._event(key, f"{id_} 自动验收通过", "、".join(executed))
        if can_advance:
            return False
        if workbench_failures:
            description = "；".join(f"{task_id}：{detail}" for task_id, detail in workbench_failures)
            raise InvalidState("工作台执行器内部出错，项目分支和运行记录已保留。" + description[:550],
                               failure_code="WORKBENCH_EXECUTION_FAULT")
        if stalled_repairs:
            self._pause_for_arbitration(row, stalled_repairs, agent)
            return False
        if environment_failures:
            raise InvalidState("；".join(environment_failures)[:650])
        if exhausted_failures:
            raise InvalidState("模型连接连续失败，已保留当前任务。恢复连接后可从本步骤重试。"
                               + "；".join(exhausted_failures)[:650],
                               failure_code="TASK_TRANSPORT_RETRIES_EXHAUSTED")
        if any(task["missing_input_ids"] for task in run["tasks"].values()):
            raise InvalidState("当前计划仍绑定未解决的问题，请让主理人重新生成方案。")
        return False

    def _pause_for_arbitration(self, row, failures, agent=None):
        run_id = row["run_id"]
        with self.db.tx():
            current = self._read(row["id"])
            if current["status"] != "running" or current["run_id"] != run_id:
                return
            latest = self.db.snapshot(run_id)
            if latest["state"] != "active" or any(
                    task["state"] in ("ready","running","review") for task in latest["tasks"].values()):
                return
            for item in failures:
                self.db.arbitration.report(run_id, {"source":item["task_id"],"owner":item.get("owner"),
                    "attempt_id":item.get("attempt_id"),"evidence":item["diagnostic"]},
                    actor="主理人",deduplicate=True)
            automated = bool(agent)
            issues = self.db.arbitration.read(run_id)["issues"] if automated else []
        exhausted = []
        for item in failures:
            pending = next((issue for issue in reversed(issues) if issue["source"] == item["task_id"]
                            and issue.get("attempt_id") == item.get("attempt_id")), None)
            if not pending or pending.get("decision"):
                continue
            # A changing diagnostic (for example TAP timings) is not a fresh
            # retry budget. Keep the pending evidence available for manual repair.
            if current.get("retries", {}).get(item["task_id"], 0) >= MAX_DEVELOPMENT_RETRIES:
                exhausted.append(item["task_id"])
                continue
            classified = [issue for issue in issues if issue["source"] == pending["source"]
                          and failure_key(issue["evidence"]) == failure_key(pending["evidence"])
                          and (issue.get("decision") or {}).get("diagnosis")]
            if len(classified) >= 2 or (classified and classified[-1]["decision"]["outcome"] == "defer"):
                continue
            self._event(row["id"], f"仲裁 Agent 正在核对 {pending['source']} 的失败证据",
                        timeout=MODEL_TIMEOUT_SECONDS)
            try:
                result = self.workspace.coordinate(row["project_id"], run_id,
                    {"action":"arbitrate","issue_id":pending["id"],"diagnose_before_retry":True}, agent)
                decided = next(issue for issue in result["issues"] if issue["id"] == pending["id"])
                self.continue_after_arbitration(row["project_id"], run_id, decided, automatic=True)
                with self.db._lock:
                    snapshot = self.db.snapshot(run_id)
                    target = (decided.get("decision") or {}).get("repair_task_id") or item["task_id"]
                    next_state = snapshot["tasks"][target]["state"]
                if next_state in ("ready","running","done"):
                    return
            except (DomainError, AgentError, ValueError) as error:
                self._event(row["id"], "自动仲裁未能完成，已保留问题", str(error)[:350])
        reason = (f"{'、'.join(exhausted)} 自动重试已达上限（{MAX_DEVELOPMENT_RETRIES} 次），请查看失败记录后手动修复。"
                  if exhausted else "当前节点等待新的修复证据。")
        raise InvalidState(reason + "已保留本轮候选、失败检查和仲裁记录。",
                           failure_code="ARBITRATION_REQUIRED",task_ids=[item["task_id"] for item in failures])

    def _build_desktop_candidate(self, row, drafts, signature, *, verification_id=None):
        requirement = {"markdown": row["markdown"]}
        if not requires_windows_exe(requirement):
            return
        names = self.workspace.delivery.windows_delivery_names(row["markdown"])
        if len(names) != 1:
            raise InvalidState("自动构建需要一个明确的 Windows EXE 文件名。")
        commit = next((draft["commit_sha"] for draft in drafts
                       if draft["kind"] == "git_commit" and draft["commit_sha"]), None)
        target = self.workspace.delivery.target(row["project_id"])
        if not commit or not target["repo"] or not target["path"]:
            raise InvalidState("自动构建缺少已审查的源码提交或交付目录。")
        directory = Path(target["path"]) / self.workspace.delivery.delivery_name(row["project_id"])
        if directory.is_symlink() or directory.resolve().parent != Path(target["path"]).resolve():
            raise InvalidState("交付目录不能指向其他位置。")
        key = row["id"]
        cli = project_profile(requirement) == "cli"
        self._event(key, "正在构建 Windows EXE 并验证程序入口", timeout=1260)
        try:
            decisions = []
            if row["run_id"]:
                with self.db._lock:
                    active_run = self.db.snapshot(row["run_id"])
                    ref = active_run["plan_ref"]
                    plan = self.db.get_plan(row["project_id"], ref["id"], ref["version"])["plan"]
                    decisions = [dict(item) for item in self.db.db.execute(
                        "SELECT choice FROM spec_decisions WHERE project_id=? AND spec_version=?",
                        (row["project_id"], plan["spec_ref"]["version"]))]
            export_format = exam_export_format(requirement, decisions)
            deferred = []
            if verification_id and drafts and all("output_id" in draft and "version" in draft for draft in drafts):
                versions = {draft["output_id"]:draft["version"] for draft in drafts}
                deferred = list(dict.fromkeys(check["path"] for check in
                    self.db.validation_checks(row["run_id"], verification_id, versions)
                    if check["kind"] == "windows_acceptance_pending"))
            build_result = build_commit(target["repo"], commit, directory, Path(names[0]).stem,
                                        export_format=export_format,
                                        progress=lambda title, seconds: self._event(key, title, timeout=seconds),
                                        **({"cli": True} if cli else {}),
                                        **({"acceptance_tests": deferred} if deferred else {}))
        except BuildEnvironmentError as error:
            raise InvalidState(str(error), failure_code="WINDOWS_BUILD_ENVIRONMENT_UNAVAILABLE") from error
        except (ValueError, OSError, TimeoutExpired) as error:
            if verification_id and isinstance(error, (BuildStepError, DesktopWiringError, ExportVerificationError)):
                if isinstance(error, BuildStepError):
                    paths = error.repair_paths
                else:
                    paths = [error.repair_path]
                detail = f"自动构建或实跑失败：{error}。日志目录：{directory}"
                owner = None
                with self.db.tx():
                    current = self._read(key)
                    if current["status"] != "running" or current["run_id"] != row["run_id"]:
                        return
                    self.workspace.runtime_memory.observe_build(row["run_id"], verification_id, commit)
                    if isinstance(error, BuildStepError) and error.acceptance_test:
                        retries = dict(current["retries"])
                        checks = list(failed_test_cases(error.output)) or [error.diagnostic]
                        if error.waiting_check:
                            checks.append(error.waiting_check)
                        failure = [row["run_id"], verification_id, error.acceptance_test, checks]
                        if current.get("windows_acceptance_failure") != failure and (
                                retries.get(verification_id, 0) < MAX_DEVELOPMENT_RETRIES):
                            versions = {draft["output_id"]: draft["version"] for draft in drafts}
                            note = (f"正式 EXE 验收 {error.acceptance_test} 失败。"
                                    "按本次实测核对测试与实际产品行为，修复后在同一运行复验。\n"
                                    f"{detail}\n{error.output[:2500]}")
                            self.db.review(row["run_id"], verification_id, "reject", versions,
                                           note=note, actor_id="steward")
                            self.db.retry(row["run_id"], verification_id, note=note)
                            retries[verification_id] = retries.get(verification_id, 0) + 1
                            self._update(key, retries=retries, windows_acceptance_failure=failure)
                            self._event(key, f"{verification_id} 正式 EXE 验收失败，已转交修复", detail)
                            return
                    if paths:
                        run = self.db.snapshot(row["run_id"])
                        ref = run["plan_ref"]
                        tasks = {task["id"]: task for task in
                                 self.db.plan_tasks(row["project_id"], ref["id"], ref["version"])}
                        owners = [id_ for id_, task in tasks.items()
                                  if any(path in task["write_paths"] for path in paths)
                                  and run["tasks"][id_]["state"] == "done"
                                  and verification_id in self.db._descendants(tasks, id_)]
                        owner = next((id_ for path in paths for id_ in owners
                                      if path in tasks[id_]["write_paths"]), None)
                        if owner:
                            count = current.get("windows_repair_count", 0) + 1
                            self.db.arbitration.report(row["run_id"],
                                {"source":verification_id,"owner":owner,"evidence":detail[:1950]},
                                actor="Windows 验收",deduplicate=True)
                            self._update(key, windows_repair_count=count)
                if owner:
                    raise InvalidState(f"{verification_id} 已将 {owner} 的构建证据交给仲裁。",
                                       failure_code="ARBITRATION_REQUIRED") from error
            raise InvalidState(f"Windows 构建或自测失败：{error}。日志目录：{directory}",
                               failure_code="WINDOWS_BUILD_FAILED", directory=str(directory)) from error
        with self.db.tx():
            current = self._read(key)
            if current["status"] != "running" or current["run_id"] != row["run_id"]:
                return
            if isinstance(build_result, dict):
                self.workspace.runtime_memory.observe_build(row["run_id"], verification_id, commit, build_result)
            self._update(key, windows_build_signature=signature, windows_build_commit=commit)
            self._event(key, "EXE 构建与实跑验证通过", str(directory / names[0]))

    @staticmethod
    def _attempt_error_details(task):
        raw = ((task["attempts"] or [{}])[-1]).get("error")
        try:
            error = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            return {}
        details = error.get("details") if isinstance(error, dict) else None
        return details if isinstance(details, dict) else {}

    def _failure_reason(self, run_id, task_id, task, *, limit=500):
        attempt = (task["attempts"] or [{}])[-1]
        raw = attempt.get("error")
        if raw:
            try:
                raw = json.loads(raw) if isinstance(raw,str) else raw
                if isinstance(raw,dict) and raw.get("code") == "EXECUTION_FAILED" and raw.get("message") == "'format'":
                    return "旧执行器读取交接文档时错误地要求 HTTP 清单的 format 字段，任务尚未派发给模型。"
                if isinstance(raw,dict) and raw.get("message"):
                    return str(raw["message"])[:limit]
                if isinstance(raw,dict) and raw.get("problems"):
                    return "；".join(str(p.get("message","校验失败")) for p in raw["problems"] if isinstance(p,dict))[:limit]
            except ValueError:
                pass
        with self.db._lock:
            review = self.db.db.execute(
                "SELECT note FROM review_records WHERE run_id=? AND task_id=? AND decision='reject' ORDER BY rowid DESC LIMIT 1",
                (run_id,task_id)).fetchone()
        return str(review["note"])[:limit] if review else ""

    def _evidence(self, row):
        if not row["run_id"]:
            return []
        with self.db._lock:
            run = self.workspace.run(row["project_id"],row["run_id"])
            plan = self.db.get_plan(row["project_id"],run["plan_ref"]["id"],run["plan_ref"]["version"])["plan"]
            definitions = {t["id"]:t for t in plan["tasks"]}
        result = []
        for id_,task in run["tasks"].items():
            if task["state"] != "failed":
                continue
            result.append(dict(task=id_, title=definitions[id_]["title"], attempts=len(task["attempts"]),
                               reason=self._failure_reason(run["id"],id_,task)))
        for id_, task in run["tasks"].items():
            if task["state"] != "review" or definitions[id_]["phase"] != "verification":
                continue
            attempt = (task["attempts"] or [{}])[-1]
            checks = [dict(path=c["path"],status=c["status"],exit_code=c.get("exit_code"),
                           output=c.get("detail","")[-650:]) for c in attempt.get("validation_checks",[])
                      if c["kind"] == "unit_tests"]
            if checks:
                result.append(dict(task=id_,title=definitions[id_]["title"],attempts=len(task["attempts"]),
                                   reason=(row.get("error") or "产物已提交，正在复核实跑结果。")[:500],
                                   validation_checks=checks))
        return result

    def _review_task(self, row, task, agent, *, require_evidence=False):
        key, pid, rid = row["id"], row["project_id"], row["run_id"]
        id_ = task["task_id"]
        drafts = [a for a in task["artifacts"] if a["status"] == "draft"]
        if not drafts:
            return
        self._event(key, f"主理人复核 {id_} 的产物", timeout=MODEL_TIMEOUT_SECONDS if agent else 0)
        note = "离线模拟：产物已通过编排器的结构检查。"
        verdict = "approve"
        if agent:
            with self.db._lock:
                plan_ref = self.db.snapshot(rid)["plan_ref"]
                definitions = self.db.plan_tasks(pid, plan_ref["id"], plan_ref["version"])
                definition = next(t for t in definitions if t["id"] == id_)
                verifier = self.db.verifier_for(pid)
                versions = {a["output_id"]: a["version"] for a in drafts}
                checks = self.db.validation_checks(rid, id_, versions)
            declared = task_validation(definition).get("checks", [])
            passed = {c["kind"] for c in checks if c["status"] == "passed"}
            if verifier and set(declared) - passed:
                raise InvalidState(f"{id_} 当前版本缺少必需实跑证据：" + "、".join(sorted(set(declared) - passed)),
                                   failure_code="VALIDATION_EVIDENCE_MISSING", task_id=id_)
            if require_evidence and row.get("windows_build_commit") in {a["commit_sha"] for a in drafts if a.get("commit_sha")}:
                checks.append(dict(kind="windows_package", path="acceptance.json", check_id="windows_package",
                                   status="passed", exit_code=0, commit_sha=row["windows_build_commit"],
                                   detail="工作台已在该提交构建 EXE，打包后的程序通过启动验证。"))
            own_paths = {output.get("path") for output in definition["outputs"]}
            skipped = next((c for c in checks if c["kind"] == "unit_tests" and c["path"] in own_paths
                            and c["status"] == "passed"
                            and re.search(r"(?i)(?:skipped=|^# skipped\s+)[1-9]", c.get("detail",""), re.M)), None)
            require_all = re.search(r"不得跳过|禁止跳过|不能跳过|全部实跑", definition["completion_condition"])
            if require_evidence and require_all and skipped:
                verdict = "reject"
                note = (f"已实跑 {skipped['path']}，但有用例跳过。请核对该文件中的跳过条件与以下验收要求，"
                        "补跑所有必需场景并记录用例名与结果。需要上游提供可测试的入口时，提交涉及文件和"
                        "最小复现给仲裁。已有通过的场景需保留。验收要求：" + definition["completion_condition"][:1000])
            else:
                summaries = []
                inspected = set()
                for item in drafts:
                    commit = item.get("commit_sha")
                    if commit and commit in inspected:
                        continue
                    if commit:
                        inspected.add(commit)
                    content = (item.get("content") or "")[:12000]
                    if verifier and item.get("commit_sha"):
                        paths = list(dict.fromkeys([
                            *(o["path"] for o in definition["outputs"] if o.get("kind") == "git_commit" and o.get("path")),
                            *(path for a in drafts if a.get("commit_sha") == commit for path in a.get("changed_paths",[])),
                        ]))
                        budget = max(400, (48000 if require_evidence else 15500) // len(paths))
                        files = []
                        for path in paths:
                            source = verifier._git("show", commit + ":" + path)
                            excerpt = source
                            if len(source) > budget:
                                head = budget * 2 // 3
                                excerpt = (source[:head] + "\n[中间正文省略]\n" + source[-(budget-head):])
                            files.append(dict(path=path, characters=len(source), excerpt=excerpt,
                                              excerpt_is_partial=len(source)>budget))
                        summaries.append(dict(kind=item["kind"], paths=paths, files=files))
                        continue
                    outputs = [o.get("path") or o["id"] for o in definition["outputs"] if o["id"] == item["output_id"]]
                    summaries.append(dict(kind=item["kind"], paths=outputs, content=content))
                review_text = "\n".join([definition["title"], definition["completion_condition"], *definition["write_paths"]])
                guidance = self._project_guidance(key, pid, "review", review_text, "review")
                boundary = dict(current_task=id_, phase=definition["phase"],
                    verification_tasks=[t["id"] for t in definitions if t["phase"]=="verification"],
                    note="仅按当前阶段的真实可见结果复核。开发分支自测自身功能，合并节点修复跨模块问题，"
                         "合并之后再跑整体验收和浏览器检查。正式交付、归档、附件标识在所有节点通过后由工作台生成。"
                         "不得要求上游出示未来步骤的记录，也不得声明其已完成。实跑通过的测试及源码共同证明对应断言。"
                         "用户没有明确要求时，使用等效自动验证，不要求人工操作或指定内部实现。")
                try:
                    review_agent = with_project_tools(agent, verifier.repo if verifier else None,
                                                     next(iter(inspected)) if len(inspected) == 1 else None)
                    from .codebuddy_runtime import cli_node
                    with cli_node("task", rid, id_):
                        verdict, note = review_candidate(review_agent, definition, summaries, checks,
                                                         guidance=guidance, validation_boundary=boundary)
                except ReviewEvidenceError as error:
                    required_tests = set(test_paths(definition["outputs"]))
                    successful = {c["path"] for c in checks if c["kind"] == "unit_tests"
                                  and c["status"] == "passed" and c.get("exit_code") == 0
                                  and not re.search(r"(?im)(?:skipped=|^# skipped\s+)[1-9]",c.get("detail",""))}
                    if not (require_evidence and required_tests and required_tests <= successful
                            and not set(declared) - passed):
                        raise InvalidState(str(error),failure_code="REVIEW_EVIDENCE_UNAVAILABLE",task_id=id_) from error
                    verdict = "approve"
                    note = ("模型评审意见未通过引用校验。执行器已实跑并通过本版本全部登记的验收测试："
                            + "、".join(sorted(required_tests)) + "。")
        with self.db.tx():
            current = self._read(key)
            if current["status"] != "running":
                return
            live_task = self.db.snapshot(rid)["tasks"][id_]
            if live_task["state"] != "review":
                return
            expected = {a["output_id"]: a["version"] for a in drafts}
            if {a["output_id"]: a["version"] for a in live_task["artifacts"] if a["status"] == "draft"} != expected:
                return
            if verdict == "approve" and require_evidence:
                reviews = current.setdefault("verification_reviews", {})
                reviews[id_] = [[a["attempt_id"], a["output_id"], a["version"]] for a in drafts]
                self._save(current)
                self._event(key, f"{id_} 代码复核通过，等待实际验收", note)
                return
            self.db.review(rid, id_, verdict, expected,
                           note=note, actor_id="steward")
        self._event(key, f"{id_} {'已通过主理复核' if verdict == 'approve' else '被主理退回'}", note)

    def _pause_run(self, row, *, origin="system"):
        if row["run_id"]:
            with self.db.tx():
                run = self.db.snapshot(row["run_id"])
                if run["state"] == "active" and run["dispatch"] == "active":
                    self.db.set_dispatch(run["id"], True, origin=origin)


    def continue_after_arbitration(self, project_id, run_id, issue, *, automatic=False):
        decision = issue.get("decision") or {}
        if decision.get("outcome") not in ("amend","keep"):
            return ""
        with self.db.tx():
            row = next((item for item in self._all() if item["project_id"] == project_id
                        and item["run_id"] == run_id and item["stage"] == "develop"), None)
            if not row or row["status"] not in ("running", "failed"):
                return "新版契约已发布。当前运行保持暂停状态。"
            run = self.db.snapshot(run_id)
            if run["state"] != "active" or run["mode"] != "auto":
                return "新版契约已发布至相关节点。"
            task = run["tasks"][issue["source"]]
            failure = row.get("failure") or {}
            waiting = row["status"] == "failed" and failure.get("failure_code") == "ARBITRATION_REQUIRED"
            if row["status"] == "failed" and not waiting:
                return "新版契约已发布。当前还有其他执行问题。"
            if task["state"] != "failed":
                return "相关节点会在下一次派发收到新版契约。"
            attempt = (task["attempts"] or [{}])[-1]
            if issue.get("attempt_id") and issue["attempt_id"] != attempt.get("id"):
                return "节点已有更新的尝试，等待其结果。"
            source = issue["source"]
            retries = dict(row.get("retries", {}))
            if automatic and (row["status"] != "running" or retries.get(source, 0) >= MAX_DEVELOPMENT_RETRIES):
                return "已保留仲裁记录，未自动重试。"
            target = decision.get("repair_task_id") or issue.get("owner") or source
            note = decision.get("clause") or decision["reason"]
            if decision["outcome"] == "keep" and target != source:
                ref = run["plan_ref"]
                definition = next(item for item in self.db.plan_tasks(project_id,ref["id"],ref["version"])
                                  if item["id"] == source)
                self.db._return_upstream(run_id,source,target,note[:1800],"steward",
                                         phase=definition["phase"],states=("failed",),
                                         repair_paths=decision.get("repair_paths") or ())
            else:
                options = {"repair_paths":decision["repair_paths"]} if decision.get("repair_paths") else {}
                self.db.retry(run_id, source, note=note[:1000], **options)
            if automatic:
                retries[source] = retries.get(source, 0) + 1
                self._update(row["id"], retries=retries)
            if waiting:
                if run["dispatch"] == "paused":
                    # Automatic arbitration only runs while the job is active.
                    self.db.set_dispatch(run_id, False, origin="operator")
                self._update(row["id"], status="running", error=None, failure=None, gate=None,
                             activity=f"{target} 接手修复", activity_at=time(), timeout=0)
            self._message(row["id"], "steward", f"{target} 接手修复，{source} 将在原运行中复验。\n"
                          f"仲裁理由：{decision.get('reason') or note}")
        if waiting:
            self._spawn(row["id"])
        return f"{target} 已接手，{source} 将在原运行中复验。"

    def repair_task(self, key, body):
        """Queue the selected repair and resume its steward checkpoint together."""
        run_id = body.get("run_id")
        task_id = body.get("task_id")
        if not isinstance(task_id, str) or not isinstance(body.get("attempt_id"), str):
            raise InvalidReference("请选择需要修复的任务和失败尝试。")
        with self.db.tx():
            row = self._read(key)
            if row["run_id"] != run_id or not run_id or row["stage"] != "develop":
                raise InvalidState("这个任务不属于主理人当前运行。请刷新工作台。")
            if row["status"] not in ("failed", "paused", "running"):
                raise InvalidState("当前流程正在收尾或等待确认，请先处理该检查点。")
            if row.get("execution_policy")=="outcome-v1":
                from .outcome.operations import repair
                return repair(self,row,body)
            upstream = "target_task_id" in body
            if upstream:
                self.db.arbitration.report(run_id, {"source":task_id,"owner":body["target_task_id"],
                    "attempt_id":body["attempt_id"],"evidence":body.get("note")})
                self._message(key,"steward",f"{task_id} 的问题已交仲裁，关联节点 {body['target_task_id']}。")
                return self.public(key), self.workspace.run(row["project_id"],run_id)
            failure_code = (row.get("failure") or {}).get("failure_code")
            if row["status"] == "failed" and failure_code == "WINDOWS_BUILD_FAILED":
                snapshot = self.workspace.run(row["project_id"], run_id)
                task = snapshot["tasks"].get(task_id)
                if task and task["state"] == "review":
                    ref = snapshot["plan_ref"]
                    definition = next(item for item in self.db.plan_tasks(row["project_id"], ref["id"], ref["version"])
                                      if item["id"] == task_id)
                    if definition["phase"] != "verification" or snapshot["revision"] != body.get("expected_revision") or (
                            not task["attempts"] or task["attempts"][-1]["id"] != body["attempt_id"]):
                        raise VersionConflict("验收尝试已变化，请刷新操作台。")
                    versions = {item["output_id"]: item["version"] for item in task["artifacts"]
                                if item["status"] == "draft"}
                    snapshot = self.db.review(run_id, task_id, "reject", versions,
                                              note=row["error"], actor_id="steward")
                    body = {**body, "expected_revision": snapshot["revision"]}
            run = self.workspace.action(row["project_id"], run_id, "retry", body)
            if run["mode"] == "auto":
                if run["dispatch"] == "paused":
                    self.db.set_dispatch(run_id, False, origin="repair")
                retries = dict(row.get("retries", {}))
                retries.pop(task_id, None)
                receipt = f"{task_id} 已提交修复要求，正在恢复执行"
                self._update(key, status="running", gate=None, error=None, failure=None, retries=retries,
                             activity=receipt, activity_at=time(), timeout=0)
                note = body.get("note", "").strip()
                self._message(key, "steward", receipt + "。" + ("\n转交内容：" + note if note else ""))
        if run["mode"] == "auto":
            self._spawn(key)
        return self.public(key), self.workspace.run(row["project_id"], run_id)

    def _answer_spec_return(self, key, message, settings, confirmation):
        if (not isinstance(settings, dict) or set(settings) != {"handoff_id", "question"}
                or any(not isinstance(settings[k], str) or not settings[k].strip() for k in settings)
                or not isinstance(confirmation, dict) or type(confirmation.get("version")) is not int):
            raise InvalidReference("答复缺少问题或版本引用。请重新打开当前问题。")
        with self.review_lock, self.db.tx():
            row = self._read(key)
            handoff = row.get("spec_return") or {}
            ref = self._confirmation_ref(row, "spec") if (
                row["stage"] == "confirm" and row["status"] == "gate" and row["gate"] == "spec"
                and not row.get("clarification_hold") and row.get("clarification_scope") != TEXT_ONLY) else None
            question = handoff.get("question")
            if (not ref or confirmation != ref or handoff.get("handoff_id") != settings["handoff_id"]
                    or handoff.get("spec_id") != ref["id"] or handoff.get("version") != ref["version"]
                    or handoff.get("pending") or handoff.get("revised_version")
                    or not isinstance(question, str) or question.strip() != settings["question"]):
                raise InvalidState("问题或方案版本已变化。答复未提交，请重新打开当前问题。")
            self._message(key, "user", message)
            self._update(key, stage="decisions", status="running", gate=None, spec_return={
                **handoff, "question": None, "version": ref["version"], "pending": True, "user_choice": message})
        self._spawn(key)
        return self.public(key)

    def chat(self, key, message, command=None, settings=None, confirmation=None):
        from .outcome.followup import claim

        if (isinstance(settings, dict) and settings.get("request_id")
                and command in ("coordinate", "lead_ask", "continue", "retry", "pause")):
            with self.db._lock:
                before = self._read(key)
                run = before.get("run_id")
            if run and before.get("execution_policy") == "outcome-v1":
                if settings.get("run_id") and settings["run_id"] != run:
                    raise InvalidState("当前运行已切换，请核对消息所属轮次。")
                with claim(self.db.board, run, settings["request_id"], command,
                           [key, message, settings.get("hint"), confirmation]) as accepted:
                    if not accepted:
                        return self.public(key)
                    return self._chat(key, message, command, settings, confirmation)
        return self._chat(key, message, command, settings, confirmation)

    def _chat(self, key, message, command=None, settings=None, confirmation=None):
        if not isinstance(message, str) or not message.strip() or len(message.encode("utf-8")) > MAX_INPUT_BYTES:
            raise InvalidReference("请输入给主理人的消息（最多 1 MB（UTF-8））。")
        message = message.strip()
        if command in ("continue", "visual", "visual_ask", "visual_from_spec", "steward_spec", "answer_boundary", "ask_boundary"):
            from .studio.before_run import require_binding
            with self.db._lock:
                require_binding(self._read(key), self.agent())
        if command in ("ask_spec", "steward_spec"):
            from .studio.spec_questions import ask
            return ask(self, key, message, confirmation, manage=command == "steward_spec", settings=settings)
        if not command or command == "ask":
            from .studio import documents, spec_questions
            with self.review_lock, self.db._lock:
                draft = self._read(key)
                consult = (draft.get("gate") == "spec" and documents.enabled(draft)
                           and not draft.get("clarification_hold") and not (draft.get("spec_return") or {}).get("question"))
                if consult and confirmation is None:
                    confirmation = self._confirmation_ref(draft, "spec")
            if consult:
                return spec_questions.ask(self, key, message, confirmation)
        if command in ("visual", "visual_ask", "visual_from_spec"):
            from .studio.visual_chat import start
            return start(self, key, message, settings, readonly=command == "visual_ask",
                         from_spec=command == "visual_from_spec", confirmation=confirmation)
        if not command:
            with self.db._lock:
                visual_row = self._read(key)
            if visual_row.get("gate")=="design" and (visual_row.get("design") or {}).get("mode") in ("concept","art"):
                from .studio import design, visual_chat
                inputs = dict(settings) if isinstance(settings,dict) else {}
                inputs.setdefault("token",design._token(key, visual_row["design"]))
                return visual_chat.start(self,key,message,inputs)
        if command == "ask_boundary":
            from .outcome.questions import consult
            return consult(self, key, message, confirmation)
        if command == "answer_boundary":
            from .outcome.questions import answer
            return answer(self,key,message,confirmation,settings)
        if command == "answer_spec_return":
            return self._answer_spec_return(key, message, settings, confirmation)
        with self.db._lock:
            row = self._read(key)
            if row.get("gate") == "design" and command not in ("status", "cancel"):
                raise InvalidState("请在「视觉与技能」中选择或跳过。本次选择不会直接开始开发。")
            if row.get("boundary") and row.get("gate")=="boundary" and command not in ("status","cancel"):
                raise InvalidState("请直接在小组反问中答复，这一步不会确认产品方案。")
            observed_gate = (row["status"], row["stage"], row["gate"])
            observed_version = self._confirmation_ref(row, row["gate"]) if row["status"] == "gate" else None

        if command in ("coordinate", "lead_ask"):
            from .outcome.steward import advise
            context = settings if isinstance(settings, dict) else {}
            focus = context.get("hint")
            if (row.get("execution_policy") != "outcome-v1" or row["stage"] != "develop"
                    or not row.get("run_id") or context.get("run_id") != row["run_id"]):
                raise InvalidState("当前对话已切换运行，请刷新后再向主理人提问。")
            if focus is not None and not isinstance(focus, str):
                raise InvalidReference("请从当前运行选择一个节点。")
            answer = advise(self, row, message, question=command == "lead_ask", focus=focus,
                            request_id=context.get("request_id"))
            with self.db.tx():
                if self._read(key).get("run_id") != row["run_id"]:
                    raise InvalidState("已切换运行，答复保留在原运行记录中。")
                self._message(key, "user", message)
                self._message(key, "steward", answer)
            return self.public(key)

        if (not command and row.get("execution_policy")=="outcome-v1" and row["stage"]=="develop"
                and row.get("run_id") and not CHAT_QUESTION.search(message)):
            from .outcome.operations import chat_action
            dispatched = chat_action(self,row,message,settings)
            if dispatched is not None:
                return dispatched
        if row.get("clarification_hold") and row["status"] == "gate" and row["gate"] == "spec":
            return self._clarification_chat(key, message, command, settings, confirmation)
        if row.get("clarification_scope") == TEXT_ONLY:
            if command == "status":
                return self.public(key)
            raise InvalidState("本轮只处理文字草案，请等待当前问题就绪或使用新的独立对话。")
        intent = command
        answer = None
        if intent == "ask" and row.get("execution_policy") == "outcome-v1" and row["stage"] == "develop" and row.get("run_id"):
            intent, answer = self._interpret_chat(row, message, question=True)
        if not intent:
            words = message.strip("。！!？? ")
            question = bool(CHAT_QUESTION.search(message)) and not CHAT_FOLLOWUP_ACTION.search(message)
            count = None if question else re.fullmatch(r"(?:将讨论小组|讨论小组|分组数)?(?:改成|分成|设为)\s*(\d{1,10}|[二三四五六七八九十])\s*组", words)
            parallel = None if question else re.fullmatch(r"并发(?:数|上限)?(?:改成|设为|改为|用)?\s*([1-6一二三四五六])", words)
            if count or parallel:
                convert = lambda x: "一二三四五六七八九十".index(x)+1 if x in "一二三四五六七八九十" else int(x)
                settings = {}
                if count:
                    settings["group_count"] = convert(count[1])
                if parallel:
                    settings["parallel"] = convert(parallel[1])
                    if row.get("execution_policy") == "outcome-v1" and row.get("run_id") and row["stage"] == "develop":
                        from .outcome.operations import adjust_parallel
                        with self.db.tx():
                            rid = row["run_id"]
                            version = self.db.snapshot(rid)["plan_ref"]["version"]
                            updated = adjust_parallel(self, row["project_id"], rid,
                                                      dict(version=version, max_parallel=settings["parallel"]))
                            self._message(key, "user", message)
                            self._message(key, "steward", f"本轮并行上限为 {updated['max_parallel']} 项，保留当前进度。")
                        return self.public(key)
                intent = "redo"
            gate_names = {"方案确认":"spec", "开工确认":"plan", "集成验收确认":"verification", "交付确认":"delivery"}
            matched = [value for label, value in gate_names.items() if label in message]
            if not question and not intent and (matched or "全部确认" in message) and re.search(r"打开|开启|关闭|取消",message):
                current = set(row["settings"]["gates"])
                matched = set(matched or GATES)
                enabled = not bool(re.search(r"关闭|取消",message))
                self._message(key, "user", message)
                self._message(key, "steward", "已更新这一轮的确认点。")
                return self.set_gates(key, sorted(current | matched if enabled else current - matched))
            if intent:
                pass
            elif not question and re.search(r"不(?:要|准备|打算|想)?接手|(?:改成|改为|切换到)新建(?:仓库|项目)|从空目录开始", words):
                intent = "new_repository"
            elif re.fullmatch(r"(?:现在|目前)?(?:进度|查看进度|项目状态|卡在哪(?:一步)?|(?:进行)?到哪一步了|还在跑(?:吗|呢)?)", words):
                intent = "status"
            elif question:
                intent, answer = self._interpret_chat(row, message, question=True)
            elif (re.search(r"沿用|继承|基于|在.{0,18}的基础上|接着", words)
                  and re.search(r"旧(?:版|方案)|上(?:一|个)(?:版|轮|方案)|之前|已确认|原(?:有|来|先)|现有", words)
                  and re.search(r"迭代|出案|出方案|修订|改方案|生成.{0,8}方案", words)):
                intent = "inherit_spec"
            elif re.search(r"精简(?:方案|规格)|(?:方案|规格)改成目标卡|只保留(?:产品)?目标", words):
                intent = "product_goals"
            elif words in {"继续","开始","同意","确认","通过","确认继续","继续推进",
                           "继续未完成的任务","继续未完成任务","继续剩余任务","继续派发","恢复运行"}:
                intent = "continue"
            elif words in {"暂停","先暂停","停一下","别继续","停止派发"}:
                intent = "pause"
            elif words in {"重试","再试一次","重新尝试"}:
                intent = "retry"
            elif words in {"重跑","重新跑","重新开始"}:
                intent = "redo"
            elif (words in {"重拆任务","重新拆分任务","重新编排","按模块重新拆分"}
                  or re.search(r"(?:重做|重新|重跑|从).{0,18}(?:编排|任务分解)", words)):
                intent = "replan_manual" if "单步" in words else "replan"
            elif (row.get("execution_policy") != "outcome-v1" and row["stage"] == "plan"
                  and re.search(r"改用系统字体|改为系统字体|不随包.*字体", message)):
                intent = "font_system"
            else:
                intent, answer = self._interpret_chat(row, message)
        if intent in ("edit_spec", "apply_spec_edit"):
            return self._manual_spec_edit(key, settings, apply=intent == "apply_spec_edit")
        if intent not in CHAT_INTENTS:
            raise InvalidReference("未知主理人指令。")
        if row["stage"] == "discussion" and intent in ("continue", "retry"):
            return self.discussions.command(key, {"action":"advance"})
        if row["stage"] == "discussion" and intent == "revise":
            return self.discussions.command(key, {"action":"suggest", "text":message})
        self._message(key, "user", message)
        if intent == "update_locations":
            supplied = answer if isinstance(answer, dict) else settings
            changes = {name: supplied[name].strip() for name in ("directory", "delivery_directory")
                       if isinstance(supplied, dict) and isinstance(supplied.get(name), str)
                       and supplied[name].strip() and supplied[name].strip() in message}
            if not changes:
                self._message(key, "steward", "请给出要更换的完整路径，并说明它是代码仓库还是交付目录。")
                return self.public(key)
            try:
                return self.set_locations(key, changes)
            except DomainError as error:
                self._message(key, "steward", str(error))
                return self.public(key)
        if intent in ("upstream_return", "task_repair"):
            if row["stage"] != "develop" or not row["run_id"] or not isinstance(answer, dict):
                self._message(key,"steward","请打开当前运行的失败任务，并选择负责修复的上游节点。")
                return self.public(key)
            run = self.workspace.run(row["project_id"], row["run_id"])
            source = answer.get("source_task_id")
            target = answer.get("target_task_id") if intent == "upstream_return" else source
            note = answer.get("note")
            task = run["tasks"].get(source) if isinstance(source, str) else None
            attempt = (task["attempts"] or [{}])[-1] if task else {}
            if not (attempt.get("id") and isinstance(target,str) and isinstance(note,str) and note.strip()):
                self._message(key,"steward","说明哪个任务发现了问题、要交给谁，以及需要核对的具体现象。")
                return self.public(key)
            try:
                body = dict(run_id=run["id"], task_id=source, attempt_id=attempt["id"],
                            note=note.strip()[:1000], expected_revision=run["revision"])
                if intent == "upstream_return":
                    body["target_task_id"] = target
                job, _ = self.repair_task(key, body)
            except (InvalidReference, InvalidState, VersionConflict) as error:
                self._message(key,"steward",str(error))
                return self.public(key)
            return job
        if intent == "new_repository":
            try:
                return self.set_locations(key, {"repository_intent":"new"})
            except (InvalidReference, InvalidState) as error:
                self._message(key, "steward", str(error))
                return self.public(key)
        if intent in ("inherit_spec", "product_goals"):
            try:
                return self._inherit_project_spec(key, message, goals_only=intent == "product_goals")
            except InvalidState as error:
                self._message(key, "steward", str(error))
                return self.public(key)
        if intent == "font_system":
            if row.get("execution_policy") != "outcome-v1":
                return self._switch_to_system_fonts(key)
            intent = "revise"
        if intent in ("replan","rerace") and isinstance(confirmation,dict) and "restart" in confirmation:
            if self.public(key).get("restart") != confirmation["restart"]:
                raise VersionConflict("当前流程已变化，请重新打开确认窗口。")
        if intent == "rerace":
            if not isinstance(confirmation,dict) or not confirmation.get("restart"):
                raise InvalidReference("请先在重新出案窗口确认。")
            with self.review_lock, self.db.tx():
                row = self._read(key)
                if self.public(key).get("restart") != confirmation["restart"]:
                    raise VersionConflict("当前流程已变化，请重新打开确认窗口。")
                if row["run_id"]:
                    run = self.db.snapshot(row["run_id"])
                    if any(task["state"] == "running" for task in run["tasks"].values()):
                        raise InvalidState("已有任务正在收尾，结束后即可重新出案。")
                    if run["state"] == "active":
                        self.db.stop_run(run["id"])
                release = row.get("delivery") or {}
                commit = release.get("git_commit") or row.get("revision_base_commit")
                release_run = row["run_id"] if release.get("git_commit") else row.get("revision_base_run")
                previous = row.get("discussion_archive") or []
                if row.get("discussion"):
                    previous = [*previous,row["discussion"]]
                cfg = options({"gates":list(dict.fromkeys([*row["settings"]["gates"],"spec","plan"]))},row["settings"])
                self._update(key,stage="groups",status="running",settings=cfg,rerace=True,
                             phase=row["phase"]+1,run_id=None,groups=[],drafts={},race_progress={},discussion=None,
                             discussion_archive=previous,gate=None,accepted=[],confirmed_versions={},error=None,
                             failure=None,delivery=None,next_iteration_at=None,plan_checkpoint=None,returned_plan=None,
                             spec_return={},summary=None,retries={},stage_retries={},manual_debug=False,
                             manual_verification=None,verification_reviews={},windows_build_commit=None,
                             windows_build_signature=None,revision_base_commit=commit,revision_base_run=release_run)
            self._message(key,"steward","已开始新一轮出案。新方案和开工计划会分别等你确认。")
            self._spawn(key)
            return self.public(key)
        if intent in ("replan", "replan_manual"):
            if not row["project_id"] or row["status"] not in ("failed","paused","completed","gate","cancelled"):
                raise InvalidState("请在本轮暂停或失败后再重新拆分。")
            with self.review_lock, self.db.tx():
                row = self._read(key)
                if row["status"] not in ("failed","paused","completed","gate","cancelled") or not row["project_id"]:
                    raise InvalidState("当前流程已恢复执行，请先暂停派发。")
                if isinstance(confirmation,dict) and "restart" in confirmation:
                    if self.public(key).get("restart") != confirmation["restart"]:
                        raise VersionConflict("当前流程已变化，请重新打开确认窗口。")
                project = self.workspace.project(row["project_id"])
                spec = project["review"]["specification"]
                if not spec or spec["status"]!="confirmed":
                    raise InvalidState("当前没有可保留的确认版规格。")
                base_run = row.get("revision_base_run")
                base_commit = (row.get("delivery") or {}).get("git_commit") or row.get("revision_base_commit")
                if row["run_id"]:
                    run = self.db.snapshot(row["run_id"])
                    if any(task["state"] == "running" for task in run["tasks"].values()):
                        raise InvalidState("已有任务正在收尾，结束后即可重新编排。")
                    ref = run["plan_ref"]
                    previous_plan = self.db.get_plan(row["project_id"], ref["id"], ref["version"])["plan"]
                    if self._requires_desktop_replan(row, previous_plan):
                        recovered_run, recovered_commit = self._iteration_base(row, run["id"])
                        if recovered_commit:
                            base_run, base_commit = recovered_run, recovered_commit
                    if run["state"]=="active":
                        self.db.stop_run(run["id"])
                cfg = options({"gates":list(dict.fromkeys([*row["settings"]["gates"],"plan"]))},row["settings"])
                invocation_checkpoint = None
                if (intent=="replan" and row["status"]=="gate" and row["stage"]=="start" and row["gate"]=="plan"
                        and not row["run_id"] and project_profile(project["review"]["requirement"])=="cli"):
                    latest = self.workspace.plans.latest(row["project_id"])
                    plan = latest["plan"] if latest else None
                    if plan and plan["base_commit"] and plan["spec_ref"]=={k:spec[k] for k in ("id","version")}:
                        invocation = paired_cli_invocation_issue(spec, plan["tasks"])
                        if invocation:
                            invocation_checkpoint=dict(spec_version=spec["version"],
                                source_plan={k:plan[k] for k in ("id","version")}, tasks=plan["tasks"],
                                feedback=invocation, require_change=True, paired_cli_only=True)
                            self._event(key,"只复核当前双输入命令，保留规格及任务边界",invocation)
                self._update(key,settings=cfg,stage="plan",status="running",run_id=None,retries={},
                              revision_base_commit=base_commit,revision_base_run=base_run,
                             verification_reviews={}, windows_build_signature=None, windows_build_commit=None,
                             manual_verification=None,
                             manual_debug=intent=="replan_manual", gate=None, plan_checkpoint=invocation_checkpoint, returned_plan=None,
                             accepted=[g for g in row["accepted"] if g=="spec"],error=None,delivery=None,
                             failure=None,next_iteration_at=None)
            note = "开工后到工作台点「单步派发」，有待审产物时可批准或退回。" if intent=="replan_manual" else ""
            self._message(key,"steward",("只复核当前计划的入口命令，保留业务任务和确认规格；新版本仍需单独确认开工。"
                          if invocation_checkpoint else "从已确认的方案重新编排，保留历史运行。新计划会先停在开工前。"+note))
            self._spawn(key)
            return self.public(key)
        if intent == "revise" and row["status"] == "gate" and (row.get("spec_return") or {}).get("question"):
            feedback = row["spec_return"]
            version = self.workspace.project(row["project_id"])["review"]["specification"]["version"]
            self._update(key, stage="decisions", status="running", gate=None,
                         spec_return={**feedback,"question":None,"version":version,"pending":True,"user_choice":message})
            self._spawn(key)
            return self.public(key)
        if intent == "revise" and row["project_id"]:
            with self.review_lock:
                spec = self.workspace.project(row["project_id"])["review"]["specification"]
            if spec:
                return self._begin_project_revision(key, message,
                    expected_spec=confirmation if command == "revise" and row.get("gate") == "spec" else None,
                    interface=settings.get("interface") if command=="revise" and isinstance(settings,dict) else None,
                    follow_gates=(
                    command == "revise" and isinstance(settings, dict) and settings.get("follow_gates") is True))
        if intent in ("revise", "redo"):
            markdown = row["markdown"] + ("\n\n## 用户指定的本轮修改\n\n" + message if intent == "revise" else "")
            if len(markdown.encode("utf-8")) > MAX_INPUT_BYTES:
                raise InvalidReference("新需求超过 1 MB（UTF-8），请简化后重新提交。")
            cfg = options(settings or {}, row["settings"])
            if (cfg["directory"] and row["target"] and row["target"].get("repo")
                    and Path(cfg["directory"]).resolve() == Path(row["target"]["repo"])):
                cfg["directory"] = str(Path(cfg["directory"]) / ("revision-" + uuid4().hex[:8]))
            self._stop_for_revision(key)
            with self.db._lock:
                previous = self._read(key)["messages"]
            new = self.start(markdown, cfg, phase=row["phase"]+1, prior_messages=previous)
            self._message(new["id"], "steward", "已保留上一轮。我会按你的调整重新生成方案、任务和交付。")
            return self.public(new["id"])
        from .outcome import interventions

        request_id = settings.get("request_id") if isinstance(settings, dict) else None
        if intent == "pause":
            if row["status"] == "completed" and row.get("next_iteration_at"):
                with self.db.tx():
                    if self._read(key)["status"] == "completed":
                        self._update(key,next_iteration_at=None)
                        self._message(key,"steward","已停止自动开启下一轮。")
                return self.public(key)
            if row["status"] != "running":
                self._message(key, "steward", "这轮当前没有继续派发。")
                return self.public(key)
            with self.db.tx():
                self._update(key, status="pausing")
                self._pause_run(row, origin="operator")
                interventions.operator(self.db.db, row, "pause", request_id)
            self._message(key, "steward", "已停止派发新任务；已发出的调用会收尾，之后停在当前检查点。")
        elif intent in ("continue","retry"):
            feedback = row.get("spec_return", {})
            if row["status"] == "gate" and row["gate"] == "spec" and (feedback.get("question") or feedback.get("count", 0) > 2):
                spec = self.workspace.project(row["project_id"])["review"]["specification"]
                if spec["version"] == feedback["version"]:
                    if "spec" not in row["settings"].get("gates", []) and spec.get("status") == "draft":
                        with self.review_lock:
                            self.workspace.reviews.change(
                                row["project_id"], "confirm",
                                {"expected_version": spec["version"]}, actor="steward")
                        self._message(key, "steward", "方案修订已自动确认；计划冲突转回任务修复。")
                    else:
                        self._message(key,"steward",feedback.get("question") or "请先按退回意见修改并保存方案，再继续。")
                        return self.public(key)
            with self.review_lock, self.db.tx():
                row = self._read(key)
                if row["gate"]=="plan" and self._amendment_view(row):
                    raise InvalidState("当前修改草稿尚未复核，不能确认开工。")
                if confirmation is not None or observed_version is not None:
                    actual = self._confirmation_ref(row, row["gate"]) if row["status"] == "gate" else None
                    expected = observed_version if confirmation is None else confirmation
                    if expected == {}:
                        expected = None
                    gate_changed = (row["status"], row["stage"], row["gate"]) != observed_gate
                    if actual != expected or (gate_changed and (actual is not None or observed_version is not None)):
                        raise InvalidState("待确认版本已变化。请查看最新版本，并重新确认。")
                if row["status"] == "gate":
                    ref = self._confirmation_ref(row, row["gate"])
                    if ref:
                        row.setdefault("confirmed_versions", {})[row["gate"]] = ref
                    row["accepted"] = [*row["accepted"], row["gate"]]
                if row["status"] in ("gate", "paused", "pausing", "failed"):
                    if row.get("execution_policy") == "outcome-v1":
                        if row["status"] == "gate" and row["gate"] == "spec":
                            if not interventions.confirm(self.db.db, key):
                                interventions.operator(self.db.db, row, "requirements", request_id)
                        else:
                            interventions.operator(self.db.db, row,
                                                   "confirm" if row["status"] == "gate" else "resume", request_id)
                    was_pausing = row["status"] == "pausing"
                    if row["status"] != "gate" and row["stage"] == "develop" and row["run_id"]:
                        run = self.workspace.run(row["project_id"], row["run_id"])
                        if run["state"]=="active" and row.get("execution_policy")=="outcome-v1":
                            from .outcome.recovery import resume
                            resume(self,row,run)
                        elif run["state"] == "active" and run["mode"] != "manual":
                            for task in run["tasks"].values():
                                if task["state"] != "failed":
                                    continue
                                details = self._attempt_error_details(task)
                                if details.get("environment_blocked") or details.get("workbench_fault"):
                                    self.db.retry(row["run_id"], task["task_id"])
                    if row["status"] == "failed":
                        row["retries"] = {}
                        row["stage_retries"] = {}
                    row.update(status="running", gate=None, error=None, failure=None)
                    if not was_pausing:
                        row.update(activity="正在继续", activity_at=time(), timeout=0)
                    self._save(row)
                    resume = True
                else:
                    resume = False
            if resume:
                self._message(key, "steward", "已撤销暂停。当前调用结束后会继续派发。"
                              if was_pausing else "我会从当前检查点继续，不会让你逐项填写。")
                self._spawn(key)
            else:
                self._message(key, "steward", "当前没有可恢复的暂停点。需要调整时，可以直接告诉我改哪里。")
        elif intent == "status":
            statuses = dict(running="正在推进", failed="遇到错误", paused="已暂停", pausing="正在收尾",
                            gate="等你选择的确认点", completed="已完成", cancelled="已停止")
            failures = self._evidence(row)
            if failures:
                item = failures[0]
                answer = f"卡在 {item['task']}（{item['title']}）。"
                answer += item["reason"] or "尝试记录没有留下更具体的原因。"
                answer += f"当前已有 {item['attempts']} 次尝试；后续依赖不会带着不合格的产物继续。"
                if "空文件" in item["reason"] or "文件正文" in item["reason"]:
                    answer += "建议说「重拆任务」，先对齐交接文档，再把各功能分开实现。"
            else:
                reason = row["error"] or row["activity"]
                answer = f"目前{statuses.get(row['status'],row['status'])}，在{STAGES[row['stage']]}。{reason}"
            self._message(key, "steward", answer)
        else:
            self._message(key, "steward", answer or "你可以问我当前步骤的情况，或告诉我想调整的内容。")
        return self.public(key)

    def _existing_product(self, row):
        pid = row["project_id"]
        if not pid:
            return None
        target = self.workspace.delivery.target(pid)
        source_run = (row.get("spec_return") or {}).get("source_run") or row.get("run_id")
        run_id, commit = self._iteration_base(row, source_run)
        releases = self.workspace.delivery.releases(pid)
        release = next((item for item in releases if item.get("git_commit") == commit and commit), None)
        return dict(repository_configured=bool(target.get("repo")),
                    repository=target.get("repo"), delivery_directory=target.get("delivery_directory"),
                    delivery_directory_exists=bool(target.get("delivery_directory")
                                                   and Path(target["delivery_directory"]).is_dir()),
                    release_count=len(releases), base_run=run_id, base_commit=commit,
                    archive_files=release.get("release_files", []) if release else [])

    def _interpret_chat(self, row, message, *, question=False):
        if row.get("execution_policy") == "outcome-v1" and row["stage"] == "develop" and row.get("run_id"):
            from .outcome.steward import advise
            return "ask", advise(self, row, message, question=question)
        failures = self._evidence(row)
        reasons = [row["error"] or "", *(item["reason"] for item in failures)]
        docker_required = any(re.search(r"SE_AGENT_TEST_IMAGE|Docker|测试镜像", reason) for reason in reasons)
        explanation = ("镜像给测试提供固定的运行环境和项目依赖，让工作台能在隔离环境中验收。"
                       "当前记录显示测试环境检查没过，集成测试还没有运行。")
        handoff_graph = []
        if row["stage"] == "develop" and row["run_id"]:
            run = self.db.snapshot(row["run_id"])
            ref = run["plan_ref"]
            handoff_graph = [dict(id=task["id"], title=task["title"], depends_on=task["depends_on"],
                                  state=run["tasks"][task["id"]]["state"])
                             for task in self.db.plan_tasks(row["project_id"],ref["id"],ref["version"])]
        agent = self.agent()
        if agent:
            try:
                target = self.workspace.delivery.target(row["project_id"]) if row["project_id"] else {}
                chat_agent = with_project_tools(agent, target.get("repo"), row.get("revision_base_commit"))
                parsed = chat_agent("steward_chat", dict(
                    message=message, question_only=question, stage=STAGES[row["stage"]],
                    status=row["status"], activity=row["activity"], workflow_error=row["error"],
                    project_requirements=row["markdown"][:1800],
                    existing_product=self._existing_product(row),
                    repository_intent=row["settings"].get("repository_intent"),
                    recent=row["events"][-5:], failure_evidence=failures,
                    workflow_capabilities="可以读取绑定的仓库与交付位置，按用户明确提供的路径修改位置。"
                    "可以暂停派发、恢复检查点、按证据在原运行修复任务，或者把问题交给仲裁。"
                    "开发、集成或验收节点可把问题和证据发给独立仲裁。"
                    "仲裁维持约定、发布兼容的新版约定或记为下轮事项。兼容更新通知相关节点，原运行继续。"
                    "可通过任务会话或主理人发起。咨询不会直接派发。",
                    handoff_graph=handoff_graph,
                    environment_context=explanation if docker_required else "",
                    conversation=[dict(role=m["role"], text=m["text"][:480]) for m in row["messages"][-8:]]))
            except AgentError:
                unavailable = "主理人模型暂时无法回答，稍后可以再问一次。"
                return "ask", explanation + unavailable if docker_required else unavailable
            if isinstance(parsed, dict):
                intent = parsed.get("intent")
                if not question and intent in ("upstream_return", "task_repair"):
                    return intent, parsed.get("handoff")
                if not question and intent == "update_locations":
                    return intent, parsed.get("locations")
                if not question and intent in CHAT_INTENTS and intent != "ask":
                    return intent, None
                answer = parsed.get("reply")
                if isinstance(answer, str) and answer.strip():
                    return "ask", answer.strip()[:1100]
        if question:
            if docker_required:
                return "ask", explanation
            reason = (failures[0]["reason"] if failures else row["error"]) or ""
            return "ask", (f"当前记录是「{reason}」。" if reason else "") + "当前没有模型答复，暂时无法进一步判断原因。"
        if re.match(r"^(改成|把|请改|想改|修改|增加|删除|去掉|加上|调整|改一下|别做)", message):
            return "revise", None
        if re.search(r"到哪一?步|还要|进度|还在跑|没动|状态|卡在哪", message):
            return "status", None
        if docker_required:
            return "ask", explanation
        return "ask", None

    def _stop_for_revision(self, key):
        with self.db.tx():
            row = self._read(key)
            if row["status"] not in ("completed","cancelled"):
                row.update(status="cancelled", activity="已切换到下一轮", timeout=0, gate=None)
                self._save(row)
        self._pause_run(row, origin="revision")

    def set_budget(self, key, body):
        """Keep the same limits through discussion, planning, execution and repairs."""
        with self.db.tx() as db:
            row = self._read(key)
            if row.get("execution_policy")!="outcome-v1" or row["status"] in ("completed","cancelled"):
                raise InvalidState("本轮预算只可在当前自主流程调整。")
            if body.get("phase")!=row["phase"] or body.get("run_id")!=row.get("run_id"):
                raise InvalidState("项目已进入新的阶段，请先刷新再调整预算。")
            old, previous = row["settings"], body.get("previous")
            keys = ("max_calls","max_seconds")
            if not isinstance(previous,dict) or any(previous.get(name)!=old[name] for name in keys):
                raise InvalidState("预算已在其他窗口调整，请刷新后再操作。")
            limits = {name:body.get(name) for name in keys}
            row["settings"] = options(limits, old)
            if row.get("run_id"):
                from .outcome.operations import adjust_budget
                adjust_budget(self,row["project_id"],row["run_id"],limits)
            elif row["stage"]=="start" and row.get("reviewed_plan"):
                ref = row["reviewed_plan"]
                db.execute("UPDATE outcome_plans SET settings=json_set(settings,'$.max_calls',?,'$.max_seconds',?) "
                           "WHERE project=? AND plan=? AND version=?",
                           (limits["max_calls"],limits["max_seconds"],row["project_id"],ref["id"],ref["version"]))
            if not row.get("run_id"):
                if any(old[k] != limits[k] for k in keys):
                    from .outcome import interventions

                    interventions.operator(db, row, "budget", body.get("request_id"), origin="authorization")
                self.db.board.clock.adjust(("plan", key), limits["max_seconds"]-old["max_seconds"])
            self._save(row)
            self._event(key, f"调整本轮总预算 · {limits['max_calls']} 次调用，{limits['max_seconds']} 秒执行时间")
        return self.public(key)

    def set_gates(self, key, gates):
        with self.db.tx():
            row = self._read(key)
            settings = options({"gates":gates}, row["settings"])
            if row.get("execution_policy")=="outcome-v1" and "spec" not in settings["gates"]:
                settings["gates"].append("spec")
            if row.get("qa_fresh_return_requires_plan_gate") and "plan" not in settings["gates"]:
                raise InvalidState("隔离复验必须保留开工确认。")
            if row["settings"]["gates"] != settings["gates"]:
                from .outcome import interventions

                interventions.operator(self.db.db, row, "gates", origin="authorization")
            row["settings"] = settings
            resume = (row["status"] == "gate" and row["gate"] not in ("discussion","boundary","design")
                      and row["gate"] not in settings["gates"] and not row.get("clarification_hold"))
            if resume:
                row.update(status="running", gate=None)
            self._save(row)
        if resume:
            self._spawn(key)
        return self.public(key)

    def set_locations(self, key, body):
        with self.db.tx():
            row = self._read(key)
            locations = {name:body[name] for name in ("directory", "delivery_directory", "repository_intent")
                         if name in body}
            cfg = options(locations, row["settings"])
            if any(row["settings"].get(k) != cfg.get(k) for k in locations):
                from .outcome import interventions

                interventions.operator(self.db.db, row, "location", body.get("request_id"), origin="authorization")
            pid = row["project_id"]
            if pid:
                current = self.workspace.delivery.target(pid)
                output = cfg["delivery_directory"].strip()
                repo = cfg["directory"].strip() or current["repo"]
                mode = cfg["repository_intent"] or ("existing" if current.get("takeover") else "new")
                if row["status"] in RUNNING and (not current["repo"] or
                        (cfg["directory"] and Path(cfg["directory"]).resolve() != Path(current["repo"]))):
                    raise InvalidState("请先暂停派发，再修改代码仓库位置。")
                if mode == "new" and current.get("takeover") and (not repo or Path(repo).resolve() == Path(current["repo"])):
                    raise InvalidReference("当前目录已有接手的代码。请为新仓库选择一个空文件夹。")
                if repo:
                    data = self.workspace.configure_target(pid, repo, real=True, intent=mode,
                                                           delivery_path=output or None)
                elif output and mode == "new":
                    data = self.workspace.configure_target(pid, output)
                else:
                    data = None
                target = data["target"] if data else current
                fields = dict(target=target)
                code = (row.get("failure") or {}).get("failure_code")
                location_error = code in {"EXISTING_REPOSITORY_REQUIRED", "PROJECT_LOCATION_REQUIRED",
                                          "PROJECT_REPOSITORY_CONFLICT"} or row["error"] == "接手项目需要选择已有 Git 仓库根目录。"
                if row["status"] == "failed" and row["stage"] == "plan" and location_error:
                    fields.update(status="paused", error=None, failure=None, timeout=0,
                                  activity="位置已更新，可以从任务编排继续")
                self._update(key, settings=cfg, **fields)
                label = "已保存为新建项目" if mode == "new" else "已保存为接手已有仓库"
                receipt = f"{label}。"
                if target["repo"]:
                    receipt += f"代码仓库在 {target['repo']}。"
                if target["delivery_directory"]:
                    receipt += f"交付目录为 {target['delivery_directory']}。"
                self._message(key, "steward", receipt)
            else:
                self._update(key, settings=cfg)
        return self.public(key)
