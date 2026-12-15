"""The static-site planner already produces tests/site.test.mjs using node:test."""
import unittest

from se_agent.worker import build_prompt
from se_agent.project_profile import profile_support_issue, static_site


class StaticSiteStackTest(unittest.TestCase):
    def test_builtin_test_runner_is_not_a_product_runtime(self):
        for testing in ("用 Node 内置 node:test 和 node:vm 模拟 DOM 做交互测试",
                        "使用 node:test 验证按钮", "采用 Node.js 自带的 node:test 测试"):
            with self.subTest(testing=testing):
                requirement = {"markdown": "单文件静态网页 index.html，" + testing + "。"}
                self.assertTrue(static_site(requirement))
                self.assertEqual(profile_support_issue(requirement), "")

    def test_non_static_node_runtime_still_rejected(self):
        for text in ("做网页，使用 Node.js 启动服务", "做静态网页，使用 Node.js 后端",
                     "纯前端网页使用 Node 服务，另用 node:test 测试",
                     "使用 Node 内置 node:test 测试单文件静态网页，使用 Node.js 实现接口",
                     "做单文件网页，用 node:testing 提供运行时"):
            with self.subTest(text=text):
                self.assertIn("node", profile_support_issue({"markdown": text}))

    def test_unsupported_ui_framework_still_rejected(self):
        for stack in ("React", "Vue", "TypeScript"):
            with self.subTest(stack=stack):
                requirement = {"markdown": f"单文件静态网页，用 Node 内置 node:test 测试，采用 {stack} 开发。"}
                self.assertIn(stack.casefold(), profile_support_issue(requirement))


class StaticSitePromptTest(unittest.TestCase):
    def prompt(self, path, condition):
        task = {"id": "T1", "title": "产品入口或验收", "outputs": [{"id": "file", "path": path}],
                "completion_condition": condition}
        return build_prompt({}, task, {"stage": "generation"})

    def test_browser_entry_is_not_a_test_file(self):
        prompt = self.prompt("index.html", "静态页面通过 file:// 打开")
        self.assertIn("测试属于独立任务", prompt)
        self.assertNotIn("import test from", prompt)

    def test_mjs_exercises_the_actual_page(self):
        for page in ("index.html", "web/index.html"):
            with self.subTest(page=page):
                prompt = self.prompt("tests/site.test.mjs", f"用 node:test 读取 {page}")
                for clause in ("import test from 'node:test'", "import assert from 'node:assert/strict'",
                               f"new URL('../{page}', import.meta.url)", "runInNewContext(script, context)",
                               "不要在测试中重写业务逻辑"):
                    self.assertIn(clause, prompt)

    def test_other_targets_are_not_rewritten(self):
        for path in ("tests/test_cli.py", "web/index.html", "index.html"):
            prompt = self.prompt(path, "整合网页服务")
            self.assertNotIn("测试属于独立任务", prompt)
            self.assertNotIn("import test from", prompt)


class OfflineStaticModulePlanTest(unittest.TestCase):
    @staticmethod
    def modules():
        return [
            {"slug":"screen","title":"转换界面","kind":"web","scope":"离线双击查看转换页","requirement_ids":["REQ-01"]},
            {"slug":"validation","title":"严格数值校验","kind":"web","scope":"拒绝指数写法并清空旧结果","requirement_ids":["REQ-02"],
             "inputs_from":{"screen":"使用唯一入口"}},
        ]

    def test_static_modules_cover_requirements_without_service(self):
        from se_agent.team_plan import validate_modules
        requirements=[{"id":"REQ-01"},{"id":"REQ-02"}]
        model=self.modules()
        self.assertEqual(len(validate_modules(model,requirements,1,static_only=True)),2)
        with self.assertRaisesRegex(ValueError,"服务端"):
            validate_modules(model,requirements,1)
        with self.assertRaisesRegex(ValueError,"REQ-02"):
            validate_modules(model[:1],requirements,1,static_only=True)
        model[0]["kind"]="service"
        with self.assertRaisesRegex(ValueError,"服务端"):
            validate_modules(model,requirements,1,static_only=True)

    def test_static_module_cycle_remains_invalid(self):
        from se_agent.team_plan import validate_modules
        model=self.modules()
        model[0]["inputs_from"]={"validation":"reverse dependency"}
        with self.assertRaisesRegex(ValueError,"成环"):
            validate_modules(model,[{"id":"REQ-01"},{"id":"REQ-02"}],1,static_only=True)

    def test_logical_module_details_do_not_split_file_ownership(self):
        from se_agent.team_plan import team_tasks,validate_modules
        from se_agent.intake import build_snapshot
        req=build_snapshot("# 温度\n- 单文件静态网页 index.html，离线双击打开。\n- 拒绝指数写法。","REQ-static",1)
        review={"requirement":req,"specification":{"open_items":[],"decisions":[]}}
        mods=validate_modules(self.modules(),req["items"],1,static_only=True)
        tasks=team_tasks(review,mods)
        self.assertEqual([t["id"] for t in tasks if "index.html" in t["write_paths"]],["T1"])
        self.assertIn("拒绝指数写法并清空旧结果",tasks[0]["completion_condition"])
        self.assertIn("严格数值校验",tasks[1]["completion_condition"])
        verification=tasks[1]["completion_condition"]
        self.assertIn("node:vm",verification)
        self.assertIn("两个独立页面上下文必须复用同一存储替身",verification)
        self.assertIn("不新增 package.json",verification)
        self.assertIn("不是实际浏览器证据",verification)
        self.assertEqual(tasks[1]["write_paths"],["tests/site.test.mjs"])
        self.assertIn("并非 T1 的交付物",tasks[0]["completion_condition"])

    def test_review_boundary_does_not_allow_ungrounded_rejection(self):
        from se_agent.artifact_review import ReviewEvidenceError, review_candidate
        task={"id":"T1","requirement_ids":["REQ-01"]}
        evidence=[{"paths":["index.html"],"files":[{"path":"index.html","excerpt":"<title>借阅</title>"}]}]
        boundary={"current_task":"T1","verification_tasks":["T2"]}
        seen=[]
        def bad(stage,c):
            seen.append(c)
            return {"approved":False,"reason":"缺少直接引文","findings":[
                {"requirement_id":"REQ-01","path":"index.html","observed":"不存在的引文","expected":"核对输入"}]}
        with self.assertRaises(ReviewEvidenceError):
            review_candidate(bad,task,evidence,[],validation_boundary=boundary)
        self.assertEqual(len(seen),2)
        self.assertEqual(seen[0]["validation_boundary"],boundary)
        def grounded(stage,c):
            return {"approved":False,"reason":"源码存在可核对问题","findings":[
                {"requirement_id":"REQ-01","path":"index.html","observed":"<title>借阅</title>","expected":"规格要求另一标题"}]}
        self.assertEqual(review_candidate(grounded,task,evidence,[],validation_boundary=boundary)[0],"reject")


class ExplicitStaticPageRoutingTest(unittest.TestCase):
    def test_windows_edge_phrase_and_coordinated_negation(self):
        from se_agent.project_profile import project_profile
        req={"markdown":"# 双向温度换算\n交付单文件静态页面 index.html，可在 Edge 断网双击打开，不用 API、服务器、安装依赖或外链。"}
        self.assertEqual(project_profile(req),"web")
        self.assertTrue(static_site(req))

    def test_actual_api_requirement_is_not_hidden(self):
        from se_agent.project_profile import project_profile
        req={"markdown":"交付单文件静态页面 index.html，另提供 REST API 用于业务写入。"}
        self.assertEqual(project_profile(req),"service")
        self.assertFalse(static_site(req))
