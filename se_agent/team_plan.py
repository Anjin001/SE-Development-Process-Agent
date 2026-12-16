"""Turn a confirmed requirement into a handoff, parallel work packages and delivery."""
import re

from .cli_delivery_contract import cli_conditions, cli_contract

from .plan_rules import _find_cycle, overlaps
from .project_profile import (
    exam_export_format, interface_text, is_windows_desktop, profile_support_issue, project_profile,
    requires_windows_exe, static_site,
)


FEATURES = (
    ("devices", "设备查询", r"设备查询|查询设备|设备列表", "实现设备查询与详情，提供设备可用状态的读取接口。"),
    ("reservations", "预约与取消", r"预约|预订", "实现创建、查询和取消预约，封装时间冲突和预约状态规则。"),
    ("device_disable", "停用设备与预约处置", r"停用设备|设备停用|受影响的预约",
     "查询受影响预约，确认后将设备状态更新为不可用并通过预约服务取消预约，保存可供预约记录展示的原因。"),
    ("notes", "图文笔记发布", r"发布|发帖|图文|图片上传|笔记编辑|创建笔记", "处理草稿、图文校验、发布和笔记详情。"),
    ("feed", "浏览与信息流", r"浏览(?!器)|信息流|关注流|查看.*更新|分页|搜索", "处理列表、可见性和分页。"),
    ("follows", "关注关系", r"关注|粉丝|取关", "实现关注、取消关注与作者关系查询。"),
    ("reactions", "互动与收藏", r"点赞|收藏|评论|互动|赞同", "实现互动与收藏的写入、撤销和查询。"),
    ("accounts", "账号与访问控制", r"账号|登录|注册|身份认证", "实现用户身份和访问条件。"),
)

RESERVED = {"shared","main","init","index"}


def fallback_modules(requirements, *, minimum=False):
    """Split recognisable behaviours even when the input is a single sentence."""
    modules = []
    for slug, title, pattern, scope in FEATURES:
        refs = [r["id"] for r in requirements if re.search(pattern,r["text"])]
        if refs:
            modules.append(dict(slug=slug,title=title,scope=scope,requirement_ids=refs,kind="service"))
    covered = {ref for m in modules for ref in m["requirement_ids"]}
    by_slug = {module["slug"]: module for module in modules}
    if "device_disable" in by_slug and "reservations" in by_slug:
        by_slug["device_disable"]["inputs_from"] = {"reservations": "预约状态查询和取消接口"}
    for index,item in enumerate(requirements,1):
        if item["id"] not in covered:
            modules.append(dict(slug=f"feature_{index}",title=item["title"],scope=item["text"],
                                requirement_ids=[item["id"]],kind="service"))
    app_refs = [r["id"] for r in requirements if re.search("应用|页面|工作台|网站|界面|网页", interface_text(r["text"]))]
    simple_path = minimum and len(modules) == 1 and len(requirements) == 1 and not covered
    if app_refs and modules and not simple_path:
        modules.append(dict(slug="client",title="用户界面与业务串联",kind="web",requirement_ids=app_refs,
                            scope="按共同接口实现界面交互，不复制服务端规则。"))
    return modules


def validate_modules(value, requirements, minimum, *, static_only=False, cli=False):
    known = {r["id"] for r in requirements}
    if not isinstance(value,list) or not minimum <= len(value) <= 12:
        raise ValueError("模块数量不符合拆分目标")
    modules, slugs, covered = [], set(), set()
    for module in value:
        if not isinstance(module,dict):
            raise ValueError("模块格式无效")
        slug,title,scope = (module.get(k) for k in ("slug","title","scope"))
        refs,kind = module.get("requirement_ids"),module.get("kind","service")
        if (not isinstance(slug,str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,30}",slug) or slug in slugs|RESERVED
                or kind not in ("service","web") or not isinstance(title,str) or not title.strip()
                or not isinstance(scope,str) or not scope.strip() or not isinstance(refs,list) or not refs
                or any(not isinstance(r,str) or r not in known for r in refs)):
            raise ValueError("模块职责、路径或需求引用无效")
        slugs.add(slug)
        covered.update(refs)
        minutes = module.get("minutes", 15)
        if type(minutes) is not int or not 1 <= minutes <= 120:
            minutes = 15
        inputs = module.get("inputs_from", {})
        extra_paths = module.get("extra_output_paths", [])
        if (not isinstance(inputs, dict) or any(
                not isinstance(key, str) or key == slug or not isinstance(reason, str) or not reason.strip()
                for key, reason in inputs.items())):
            raise ValueError(f"{slug} 的前置产物引用无效")
        if cli and len(scope.strip()) > 2400:
            raise ValueError(f"{slug} 的命令行工作包职责超出可复核长度，不截断验收要求")
        modules.append(dict(slug=slug,title=title.strip()[:120],scope=scope.strip() if cli else scope.strip()[:650],
                            requirement_ids=list(dict.fromkeys(refs)),kind=kind,minutes=minutes,
                            inputs_from={key: reason.strip()[:250] for key, reason in inputs.items()},
                            extra_output_paths=extra_paths, file_paths=module.get("file_paths", [])))
    if covered != known:
        raise ValueError("模块未覆盖需求：" + "、".join(sorted(known - covered)))
    if static_only and any(m["kind"] != "web" for m in modules):
        raise ValueError("纯离线网页的工作包不能引入服务端。")
    if not static_only and not any(m["kind"]=="service" for m in modules):
        raise ValueError("缺少服务端工作包")
    for module in modules:
        missing = set(module["inputs_from"]) - slugs
        if missing:
            raise ValueError(f"{module['slug']} 引用了不存在的模块：{', '.join(sorted(missing))}")
    edges = [{"id": module["slug"], "depends_on": list(module["inputs_from"])} for module in modules]
    cycle = _find_cycle(edges, [edge["id"] for edge in edges])
    if cycle:
        raise ValueError("模块依赖成环：" + " → ".join(cycle))
    paths_by_slug = {m["slug"]:dict(id=m["slug"],write_paths=[f"app/features/{m['slug']}.py"],outputs=[])
                     for m in modules}
    for module in modules:
        _repair_outputs(paths_by_slug[module["slug"]], module["extra_output_paths"], paths_by_slug)
        module["extra_output_paths"] = [out["path"] for out in paths_by_slug[module["slug"]]["outputs"]
                                        if out["path"] != f"app/features/{module['slug']}.py"]
        selection = {"id": module["slug"], "write_paths": [], "outputs": []}
        _repair_outputs(selection, module["file_paths"], {selection["id"]: selection})
        module["file_paths"] = [item["path"] for item in selection["outputs"]]
    if cli:
        seen_paths = {"app/cli.py", "tests/test_cli.py", "readme.md"}
        for module in modules:
            chosen = module["file_paths"] or [f"app/features/{module['slug']}.py",
                                             f"tests/test_feature_{module['slug']}.py"]
            for path in (*chosen, *module["extra_output_paths"]):
                key = path.casefold()
                if (not re.fullmatch(r"(?:app/(?:[^/]+/)*[^/]+\.py|tests/(?:[^/]+/)*test_[^/]+\.py)", key)
                        or key in seen_paths):
                    raise ValueError(f"CLI 模块产物重复、占用工作台保留入口或并非 Python 模块/单测：{path}")
                seen_paths.add(key)
    return modules


def required_desktop_outputs(requirement, decisions=()):
    required = {"app/gui.py", "desktop_main.py", "tests/test_desktop.py", "README.md"}
    export_format = exam_export_format(requirement, decisions)
    if export_format:
        required.update({"app/engine.py", f"app/export_{export_format}.py", "docs/build.md"})
    return required


_FONT_CLAUSE_NEGATIVE = re.compile(
    r"不使用|不要|无需|禁止|不随|不分发|不打包|不内置|不附带|不提交|不落盘|不入库|"
    r"不放入|不存放|不要求|不需要|改为系统|采用系统|系统自带|从系统字体(?:复制|拷贝|安装)")
_FONT_USER_SUPPLIED = re.compile(
    r"用户(?:自行|自己|手动)?(?:提供|准备|放入|放置|维护|安装)|由用户(?:提供|准备|放入|放置)")
_FONT_BUNDLED = {"bundled", "package", "embed", "vendor", "vendored"}
_FONT_EXTERNAL = {"system", "user", "external", "installed"}


def bundled_font_decisions(decisions):
    """Identify explicit repository font handoff; system-font support uses a separate plan."""
    selected = []
    for row in decisions:
        if not isinstance(row, dict):
            continue
        delivery = str(row.get("font_delivery") or "").strip().lower()
        if delivery in _FONT_BUNDLED:
            selected.append(row["id"])
            continue
        if delivery in _FONT_EXTERNAL:
            continue
        for clause in re.split(r"[；;。\n]", str(row.get("choice") or "")):
            if "assets/fonts" not in clause.casefold():
                continue
            if not re.search(r"字体|ttf|otf|ttc", clause, re.I):
                continue
            if not re.search(r"随[包项目]|分发|打包|内置|附带|提交|落盘|入库|放入|存放|复制|拷贝", clause):
                continue
            if _FONT_CLAUSE_NEGATIVE.search(clause) or _FONT_USER_SUPPLIED.search(clause):
                continue
            selected.append(row["id"])
            break
    return list(dict.fromkeys(selected))


def system_font_decisions(decisions):
    """Replace bundled-font decisions with an explicit system-font delivery rule."""
    changed = False
    result = []
    for row in decisions:
        item = dict(row)
        if bundled_font_decisions([item]):
            item["choice"] = "使用系统中文字体；缺字直接报错，不随项目分发 assets/fonts 字体。"
            item["font_delivery"] = "system"
            changed = True
        result.append(item)
    return result, changed


def static_page_assets(requirement):
    text = (requirement.get("markdown") or "\n".join(
        item.get("text", "") for item in requirement.get("items", []))).casefold()
    single = re.search(r"单文件|单个?\s*index\.html|只交付.{0,20}index\.html", text)
    return ("index.html",) if single else ("web/index.html", "web/view.css", "web/view.mjs")


def team_tasks(review, modules, *, minimum=False, profile_requirement=None, model_owned=False):
    spec = review["specification"]
    requirement = review["requirement"]
    requirements = [item["id"] for item in requirement["items"]]
    profile_requirement = profile_requirement or requirement
    profile = project_profile(profile_requirement)
    windows_exe = requires_windows_exe(profile_requirement)
    issue = profile_support_issue(profile_requirement)
    if issue:
        from .contracts import InvalidState
        raise InvalidState(issue, failure_code="PROJECT_PROFILE_UNSUPPORTED")

    def task(id_,title,phase,role,refs,depends,paths,estimate,completion,review_required,checks=()):
        if phase == "documentation":
            completion += (" 给出干净环境中的依赖、配置、安装与启动步骤。记录版本、上一个可用提交、"
                           "恢复代码的步骤及需要单独备份或恢复的数据；未实跑的发布、迁移和回滚须明确标出。")
        outputs = [dict(id=f"OUT-{i:02}",kind=kind,path=path) for i,(path,kind) in enumerate(paths,1)]
        outputs[0]["validation"] = {"profile": profile, "checks": list(checks)}
        if windows_exe:
            outputs[0]["validation"]["windows_exe"] = True
        return dict(id=id_,title=title,phase=phase,role=role,requirement_ids=refs,depends_on=depends,
                    decision_ids=[d["id"] for d in spec["decisions"] if set(d["requirement_ids"])&set(refs)],
                    open_item_ids=[o["id"] for o in spec["open_items"] if o["blocking"]
                                   and not o["resolution"] and set(o["affected_requirement_ids"])&set(refs)]
                                   if phase == "development" else [],
                    write_paths=[o["path"] for o in outputs],outputs=outputs,estimate_seconds=estimate,
                    completion_condition=completion,review_required=review_required)
    def git(*paths):
        return [(path,"git_commit") for path in paths]

    export_format = exam_export_format(profile_requirement, spec["decisions"])
    if export_format:
        pdf = export_format == "pdf"
        export_path = "app/export_pdf.py" if pdf else "app/export_txt.py"
        generation_interface = ("保留已有公开接口。首次实现时，"
                                "generate_questions(count=题量, num_digits=位数, operations=运算列表)"
                                "接收 +、-、*、/ 四种运算符，返回可直接预览和导出的题目文本列表。"
                                "界面标签可本地化，调用和单测替身使用同一组符号。")
        export_interface = "create_pdf_file" if pdf else "create_txt_file"
        desktop = [
            ("出题与答案", "development", "develop", [], ("app/engine.py", "tests/test_engine.py"),
             "根据用户选择的运算、位数和题量生成题目和正确答案。" + generation_interface
             + "给调用方提供答案计算能力。在分支上验证题量、答案和无效输入。"),
            ("试卷导出", "development", "develop", [], (export_path, "tests/test_exam_export.py"),
             ("实现 create_pdf_file(filename, questions)，用独立样例题验证实际生成的 PDF 可打开、中文可读且适合打印。"
              if pdf else "实现 create_txt_file(filename, questions)，用独立样例题验证 UTF-8 输出可读。")
             + "导出接受调用方给出的题目展示文本。不要调用出题模块；旧版题目结构由集成时对齐。"),
            ("桌面操作与预览", "development", "develop", [], ("app/gui.py", "tests/test_exam_controls.py"),
             "提供 create_ui(root)，返回窗口控制对象。实现题量、运算选择、预览和已确认的保存方式，验证无效输入和保存失败。"
             + generation_interface + f"导出接口为 {export_interface}(filename, questions)。"
             "业务回调在实际生成或保存时才导入对应模块。界面单测用独立样例和回调替身，无需等其他分支。"),
            ("合并分支并联通桌面流程", "integration", "integrate", ["T1", "T2", "T3"],
             ("desktop_main.py", "docs/build.md"),
             "根据合并后实际存在的接口接通出题、预览和保存；以实跑证据处理接口差异并保留已通过的行为。"
             "复跑各模块的测试，并通过真实窗口验证用户路径。"
             "双击进入窗口。--self-test 实际运行核心功能并检查真实导出文件。"
             "--gui-test 创建可见 Tk 窗口，用真实按钮回调执行生成、预览和保存，核对结果后退出。"
             f"若已设置 SE_AGENT_TEST_OUTPUT_DIR，两种测试均须通过实际导出功能在该目录保存一份新的 {export_format.upper()} 试卷。"
             "以实际导出文件名核对界面显示路径。负向保存场景使用另外的空目录核对有无残留。"
             "两种测试失败均须返回非零退出码。构建说明记录命令和预期产物路径。"),
            ("打包程序实跑验收", "verification", "review", ["T4"], ("tests/test_desktop.py",), "编写覆盖入口、自测和试卷导出的可运行测试。工作台从该提交构建 EXE、运行自测和 GUI 检查并记录实际产物哈希。"),
            ("整理交付", "documentation", "docs", ["T5"], ("README.md",), "说明双击启动和导出方式，列明 EXE 与验收记录。"),
        ]
        return [task(f"T{number}", title, phase, role, requirements, depends, git(*paths),
                     600, completion + ({
                         "试卷导出":" 在临时目录实际写入样卷，断言输出格式、题目数量及已确认的答案输出规则；写入失败要有可读错误。",
                         "整理交付":" 写明可重现的安装、启动和测试步骤、交付提交及恢复上一版的方法。"
                     }.get(title,"")), True, ("desktop_window",) if "desktop_main.py" in paths else ())
                for number, (title, phase, role, depends, paths, completion) in enumerate(desktop, 1)]

    if static_site(profile_requirement):
        assets = static_page_assets(profile_requirement)
        page = assets[0]
        single = page == "index.html"
        # Logical client responsibilities are reviewable, but all parts of a
        # single file must still have exactly one writer.
        client_modules = modules if modules and all(m["kind"] == "web" for m in modules) else []
        responsibility = "；".join(
            f"{m['title']}（{'、'.join(m['requirement_ids'])}）：{m['scope']}"
            for m in client_modules
        )[:1400]
        detail = "\n前端工作包（同一入口统一实现和验收）："+responsibility if responsibility else ""
        return [
            task("T1", "实现单文件静态页面" if single else "实现静态页面与交互",
                 "development", "develop", requirements, [], git(*assets), 600,
                 (f"以 {page} 为唯一产品入口，HTML 内联 CSS 和 JS；保存后双击通过 file:// 打开，"
                  "不启动服务、不监听端口、不请求 /health、不使用数据库或外部 CDN。")
                 + ("只交付这一个产品文件；测试与文档不是运行依赖。" if single else "") + detail
                 + "\n岗位边界：T1 提交可实际操作的页面源码。工作包中提到的浏览器或实跑证据由独立验收节点和发布验收收集，"
                 "并非 T1 的交付物；T1 不需要自行调用浏览器或添加测试依赖。", True),
            task("T2", "验证静态页面与用户操作", "verification", "review", requirements, ["T1"],
                 git("tests/site.test.mjs"), 300,
                 f"用 node:test 读取 {page}，通过 node:vm 提取并实际运行页面原有的内联脚本。"
                 "提供最小 DOM 测试替身并派发真实绑定的事件，断言确认规格中的输入、操作、状态和结果；不能只检查静态标记或在测试中重写业务。"
                 "若规格要求 localStorage 刷新保留，两个独立页面上下文必须复用同一存储替身，验证恢复后的界面，并按规格检查错误和状态变化。"
                 "只使用 Node 内置模块，不新增 package.json、package-lock.json、浏览器库或 HTTP 服务；"
                 "node:vm 的行为证据不是实际浏览器证据，只有另外实跑浏览器才可记录 file:// 的浏览器验收结果。" + detail, True),
            task("T3", "整理站点使用说明", "documentation", "docs", requirements, ["T2"],
                 git("README.md"), 180, "写明双击打开方式、测试命令和验收结果。", True),
        ]

    if minimum and profile in ("web", "service") and len(modules) == 1 and not windows_exe:
        module = modules[0]
        entry = ["app/main.py", "tests/test_entry_smoke.py"]
        if profile == "web":
            entry.append("web/index.html")
        first = task("T1","实现并自测首条用户路径","integration","integrate",requirements,[],
                     git(*entry),720,
                     module["scope"] + "。使用真实入口连接本轮的操作、业务结果与产物。"
                     "以 python -m app.main 启动，监听 PORT，/health 返回 2xx。"
                     "入口测试从该入口验证一个主要操作并检查实际输出，另测无效输入。"
                     "把其余使用体验和扩展放到后续轮次，保留首版明确要求的行为。",True,("web_health",))
        verify = task("T2","独立验收首条用户路径","verification","review",requirements,["T1"],
                      git("tests/test_integration.py"),480,
                      "从交付入口独立执行本轮用户路径，核对最终结果和首版必需约束。"
                      "复跑入口测试，保留真实执行结果。",True)
        docs = task("T3","整理启动及交付说明","documentation","docs",requirements,["T2"],
                    git("README.md"),240,"记录经过实测的使用入口、结果和验证命令。",True)
        return _apply_module_outputs([first,verify,docs],modules,first_task=1)

    # Older unqualified product briefs with UI work packages retain the team Web flow.
    web_team = profile in ("web", "service") or (
        profile == "generic" and any(m["kind"] == "web" for m in modules))
    if not web_team:
        tasks = _application_tasks(profile, windows_exe, requirements, modules, task, git, spec)
        return _apply_module_outputs(tasks, modules, first_task=1)
    if model_owned:
        return _model_owned_web_tasks(requirements, modules, task, git)

    owner_notes = "；".join(f"{m['slug']}：{m['scope']}" for m in modules)
    tasks = [task("T1","技术交接：定接口、数据结构和分支边界","planning","plan",requirements,[],
        git("docs/technical-handoff.md","docs/api-contract.json","app/shared.py","db/schema.sql"),480,
        "确认各模块路径、公开函数和 HTTP 接口、请求响应、数据结构与依赖。共享辅助代码和 SQL 与交接约定一致。"
        "列出每条用户操作对应的前端入口、服务端路由及负责人，特别检查登录和数据来源。"
        "只约定边界，不包办业务实现。模块职责："+owner_notes,True)]
    task_ids = {module["slug"]: f"T{index}" for index, module in enumerate(modules, 2)}
    for module in modules:
        slug = module["slug"]
        inputs = module.get("inputs_from", {})
        if module["kind"]=="web":
            files = git(f"web/{slug}/index.html",f"web/{slug}/view.js",f"web/{slug}/view.css",
                        f"tests/{slug}.test.mjs")
            practice = "沿用已可用的公开交接，验证正常操作和异常输入时的用户可见结果。"
        else:
            files = git(f"app/{slug}/service.py",f"app/{slug}/routes.py",f"tests/test_{slug}.py")
            practice = "保留已通过的业务行为。通过分支自测验证本模块公开输入、输出和错误行为。"
        upstream = "；".join(f"{task_ids[key]} 提供 {wanted}" for key, wanted in inputs.items())
        completion = module["scope"]+"。遵循已确认的交接行为。"+practice
        if upstream:
            completion += "直接前置产物："+upstream
        tasks.append(task(task_ids[slug],module["title"],"development","develop",module["requirement_ids"],
            ["T1", *(task_ids[key] for key in inputs)],files,module.get("minutes",15)*60,completion,True))
    tasks.append(task(f"T{len(tasks)+1}","合并功能分支并组装交付入口","integration","integrate",
            requirements,[t["id"] for t in tasks],
        git("app/main.py") if profile == "service" else git("app/main.py","web/index.html"),720,
        "组装启动入口，按实际文件导入并注册每个模块。逐项对照前端调用与已注册的后端路由，"
        "包括 HTTP 方法和路径。发现缺失接口或鉴权、字段不一致时列出对应文件和负责模块。"
        + ("以 python -m app.main 启动，监听环境变量 PORT 指定的端口，GET /health 成功返回 2xx。"
           if profile in ("web", "service") else ""), True,
        ("web_health",) if profile in ("web", "service") else ()))
    integration_id = tasks[-1]["id"]
    tasks.append(task(f"T{len(tasks)+1}","编写端到端验收与回归用例","verification","review",
        requirements,[integration_id],git("tests/test_integration.py")+[("docs/verification.md","text")],600,
        "以实际集成入口编写可运行的端到端用例，逐条覆盖规格的主要用户操作、权限和失败场景。"
        "记录需求编号、操作、预期和受影响文件。明确哪些检查实际运行过，未执行的用例标为待实测。",True))
    tasks.append(task(f"T{len(tasks)+1}","整理启动说明与交付记录","documentation","docs",
        requirements,[tasks[-1]["id"]],git("README.md")+[("docs/delivery.md","text")],300,
        "以实际代码和验收记录编写安装、启动、测试命令，列出尚待验证或修复的功能。"
        "交付清单引用实际提交；禁止声称未执行的测试已经通过。",True))
    return _apply_module_outputs(tasks, modules, first_task=2)


def _model_owned_web_tasks(requirements, modules, task, git):
    """A fresh model-owned split needs no invented Web/SQL bootstrap."""
    ids = {m["slug"]:f"T{i}" for i,m in enumerate(modules,1)}
    tasks=[]
    for m in modules:
        direct = m["inputs_from"]
        handoff = "；".join(f"{ids[slug]} 提供 {why}" for slug,why in direct.items())
        tasks.append(task(ids[m["slug"]],m["title"],"development","develop",m["requirement_ids"],
            [ids[slug] for slug in direct],git(*m["file_paths"]),m["minutes"]*60,
            m["scope"] + ("。直接前置产物："+handoff if handoff else ""),True))
    integrated=f"T{len(tasks)+1}"
    tasks.append(task(integrated,"合并各业务产物并检查实际入口","integration","integrate",
        requirements,list(ids.values()),git("docs/integration-evidence.md"),480,
        "合并模型明确所有权的实际产物；从确认规格要求的真实入口联通主要使用路径。"
        "记录实际入口、直接交接和未解决的问题。此任务不擅自另加服务、接口、存储或产品文件。",True))
    verified=f"T{len(tasks)+1}"
    tasks.append(task(verified,"独立执行验收并核对结果","verification","review",requirements,[integrated],
        git("tests/test_integration.py"),480,
        "调用合并后的实际入口，执行至少一个主要业务场景和一个失败场景，断言用户可见结果。"
        "不能把说明当成实跑，也不因验收另加产品入口、框架或持久化。",True))
    tasks.append(task(f"T{len(tasks)+1}","记录交付与复验方式","documentation","docs",requirements,[verified],
        git("README.md"),240,"根据实际入口和输出记录启动命令、执行结果及未测内容。",True))
    return _apply_module_outputs(tasks,modules,first_task=1)


def boundary_tasks(tasks):
    """Separate the shared bootstrap implementation from the interface author."""
    tasks = [dict(task, depends_on=list(task["depends_on"])) for task in tasks]
    for boundary in tasks[:]:
        if boundary["phase"] != "planning":
            continue
        documents = [output for output in boundary["outputs"]
                     if (output.get("path") or "").startswith("docs/")]
        implementation = [output for output in boundary["outputs"] if output not in documents]
        if not documents:
            documents = [{"id":"OUT-00","kind":"git_commit","path":f"docs/{boundary['id'].lower()}-boundary.md"}]
        boundary.update(outputs=documents,write_paths=[output["path"] for output in documents],
                        completion_condition="说明公开输入、输出、失败语义和负责人。各给一个可验证的交接样例，"
                        "明确首轮交付边界和验收结果。实现结构、算法和依赖配置由执行节点决定。")
        if not implementation:
            continue
        occupied = {task["id"] for task in tasks}
        shared_id = next(f"T{n}" for n in range(1,len(tasks)+2) if f"T{n}" not in occupied)
        shared = dict(boundary,id=shared_id,title="准备共享运行基础",phase="development",role="develop",
                      depends_on=[boundary["id"]],outputs=implementation,
                      write_paths=[output["path"] for output in implementation],estimate_seconds=420,
                      completion_condition="按交接样例提供本轮所需的共享文件和运行准备，并核对可被使用。")
        for task in tasks:
            if boundary["id"] not in task["depends_on"]:
                continue
            # Browser assets and browser unit tests only need the agreed interface.
            # Service work and integration consume the shared runtime files.
            paths = task["write_paths"]
            browser_only = (task["phase"] == "development" and any(path.startswith("web/") for path in paths)
                            and all(path.startswith("web/") or (path.startswith("tests/") and
                                    path.endswith((".js",".mjs",".cjs"))) for path in paths))
            if not browser_only:
                task["depends_on"].append(shared_id)
        tasks.insert(tasks.index(boundary)+1,shared)
    return tasks


def _apply_module_outputs(tasks, modules, first_task):
    by_id = {task["id"]:task for task in tasks}
    for number, module in enumerate(modules, first_task):
        item = by_id[f"T{number}"]
        if item["phase"] == "development" and module.get("file_paths"):
            validation = item["outputs"][0].get("validation")
            item.update(write_paths=[], outputs=[])
            _repair_outputs(item, module["file_paths"], {item["id"]: item})
            if validation:
                item["outputs"][0]["validation"] = validation
        if module.get("extra_output_paths"):
            _repair_outputs(item, module["extra_output_paths"], by_id)
        if "confirmed_decisions" in module:
            item["decision_ids"] = module["confirmed_decisions"]
    return tasks


def _application_tasks(profile, windows_exe, requirements, modules, task, git, specification):
    """Use the package's public surface to choose the integration and acceptance work."""
    tasks = []
    by_slug = {m["slug"]: f"T{i}" for i, m in enumerate(modules, 1)}
    for m in modules:
        path = f"app/features/{m['slug']}.py"
        deps = [by_slug[key] for key in m.get("inputs_from", {})]
        handoff = "；".join(f"{by_slug[slug]} 提供 {purpose}" for slug, purpose in m.get("inputs_from", {}).items())
        tasks.append(task(by_slug[m["slug"]], m["title"], "development", "develop",
                          m["requirement_ids"], deps, git(path, f"tests/test_feature_{m['slug']}.py"), m.get("minutes", 10) * 60,
                          f"{m['scope']}。提供可直接调用的 Python 接口，公开函数写明输入、返回值和失败条件。用 unittest 从公开入口核对正常结果、边界值和无效输入。"
                          + (" 直接前置产物：" + handoff + "。" if handoff else ""), True))

    def append(title, phase, role, deps, paths, condition, checks=()):
        item = task(f"T{len(tasks) + 1}", title, phase, role, requirements, deps,
                    git(*paths), 420, condition, True, checks)
        tasks.append(item)
        return item["id"]

    deps = list(by_slug.values())
    if profile == "desktop":
        ui = append("连接桌面界面与业务操作", "development", "develop", deps, ["app/gui.py", "tests/test_gui_controls.py"],
                    "提供 create_ui(root) 并返回窗口控制对象；按规格将控件连接到业务模块，入口负责事件循环。")
        entry = append("组装桌面入口", "integration", "integrate", [ui], ["desktop_main.py"],
                       "python desktop_main.py 打开正式窗口。--self-test 通过正式模块验证业务结果，"
                       "--gui-test 启动真实窗口，触发规格中的关键操作、核对结果并关闭窗口。失败返回非零退出码。",
                       ["desktop_window"])
        test_path = "tests/test_desktop.py"
        test_condition = "用 unittest 执行入口的自测并核对结果，覆盖 GUI 操作和用户要求保存的真实文件。"
    elif profile == "cli":
        policy = cli_contract(specification)
        entry_condition, test_condition = cli_conditions(policy)
        entry = append("组装命令行入口", "integration", "integrate", deps, ["app/cli.py"],
                       entry_condition, [] if policy.deny_help else ["cli_help"])
        test_path = "tests/test_cli.py"
    elif profile == "library":
        entry = append("发布可导入的公共接口", "integration", "integrate", deps, ["app/__init__.py"],
                       "在包入口导出已实现的函数或类型。import app 可直接完成，不启动服务或等待输入。",
                       ["library_import"])
        test_path = "tests/test_public_api.py"
        test_condition = "用 unittest 从 app 导入真实公共接口，以已确认的输入核对返回值、异常和边界情况。"
    else:
        entry = append("集成需求指定的使用入口", "integration", "integrate", deps, ["app/main.py"],
                       "连接已实现的业务接口。根据确认规格提供实际可调用的入口，并记录具体调用方式和输入。")
        test_path = "tests/test_integration.py"
        test_condition = "以 unittest 通过正式入口运行至少一个主要业务场景及一个失败场景，并检查实际返回值或产物。"
    verified = append("核验主要使用场景", "verification", "review", [entry], [test_path], test_condition)
    docs = "记录与代码一致的使用示例、验证命令与实测结果。"
    if windows_exe:
        docs += "注明 Windows 打包入口与实际交付的 EXE，实测大小和哈希引用工作台构建记录。"
    append("整理使用与交付说明", "documentation", "docs", [verified], ["README.md"], docs)
    return tasks


_TEXT_OUTPUT_SUFFIXES = {
    ".py", ".toml", ".json", ".md", ".txt", ".yaml", ".yml", ".ini", ".cfg",
    ".js", ".mjs", ".ts", ".html", ".css", ".csv", ".sql", ".rst",
    ".xml", ".svg", ".sh", ".ps1", ".cmd", ".bat", ".lock", ".gitignore",
}


def _repair_outputs(task, additions, by_id):
    if not isinstance(additions, list) or len(additions) > 12 or any(not isinstance(path, str) for path in additions):
        raise ValueError(f"{task['id']} 的新增输出必须是至多 12 个具体文本文件路径")
    used_ids = {output["id"] for output in task["outputs"]}
    paths = list(task["write_paths"])
    outputs = list(task["outputs"])
    for path in additions:
        parts = path.split("/")
        basename = parts[-1]
        suffix = "." + basename.rsplit(".", 1)[-1].lower() if "." in basename else ""
        if (len(path) > 240 or re.search(r'[\\\\:*?"<>|\x00-\x1f]', path)
                or any(not p or p != p.strip() or p.endswith(".") or p.casefold() == ".git" for p in parts)
                or (suffix not in _TEXT_OUTPUT_SUFFIXES and basename not in {"LICENSE", "NOTICE", "Makefile"})):
            raise ValueError(f"{task['id']} 无法生成「{path}」。请指定具体文本文件，字体等二进制资源需要真实来源")
        other_owner = next((other["id"] for other in by_id.values() if other["id"] != task["id"] and any(
            overlaps(path.casefold(), existing.casefold()) for existing in other["write_paths"])), None)
        if other_owner:
            raise ValueError(f"{path} 由 {other_owner} 负责，请修复该任务或明确引用它的产物")
        if not any(path.casefold() == owned.casefold() or path.casefold().startswith(owned.rstrip("/").casefold() + "/")
                   for owned in paths):
            paths.append(path)
        if any(path.casefold() == output.get("path", "").casefold() for output in outputs if output.get("path")):
            continue
        number = next(i for i in range(1, len(used_ids) + 2) if f"OUT-{i:02}" not in used_ids)
        output_id = f"OUT-{number:02}"
        used_ids.add(output_id)
        outputs.append(dict(id=output_id, kind="git_commit", path=path))
    task.update(write_paths=paths, outputs=outputs)


def repair_tasks(tasks, proposal):
    """Apply review corrections while retaining existing tasks and their output ownership."""
    changes = proposal.get("changes") if isinstance(proposal, dict) else None
    if not isinstance(changes, list) or not changes:
        raise ValueError("修复结果必须列出要修改的任务")
    by_id = {task["id"]: dict(task) for task in tasks}
    seen = set()
    for change in changes:
        id_ = change.get("id") if isinstance(change, dict) else None
        if not isinstance(id_, str) or id_ not in by_id or id_ in seen:
            raise ValueError("修复任务编号不存在或重复")
        seen.add(id_)
        task = by_id[id_]
        condition = change.get("completion_condition", task["completion_condition"])
        deps = change.get("depends_on", task["depends_on"])
        if not isinstance(condition, str) or not condition.strip() or len(condition) > 4000:
            raise ValueError(f"{id_} 的完成条件无效")
        if (not isinstance(deps, list) or any(not isinstance(dep, str) or dep not in by_id or dep == id_
                                             for dep in deps) or len(deps) != len(set(deps))):
            raise ValueError(f"{id_} 的依赖无效")
        if task["phase"] in ("planning", "integration", "verification", "documentation") and deps != task["depends_on"]:
            raise ValueError(f"{id_} 的阶段门禁依赖不可移除或替换")
        if task["phase"] == "development":
            handoffs = {dep for dep in task["depends_on"] if by_id[dep]["phase"] == "planning"}
            if not handoffs.issubset(deps) or any(by_id[dep]["phase"] not in ("planning", "development") for dep in deps):
                raise ValueError(f"{id_} 必须保留已有技术交接，只能依赖交接或开发任务")
        if "title" in change:
            title = change["title"]
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
                raise ValueError(f"{id_} 的任务标题无效")
            task["title"] = title.strip()
        removals = change.get("remove_output_paths", [])
        if not isinstance(removals, list) or any(not isinstance(p,str) for p in removals):
            raise ValueError(f"{id_} 的撤销路径无效")
        owned = {out.get("path") for out in task["outputs"]}
        if set(removals) - owned:
            raise ValueError(f"{id_} 只能撤销本任务登记的输出")
        task["outputs"] = [dict(o) for o in task["outputs"] if o.get("path") not in removals]
        task["write_paths"] = [p for p in task["write_paths"] if p not in removals]
        task.update(completion_condition=condition.strip(), depends_on=deps)
    for change in changes:
        task = by_id[change["id"]]
        if "add_output_paths" in change:
            _repair_outputs(task, change["add_output_paths"], by_id)
        if not task["outputs"]:
            raise ValueError(f"{task['id']} 必须保留实际交付物")
        original = next(t for t in tasks if t["id"] == task["id"])
        validated = next((o for o in original["outputs"] if o.get("validation")), None)
        if validated:
            dest = change.get("validation_path", validated["path"])
            target = next((o for o in task["outputs"] if o.get("path") == dest), None)
            if not target and validated["validation"]["checks"]:
                raise ValueError(f"{task['id']} 撤销受检入口后必须用 validation_path 指定新的入口")
            if not target:
                target = next((o for o in task["outputs"] if o["kind"] == "git_commit"), None)
            if not target or target["kind"] != "git_commit":
                raise ValueError(f"{task['id']} 的验收必须绑定实际提交的文件")
            for o in task["outputs"]:
                o.pop("validation", None)
            target["validation"] = validated["validation"]
    revised = list(by_id.values())
    cycle = _find_cycle(revised, list(by_id))
    if cycle:
        raise ValueError("修复后依赖成环：" + " → ".join(cycle))
    if revised == tasks:
        raise ValueError("修复没有改变任务")
    return revised
