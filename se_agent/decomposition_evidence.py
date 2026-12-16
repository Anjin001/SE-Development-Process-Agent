"""Validate the model's fresh task decomposition without supplying a graph.

The owner count, names, file layout and actual handoffs are model proposals.
This module never edits files, authorizes runtime data writes or dispatches.
"""
from copy import deepcopy
import re

GUIDANCE = (
    "先从同一份确认规格识别需要交付的业务职责，再由你决定工作包数量和名字。"
    "单一改动或同一产品文件没有真实拆分边界就保留一个所有者；有不同且可分别验收的产物才分开。"
    "每个开发模块的 file_paths 列明实际独占的产品文件；是否需要新单测文件按该职责决定。"
    "scope 写明哪条需求、具体输出以及如何验收，能用样例分别验证时说明，不承诺实际并行。"
    "可用 decision_ids 引用本规格已有且与本模块需求相交的决定，不造编号。"
    "只有消费者确实需要前置实现时才声明 inputs_from，键是直接提供方 slug，"
    "值格式为「上游已声明的实际相对产物路径 :: 消费方拿它做什么」；"
    "仅共享已有约定/测试样例时不添加等待依赖。"
    "如果同一产品有不同操作，只按确认规格标明每个操作读哪些来源、可写入哪些派生目标和谁只读消费；"
    "不因拆分增加用户参数、凭空写入原始文件、引入服务、打包或扩大已确认的交付物。"
)
_TEST_NAME = re.compile(r"^(?:test_|tests?\.|spec\.)|(?:[._-](?:test|spec))\.[a-z0-9]+$", re.I)
_NONPRODUCT = {"test", "tests", "__tests__", "spec", "specs", "docs", "doc", "examples", "fixtures"}
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs"}
_TEST_SUFFIX = re.compile(r"\.(?:py|js|mjs|cjs|ts|tsx|jsx|rs|go|rb|sh|ps1|java|cs|cpp|c|lua|gd)$",re.I)
_NO_EVIDENCE = re.compile(
    r"不(?:提供|运行|执行|进行|安排|需要|验证|测试|检查)|不做|无需|仅承诺|尚未(?:运行|验证|测试)|"
    r"(?:以后|之后|后续|将来|下轮|待准备后)再?(?:验收|验证|测)|待测|待验证|"
    r"\b(?:not|never|won't|later|future|deferred|pending|unverified)\b", re.I
)
_RUN_ACTION = re.compile(r"实际(?:运行|执行|调用)|运行|执行|调用|打开|操作|以 .*验收|断言|assert|invoke|run|execute|open|exercise|compare",re.I)
_ACCEPTANCE = re.compile(
    r"验收|用例|自测|验证|测试|应(?:返回|显示)|能够|可(?:从|通过)|"
    r"\b(?:acceptance|test\w*|assert\w*|verif\w*|returns?|shows?|displays?|produces?|rejects?|"
    r"expected|observed|succeeds?|fails?|preserves?|observable)\b", re.I)


def _affirmative(rx,text):
    return any(rx.search(clause) and not _NO_EVIDENCE.search(clause)
               for clause in re.split(r"[。；，.!;\n]",text))


def _verification_product(task):
    # A real runner/check or an executable owned test, not a promise in docs.
    for o in task["outputs"]:
        value=o.get("path")
        if not isinstance(value,str) or not value:
            continue
        checks=(o.get("validation") or {}).get("checks",())
        if checks and o.get("kind")=="git_commit":
            return True
        path=value.casefold()
        if (_TEST_SUFFIX.search(path) and (any(p in _TEST_DIRS for p in path.split("/")[:-1])
                                          or _TEST_NAME.search(path.split("/")[-1]))):
            return True
    return False


def _production(path):
    parts = path.casefold().split("/")
    return (not any(p in _NONPRODUCT for p in parts[:-1]) and not _TEST_NAME.search(parts[-1])
            and not parts[-1].startswith(("readme", "changelog", "license")))


def _same_path_tree(a, b):
    a,b=a.casefold().split("/"),b.casefold().split("/")
    size=min(len(a),len(b))
    return a[:size]==b[:size]


def _fail(text):
    raise ValueError(text)


def validate_dynamic(payload, validate, spec):
    """Freeze exact refs, ownership and artifact-to-role edges of a model proposal."""
    if not isinstance(payload, dict):
        _fail("需要提供可复核的模块对象")
    modules = validate(payload.get("modules"))
    by_slug={m["slug"]:m for m in modules}
    raw_by_slug={m["slug"]:m for m in payload["modules"]}
    declared={}
    valid_decisions = {x["id"]:set(x["requirement_ids"]) for x in spec.get("decisions", ())}
    all_paths=[]
    for m in modules:
        slug=m["slug"]
        owned=list(dict.fromkeys(m["file_paths"]+m["extra_output_paths"]))
        products=tuple(p for p in m["file_paths"] if _production(p))
        if not products:
            _fail(f"{slug} 未声明自己实际交付的产品文件；测试或说明不能代替生产产物")
        if not _affirmative(_ACCEPTANCE,m["scope"]):
            _fail(f"{slug} 缺少可从其真实产物核对的验收条件")
        declared[slug]=products
        for path in owned:
            if any(_same_path_tree(path, other) for other in all_paths):
                _fail(f"{slug} 的文件与另一份已声明产物重叠")
            all_paths.append(path)
        ids=raw_by_slug[slug].get("decision_ids")
        if ids is not None:
            if (not isinstance(ids,list) or any(not isinstance(i,str) or i not in valid_decisions
                    or not valid_decisions[i].intersection(m["requirement_ids"]) for i in ids)
                    or len(ids)!=len(set(ids))):
                _fail(f"{slug} 的决定编号不属于对应确认需求")
            m["confirmed_decisions"]=list(ids)
    for m in modules:
        typed={}
        for upstream, statement in m["inputs_from"].items():
            art, sep, purpose = statement.partition("::")
            art,purpose=art.strip(),purpose.strip()
            if (upstream not in by_slug or not sep or art not in declared[upstream]
                    or not purpose or "::" in purpose or "\n" in purpose
                    or len(purpose)<4 or len(purpose)>180 or part_is_placeholder(purpose)):
                _fail(f"{m['slug']} → {upstream} 缺少精确的生产产物路径及实际消费用途")
            typed[upstream]=(art,purpose)
        m["verified_handoffs"]=typed
    return modules


def part_is_placeholder(text):
    return bool(re.fullmatch(r"(?:待定|待确认|后续再定|未决定|占位符|todo|tbd|n/?a)[.。… ]*",text,re.I))


def plan_proof(tasks, modules):
    """Ensure model roles survived the existing template that composes the real plan."""
    by_slug={}
    owned=[]
    for task in tasks:
        for path in task["write_paths"]:
            if any(_same_path_tree(path, other) for other in owned):
                _fail("模块产物与集成、测试、文档或其它任务的实际写入范围重叠")
            owned.append(path)
    by_id={task["id"]:task for task in tasks}
    for module in modules:
        outputs = tuple(module["file_paths"] + module["extra_output_paths"])
        owners = [t for t in tasks if t["phase"]=="development" and t["role"]=="develop"
                  and set(outputs).issubset(t["write_paths"])]
        if len(owners)!=1 or owners[0]["id"] in by_slug.values():
            _fail(f"{module['slug']} 的实际开发负责人未唯一对应其生产产物")
        by_slug[module["slug"]]=owners[0]["id"]
    proof=[]
    for module in modules:
        item=by_id[by_slug[module["slug"]]]
        handoff=[]
        for u,(artifact,purpose) in module["verified_handoffs"].items():
            edge=by_slug[u]
            outputs=[o for o in by_id[edge]["outputs"] if o.get("path")==artifact]
            if (edge not in item["depends_on"] or artifact not in by_id[edge]["write_paths"]
                    or len(outputs)!=1 or not outputs[0].get("id") or not _production(artifact)
                    or f"{edge} 提供 {artifact} :: {purpose}" not in item["completion_condition"]):
                _fail(f"{module['slug']} 的直接交接未与上游实际任务、产物和用途绑定")
            handoff.append(dict(producer=edge, output_id=outputs[0]["id"], path=artifact, purpose=purpose))
        proof.append(dict(id=item["id"],depends=list(item["depends_on"]),paths=list(item["write_paths"]),
                          outputs=deepcopy(item["outputs"]), handoff=handoff,
                          decisions=list(item["decision_ids"]), requirements=list(item["requirement_ids"]),
                          role=item["role"]))
    owners={x["id"] for x in proof}
    if len(owners)!=sum(t["phase"]=="development" for t in tasks):
        _fail("计划中出现未对应模型模块的额外开发任务")
    return dict(owners=proof, acceptance=acceptance_routes(tasks,owners))


def acceptance_routes(tasks, owners):
    # Do not prescribe file names or an extra testing framework. Require the
    # existing execution/verification tasks to reach the actual business outputs.
    by_id={t["id"]:t for t in tasks}
    def ancestors(t):
        result=set()
        todo=list(t["depends_on"])
        while todo:
            key=todo.pop()
            if key in result or key not in by_id:
                continue
            result.add(key);todo.extend(by_id[key]["depends_on"])
        return result
    integrations={t["id"] for t in tasks if t["phase"]=="integration" and owners.issubset(ancestors(t))}
    routes=[]
    for test in (t for t in tasks if t["phase"]=="verification" and t["role"]=="review"):
        if not _verification_product(test) or not _affirmative(_RUN_ACTION,test["completion_condition"]):
            continue
        before=ancestors(test)
        if not owners.issubset(before):
            continue
        through=sorted(integrations & before)
        # A single/lateral product already consumable from its owner does not
        # need a new integration node. If a real integration stage does exist
        # for these owners, do not count an alternative that skips it.
        if through or not integrations:
            routes.append(dict(test=test["id"],through=through))
    if not routes:
        _fail("独立验收须覆盖实际业务产物；有真实集成时应从该入口验收")
    return routes


def extend_review_outputs(proof, tasks):
    """After repair_tasks validates additions, retain the original ownership as a floor."""
    revised = deepcopy(proof)
    by_id = {t["id"]: t for t in tasks}
    for owner in revised["owners"]:
        task = by_id.get(owner["id"])
        if not task:
            continue
        paths, outputs = task["write_paths"], task["outputs"]
        if paths[:len(owner["paths"])] != owner["paths"] or outputs[:len(owner["outputs"])] != owner["outputs"]:
            continue
        additions = outputs[len(owner["outputs"]):]
        if additions and all(o["kind"] == "git_commit" for o in additions) and (
                [o["path"] for o in additions] == paths[len(owner["paths"]):]):
            owner.update(paths=list(paths), outputs=deepcopy(outputs))
    preserve_proof(revised, tasks)
    return revised


def restore_handoff_text(proof, tasks):
    """Render unchanged typed edges again after an agent rewrites acceptance prose."""
    by_id = {t["id"]: t for t in tasks}
    for owner in proof["owners"]:
        task = by_id.get(owner["id"])
        if not task or task["depends_on"] != owner["depends"]:
            continue
        for edge in owner["handoff"]:
            label = f"{edge['producer']} 提供 {edge['path']} :: {edge['purpose']}"
            if label not in task["completion_condition"]:
                task["completion_condition"] += "。直接前置产物：" + label


def preserve_proof(proof, tasks):
    by_id={t["id"]:t for t in tasks if t["phase"]=="development"}
    if set(by_id)!={r["id"] for r in proof["owners"]}:
        _fail("复审不得隐式增删已有生产负责人")
    for row in proof["owners"]:
        t=by_id[row["id"]]
        if (t["role"]!=row["role"] or t["depends_on"]!=row["depends"] or t["write_paths"]!=row["paths"]
                or t["outputs"]!=row["outputs"] or t["decision_ids"]!=row["decisions"]
                or t["requirement_ids"]!=row["requirements"]
                or any(f"{e['producer']} 提供 {e['path']} :: {e['purpose']}" not in t["completion_condition"]
                       or not any(o["id"]==e["output_id"] and o["path"]==e["path"]
                                  for o in by_id[e["producer"]]["outputs"])
                       for e in row["handoff"])):
            _fail("复审未保留模型产物、直接交接、确认需求或决定；不能静默改成另一条流程")
    valid=acceptance_routes(tasks,set(by_id))
    if not any(route in valid for route in proof["acceptance"]):
        _fail("复审未保留已证实的实际入口至独立验收路径")

