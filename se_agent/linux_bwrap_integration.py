"""Explicit, bounded Linux QA adapter. Never selects Docker or arbitrary repos."""
import ast
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from . import linux_bwrap_bridge as bridge

BASE=Path(__file__).resolve().parents[2]
QA_PARENT=BASE/"owned-qa"
QA_FLAG="SE_AGENT_TEST_BWRAP_QA_ROOT"
MARKER=".sedpa-isolated-linux-qa"
FEATURE,CLI="app/features/feature_1.py","app/cli.py"
FTEST,CTEST="tests/test_feature_feature_1.py","tests/test_cli.py"
PACKAGE_MARKERS=("app/__init__.py","app/features/__init__.py")
FEATURE_SLUG=re.compile("[a-z][a-z0-9_]{0,47}")
QA_ID=re.compile("[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}")
WORK_ID=re.compile(r"RUN-[0-9]+-T[0-9]+(?:[.][0-9]+){1,3}")
SOURCE_CAP=65536
IMPORTS={
    "sys": frozenset({"argv","stdout","stderr","exit"}),
    "json": frozenset({"dumps","loads","JSONDecodeError"}),
    "re": frozenset({"compile","fullmatch","match","search"}),
    "decimal": frozenset({"Decimal","InvalidOperation","ROUND_DOWN","ROUND_HALF_UP","ROUND_FLOOR"}),
    "argparse": frozenset({"ArgumentParser","ArgumentTypeError"}),
    "unittest": frozenset({"TestCase","main"}),
    "io": frozenset({"StringIO"}),
    "contextlib": frozenset({"redirect_stdout","redirect_stderr"}),
}
SAFE_NAMES=set(("abs","all","any","bool","dict","divmod","enumerate","float","int","len",
 "list","max","min","range","repr","reversed","round","set","sorted","str","sum","tuple",
 "zip","isinstance","print","TypeError","ValueError","IndexError","OverflowError",
 "Exception","SystemExit","AssertionError","__name__"))
MEMBERS=set(("append","extend","partition","rpartition","split","rsplit","join","strip",
 "rstrip","lstrip","lower","upper","casefold","replace","startswith","endswith","isdecimal",
 "isdigit","is_integer","count","get","items","keys","values","copy","as_tuple","quantize",
 "is_finite","is_nan","to_integral_value","group","groups","write","getvalue",
 "close","add_argument","parse_args","parse_known_args","print_help","error",
 "assertEqual","assertNotEqual","assertTrue","assertFalse","assertIs","assertIsNone",
 "assertIn","assertNotIn","assertGreater","assertLess","assertRaises","assertRegex","subTest"))
BLOCK_KEYS={"fromfile_prefix_chars","stream","allow_pickle"}
NODES={
 "Module","Import","ImportFrom","alias","FunctionDef","ClassDef","arguments","arg","Return",
 "Assign","AnnAssign","AugAssign","Expr","If","IfExp","For","Break","Continue","Pass","Try",
 "ExceptHandler","Raise","With","withitem","Assert","Call","keyword","Attribute","Name","Load",
 "Store","Constant","List","Tuple","Dict","Set","ListComp","SetComp","DictComp","GeneratorExp",
 "comprehension","Subscript","Slice","FormattedValue","JoinedStr","UnaryOp","UAdd","USub",
 "Not","BinOp","Add","Sub","Mult","Div","FloorDiv","Mod","BoolOp","And","Or","Compare","Eq",
 "NotEq","In","NotIn","Lt","LtE","Gt","GtE","Is","IsNot",
}


TYPE_GUIDANCE = ("不要使用 type(...) 或类型反射；如需严格校验整数，使用 isinstance(value, int) "
                 "并用 not isinstance(value, bool) 排除布尔值，不改变公开接口和验收。")
TEST_GUIDANCE = ("用 self.assertEqual(实际结果, 预期结果) 验证正常行为，用 "
                 "self.assertRaises(ValueError, 公开函数, 入参) 验证应拒绝的输入。"
                 "如规格要求检查整数类型，可用 self.assertTrue(isinstance(结果, int) and not "
                 "isinstance(结果, bool))。不要用未获许可的 assertIsInstance 或 assertRaisesRegex；"
                 "不能跳过断言、改写预期结果或用假数据替代真实入口。")

def worker_source_guidance(task, path):
    """Describe the existing subset for signed-off Python CLI file generation only."""
    from .linux_bwrap_contract import POLICY, RULES, active
    condition = task.get("completion_condition") or ""
    if not active() or condition.count(POLICY) != 1 or not condition.endswith(RULES):
        return ""
    phase, role = task.get("phase"), task.get("role")
    if (phase, role) == ("development", "develop"):
        feature = re.fullmatch(r"app/features/([a-z][a-z0-9_]{0,47})\.py", path)
        test = re.fullmatch(r"tests/test_feature_([a-z][a-z0-9_]{0,47})\.py", path)
    else:
        feature = (phase, role, path) == ("integration", "integrate", CLI)
        test = (phase, role, path) == ("verification", "review", CTEST)
    if not (feature or test):
        return ""
    return "Linux CLI 静态形态要求（不增加执行权限，仅适用于当前 Python 文件）：" + TYPE_GUIDANCE + (TEST_GUIDANCE if test else "")

def private_dir(p):
    s=p.lstat()
    if (not stat.S_ISDIR(s.st_mode) or s.st_uid!=os.getuid() or s.st_mode&0o022 or
        p.resolve(strict=True)!=p or os.path.ismount(p)):
        raise bridge.Refuse("只接受当前用户自有、不可改指向的专用 QA 目录。")

@dataclass(frozen=True)
class Scope:
    root:Path
    slug:str
    input_channel:str

    @property
    def feature(self):
        return f"app/features/{self.slug}.py"

    @property
    def feature_test(self):
        return f"tests/test_feature_{self.slug}.py"

    def case_files(self,kind,path):
        return {("unit_tests",self.feature_test):(self.feature,self.feature_test),
                ("unit_tests",CTEST):(self.feature,CLI,CTEST),
                ("cli_help",CLI):(self.feature,CLI)}.get((kind,path))


def marker_bytes(root,slug,input_channel):
    return (json.dumps({"purpose":"isolated-sedpa-cli-qa-v2","path":str(root),"owner":os.getuid(),
                        "feature_slug":slug,"input_channel":input_channel},separators=(",",":"),sort_keys=True)+"\n").encode()

def initialize_owned_qa(name,*,feature_slug="feature_1",input_channel):
    """Operator only: creates a new empty root, never reuses or resets a prior one."""
    if not isinstance(name,str) or not QA_ID.fullmatch(name):
        raise bridge.Refuse("QA 根名称无效。")
    if not isinstance(feature_slug,str) or not FEATURE_SLUG.fullmatch(feature_slug):
        raise bridge.Refuse("只接受开工审批指定的单一 feature slug。")
    if input_channel not in ("stdin","argv"):
        raise bridge.Refuse("必须指定经确认的单一输入契约。")
    QA_PARENT.mkdir(mode=0o700,exist_ok=True)
    private_dir(QA_PARENT)
    root=QA_PARENT/name
    root.mkdir(mode=0o700)
    m=root/MARKER
    with m.open("xb") as f: f.write(marker_bytes(root,feature_slug,input_channel))
    m.chmod(0o400)
    (root/"repo").mkdir(mode=0o700)
    return root

def read_exact(root,rel,optional=False):
    # Anchored descriptor walk opens only the exact named members, no symlinks.
    parts=rel.split("/")
    current=os.open(root,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        owner,device=os.fstat(current).st_uid,os.fstat(current).st_dev
        for part in parts[:-1]:
            child=os.open(part,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=current)
            os.close(current);current=child
            info=os.fstat(current)
            if info.st_uid!=owner or info.st_dev!=device or info.st_mode&0o022:
                raise bridge.Refuse("受测文件父级不在同一私有副本。")
        fd=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,dir_fd=current)
        with os.fdopen(fd,"rb") as f:
            info=os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=owner or info.st_nlink!=1 or
                info.st_dev!=device or not 0<=info.st_size<=SOURCE_CAP or info.st_mode&0o022):
                raise bridge.Refuse("受测文件不是隔离目录中的普通小文件。")
            data=f.read(SOURCE_CAP+1)
            if len(data)!=info.st_size:
                raise bridge.Refuse("读取期间源字节变化。")
            return data
    except FileNotFoundError:
        if optional: return None
        raise bridge.Refuse("缺少受测 Python 文件："+rel)
    finally:
        os.close(current)

def configured_root():
    if os.name!="posix" or os.uname().sysname!="Linux":
        raise bridge.Refuse("显式验收模式只支持验证过的本机 Linux。")
    root=Path(os.environ.get(QA_FLAG,""))
    if not root.is_absolute() or root.parent!=QA_PARENT or not QA_ID.fullmatch(root.name):
        raise bridge.Refuse("验收根必须为 integration/owned-qa 下本轮新建的专用目录。")
    for p in (QA_PARENT,root,root/"repo"):
        private_dir(p)
    marker=read_exact(root,MARKER)
    try:
        marker_fields=json.loads(marker)
        slug=marker_fields["feature_slug"];channel=marker_fields["input_channel"]
    except (ValueError,KeyError,TypeError):
        raise bridge.Refuse("专用 QA 根初始化标记格式无效。") from None
    if (not isinstance(slug,str) or not FEATURE_SLUG.fullmatch(slug) or channel not in ("argv","stdin") or
        marker!=marker_bytes(root,slug,channel)):
        raise bridge.Refuse("没有对应的空 QA 根及固定模块初始化标记。")
    return Scope(root,slug,channel)

def check_workspace(root,workspace):
    where=Path(workspace)
    parent=root/"repo"/".se_agent_worktrees"
    if not where.is_absolute() or where.parent!=parent or not WORK_ID.fullmatch(where.name):
        raise bridge.Refuse("只接受该 QA 根的单次工作树，拒绝仓库/用户目录。")
    private_dir(parent)
    private_dir(where)
    return where

def _stdin_nodes(tree,mods):
    # This is intentionally *not* a general attribute permission. Allow precisely the two
    # Attribute nodes of one zero-argument sys.stdin.readline() in the entry function.
    entries=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="main"]
    if len(entries)!=1 or mods.get("sys")!=IMPORTS["sys"]:
        raise bridge.Refuse("标准输入入口需要唯一的 main 和顶层 import sys。")
    entry=entries[0];args=entry.args
    if (args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg or
        [a.arg for a in args.args]!=["argv","stdin"] or len(args.defaults)!=1 or
        not isinstance(args.defaults[0],ast.Constant) or args.defaults[0].value is not None):
        raise bridge.Refuse("标准输入入口须为 main(argv, stdin=None)。")
    calls=[n for stmt in entry.body for n in ast.walk(stmt)
           if isinstance(n,ast.Call) and not n.args and not n.keywords and
              isinstance(n.func,ast.Attribute) and n.func.attr=="readline" and
              isinstance(n.func.value,ast.Attribute) and n.func.value.attr=="stdin" and
              isinstance(n.func.value.value,ast.Name) and n.func.value.value.id=="sys"]
    if len(calls)!=1:
        raise bridge.Refuse("标准输入入口仅接受一次 sys.stdin.readline()。")
    if any(isinstance(n,(ast.For,ast.FunctionDef,ast.ListComp,ast.SetComp,ast.DictComp,ast.GeneratorExp))
           and calls[0] in ast.walk(n) for stmt in entry.body for n in ast.walk(stmt)):
        raise bridge.Refuse("不得在循环、推导或嵌套函数中读取标准输入。")
    return {calls[0].func,calls[0].func.value}

def static_admit(subset,scope):
    """No host execution or imports. Deliberate whitelist, not a semantic proof."""
    if scope.input_channel not in ("stdin","argv"):
        raise bridge.Refuse("输入契约未冻结。")
    trees={}
    for rel,raw in subset.items():
        if rel in PACKAGE_MARKERS:
            if raw.strip(): raise bridge.Refuse("包初始化文件必须为空。")
            continue
        tree=ast.parse(raw.decode("utf-8"),filename=rel,mode="exec")
        if sum(1 for _ in ast.walk(tree))>1400: raise bridge.Refuse("静态形态检查范围超限。")
        trees[rel]=tree
    exports={}
    for rel,module in ((CLI,"app.cli"),(scope.feature,"app.features."+scope.slug)):
        if rel in trees:
            exports[module]={n.name for n in trees[rel].body
                             if isinstance(n,ast.FunctionDef) and not n.name.startswith("_")}
    for rel,tree in trees.items():
        top=set(tree.body)
        allowed=set(SAFE_NAMES)
        mods={}
        test_bases=set()
        for n in tree.body:
            if isinstance(n,ast.Import):
                for x in n.names:
                    if x.name not in IMPORTS: raise bridge.Refuse("未审批的导入："+x.name)
                    alias=x.asname or x.name
                    if alias in allowed or alias.startswith("_"): raise bridge.Refuse("导入别名不受支持。")
                    allowed.add(alias);mods[alias]=IMPORTS[x.name]
                    if x.name=="unittest": test_bases.add(alias+".TestCase")
            if isinstance(n,ast.ImportFrom):
                known=IMPORTS.get(n.module,exports.get(n.module))
                if n.level: raise bridge.Refuse("拒绝相对导入。")
                for x in n.names:
                    alias=x.asname or x.name
                    local=exports.get((n.module or "")+"."+x.name)
                    if alias in allowed or alias.startswith("_") or (
                       (known is None or x.name not in known) and local is None):
                        raise bridge.Refuse("未审批的导入来源或成员："+str(n.module)+"."+x.name)
                    allowed.add(alias)
                    if local is not None: mods[alias]=local
                    if n.module=="unittest" and x.name=="TestCase": test_bases.add(alias)
        locals_={n.id for n in ast.walk(tree) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)}
        locals_.update(n.arg for n in ast.walk(tree) if isinstance(n,ast.arg))
        locals_.update(n.name for n in ast.walk(tree) if
                       isinstance(n,(ast.ClassDef,ast.FunctionDef)) or (isinstance(n,ast.ExceptHandler) and n.name))
        if any(n.startswith("__") or n in allowed for n in locals_):
            raise bridge.Refuse("拒绝覆盖导入、内建名称或使用特殊名称。")
        allowed.update(locals_)
        approved_stdin=_stdin_nodes(tree,mods) if rel==CLI and scope.input_channel=="stdin" else set()
        for n in ast.walk(tree):
            if type(n).__name__ not in NODES: raise bridge.Refuse("未审批的 Python 语法："+type(n).__name__)
            if isinstance(n,(ast.Import,ast.ImportFrom)) and n not in top:
                raise bridge.Refuse("只允许静态顶层导入。")
            if isinstance(n,ast.Name) and n.id not in allowed:
                hint = "。" + TYPE_GUIDANCE if n.id == "type" else ""
                raise bridge.Refuse(f"{rel}:{n.lineno}：未审批的 Python 名称：{n.id}；静态源码检查未通过，"
                                    f"未运行受测代码{hint}")
            if isinstance(n,ast.Attribute) and n not in approved_stdin:
                attrs=mods.get(n.value.id,MEMBERS) if isinstance(n.value,ast.Name) else MEMBERS
                if n.attr.startswith("_") or isinstance(n.ctx,ast.Store) or n.attr not in attrs:
                    raise bridge.Refuse("未审批的属性或属性写入："+n.attr)
            if isinstance(n,ast.ClassDef) and (rel not in (scope.feature_test,CTEST) or n.decorator_list or n.keywords or
               len(n.bases)!=1 or ast.unparse(n.bases[0]) not in test_bases or
               any(isinstance(m,ast.FunctionDef) and not (m.name.startswith("test_") or
                   m.name in ("setUp","tearDown")) for m in n.body)):
                raise bridge.Refuse("只接受明确的 unittest.TestCase 和常规方法。")
            if isinstance(n,ast.FunctionDef) and n.decorator_list:
                raise bridge.Refuse("暂不支持装饰器。")
            if isinstance(n,ast.keyword) and (n.arg is None or n.arg in BLOCK_KEYS):
                raise bridge.Refuse("拒绝未许可的动态/文件类参数。")
            if isinstance(n,ast.keyword) and n.arg=="file":
                value=n.value
                if (not isinstance(value,ast.Attribute) or not isinstance(value.value,ast.Name) or
                    mods.get(value.value.id)!=IMPORTS["sys"] or value.attr not in ("stderr","stdout")):
                    raise bridge.Refuse("只可将 print 发送到固定 stdout/stderr。")
            if isinstance(n,ast.Call) and not isinstance(n.func,(ast.Name,ast.Attribute)):
                raise bridge.Refuse("拒绝动态可调用表达式。")

@contextmanager
def sealed_stage(workspace,kind,path):
    scope=configured_root()
    needed=scope.case_files(kind,path)
    if needed is None: raise bridge.Refuse("只接受本轮固定的 Python CLI、功能测试和 CLI 测试。")
    work=check_workspace(scope.root,workspace)
    selected={rel:read_exact(work,rel) for rel in needed}
    for rel in PACKAGE_MARKERS:
        optional=read_exact(work,rel,optional=True)
        if optional is not None: selected[rel]=optional
    static_admit(selected,scope)
    bridge.STAGES.mkdir(mode=0o700,exist_ok=True)
    private_dir(bridge.STAGES)
    with TemporaryDirectory(prefix="approved-",dir=bridge.STAGES) as folder:
        snapshot=Path(folder);manifest={}
        for rel,raw in selected.items():
            target=snapshot/rel
            target.parent.mkdir(exist_ok=True,parents=True)
            with target.open("xb") as f: f.write(raw)
            if target.read_bytes()!=raw or read_exact(work,rel)!=raw:
                raise bridge.Refuse("受测文件复制或审查后发生变化。")
            manifest[rel]=sha256(raw).hexdigest()
        yield snapshot,manifest

def inspect_backend(backend,runtimes):
    if backend!=bridge.BACKEND or set(runtimes)!={"python"}:
        return None,"显式 Linux 验收仅支持已批准的本机 Python CLI，不回退 Docker。"
    try:
        configured_root()
        bridge.pinned_runtime("python")
    except (bridge.Refuse,OSError) as error:
        return None,"Linux 隔离验收受阻："+str(error)
    return bridge.BACKEND,""

def run_backend(backend,workspace,image,kind,path,command,*,evidence,observed_passed_tests):
    def blocked(reason):
        return evidence(kind,path,"blocked","Linux 隔离验收受阻："+str(reason),
                        image=None,command=command,test_backend=bridge.BACKEND,docker=False)
    if backend!=bridge.BACKEND or image!=bridge.BACKEND:
        return blocked("后端或环境身份未确认，不回退 Docker。")
    try:
        if configured_root().case_files(kind,path) is None:
            raise bridge.Refuse("非指定的 Python CLI 验收。")
        bridge.vetted_command(kind,path,command,{path:None})
        with sealed_stage(workspace,kind,path) as (stage,manifest):
            result=bridge.run_check(stage,kind,path,command,approved=manifest,
                                    observed_passed_tests=observed_passed_tests)
    except (bridge.Refuse,OSError,UnicodeError,SyntaxError) as error:
        return blocked(error)
    return evidence(kind,path,result["status"],result["detail"],exit_code=result["exit_code"],
                    image=None,command=command,test_backend=bridge.BACKEND,docker=False,
                    approved_source_sha256=manifest)
