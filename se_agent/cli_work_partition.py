"""Bounded planning proposal for an independently testable pair of CLI owners."""
import re

from .cli_delivery_contract import _evidence_text, _NOT_ASSERTED


_INGEST = re.compile(r"表头|列名|必填|字段校验|坏行|异常行|无效记录|输入格式|解码")
_COMPARE = re.compile(r"(?:跨表|两表|两份(?:数据|记录|清单))[^。；]{0,38}(?:比较|比对|核对|对账|集合)"
                      r"|(?:比较|比对|核对|对账)[^。；]{0,38}(?:两张|两份|两个|双方|二者)|集合差|差集")
_NEGATIVE = re.compile(r"(?:不(?:做|需要|要求|提供|进行|实现)|无需|取消)(?:做|进行|实现)?[ \t]*(?:跨表|两表|输入校验|差集|表头)")
_FIELD_SPEC = re.compile(r"([a-z][a-z0-9_]{0,23})[ \t]*[:：][ \t]*(str|int|bool)")
_HANDOFF = re.compile(r"(?:^|[\n。；;])\s*CLI-HANDOFF[ \t]+(input|comparison)[ \t]+([^。；;\n]+)\s*$")



def partition_hint(specification, policy):
    if (not policy.path_roles or not policy.readonly_source or policy.windows_exe or
            specification.get("status")!="confirmed"):
        return None
    ingest, compare = [], []
    for row in specification.get("decisions",()):
        text=row.get("choice")
        if not isinstance(text,str) or not row.get("id"):
            continue
        clauses=[c.strip() for c in re.split(r"[。；;\n]",_evidence_text(text))]
        keep="；".join(c for c in clauses if not _NOT_ASSERTED.match(c)
                      and not _NEGATIVE.search(c) and not c.endswith(("？","?")))
        if _INGEST.search(keep) and re.search(r"读取|解析|校验|验证|过滤|隔离|跳过|剔除|停止",keep):
            ingest.append(row["id"])
        if _COMPARE.search(keep):
            compare.append(row["id"])
    if not ingest or not compare or not any(a!=b for a in ingest for b in compare):
        return None
    return dict(input_roles=list(policy.path_roles), input_decision_ids=ingest,
                comparison_decision_ids=compare,
                guidance="只在两块可分别用固定样例独立自测时，并行规划一名输入校验责任人与一名纯业务核对责任人。"
                         "同一输入模块只读处理两种输入角色，不建两套解析器；纯核对模块只消费已校验、无失败行的只读记录，"
                         "不得导入尚未交付的输入模块来跑自己的单测，不访问文件系统；入口在两者都就绪后串联，"
                         "使用相同接口并为每个角色独立核验输入摘要和目录。不能独立测试则保留一个诚实的业务责任人。"
                         "已确认的产品仅用正式 CLI 源码入口，不引入 EXE、安装器或额外输入/输出。")


def alternative_modules(payload, validate, hint):
    """Read the handoff inside the existing model scope shape, not a new field."""
    if not isinstance(payload,dict):
        raise ValueError("未给出可独立自测的共享类型边界")
    m=validate(payload.get("modules"))
    if len(m)!=2 or any(x["kind"]!="service" or x["inputs_from"] for x in m):
        raise ValueError("候选并行任务相互依赖或没有两个真实业务模块")
    if any(not any(p.startswith("app/") and p.endswith(".py") for p in x["file_paths"])
           or not any(p.startswith("tests/") and p.endswith(".py") for p in x["file_paths"]) for x in m):
        raise ValueError("每个业务模块必须明确拥有独立生产源码和单测文件")
    records={}
    for module in m:
        claim=_HANDOFF.search(module["scope"])
        if not claim or module["scope"].count("CLI-HANDOFF")!=1 or claim[1] in records:
            raise ValueError("未分别声明一个输入所有者和一个纯核对所有者")
        fields=[_FIELD_SPEC.fullmatch(value.strip()) for value in re.split(r"[,，]",claim[2])]
        if not 2<=len(fields)<=8 or any(match is None for match in fields):
            raise ValueError("未提供可供独立单测的只读记录字段和类型")
        shape=tuple(match.groups() for match in fields)
        if len({name for name,_ in shape})!=len(shape):
            raise ValueError("共享记录字段名重复")
        records[claim[1]]=(module["slug"],shape)
        module["scope"]=module["scope"][:claim.start()].strip()
        if not module["scope"]:
            raise ValueError("各工作包仍必须写明具体业务和可验证的自测")
    left,shape=records["input"]
    if shape!=records["comparison"][1]:
        raise ValueError("两块任务的只读记录类型必须一致")
    serialized=", ".join(f"{name}: {kind}" for name,kind in shape)
    role_names="、".join(hint["input_roles"])
    for x in m:
        scope=x["scope"]
        boundary_note=("类型交接：用一套只读解析和验证逻辑处理 " + role_names +
            "；每份文件保留来源角色和错误位置，只把合格记录交给核对模块。"
            if x["slug"]==left else "类型交接：接收已验证的两组只读记录，只写纯核对业务，不导入输入模块、不打开文件；"
                                     "先用无需另一模块的固定样例单测，实际交接由正式入口验证。")
        x["scope"]=scope+"。"+boundary_note+"共享记录字段："+serialized+"。"
    return m


SPLIT_REPLY=("只额外尝试一次，仍按约定只返回 modules，不增 JSON 字段。"
             "若两个业务责任人可各自独立开发测试：输入模块 scope 的最后一行加 "
             "CLI-HANDOFF input group_key:str, identity:str, source_line:int；纯核对模块的最后一行用 "
             "CLI-HANDOFF comparison group_key:str, identity:str, source_line:int。两行字段和类型必须完全相同，"
             "示例字段名可按确认方案改变，类型限定 str/int/bool。"
             "各模块必须显式写自己的 Python 产品源码与单测 file_paths；两块仅依赖接口形状，不互相等待真实实现"
             "（inputs_from 均为空）。仅一个模块读取文件，纯核对只吃固定样例。不确定则保留一个模块，不加标记，不凑数。")
