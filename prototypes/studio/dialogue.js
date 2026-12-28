/* Journal rows are immutable. Group related events for reading, preserving each original payload. */
'use strict';
((S)=>{
const {esc:e,icon:i,label,num,date,pretty,markdown,button:b,ib}=S;
const known={
  implement:'开始实现',repair:'修复问题',rebrief:'主理人调整简报',check_scope:'主理人选择复测',review:'独立复核',diagnosis:'主理人诊断',clarify_review:'核实复核结论',
  steward_chat:'主理人答疑',question:'只读提问',source_review:'检查交付范围',plan:'拆分任务',verify:'验收'
};
const clean=x=>typeof x==='string'?x.trim():'';
const clip=(value,n=130)=>{
  const v=clean(value).replace(/\s+/g,' ');
  return v.length>n?v.slice(0,n)+'…':v;
};
const one=list=>list.map(clean).find(Boolean)||'';
const attemptName=id=>{
  const match=/\.(\d+)$/.exec(id||'');
  return match?'第 '+Number(match[1])+' 次尝试':String(id||'');
};
const raw=row=>pretty(row.body?.text??row.body);
function decode(s){
  if(typeof s!=='string'||!s.trim())return null;
  try{const v=JSON.parse(s);return v&&typeof v==='object'?v:null;}catch{return null;}
}
function promptInfo(text,meta={}){
  const packet=text.split('\n').findLast(line=>line.trimStart().startsWith('{')&&line.trimEnd().endsWith('}'));
  const p=decode(text)||decode(packet)||{};
  const step=p.current_subtask||p.subtask?.id||'';
  const unit=Array.isArray(p.subtasks)?p.subtasks.find(st=>st?.id===step):null;
  const action=meta.action||p.action||'';
  const forwarded=action==='question'&&meta.role==='node'&&meta.forwarded_by;
  const title=forwarded?clean(text):one([meta.question,p.question,p.message,unit?.title,p.subtask?.title,p.task?.title,p.title,p.goal,p.requirement,p.confirmed?.goal]);
  const advice=meta.selection?.assignment?.repair;
  const note=one([Array.isArray(p.instructions)?p.instructions.at(-1):null,advice?.text,advice?.issue?.observation,p.incident?.problem,p.incident?.observation,p.feedback?.message,p.feedback?.problem,p.error,p.recent?.at?.(-1)?.problem]);
  const task=one([unit?.acceptance,p.subtask?.acceptance,p.task?.completion_condition,p.task?.goal,p.task?.description,p.task?.objective]);
  const depends=Array.isArray(p.task?.depends_on)?p.task.depends_on.filter(x=>typeof x==='string'):[];
  const head=clean(text.split('\n',1)[0]);
  return {action,step,title,depends,task,note,lead:head.startsWith('{')?'':head,p};
}
function requestInfo(row){
  const info=promptInfo(raw(row),row.body);
  info.title ||= S.state.run?.nodes?.find(n=>n.id===row.node)?.title||'';
  return info;
}
function promptSize(data){
  const full=data.full_chars,sent=data.inline_chars;
  if(!Number.isSafeInteger(sent)||sent<0)return '';
  const basis=Number.isSafeInteger(full)&&full>0;
  const ratio=basis&&full>sent?Math.min(99.9,Math.round((1-sent/full)*1000)/10):0;
  return '<div class="prompt-size"><span>实际发送 <b>'+num(sent)+'</b> 字符</span>'+
    (basis&&full!==sent?'<span>材料全展开约 '+num(full)+' 字符</span>':'')+
    (ratio?'<strong>减少 '+ratio.toFixed(1)+'%</strong>':'')+
    '<small>不含后续查阅，字符数不等于 Token 数。</small></div>';
}
function promptNotes(info,id){
  const p=info.p||{}, rows=[];
  const add=(name,line)=>{if(clean(line))rows.push('<div><dt>'+e(name)+'</dt><dd>'+e(line)+'</dd></div>');};
  const array=key=>Array.isArray(key)?key:[];
  const checks=array(p.checks).length?array(p.checks):array(p.checks?.summary);
  const findings=array(p.prior_returns?.examples);
  const history=p.prior_returns;
  const decisions=array(p.confirmed?.decisions);
  const related=array(p.task?.decision_ids);
  const lines=(items,fn)=>items.map(fn).filter(Boolean).join('\n');
  add('工作目标',one([p.goal,p.task?.completion_condition,info.task,info.title]));
  add('当前进展',one([p.summary,p.last_summary,p.handoff?.summary]));
  const art=p.design_context;
  if(Number.isSafeInteger(art?.expected_images)){
    const main=art.primary_number?'主稿 #'+art.primary_number+'　':'';
    add('参考图交接',main+'本次工作区已备妥 '+num(art.ready_images)+' / '+num(art.expected_images)+' 张。实际看图情况以工具记录为准。');
    add('辅助视图',lines(array(art.supporting_views),v=>v?.number?'#'+v.number+'　'+one([v.use,v.title]):''));
  }
  add('参考图待核对',array(art?.reference_issues).join('\n'));
  add('主理人转述的意见，供独立复核',one([p.steward_context]));
  add('其他分支的实测',lines(array(p.peer_work),r=>{
    if(!r?.step||!r.checked_commit)return '';
    const where=array(r.files).filter(f=>typeof f==='string').join('、');
    const changed=r.candidate&&r.candidate!==r.checked_commit?'，后续已有新版本':'';
    return r.step+'　'+clip(r.title,88)+'　'+r.checked_commit+' 上通过 '+num(r.checks)+' 项'+changed+
      '。共同修改了 '+where+'。可咨询对方，当前分支仍需复验。';
  }));
  add('需核对的问题',one([p.incident?.problem,p.review_feedback?.problem,p.previous?.at?.(-1)?.problem,p.recent?.at?.(-1)?.problem]));
  if(history?.count)add('此前复核',(history.limited?'至少 ':'')+num(history.count)+' 次退回，以下为历史节选\n'+lines(findings,r=>'#'+r.seq+'　'+clip(r.finding,195)));
  if(p.run_budget)add('当时剩余预算',num(p.run_budget.calls_left)+' 次调用 · '+num(p.run_budget.seconds_left)+' 执行秒，供全项目共用');
  add('任务分解',lines(array(p.subtasks),s=>[s?.id,s?.title,one([s?.acceptance,s?.summary])].filter(Boolean).join('　')));
  add('本次实测',lines(checks,r=>{
    const name=one([r?.preview,r?.command,r?.title,array(r?.argv).join(' '),array(r?.spec?.argv).join(' '),r?.kind]);
    if(!name)return '';
    const state=({passed:'通过',failed:'失败',blocked:'受阻'})[r?.status]||'';
    return (state?state+'　':'')+clip(name,180);
  }));
  if(related.length)add('任务关联决定',related.join('、'));
  const items=related.length?decisions.filter(r=>related.includes(r?.id)):decisions;
  add('关联决定原文',lines(items,r=>[r?.id,r?.scope,one([r?.choice,r])].filter(Boolean).join('　')));
  add('本轮补充',lines(array(p.instructions),v=>one([v,v?.text])));
  add('涉及文件',array(p.paths).filter(v=>typeof v==='string').join('、'));
  if(!rows.length)return '';
  return '<details class="prompt-read" data-fold="'+e(id)+'-read"><summary>按任务阅读<span>目标、依据与进展</span></summary>'+
      '<dl>'+rows.join('')+'</dl><p>以上按原记录整理，全部字段和操作说明可查实发原文。</p></details>';
}
function answerText(text){
  // Some CLIs put the result in a fenced object following a human-readable paragraph.
  const fenced=text.match(/\x60{3}(?:json)?\s*(\{[\s\S]*?\})\s*\x60{3}\s*$/i);
  const pos=text.lastIndexOf('\n{');
  const data=decode(text)||decode(fenced?.[1])||(pos>=0?decode(text.slice(pos+1)):null);
  if(!data)return clean(text);
  const primary=one([data.ask_node,data.summary,data.answer,data.message,data.response,data.conclusion,data.recommendation,
    data.strategy,data.reason,data.analysis,data.result,data.description,data.title,data.content,data.markdown,data.text]);
  const items=['questions','tasks','subtasks','decisions','risks','suggestions','issues','options','steps','plans']
    .map(k=>data[k]).find(v=>Array.isArray(v)&&v.length);
  const rows=(items||[]).slice(0,6).map(v=>one([v,v?.title,v?.question,v?.text,v?.summary,v?.claim])).filter(Boolean);
  const summary=primary||(fenced?text.slice(0,fenced.index).trim():'')||(pos>=0?text.slice(0,pos).trim():'');
  return [summary,...rows.map(v=>'- '+v)].filter(Boolean).join('\n')||'已收到结构化结果，可展开原文。';
}
function trace(title,text,id){
  return `<details class="traceblock" data-fold="${e(id)}"><summary>${e(title)}<span>${num(text.length)} 字</span></summary>
    <div class="textblock">${ib('copy','copy','复制完整内容',`data-for="${e(id)}"`)}<pre id="${e(id)}">${e(text)}</pre></div></details>`;
}
function narrative(value,id){
  const text=clean(value);
  if(!text)return '';
  const preview=text.length>640?text.slice(0,610).replace(/\s+\S*$/,'')+'…':text;
  const rendered=v=>`<div class="markdown compact">${markdown(v,id).html}</div>`;
  if(text.length<=640)return rendered(text);
  const full=text.length>16000?text.slice(0,16000)+'\n\n后续内容请展开原文。':text;
  return `<div class="answerfold"><details data-fold="${id}-more"><summary><span>展开完整解读</span><span>收起长文</span></summary>${rendered(full)}</details>
    <div class="excerpt markdown compact">${markdown(preview,id+'-brief').html}</div></div>`;
}
function eventBlock(row,prefix='trace',info=null){
  const {kind,seq,body:x}=row,id=prefix+seq;
  const send=kind==='prompt',human=kind==='human',reply=kind==='reply',tool=kind==='tool';
  const tag=send?'robot':reply?'response':human?'provided':tool?'tool':'fault';
  const text=raw(row),sources=Object.keys(x?.references||{}).length;
  const call=send?(info||requestInfo(row)):null;
  const action=call?.action||x?.action;
  const brief=x?.selection?.assignment;
  const author=action==='question'&&x?.role==='steward'?(reply?(decode(text)?.ask_node?'主理人拟问':x.handoff_required?'主理人未完成转交':'主理人回复'):'发给主理人'):
    action==='question'&&x?.role==='node'?(reply?'节点回复':'主理人转问节点'):
    send&&brief&&['implement','repair','merge'].includes(action)?
      (brief.repair?.source==='steward'?'主理人修复简报':brief.origin==='task'?'沿用任务原文':'主理人交代给节点'):
    action==='check_scope'?(reply?'主理人的复测选择':'交给主理人核对的检查'):
    action==='rebrief'?(reply?'主理人修复建议':'提交给主理人的现场'):
    send&&action==='review'?'交给独立复核员':row.title||(send?'工作台发出的任务':reply?'Agent 回复':human?'我的补充':label(kind));
  const title=one([row.node,action]);
  const stamp=[known[action]||(title?label(title):''),attemptName(row.attempt),send&&x?.versions?'#'+seq:''].filter(Boolean).join(' · ');
  const focus=call&&[call.title,call.note,call.task||(!call.title?call.lead:'')].filter(Boolean);
  const missing=reply&&action==='question'&&x?.role==='steward'&&x.handoff_required&&!decode(text)?.ask_node;
  const body=missing?'没有收到可转交的提问，节点尚未答复。':send?[...new Set(focus)].filter(v=>v!==call.title||!call.task.startsWith(v)).map(v=>clip(v,220)).join('\n'):reply?answerText(text):tool?'':text;
  const caps=send?'实发原文':reply?'回复原文':tool?'工具输入与输出':human?'原始消息':'详细信息';
  return `<article class="transcript ${tag}"><div class="between"><span class="row">${i(send?'send':human?'user':tool?'terminal':'chip',15)}
    <b>${e(author)}</b><small>${e(stamp)}</small></span><small>${date(row.created||row.stamp,'full')}</small></div>
    ${send?`<p class="brieftext">${e(body||'调用内容可在下方展开。')}</p>`:narrative(body,id+'-md')}
    ${call?.depends.length?`<p class="smallmeta">依赖　${e(call.depends.join('、'))}</p>`:''}
    ${send?promptSize(x||{}):''}
    ${sources?`<p class="smallmeta">可按需查阅 ${sources} 份资料</p>`:''}
    ${send?promptNotes(call,id):''}
    ${send&&x?.versions&&S.actions.knowledgeJump?b('knowledgeJump','panels','查阅本次上下文','flat small',`data-tab="calls" data-task="${e(row.task||'')}" data-seq="${e(seq)}"`):''}
    ${trace(caps,text,id)}</article>`;
}
function startBatch(group,plan){
  // A single Agent turn may recheck the same work. Use the same plan
  // boundary as the issue card, keeping links to the earlier evidence.
  if(group.checks.length){
    const previous=group.previous??={count:0,failed:0,seq:group.firstCheck};
    previous.count+=group.checks.length;
    const failed=group.checks.filter(c=>['failed','blocked'].includes(c.status)).length;
    if(failed)previous.seq=group.firstCheck;
    previous.failed+=failed;
  }
  group.plan=plan;
  group.checks=[];
  group.firstCheck=null;
  group.yielded='';
  group.problem='';
}
function collect(rows){
  const turns=[],pending=new Map(),executing=new Map();
  for(const row of rows){
    const {body:x,kind,attempt}=row;
    const key=[row.node,attempt].join('/'),call=key+'/'+(x?.action||'');
    const start=()=>{
      const group={row,parts:[row],info:kind==='prompt'?requestInfo(row):{},checks:[],files:[]};
      turns.push(group);
      return group;
    };
    if(kind==='prompt'){
      const group=start();
      pending.set(call,group);
      if(['implement','repair','integrate','verify'].includes(group.info.action))executing.set(key,group);
      // A saved candidate can resume with no new writer prompt in this attempt.
      if(group.info.action==='check_scope'&&!executing.has(key))executing.set(key,group);
    }else if(kind==='human'){
      start();
    }else if(kind==='reply'||kind==='error'){
      const group=pending.get(call);
      if(group){group.parts.push(row);pending.delete(call);}
      else start();
    }else{
      const group=executing.get(key);
      if(!group)continue;
      if(kind==='check'){
        if(!group.firstCheck||['failed','blocked'].includes(x.status))group.firstCheck=row.seq;
        group.checks.push(x);
      }
      if(kind==='check_plan')startBatch(group,x);
      if(kind==='test_change'&&x.reason)(group.revisions??=[]).push(row);
      if(kind==='check_stage'&&group.plan)group.plan={...group.plan,summary:x.summary,stage:'remaining'};
      if(kind==='instructions_pending')group.yielded=x.summary;
      if(kind==='change'||kind==='subtask_result'){
        if(Array.isArray(x.files))group.files=x.files;
        group.sha=x.commit;
        if(kind==='change')group.report=x.summary;
        if(kind==='subtask_result')group.step=true;
      }
      if(['failed','blocked','problem','diagnosis'].includes(kind))group.problem=one([x.reason,x.problem,x.summary,group.problem]);
    }
  }
  return turns.reverse();
}
function acceptanceInfo(plan,failed,complete){
  if(!plan)return '';
  const parts=[];
  const scope=plan.steward_selection;
  if(scope){
    parts.push(`本批必要检查 ${num(scope.fixed)} 项，主理人另选 ${num(scope.selected?.length||0)} 项，历史留档 ${num(scope.omitted)} 项`);
    if(scope.reason)parts.push(scope.reason);
  }
  if(plan.order_reason)parts.push(plan.order_reason);
  if(plan.focused){
    const stage=failed?.acceptance_stage||plan.stage;
    const state=complete?'已测完':failed?(stage==='remaining'?'后续验收未通过':'修复复测未通过')
      :stage==='remaining'?'正在继续验收':'先验证修复';
    parts.push(`复测 ${num(plan.focused)} 项，再验收 ${num(plan.remaining)} 项 · ${state}`);
  }
  if(Array.isArray(plan.merged_deadlines)){
    const saved=plan.merged_deadlines.reduce((n,d)=>n+Math.max(0,(d?.original?.length||1)-1),0);
    if(saved)parts.push(`相同命令按较短时限执行，少跑 ${num(saved)} 次`);
  }
  const chosen=scope?.labels?.length?`<details><summary>查看本批补测项目</summary>${scope.labels.map((label,k)=>
    `<div>#${num(scope.selected[k])} · ${e(label)}${scope.dependencies?.includes(scope.selected[k])?'（必要依赖）':''}</div>`).join('')}</details>`:'';
  return parts.length?`<div><dt>验收安排</dt><dd>${e(parts.join('。'))}${chosen}</dd></div>`:'';
}
function revisionInfo(rows=[]){
  return rows.map(({seq,body:x})=>{
    const names=[x.files,x.entry_inputs].flatMap(v=>Array.isArray(v)?v:[]).filter(v=>typeof v==='string');
    const files=names.map(n=>`<code>${e(n)}</code>`).join('');
    const range=[x.compared_to,x.commit].filter(Boolean).map(v=>e(String(v).slice(0,8))).join(' → ');
    const patch=clean(x.patch)?`<details class="checkdiff" data-fold="verification-${e(seq)}"><summary>查看差异节选 ${range}</summary><pre>${e(x.patch)}</pre></details>`:'';
    return `<div><dt>检查调整</dt><dd>${e(clip(x.reason,240))} ${files}${patch}</dd></div>`;
  }).join('');
}
function readout(group,task){
  const {checks,files,plan,step,sha,problem,previous}=group;
  const passed=checks.filter(c=>c.status==='passed').length;
  const failures=checks.filter(c=>['failed','blocked'].includes(c.status));
  const failed=failures[0];
  const other=checks.length-passed-failures.length;
  const total=Math.max(checks.length,Number(plan?.planned)||0);
  const complete=total&&passed===total;
  const label=total?`${previous?'本批 ':''}${passed} / ${total} 通过`:'';
  const reason=one([failed?.hint,failed?.detail,problem,failed?.failure_stage]);
  const status=reason||failed?'attention':complete?'success':'';
  const work=Array.isArray(files)?files.filter(x=>typeof x==='string'):[];
  const fileList=work.slice(0,3).map(x=>`<code title="${e(x)}">${e(x.split('/').at(-1))}</code>`).join('');
  const changes=sha||work.length?`<div><dt>${step?'本步改动':'分支改动'}</dt><dd>${work.length?'涉及 '+work.length+' 个文件':'没有文件差异'} ${fileList}${work.length>3?' 等':''}${sha?` <small>${e(String(sha).slice(0,8))}</small>`:''}</dd></div>`:'';
  const detail=other?' · '+other+' 项未通过或跳过':'';
  const deferred=plan?.deferred?' · '+num(plan.deferred)+' 项留到交付验收':'';
  const remaining=group.yielded?' · 已转交下一轮':total>checks.length?' · 还有 '+num(total-checks.length)+' 项待测':'';
  const metrics=total?`<div><dt>工作台实测</dt><dd class="${status}"><b>${label}</b>${detail}${remaining}${deferred}
    ${task&&checks.length?b('jumpCheck','next','看实测','quiet small',`data-seq="${group.firstCheck}"`):''}</dd></div>`:'';
  const scope=failed?.shared_predecessors?`<div><dt>初始数据</dt><dd>副本取自本批工作区，前面有 ${num(failed.shared_predecessors)} 项共享检查。请核对是否要从首次启动的状态复测。</dd></div>`:failed?.workspace_note?'<div><dt>排查线索</dt><dd>同一服务前后两次使用了独立副本。若要接续上次操作，请先核对两次读写的数据。</dd></div>':'';
  const issue=reason?`<div><dt>当时问题</dt><dd class="attention">${e(clip(reason,220))}</dd></div>${scope}`:'';
  const history=previous?`<div><dt>早先实测</dt><dd>${num(previous.count)} 项检查${previous.failed?'，'+num(previous.failed)+' 项未通过':''}
    ${task?b('jumpCheck','next',previous.failed?'看早先失败':'看早先实测','quiet small',`data-seq="${previous.seq}"`):''}</dd></div>`:'';
  const schedule=revisionInfo(group.revisions)+acceptanceInfo(plan,failed,complete);
  const html=changes||metrics||issue||history||schedule?`<dl class="receipt">${changes}${metrics}${schedule}${issue}${history}</dl>`:'';
  return {html,label:group.yielded?'先处理新要求':label,status};
}
function round(group,prefix,first,task,expanded){
  const {row,parts,info}=group;
  const x=row.body||{},id=prefix+'-round-'+row.seq;
  const intent=Object.hasOwn(known,info.action)?known[info.action]:row.kind==='human'?'我的补充':row.node?label(row.node):label(info.action||row.kind);
  const steps=Array.isArray(x.subtask_ids)?x.subtask_ids.filter(v=>typeof v==='string').join('、'):clean(info.step);
  // Older masked packets may no longer decode. Prefer the actual work summary
  // over an identical first line from the operating instructions.
  const answer=parts.find(r=>r.kind==='reply');
  const diagnostic=['repair','rebrief'].includes(info.action);
  const excerpt=answer&&(!info.title||diagnostic)?answerText(raw(answer)):'';
  const summary=one([group.report,excerpt.startsWith('{')||excerpt.startsWith('[')?'':excerpt]);
  const heading=one([row.kind==='human'?raw(row):'',diagnostic?summary:'',
    diagnostic?info.note:'',info.title,info.note,summary,info.lead]);
  const sub=[steps,row.attempt?attemptName(row.attempt):'',row.node&&label(row.node)!==intent?label(row.node):''].filter(Boolean);
  const result=readout(group,task);
  const reply=parts.some(r=>r.kind==='reply'),error=parts.some(r=>r.kind==='error');
  const state=result.label||(error?'已中断':reply?'已回复':row.kind==='human'?'已记录':'尚无最终回复');
  const open=expanded.has(id)?expanded.get(id):first;
  return `<details class="conversation" data-fold="${id}" ${open?'open':''}><summary>
      <span class="twist">${i('next',15)}</span><span class="turntitle">
      <span>${sub.map(v=>`<small>${e(v)}</small>`).join('')}<b>${e(intent)}</b></span>
      ${heading?`<span class="turntopic">${e(clip(heading,122))}</span>`:''}</span>
      <span class="turnmeta"><span class="turnstate ${error?'attention':result.status}">${e(state)}</span><small>${date(row.created||row.stamp,'time')}</small></span></summary>
    <div class="turnmain">${result.html}${parts.map(r=>eventBlock(r,prefix,r===row?info:null)).join('')}</div>
  </details>`;
}
function dialogue(rows,prefix,task=false,expanded=new Map()){
  return collect(rows).map((g,n)=>round(g,prefix,n===0,task,expanded)).join('');
}
const folds=parent=>new Map(S.$$('details[data-fold]',parent).map(el=>[el.dataset.fold,el.open]));
function restore(parent,expanded){
  for(const el of S.$$('details[data-fold]',parent))if(expanded.has(el.dataset.fold))el.open=expanded.get(el.dataset.fold);
}
Object.assign(S,{attemptName,eventBlock,dialogue,folds,restoreFolds:restore,promptInfo,promptNotes,promptSize});
})(Studio);
