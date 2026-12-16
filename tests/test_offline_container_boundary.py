"""Candidate-check boundary; the fake daemon never invokes Docker or executes project files."""
from contextlib import ExitStack
from hashlib import sha256
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from se_agent import candidate_checks as cc

BASE = "sha256:" + "a" * 64
PREPARED = "sha256:" + "b" * 64
FONT = "sha256:" + "c" * 64
PROJECT = "f" * 32
PY = cc.DEFAULT_RUNTIME_IMAGES["python"]
NODE = cc.DEFAULT_RUNTIME_IMAGES["node"]
PROJECT_TAG = f"se-agent-test-{PROJECT}-python:local"
FONT_TAG = "se-agent-test-cjk-v3:" + BASE.split(":")[1]
SPEC = "demo-package==1.2.3\n"
DEPS_TAG = "se-agent-test-python-deps-v1:" + sha256((BASE+"\n"+SPEC).encode()).hexdigest()
GOOD_TEST = ("Ran 1 test in 0.001s\n\nOK\n", "", 0)
BAD_TEST = ("", "AssertionError: comparison failed\n", 1)
NEEDS_PACKAGE = ("", "ModuleNotFoundError: No module named 'demo_package'\n", 1)
NEEDS_FONT = ("", "missing CJK fonts\n", 1)


class FakeDocker:
    def __init__(self, *, listed=(), cache=None, inspects=None, run=(), allow_online=False,
                 list_error=None, owner_test_path=None):
        self.listed = tuple(listed)
        self.cache = {} if cache is None else dict(cache)
        self.inspects = {} if inspects is None else dict(inspects)
        self.run = list(run)
        self.allow_online = allow_online
        self.list_error = list_error
        self.owner_test_path = owner_test_path
        self.calls = []
        self.recipes = []

    def __call__(self, args, *, timeout):
        self.calls.append(tuple(args[1:]))
        assert args[0] == "never-run-actual-docker", args
        op, first = args[1:3]
        if op == "image" and first == "ls":
            if self.list_error: return self.make(args, *self.list_error)
            return self.make(args, "\n".join(self.listed), "", 0)
        if op == "image" and first == "inspect":
            ref = args[-1]
            assert args[-2] == "--", args
            if ref in self.inspects:
                outcome = self.inspects[ref]
                if isinstance(outcome, Exception):
                    raise outcome
                return self.make(args, *outcome)
            if ref not in self.cache:
                return self.make(args, "", "Error: No such image: " + ref, 1)
            return self.make(args, self.cache[ref] + "\n", "", 0)
        if op == "run":
            assert args[args.index("--pull")+1] == "never", args
            assert args[args.index("--network")+1] == "none", args
            assert "--read-only" in args
            assert args[args.index("--security-opt")+1] == "no-new-privileges"
            assert args[args.index("--cap-drop")+1] == "ALL"
            assert args[args.index("--mount")+1].endswith(",target=/work,readonly")
            assert self.run, args
            return self.make(args, *self.run.pop(0))
        assert self.allow_online, f"Unexpected preparation call in offline mode: {args[1:]}"
        if op == "image" and first == "pull":
            self.cache[args[-1]] = BASE
            return self.make(args, "simulated cached default", "", 0)
        if op == "image" and first == "tag":
            self.cache[args[-1]] = BASE
            return self.make(args, "", "", 0)
        if op == "build":
            assert "--pull=false" in args
            folder = Path(args[-1]).resolve()
            if self.owner_test_path is not None:
                assert folder.is_relative_to(self.owner_test_path), args
            self.recipes.append((folder/"Dockerfile").read_text(encoding="utf-8"))
            self.cache[args[args.index("-t")+1]] = PREPARED
            return self.make(args, "", "", 0)
        raise AssertionError(f"unexpected fake command {args[1:]}")

    @staticmethod
    def make(args, out, err, code):
        return subprocess.CompletedProcess(args, code, out, err)

    @property
    def ops(self):
        return [args[0]+(" "+args[1] if args[0]=="image" else "") for args in self.calls]

    @property
    def run_ids(self):
        return [args[args.index("--entrypoint")+2] for args in self.calls if args[0]=="run"]


class OfflineContainerBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        dest = os.environ.get("SEDPA_054_QA_TMP") or None
        self.workspace = Path(self.stack.enter_context(TemporaryDirectory(dir=dest))).resolve()
        self.stack.enter_context(patch.dict(os.environ, {"SE_AGENT_TEST_OFFLINE":"1"}, clear=True))
        self.stack.enter_context(patch.object(cc, "_docker_cli", return_value="never-run-actual-docker"))
        self.stack.enter_context(patch.object(cc.subprocess, "run",
            side_effect=AssertionError("No actual Docker or subprocess execution allowed")))
        self.stack.enter_context(patch.object(cc, "TemporaryDirectory",
            side_effect=lambda **kw: TemporaryDirectory(dir=self.workspace, **kw)))
        self.progress = []
        self.checks = []

    def report(self, *parts):
        self.progress.append(parts)

    def fake(self, **kw):
        f = FakeDocker(owner_test_path=self.workspace, **kw)
        self.stack.enter_context(patch.object(cc, "_docker_call", side_effect=f))
        return f

    def assert_offline_block(self, detail):
        self.assertIn("SE_AGENT_TEST_OFFLINE=1", detail)
        self.assertIn("可核验", detail)
        self.assertIn("未自动下载或构建", detail)

    def run_python(self, image=BASE):
        return cc.run_check(self.workspace,image,"unit_tests","tests/test_demo.py",["python","-B"])

    def repair(self, image=BASE):
        return cc.check_with_environment_repair(self.workspace,image,"unit_tests","tests/test_demo.py",
            ["python","-B"], self.report,self.checks,check=cc.run_check)

    def spec(self, text=SPEC):
        (self.workspace/"requirements.txt").write_text(text,encoding="utf-8")

    def test_cold_default_cache_blocks_without_pull(self):
        f=self.fake()
        image,detail=cc.inspect_image(progress=self.report)
        self.assertIsNone(image)
        self.assertIn(PY,detail)
        self.assert_offline_block(detail)
        self.assertEqual(f.ops,["image ls","image inspect"])
        self.assertEqual(self.progress,[])

    def test_default_reference_cache_hit_even_when_not_in_preferred_list(self):
        f=self.fake(cache={NODE:BASE})
        self.assertEqual(cc.inspect_image(("node",)),(BASE,""))
        self.assertEqual(f.ops,["image ls","image inspect"])
        self.assertEqual(f.calls[-1][-1],NODE)

    def test_local_project_preferred_and_returned_by_immutable_id(self):
        f=self.fake(listed=(PROJECT_TAG,"python:3.12"),cache={PROJECT_TAG:BASE})
        self.assertEqual(cc.inspect_image(project_id=PROJECT),(BASE,""))
        self.assertEqual(f.calls[-1][-1],PROJECT_TAG)

    def test_local_runtime_tag_and_mixed_runtime(self):
        ref="se-agent-test-node-python:local"
        f=self.fake(listed=(ref,),cache={ref:BASE})
        self.assertEqual(cc.inspect_image(("python","node","node")),(BASE,""))
        self.assertEqual(f.calls[-1][-1],ref)

    def test_unmapped_mixed_runtime_does_not_try_any_remote_default(self):
        f=self.fake()
        image,detail=cc.inspect_image(("python","node"))
        self.assertIsNone(image)
        self.assertIn("node-python",detail)
        self.assert_offline_block(detail)
        self.assertEqual(f.ops,["image ls"])

    def test_explicit_runtime_override_used_without_listing(self):
        os.environ["SE_AGENT_TEST_IMAGE_PYTHON"]="operator/python:cached"
        os.environ["SE_AGENT_TEST_IMAGE"]="operator/ignored:cached"
        f=self.fake(cache={"operator/python:cached":BASE})
        self.assertEqual(cc.inspect_image(project_id=PROJECT),(BASE,""))
        self.assertEqual(f.ops,["image inspect"])
        self.assertEqual(f.calls[0][-1],"operator/python:cached")

    def test_configured_fallback_cold_blocks_without_automatic_pull(self):
        os.environ["SE_AGENT_TEST_IMAGE"]="operator/python:missing"
        f=self.fake()
        image,detail=cc.inspect_image()
        self.assertIsNone(image)
        self.assert_offline_block(detail)
        self.assertEqual(f.ops,["image inspect"])

    def test_invalid_override_rejected_without_docker_operation(self):
        os.environ["SE_AGENT_TEST_IMAGE_NODE"]="-invalid"
        f=self.fake()
        self.assertIn("覆盖值无效",cc.inspect_image(("node",))[1])
        self.assertEqual(f.ops,[])

    def test_bad_or_missing_image_id_treated_as_unverified(self):
        f=self.fake(cache={PY:"not-an-image-id"})
        image,detail=cc.inspect_image()
        self.assertIsNone(image)
        self.assert_offline_block(detail)
        self.assertEqual(f.ops,["image ls","image inspect"])

    def test_daemon_error_keeps_distinct_message(self):
        f=self.fake(list_error=("", "cannot connect to the docker daemon", 1))
        image,detail=cc.inspect_image()
        self.assertIsNone(image)
        self.assertIn("Docker 引擎未连接",detail)
        self.assertEqual(f.ops,["image ls"])

    def test_direct_cold_run_is_environment_blocked_before_container(self):
        f=self.fake()
        item=self.run_python("operator/python:missing")
        self.assertEqual(item["status"],"blocked")
        self.assertIsNone(item["exit_code"])
        self.assert_offline_block(item["detail"])
        self.assertEqual(f.ops,["image inspect"])

    def test_direct_run_pins_cached_tag_and_keeps_sandbox_controls(self):
        f=self.fake(cache={"operator/python:cached":BASE},run=[GOOD_TEST])
        item=self.run_python("operator/python:cached")
        self.assertEqual((item["status"],item["exit_code"],item["image"]),("passed",0,BASE))
        self.assertEqual(f.ops,["image inspect","run"])
        self.assertEqual(f.run_ids,[BASE])

    def test_direct_unverified_and_invalid_ref_block_without_container(self):
        f=self.fake(cache={"operator/python:cached":"not-an-id"})
        self.assert_offline_block(self.run_python("operator/python:cached")["detail"])
        self.assert_offline_block(self.run_python("-invalid")["detail"])
        self.assertEqual(f.ops,["image inspect"])

    def test_direct_docker_exec_unavailable_blocks_without_run(self):
        for outcome, clue in [(FileNotFoundError("docker absent"),"找不到 Docker 命令"),
                              (subprocess.TimeoutExpired("inspect",15),"15 秒"),
                              (PermissionError("not allowed"),"无法调用 Docker")]:
            with self.subTest(outcome=type(outcome).__name__):
                f=self.fake(inspects={BASE:outcome})
                item=self.run_python()
                self.assertEqual(item["status"],"blocked")
                self.assertIn(clue,item["detail"])
                self.assertEqual(f.ops,["image inspect"])

    def test_pruned_after_inspect_is_still_offline_env_blocked(self):
        f=self.fake(cache={BASE:BASE},run=[("", "docker: Error response from daemon: No such image", 125)])
        item=self.run_python()
        self.assertEqual(item["status"],"blocked")
        self.assertEqual(item["exit_code"],125)
        self.assert_offline_block(item["detail"])
        self.assertEqual(f.ops,["image inspect","run"])

    def test_ordinary_failure_not_relabelled_passed_or_blocked(self):
        f=self.fake(cache={BASE:BASE},run=[BAD_TEST])
        item=self.repair()
        self.assertEqual(item["status"],"failed")
        self.assertEqual(item["exit_code"],1)
        self.assertIn("AssertionError",item["detail"])
        self.assertEqual(self.checks,[])
        self.assertEqual(f.ops,["image inspect","run"])

    def test_zero_exit_without_real_python_test_never_passes(self):
        f=self.fake(cache={BASE:BASE},run=[("Ran 0 tests in 0.000s\n\nOK","",0)])
        item=self.repair()
        self.assertEqual((item["status"],item["exit_code"]),("failed",0))
        self.assertIn("没有观测到实际通过",item["detail"])
        self.assertEqual(f.ops,["image inspect","run"])

    def test_existing_dependency_image_is_reused_and_normally_revalidated(self):
        self.spec()
        f=self.fake(cache={BASE:BASE,DEPS_TAG:PREPARED,PREPARED:PREPARED},
                    run=[NEEDS_PACKAGE,GOOD_TEST])
        self.assertEqual(self.repair()["status"],"passed")
        self.assertEqual([r["status"] for r in self.checks],["blocked","passed"])
        self.assertEqual(f.ops,["image inspect","run","image inspect","image inspect","run"])
        self.assertEqual(f.run_ids,[BASE,PREPARED])
        self.assertEqual(self.progress,[])

    def test_cached_repair_image_cannot_mask_failed_real_test(self):
        self.spec()
        f=self.fake(cache={BASE:BASE,DEPS_TAG:PREPARED,PREPARED:PREPARED},run=[NEEDS_PACKAGE,BAD_TEST])
        self.assertEqual(self.repair()["status"],"failed")
        self.assertEqual(f.run_ids,[BASE,PREPARED])
        self.assertEqual([r["status"] for r in self.checks],["blocked","passed"])

    def test_missing_dependency_cache_preserves_first_failure_and_blocks(self):
        self.spec()
        f=self.fake(cache={BASE:BASE},run=[NEEDS_PACKAGE])
        result=self.repair()
        self.assertEqual((result["kind"],result["status"]),("test_environment","blocked"))
        self.assert_offline_block(result["detail"])
        self.assertIn("Python 依赖",result["detail"])
        self.assertEqual(len(self.checks),1)
        self.assertIn("No module named",self.checks[0]["detail"])
        self.assertEqual(self.checks[0]["kind"],"test_environment_before_repair")
        self.assertEqual(f.ops,["image inspect","run","image inspect"])
        self.assertEqual(self.progress,[])

    def test_cached_font_image_is_reused_without_build(self):
        f=self.fake(cache={BASE:BASE,FONT_TAG:FONT,FONT:FONT},run=[NEEDS_FONT,GOOD_TEST])
        self.assertEqual(self.repair()["status"],"passed")
        self.assertEqual(f.run_ids,[BASE,FONT])
        self.assertEqual(f.ops,["image inspect","run","image inspect","image inspect","run"])

    def test_missing_or_invalid_font_cache_preserves_first_failure_then_blocks(self):
        f=self.fake(cache={BASE:BASE,FONT_TAG:"sha256:bad"},run=[NEEDS_FONT])
        result=self.repair()
        self.assertEqual((result["kind"],result["status"]),("test_environment","blocked"))
        self.assert_offline_block(result["detail"])
        self.assertIn("中文字体",result["detail"])
        self.assertEqual(len(self.checks),1)
        self.assertIn("missing CJK fonts",self.checks[0]["detail"])
        self.assertEqual(f.ops,["image inspect","run","image inspect"])
        self.assertEqual(self.progress,[])

    def test_invalid_dependency_manifest_retains_old_validation_fail_closed(self):
        self.spec("invalid entry with space")
        f=self.fake(cache={BASE:BASE},run=[NEEDS_PACKAGE])
        result=self.repair()
        self.assertEqual((result["kind"],result["status"]),("test_environment","blocked"))
        self.assertIn("依赖清单需要可解析",result["detail"])
        self.assertEqual(f.ops,["image inspect","run"])

    def test_default_online_behaves_as_before_and_automatically_prepares_base(self):
        del os.environ["SE_AGENT_TEST_OFFLINE"]
        f=self.fake(allow_online=True)
        self.assertEqual(cc.inspect_image(progress=self.report),(BASE,""))
        self.assertEqual(f.ops,["image ls","image pull","image inspect"])
        self.assertEqual(self.progress,[("正在准备 python 测试容器",180)])

    def test_online_dependency_and_font_preparation_still_follow_same_command_chain(self):
        os.environ["SE_AGENT_TEST_OFFLINE"]="0"
        self.spec()
        f=self.fake(allow_online=True)
        self.assertEqual(cc.prepare_python_dependency_image(self.workspace,BASE,self.report),(PREPARED,""))
        self.assertEqual(cc.prepare_cjk_image(BASE,self.report),(PREPARED,""))
        self.assertEqual(f.ops,["image inspect","image tag","build","image inspect"]*2)
        self.assertIn("pip --isolated install",f.recipes[0])
        self.assertIn("fc-list :lang=zh",f.recipes[1])

    def test_online_direct_run_unchanged_with_no_extra_inspection(self):
        os.environ["SE_AGENT_TEST_OFFLINE"]="false"
        f=self.fake(run=[GOOD_TEST])
        self.assertEqual(self.run_python("operator/test:online")["status"],"passed")
        self.assertEqual(f.ops,["run"])
        self.assertEqual(f.run_ids,["operator/test:online"])


if __name__ == "__main__":
    unittest.main()
