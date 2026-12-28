/* Node inspector, event journal and worktree viewer. Only the selected node can be handed over. */
'use strict';
((S)=>{
const {$,$$,esc:e,icon:i,label,badge,date,button:b,ib,empty,state:s,actions:A,forms:F,views:V,key,pretty,num,duration}=S;
const {panel,close,toast,get,refresh,operate,outcome,params,jobLink,messageError}=S;
const bytes=n=>!Number.isFinite(n)?'':n>1048575?(n/1048576).toFixed(2)+' MB':n>1023?(n/1024).toFixed(1)+' KB':n+' B';
const node=id=>s.run.nodes.find(n=>n.id===id);
const active=t=>!!t&&s.modalId===t.uid&&s.jobId===t.job&&s.run?.id===t.run;
const isLatest=t=>t.detail?.attempt?.id===node(t.id)?.attempt||(!t.detail?.attempt&&!node(t.id)?.attempt);
const editable=t=>s.run.active&&isLatest(t);
const held=t=>editable(t)&&t.detail.hold?.mine&&t.detail.hold.state==='held';
const ref=t=>({task:t.id,attempt:t.detail?.attempt?.id});
const subject=t=>({task:t.id,attempt_id:t.detail?.attempt?.id,version:s.run.plan_ref.version,...(t.step?{subtask:t.step}:{})});
const short=x=>e(String(x||'').slice(0,9));
const smallText=x=>String(x??'').replace(/\s+/g,' ').slice(0,120);
const kinds={instructions_pending:'先处理新要求',continue_checks:'恢复实测',subtask:'开始子任务',subtask_result:'子任务实测',check_plan:'本轮要测什么',check_stage:'修复已通过，继续验收',checkout:'准备独立分支',change:'保存候选改动',verified:'核对结果',manual:'人工操作',review:'复核',merge:'分支合并',failed:'执行失败',problem:'遇到问题',retry:'调整策略',strategy:'处理策略',diagnosis:'主理人诊断'};
function block(title,text,id,open=false,extra=''){
  return `<details class="traceblock" ${open?'open':''}><summary>${e(title)}</summary>
  <div class="textblock">${ib('copy','copy','复制完整内容',`data-for="${e(id)}"`)}<pre id="${e(id)}">${e(pretty(text))}</pre></div>${extra}</details>`;
}
const {eventBlock,attemptName}=S;
const activeStream=t=>s.modalId===t.uid&&s.jobId===t.job&&!!$('#streambody');
const providers=()=>s.library?.providers||['codebuddy','codex'];
function defaultProvider(){
  const candidate=s.job?.bound_provider||s.library?.provider;
  return providers().includes(candidate)?candidate:'codebuddy';
}
const readScope=()=>s.run?'task':'workflow';
const issueList=t=>S.issuePanel(t.summary.issues,s.run?.nodes,t.issue,true,t.layout==='single');
A.issueMessage=async el=>{
  const t=s.stream,x=t.summary.issues[+el.dataset.n];
  if(!x||!s.run?.active)throw Error('节点已结束，请查看交付版本。');
  const mode=el.dataset.mode;
  rememberIssues(t);
  const ids=[...new Set(x.checks.flatMap(c=>c.step||[]))];
  const step=ids.length===1&&node(x.task)?.steps?.items?.some(i=>i.id===ids[0])?ids[0]:null;
  const message=S.issueDraft(x,mode==='leadAsk'?'question':mode,s.run.nodes);
  const draft=t.issueDrafts?.get(x.seq+'-'+mode)||{text:message,intent:mode};
  if(['steward','leadAsk'].includes(mode))return S.openLead({
    task:x.task,step,text:draft.text,issueKey:x.seq+'-'+mode,question:mode==='leadAsk'
  });
  await showTask(x.task,'chat',null,null,step,{[step||'all']:draft});
  if(!active(s.inspector))return;
  $('#nodeTabs')?.insertAdjacentHTML('beforebegin',b('backIssues','back','返回问题','small'));
  const form=$('#agentform');
  if(!form){toast('当前任务未开放对话。可查阅该轮日志。',true);return;}
  if(form.elements.intent.value!==mode){
    form.elements.text.value='';
    toast('此任务暂无可读取的分支。可查看本轮对话与实测。',true);return;
  }
  s.inspector.issueKey=x.seq+'-'+mode;
  const field=form.elements.text;
  field.style.height=(field.scrollHeight+3)+'px';
  field.focus({preventScroll:true});
  if(mode==='note')field.setSelectionRange(field.value.length,field.value.length);
  else{field.setSelectionRange(0,0);field.scrollTop=0;}
  toast('请核对草稿，点击发送后生效。');
};
function rememberIssues(t){
  const box=$('#streambody');
  t.scroll=box.scrollTop;
  t.folds=S.folds(box);
}
function pickStream(t,options={}){
  return prompts({scope:t.scope,provider:t.provider,node:t.node,stream:t.stream,issue:t.issue,layout:t.layout,...options});
}
A.inspectIssue=async el=>{
  const t=s.stream,x=t.summary.issues[+el.dataset.n],{tab,seq}=el.dataset;
  if(tab==='stream')return pickStream(t,{scope:x.scope,node:x.task,stream:'full'});
  rememberIssues(t);
  if(tab==='trace'){
    await showTask(x.task,'trace',null,null,null,{},+seq||null);
    if(active(s.inspector))$('#nodeTabs')?.insertAdjacentHTML('beforebegin',b('backIssues','back','返回问题','small'));
    return;
  }
  await showTask(x.task,tab,x.occurrences?.[+el.dataset.occurrence]?.attempt||x.attempt);
  const inspector=s.inspector;
  if(!active(inspector))return;
  $('#nodeTabs')?.insertAdjacentHTML('beforebegin',b('backIssues','back','返回问题','small'));
  if(!seq)return;
  while(inspector.older&&inspector.logs[0]?.seq>+seq&&active(inspector)){
    if(inspector.loading)break;
    await readTask(inspector,null,true,true);
  }
  const anchor=$('#nodebody [data-check-seq="'+seq+'"],#nodebody [data-log-seq="'+seq+'"]');
  if(anchor){
    anchor.classList.add('located');
    anchor.scrollIntoView({block:'center'});
  }
};
A.backIssues=async()=>{
  const t=s.stream,inspector=s.inspector;
  if(!$('#leadHistory')&&inspector?.issueKey){
    rememberDraft(inspector);
    const draft=inspector.drafts[inspector.step||'all'];
    t.issueDrafts??=new Map();
    if(draft?.text&&inspector.issueKey.endsWith('-'+draft.intent))t.issueDrafts.set(inspector.issueKey,draft);
    else t.issueDrafts.delete(inspector.issueKey);
  }
  await pickStream(t);
  if(!activeStream(s.stream)||s.stream.job!==t.job)return;
  s.stream.issueDrafts=t.issueDrafts;
  if(t.folds)S.restoreFolds($('#streambody'),t.folds);
  $('#streambody').scrollTop=t.scroll||0;
};
function counter(t,unseen=0){
  const box=$('#streamstatus'),info=t.summary.scopes[t.scope];
  const other=t.scope==='workflow'?'task':'workflow',peek=t.summary.scopes[other];
  const issue=t.stream==='issues',tools=t.stream==='tools';
  const stamp=issue?t.summary.issues[0]?.created:tools?t.entries.at(-1)?.stamp:info?.stamp;
  const counts=S.issueCounts(t.summary.issues);
  const stats=issue?S.issueStats(counts):tools?`已载入 ${t.entries.length} 条工具记录`:`当前 ${t.entries.length} / ${info?.count||t.entries.length} 条`;
  S.issueCount($('#issuecount'),counts);
  const alt=peek&&!issue?b('switchScope','',`${other==='task'?'开发':'讨论'} · ${date(peek.stamp,'time')}${t.alternate?' 有更新':''}`,'small quiet',`data-scope="${other}"`):'';
  const stampName=issue?'最近问题':tools?'最近调用':'最近对话';
  const activity=tools?'':S.activityHint(t.summary,issue?null:t.scope);
  box.innerHTML=`<span>${stats}${stamp?'　'+stampName+' '+date(stamp,'full'):''}${e(activity)}</span>${alt}`;
  if(unseen>0)t.unseen+=unseen;
  const alert=$('#newentries');
  alert.hidden=!t.unseen;
  alert.textContent='↑ '+t.unseen+' 条更新，回到最新';
}
A.switchScope=el=>pickStream(s.stream,{node:'',scope:el.dataset.scope});
A.goLatest=()=>{
  const t=s.stream;t.unseen=0;counter(t);
  $('#streambody').scrollTop=0;
  const newest=$('#streambody .conversation');
  if(newest)newest.open=true;
};
async function loadEvents(t,signal,older=false){
  if(t.fetching||!activeStream(t))return;
  t.fetching=true;
  try{
    const issue=t.stream==='issues';
    const filter={provider:t.provider,node:t.node||null};
    const [summary,result]=await Promise.all([
      get('log_summary',{...filter,layout:t.layout},signal),
      issue?null:get('transcript',{...filter,scope:t.scope,stream:t.stream,after:older?0:t.last,tail:!t.last?1:null,
        before:older?t.entries[0]?.seq:null},signal)
    ]);
    if(!activeStream(t))return;
    const box=$('#streambody'),top=box.scrollTop,oldHeight=box.scrollHeight;
    const last=t.summary;
    const other=t.scope==='task'?'workflow':'task';
    if(last&&summary.scopes[other]?.seq>(last.scopes[other]?.seq||0))t.alternate=true;
    t.summary=summary;
    const changed=issue?JSON.stringify(summary.issues)!==JSON.stringify(last?.issues):result.events.length>0;
    if(changed){
      const expanded=S.folds(box);
      if(issue)box.innerHTML=issueList(t);
      else{
        if(older)t.entries.unshift(...result.events);
        else t.entries.push(...result.events);
        t.last=t.entries.at(-1)?.seq||0;
        box.innerHTML=t.stream==='full'?S.dialogue(t.entries,'trace',false,expanded):
          [...t.entries].reverse().map(row=>eventBlock(row)).join('');
      }
      S.restoreFolds(box,expanded);
      if(older)box.scrollTop=top;
      else if(top>25)box.scrollTop=top+box.scrollHeight-oldHeight;
      else box.scrollTop=0;
    }else if(!issue&&!t.last)box.innerHTML=empty('chat','这里还没有记录','收到新调用后会自动更新，也可以切换执行器或阶段。');
    counter(t,changed&&last&&!older&&top>25?(result?.events.length||1):0);
    if(!older)t.more=!!result?.more;
    $('#nextstream').hidden=!t.more;
    if(result?.older!=null)$('#prevstream').hidden=!result.older;
    if(t.more&&!older)queueMicrotask(()=>loadEvents(t,signal).catch(messageError));
  }finally{t.fetching=false;}
}
async function prompts({scope=readScope(),node='',provider=defaultProvider(),stream='full',issue='all',layout='group'}={}){
  const t=s.stream={uid:key(),scope,node,provider,stream,issue,layout,entries:[],last:0,unseen:0,job:s.jobId};
  const field=(k,items)=>`<select name="${k}" aria-label="${k==='scope'?'阶段':k==='issue'?'异常类型':k==='layout'?'问题归组':'执行器'}">${items.map(([v,name])=>`<option value="${v}" ${t[k]===v?'selected':''}>${e(name)}</option>`).join('')}</select>`;
  const tabs=[['full','chat','对话与提示词'],['issues','alert','问题与异常'],['tools','terminal','工具调用']];
  panel('提示词与执行日志',`<div class="logtabs" role="group" aria-label="记录分类">${tabs.map(([k,symbol,name])=>`<button
    data-action="streamTab" data-stream="${k}" aria-pressed="${k===stream}">${i(symbol,16)}${name}${k==='issues'?'<span id="issuecount"></span>':''}</button>`).join('')}</div>
   <form data-form="stream" id="streamfilter">
   <input type="hidden" name="stream" value="${stream}">
   ${stream==='issues'?field('issue',[['all','全部问题'],['open','待跟进'],['processing','系统处理中'],['history','历史记录'],['checks','实测失败'],['cli','调用中断']]):
     field('scope',[['workflow','讨论与规划'],...(s.run?[['task','开发与验收']]:[])])}
   ${stream==='issues'?field('layout',[['group','按现象归组'],['single','逐条查看']]):''}
   ${field('provider',providers().map(k=>[k,label(k)]))}
   <input aria-label="节点标识" name="node" value="${e(node)}" placeholder="按节点筛选，如 T1"><button class="btn small" type="submit">筛选</button>
   </form>
   <div class="logstatus"><span id="streamstatus">正在核对本地记录…</span>${b('goLatest','','回到最新','small primary','id="newentries" hidden')}</div>
   <div class="diabody" id="streambody"></div><div class="diafoot"><span class="grow muted">${stream==='issues'?'汇总本轮任务异常与所选执行器的调用中断':'最新记录在前 · 仅显示本地留存内容'}</span>
   ${b('olderEvents','down','加载更早记录','small','id="prevstream" hidden')}${b('moreEvents','down','加载更多','small','id="nextstream" hidden')}${b('refreshEvents','repeat','刷新','small')}</div>`,
    {kind:'inspector transcriptview',symbol:'terminal',sub:s.title+' · 自动更新'});
  s.modalId=t.uid;
  $('#streamfilter').onchange=ev=>{if(ev.target.tagName==='SELECT'){
    if(ev.target.name==='scope')$('#streamfilter [name=node]').value='';
    $('#streamfilter').requestSubmit();
  }};
  await loadEvents(t);
}
F.stream=data=>prompts({...data,node:data.node?.trim()||''});
A.streamTab=el=>pickStream(s.stream,{stream:el.dataset.stream,issue:'all'});
A.prompts=()=>prompts();S.prompts=prompts;
A.issues=()=>prompts({stream:'issues'});
// Locate one saved occurrence, even when it has since moved to history.
S.revealIssue=async(scope,seq)=>{
  await prompts({stream:'issues'});
  const t=s.stream;
  if(!activeStream(t)||!t.summary||t.stream!=='issues')return;
  const index=t.summary.issues.findIndex(x=>S.issueOrigin(x)===scope&&(x.seq===seq||
    x.occurrences.some(o=>o.seq===seq||o.checks?.some(c=>c.seq===seq))));
  const card=index<0?null:$('#streambody [data-case="'+index+'"]');
  if(!card){toast('原记录已更新或不在本轮。请在问题列表中核对最新状态。');return;}
  const history=card.closest('details.olderissues');
  if(history)history.open=true;
  card.classList.add('located');
  card.focus({preventScroll:true});
  card.scrollIntoView({block:'start'});
};
A.refreshEvents=A.moreEvents=()=>loadEvents(s.stream);
A.olderEvents=()=>loadEvents(s.stream,null,true);
const tabLabels={detail:'任务概览',trace:'处理经过',chat:'Agent 对话',files:'分支文件',tests:'实测记录',compare:'版本对照',log:'过程日志',control:'人工接管'};
const tabButtons=t=>Object.entries(tabLabels).map(([tab,name])=>b('taskTab','',name,'tab '+(tab===t.tab?'active':''),`data-tab="${tab}" aria-pressed="${tab===t.tab}"`)).join('');
A.traceRecord=async el=>{
  const t=s.inspector,seq=+el.dataset.seq;if(!t||!active(t))return;
  rememberDraft(t);
  const fromIssues=!!$('#panel [data-action=backIssues]');
  await showTask(t.id,el.dataset.tab,el.dataset.attempt,null,el.dataset.all?null:t.step,t.drafts);
  const next=s.inspector;
  if(!next||!active(next)||next.id!==t.id||next.run!==t.run||next.job!==t.job||next.attempt!==el.dataset.attempt)return;
  if(fromIssues)$('#nodeTabs')?.insertAdjacentHTML('beforebegin',b('backIssues','back','返回问题','small'));
  while(next.older&&next.logs[0]?.seq>seq&&active(next)&&!next.loading){
    const mark=next.logs[0]?.seq;
    await readTask(next,null,true,true);
    if(mark===next.logs[0]?.seq)break;
  }
  if(!active(next))return;
  const anchor=$('#nodebody [data-check-seq="'+seq+'"],#nodebody [data-log-seq="'+seq+'"]');
  if(anchor){anchor.classList.add('located');anchor.scrollIntoView({block:'center'});}
};
async function showTask(id,tab='detail',attempt=null,openPath=null,step=null,drafts={},traceAnchor=null){
  const n=node(id);if(!n)throw new Error('这个任务已变更，请刷新编排。');
  S.stopCompare?.(s.inspector);
  const owner=(n.phase==='development'&&n.role==='integrate'?'阶段联调 · ':'')+(S.roleLabel(n.role)||label(n.phase));
  const t=s.inspector={traceAnchor,uid:key(),id,run:s.run.id,job:s.jobId,attempt,tab,step,drafts,logs:[],after:0,path:openPath,folder:openPath?.split('/').slice(0,-1).join('/')||'',limit:120};
  panel(id+' · '+n.title,`<div class="between nodebar"><nav class="tabs" id="nodeTabs">${tabButtons(t)}</nav><div id="tryMenu" class="row"></div></div>
   <div id="stepscope" hidden></div><div id="nodebody"><div class="boot"><span class="spin"></span> 正在读取任务…</div></div><div id="nodefoot"></div>`,
   {kind:'inspector editing',sub:owner+' · 编排 v'+s.run.plan_ref.version,symbol:n.phase==='integration'?'branch':n.phase==='verification'?'shield':'code'});
  s.modalId=t.uid;await readTask(t,null,true);
}
S.showTask=showTask;
A.node=el=>showTask(el.dataset.task,el.dataset.tab,null,null,el.dataset.step||null,{},+el.dataset.anchor||null);
A.taskTab=async el=>{
  const t=s.inspector;
  if(!t||!active(t))return;
  rememberDraft(t);
  S.stopCompare?.(t);
  t.tab=el.dataset.tab;$('#nodeTabs').innerHTML=tabButtons(t);t.fileTicket=null;
  // A tab may be clicked while the first request is in flight. Render it on arrival.
  if(!t.detail)return;
  $('#nodebody').scrollTop=0;$('.validation',$('#panel'))?.remove();
  await renderTab(t,true);
};
const activityTime=a=>a?.elapsed_seconds==null?'':a.elapsed_seconds<5?'刚刚':duration(a.elapsed_seconds)+' 前';
function refreshActivity(t){
  const n=node(t.id);
  if(t.tab!=='detail'||!isLatest(t)||!Array.isArray(n?.activity))return;
  const recent=n.activity.slice(-6).reverse();
  $$('#nodebody .liveevents [data-age]').forEach(el=>{
    const item=recent[Number(el.dataset.age)];
    if(item)el.textContent=activityTime(item);
  });
}
async function readTask(t,signal,force,older=false){
  if(t.loading||!active(t))return;
  t.loading=true;
  try{
    const d=await outcome('task',{task:t.id,attempt:t.attempt,after:older?0:t.after,subtask:t.step,
      tail:t.logs.length?null:1,before:older?t.logs[0]?.seq:null},signal);
    if(!active(t))return;
    const events=node(t.id)?.activity;
    const activeText=Array.isArray(events)?JSON.stringify(events.slice(-6).map(a=>a.label)):S.activity(node(t.id));
    const prev=t.detail,changed=force||!prev||prev.attempt?.id!==d.attempt?.id||t.tab==='detail'&&t.activity!==activeText||
      d.journal.length||JSON.stringify([prev.hold,prev.task.state,prev.paths,prev.recent_files,prev.trials,prev.actions,prev.busy,prev.subtasks,prev.checkpoint?.check_plan])!==JSON.stringify([d.hold,d.task.state,d.paths,d.recent_files,d.trials,d.actions,d.busy,d.subtasks,d.checkpoint?.check_plan]);
    if(!changed){refreshActivity(t);return;}
    t.activity=activeText;
    if(older||!t.logs.length)t.older=d.older;
    if(older){
      d.more=prev.more;
      t.logs.unshift(...d.journal);
    }else{
      t.logs.push(...d.journal);t.after=d.journal.at(-1)?.seq||t.after;
    }
    t.detail=d;
    const choices=d.task.attempts?.slice().reverse()||[];
    const opts=choices.map((a,n)=>`<option value="${e(a.id)}" ${t.attempt===a.id?'selected':''}>第 ${a.number} 次 · ${a.parked?'已撤回改派':e(label(a.state))}</option>`).join('');
    $('#tryMenu').innerHTML=`${choices.length?`<select id="tryPicker" aria-label="执行尝试"><option value="" ${!t.attempt?'selected':''}>${node(t.id)?.adopted?'采用第 '+node(t.id).adopted+' 次成果':'跟随最新'}</option>${opts}</select>`:''}${ib('reloadNode','repeat','刷新节点')}`;
    if($('#tryPicker'))$('#tryPicker').onchange=ev=>{
      rememberDraft(t);
      showTask(t.id,t.tab,ev.target.value||null,null,t.step,t.drafts);
    };
    await renderTab(t,!prev,force,older);
    if(d.more&&!older&&d.journal.length&&active(t))queueMicrotask(()=>readTask(t,signal,true).catch(messageError));
  }catch(error){
    if(active(t)&&$('#nodebody .boot')&&error.name!=='AbortError'){
      $('#nodebody').innerHTML=empty('alert','暂时无法读取这次任务',error.message,b('reloadNode','repeat','重新载入'));
    }
    throw error;
  }finally{t.loading=false;}
}
A.reloadNode=()=>readTask(s.inspector,null,true);
A.olderNode=()=>readTask(s.inspector,null,true,true);
S.refreshDrawer=async(signal,force)=>{
  const t=s.inspector;
  if(t&&active(t))await readTask(t,signal,force);
  const v=s.stream;
  if(v&&activeStream(v))await loadEvents(v,signal);
};
function neighbor(ids){
  return ids.map(id=>b('node','',id+' · '+(node(id)?.title||''),'small adjacent',`data-task="${e(id)}"`)).join('')||'<span class="muted">无</span>';
}
const statusName={running:'进行中',checked:'自测通过',failed:'待修复',pending:'待处理'};
function selected(t){return t.detail?.subtasks?.find(v=>v.id===t.step);}
function rememberDraft(t){
  const form=$('#agentform');
  if(form)t.drafts[t.step||'all']={text:form.elements.text.value,intent:form.elements.intent.value};
}
function stepLine(s,n,t){
  const inProgress=s.state==='running',blocked=inProgress&&n.state==='failed',stopped=inProgress&&(n.hold||n.state==='paused');
  const status=blocked?'遇到阻塞':stopped?'已暂停':statusName[s.state]||'待处理';
  const link=`data-step="${e(s.id)}"`;
  const target=(tab,symbol,title,style='small')=>b('stepTab',symbol,title,style,link+` data-tab="${tab}"`);
  return `<article class="unitrow ${blocked?'failed':e(s.state||'pending')}" data-stepid="${e(s.id)}">
    <div class="unithead"><b>${e(s.id)}</b><strong>${e(s.title)}</strong><span>${e(status)}</span></div>
    ${s.acceptance&&s.acceptance!==s.title?`<p>${e(s.acceptance)}</p>`:''}
    ${s.depends_on?`<p><small>前置</small> ${e(s.depends_on)}</p>`:''}
    ${s.tests?`<p><small>怎么测</small> ${e(s.tests)}</p>`:''}
    ${s.problem?`<pre class="unitproblem">${e(s.problem)}</pre>`:''}
    ${s.summary?`<details class="unitreceipt"><summary>${s.evidence_from?.length?'沿用 '+e(s.evidence_from.join('、'))+' 的实测':'上次实测'} ${s.passed} / ${s.checks} · 提交 ${short(s.commit)} · ${s.paths?.length||0} 个文件</summary>
      <p>${e(s.summary)}</p>${s.shared_with?.length?`<p>与 ${e(s.shared_with.join('、'))} 一起验证</p>`:''}
      ${s.paths?.length?`<div class="changedlist">${s.paths.map(x=>fileButton(x,'',s.attempt)).join('')}</div>`:''}</details>`:''}
    <div class="row unitlinks">${target('chat','chat','对话跟进')}${target('tests','shield','实测记录')}
    ${editable(t)?target('control','user','接管') : ''}</div></article>`;
}
function breakdown(t){
  const d=t.detail,n=node(t.id),steps=d.subtasks||[];
  if(!steps.length){
    if(!editable(t)||n.phase!=='development')return '';
    const queued=d.actions.some(a=>a.state==='queued'&&a.payload.subtasks);
    return queued?'<div class="hint">已提交子任务，等待 Agent 读取。</div>':
      `<div class="unitsuggest"><span>${i('list',17)} 需要分步跟进时，可在这个分支里继续拆分。</span>${b('splitSteps','add','拆成子任务','small')}</div>`;
  }
  if(selected(t))return stepLine(selected(t),n,t);
  const passed=steps.filter(x=>x.state==='checked').length;
  return `<section class="unitlist"><div class="between"><h3>子任务</h3><small>${passed} / ${steps.length} 已自测</small></div>
    <progress value="${passed}" max="${steps.length}" aria-label="子任务自测进度"></progress>
    ${steps.map(v=>stepLine(v,n,t)).join('')}</section>`;
}
function focusBar(t){
  const step=selected(t),box=$('#stepscope');
  if(!box)return;
  box.hidden=!step;
  if(!step)return;
  const text=`<div><b>${e(step.id)}</b> ${e(step.title)}</div>${b('stepTab','list','整个节点','small',`data-tab="${t.tab==='files'?'detail':t.tab}"`)}`;
  if(box.dataset.key!==text){box.innerHTML=text;box.dataset.key=text;}
}
A.stepTab=el=>{
  const t=s.inspector;
  rememberDraft(t);
  return showTask(t.id,el.dataset.tab,t.attempt,null,el.dataset.step||null,t.drafts);
};
A.splitSteps=()=>{
  const t=s.inspector;
  t.tab='split';
  $('#nodeTabs').innerHTML=tabButtons(t);
  return renderTab(t,true);
};
F.stepList=async data=>{
  const t=s.inspector,items=data.steps.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  if(!items.length)throw new Error('请至少填写一件想跟进的事。');
  await intervene(t.detail.task.state==='done'?'repair':'note',
    {subtasks:items,text:'请沿用已有分支，按下列子任务分别推进和验证。\n'+items.join('\n')},'已交给这个 Agent，保留当前分支。');
  if(active(t))await showTask(t.id);
};
function measured(n){
  return n.state==='done'&&n.commit&&Number.isSafeInteger(n.verified)&&n.verified>0
    ?num(n.verified)+' 项实测通过':'';
}
function summary(t){
  const d=t.detail,n=node(t.id),a=d.attempt,c=d.checkpoint;
  const error=a?.error&&a.error!=='{}'?a.error:null;
  const text=c.summary||n.summary||S.activity(n);
  const recent=(Array.isArray(n.activity)?n.activity:[]).slice(-6).reverse();
  const downstream=s.run.nodes.filter(x=>x.depends_on.includes(n.id)).map(x=>x.id);
  const history=t.attempt&&!isLatest(t);
  const verified=isLatest(t)&&a?.id&&c.verified===n.commit&&measured(n);
  const plan=c.check_plan?.summary||(!history&&n.check_plan?.summary);
  const proof=verified?`<div class="resultsummary verified-result">
    <h4>${i('shield',16)}${e(verified)}${c.review?' · 独立复核通过':''}</h4>
    <div class="smallmeta">对应提交 <code>${short(n.commit)}</code></div>
    ${text||plan?`<details data-fold="submitted-${e(a.id)}"><summary>查看实测前的工作说明</summary>
      ${text?`<p>${e(pretty(text))}</p>`:''}${plan?`<p class="smallmeta">当时的安排 · ${e(plan)}</p>`:''}</details>`:''}
    </div>`:'';
  const tasks=`<div class="relations"><div><small>先完成</small>${neighbor(n.depends_on)}</div><div>${i('next',16)}</div><div><small>继续到</small>${neighbor(downstream)}</div></div>`;
  return `<div class="inspection-summary">
    <div class="stack"><div class="between"><h3>要完成的工作</h3>${badge(history?a?.state:d.hold?.state||d.task.state)}</div>
    ${a?.parked?'<div class="planhint">本次改派已撤回，记录和分支仍可查阅。当前采用此前已通过的版本。</div>':n.adopted&&!history?`<div class="planhint">已恢复第 ${n.adopted} 次通过的成果。撤回的派发保留在尝试记录中。</div>`:''}
    ${S.nodeDiscussion?.(t)||''}
    ${!history?S.checkpointInfo(n):''}
    ${!history?S.taskProfile(n):''}
    ${!history?S.viewSets.approach(n,'本任务建议验证的内容'):''}
    ${breakdown(t)}
    ${!history?(n.shared_cases||[]).map(x=>`<section class="ev-examples"><h4>${e(x.topic||'交接示例')} · ${e(x.members.join('、'))}</h4>
      ${x.example?`<p><b>两端核对</b>${e(x.example)}</p>`:''}
      ${x.counterexample?`<p><b>容易误判</b>${e(x.counterexample)}</p>`:''}
      <small>这些节点共用同一例子。完成情况请查看实测记录。</small></section>`).join(''):''}
    ${n.scenario&&!history?`<section class="ev-examples"><h4>企划里的使用情景</h4>
      ${n.scenario.example?`<p><b>期望结果</b>${e(n.scenario.example)}</p>`:''}
      ${n.scenario.counterexample?`<p><b>容易误判</b>${e(n.scenario.counterexample)}</p>`:''}
      <small>示例帮助理解任务。验收仍以确认的要求为准。</small></section>`:''}
    ${!verified&&plan?`<div class="planhint">${i('shield',16)}<span>${e(plan)}</span></div>`:''}
    ${d.subtasks?.length?`<details class="unitreceipt"><summary>整个节点的验收条件</summary><p class="prewrap">${e(n.completion_condition)}</p></details>`:`<p class="prewrap">${e(n.completion_condition)}</p>`}
    ${!selected(t)?proof||(text?`<div class="resultsummary"><h4>${history||c.verified?'当时的工作说明':'最近进展'}</h4><p>${e(pretty(text))}</p></div>`:''):''}
    ${error&&!a?.parked?`<div class="warningbox"><b>${e(n.issue?.title||'这次执行遇到了问题')}</b><p>${e(n.issue?.detail||n.issue?.action||'可查看实测记录或进入对话跟进。')}</p>${block('原始错误',error,'taskError')}</div>`:''}
    ${!selected(t)&&!history&&recent.length&&n.state==='running'?`<div class="liveevents"><h4>当前操作</h4>${recent.map((a,index)=>`<div><span>${e(a.label)}</span><small data-age="${index}">${e(activityTime(a))}</small></div>`).join('')}</div>`:''}
    <h4>前后依赖</h4>${tasks}
    <div class="k-shortcuts">${b('knowledgeJump','panels','查看调用上下文','small',`data-task="${e(t.id)}" data-tab="calls"`)}${b('knowledgeJump','history','交接记录','small',`data-task="${e(t.id)}" data-tab="handoff"`)}</div>
    ${!selected(t)&&d.paths?.length?`<div><h4>本次变化 · ${num(d.paths.length)} 个文件</h4><div class="changedlist">${d.paths.slice(0,10).map(x=>fileButton(x)).join('')}</div></div>`:''}
    </div>
    <aside class="taskfacts"><div class="factgroup"><h4>执行信息</h4>
    ${[['本次尝试',a?'第 '+a.number+' 次':'等待调度'],['执行器',label(a?.provider||s.job.bound_provider)],['执行模型',a?.model],['开始',a&&date(a.started_at,'full')],['结束',a?.ended_at&&date(a.ended_at,'full')],['分支',c.ref||t.logs.find(r=>r.kind==='checkout'&&r.attempt===a?.id)?.body.branch],['提交',c.candidate||n.commit],['工作区',d.workspace]].filter(x=>x[1]).map(([k,v])=>`<div><small>${e(k)}</small><p>${e(v)}</p></div>`).join('')}
    </div><div class="factgroup"><div class="between"><h4>实测记录</h4>${ib('taskTab','next','查看测试','data-tab="tests"')}</div>
      <p>${n.checks?`最近一次　${n.passed} / ${n.checks} 项通过`:'尚无实测结果'}</p></div>
    ${block('原始任务定义',d.spec,'rawTask')}</aside></div>`;
}
function browserFacts(r){
  const x=r.body.browser;
  if(!x)return '';
  const actual=x.protocol==='file'?'本地文件打开':x.protocol==='http'?'本机服务访问':'未打开页面';
  const image=x.screenshot&&r.body.files?.find(f=>f.name===x.screenshot);
  return `<div class="browserfacts">
    <div class="between"><span class="row">${i('monitor',16)} <b>${actual}</b></span>
    ${image?b('nodeFile','monitor','看实测截图','small',`data-seq="${r.seq}" data-attempt="${e(r.attempt)}" data-path="${e(image.name)}"`):''}</div>
    <small>${x.protocol?e(x.protocol)+'://  ':''}${e(x.entry)}　·　完成 ${num(x.steps_done)} / ${num(x.steps_total)} 步　·　拦截 ${num(x.blocked_requests)} 次请求　·　页面错误 ${num(x.page_errors?.length||0)} 条</small>
    ${x.viewport?`<small>浏览器模拟　${e(x.viewport.width)} × ${e(x.viewport.height)} CSS 像素　·　像素比 ${e(x.viewport.device_scale_factor)}</small>`:''}
    ${(x.layout||[]).map(dim=>`<small>第 ${num(dim.step)} 步　·　可用宽度 ${num(dim.client_width)}　·　内容宽度 ${num(dim.scroll_width)}</small>`).join('')}
    ${x.blocked_origins?.length?`<p>拦截来源　${e(x.blocked_origins.join('、'))}</p>`:''}
    ${x.page_errors?.length?block('查看页面报错',x.page_errors,'page'+r.seq):''}</div>`;
}
// Only a later execution of this same declaration in this attempt can qualify a failed row.
function checkFollowups(logs){
  const open=new Map(),byCommit=new Map(),later=new Map();
  for(const r of logs){
    const c=r.body;
    if(r.kind==='change'&&c.commit&&c.summary)byCommit.set(r.attempt+'/'+c.commit,c.summary);
    if(r.kind!=='check'||!r.attempt||!c.spec||!c.commit_sha)continue;
    // spec.cwd is the declared relative path. c.cwd is a different temporary root for each run.
    const key=JSON.stringify([r.task,r.attempt,c.spec,c.workspace_mode]);
    const earlier=open.get(key);
    if(earlier&&r.seq>earlier.seq){
      later.set(earlier.seq,{seq:r.seq,check:c,summary:byCommit.get(r.attempt+'/'+c.commit_sha)});
      open.delete(key);
    }
    if(c.status==='failed'||c.status==='blocked')open.set(key,r);
  }
  return later;
}
function checkEvidence(c,next){
  if(c.status!=='failed'&&c.status!=='blocked')return '';
  const lines=String(c.detail||c.error||'').split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  const failures=lines.filter(s=>/^(?:\[?FAIL(?:ED|URE)?\b|AssertionError\b|断言失败|测试失败|输出未包含预期内容)/i.test(s));
  const errors=lines.filter(s=>/^(?:[\w.]+Error\b|(?:SCRIPT )?ERROR\b|异常|错误)/i.test(s));
  const notes=[...new Set(failures.length?failures:errors.length?errors:lines.slice(-3))];
  const clipped=(s,n)=>s.length<=n?s:s.slice(0,n)+'…';
  const items=notes.slice(0,4).map(line=>'<li>'+e(clipped(line,260))+'</li>').join('');
  const follow=next?.check;
  const proof=follow?(follow.batch?'第 '+num(follow.batch)+' 批':'后续记录')+' · #'+e(next.seq)+' · '+short(follow.commit_sha):'';
  const result=follow?.status==='passed'?'同一检查在下一批次复测通过':follow?.status==='failed'?'同一检查下次复测仍未通过':'';
  const expected=[c.spec?.expect].flat().filter(s=>typeof s==='string'&&s).join(' · ');
  const facts=items?'<ul>'+items+'</ul>'+(notes.length>4?'<small>还有 '+num(notes.length-4)+' 条，见下方日志</small>':''):
    '<p>本次没有记录具体报错，现有信息不足以判断原因。</p>';
  return '<div class="warningbox">'+
    '<b>'+(failures.length?'未通过的检查项':errors.length?'日志中的报错':'本次检查的输出')+'</b>'+facts+
    (expected?'<p>预期输出　'+e(clipped(expected,240))+'</p>':'')+
    (result?'<p><strong>'+result+'</strong>　'+proof+'</p>':'')+
    (next?.summary?'<p>复测版本的改动说明　'+e(clipped(next.summary,300))+'</p>':'')+'</div>';
}
function checkNote(c){
  if(c.concurrent && c.status!=='passed'){
    if(c.execution==='not_started'||c.concurrent.peer?.execution==='not_started')return '有命令未启动。请先核对两条命令、路径和运行环境。';
    if(!c.concurrent.observed_at)return '未确认两个进程同时运行。可让两边先交换就绪信号，再检查相互影响。';
    return '进程曾同时运行。请分别查看两边的退出码、断言和日志，确认哪一步没有达到预期。';
  }
  if(c.spec?.network==='offline'&&c.execution==='not_started')return '离线检查未启动。请核对命令与 Windows 容器环境，当前没有断网实测结论。';
  if(c.spec?.desktop==='isolated'&&c.execution==='not_started')return '独立桌面未启动。请查看命令声明和当前 Windows 会话，确认隔离环境可用后再测。';
  if(c.hint)return c.hint;
  if(c.failure_stage==='declaration')return '检查未启动。工作台已退回命令，需由节点调整启动方式并按原要求复测。';
  return '';
}
function checkTime(c){
  const t=c.timing;
  if(!t||c.execution==='not_started'||![t.prepare_seconds,t.command_seconds,t.limit_seconds].every(Number.isFinite))return '';
  const span=v=>v<1?'不足 1 秒':duration(v);
  return `<p class="smallmeta">准备环境 ${span(t.prepare_seconds)} · 命令执行 ${span(t.command_seconds)} · 命令时限 ${span(t.limit_seconds)}</p>`;
}
function pairedResult(c){
  const pair=c.concurrent,peer=pair?.peer;
  if(!peer)return '';
  return `<div class="browserfacts">
    <b>${pair.observed_at?'已观察到两个进程同时运行':'未确认两个进程同时运行'}</b>
    <p>第一条命令 · ${e(label(pair.primary_status))}　第二条命令 · ${e(label(peer.status))}${peer.exit_code!=null?' · 退出码 '+e(peer.exit_code):''}</p>
    <pre>${e((peer.command||[]).join(' '))}</pre>
    <small>进程时间只反映运行是否重叠。请结合断言和下方两份日志确认实际交互结果。</small></div>`;
}
function checkPictures(r){
  const c=r.body, paths=new Set(c.screenshots||[]), missing=c.skipped_screenshots||[];
  const images=(c.files||[]).filter(f=>paths.has(f.name));
  if(!images.length&&!missing.length)return '';
  return `<div class="browserfacts">
    ${images.length?`<div class="row"><b>应用截图</b>${images.map(f=>b('nodeFile','monitor','查看 '+f.name.split('/').pop(),'small',`data-seq="${r.seq}" data-attempt="${e(r.attempt)}" data-path="${e(f.name)}"`)).join('')}</div><small>由测试程序提供，结合本次操作和日志核对画面。</small>`:''}
    ${missing.length?`<small>未能留存 ${num(missing.length)} 张图。请检查本次命令是否生成了新的项目内截图，并核对路径、格式和大小。</small>`:''}
  </div>`;
}
function checkCard(r,next){
  const c=r.body,cmd=Array.isArray(c.command)?c.command.join(' '):c.command||c.spec?.argv?.join(' ')||'';
  return `<article class="checkcard" data-check-seq="${r.seq}">
    ${c.network?.isolation==='windows-appcontainer'&&c.network.capabilities===0?'<p class="smallmeta">进程离线 · 工作台已核对 Windows 容器身份，未授予网络能力。主机网络保持原状。</p>':''}
    ${c.execution==='windows-isolated-desktop'?'<p class="smallmeta">独立后台桌面 · 实体键鼠与前台焦点需要另行实测。</p>':''}
    ${c.environment_note&&c.environment_note!==c.hint?`<p class="smallmeta">${e(c.environment_note)}</p>`:''}
    <div class="between"><div class="row">${i('shield',16)}<b>${e(label(c.kind||c.action))}</b><small>${e(attemptName(r.attempt))} · ${date(r.created,'full')}</small></div>${next?.check.status==='passed'?'<small>历史记录 · 当时未通过</small>':badge(c.status||'attempted')}</div>
    ${checkEvidence(c,next)}
    ${c.batch?`<p class="smallmeta">本次尝试 · 第 ${num(c.batch)} 批实测　${c.carried_from?'检查来自'+e(c.carried_from)+(c.exit_code!=null?'，本批已重新执行':''):'本批提出'}</p>`:''}
    ${checkTime(c)}
    ${pairedResult(c)}
    ${checkPictures(r)}
    ${checkNote(c)?`<div class="warningbox">${e(checkNote(c))}</div>`:''}
    ${c.shared_predecessors?`<div class="warningbox"><b>请核对开始时应有哪些数据</b><p>本场景单独运行，启动前复制了本批工作区。此前 ${num(c.shared_predecessors)} 项共享检查留下的文件也会带入。若要验证首次启动，可以由执行者按当前提交原样复测。</p></div>`:''}
    ${c.workspace_note?`<div class="warningbox"><b>请核对前后两次是否使用同一份数据</b><p>${e(c.workspace_note)}</p></div>`:
      c.workspace_mode==='clean'?'<p class="smallmeta">从当前提交重新验证 · 本场景只读取已提交的初始文件，未带入此前生成的文件。</p>':
      c.workspace_mode==='isolated'?'<p class="smallmeta">本场景使用独立副本，保留构建结果，场景产生的数据不会传到下一项。</p>':
      c.workspace_mode==='linked'?'<p class="smallmeta">连续复测 · 这一组沿用同一份临时文件，服务和浏览器重新启动，其他场景独立运行。</p>':
      c.workspace_mode==='shared'&&c.kind==='browser'?'<p class="smallmeta">沿用本批工作区的文件。浏览器会话重新打开。</p>':''}
    ${browserFacts(r)}${cmd?`<pre>${e(cmd)}</pre>`:''}<p class="smallmeta">${c.exit_code!=null?'退出码 '+e(c.exit_code):''}${c.commit_sha?' · 提交 '+short(c.commit_sha):''}</p>
    ${c.detail?`<pre class="output">${e(c.detail)}</pre>`:''}
    ${(c.files||[]).filter(f=>!c.screenshots?.includes(f.name)).map(f=>fileButton(f.name,r.seq,r.attempt,f.size)).join('')}
    ${block('查看实测记录原文',c,'check'+r.seq)}</article>`;
}
function fileButton(path,seq='',attempt='',size=null){
  return `<button class="filelink" data-action="nodeFile" data-path="${e(path)}" data-seq="${e(seq)}" data-attempt="${e(attempt)}">${i('document',15)}<span>${e(path)}</span><small>${bytes(size)}</small>${i('next',14)}</button>`;
}
function logRow(r,next){
  const c=r.body;
  if(['prompt','reply','human'].includes(r.kind))return eventBlock(r,'journal');
  if(r.kind==='handoff')return `<article class="k-log"><strong>${e(r.task)} · 交接已保存</strong><p>${e(r.body.next)}</p>${b('knowledgeJump','history','查看交接','small',`data-task="${e(r.task)}" data-tab="handoff" data-seq="${r.seq}"`)}</article>`;
  if(r.kind==='check'||r.kind==='manual'&&c.action==='command')return checkCard(r,next);
  const title=kinds[r.kind]||label(r.kind);
  return `<article class="logrow" data-log-seq="${r.seq}"><div class="between"><strong>${e(title)}${c.action?' · '+e(label(c.action)):''}</strong>
    <small>${e(attemptName(r.attempt))} · ${date(r.created,'full')}</small></div>${c.summary||c.text?`<p>${e(c.summary||c.text)}</p>`:''}${block('详细记录',c,'log'+r.seq)}</article>`;
}
function controlBox(t){
  const d=t.detail,h=d.hold;
  if(!editable(t))return empty('history','这是历史记录','可切换到最新一次尝试或从交付版本发起迭代。',jobLink('versions','版本与迭代','branch'));
  const status=held(t)?'已由本窗口接管':h?.mine?'正在等待当前调用停稳':h?'其他窗口正在接管该任务':'将这个节点交给你处理';
  const detail=held(t)?'可以直接编辑项目文件、执行命令，交还时附上说明，Agent 会继续检查改动。':
   h?.mine?'无需关闭工作台。当前调用结束后将保留已有改动，你也可以只停止本次调用。':
   h?'若原接管窗口已经关闭，可在停稳后将任务转到这里。':
   '接管后停止为这个节点派发新工作，其他独立分支仍可推进。已完成的下游节点会保留记录，之后重新验证。';
  let action='';
  if(!h||!h.mine&&h.state==='held')action=b('takeover','user',h?'转到本窗口':'接管此节点','primary');
  if(h?.mine&&h.stop_token)action=b('stopCall','pause','停止本次调用');
  if(held(t)&&d.workspace)action=b('taskTab','folder','打开文件','primary','data-tab="files"');
  return `<div class="stack"><div class="takeintro"><div class="symbol">${i('user')}</div><div><h3>${status}</h3><p>${detail}</p></div>${action}</div>
    ${held(t)&&d.workspace?`<form data-form="terminal" class="operator"><div class="between"><b>项目终端</b><small>在当前任务分支执行，支持参数数组</small></div>
      <span class="smallmeta">${e(d.workspace)}</span>
      <div class="row"><input name="command" required spellcheck="false" autocomplete="off" placeholder='例如　python -m unittest　或　["node","app.js"]'>
        <button type="submit" class="btn">${i('play',15)} 执行</button></div>
      <div id="termresult"></div></form>`:''}
    ${held(t)?`<form data-form="handBack" class="operator">
        <label><b>给 Agent 的交接说明</b><textarea name="text" rows="3" placeholder="修复了什么，接下来优先复验哪些功能…"></textarea></label>
        <div class="between"><small>保留当前分支，对受影响的结果重新验收。</small><button class="btn primary" type="submit">${i('send',16)} 交还并复验</button></div></form>`:''}
    <div><h4>操作历史</h4>${actionRows(d.actions)||'<p class="hint">当前没有人工操作。</p>'}</div></div>`;
}
function receiptState(a,d){
  if(a.state==='queued'){
    if(!a.prompt_seq)return '已排队，等待下一次处理';
    return d?.task.state==='running'&&d.task.attempts.at(-1)?.id===a.prompt_attempt?
      '已写入提示词，等待 Agent 回复':'已写入提示词，等待继续';
  }
  if(a.state==='attempted'&&d?.task.state==='done')return '已回复，节点在后续复验中通过';
  return ({superseded:'已由后续操作替代',applied:'已收到回复，等待节点复验',verified:'本次节点复验通过',attempted:'已回复，本次节点未通过'})[a.state]||label(a.state);
}
function actionRows(rows,d){
  return rows.slice().reverse().map(a=>`<div class="qa"><div class="between"><b>${e(a.actor)} · ${e(label(a.intent))}</b><small>${e(d?receiptState(a,d):label(a.state))} · ${date(a.created,'full')}</small></div><p class="prewrap">${e(a.payload.text)}</p>
    ${S.measurement?.(a)||''}
    ${d&&a.prompt_seq?`<div class="row"><small>${date(a.prompt_time,'time')} · ${e(attemptName(a.prompt_attempt))}${a.matched_text?' · 旧记录按原文匹配':''}</small>
    ${b('instructionPrompt','next','查看这次提示词','quiet small',`data-seq="${a.prompt_seq}" data-attempt="${e(a.prompt_attempt)}"`)}</div>`:''}</div>`).join('');
}
function receipts(actions,d){
  if(!actions?.length)return '';
  const latest=actions.at(-1);
  return `<details class="qa sentnotes" data-fold="instructions"><summary>
    <span>给节点的要求与处理状态 · ${actions.length}</span><strong aria-live="polite">${e(receiptState(latest,d))}</strong>
    </summary>${actionRows(actions,d)}</details>`;
}
A.instructionPrompt=async el=>{
  let t=s.inspector;
  const {seq,attempt}=el.dataset;
  if(t.step||t.attempt&&t.attempt!==attempt){
    rememberDraft(t);
    await showTask(t.id,'chat',attempt,null,null,t.drafts);
    t=s.inspector;
  }
  while(active(t)&&t.older&&t.logs[0]?.seq>+seq&&!t.loading)await readTask(t,null,true,true);
  if(!active(t))return;
  const prompt=document.getElementById('journal'+seq);
  if(!prompt)return toast('正在刷新记录，请稍后再试。');
  for(let parent=prompt.parentElement;parent;parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;
  prompt.closest('article').scrollIntoView({block:'start'});
};
function chatFoot(t){
  if(!editable(t))return `<div class="diafoot"><span class="grow muted">已留存本次对话，可在项目的下一轮继续。</span>${jobLink('versions','版本与迭代','branch')}</div>`;
  const done=t.detail.task.state==='done', request=S.pendingChoice?.(t.id);
  return `<form data-form="nodeChat" id="agentform">
    <textarea name="text" rows="2" required placeholder="向节点提问，主理人整理后交给节点回答…" aria-label="给任务 Agent 的消息"></textarea>
    <div class="between"><div class="row"><select name="intent" aria-label="消息用途">${request?'<option value="discussion">前往产品讨论</option>':''}${t.detail.workspace?'<option value="question">只读提问</option>':''}
      ${done?'':'<option value="note">补充要求</option>'}<option value="steward">交给主理人</option><option value="repair">定向修复</option></select><small id="chathint"></small></div>
      <button class="btn primary" type="submit">${i('send',16)} 发送</button></div></form>`;
}
function drawFoot(t,reset){
  const foot=$('#nodefoot'),active=editable(t);
  const sign=[active,t.tab,t.detail.task.state,t.detail.hold?.state,!!t.detail.workspace,S.pendingChoice?.(t.id)?.uid].join(',');
  if(!reset&&foot.dataset.sign===sign)return;
  const old=$('textarea',foot)?.value,previous=$('select',foot)?.value;
  foot.dataset.sign=sign;
  foot.innerHTML=t.tab==='chat'?chatFoot(t):t.tab==='detail'?`<div class="diafoot">
   ${active?b('editTask','edit','调整任务','small',`data-task="${t.id}"`)+b('rethink','people','技术复议','small',`data-task="${t.id}"`):''}
   <span class="grow"></span>${active?b('taskTab','user','人工接管','','data-tab="control"'):''}
   ${b('taskTab','chat','进入 Agent 对话','','data-tab="chat"')}
   ${active?b('lead','chat','找主理人','primary',`data-task="${e(t.id)}" data-step="${e(t.step||'')}"`):''}</div>`:'';
  const list=$('select',foot);
  if(list){
    const saved=t.drafts[t.step||'all'];
    const draft=reset?saved:{text:old,intent:previous};
    if(draft?.text){
      $('textarea',foot).value=draft.text;
      if([...list.options].some(x=>x.value===draft.intent))list.value=draft.intent;
      else{
        const blank=new Option('请选择用途','','',true);
        blank.disabled=true;list.prepend(blank);list.value='';list.required=true;
      }
    }
    list.onchange=()=>{
      const discussion=list.value==='discussion';
      $('[type=submit]',foot).textContent=discussion?'带到讨论':'发送';
      const heldForDecision=S.pendingChoice?.(t.id)&&['note','repair'].includes(list.value);
      $('#chathint').textContent=heldForDecision?'会登记为执行指令，等产品讨论结束后处理':
      ({discussion:'带着草稿讨论，不会直接发给执行节点',question:'主理人拟问，节点答复。共两次调用，只读，不改任务',steward:'交给主理人核对现场、处理并复验',note:'不打断当前调用。收到后优先处理，保留原验收要求',
      repair:t.detail.task.state==='done'?'会重开这个节点并复验受影响的下游':'保留已有改动，交给 Agent 修复并复验', '':'节点状态有变化，请重新选择发送方式'})[list.value];
    };
    list.onchange();
  }
}
async function renderTab(t,reset,force=false,older=false){
  const body=$('#nodebody');
  const previous=body.scrollTop;
  const expanded=reset?new Map():S.folds(body);
  const lastHeight=body.scrollHeight;
  const opened=$$('details.traceblock[open] pre[id]',body).map(a=>a.id),closed=$$('details.traceblock:not([open]) pre[id]',body).map(a=>a.id);
  const tab=t.tab;
  body.dataset.tab=tab;
  drawFoot(t,reset);
  focusBar(t);
  if(tab==='trace')return S.traceNode(t,body,reset);
  if(tab==='compare')return S.compareTask(t,body,reset);
  if(tab==='split'){
    if(reset)body.innerHTML=`<form data-form="stepList" class="operator"><label><b>把 ${e(t.id)} 拆成几件事</b><p class="hint">每行一项。可写明预期行为和最小测试。继续用当前代码和分支，已有记录保留。${t.detail.task.state==='done'?'发送后将重开此节点并复验受影响的下游。':''}</p>
    <textarea name="steps" required rows="8" placeholder="先验证正常输入，保留精度&#10;异常输入给出可读提示，并验证原数据不变"></textarea></label>
    <div class="row">${b('taskTab','','返回','','data-tab="detail"')}<button class="btn primary" type="submit">交给 Agent 分步推进</button></div></form>`;
    return;
  }
  if(tab==='files'){
    if(reset){
      body.innerHTML='<div class="nodefiles"><div id="filetree"></div><div id="fileview"></div></div>';
      await Promise.all([loadTree(t),t.path?openFile(t,t.path,t.seq,t.fileAttempt):fileWelcome(t)]);
    }else if(!$('#editor')){
      await loadTree(t);
      if(!active(t)||t.tab!=='files'||$('#editor'))return;
      if(!t.path)fileWelcome(t);
      else if(!t.seq&&t.fileRef?.attempt===t.detail.attempt?.id){
        const recent=t.detail.recent_files?.find(x=>x.path===t.path);
        const updated=$('#fileChanged');
        if(updated&&recent)updated.hidden=recent.deleted?!t.file?.exists:recent.updated===t.file?.updated;
      }
    }
    return;
  }
  if(tab==='control'){
    const sign=[editable(t),t.detail.hold?.state,t.detail.hold?.mine,!!t.detail.hold?.stop_token,t.detail.workspace].join('|');
    if(!reset&&body.dataset.sign===sign)return;
    body.dataset.sign=sign;body.innerHTML=controlBox(t);
  }else if(tab==='detail')body.innerHTML=summary(t);
  else{
    let rows=t.logs.filter(r=>tab==='chat'?['reply','prompt','human'].includes(r.kind):tab==='tests'?r.kind==='check'||r.kind==='manual'&&r.body.action==='command':true);
    const chat=tab==='chat';
    const actions=t.detail.actions?.filter(a=>!t.step||a.payload.subtask===t.step);
    const inherited=tab==='tests'&&selected(t)?.evidence_from;
    const link=inherited?.length?`<div class="d-inline">
      <b>共用实测 · 提交 ${short(selected(t).commit)}</b>
      <p>这项与 ${e(inherited.join('、'))} 共用同一提交的 ${selected(t).checks} 项检查，未重复执行。${e(selected(t).summary)}</p>
      ${b('stepTab','shield','查看原始实测','small',`data-tab="tests" data-step="${e(inherited[0])}"`)}
    </div>`:'';
    const lead=chat?`<div class="between chatheader"><small>${t.step?e(t.step):'本节点'} 沟通记录 · ${rows.length} 条 · 新记录在前</small>
      ${b('nodeTools','terminal','工具调用','small')}</div>
      ${receipts(actions,t.detail)}`:link;
    const problems=rows.filter(r=>['blocked','failed','diagnosis','problem','error'].includes(r.kind)||['failed','blocked'].includes(r.body?.status));
    const screens=tab==='tests'?rows.filter(r=>r.body.files?.some(f=>f.name===r.body.browser?.screenshot||r.body.screenshots?.includes(f.name))):[];
    const showScreens=screens.length>0&&t.filter?.[tab]==='screens';
    const showProblems=t.filter?.[tab]==='issues';
    const categories=chat?'':`<div class="recordtypes">
      <button data-action="filterRows" data-kind="all" aria-pressed="${!showProblems&&!showScreens}">全部记录</button>
      <button data-action="filterRows" data-kind="issues" aria-pressed="${showProblems}">${tab==='tests'?'未通过':'问题与诊断'} · ${problems.length}</button>
      ${screens.length?`<button data-action="filterRows" data-kind="screens" aria-pressed="${showScreens}">有截图 · ${screens.length}</button>`:''}
      <small>最新在前${t.older?' · 还有更早记录':''}</small>
      ${b('allProblems','alert','查全部问题','small quiet')}</div>`;
    if(showProblems)rows=problems;
    if(showScreens)rows=screens;
    const history=t.older?b('olderNode','down','加载更早记录','small historypage'):'';
    const followups=chat?null:checkFollowups(t.logs);
    body.innerHTML=lead+categories+`<div class="journalitems">${(chat?S.dialogue(t.logs,'journal',true,expanded):rows.reverse().map(r=>logRow(r,followups.get(r.seq))).join(''))||(link&&!showProblems?'':empty(chat?'chat':tab==='tests'?'shield':'history',showProblems?'当前页未发现异常':chat?'还没有收到提示词':tab==='tests'?'暂无实测记录':'还没有过程记录','节点执行后会自动更新。'))}</div>`+
      history+(t.detail.more?b('reloadNode','down','加载更多','small'):'');
  }
  if(!reset){
    for(const id of opened.concat(closed)){
      const item=document.getElementById(id)?.closest('details');if(item)item.open=opened.includes(id);
    }
    S.restoreFolds(body,expanded);
    if(older)body.scrollTop=previous;
    else body.scrollTop=['chat','log','tests'].includes(tab)?(previous<25?0:previous+body.scrollHeight-lastHeight):previous;
  }else if(tab==='chat')body.scrollTop=0;
}
A.filterRows=el=>{
  const t=s.inspector;
  t.filter={...t.filter,[t.tab]:el.dataset.kind};
  return renderTab(t,true);
};
A.allProblems=()=>prompts({scope:'task',node:s.inspector.id,stream:'issues'});
A.jumpCheck=async el=>{
  const t=s.inspector;
  t.filter={...t.filter,tests:'all'};
  await A.taskTab({dataset:{tab:'tests'}});
  const card=$('#nodebody [data-check-seq="'+el.dataset.seq+'"]');
  if(card){card.scrollIntoView({block:'start'});card.tabIndex=-1;card.focus({preventScroll:true});}
};
A.nodeTools=()=>prompts({node:s.inspector.id,scope:'task',stream:'tools'});
async function intervene(intent,data={},notify){
  const t=s.inspector;
  if(!t||!active(t)||!editable(t))throw new Error('当前任务状态已改变。请刷新后重试。');
  const result=await operate(intent,{...subject(t),...data});
  if(active(t)){
    $('.validation',$('#panel'))?.remove();
    if(notify)toast(notify);
    await refresh();
  }
  return result;
}
A.takeover=()=>intervene('takeover',{replace:s.inspector.detail.hold?.request_id},'已登记接管，请查看当前状态。');
A.stopCall=()=>{const h=s.inspector.detail.hold;return intervene('interrupt',{hold_id:h.request_id,call_token:h.stop_token},'正在停止选中的调用。');};
F.handBack=data=>intervene('return',data,'已交还，后续会重新验证。');
F.nodeChat=async(data,form)=>{
  const value=data.text.trim();if(!value)throw new Error('请输入消息内容。');
  if(data.intent==='discussion'){
    const request=S.pendingChoice?.(s.inspector.id);
    if(!request)throw new Error('讨论已经结束，请确认消息用途。');
    return S.openDiscussion(request.uid,value);
  }
  if(data.intent==='steward'){
    const t=s.inspector;
    await S.askLead(value,false,t.step||t.id);
    if(form.isConnected&&s.inspector===t&&form.elements.text.value===data.text){
      delete t.drafts[t.step||'all'];
      if(S.leadActive())S.openLead({task:t.id,step:t.step});
      else S.toast('主理人已答复，可在项目概览查看。');
    }
    return;
  }
  await intervene(data.intent,{text:value},data.intent==='question'?'已收到节点答复':'已登记，操作状态可在对话中查看。');
  if(form.isConnected&&form.elements.text.value===data.text){
    form.elements.text.value='';
    delete s.inspector.drafts[s.inspector.step||'all'];
  }
  const box=$('#nodebody');if(form.isConnected&&box)box.scrollTop=0;
};
function splitCommand(raw){
  const text=raw.trim();
  if(text.startsWith('[')){
    const args=JSON.parse(text);
    if(!Array.isArray(args)||!args.length||args.some(x=>typeof x!=='string'))throw new Error('命令参数应为字符串数组。');
    return args;
  }
  const result=[];let part='',quote='',pending=false;
  for(const ch of text){
    if(ch===quote)quote='';
    else if(!quote&&['"',"'"].includes(ch)){quote=ch;pending=true;}
    else if(!quote&&/\s/.test(ch)){if(pending)result.push(part);part='';pending=false;}
    else{part+=ch;pending=true;}
  }
  if(quote)throw new Error('引号未闭合。复杂参数可使用 JSON 数组。');
  if(pending)result.push(part);if(!result.length)throw new Error('请先输入命令。');
  return result;
}
F.terminal=async({command},form)=>{
  const result=await intervene('command',{argv:splitCommand(command)});
  if(form.isConnected)$('#termresult').innerHTML=`<div class="between">${badge(result.status)}<small>退出码 ${e(result.exit_code??'—')}</small></div><pre class="output">${e(result.detail)}</pre>`;
};
function fileWelcome(t){
  const pane=$('#fileview');
  pane.innerHTML=empty('folder','选择要查看的文件','这里会显示源码、图片或改动差异。')+
    (t.detail.paths.length?`<div class="recentfiles"><h4>本次改动</h4>${t.detail.paths.map(p=>fileButton(p)).join('')}</div>`:'');
}
async function loadTree(t){
  const dest=$('#filetree');
  if(!dest)return;
  if(!t.detail.workspace){dest.innerHTML='<div class="hint">尚未创建独立分支。</div>';return;}
  const path=t.folder;
  const data=await outcome('tree',{...ref(t),path});
  if(!active(t)||!dest.isConnected||path!==t.folder)return;
  const top=path.split('/').slice(0,-1).join('/');
  const before=dest.scrollTop;
  const html=`<div class="treehead"><div class="between"><b class="truncate" title="${e(path)}">${e(path||'项目根目录')}</b>
    ${held(t)?ib('newFile','add','新建文件'):''}</div>
    ${path?b('openDir','back','上级目录','small quiet',`data-path="${e(top)}"`):''}</div>
    ${data.entries.map(f=>`<button class="treerow ${f.path===t.path&&!t.seq?'selected':''}" data-action="${f.directory?'openDir':'nodeFile'}" title="${e(f.path)}" data-path="${e(f.path)}">
    ${i(f.directory?'folder':'document',16)}<span class="truncate">${e(f.path.split('/').at(-1))}</span><small>${bytes(f.size)}</small></button>`).join('')||'<div class="hint">目录为空</div>'}`;
  if(dest.innerHTML!==html){dest.innerHTML=html;dest.scrollTop=before;}
}
A.openDir=el=>{const t=s.inspector;t.folder=el.dataset.path;return loadTree(t);};
A.nodeFile=async el=>{
  const {path,seq,attempt}=el.dataset,t=s.inspector;
  t.path=path;t.seq=seq;t.fileAttempt=attempt;
  if(!seq)t.folder=path.split('/').slice(0,-1).join('/');
  if(t.tab!=='files')await A.taskTab({dataset:{tab:'files'}});
  else await Promise.all([loadTree(t),openFile(t,path,seq,attempt)]);
};
async function openFile(t,path,seq='',attempt=''){
  const pane=$('#fileview'),ticket=t.fileTicket=key();
  pane.innerHTML='<div class="boot"><span class="spin"></span> 读取中…</div>';
  const dest={...ref(t),path,seq:seq||undefined,attempt:attempt||t.detail.attempt?.id};
  let f;
  try{f=await outcome('file',dest);}
  catch(err){if(pane.isConnected&&ticket===t.fileTicket)pane.innerHTML=empty('document','无法预览',err.message);return;}
  if(!active(t)||!pane.isConnected||ticket!==t.fileTicket)return;
  t.file=f;t.fileRef=dest;
  const same=held(t)&&dest.attempt===t.detail.attempt?.id&&!seq;
  const download=seq?`<a class="btn small" href="${S.scoped('/workspace/outcome')}?${e(params({project:s.job.project_id,run:s.run.id,...dest,view:'download'}))}" download>${i('download',15)}下载</a>`:'';
  let preview=f.image?`<div class="picture"><img src="${e(f.image)}" alt="${e(path)}"></div>`:f.content!=null?S.readText(path,f.content,'filecontent'):empty('box','二进制文件','可从对应的实测记录或交付归档下载。');
  if(!f.exists)preview=empty('document','文件已移除','可以通过改动记录查看原有内容。');
  pane.innerHTML=`<div class="filehead"><div class="between"><h4>${e(path)}</h4><div class="row">
    ${seq&&s.run?.active&&f.exists&&/\.zip$/i.test(path)?b('evidenceFiles','shield','交给节点核验','small',`data-seq="${e(seq)}" data-path="${e(path)}" data-target="${e(dest.task)}"`):''}
    ${download}${f.content!=null&&f.exists?ib('copy','copy','复制所示文本','data-for="filecontent"'):''}
    <button id="fileChanged" data-action="readAgain" class="btn small" hidden>文件有变化，重新读取</button>
    ${ib('readAgain','repeat','重新读取')}
    ${same&&f.editable?b('editFile','edit','编辑','small'):''}</div></div>
    <small>${seq?'实测附件 · ':''}${bytes(f.size)}${f.sha256?'　SHA-256　'+short(f.sha256):''}${f.truncated?'　内容过长，仅显示开头部分':''}</small></div>
    ${f.diff?block('与上游的差异',f.diff,'diff'):''}${preview}`;
}
A.readAgain=()=>{const t=s.inspector;return openFile(t,t.path,t.seq,t.fileAttempt);};
function fileEditor(t,f){
  if(!held(t))throw new Error('请先在本窗口接管。');
  const path=f?f.name:t.folder?t.folder+'/':'';
  $('#fileview').innerHTML=`<form data-form="saveFile" id="editor">
    <input aria-label="项目相对路径" name="path" value="${e(path)}" placeholder="目录/文件名" required ${f?'readonly':''}>
    <textarea name="content" aria-label="文件内容" spellcheck="false">${e(f?.content||'')}</textarea>
    <div class="row">${f?.exists?b('askRemove','minus','移除文件','quiet danger'):''}<span class="grow"></span>${b('cancelEdit','','取消')}<button class="btn primary" type="submit">${i('save',16)} 保存</button></div>
    <div id="confirmRemove" class="warningbox" hidden>将保留备份并移除当前文件。 ${b('removeFile','','确认移除','small danger')}</div>
    </form>`;
  t.edit={expected:f?.sha256||'',attempt:t.detail.attempt.id,original:f};
  $(f?'#editor textarea':'#editor input').focus();
}
A.newFile=()=>fileEditor(s.inspector);
A.editFile=()=>fileEditor(s.inspector,s.inspector.file);
A.cancelEdit=()=>s.inspector.path?A.readAgain():fileWelcome(s.inspector);
A.askRemove=()=>{$('#confirmRemove').hidden=false;};
A.removeFile=()=>writeFile('delete',{path:s.inspector.edit.original.name});
F.saveFile=data=>writeFile('write',data);
async function writeFile(intent,data){
  const t=s.inspector,edit=t.edit;
  if(!held(t)||t.detail.attempt.id!==edit.attempt)throw new Error('接管状态或尝试已变更，请核对。');
  await intervene(intent,{...data,expected:edit.expected},intent==='write'?'文件已保存':'文件已移除，已保留备份');
  if(!active(t)||t.tab!=='files')return;
  t.path=data.path;t.seq='';t.fileAttempt='';t.folder=t.path.split('/').slice(0,-1).join('/');
  await Promise.all([loadTree(t),intent==='write'?A.readAgain():fileWelcome(t)]);
}
function fileSet(n){
  const w=s.working?.run===s.run.id?s.working.nodes[n.id]:null;
  if(w?.attempt===n.attempt&&!w?.pending&&w?.files)
    return {...n,changing:true,files:w.files,fileCount:w.count};
  return {...n,files:n.paths.map(path=>({path})),fileCount:n.paths.length};
}
function fileChip(n,f){
  const p=f.path,meta=f.deleted?'已删除':bytes(f.size);
  return `<button data-action="assetFile" title="${e(p+(meta?' · '+meta:''))}" data-task="${e(n.id)}" data-attempt="${e(n.attempt||'')}" data-path="${e(p)}">
    ${i(f.deleted?'minus':'document',13)}<span class="truncate">${e(p.split('/').at(-1))}</span>${meta?`<small>${e(meta)}</small>`:''}</button>`;
}
function fileSummary(n){
  if(!n.fileCount)return '';
  const first=n.files[0],time=first?.updated?new Date(first.updated).toLocaleTimeString('zh-CN',{hour12:false}):'';
  const status=n.changing?(n.state==='running'?'实时改动':'暂存改动'):n.state==='done'?'已通过复核':'候选改动';
  return `<div class="filemeta ${n.changing?'current':''}"><b>${status} · ${num(n.fileCount)} 个文件</b>
   ${time?`<small>最近写入 ${e(time)}</small>`:''}</div>`;
}
function renderArtifacts(){
  const target=$('#artifactsList'),r=s.run;
  if(!target)return;
  if(!r){target.innerHTML=empty('folder','产物将随开发进度出现','项目确认后，即可打开节点查看分支文件与实测证据。',jobLink('proposal','查看企划与规划','document'));return;}
  const rows=r.nodes.map(fileSet).filter(n=>!s.artFilter||s.artFilter==='tests'&&n.checks||s.artFilter==='files'&&n.fileCount);
  const html=rows.map(n=>`<article class="assetrow">
    <header class="between"><button class="assetname" data-action="node" data-task="${e(n.id)}"><span class="symbol">${e(n.id)}</span><b>${e(n.title)}</b></button>${badge(n.hold?.state||n.state)}</header>
    <div class="assetmeta"><span>${e(label(n.phase))} · ${n.adopted?'采用第 '+n.adopted+' 次成果':n.count?'第 '+n.count+' 次尝试':'等待开始'}</span>${n.commit?`<code>${short(n.commit)}</code>`:''}</div>
    ${n.steps?.total?`<button class="unitjump" data-action="node" data-task="${e(n.id)}"><span>子任务 ${n.steps.checked} / ${n.steps.total}</span><b>${e(n.steps.current?n.steps.current+' · '+n.steps.title:'查看分步进度')} </b>${i('next',14)}</button>`:''}
    ${n.steps?.items?.length?`<div class="unitpills">${n.steps.items.map(x=>`<button data-action="node" data-task="${e(n.id)}" data-step="${e(x.id)}" class="${e(x.state)}" title="${e(x.title)}">${e(x.id)}</button>`).join('')}</div>`:''}
    <p>${e(smallText((n.phase==='verification'&&measured(n))||(n.state==='running'&&S.activity(n))||n.summary||S.activity(n)||n.completion_condition))}</p>
    <div class="assetbody">${fileSummary(n)}<div class="assettags">${n.files.slice(0,5).map(f=>fileChip(n,f)).join('')}
      ${n.fileCount>5?b('node','','另有 '+num(n.fileCount-5)+' 个','small',`data-task="${e(n.id)}" data-tab="files"`):''}</div></div>
    <footer class="row">${b('node','folder','分支文件','small',`data-task="${e(n.id)}" data-tab="files"`)}
    ${b('node','shield',n.checks?'最近实测 '+n.passed+' / '+n.checks:'实测记录','small',`data-task="${e(n.id)}" data-tab="tests"`)}
    ${ib('node','chat','进入对话',`data-task="${e(n.id)}" data-tab="chat"`)}</footer></article>`).join('')||empty('search','暂无匹配的产物');
  if(target._last!==html){target.innerHTML=html;target._last=html;}
}
A.assetFile=el=>showTask(el.dataset.task,'files',el.dataset.attempt||null,el.dataset.path);
A.assetFilter=el=>{s.artFilter=el.dataset.filter;$$('[data-action=assetFilter]').forEach(x=>x.classList.toggle('active',el===x));renderArtifacts();};
V.artifacts=async signal=>{
  s.artFilter='';s.working=null;
  $('#content').innerHTML=`<div class="page"><div class="pagetitle"><div><h1>产物与测试</h1><p>点开文件看内容和改动。运行中的分支会自动更新，交付版本以验收结果为准。</p></div>
   <div id="assetJump"></div></div>
   <nav class="seg assetnav">${[['','全部节点'],['files','有文件改动'],['tests','有实测记录']].map(([v,title])=>b('assetFilter','',title,'small '+(!v?'active':''),`data-filter="${v}"`)).join('')}</nav>
   <div id="artifactsList"></div></div>`;
  renderArtifacts();
  await S.refreshArtifacts(signal);
};
S.refreshArtifacts=async signal=>{
  const run=s.run,target=$('#assetJump');
  if(!target)return;
  const hasRelease=!!run?.releases?.length;
  if(target._hasRelease!==hasRelease){
    target.innerHTML=hasRelease?jobLink('versions','下载交付','download','btn primary'):jobLink('graph','查看画布','graph');
    target._hasRelease=hasRelease;
  }
  const live=run?.nodes.some(n=>n.attempt&&['running','paused','failed','blocked'].includes(n.state));
  const data=live?await outcome('working',{},signal):null;
  if(signal?.aborted||!target.isConnected||run!==s.run)return;
  s.working=data;
  renderArtifacts();
};
Object.assign(S,{bytes,block});
})(Studio);
