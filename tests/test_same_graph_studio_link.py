"""Classic Studio links route only the validated project/run/plan already on screen."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from urllib.parse import parse_qs, urlsplit

PROTOTYPES = Path(__file__).resolve().parents[1] / "prototypes"
NODE = shutil.which("node")
HARNESS = r"""
const fs=require('fs'), vm=require('vm');
const p=JSON.parse(fs.readFileSync(0,'utf8'));
const read=name=>fs.readFileSync(p.dir+'/'+name,'utf8');
const planner=read('planner-link.js');
const start=planner.indexOf('  function studioGraphHref(');
const end=planner.indexOf('  const studioGraphLink',start);
if(start<0||end<0)throw new Error('link builder missing');
const href=vm.runInNewContext('('+planner.slice(start,end).trim()+')',{URLSearchParams});
const workspace=read('workspace-link.js');
const from=workspace.indexOf('    studioGraphContext() {');
const to=workspace.indexOf('    workbenchWaiting:',from);
if(from<0||to<0)throw new Error('context missing');
const contextFn=workspace.slice(from,to).trim().replace(/,$/,'');
const result=p.frames.map(frame=>{
 if(!p.from_workspace) return href(frame);
 const {state,job,latest,dirty=false,syncedJob='same-scope'}=frame;
 state.syncedJob=syncedJob;
 const bindings={state,linkedJob:()=>job,jobKey:()=> 'same-scope',isDirty:()=>dirty,
     getPlan:()=>latest,matchesConfirmedSpec:(p,s)=>s?.status==='confirmed' && p?.spec_ref?.id===s.id &&
     p?.spec_ref?.version===s.version};
 const workspace=vm.runInNewContext('({'+contextFn+'})',bindings);
 return href(workspace.studioGraphContext());
});
process.stdout.write(JSON.stringify(result));
"""
A = "a"*32
B = "b"*32
JA = "c"*32
JB = "d"*32
V = dict(id="PLAN-02",version=3)
W = dict(id="PLAN-01",version=2)

def bound(project=A, job=JA, plan=V, *, selected_run=True):
    run=dict(id="RUN-01",project_id=project,plan_ref=plan)
    return dict(project=project,shown=plan,latest=plan,run=run if selected_run else None,
        job=dict(id=job,project_id=project,status="running" if selected_run else "gate",
            gate=None if selected_run else "plan",runs=[dict(id=run["id"],plan_id=plan["id"],plan_version=plan["version"])],
            confirmation=dict(project_id=project,gate="plan",**plan) if not selected_run else None))

@unittest.skipUnless(NODE,"Node.js is needed for the Classic link builder.")
class SameGraphStudioLinkTests(unittest.TestCase):
    def links(self,*frames,from_workspace=False):
        payload=json.dumps(dict(dir=PROTOTYPES.as_posix(),frames=frames,from_workspace=from_workspace))
        result=subprocess.run([NODE,"-e",HARNESS],input=payload,capture_output=True,
                              encoding="utf-8",timeout=10,check=True)
        return json.loads(result.stdout)

    def assert_route(self,href,job,which):
        p=urlsplit(href)
        self.assertEqual((p.scheme,p.netloc,p.path),("","","/studio"))
        self.assertEqual(parse_qs(p.query),{"discussion":[job],"view":["graph"],"run":[which]})

    def test_same_run_number_in_two_projects_stays_distinct(self):
        x,y=self.links(bound(),bound(B,JB,W))
        self.assert_route(x,JA,"RUN-01")
        self.assert_route(y,JB,"RUN-01")
        self.assertNotEqual(x,y)

    def test_foreign_project_wrong_plan_or_unlisted_run_is_never_linked(self):
        x=bound()
        cases=[
            {**x,"project":B},
            {**x,"run":{**x["run"],"project_id":B}},
            {**x,"run":{**x["run"],"plan_ref":W}},
            {**x,"job":{**x["job"],"runs":[]}},
            {**x,"job":{**x["job"],"runs":[{"id":"RUN-01","plan_id":"PLAN-02","plan_version":99}]}},
            {**x,"job":{**x["job"],"id":"a&run=RUN-02"}},
        ]
        self.assertEqual(self.links(*cases),[""]*len(cases))

    def test_current_reviewed_plan_only_is_explicit_and_historical_is_stayed(self):
        x=bound(selected_run=False)
        self.assert_route(self.links(x)[0],JA,"plan")
        cases=[
            {**x,"shown":W},
            {**x,"latest":None},
            {**x,"job":{**x["job"],"status":"running"}},
            {**x,"job":{**x["job"],"gate":"spec"}},
            {**x,"job":{**x["job"],"confirmation":dict(x["job"]["confirmation"],version=2)}},
            {**x,"job":{**x["job"],"confirmation":dict(x["job"]["confirmation"],project_id=B)}},
        ]
        self.assertEqual(self.links(*cases),[""]*len(cases))

    def test_scope_gate_and_historical_snapshot_guard_use_actual_workspace_accessor(self):
        x=bound(selected_run=False)
        spec=dict(id="SPEC-abc",version=7,status="confirmed")
        latest=dict(review_id=A,plan=dict(V,spec_ref={"id":spec["id"],"version":7}))
        frame=dict(latest=latest,job=x["job"],state=dict(module="workbench",project={"id":A},spec=spec))
        self.assert_route(self.links(frame,from_workspace=True)[0],JA,"plan")
        wrong=[{**frame,"job":None},{**frame,"dirty":True},{**frame,"syncedJob":"stale"},
            {**frame,"state":{**frame["state"],"module":"steward"}},
            {**frame,"state":{**frame["state"],"viewedPlan":{"plan":W}}},
            {**frame,"state":{**frame["state"],"spec":dict(spec,status="draft")}},
            {**frame,"state":{**frame["state"],"run":bound()["run"]}},
            {**frame,"state":{**frame["state"],"project":{"id":B}}},
        ]
        self.assertEqual(self.links(*wrong,from_workspace=True),[""]*len(wrong))

    def test_same_run_uses_locked_plan_not_unrelated_latest(self):
        x=bound()
        x["latest"]=W
        self.assert_route(self.links(x)[0],JA,"RUN-01")

