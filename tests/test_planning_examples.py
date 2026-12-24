import json
import unittest
from types import SimpleNamespace

from se_agent.studio import assignment
from se_agent.studio.briefing import Reading
from se_agent.outcome.protocol import dump


class Examples(unittest.TestCase):
    def setUp(self):
        choices = [dict(id="A",choice="保留当前范围"), dict(id="B",choice="保持原样")]
        self.tasks = [dict(id=t,phase="development",role="develop",title=t,decision_ids=["A","B"])
                      for t in ("T1","T2","T3")]
        self.tasks += [dict(id="T4",phase="integration"),dict(id="T5",phase="verification")]
        proposal = dict(tasks=[dict(decision_ids=["A"],example="核对编号",counterexample="数量相同，内容有误"),
                               dict(decision_ids=["A"]),dict(example="其他分支")])
        self.policy = dict(decisions=choices, task_briefs=assignment.capture(proposal,self.tasks,choices))

    def test_explicit_shared_scope_and_stale_guards(self):
        cases = lambda key, **kw: [e["task"] for e in assignment.examples(self.policy,self.tasks,key,**kw)]
        self.assertEqual([], cases("missing"))
        self.assertEqual(["T1"], cases("T2"))
        self.assertEqual(["T3"], cases("T3"))
        self.assertEqual(["T1","T3"], cases("T5"))
        self.assertEqual(["T3"], cases("T5",changed={"T1"}))
        self.tasks[0]["title"]="已改派"
        self.assertEqual([],cases("T2"))
        self.policy["decisions"][0]["choice"]="扩大范围"
        self.assertEqual([], cases("T5"))

    def test_shared_examples_follow_original_ids_and_expire_together(self):
        self.tasks[1]["depends_on"] = ["T1"]
        both = dict(scope="订单归属", tasks=["read", "write"], example="切换站点看不到原站点订单",
                    counterexample="两条记录同号，凭编号误判成功")
        proposal = dict(tasks=[dict(id="write"), dict(id="read"), dict(id="other")],
                        agreements=[both, both, dict(both, tasks=["read", "miss"]), "延期处理"])
        policy = dict(decisions=self.policy["decisions"])
        policy["task_briefs"] = assignment.capture(proposal, self.tasks, policy["decisions"])
        cases = lambda key, **kw: assignment.examples(policy, self.tasks, key, **kw)
        self.assertEqual(cases("T1")[0]["members"], ["T2", "T1"])
        self.assertEqual(cases("T2")[0]["task"], "T1")
        self.assertEqual(cases("T2")[0]["counterexample"], both["counterexample"])
        self.assertEqual(len(cases("T4")), 1)
        self.assertFalse(cases("T3"))
        self.assertFalse(cases("T1", changed={"T2"}))
        self.tasks[1]["title"] = "调整业务"
        self.assertFalse(cases("T1"))
        self.assertFalse(cases("T5"))
        self.tasks[1]["title"] = "T2"
        policy["decisions"][0]["choice"] = "已变更"
        self.assertFalse(cases("T2"))

    def test_optional_and_not_a_source_of_authority(self):
        self.assertFalse(assignment.capture({"tasks":[{},dict(example=123),"自由拆分"]},self.tasks))
        for lookup in (True,False):
            reading=Reading(SimpleNamespace(supports_references=lookup))
            reading.catalog["scenarios"]=dump(assignment.examples(self.policy,self.tasks,"T1")[0])
            prompt,_=reading.task_prompt("查看实际结果",dict(action="review"),{},{})
            self.assertIn("勿把示例",prompt)
            self.assertIn("数量相同",prompt)
            self.assertNotIn("其他分支",prompt)
            self.assertNotIn("confirmed",json.loads(prompt.splitlines()[-1]))
