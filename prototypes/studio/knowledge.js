/* Project-local materials, observed calls, resumable handovers and optional advice. */
'use strict';
((S)=>{
const {$,$$,esc:e,icon:i,button:b,ib,empty,num,state:s,actions:A,forms:F,views:V,get,post,
       date,markdown,colorize,pretty,close,panel,toast,jump,jobLink}=S;
const tabs={docs:['document','项目资料'],calls:['panels','调用上下文'],handoff:['history','交接记录'],lessons:['focus','经验库'],strategy:['sliders','简报策略']};
const verbs={review:'独立复核',repair:'修复问题',rebrief:'主理人调整简报',check_scope:'主理人选择复测',implement:'开发与自测',merge:'合并冲突',diagnosis:'主理人诊断',
  design:'技术复议',question:'只读提问',consultation:'协作讨论',source_review:'核实来源',confirm_review:'确认复核意见'};
function callTitle(c){
  if(c.action==='question'){
    if(c.role==='steward')return c.handoff_required?'主理人拟问':'发给主理人';
    if(c.role==='node')return c.forwarded_by?'主理人转给节点':'发给节点';
  }
  return verbs[c.action]||c.action||'协作讨论';
}
function questionRoute(c){
  if(c.action!=='question')return '';
  const question=simple('你的问题',c.question);
  if(c.role==='node')return question+simple('转交原文',c.prompt);
  if(c.role!=='steward')return '';
  if(c.forwarded_to)return question+simple('转交原文',c.draft);
  if(c.answered_by==='steward')return question+note('这次由主理人直接回答，未转给节点。');
  return question+note('当前还没有转给节点的发送记录。');
}
const events={verified:'提交复核',step:'子任务自测',blocked:'现场已保留',restored:'接续上次进度'};
const states={active:'可推荐',candidate:'待核实',disabled:'已停用',conflict:'做法有分歧',superseded:'版本已替换',stale:'长期未复验'};
const outcome={presented:'已送入提示词',approved:'所在尝试通过',interrupted:'所在尝试中断',recurred:'同一检查再次失败'};
const reasons={literal:'原文匹配',terms:'关键词',related:'上下文关联',concept:'项目同义词'};
const fields={symptom:'遇到的问题',cause:'原因分析',when:'适用条件',action:'处理办法',avoid:'试过的弯路',exception:'不适用的情况',tags:'检索词'};
const sections={guide:'角色与操作说明',design_context:'视觉基准与参考图',repository_index:'项目索引',working_memory:'工作记忆',decision_context:'决定变化',task:'当前任务',implementation_plan:'技术规划',product_proposal:'产品企划',specification:'规格',confirmed:'用户确认',
  blackboard:'协作黑板',recent:'近期进展',previous:'之前的实测',previous_repair:'上一步修复线索',test_revisions:'验证变更',regression:'回归检查',inputs:'上游版本',
  subtasks:'子任务',checks:'实测记录',feedback:'诊断反馈',review_feedback:'上次独立复核意见',instructions:'本轮补充',previous_instructions:'过去的补充',lessons:'经验',recent_tools:'本轮工具记录',
  incident:'失败现场',assignment:'原任务简报',last_summary:'前次进展',goal:'当前目标',changed:'修改文件',change_locations:'修改行段',resolutions:'补充决定',
  priority_checks:'优先复测',evidence:'实测依据',summary:'完成摘要',handoff:'交接',history:'历史处理',initial_agreements:'初始约定',failed_assertion:'失败断言',
  peer_work:'其他分支的实测',steward_context:'主理人转述的意见',prior_returns:'此前复核退回',run_budget:'项目剩余预算',earlier_attempts:'此前做法',available_sources:'可查资料',decision_index:'决定索引'};
const stamp=t=>date(t,'full'),short=x=>String(x||'').slice(0,9);
const pill=(v,cls='')=>`<span class="k-pill ${cls}">${e(v)}</span>`;
const wrap=(t,inner,extra='')=>`<section class="k-section"><div class="k-line"><h3>${e(t)}</h3>${extra}</div>${inner}</section>`;
const code=x=>`<pre class="k-code">${colorize(pretty(x),typeof x==='string'?'':'json')}</pre>`;
const fold=(name,inner)=>`<details class="k-fold"><summary>${e(name)}</summary>${inner}</details>`;
const note=text=>`<div class="k-note">${i('info',16)}<span>${e(text)}</span></div>`;
const simple=(title,text)=>text?`<div class="k-kv"><small>${e(title)}</small><div>${e(text)}</div></div>`:'';
const option=(val,name,current)=>`<option value="${e(val)}" ${val===current?'selected':''}>${e(name)}</option>`;
const ell=(text,n=82)=>{const t=String(text||'').replace(/\s+/g,' ').trim();return t.length>n?t.slice(0,n)+'…':t;};
const group=(icon,text)=>`<span class="k-group">${i(icon,15)} ${e(text)}</span>`;
let m=null, pending=null;
const valid=x=>x&&m===x&&s.page==='knowledge'&&s.jobId===x.job&&s.scope===x.scope;
const canRead=()=>s.run&&s.job?.execution_policy==='outcome-v1';
const titleFor=t=>s.run?.nodes.find(v=>v.id===t)?.title||'';
const toTask=(task,step='')=>s.run?.nodes.some(n=>n.id===task)?b('node','chat','进入 Agent 对话','small',`data-task="${e(task)}" data-tab="chat" data-step="${e(step)}"`):'';
const keyOf=x=>x?.id||x?.seq||x?.source;
const current=()=>m.rows.find(r=>String(keyOf(r))===String(m.id));
function filters(){
  if(m.tab==='lessons'){
    return `<select data-kfilter="status" aria-label="筛选经验">${option('','所有状态',m.status)}${Object.entries(states).map(([k,v])=>option(k,v,m.status)).join('')}${option('shared','仅共享摘要',m.status)}</select>`;
  }
  if(m.tab==='docs')return '';
  return `<select data-kfilter="task" aria-label="筛选任务">${option('','全部任务',m.task)}${(s.run?.nodes||[]).map(n=>option(n.id,n.id+' · '+n.title,m.task)).join('')}</select>`;
}
function shell(){
  const sub=m.tab==='docs'?'在本轮已确认的版本中查找决定、约定与验收依据。':m.tab==='calls'?'从一条提示词追到它的来源、实际查阅记录和经验。':
    m.tab==='strategy'?'查看两版指令和对照记录，为后续轮次选择修复简报。':m.tab==='handoff'?'按提交回看完成的工作，核对中断现场和下一步。':'把有复测依据的处理办法留给后续任务。建议不会改变验收条件。';
  $('#content').innerHTML=`<div id="knowledge">
    <div class="k-head"><div><h1>资料与经验</h1><p>${sub}</p></div>
      <div class="k-head-tools">${canRead()?b('dHistory','people','产品讨论','small'):''}${s.run?pill('编排 v'+(s.run.plan_ref?.version||s.run.plan_version||1)):''}${ib('kRefresh','repeat','刷新当前记录')}</div></div>
    <div class="k-nav">${Object.entries(tabs).map(([key,[ic,title]])=>`<button data-action="kTab" data-tab="${key}" aria-pressed="${m.tab===key}">${i(ic,17)}${title}</button>`).join('')}
      <span id="k-update"></span></div>
    <div id="k-main"><div id="k-sidebar"><div id="k-tools"></div><div id="k-list"></div></div>
    <div id="k-detail" tabindex="-1"><div class="boot"><span class="spin"></span> 正在读取记录…</div></div></div></div>`;
  $('#k-tools').innerHTML=m.tab==='docs'?`<form class="k-search" data-form="kSearch">
      <div>${i('search',16)}<input type="search" name="q" maxlength="512" aria-label="搜索项目资料" placeholder="搜索术语、条款或错误…" value="${e(m.query)}">
      <button type="submit" aria-label="执行搜索">${i('arrow',17)}</button></div>
      <select name="mode" aria-label="匹配方式">${option('hybrid','综合检索 · 含关联表达',m.mode)}${option('literal','只找相同原文',m.mode)}${option('terms','关键词检索',m.mode)}</select></form>`:
      `<div class="k-filters">${filters()}${m.tab==='lessons'?ib('kOptions','sliders','经验库设置'):''}</div>${m.tab==='lessons'?'<input id="k-lesson-keyword" type="search" aria-label="搜索经验" placeholder="搜索问题或做法…">':''}`;
  $('#k-tools').onchange=ev=>{const field=ev.target.dataset.kfilter;if(!field)return;m[field]=ev.target.value;m.id=null;S.activate(null,()=>reload());};
  if($('#k-lesson-keyword'))$('#k-lesson-keyword').oninput=ev=>{m.term=ev.target.value;m.id=null;S.activate(null,()=>listAndOpen());};
}
function emptyPage(){
  $('#k-main').innerHTML=empty('document','等待本轮启动','方案确认并生成编排后，工作台会记录这轮实际采用的资料和调用。',jobLink('proposal','查看企划与规划','document','btn'));
  $('#k-main').classList.add('k-empty');
}
async function select(tab,opt={}){
  const x=m={tab,job:s.jobId,scope:s.scope,run:s.run?.id,task:opt.task||'',id:opt.seq||opt.id||null,
    status:'',term:'',query:'',mode:'hybrid',rows:[],signal:opt.signal||s.controller?.signal,ticket:0,
    anchor:s.run?.latest_journal,serial:0,step:opt.step||''};
  shell();
  if(!canRead()&&(!['lessons','strategy'].includes(tab)||!s.job?.project_id)){emptyPage();return;}
  await reload();
  if(valid(x))$('#k-list .selected')?.scrollIntoView({block:'nearest'});
}
V.knowledge=async signal=>{
  const opt=pending&&pending.job===s.jobId&&pending.scope===s.scope?pending:{};
  pending=null;S.disposeView=()=>{m=null;};
  await select(opt.tab||'docs',{...opt,signal});
};
A.knowledgeJump=el=>{
  const {task,seq,tab,step}=el.dataset;close();
  if(s.page==='knowledge')return select(tab||'calls',{task,seq,step});
  pending={job:s.jobId,scope:s.scope,task,seq,tab,step};jump('knowledge');
};
A.kTab=el=>select(el.dataset.tab);
A.kRefresh=()=>reload();
S.updateKnowledge=async(signal,changed,force)=>{
  if(!valid(m))return;
  if(m.run!==s.run?.id){if(!$('#panel').open)await select(m.tab,{signal});return;}
  if(force&&!$('#panel').open)return reload();
  if(changed&&m.anchor!==s.run?.latest_journal&&$('#k-update'))$('#k-update').innerHTML=b('kRefresh','pulse','有新记录','flat small');
};
function filtered(){
  if(m.tab!=='lessons')return m.rows;
  return m.rows.filter(r=>(!m.status||r.state===m.status||m.status===r.origin)&&
    (!m.term||[r.headline,...Object.values(r.guidance)].join(' ').toLowerCase().includes(m.term.toLowerCase())));
}
async function reload(more=false){
  const x=m;if(!valid(x))return;
  const serial=++x.serial, params={task:x.task,before:more?x.before:null};
  if(x.tab==='strategy'&&s.job?.project_id)return strategies(x,serial);
  if(!canRead()&&x.tab!=='lessons'){emptyPage();return;}
  let rows, data;
  if(x.tab==='docs'){
    data=await get('knowledge',x.query?{query:x.query,mode:x.mode,skip:more?x.before:0}:{},x.signal);
    rows=x.query?data.hits.map(h=>({...h,id:h.source+'-'+h.start})):data.sources;
  }else if(x.tab==='calls'){
    data=await get('contexts',params,x.signal);rows=data.calls;
  }else if(x.tab==='handoff'){
    data=await get('transfers',params,x.signal);rows=data.transfers;
  }else{
    data=await get('lessons',{},x.signal);rows=data.lessons;
  }
  if(!valid(x)||x.serial!==serial)return;
  x.anchor=s.run?.latest_journal;
  if($('#k-update'))$('#k-update').replaceChildren();
  x.before=data.before||data.next_skip||null;
  x.shared=!!data.shared;
  x.rows=more?[...x.rows,...rows]:rows;
  if(!more&&x.tab==='docs'&&!x.query)x.sources=rows;
  if(!more&&x.id&&['calls','handoff'].includes(x.tab)&&!current()){
    const page=await get(x.tab==='calls'?'contexts':'transfers',{...params,before:Number(x.id)+1},x.signal);
    if(!valid(x)||x.serial!==serial)return;
    const match=(page.calls||page.transfers||[]).find(r=>String(r.seq)===String(x.id));
    if(match){x.rows.push(match);x.extra=match.seq;}
  }
  if(more){
    x.rows=x.rows.filter((r,k,a)=>a.findIndex(v=>keyOf(v)===keyOf(r))===k);
    list();return;
  }
  await listAndOpen();
}
F.kSearch=async data=>{m.query=data.q.trim();m.mode=data.mode;m.id=null;await reload();};
A.kClear=()=>select('docs');
A.kMore=()=>reload(true);
A.kPick=el=>show(el.dataset.key);
async function listAndOpen(){
  const rows=filtered();
  if(!rows.length){
    m.id=null;list();
    const text={docs:['没有找到相关段落','可以缩短关键词、改用综合检索或查看完整资料。'],
      calls:['还没有调用快照','新版会在每次节点调用前记录实际材料。旧项目仍可从节点对话查看提示词。'],
      handoff:['还没有交接记录','子任务自测、节点复核或中断后会自动留下交接。'],
      lessons:[m.term||m.status?'没有匹配的经验':'还没有复盘记录','失败后有新的实测和节点复核，工作台会自动整理经验。旧项目可从已有实测中提取线索。']}[m.tab];
    $('#k-detail').innerHTML=empty(tabs[m.tab][0],...text,m.tab==='lessons'?b('kRebuild','history','复盘历史实测','small'):m.tab==='docs'?b('kClear','back','返回资料目录','small'):'');return;
  }
  const item=rows.find(r=>String(keyOf(r))===String(m.id))||rows[0];
  m.id=keyOf(item);list();await show(m.id);
}
function list(){
  const el=$('#k-list'),scroll=el.scrollTop,rows=filtered(),docs=m.tab==='docs';
  el.innerHTML=`<div class="k-index">${docs?(m.query?'匹配段落':'资料目录'):m.tab==='lessons'?'检索结果':'最新在前'} · ${num(rows.length)}${m.before?'+':''}
   ${docs&&m.query?b('kClear','back','目录','flat small'):m.tab==='lessons'?b('kRebuild','repeat','复盘历史','flat small'):''}</div>`+
   rows.map(r=>{
    let icon,head,sub,tag;
    if(docs){
      icon=r.reason?'search':r.source==='workflow'?'graph':r.source==='recent_failures'?'alert':'document';
      head=r.reason?((m.sources||[]).find(v=>v.source===r.source)?.title||r.source):r.title;
      sub=r.reason?ell(r.title||r.text,65):num(r.characters)+' 字符';
      tag=r.reason?reasons[r.reason]:r.version?'v'+r.version:'';
    }else if(m.tab==='calls'){
      icon=r.action==='repair'?'sliders':r.action==='review'?'shield':'send';head=r.task+' · '+callTitle(r);
      sub=[r.steps?.join('、'),date(r.created),r.reads?'请求资料 '+r.reads+' 次':''].filter(Boolean).join(' · ');tag='#'+r.seq;
    }else if(m.tab==='handoff'){
      icon=r.event==='blocked'?'alert':'branch';head=(r.subtask_ids?.join('、')||r.task)+' · '+events[r.event];
      sub=date(r.created,'time')+' · '+ell(r.title,32);tag=r.candidate?short(r.candidate).slice(0,7):'';
    }else{
      icon=r.state==='active'?'ok':r.state==='conflict'?'alert':'history';head=ell(r.headline||r.guidance.symptom,44);
      sub=(r.origin==='shared'?'共享摘要':r.evidence.task+' · '+date(r.tested,'day'))+' · '+ell(r.guidance.when,25);
      tag=states[r.state];
    }
    const id=keyOf(r),chosen=String(m.id)===String(id);
    return `<button class="k-row ${chosen?'selected':''}" type="button" aria-pressed="${chosen}" data-action="kPick" data-key="${e(id)}">
       ${i(icon,16)}<span><span class="k-line"><b>${e(head)}</b>${tag?`<small>${e(tag)}</small>`:''}</span><span class="k-time">${e(sub)}</span></span></button>`;
   }).join('')+(m.before?b('kMore','down','加载更多','quiet k-more'):'');
  el.scrollTop=scroll;
}
async function show(id){
  const x=m;if(!valid(x))return;
  x.id=id;const row=current();if(!row)return;
  const ticket=++x.ticket;
  $$('#k-list [data-key]').forEach(el=>{const match=el.dataset.key===String(id);el.classList.toggle('selected',match);el.setAttribute('aria-pressed',String(match));});
  const area=$('#k-detail');area.setAttribute('aria-busy','true');
  const fresh=()=>valid(x)&&ticket===x.ticket;
  let markup;
  try{
    if(x.tab==='docs')return await source(row.source,row.start||0,null,row);
    if(x.tab==='handoff')markup=handoff(row);
    if(x.tab==='calls'){
      const data=await get('knowledge',{seq:row.seq},x.signal);
      if(!fresh())return;x.call=data;markup=call(row,data);
    }
    if(x.tab==='lessons'){
      const data=row.origin==='private'?await get('lesson',{id:row.id},x.signal):{};
      if(!fresh())return;markup=lesson(row,data);
    }
    if(fresh()){area.innerHTML=markup;area.scrollTop=0;}
  }finally{if(fresh())area.removeAttribute('aria-busy');}
}

const srcButton=(name,offset,label,cls='k-source')=>`<button type="button" data-action="kSource" data-source="${e(name)}" data-offset="${Number(offset)||0}" class="${cls}">${label}</button>`;
A.kSource=el=>source(el.dataset.source,+el.dataset.offset,m.tab==='calls'?m.id:null,current());
A.kBack=()=>show(m.id);
async function source(name,offset=0,seq=null,hit=null){
  const x=m, ticket=++x.ticket, el=$('#k-detail');
  const registry=seq?x.call.sources:x.sources||[];
  const meta=registry.find(v=>v.source===name)||{};
  const data=await get('knowledge',{source:name,start:offset,seq},x.signal);
  if(!valid(x)||ticket!==x.ticket)return;
  const raw=data.text||'';
  let formatted;
  if(['product','technology','requirement','specification'].includes(name))formatted=`<article class="markdown k-paper">${markdown(raw,'k-doc').html}</article>`;
  else{
    try{formatted=code(JSON.parse(raw));}catch{
      const lines=raw.split('\n');
      formatted=`<div class="k-material">${lines.map(line=>{
        if(/^#{1,6}\s/.test(line))return `<h4>${e(line.replace(/^#+\s/,''))}</h4>`;
        try{return code(JSON.parse(line));}catch{return `<p>${e(line)}</p>`;}
      }).join('')}</div>`;
    }
  }
  const back=seq?b('kBack','back','返回调用 #'+seq,'flat small'):'';
  const sourceTitle=meta.title||name;
  const match=!seq&&hit?.reason&&hit.start===offset;
  el.innerHTML=`<div class="k-cap">${back}${group('document',seq?'当时可查的资料':'本轮采用的版本')}
   <div class="k-line"><h2>${e(sourceTitle)}</h2>${meta.version?pill('v'+meta.version):''}</div>
   <div class="k-facts">${num(data.characters)} 字符 ${meta.sha256?`<span title="SHA-256 · ${e(meta.sha256)}">指纹 ${short(meta.sha256)}</span>`:''}</div></div>
   ${match?note(reasons[hit.reason]+(hit.via?.length?' · 关联表达 '+hit.via.join('、'):'')+' · '+ell(hit.text,182)):''}
   <div class="k-reading-tools">
     ${b('kOutline','list','章节定位','small',`data-source="${e(name)}" data-offset="0"`)}
     <span>${num(data.start+1)} – ${num(data.end)} / ${num(data.characters)}</span>
     ${offset?srcButton(name,Math.max(0,offset-12000),'上一段','btn small'):''}
     ${data.next_start?srcButton(name,data.next_start,'下一段','btn small'):''}
   </div><div id="k-outline" hidden></div>${formatted}
   ${data.next_start?srcButton(name,data.next_start,'继续阅读下一段','btn k-more'):''}`;
  if(match&&x.query&&x.mode!=='terms'){
    const parent=$('.k-paper,.k-material,.k-code',el);
    if(parent){
      const walker=document.createTreeWalker(parent,NodeFilter.SHOW_TEXT);
      let node;
      while(node=walker.nextNode()){
        const k=node.data.toLocaleLowerCase().indexOf(x.query.toLocaleLowerCase());
        if(k<0)continue;
        const match=node.splitText(k);match.splitText(Math.min(x.query.length,match.length));
        const marker=document.createElement('mark');marker.textContent=match.data;match.replaceWith(marker);break;
      }
    }
  }
  el.removeAttribute('aria-busy');el.scrollTop=0;
}
A.kOutline=async el=>{
  const x=m, box=$('#k-outline'),name=el.dataset.source,start=+el.dataset.offset;
  if(!start&&!box.hidden){box.hidden=true;return;}
  const data=await get('knowledge',{source:name,mode:'outline',seq:x.tab==='calls'?x.id:null,start},x.signal);
  if(!box?.isConnected||!valid(x))return;
  const html=data.sections.map(p=>srcButton(name,p.start,`<span>${e(ell(p.title||name,44))}</span><small>${p.start}</small>`)).join('')+
   (data.next_start?b('kOutline','down','更多章节','small',`data-source="${e(name)}" data-offset="${data.next_start}"`):'');
  if(start){el.remove();box.insertAdjacentHTML('beforeend',html);}else box.innerHTML=html;
  box.hidden=false;
};

function incidentDetails(issue){
  if(!issue)return '';
  let command='';
  try{
    const spec=JSON.parse(issue.command);
    const argv=Array.isArray(spec)?spec:spec?.argv;
    if(Array.isArray(argv))command=argv.map(x=>/\s/.test(x)?JSON.stringify(x):x).join(' ');
  }catch{}
  const actual=simple('实测节选',issue.observation);
  return simple('当时的问题',issue.problem)+simple('检查命令',command)+simple('该版已通过',issue.passed_commands?.join('、'))+simple('已尝试',issue.tried)+
    (issue.observation?.length>180?fold('查看当时的实测节选',actual):actual);
}
const stageBrief=(st,call,registry)=>{
  const brief=st.assignment, memory=st.memory||[], usage=st.budget, repo=st.repository;
  const evidence=st.decision_context||{},dedup=st.dedup||{};
  let result='',scene='';
  if(call.action==='rebrief'){
    const status={empty:'这次没有返回建议',unavailable:'这次未能取得简报',interrupted:'这次调用已中断',pending:'暂无回复'};
    let packet;
    try{packet=JSON.parse(call.prompt.trim().split('\n').at(-1));}catch{}
    const answer=call.advice;
    result+=wrap('主理人的判断',answer?.text?'<div class="k-brief">'+simple(answer.coordinate?'需要协调的原因':'修复建议',answer.text)+simple('建议补读',answer.read_also?.join('、'))+'</div>':
      note(status[answer?.state]||'没有保存这次回复')+(answer?.reason?fold('查看原因',code(answer.reason)):''),
      pill(answer?.coordinate?'提请项目协调':'仅作建议，仍需复验'));
    scene=wrap('交给主理人的现场',incidentDetails(packet?.incident)+simple('当前目标',packet?.goal)+simple('前次进展',packet?.last_summary));
  }
  if(call.coordination){
    const c=call.coordination;
    const status={queued:'等待执行',applied:'已交给执行者',verified:'该次任务复验通过',attempted:'该次执行未通过',withdrawn:'已撤回'};
    result+=wrap('实际派发的修复',
      simple('交给谁处理',c.target+' · '+(c.role==='steward'?'主理人接手':c.role))+
      simple('处理办法',c.strategy)+simple('从哪个版本继续',c.candidate?.slice(0,12))+
      simple('新增任务',c.new_task)+simple('撤回任务',c.withdrawn)+simple('受影响的节点',c.affected?.join('、'))+
      simple('协作约定',c.agreement),pill(status[call.dispatch_state]||'已派发',call.dispatch_state==='verified'?'yes':''));
  }
  result+=scene;
  if(st.earlier_attempts?.length){
    result+=wrap('这项检查之前怎样试过',st.earlier_attempts.map(m=>simple('版本 '+m.commit,m.tried)+simple('当时仍未通过',m.observed)).join(''));
  }
  if(brief){
    const source={task:'沿用编排任务',planner:'主理人编写',steward:'主理人已跟进'};
    const repair=brief.repair,issue=repair?.issue;
    if(repair){
      const explanation={directed:'按主理人已派发的策略继续',budget:'预留执行和复核的额度',empty:'主理人未返回有效简报',unavailable:'本次未取得主理人建议',superseded:'已收到更新的要求',evidence:'沿用实测证据'};
      const jump=repair.seq?b('kCall','next','查看主理人调用 #'+num(repair.seq),'flat small',`data-task="${e(brief.task)}" data-seq="${e(repair.seq)}"`):'';
      result+=wrap('这次为什么要修',
        (repair.text?'<div class="k-brief">'+simple('主理人建议',repair.text)+'</div>':note((explanation[repair.source]||'简报暂不可用')+'，已带上失败现场继续。'))+
        (issue&&!repo?.hints?.length?'<div class="k-hints">'+incidentDetails(issue)+'</div>':incidentDetails(issue))+jump,
        pill(repair.text?(repair.reused?'沿用同一现场的简报':'已按本次失败调整'):'直接交接证据'));
    }
    result+=wrap(repair?'原任务与补充要求':brief.origin==='task'?'本次任务':'主理人简报',
        '<div class="k-brief">'+brief.notes.map(item=>simple(item.origin==='steward'?'最新处理策略':brief.title,item.text)).join('')+'</div>'+
        simple('当前子任务',brief.step_goal)+(brief.resolutions?.length?note('有生效中的用户补充决定，优先核对本次取舍。'):''),
        pill((source[brief.origin]||'任务')+' · '+short(brief.version)));
  }
  const allocation=st.allocation;
  if(allocation?.on_demand?.length){
    const read=allocation.on_demand.map(r=>srcButton('agreements',r.start,e(r.id)+' · '+e(r.scope),'btn flat small')).join('');
    result+=wrap('主理人选给这个分支的决定',
      simple('任务直接涉及',allocation.assigned.join('、'))+simple('全组共用或尚未分配',allocation.shared.join('、'))+
      simple('处理故障时补充',allocation.added?.join('、'))+simple('本次随提示词发送',allocation.inline.join('、'))+
      note('其余决定仍然有效，点开可核对本次调用时的原文。')+'<div class="k-tags">'+read+'</div>',
      pill('按需查阅 '+num(allocation.on_demand.length)+' 条'));
  }
  if(usage){
    const moved=(usage.moved||[]).map(k=>sections[k]||k);
    const detail=[dedup.exact_copies?.length?'相同问答合并 '+num(dedup.exact_copies.length)+' 组':'',
      dedup.reasons_on_demand?.length?num(dedup.reasons_on_demand.length)+' 条决定的理由可按需查阅':'',
      moved.length?'已缩短 '+moved.join('、')+'，原文保留在本次快照':'',
      usage.over?'为保留任务和必要证据，超出目标 '+num(usage.over)+' 字符，仍可继续执行':''].filter(Boolean);
    result+=wrap('上下文分配',`<div class="k-bar"><span>实际 / 目标</span><progress max="${Math.max(usage.target,usage.used)}" value="${usage.used}"></progress><small>${num(usage.used)} / ${num(usage.target)}</small></div>`+
      (detail.length?`<p class="k-muted">${e(detail.join('。'))}。</p>`:''),
      call.access==='lookup'?pill('可按需查阅','yes'):pill('直接附带'));
  }else if(brief&&Number.isFinite(call.inline_chars)){
    result+=wrap('上下文分配',
      simple('随简报发送',num(call.inline_chars)+' 字符，不含后续查阅。')+
      (call.access==='lookup'?simple('可按需查阅',num(registry.length)+' 份资料，实际查阅记录见下方。'):''));
  }
  if(Object.keys(evidence).length){
    const context=(evidence.changes||[]).map(r=>simple(r.earlier+' → '+r.later,r.scope)).join('')+
      simple('本轮修订',evidence.revised?.join('、'))+simple('本轮新增',evidence.added?.join('、'))+
      simple('一并核对',Object.entries(evidence.read_together||{}).map(([id,refs])=>id+' 引用了 '+refs.join('、')).join('。'));
    const links=registry.filter(r=>['agreements','decision_history','resolutions','decision_links'].includes(r.source));
    result+=wrap('决定变化',context+'<div class="k-tags">'+links.map(r=>srcButton(r.source,0,e(r.title),'btn flat small')).join('')+'</div>');
  }
  if(memory.length){
    result+=wrap('此次带入的工作记忆',memory.map(r=>`<div class="k-lesson-link">
      <small>${e(r.layer==='unverified'?'项目线索 · 待核实':'本轮现场')} · ${e(r.task)} · 记录 #${num(r.seq)}${r.occurrences>1?' · 发生 '+num(r.occurrences)+' 次':''}</small>
      <p>${e(r.observation)}</p>${r.tried?.length?simple('已经试过',r.tried.join('、')):''}${simple('仍需核对',r.reason)}</div>`).join(''));
  }
  if(repo?.files){
    const refs=registry.filter(r=>['asset_map','code_map','dependency_map'].includes(r.source));
    result+=wrap('这次用到的代码版本',
      `<div class="k-tags">${pill(num(repo.files)+' 个文件')}${pill(num(repo.references)+' 条可能的引用')}${repo.limited?pill('部分索引','warn'):''}</div>
      <div class="k-tags">${refs.map(r=>srcButton(r.source,0,e(r.title),'btn small')).join('')}</div>
      ${repo.hints?.length?'<div class="k-hints">'+simple('随提示词提供的定位线索',repo.hints.join('\n'))+'</div>':''}
      <p class="k-muted">按该提交的名称和路径匹配，未提交改动不在其中。请对照源码和实测核实。</p>`,
      pill(short(repo.commit)));
  }else if(repo?.unavailable){
    result+=note('这次没有生成源码索引。Agent 仍可直接查看项目，没有索引不代表项目里没有文件。');
  }
  return result;
};
F.kSnapshotSearch=async d=>{
  const x=m, target=$('#k-snapshot-hits'),seq=x.id,q=d.q.trim();
  const ticket=++x.ticket;
  if(!q){target.textContent='';return;}
  const data=await get('knowledge',{query:q,seq,mode:'hybrid'},x.signal);
  if(!valid(x)||ticket!==x.ticket||!target.isConnected)return;
  target.innerHTML=data.hits.length?data.hits.map(hit=>{
    const label=x.call.sources.find(r=>r.source===hit.source)?.title||hit.source;
    return srcButton(hit.source,hit.start,`<b>${e(label)}</b><p>${e(ell(hit.text,135))}</p>`);
  }).join(''):note('当时的资料中没有匹配内容。可缩短关键词再查。');
};

function contextUsage(data){
  const {context,cumulative}=data;
  const peak=context?.peak;
  const pct=peak?.window?(peak.tokens/peak.window*100).toFixed(1):null;
  const observed=pct?'<p><b>单次占用峰值　'+num(peak.tokens)+' / '+num(peak.window)+' Token · '+pct+'%</b></p>'+
    '<progress aria-label="上下文峰值占比" value="'+Number(peak.tokens)+'" max="'+Number(peak.window)+'"></progress>'+
    '<p>最近一次上报 '+num(context.latest.tokens)+' Token · '+(context.compactions?'记录到 '+num(context.compactions)+' 次历史压缩':'未看到历史压缩记录')+'</p>':
    '<p>没有匹配到本次的上下文窗口记录，无法判断占比和压缩情况。</p>';
  const totals=Number.isSafeInteger(cumulative?.input_tokens)?'<p>多次请求累计输入 '+num(cumulative.input_tokens)+
    (Number.isSafeInteger(cumulative.cached_input_tokens)?'，其中缓存 '+num(cumulative.cached_input_tokens):'')+
    (Number.isSafeInteger(cumulative.output_tokens)?'，累计输出 '+num(cumulative.output_tokens):'')+' Token。</p>':'';
  return observed+totals+'<small>峰值按单次请求上报，包含输入和输出。累计用量会重复计算多次请求中的相同材料。</small>';
}
A.kUsage=async el=>{
  const x=m,seq=current()?.seq,box=el.closest('.k-context-use'),area=box.querySelector('[role=status]');
  if(!seq)return;
  el.disabled=true;area.textContent='核对本次调用的本机记录…';
  try{
    const data=await get('context_usage',{seq},x.signal);
    if(box.isConnected&&valid(x)&&current()?.seq===seq){
      area.innerHTML=contextUsage(data);el.textContent='刷新用量';
    }
  }catch{
    if(box.isConnected)area.textContent='暂时无法读取本机用量。可继续查阅提示词和实测。';
  }finally{el.disabled=false;}
};
function explanation(strategy){
  const how={inline:'已附全文',excerpt_lookup:'节选随附，可查原文',excerpt_only:'仅附节选，无法调取原文',lookup:'可按需查阅',unavailable:'本次未提供'};
  const docs={technology:'技术规划',product:'产品企划',specification:'需求规格'};
  const status=Object.entries(strategy.availability||{}).map(([k,v])=>pill((docs[k]||k)+' · '+(how[v]||v),['unavailable','excerpt_only'].includes(v)?'warn':'')).join('');
  const selected=strategy.brief_strategy;
  if(!status&&!selected)return '';
  return `<section class="k-summary">
    ${selected?`<div class="k-line"><b>简报策略 · ${e(selected.label)}</b>${b('kTab','next','对照与切换','flat small','data-tab="strategy"')}</div>`:''}
    ${status?`<div class="k-tags">${status}</div>`:''}
    ${strategy.passages?.length?'<small>目录和未选段落保存在本次快照中。实际查阅情况见下方记录。</small>':''}
    </section>`;
}
async function strategies(x,serial){
  const data=await get('brief_strategy',{},x.signal);
  if(!valid(x)||x.serial!==serial)return;
  const title=key=>data.strategies.find(v=>v.id===key)?.label||key;
  x.strategy=data;
  const body=$('#k-main'),r=data.report;
  const cards=data.strategies.map((v,n)=>{
    const current=v.id===data.active,selected=v.id===data.selected;
    return `<section class="br-version ${selected?'selected':''}">
      <div class="k-line"><div class="br-id">${n?'B':'A'}</div><div class="k-tags">${current?pill('本轮使用'):''}${selected?pill('后续轮次使用','yes'):''}</div></div>
      <h3>${e(v.label)}</h3><p>${e(v.prompt.split('\n')[1])}</p>
      ${fold('查看完整指令',`<p class="prewrap">${e(v.prompt)}</p><small>版本 ${e(v.id)} · 校验值 ${e(v.sha256.slice(0,12))}</small>`)}
      <div class="br-end">${selected?'<span>'+i('ok',17)+' 已选择</span>':b('briefSelect',n?'next':'back',n?'下轮开始使用':'后续恢复原版','small',`data-strategy="${e(v.id)}"`)}</div>
    </section>`;
  }).join('');
  const metric=(name,key,render)=>`<div class="br-metric"><span>${name}</span>${data.strategies.map(v=>`<b>${e(render(r.arms[v.id][key]))}</b>`).join('')}</div>`;
  const ratio=([n,total])=>total?n+' / '+total:'暂无样本';
  const table=r?`<div class="br-table"><div class="br-metric"><span>错误次数 / 对应样本</span><b>A · 原版</b><b>B · 候选</b></div>
      ${metric('漏掉已知缺陷','missed',ratio)}
      ${metric('误退合格结果','rejected',ratio)}
      ${metric('未实测却判通过','untested_pass',ratio)}
      ${metric('未完成判断','unfinished',String)}</div>
      <p>每版 ${num(r.arms[data.strategies[0].id].count)} 次 · ${num(r.repetitions)} 轮交替执行 · 评估器 ${e(r.evaluator.slice(0,10))} · 样本 ${e(r.dataset.slice(0,10))}</p>`:'';
  const history=data.history.map(h=>`<div class="k-line k-use"><span>${e(title(h.previous))} → ${e(title(h.selected))}</span><small>${date(h.created,'full')}</small></div>`).join('');
  body.classList.add('br-stage');
  body.innerHTML=`<div class="br-area">
    <div class="br-top"><div>${group('history','主理人 · 修复简报')}<h2>遇到故障时，怎样给出下一步建议</h2></div>
      ${pill('仅影响本项目')}</div>
    <p>这里调整主理人整理简报的方式。切换后从下次新建运行开始生效，不改变当前轮次、确认文档或验收要求。</p>
    <div class="br-cards">${cards}</div>
    ${wrap('对照记录',r?note(r.mode==='control'?'离线校验已完成。固定程序核对测试材料与评分流程，未调用模型，无法据此判断哪版更好。':'以下结果只适用于对应模型和这批对照题。')+table:note('没有与这两版指令匹配的对照记录。'))}
    ${history?wrap('本项目选择记录',history):''}</div>`;
}
A.briefSelect=async el=>{
  const x=m;if(!valid(x)||!x.strategy||x.tab!=='strategy')return;
  await post('brief_strategy',{strategy:el.dataset.strategy,revision:x.strategy.revision});
  if(!valid(x))return;
  await reload();
  if(valid(x))toast('已保存，后续新轮次使用这版简报。');
};
function call(row,data){
  const c=data.call, st=c.strategy||{},v=data.versions;
  const title=name=>data.sources.find(r=>r.source===name)?.title||name;
  const listed=Object.entries(st.parts||{}).sort(([,a],[,b])=>b-a).slice(0,6);
  const read=data.call.reads||[];
  const content=read.filter(r=>r.found!==false&&(r.hits?.length||r.end>r.start));
  const misses=read.filter(r=>r.found===false).length;
  const countText='请求 '+num(read.length)+' 次，返回正文 '+num(content.length)+' 次'+(misses?'，未命中 '+num(misses)+' 次':'')+'。目录与章节导航单独记录。';
  const items=read.map(r=>{
    const k=r.source,range=r.end>r.start?'第 '+num(r.start+1)+' 至 '+num(r.end)+' 个字符':'';
    const detail=r.found===false?'没有匹配':range||(r.mode==='outline'?'查看章节':r.mode==='index'?'查看资料目录':r.hits?.length?'返回 '+num(r.hits.length)+' 个相关段落':r.query?'没有匹配':'查看资料');
    const why=[r.query?'查找「'+ell(r.query,40)+'」':'',r.paged?'按页返回':'',detail].filter(Boolean).join(' · ');
    return `<div class="k-lookup"><span>${date(r.at,'time')}</span><div>${k?srcButton(k,r.start,e(title(k)),'btn flat small'):''}${e(why)}
      ${r.hits?.length?`<div class="k-tags">${r.hits.map(h=>srcButton(h.source,h.start,e(title(h.source))+' · '+h.start,'btn small')).join('')}</div>`:''}</div></div>`;
  }).join('');
  const card=(name,value)=>`<div><small>${name}</small><b>${num(value)}</b></div>`;
  const linked=data.sources.map(src=>{
    const direct=content.some(r=>r.source===src.source&&r.end>r.start);
    const hit=content.some(r=>r.hits?.some(h=>h.source===src.source));
    return srcButton(src.source,0,`<div>${i('document',15)}<span>${e(src.title)} ${src.version?'<small>v'+e(String(src.version).length>16?short(src.version):src.version)+'</small>':''}</span></div>
      <small>${direct?'已查阅 · ':hit?'检索命中 · ':''}${num(src.characters)} 字符</small>`);
  }).join('');
  const results=(c.lessons||[]).map(l=>`<div class="k-lesson-link"><b>${e(l.symptom||'经验线索')}</b><p>${e(l.action)}</p>${simple('原因分析',l.cause)}${simple('曾经未奏效',l.avoid||l.previously_failed?.join('、'))}${simple('适用条件',l.when)}${simple('例外',l.exception)}${simple('再次发生',l.caution)}<small>${e(l.reason)}</small>${b('kRecall','next','查看经验','flat small',`data-id="${e(l.id)}"`)}</div>`).join('');
  return `<div class="k-cap">${group('send','调用 #'+row.seq+' · '+stamp(row.created))}
    <div class="k-line"><h2>${e(row.task)} · ${e(callTitle(c))}</h2>${toTask(row.task,row.steps?.[0])}</div>
    <div class="k-facts">${e(titleFor(row.task))} ${c.forwarded_by?pill('主理人拟问 #'+c.forwarded_by):''}${c.forwarded_to?pill('发送记录 #'+c.forwarded_to):''} ${st.focus?pill(st.focus):''} ${v.workflow?pill('编排 v'+v.workflow):''}${v.specification?pill('规格 v'+v.specification):''}</div></div>
    ${questionRoute(c)}
    ${S.promptSize(c)}
    ${explanation(st)}
    <div class="k-metrics">${card('可追溯资料',data.sources.length)}${card('资料请求次数',read.length)}${card('返回正文次数',content.length)}${card('引用经验',c.lessons?.length||0)}</div>
    ${s.library?.desktop?`<section class="k-context-use"><div>${b('kUsage','pulse','查看上下文占用','small')}
      <small>点击后只核对本次调用的 Codex 本机用量，其他执行器请见项目用量。</small></div><div role="status"></div></section>`:''}
    ${st.reason?note(st.reason+(st.aliases?.length?'。同时检索 '+st.aliases.join('、'):'')+'。'):''}
    ${S.promptNotes(S.promptInfo(c.prompt||'',c),'knowledge-'+row.seq)}
    ${stageBrief(st,c,data.sources)}
    ${fold('查看实发原文',code(c.prompt||''))}
    ${results?wrap('本次带入的经验',results):''}
    ${items?wrap('实际查阅',note(countText)+items):note(c.access==='inline'?'这个执行器使用直接附带的材料，未开启按需查阅。':'没有记录到资料工具调用。正文中直接提供的内容不另计查阅。')}
    ${listed.length?wrap('提示词各部分长度',listed.map(([key,len])=>`<div class="k-bar"><span>${e(sections[key]||key)}</span><progress max="${listed[0][1]}" value="${len}"></progress><small>${num(len)} 字符</small></div>`).join('')):''}
    ${c.transfer?fold('交接摘要',code(c.transfer)):''}
    ${wrap('当时的资料快照',`<form class="k-search" data-form="kSnapshotSearch"><div>${i('search',16)}
      <input type="search" name="q" maxlength="512" aria-label="搜索此次调用的快照" placeholder="查当时的代码、资源、决定或错误…">
      <button type="submit" aria-label="在快照中搜索">${i('arrow',17)}</button></div></form>
      <div id="k-snapshot-hits" aria-live="polite"></div><div class="k-sources">${linked}</div>`)}`;
}
function handoff(row){
  const tally=row.checks?.status||{},waiting=row.remaining||[];
  const items=(row.completed||[]).map(r=>`<div class="k-step">${i('ok',16)}<div><b>${e(r.id+' · '+r.title)}</b><p>${e(r.summary)}</p><small>${e(short(r.commit))} · 实测 ${num(r.passed)} / ${num(r.checks)}</small></div></div>`).join('');
  const pending=waiting.map(r=>`<div class="k-step pending">${i('clock',16)}<div>${e(r.id+' · '+r.title)}</div></div>`).join('');
  const failed=(row.open_failures||[]).map(f=>`<p class="k-error">${e(f.problem)}</p>`).join('');
  return `<div class="k-cap">${group('history',events[row.event]+' · '+stamp(row.created))}
   <div class="k-line"><h2>${e(row.task+' · '+row.title)}</h2>${toTask(row.task,row.focus?.id)}</div>
   <div class="k-facts">${pill('候选 '+(short(row.candidate)||'尚未提交'))}${row.restored_from?pill('已接续 '+row.restored_from):''}</div></div>
   ${wrap('继续时先做什么',`<p class="k-next">${e(row.next)}</p>${row.interrupted?note(row.interrupted):''}${failed}`)}
   ${wrap('最近一次实测',`<div class="k-tags">${pill('通过 '+(tally.passed||0),'yes')}${pill('失败 '+(tally.failed||0),tally.failed?'warn':'')}${pill('留到后续 '+(row.checks?.deferred||0))}</div>
    <p>${e(row.summary)}</p><small>${e(row.warning)}</small>`)}
   ${row.tools?.length?wrap('本轮工具记录',note('只描述当时的执行环境。例子在所列版本跑通过，使用前需核对并重新实测。')+
    row.tools.map(t=>simple(t.task+' · '+t.tried,t.hint)+(t.passed||[]).map(v=>simple(v.task+' · '+v.commit,v.command)).join('')).join('')):''}
   ${items||pending?wrap('子任务交接',items+pending):''}
   ${row.focus?wrap('当前验证目标',simple('行为',row.focus.acceptance)+simple('验证',row.focus.tests)):''}
   ${wrap('版本与依赖',simple('起点',row.base)+simple('签出',row.checkout)+simple('候选',row.candidate)+
     row.inputs.map(v=>simple(v.task_id||'上游',v.commit_sha)).join(''))}
   ${row.files.length?fold('文件变化 · '+row.files.length,code(row.files.join('\n'))):''}
   ${row.earlier.length?fold('曾经失败的尝试',row.earlier.map(t=>simple('#'+t.seq,t.issue+' '+t.strategy)).join('')):''}
   ${row.instructions.length?fold('已登记的要求',row.instructions.map(r=>simple(r.step||row.task,r.text)).join('')):''}
   ${row.consultations.length?fold('同伴答复',row.consultations.map(r=>simple(r.target,r.answer)).join('')):''}
   ${fold('完整交接记录',code(row))}`;
}

function lesson(row,data){
  const g=row.guidance,p=row.evidence||{},isShared=row.origin==='shared';
  const active=row.state==='active',stat=row.stats||{},used=Object.values(stat).reduce((sum,n)=>sum+n,0);
  const line=`<div class="k-cap">${group('focus',isShared?'其他项目主动共享的摘要':p.task+' · '+p.run+' · '+stamp(row.tested))}
    <div class="k-line"><h2>${e(row.headline||g.symptom)}</h2>${pill(states[row.state],active?'yes':'warn')}</div>
    <div class="k-facts">${isShared?'不含原项目的对话与文件':`版本 v${row.version} · ${row.published?'已分享脱敏摘要':'仅本项目可见'}`}</div></div>`;
  const advice=`<div class="k-advice"><h3>${i('focus',17)} ${p.trial?'本轮处理记录':'处理办法'}</h3><p>${e(g.action)}</p>${simple('原因分析',g.cause)}${simple('适用条件',g.when)}${simple('避免重复',g.avoid)}${simple('不适用于',g.exception)}${simple('检索词',g.tags)}</div>`+
    (p.failed_methods?.length?wrap('当时仍未通过的做法',p.failed_methods.map(m=>simple('版本 '+m.commit,m.tried)+simple('实测反馈',m.observed)).join('')):'');
  if(isShared)return line+advice+note('只作为排查参考。是否适用需要结合本项目重新验证。')+b('kManage','minus','不再显示这条摘要','small','data-op="dismiss"');
  const notes={candidate:p.note,disabled:'这条经验不会再进入后续提示词。',stale:'距上次复测超过半年，已停止推荐。',
    superseded:'关联成果已被替换，保留原有证据供追溯。',conflict:'同一个问题出现不同做法，已暂停推荐。选用此条会停用同一问题的其他版本。'};
  const canEnable=p.comparable&&!['superseded','stale'].includes(row.state)&&
    (p.basis==='agent'||data.history?.some(v=>v.action==='人工纠正'));
  const actions=`<div class="k-tags">${b('kEdit','edit','纠正经验','small')}
    ${active?b('kManage','pause','停止推荐','small','data-op="disable"'):canEnable?b('kManage','ok','选用此条','small','data-op="choose"'):''}
    ${!active&&row.state!=='disabled'?b('kManage','archive','归档停用','small','data-op="disable"'):''}
    ${row.published?b('kManage','back','撤回共享','small','data-op="unpublish"'):active?b('kPublish','people','撰写共享摘要','small'):''}</div>`;
  const rawChanges=simple('变更说明',p.reason)+simple('曾尝试',p.tried?.join(' · '));
  const proof=data.sources.map(r=>{
    const phase=r.seq===p.failed_seq?(p.trial?'同次对话的调试与改动':'最初失败'):r.seq===p.change_seq?'对应改动':r.seq===p.verified_seq?'独立复核':r.seq===p.passed_seq?'交付候选复测':'首次转为通过';
    const link=r.data.commit||r.data.commit_sha;
    const data=r.seq===p.failed_seq&&p.trial?{...r.data,'调试时遇到的问题':p.trial.problem,
      '失败记录':p.trial.failed,'再次运行通过':p.trial.recovered}:r.data;
    return fold(phase+' · #'+r.seq+' · '+short(link),code(data));
  }).join('');
  const uses=(data.uses||[]).map(r=>`<div class="k-line k-use"><span>${e(r.task)} · ${e(r.reason)}<small>v${e(r.version)} · ${e(outcome[r.outcome])} · ${stamp(r.created)}</small></span>
    ${r.run===s.run?.id?b('kCall','next','调用 #'+r.seq,'flat small',`data-task="${e(r.task)}" data-seq="${r.seq}"`):''}</div>`).join('');
  const current=row.current_stats||{};
  const counterexamples=items=>items.map(v=>`<div class="k-line k-use"><span>${e(v.task)} · ${e(v.problem)}
    <small>v${e(v.version)} · ${e(v.run)} · #${v.seq} · ${short(v.commit)}</small></span>
    ${v.run===s.run?.id?b('node','next','处理经过','flat small',`data-task="${e(v.task)}" data-tab="trace" data-anchor="${v.seq}"`):''}</div>`).join('');
  const examples=counterexamples((data.counterexamples||[]).filter(v=>v.version===row.version));
  const earlier=counterexamples((data.counterexamples||[]).filter(v=>v.version!==row.version));
  return line+(notes[row.state]?note(notes[row.state]):'')+advice+actions+
    (row.headline?fold('当时的问题摘要',`<p>${e(g.symptom)}</p>`):'')+
    (row.published?fold('已共享的脱敏摘要',Object.entries(fields).map(([k,name])=>simple(name,row.published[k])).join('')):'')+
    wrap('依据与复测',(p.note&&notes[row.state]!==p.note?`<p>${e(p.note)}</p>`:'')+
      (rawChanges?fold('变更与尝试原文',rawChanges):'')+proof)+
    (examples?wrap('本版建议后再次发生的反例',examples):'')+
    (earlier?fold('旧版建议后的反例',earlier):'')+
    wrap('后续使用',`<div class="k-tags">${pill('本版引用 '+Object.values(current).reduce((a,n)=>a+n,0))}${pill('本版引用后再失败 '+(current.recurred||0),current.recurred?'warn':'')}${pill('全部版本引用 '+used)}${pill('随后节点通过 '+(stat.approved||0))}${pill('同项再失败 '+(stat.recurred||0))}</div>
      <p class="k-muted">节点通过只能说明后续结果，无法单凭引用次数判断经验是否有效。</p>${uses}`)+
    fold('修改记录',data.history.map(r=>`<div class="k-revision"><b>v${r.version} · ${e(r.action)}</b><small>${stamp(r.created)}</small>${simple('当时做法',r.guidance.action)}</div>`).join(''));
}
A.kCall=el=>select('calls',{task:el.dataset.task,seq:el.dataset.seq});
A.kRecall=async el=>{
  const id=el.dataset.id;
  const data=await get('lessons');
  if(!data.lessons.some(v=>v.id===id))return toast('共享摘要已撤回，仍可查看当时的提示词。');
  return select('lessons',{id});
};
const manage=async(operation,extra={},row=current())=>{
  const x=m;
  const res=await post('lesson',{operation,id:row?.id,version:row?.version,...extra});
  if(!valid(x))return;
  close();
  toast(operation==='rebuild'?(res.added?'新增 '+res.added+' 条记录，请查看适用条件和证据。':'已复盘，没有新的可匹配记录。'):'经验设置已更新。');
  await reload();
};
A.kRebuild=()=>manage('rebuild',{},null);
A.kManage=el=>manage(el.dataset.op);
function edit(publish=false){
  const row=current(),g=publish?{}:row.guidance;
  if(!row||row.origin!=='private')return;
  const tip=publish?'请重新写成可复用的经验。只在同一项目库内，向已开启接收的项目提供这份摘要。请勿包含姓名、密钥、路径、项目名称或内部业务数据。':
   '修正建议不会改动原始实测或项目要求。已共享的摘要会同时撤回。';
  const form=`<form data-form="kEdit" class="k-editor"><div class="diabody">${note(tip)}
    <input type="hidden" name="id" value="${e(row.id)}"><input type="hidden" name="ver" value="${row.version}">
    <input type="hidden" name="purpose" value="${publish?'publish':'edit'}">
    ${Object.entries(fields).map(([k,name])=>`<label>${name}${['symptom','when','action'].includes(k)?'':'（选填）'}
      <textarea rows="${k==='action'?3:1}" name="${k}" maxlength="${k==='tags'?180:440}" ${['symptom','when','action'].includes(k)?'required':''}>${e(g[k])}</textarea></label>`).join('')}
    ${publish?'<label><input type="checkbox" name="sanitized" required> 我已核对并移除敏感信息和项目标识</label>':''}
    </div>${S.foot(publish?'确认共享':'保存纠正')}</form>`;
  panel(publish?'撰写共享摘要':'纠正经验',form,{kind:'editing k-modal',symbol:'edit'});
}
A.kEdit=()=>edit();
A.kPublish=()=>edit(true);
F.kEdit=async({id,ver,purpose,sanitized,...guidance})=>manage(purpose,{guidance,sanitized:sanitized==='on'},{id,version:+ver});
A.kOptions=()=>{
  panel('经验库设置',`<form data-form="kPrefs" class="k-editor"><div class="diabody">
    <label><input name="shared" type="checkbox" ${m.shared?'checked':''}> 接收同一项目库的共享摘要</label>
    <p>原项目的代码、对话、文件和实测不会随摘要共享。开启接收不会对外分享本项目的任何内容。</p>
    ${note('自动整理不额外调用模型。只有与真实失败、后续复测和已复核提交关联的有效建议才参与推荐。记录可随时纠正或停用。')}
    </div>${S.foot('保存设置')}</form>`,{kind:'editing k-modal',symbol:'sliders'});
};
F.kPrefs=async data=>manage('shared',{enabled:data.shared==='on'},null);
})(Studio);
