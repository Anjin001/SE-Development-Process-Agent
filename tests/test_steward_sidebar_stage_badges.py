"""Execute the actual classic workbench badge renderer with controlled job frames."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

JS = Path(__file__).resolve().parents[1] / "prototypes/workspace-link.js"
NODE = shutil.which("node")
MODULES = {
    "intake-race": [0, 1],
    "review-synthesis": [2, 6],
    "task-planner": [7, 7],
    "workbench": [8, 10],
}
STAGES = ["groups", "race", "evaluate", "merge", "discussion", "decisions",
          "confirm", "plan", "start", "develop", "delivery"]

HARNESS = r"""
const fs=require('fs'), vm=require('vm');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const src=fs.readFileSync(input.source,'utf8');
const start=src.indexOf('  function updateStageBadges() {');
const end=src.indexOf('  function syncLinkedProject(',start);
if(start<0||end<0)throw new Error('Badge renderer could not be found');
const stageBadges=new Map(Object.keys(input.bounds).map(k=>[k,{className:'original',textContent:''}]));
let job;
const globals={stages: input.stages, stageBounds:input.bounds, stageBadges, linkedJob:()=>job};
const update=vm.runInNewContext('('+src.slice(start,end).trim()+')',globals);
const nodes=[...stageBadges.values()];
const result=[];
for(job of input.frames){
  update();
  if([...stageBadges.values()].some((node,index)=>node!==nodes[index]))throw new Error('Navigation badge node replaced');
  result.push(Object.values(Object.fromEntries([...stageBadges].map(([key,node])=>[key,[node.textContent,node.className]]))));
}
process.stdout.write(JSON.stringify(result));
"""

@unittest.skipUnless(NODE,"Node.js is needed for the plain Classic workspace script.")
class SidebarStageBadgeTests(unittest.TestCase):
    def project(self,*frames):
        args=json.dumps(dict(source=str(JS),bounds=MODULES,stages=STAGES,frames=frames),ensure_ascii=False)
        cmd=subprocess.run([NODE,"-e",HARNESS],input=args,capture_output=True,encoding="utf-8",timeout=10,check=True)
        return json.loads(cmd.stdout)

    @staticmethod
    def tags(frame):
        return [s[0] for s in frame]

    def test_confirm_for_initial_questions_is_not_a_spec_gate_badge(self):
        frame=dict(stage="confirm",status="gate",gate="spec",run_id=None,groups=[],events=[],
                   clarification=dict(pre_groups=True,ready=False,questions=[{"id":"OPEN-01"}]))
        f=self.project(frame)[0]
        self.assertEqual(self.tags(f),["待澄清","待开始","待开始","待开始"])
        self.assertIn("text-indigo-700",f[0][1])
        self.assertNotIn("text-emerald-700",f[0][1])

    def test_saved_answers_are_waiting_for_enter_discussion_not_finished(self):
        f=self.project(dict(stage="confirm",status="gate",clarification=dict(pre_groups=True,ready=True,questions=[])))[0]
        self.assertEqual(self.tags(f),["待进入讨论","待开始","待开始","待开始"])

    def test_live_intake_is_current_before_any_groups_or_events(self):
        f=self.project(dict(stage="intake",status="running",groups=[],events=[]))[0]
        self.assertEqual(self.tags(f),["澄清中","待开始","待开始","待开始"])

    def test_normal_groups_and_completed_race_are_unchanged(self):
        phases=[
            dict(stage="groups",status="running",groups=[],events=[]),
            dict(stage="race",status="running",groups=[{"id":"A"}],events=[]),
            dict(stage="discussion",status="running",discussion={"round":3},groups=[{"id":"A"}],events=[]),
            dict(stage="confirm",status="gate",gate="spec",groups=[{"id":"A"}],events=[],discussion={"round":3}),
        ]
        self.assertEqual([self.tags(f)[:2] for f in self.project(*phases)],
                         [["进行中","待开始"],["进行中","待开始"],["完成","进行中"],["完成","待确认"]])

    def test_post_race_open_item_and_mock_history_do_not_move_back(self):
        a=dict(stage="confirm",status="gate",clarification={"ready":False,"questions":[{"id":"OPEN-02"}]},groups=[],events=[])
        b=dict(stage="delivery",status="completed",summary={"mode":"mock"})
        c=dict(stage="start",status="gate",gate="plan")
        self.assertEqual([self.tags(f) for f in self.project(a,b,c)],[
            ["完成","待确认","待开始","待开始"],["完成","完成","完成","完成"],["完成","完成","完成","待确认"],
        ])

    def test_repeated_empty_stream_projections_and_project_switch_do_not_mix(self):
        a=dict(id="A",stage="confirm",status="gate",clarification={"pre_groups":True},groups=[],events=[])
        b=dict(id="B",stage="confirm",status="gate",groups=[],events=[])
        phases=[a,{**a,"events":[{"stage":"confirm"}]},a,None,b,a]
        self.assertEqual([self.tags(f)[:2] for f in self.project(*phases)],[
            ["待澄清","待开始"],["待澄清","待开始"],["待澄清","待开始"],["",""],["完成","待确认"],["待澄清","待开始"],
        ])

    def test_real_paused_intake_keeps_status_without_marking_finished(self):
        f=self.project(dict(stage="confirm",status="paused",clarification=dict(pre_groups=True)))[0]
        self.assertEqual(self.tags(f),["暂停","待开始","待开始","待开始"])

