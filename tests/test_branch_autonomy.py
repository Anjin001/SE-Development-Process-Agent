import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from se_agent.branch_scope import branch_additions, safe_source
from se_agent.worker import Worker


class BranchAutonomy(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git("init","-q")
        (self.root/"service.py").write_text("value=1")
        self.git("add","service.py")
        self.git("-c","user.name=test","-c","user.email=t@example.org","commit","-qm","start")

    def git(self,*args):
        return subprocess.check_output(["git","-C",str(self.root),*args]).decode().strip()

    def test_additional_paths(self):
        (self.root/"service.py").write_text("value=2")
        (self.root/"requirements.txt").write_text("library")
        (self.root/"summary.md").write_text("note")
        self.assertEqual(branch_additions(self.root,["summary.md"]),["requirements.txt","service.py"])
        (self.root/".env").write_text("private")
        with self.assertRaises(ValueError):
            branch_additions(self.root,[])

    def test_block_escape(self):
        for name in ["../x","a/../b",".git/config",".env","C:/x","a.key","node_modules/p.js","a:b","/tmp/a"]:
            self.assertFalse(safe_source(self.root,name),name)

    def test_integrator_can_fix_sources_and_add_tests(self):
        cli = Mock(execution_backend="fake")
        def respond(prompt,**options):
            folder=Path(options["workdir"])
            if options["mode"]=="ask":
                self.assertIn("1 != 2",prompt)
                return "fix service"
            if "fix service" in prompt:
                (folder/"service.py").write_text("value=2")
                return "fixed"
            self.assertTrue(json.loads(prompt)["branch_autonomy"])
            (folder/"summary.md").write_text("integration")
            (folder/"tests").mkdir()
            (folder/"tests/test_extra.py").write_text("import unittest,service\nclass T(unittest.TestCase):\n def test_service(self): self.assertEqual(service.value,2)")
            return "test"
        cli.run.side_effect=respond
        worker=Worker(repo_root=self.root,native_cli=cli)
        session=Mock()
        task=dict(id="T3",phase="integration",title="integration",role="integrate",
                  completion_condition="integrate",write_paths=["summary.md"],
                  outputs=[dict(id="OUT-01",kind="git_commit",path="summary.md")])
        request=dict(run_id="RUN-01",attempt_id="T3.1",task=task,base_commit=self.git("rev-parse","HEAD"),
                     inputs=[],git_workflow=True,project_id="demo")
        state={"session":session}
        result=worker._real_artifacts(request,task,state,[{}],lambda *_:None)
        self.assertEqual(cli.run.call_count,3)
        self.assertEqual((self.root/"service.py").read_text(),"value=1")
        self.assertEqual(self.git("show",result[0]["commit_sha"]+":service.py"),"value=2")
        self.assertIn("implement:branch-extra:service.py",[call.args[0] for call in session.save.call_args_list])
        session.record_repair_scope.assert_called_with(["service.py","tests/test_extra.py"])
        self.assertTrue(any(c["kind"]=="unit_tests" and c["status"]=="passed" for c in state["validation_checks"]))
