/* One conversation across the project, graph and incident log. Receipts come from the
   live run, never from a model's description of its own work. */
'use strict';
((S)=>{
const {$,esc:e,icon:i,date,button:b,state:s,actions:A,forms:F}=S;
const active=()=>!!s.run?.active&&s.run.id===s.job.run_id;
const node=id=>s.run?.nodes.find(n=>n.id===id);
const clean=(x,limit=105)=>{
  const t=S.pretty(String(x||'')).replace(/[\x60#*]/g,'').replace(/\s+/g,' ').trim();
  return t.length>limit?t.slice(0,limit)+'…':t;
};
function steps(){
  if(s.run?.id!==s.job?.run_id)return [];
  return (s.run?.instructions||[]).filter(x=>['主理人','产品决定'].includes(x.actor)&&
    ['note','repair','amend'].includes(x.intent)).slice().reverse();
}
function status(x,n){
  const match=x.attempt&&x.attempt===n?.attempt;
  if(x.state==='withdrawn')return ['past','已撤回','这次调整已撤回，保留操作记录。'];
  if(x.state==='superseded')return ['past','已被接管','原建议没有继续派发，保留在此供核对。'];
  if(x.state==='verified'){
    if(!match||n.state!=='done')return ['past','此前已处理','节点已有新进展，旧结果不能代表当前版本。'];
    if(n.verified)return ['ok','节点已复验',n.verified+' 项实测通过 · '+n.commit.slice(0,8)];
    return ['past','节点已完成','没有与当前版本绑定的实测记录。'];
  }
  if(!n)return ['past','历史记录','原节点已调整。'];
  const pending=S.pendingChoice(n.id);
  if(pending)return ['wait','等你决定',pending.question];
  if(n.hold)return ['wait','人工接管中','交还后，主理人会继续跟进。'];
  if(x.state==='attempted'&&(!match||n.state!=='failed'))return ['past','本次未通过','这条记录保留当时的处理结果，最新状态以当前节点为准。'];
  if(!active())return ['past','本轮已结束','这条记录没有对应的通过证明。'];
  if(n.state==='paused'||s.job.status==='paused'||s.job.status==='pausing')return ['wait','已保留进度','恢复运行后继续执行。'];
  if(s.job.status==='failed'||(n.state==='failed'&&x.state!=='queued'))
    return ['wait','待继续处理',n.issue?.guidance||s.job.failure?.guidance||'这次没有通过。可以告诉主理人新的线索。'];
  if(x.state==='queued')return ['queued','已派发',n.state==='running'?'先完成当前调用，再处理这项要求。':'等待执行者接收。'];
  if(x.state==='applied'&&match)return ['queued','正在处理',n.checks?'节点最近一批通过 '+n.passed+' / '+n.checks+' 项，仍需确认本次修复。':'执行者已收到要求，等待实测。'];
  return ['past','已记录','暂无对应的复验结果。'];
}
function followKey(){
  return steps().map(x=>{
    const n=node(x.task);
    return [x.request_id,x.attempt,x.state,x.measured?.seq,n?.state,n?.attempt,n?.verified,n?.passed,n?.checks,n?.hold?.state].join(':');
  }).join('|');
}
S.measurement=x=>{
  const m=x.measured;
  if(!m)return '';
  return `<div class="lead-proof"><span>${e(m.commit.slice(0,9))} · 同批实测 ${m.passed} 项通过${m.failed?' · '+m.failed+' 项失败':''}</span>
    ${b('leadProof','shield','查看当时的检查','quiet small',`data-task="${e(x.task)}" data-seq="${m.seq}" data-attempt="${e(m.attempt)}"`)}</div>`;
};
A.leadProof=async el=>{
  const {task,attempt,seq}=el.dataset,run=s.run?.id,job=s.jobId;
  if(!node(task))return;
  if(s.inspector?.id!==task||s.modalId!==s.inspector?.uid){
    await S.showTask(task,'tests',attempt);
    if(job!==s.jobId||run!==s.run?.id||s.inspector?.id!==task||s.modalId!==s.inspector?.uid)return;
  }
  return A.traceRecord({dataset:{attempt,seq,tab:'tests',all:'1'}});
};
function receipt(x){
  const n=node(x.task),[color,label,detail]=status(x,n),task=x.payload.subtask||x.task;
  const subtitle=n?.steps?.items?.find(v=>v.id===task)?.title||n?.title;
  const who=x.actor==='产品决定'?'已确认的决定':x.payload.role==='steward'?'主理人接手':'主理人协调';
  const text=x.payload.text||'';
  return `<article class="lead-item" data-status="${color}">
    <div class="between wrap"><b>${e(task)}　${e(clean(subtitle,35))}</b><span class="lead-state">${e(label)}</span></div>
    <p>${e(detail)}</p>
    ${S.measurement(x)}
    <div class="lead-brief">${e(clean(color==='ok'&&n?.summary?n.summary:text))}</div>
    <details data-fold="lead-${e(x.request_id)}"><summary>${e(who)} · ${date(x.created,'time')}　查看详情</summary>
      <small>回执 ${e(x.request_id.slice(0,10))}${x.attempt?' · 执行记录 '+e(x.attempt):''}</small>
      <div class="markdown compact">${S.markdown(String(text),'follow-'+e(x.request_id)).html}</div>
      ${n?b('node','graph','查看节点与实测','small',`data-task="${e(x.task)}" data-tab="tests"`):''}
    </details>
  </article>`;
}
function followUps(){
  const all=steps();if(!all.length)return '';
  const open=all.filter(x=>['queued','wait'].includes(status(x,node(x.task))[0]));
  const first=open[0]||all[0],rest=all.filter(x=>x!==first);
  return `<section class="lead-box" aria-label="主理人跟进">
    <div class="between"><strong>${i('pulse',16)} 主理人跟进</strong><small>${open.length?open.length+' 项待跟进':'最近一次协调'}</small></div>
    ${receipt(first)}
    ${rest.length?`<details class="lead-more" data-fold="lead-more"><summary>其余 ${rest.length} 条跟进记录</summary>${rest.map(receipt).join('')}</details>`:''}
  </section>`;
}
const inFlight=new Set();
async function askLead(text,question,task){
  const job=s.jobId,rid=s.run?.id;
  if(!active())throw Error('这轮执行已结束，请查看本轮结果。');
  if(!text.trim())throw Error('请描述现象，或写下你想了解的情况。');
  if(inFlight.has(job))throw Error('主理人正在查阅现场，请稍候。');
  inFlight.add(job);showBusy(true);
  try{
    await S.chat(text.trim(),question?'lead_ask':'coordinate',{run_id:rid,hint:task||null});
  }finally{
    inFlight.delete(job);
    if(s.jobId===job)showBusy(false);
  }
}
function showBusy(busy){
  for(const box of document.querySelectorAll('#leadBusy,#homeBusy')){
    box.hidden=!busy;
    box.textContent=busy?'主理人正在核对现场和实测…':'';
  }
}
function refreshLead(force=false){
  const body=$('#leadHistory');if(!body||!body.isConnected)return;
  const form=$('#agentform'),j=s.job;
  if(body.dataset.job!==s.jobId||body.dataset.run!==s.run?.id||!active()){
    form.hidden=true;
    if(body.dataset.job!==s.jobId||body.dataset.run!==s.run?.id)return;
  }
  const key=[j.status,j.messages.at(-1)?.time,j.decisions_waiting?.map(x=>x.uid),followKey()].join('/');
  if(!force&&key===body.dataset.key)return;
  const old=body.scrollTop,stick=force||body.scrollHeight-old-body.clientHeight<55,folds=S.folds(body);
  body.innerHTML=j.messages.map(S.chatMessage).join('')+followUps()+
    (j.decisions_waiting?.length?S.choiceRequests(j):'')+
    (!active()?'<p class="lead-end">本轮已结束，后续变更可以在项目概览发起迭代。</p>':'');
  body.dataset.key=key;S.restoreFolds(body,folds);body.scrollTop=stick?body.scrollHeight:old;
}
function openLead({task='',step='',text='',issueKey='',question=false}={}){
  if(!active())throw Error('当前没有正在执行的开发任务。');
  const n=node(task);
  const target=n?.steps?.items?.find(v=>v.id===step)||n;
  const caption=target?target.id+' · '+target.title:'整个项目';
  const id=['lead',s.jobId,s.run.id,step||task,issueKey].join('-');
  S.panel('与主理人对话',`<div class="lead-place"><span>当前现场　<b>${e(caption)}</b></span>
    ${issueKey?b('backIssues','back','返回问题','small'):''}</div>
    <div id="leadHistory" class="diabody" role="log" aria-label="项目主理人对话" data-job="${e(s.jobId)}" data-run="${e(s.run.id)}"></div>
    <form data-form="coordinate" id="agentform" data-task="${e(step||task)}" data-issue="${e(issueKey)}">
      <textarea name="text" rows="3" maxlength="20000" required data-send aria-label="给主理人的消息" placeholder="告诉我哪里不符合预期，我来定位负责的节点…"></textarea>
      <div class="between"><select name="intent" aria-label="主理人处理方式"><option value="steward">交给主理人</option><option value="ask">只问情况</option></select>
        <small id="chathint"></small><button class="btn primary" type="submit">${i('send',16)} 发送</button></div>
      <small id="leadBusy" hidden role="status"></small>
    </form>`,{kind:'editing lead-panel',symbol:'chat',sub:'与项目概览同步 · 自动附上当前任务进度和实测记录'});
  const form=$('#agentform'),field=form.elements.text,select=form.elements.intent;
  form.dataset.draft=id;
  field.value=sessionStorage.getItem(id)??text;
  field.oninput=()=>sessionStorage.setItem(id,field.value);
  select.value=question?'ask':'steward';
  select.onchange=()=>{$('#chathint').textContent=select.value==='ask'?'只读分析，不派任务、不改方案。':'交给主理人定位和协调。只向执行者交代必要工作。';};
  select.onchange();refreshLead(true);showBusy(inFlight.has(s.jobId));field.focus({preventScroll:true});
  field.setSelectionRange(0,0);field.scrollTop=0;
}
F.coordinate=async({text,intent},form)=>{
  const field=form.elements.text,job=s.jobId;
  await askLead(text,intent==='ask',form.dataset.task);
  if(form.isConnected&&s.jobId===job){
    if(field.value===text){field.value='';sessionStorage.removeItem(form.dataset.draft);}
    refreshLead(true);
  }
};
A.lead=el=>openLead({task:el.dataset.task||'',step:el.dataset.step||''});
Object.assign(S,{openLead,askLead,refreshLead,followUps,followKey,leadActive:active});
})(Studio);
