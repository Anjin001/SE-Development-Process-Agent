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
