'use strict';
((S)=>{
const {$,$$,esc:e,icon:i,label,badge,date,button:b,ib,empty,state:s,actions:A,forms:F,views:V,link,projectRoute,jump,markdown,fmt,pretty,key}=S;
const {jobRequest,panel,close,foot,toast,get,post,refresh,operate,outcome,statusLabel,pct,num,duration}=S;
const jobLink=(p,name,icon='',cls='btn')=>link(projectRoute(s.jobId,p),name,icon,cls);
const isSpec=j=>j.gate==='spec'&&!j.clarification&&!j.spec_return?.question;
const lines=x=>e(x).replace(/\n/g,'<br>');
const latest=n=>Array.isArray(n?.activity)?n.activity.at(-1):n?.activity;
S.activity=n=>{
  const a=latest(n);
  return typeof a==='string'?a:a?.label||a?.text||a?.message||'';
};
S.activityTime=n=>latest(n)?.elapsed_seconds??null;
const activeKey=run=>run?.nodes?.filter(n=>n.state==='running').map(n=>n.id+S.activity(n)).join('|');
const stKey=j=>[j.stage,j.phase,j.status,j.run_id,j.decisions_waiting?.length,j.summary?.version,j.confirmation?.version,j.operator_activity?.total,j.resource_usage?.calls,j.events?.length,j.activity_at,j.messages?.at(-1)?.time,j.visual_chat?.token,j.executor_conflict?.token,j.bound_provider,j.source_summary?.seq,j.source_summary?.mode,JSON.stringify(j.settings?.task_models)].join('-');
async function loadWorkspace(signal){
  const j=await S.request('/workspace/steward/'+s.jobId,null,signal);
  if(signal.aborted)return;
  if(s.job?.run_id!==j.run_id){s.runId=null;s.run=null;s.graphState=null;}
  s.job=j;
  if(!s.card){s.title=j.markdown?.split('\n')[0].slice(0,50)||'项目工作空间';}
  const run=s.runId||j.run_id;
  if(!run||j.execution_policy!=='outcome-v1'){s.run=null;s.flow=null;}
  const track=s.page==='atelier'&&j.stage==='confirm'&&j.visual_chat?.step==='selected';
  const data=await Promise.all([
    run&&j.execution_policy==='outcome-v1'?outcome('overview',{},signal):null,
    track?get('documents',{compact:'1'},signal):(s.page==='proposal'||j.gate==='spec'||s.page==='versions'||(s.page==='home'&&j.stage==='confirm'))?get('documents',{},signal):null,
    (run&&s.page==='graph'&&j.execution_policy==='outcome-v1')?get('workflow',{},signal):null,
    j.execution_policy==='outcome-v1'&&s.page!=='usage'?get('meter',{},signal).catch(()=>null):null
  ]);
  if(signal.aborted)return;
  [s.run,s.docs,s.flow,s.meter]=data;
  for(const n of s.run?.nodes||[])if(n.suspended){
    n.state='paused';n.error='';n.issue=null;n.summary='已保留当前分支，继续后从检查点恢复。';
  }
  renderJobHeader();
}
async function updateWorkspace(signal,force){
  const j0=s.job, r0=s.run, d0=s.docs, f0=s.flow;
  if(!j0){await S.routeNow();return;}
  await loadWorkspace(signal);if(signal.aborted)return;
  S.newSources?.(s.job);
  const changed=force||stKey(j0)!==stKey(s.job)||JSON.stringify(j0.confirmation)!==JSON.stringify(s.job.confirmation)||
    activeKey(r0)!==activeKey(s.run)||r0?.revision!==s.run?.revision||r0?.latest_journal!==s.run?.latest_journal||
    JSON.stringify(f0?.reviews)!==JSON.stringify(s.flow?.reviews);
  if(s.page==='home'){if(changed)renderChat(false);updateMeter();await loadLive(signal);}
  const liveChange=d0?.drafting?.kind!==s.docs?.drafting?.kind||d0?.drafting?.content?.length!==s.docs?.drafting?.content?.length;
  if(s.page==='proposal'&&(changed||liveChange||d0?.history?.length!==s.docs?.history?.length))renderDocuments(true);
  if(s.page==='atelier' && (force||j0.stage!==s.job.stage||j0.status!==s.job.status||j0.gate!==s.job.gate||j0.visual_chat?.token!==s.job.visual_chat?.token||j0.visual_chat?.stop!==s.job.visual_chat?.stop||j0.decisions_waiting?.length!==s.job.decisions_waiting?.length))await V.atelier(signal);
  else if(s.page==='atelier')S.updateDesignProgress?.();
  if(s.page==='graph')S.refreshGraph?.(changed);
  if(s.page==='knowledge')await S.updateKnowledge?.(signal,changed,force);
  if(s.page==='usage'&&(changed||s.job.status==='running'))await S.renderUsage(signal,true);
  if(s.page==='artifacts')await S.refreshArtifacts?.(signal);
  if(s.page==='versions'&&changed)V.versions(signal);
  if($('#panel').open&&s.modalId)await S.refreshDrawer?.(signal,force);
  if($('#leadHistory'))S.refreshLead();
}
function usageParts(){
  const rows=Object.values(s.meter||{});
  const total=obj=>Object.values(obj||{}).reduce((n,v)=>n+v,0);
  const tokens=rows.reduce((n,r)=>n+total(r.actual),0);
  const approximate=rows.reduce((n,r)=>n+total(r.estimated),0);
  const credit=rows.filter(r=>r.credits!=null);
  const parts=[];
  if(tokens||rows.some(r=>r.reported_calls))parts.push(['已上报',num(tokens),'Token']);
  if(approximate||rows.some(r=>r.estimated_calls))parts.push(['估算',num(approximate),'Token']);
  if(credit.length)parts.push(['积分',num(credit.reduce((n,r)=>n+r.credits,0)),'']);
  return parts;
}
function usageText(parts=usageParts()){
  return parts.map(([label,value,unit])=>label==='估算'?'未上报部分约 '+value+' Token':
    [label,value,unit].filter(Boolean).join(' ')).join(' · ');
}
function railCost(){
  const parts=usageParts();
  if(!parts.length)return '';
  const detail=usageText(parts);
  return `<a class="railcost" href="#${e(projectRoute(s.jobId,'usage'))}" title="${e(detail)} · 查看用量明细" aria-label="查看项目用量，${e(detail)}">
    ${parts.some(p=>p[2])?'<span class="costlabel">Token 用量</span>':''}
    ${parts.map(([label,value])=>`<span class="costline"><span>${e(label)}</span><b>${e(value)}</b></span>`).join('')}
  </a>`;
}
function updateMeter(){
  const u=s.job.resource_usage,meter=$('#liveCost'),timer=$('#liveTime');
  if(meter){meter.textContent=usageText();meter.hidden=!meter.textContent;}
  if(timer&&u){timer.textContent=duration(u.seconds);timer.title='并发任务分别累计，上限 '+duration(u.max_seconds);}
}
function renderJobHeader(){
  const j=s.job,usage=j.resource_usage;
  const actions=`${badge(j.status,statusLabel(j))}${j.decisions_waiting?.length?b('decisions','people','待讨论 '+j.decisions_waiting.length,'small primary'):''}${s.run?.repair_preview?b('undoRepair','history','撤回改派','small undo-repair'):''}${j.status==='running'?b('pause','pause','暂停','small'):
      j.status==='paused'&&!j.decision_wait&&!j.executor_conflict&&!j.return_visual?b('resume','play','继续','primary small'):''}${ib('jobMenu','more','更多项目操作')}`;
  const top=$('#topactions');if(top.dataset.status!==actions){top.innerHTML=actions;top.dataset.status=actions;}
  const rail=$('#railstatus');
  const markup=`<div class="railprogress">
    <div class="between"><span>第 ${e(j.phase)} 轮</span>${i(j.status==='running'?'pulse':'branch',15)}</div>
    <strong>${j.status==='completed'?'已交付':j.gate==='design'?'设计选择':e(label(j.gate||j.stage))}</strong>
    ${usage?`<progress max="${usage.max_calls}" value="${usage.calls}"></progress><small>${num(usage.calls)} / ${num(usage.max_calls)} 次调用</small>`:''}
    ${railCost()}</div>`;
  if(rail&&rail.dataset.snapshot!==markup){rail.innerHTML=markup;rail.dataset.snapshot=markup;}
  if(window.chrome?.webview)window.chrome.webview.postMessage({action:'status',active:['running','pausing'].includes(j.status)});
}
function runSummary(){
  const nodes=s.run?.nodes||[],done=nodes.filter(n=>n.state==='done').length, active=nodes.filter(n=>n.state==='running');
  return {nodes,done,active};
}
function leadText(){
  const j=s.job;
  if(j.executor_conflict)return '本轮执行器已改变，进度已保存';
  if(j.return_visual)return '还未开工，可以先看美术稿';
  if(j.status==='completed')return '已交付第 '+j.phase+' 轮成果';
  if(j.decisions_waiting?.length)return j.decision_wait?'有产品取舍需要你决定':'独立分支继续执行，有一项取舍待讨论';
  if(j.gate==='boundary')return j.boundary?.topics?.length?'小组整理了几项需要你决定的产品行为':'小组发现一项需要你决定的产品行为';
  if(j.visual_chat?.task)return '主理人正在处理这次视觉讨论';
  if(j.gate==='design'&&j.visual_chat?.reselect)return '当前企划已保留，可以继续比较或返回确认';
  if(j.gate==='design'&&j.visual_chat?.view_plan?.length)return '请核对视图清单，或告诉主理人要怎样调整';
  if(j.gate==='design')return '在同一需求下选择专业技能与视觉方向';
  if(isSpec(j)&&s.docs?.documents?.interface?.preview_pages===0)return '企划、技术规划和视觉说明已就绪，请核对选稿';
  if(isSpec(j)&&s.docs?.documents?.interface)return '企划、技术规划和界面稿已就绪，请试用后一起确认';
  if(isSpec(j))return s.docs?.documents?.product?'两份文档已整理好，请确认产品方案':'产品方案已整理好，请核对后继续';
  if(j.status==='paused')return '进度已保存，可以继续执行';
  if(j.status==='failed')return j.failure?.title||'执行遇到问题，已保留现场';
  const active=runSummary().active;
  return active.length?active.length>1?active.length+' 个任务正在并行处理':active[0].title:j.activity;
}
function budgetOutlook(u){
  const f=s.run?.forecast,prior=s.run?.budget_at_stop?.max_calls;
  if(!f?.remaining||!Number.isFinite(u.max_calls))return '';
  const balance=Math.max(0,u.max_calls-u.calls);
  const range=f.estimates.map(x=>x.node+' 约 '+(x.low===x.high?x.high:x.low+'–'+x.high)+' 次（参考 '+x.samples+' 项）');
  const items=f.delivery.length?'，含 '+f.delivery.length+' 项集成或验收':'';
  return `<div class="ev-outlook">
    <strong>剩余 ${num(balance)} 次调用</strong>
    <span>还有 ${num(f.remaining)} 项${items}</span>
    ${prior&&prior!==u.max_calls?`<span>暂停时上限 ${num(prior)} 次，之后已调整</span>`:''}
    ${range.length?`<details><summary>查看同类任务的用量参考</summary>
      <p>${range.map(e).join('<br>')}</p><small>参考本轮同阶段已完成任务的提示词次数，扣除各项已用次数。实际用量可能更高。</small></details>`:''}
    ${f.unknown.length?`<span>${range.length?num(f.unknown.length)+' 项':''}缺少可比记录，暂时无法估算${range.length?'':'总用量'}</span>`:''}
  </div>`;
}
function operatorSummary(job){
  const data=job.operator_activity;
  if(!data||(!job.run_id&&!data.complete))return '';
  if(!data.complete)return '<p class="meterhint">缺少完整的介入记录，本轮自动执行程度未知。</p>';
  const names={takeover:'接管',write:'写入',delete:'删除',command:'终端操作',return:'交还',note:'补充指令',
    amend:'调整编排',repair:'定向修复',decision:'产品决定',requirements:'需求修改',confirm:'追加确认',
    budget:'预算调整',parallel:'调整并行数',evidence:'补充核验资料',pause:'暂停',resume:'继续',interrupt:'停止调用',provider:'执行器授权',revoke:'撤销授权',
    withdraw_repair:'撤回改派',gates:'确认点调整',location:'位置调整'};
  const lines=Object.entries(data.kinds).map(([key,count])=>`<div class="metricpair"><span>${e(names[key]||key)}</span><span>${count} 次</span></div>`).join('');
  return `<details class="op-ledger" data-fold="operator"><summary>企划确认后 · ${data.total?'人工介入 '+data.total+' 次':'暂无人工介入记录'}</summary>
    ${lines}<small>只统计工作台已受理的操作。浏览记录、只读提问不计入。成品是否合格需另行验收。</small>
    ${data.calls_at_first_measurement!=null?`<small>首次实测时累计 ${data.calls_at_first_measurement} 次调用，含企划。</small>`:''}</details>`;
}
function statusPanel(){
  const j=s.job,{nodes,done,active}=runSummary(),u=j.resource_usage;
  const phases=[['讨论方案',['goal','groups','intake','race','evaluate','merge','discussion','decisions']],
    ['确认企划',['confirm']],['编排任务',['plan','start']],['开发与验收',['develop']],['发布交付',['delivery']]];
  const playing=S.visualDesk.active()||S.visualDesk.busy();
  const prototype=!!(j.interface_revision||s.docs?.documents?.interface);
  const visual=!!j.visual_chat?.visual||['concept','art'].includes(j.settings?.ui_preview);
  const selected=j.visual_chat?.step==='selected';
  const drawing=!selected&&s.docs?.drafting?.kind==='interface';
  if(visual||playing||prototype||drawing||j.settings?.ui_preview==='on'){
    const step=selected&&!j.visual_chat?.total&&j.visual_chat?.view_plan?.length?'视图规划':
      visual||playing||s.docs?.documents?.interface?.preview_pages===0?'美术选稿':'界面预览';
    const title=playing||selected?jobLink('atelier',step,'','phase-open'):prototype?b('readDoc','',step,'phase-open','data-kind="interface"'):step;
    phases.splice(1,0,[title,['visual']]);
  }
  const at=phases.findIndex(p=>p[1].includes((playing||drawing)&&!j.visual_chat?.reselect?'visual':j.stage)),complete=j.status==='completed';
  return `<div class="card pad statuspanel"><div class="between"><h3>项目进度</h3><span class="muted">第 ${e(j.phase)} 轮</span></div>
    <ol class="phases">${phases.map(([name],n)=>`<li class="${complete||n<at?'past':n===at?'now':''}"><span>${complete||n<at?i('check',13):n+1}</span>${name}${!complete&&n===at?`<small>${e(statusLabel(j))}</small>`:''}</li>`).join('')}</ol>
    ${nodes.length?`<div class="between"><b>${done} / ${nodes.length} 项完成</b>${jobLink('graph','查看画布','','btn small flat')}</div><progress max="${nodes.length}" value="${done}"></progress>
    ${active.map(n=>b('node','pulse',n.id+' · '+n.title,'active-task',`data-task="${e(n.id)}" title="${e(n.title)}"`)).join('')}`:''}
    ${u?`<hr><div class="between"><b>资源预算</b>${!['completed','cancelled'].includes(j.status)?b('budget','sliders','调整','small flat'):''}</div>
       ${s.run?.active&&s.run?.max_parallel?`<div class="between"><span>并行任务　${active.length} / ${num(s.run.max_parallel)}</span>${s.run.parallel_limit?b('parallel','sliders','调整并行数','small flat'):''}</div>`:''}
       <div class="metricpair"><span>CLI 调用</span><span>${num(u.calls)} / ${num(u.max_calls)}</span></div>
       <div class="metricpair"><span title="并发任务耗时分别累计">累计执行</span><span id="liveTime" title="并发任务分别累计，上限 ${e(duration(u.max_seconds))}">${e(duration(u.seconds))}</span></div>
       <div id="liveCost" class="meterhint" ${usageText()?'':'hidden'}>${e(usageText())}</div>
        ${budgetOutlook(u)}
       ${jobLink('usage','用量与费用','chart','btn small flat costlink')}${operatorSummary(j)}`:''}</div>
    ${S.sourceCard(j)}
    <div class="card pad"><div class="between"><h3>工作记录</h3>${b('timeline','','全部','flat small')}</div>
    <ul class="updates">${(j.events||[]).slice(-5).reverse().map(x=>`<li><small title="${date(x.time,'full')}">${date(x.time,'time')}</small><span title="${e(x.title)}">${e(x.title)}</span></li>`).join('')||'<li>收到需求后显示活动记录。</li>'}</ul></div>
    <div class="card pad locations"><h3>项目位置</h3>${[['代码',j.target?.repo],['交付',j.delivery?.release_directory||j.target?.path]].map(([name,path])=>path?`<small>${name}</small><code>${e(path)}</code>`:'').join('')||'<p class="hint">开始编排后会显示代码与交付位置。</p>'}</div>`;
}
function existingPreview(j){
  return (j.interface_revision||s.docs?.documents?.interface)?b('readDoc','monitor','试用已有界面','small','data-kind="interface"'):'';
}
function choiceCard(){
  const j=s.job,q=j.boundary,c=j.executor_conflict;
  if(c){
    const current=c.active?[label(c.active),c.model,c.effort].filter(Boolean).join(' · '):'未配置';
    return `<section class="decision"><h3>先核对本轮使用的执行器</h3>
      <p>本轮原来绑定 <b>${e(label(c.bound))}</b>，现在工作台使用 <b>${e(current)}</b>。继续前，请选择使用当前执行器，或在设置里恢复原配置。</p>
      <p>切换只影响本轮，保留已完成的工作。切换本身不会发起调用或开始开发。</p>
      <div class="row wrap">${c.can_bind?b('changeExecutor','terminal','本轮改用 '+label(c.active),'primary'):''}${b('environment','sliders','执行器设置')}${existingPreview(j)}</div></section>`;
  }
  if(j.return_visual)return `<section class="decision"><h3>企划已保留，尚未发布任务</h3>
    <p>补看美术稿会回到选稿阶段，已有企划和技术规划都保留。重新确认之前不会开发。继续编排则按上次确认的方案开工。</p>
    ${j.error?`<p>${e(j.failure?.guidance||j.error)}</p>`:''}
    <div class="row wrap">${b('vaReturn','panels','先补美术预览','primary')}${existingPreview(j)}${b('resume','play','继续编排并开发') }${b('budget','sliders','调整预算','small')}</div></section>`;
  if(j.decisions_waiting?.length)return S.choiceRequests(j);
  if(j.gate==='boundary'&&q){
    if(q.topics?.length)return `<section class="decision">
      <div class="between"><div class="row blue">${i('people')}<b>小组反问 · ${q.topics.length} 项</b></div><small>可以一起回答</small></div>
      <ol class="boundaryList">${q.topics.map(t=>`<li>${e(t.question)}${t.impact?`<small class="questionImpact">${e(t.impact)}</small>`:''}</li>`).join('')}</ol>
      <div class="row wrap">${b('batchAnswer','edit','逐项答复','primary small')}<small>也可以在下方直接说出你的决定。</small></div>
    </section>`;
    return `<section class="decision"><div class="between"><div class="row blue">${i('people')}<b>小组反问</b></div><small>${q.groups?.length?e(q.groups.join('、'))+' 组':'保留已有方案'}</small></div>
      <h3>${e(q.question)}</h3>
      ${q.impact?`<p class="questionImpact"><b>为什么要确认　</b>${e(q.impact)}</p>`:''}
      ${q.options?.length?`<div class="answers">${q.options.map((v,n)=>`<button type="button" data-action="pick" data-n="${n}"><span>${n+1}</span>${e(v)}</button>`).join('')}</div>`:''}
      ${q.recommendation?`<p><b>主理人建议　</b>${e(q.recommendation)}</p>`:''}
      <div class="row wrap">${q.recommendation?b('pick','','按建议填写','small','data-n="recommend"'):''}${b('pick','clock','留到实施时验证','small','data-n="later"')}<small>可直接输入自己的决定。</small></div>
    </section>`;
  }
  if(S.visualDesk.active()||S.visualDesk.busy())return S.visualDesk.home(j);
  if(j.gate==='design')return '<div class="decision"><h3>选择专业技能</h3>'+jobLink('atelier','查看视觉与技能','panels','btn primary')+'</div>';
  if(j.clarification||j.spec_return?.question){
    const q=j.spec_return?.question||j.clarification?.pending?.[0]?.question||'请在下方继续回答。';
    return `<div class="decision"><b>补充产品信息</b><p>${e(q)}</p></div>`;
  }
  if(isSpec(j)){
    return `<div class="decision"><h3>${e(leadText())}</h3><p>确认后会自动拆分任务、开发、自测、合并并从用户入口验收。实施中的技术选择仍可复议。</p>
    ${j.visual_chat?S.visualSelection(j.visual_chat):''}${S.viewSets.adopted(j.visual_chat)}${S.viewSets.approach(j.visual_chat)}<div class="docshortcuts">${docButtons()}</div><div class="row wrap">${jobLink('proposal','阅读并确认','document','btn primary')}${S.visualDesk.inspect(j)}${S.viewSets.fromProposal(j)}</div></div>`;
  }
  if(j.status==='completed')return `<div class="decision success"><h3>${i('ok')} 已完成本轮交付</h3><p>保留交付版本与实测结果，下一轮可从这个版本继续。</p><div class="row wrap">${jobLink('versions','查看交付','box','btn primary')}${b('iterate','branch','开始下一轮')}</div></div>`;
  if(j.status==='failed')return `<div class="decision fault"><h3>${e(j.failure?.title||'已暂停本轮执行')}</h3><p>${e(j.failure?.guidance||j.error)}</p>
    ${j.error&&j.failure?.guidance?`<details><summary>原始错误</summary><pre>${e(j.error)}</pre></details>`:''}
    <div class="row wrap">${s.run?jobLink('graph','查看受阻节点','graph'):''}${b('resume','repeat','从检查点继续','primary')}${b('budget','sliders','调整预算')}</div></div>`;
  if(j.status==='paused'&&s.run?.repair_preview){
    const x=s.run.repair_preview;
    return `<div class="decision"><b>已暂停 · 任务改派给 ${e(x.root)}</b>
      <p>这次改派让 ${x.approved.length} 个已通过的节点重新排队。如果需要处理的问题在 ${e(x.pending.join('、'))}，可以先查看原有成果，撤回这次改派。</p>
      <div class="row wrap">${b('undoRepair','history','查看可恢复的成果','primary')}${b('resume','play','按当前安排继续')}</div></div>`;
  }
  if(j.status==='paused')return `<div class="decision"><b>已暂停</b><p>已完成的节点保留。可以修改依赖或在节点中接管、排查后继续。</p>${b('resume','play','继续执行','primary')}</div>`;
  if(j.status==='gate')return `<div class="decision"><p>当前等待确认　${e(label(j.gate))}</p>${b('resume','check','确认并继续','primary')}</div>`;
  return '';
}
const chatMessage=(m,idx)=>{
  const own=m.role==='user',text=pretty(m.text||'');
  const long=text.length>640||text.split('\n').length>12;
  const brief=text.replace(/^[#>*\s]+/,'').replace(/[\x60*]/g,'').replace(/\s+/g,' ').slice(0,130);
  const inner=`<div class="markdown compact">${markdown(text,'msg-'+idx).html}</div>`;
  const receipt=m.topic==='spec_consult'?'<small class="vs-receipt">仅答复 · 未改企划或出图</small>':'';
  return `<div class="message ${own?'my':''}"><div class="avatar">${own?i('user',17):'<img src="/desktop/mark.svg" width="32" height="32" alt="">'}</div>
    <div><div class="who"><b>${own?'我':e(S.roleLabel(m.role))}</b> <time>${date(m.time,'time')}</time></div>
    <div class="bubble">${long?`<details data-fold="history-${idx}"><summary>${e(brief)}… <small>展开 · ${num(text.length)} 字</small></summary>${inner}</details>`:inner}${receipt}</div></div></div>`;
};
function placeholder(j){
  if(j.decision_wait)return '可先和主理人讨论。点「确认决定」后才会继续执行…';
  if(j.gate==='boundary')return '写下你的决定。还没想好时，输入问题并点「先问主理人」…';
  if(j.clarification||j.spec_return?.question)return '请补充你的决定…';
  if(isSpec(j))return j.settings?.studio?'直接说要补什么、改哪里，或接着上一条讨论。仅提问可点「只咨询」。':'希望方案如何调整？发送后主理人会起草修订版。';
  if(j.status==='completed')return '描述下一轮要增加、调整或移除的功能…';
  if(s.run?.active)return '直接说遇到了什么问题，主理人会定位原因，协调处理并跟进复验…';
  return '向主理人提问或补充要求…';
}
function renderChat(initial){
  const j=s.job,body=$('#thread');if(!body)return;
  const sticky=initial||body.scrollHeight-body.scrollTop-body.clientHeight<64;
  const autoKey=[j.status,j.gate,j.decisions_waiting?.map(v=>v.uid).join(','),j.messages.at(-1)?.time,j.confirmation?.version,j.failure?.title,j.boundary?.id,s.docs?.history?.length,S.followKey(),j.visual_chat?.token,j.visual_chat?.stop,j.executor_conflict?.token,j.bound_provider].join('|');
  const newMessages=body.dataset.key!==autoKey;
  if(newMessages){
    const old=body.scrollTop,opened=S.folds(body);
    body.innerHTML=j.messages.map(chatMessage).join('')+S.followUps()+choiceCard();body.dataset.key=autoKey;
    S.restoreFolds(body,opened);
    if(j.visual_chat)S.visualDesk.mount(body);
    if(!sticky)body.scrollTop=old;
    if(!initial&&!sticky)$('#toLatest').hidden=false;
  }
  const input=$('#compose');input.placeholder=placeholder(j);
  const coordinating=S.leadActive()&&!j.decision_wait;
  const consulting=j.gate==='boundary',ask=$('#leadQuestion');
  ask.hidden=!coordinating&&!consulting;
  ask.textContent=consulting?'先问主理人':'只问情况';
  ask.title=consulting?'只解释选项和影响。保留问题与草稿，不提交决定':'只分析情况，不派发或修改任务';
  $('#chatbox').classList.toggle('coordinating',coordinating||consulting);
  $('#chatbox .keys').textContent=consulting?'Enter 提交答复　Shift + Enter 换行':'Enter 发送　Shift + Enter 换行';
  $('#submitText').textContent=coordinating?'交给主理人':j.decision_wait?'讨论分歧':j.gate==='boundary'?'提交答复':isSpec(j)?'修改方案':j.status==='completed'?'启动迭代':'发送';
  const specChat=isSpec(j)&&j.settings?.studio;
  $('#specChange').hidden=!specChat||!!j.executor_conflict;
  $('#specAsk').hidden=!specChat||!!j.executor_conflict;
  if(specChat){
    ask.hidden=false;ask.textContent='聊设计';ask.title='把这条消息发给主理人，先讨论或生成视觉稿，保留现有企划';
    $('#submitText').textContent='交给主理人';
    $('#chatbox .keys').textContent='Enter 发送　Shift + Enter 换行';
  }
  const visual=S.visualDesk.active(),pending=S.visualDesk.busy();
  if(visual||pending){
    input.placeholder=pending?'可以先写意见，本次处理结束后发送…':'告诉我想看几张、参考哪些方案、保留什么…';
    $('#submitText').textContent=pending?'处理中':'交给主理人';
    ask.hidden=pending;ask.textContent='只讨论';ask.title='只对比或提问，保留选择，不生成新稿';
  }
  input.disabled=!!j.executor_conflict||(j.gate==='design'&&!visual);
  if(j.executor_conflict){input.placeholder='请先在上方核对执行器，原来的进度已保留。';ask.hidden=true;}
  $('#submitText').closest('button').disabled=input.disabled||pending;
  const tracking=$('#statuspanel .op-ledger')?.open;
  $('#statuspanel').innerHTML=statusPanel();
  if(tracking&&$('#statuspanel .op-ledger'))$('#statuspanel .op-ledger').open=true;
  $('#now').innerHTML=`<span class="livemark ${j.status}">${i(j.status==='running'?'pulse':j.status==='completed'?'ok':'info',16)}</span>
    <div><b>${e(leadText())}</b><div id="live" class="muted">${e(j.status==='completed'?'交付包和实测记录已归档，可开始下一轮。':j.gate==='design'?'正在等你选择，可继续讨论，尚未派发新任务。':j.activity)}</div></div>${j.status==='completed'?jobLink('versions','查看交付','box','btn small'):s.run?jobLink('graph','画布','graph','btn small'):j.stage==='confirm'&&s.docs?.drafting?b('readDoc','document','看草稿','small',`data-kind="${e(s.docs.drafting.kind)}"`):jobLink('proposal','查看讨论','people','btn small')}`;
  if(sticky&&newMessages){
    const decision=$('.decision',body);
    body.scrollTop=decision&&decision.offsetHeight>body.clientHeight-16?Math.max(0,decision.offsetTop-10):body.scrollHeight;
    $('#toLatest').hidden=true;
  }
}
async function loadLive(signal){
  const target=$('#live');if(!target||s.job.status!=='running')return;
  const active=runSummary().active;
  if(active.length){
    const text=active.map(n=>{
      const what=S.activity(n)||'正在处理',sec=S.activityTime(n);
      return n.id+'  '+what+(sec>=60?'（'+duration(sec)+' 前）':'');
    });
    target.textContent=text.join('　·　');target.title=target.textContent;
  }else if(leadText()===s.job.activity){
    const draft=s.docs?.drafting;
    const age=Math.max(0,Date.now()/1000-(draft?.started||s.job.activity_at||Date.now()/1000));
    const elapsed=age>=4?' · 已进行 '+duration(age):'';
    const hint=draft?.content?'已写 '+num(draft.content.length)+' 字符，可预览草稿':draft?'等待主理人返回正文':label(s.job.stage);
    target.textContent=label(s.job.bound_provider||s.job.execution_backend)+' · '+hint+elapsed;
    target.title=target.textContent;
  }
}
V.home=()=>{
  const j=s.job;
  $('#content').innerHTML=`<div class="deskgrid">
   <div class="card conversation"><div class="cardhead"><div class="row"><span class="symbol">${i('chat',19)}</span><div><h2>主理人对话</h2><small>${e(label(j.bound_provider||j.execution_backend))} · 第 ${j.phase} 轮</small></div></div>
   <div class="row wrap">${b('issues','alert','问题与异常','small')}${b('prompts','terminal','提示词与日志','small')}${ib('timeline','history','工作记录')}</div></div>
   <div class="now" id="now"></div>
   <div id="thread" tabindex="0" role="log" aria-label="主理人消息"></div>
   <button class="btn small" id="toLatest" data-action="latest" hidden>${i('down',13)} 查看新消息</button>
   <form class="composer" id="chatbox" data-form="chat"><textarea id="compose" name="text" rows="2" maxlength="20000" aria-label="给主理人发消息" data-send required></textarea>
    <div class="between"><small class="keys">Enter 发送　Shift + Enter 换行</small><div class="row wrap"><button type="submit" class="btn primary"><span id="submitText">发送</span>${i('send',16)}</button>
      <button type="submit" id="specAsk" class="btn" hidden title="只答复，不修改企划、选稿或绘图">只咨询</button>
      <button type="submit" id="leadQuestion" class="btn" hidden title="只分析情况，不派发或修改任务">只问情况</button>
      <button type="submit" id="specChange" class="btn" hidden title="修订企划与技术规划，不会生成图片">只改企划</button></div></div>
    <small id="homeBusy" role="status" hidden></small>
   </form></div>
   <aside id="statuspanel" class="stack"></aside>
  </div>`;
  const input=$('#compose');input.value=sessionStorage['draft-'+s.jobId]||'';
  input.oninput=()=>{
    sessionStorage['draft-'+s.jobId]=input.value;
    if(input.value&&S.leadActive())sessionStorage['draft-run-'+s.jobId]=s.job.run_id;
    else delete sessionStorage['draft-run-'+s.jobId];
  };
  renderChat(true);loadLive();
  const body=$('#thread'),latest=$('#toLatest');
  let bottom=body.scrollHeight-body.scrollTop-body.clientHeight<16;
  body.onscroll=()=>{
    bottom=body.scrollHeight-body.scrollTop-body.clientHeight<16;
    if(bottom)latest.hidden=true;
  };
  const observer=new ResizeObserver(()=>{if(bottom)body.scrollTop=body.scrollHeight;});
  observer.observe(body);
  S.disposeView=()=>{body.onscroll=null;observer.disconnect();};
};
A.latest=()=>{$('#thread').scrollTop=$('#thread').scrollHeight;$('#toLatest').hidden=true;};
A.focusInput=()=>$('#compose').focus();
const deferred='这项先作为开放问题保留。实施时请根据实际情况选择可逆方案，记录依据并验证，不得降低已确定的要求。';
const batchKey=(j,q)=>'question-draft-'+j.id+'-'+q.id;
A.batchAnswer=()=>{
  const j=s.job,q=j.boundary;
  if(!q?.topics?.length)return;
  const memo=JSON.parse(sessionStorage.getItem(batchKey(j,q))||'{}');
  const cards=q.topics.map((v,k)=>`<section class="boundaryItem" data-no="${k}">
    <h3><small>${k+1} / ${q.topics.length}</small>${e(v.question)}</h3>
    ${v.impact?`<p class="questionImpact"><b>为什么要确认　</b>${e(v.impact)}</p>`:''}
    ${v.options?.length?`<div class="answers">${v.options.map((opt,n)=>`<button type="button" data-action="pickMany" data-n="${n}"><span>${n+1}</span>${e(opt)}</button>`).join('')}</div>`:''}
    ${v.recommendation?`<p><b>主理人建议　</b>${e(v.recommendation)}</p>`:''}
    <div class="row wrap">${v.recommendation?b('pickMany','','按建议填写','small','data-n="recommend"'):''}${b('pickMany','clock','留到实施时验证','small','data-n="later"')}</div>
    <textarea name="choice${k}" aria-label="第 ${k+1} 项答复" rows="2" placeholder="可写自己的想法，留空表示尚未决定。">${e(memo['choice'+k]||'')}</textarea>
  </section>`).join('');
  panel('小组反问',`<form class="dialogform" data-form="batchAnswer" id="replyMany" data-ref="${e(q.id)}" data-job="${e(j.id)}">
    <div class="diabody"><p class="hint">选择只会填入草稿。提交后会一次发给相关小组，未填写的项不视为同意。</p>${cards}
    <label>补充说明<textarea name="other" rows="2" placeholder="可补充共通要求或说明关联关系。">${e(memo.other??$('#compose').value)}</textarea></label></div>
    ${foot('一起提交','', 'send')}</form>`,{kind:'editing batchReply',symbol:'people'});
  const form=$('#replyMany');
  form.oninput=()=>sessionStorage.setItem(batchKey(j,q),JSON.stringify(Object.fromEntries(new FormData(form))));
};
function currentQuestions(form){
  const j=s.job,q=j?.boundary;
  if(!q?.topics||form.dataset.ref!==q.id||form.dataset.job!==j.id)throw new Error('问题已经更新，请先检查最新讨论。');
  return q;
}
A.pickMany=el=>{
  const card=el.closest('.boundaryItem'),question=currentQuestions(el.form).topics[+card.dataset.no],m=el.dataset.n;
  const box=$('textarea',card);
  box.value=m==='later'?deferred:m==='recommend'?'同意这条建议。'+question.recommendation:question.options[+m];
  box.dispatchEvent(new Event('input',{bubbles:true}));box.focus();
};
F.batchAnswer=async(data,form)=>{
  const q=currentQuestions(form),j=s.job;
  const parts=q.topics.map((v,k)=>data['choice'+k].trim()?`第 ${k+1} 项　${data['choice'+k].trim()}`:'').filter(Boolean);
  if(data.other.trim())parts.push(data.other.trim());
  if(!parts.length)throw new Error('请先填写你的决定，或说明哪些事项留待实施。');
  await chat(parts.join('\n'),'answer_boundary',{topic_replies:q.topics.map((_,k)=>data['choice'+k].trim())});
  sessionStorage.removeItem(batchKey(j,q));
  sessionStorage.removeItem('draft-'+j.id);
  if(form.isConnected&&s.jobId===j.id){close();$('#compose').value='';A.latest();}
};
A.pick=el=>{
  const q=s.job.boundary,m=el.dataset.n;
  const t=m==='later'?deferred:
    m==='recommend'?'同意这条建议。'+q.recommendation:q.options[Number(m)];
  const input=$('#compose');input.value=t;input.oninput();input.focus();
};
async function chat(message,command,settings={},ref=s.job.confirmation){
  const id=s.jobId;
  const result=await jobRequest('chat',{message,command,settings:{request_id:key(),...settings},confirmation:ref});
  if(s.jobId!==id)return;
  if(result.id&&result.id!==id){S.go(projectRoute(result.id));return;}
  await refresh();
}
F.chat=async({text},form,button)=>{
  const j=s.job,t=text.trim();
  if(!t)throw new Error('请先写下你的问题或决定。');
  const draftedRun=sessionStorage['draft-run-'+j.id];
  if(draftedRun&&(!S.leadActive()||draftedRun!==j.run_id)){
    throw Error('这段草稿写于上一轮执行期间。已保留原文，请编辑后再用于当前阶段。');
  }
  if(j.decision_wait&&j.decisions_waiting?.length){
    if(j.decisions_waiting.length>1)return S.chooseDiscussion(t);
    await S.openDiscussion(j.decisions_waiting[0].uid,t);return;
  }
  if(S.visualDesk.busy())throw Error('可以先暂停这一批，当前请求结束后再发送。');
  if(S.visualDesk.active()){
    const read=button?.id==='leadQuestion';
    await chat(t,read?'visual_ask':'visual',S.visualDesk.options(read));
  }
  else if(j.status==='completed'){await S.startIteration(t);}
  else if(j.gate==='boundary')await chat(t,button?.id==='leadQuestion'?'ask_boundary':'answer_boundary');
  else if(j.spec_return?.question)await chat(t,'answer_spec_return',{handoff_id:j.spec_return.handoff_id,question:j.spec_return.question});
  else if(isSpec(j)){
    const cmd=!j.settings?.studio||button?.id==='specChange'?'revise':
      button?.id==='leadQuestion'?'visual_from_spec':button?.id==='specAsk'?'ask_spec':'steward_spec';
    const note=$('#homeBusy');
    note.textContent=cmd==='ask_spec'?'只咨询，主理人正在查阅资料…':cmd==='revise'?'正在提交企划修改…':'主理人正在核对当前选稿和要求，尚未开始绘制…';
    note.hidden=false;
    try{await chat(t,cmd);}finally{if(note.isConnected)note.hidden=true;}
  }
  else if(S.leadActive())await S.askLead(t,button?.id==='leadQuestion');
  else await chat(t,undefined);
  const field=form.elements.text;
  if(sessionStorage['draft-'+j.id]===text){
    delete sessionStorage['draft-'+j.id];delete sessionStorage['draft-run-'+j.id];
  }
  if(form.isConnected&&s.jobId===j.id&&field.value===text){field.value='';A.latest();}
};
A.pause=()=>chat('请暂停派发，保留当前工作。','pause');
A.changeExecutor=()=>{
  const c=s.job.executor_conflict;
  if(!c?.can_bind)throw Error('执行器状态已经变化，请重新核对。');
  panel('更换本轮执行器',`<form data-form="rebind"><div class="diabody">
    <input type="hidden" name="token" value="${e(c.token)}">
    <p><b>${e(label(c.bound))}</b> → <b>${e([label(c.active),c.model,c.effort].filter(Boolean).join(' · '))}</b></p>
    <p>我同意从下一次调用起，由上述执行器处理本轮所需的项目资料并使用对应账号额度。其他项目不变。</p>
    <p>保留现有企划与进度。更换后等待我选择下一步。</p></div>${foot('确认切换','','check')}</form>`,{kind:'compact',symbol:'terminal'});
};
F.rebind=async d=>{
  const id=s.jobId;
  await post('binding',{authorized:true,token:d.token});
  if(id!==s.jobId)return;
  close();await S.routeNow();toast('本轮执行器已更新，进度已保留。');
};
A.vaReturn=async()=>{
  const id=s.jobId;
  await post('design',{op:'return_visual',confirmation:s.job.return_visual});
  if(id!==s.jobId)return;
  await S.routeNow();$('#compose')?.focus();
};
A.resume=()=>s.job.decision_wait?S.openDiscussion():chat('从当前检查点继续。','continue');
A.confirm=async()=>{
  if(!isSpec(s.job))throw new Error('方案已经改变，请核对当前状态。');
  if(s.docOpen)throw new Error('正在查看历史文档，请先返回当前版本。');
  await chat('确认当前产品方案，开始自动开发与验收。','continue');
  toast('已确认，主理人开始编排。可以留在这里阅读或切换到画布。');
};
A.jobMenu=el=>S.popup(el,(['completed','cancelled'].includes(s.job.status)?'':b('budget','sliders','调整资源预算','menuitem'))+b('timeline','history','工作记录','menuitem')+
  (s.job.source_summary?b('sources','search','调研与资源','menuitem'):'')+
  (s.job.can_route_models&&!['completed','cancelled'].includes(s.job.status)?b('modelSetup','terminal','任务模型','menuitem'):'')+
  (s.library?.desktop&&s.run?.active?b('evidenceFiles','shield','补充核验资料','menuitem'):'')+
  b('prompts','terminal','完整提示词与回复','menuitem')+b('classic','panels','原版工作台','menuitem'));
A.undoRepair=()=>{
  const x=s.run?.repair_preview;
  if(!x||s.job.status!=='paused')return toast('派发情况已变化，请刷新后再查看。');
  const rows=x.approved.map(a=>`<li><b>${e(a.task)}</b><span>${e(s.run.nodes.find(n=>n.id===a.task)?.title)}</span>
    <code title="${e(a.commit_sha)}">${e(a.commit_sha.slice(0,9))}</code></li>`).join('');
  panel('撤回对 '+x.root+' 的改派',`<form data-form="undoRepair" class="dialogform">
    <input type="hidden" name="token" value="${e(x.token)}"><div class="diabody undo-scope">
    <h3>恢复 ${x.approved.length} 个节点的已通过版本</h3>
    <p>工作台会核对原提交、依赖版本和实测记录。核对失败时保留当前安排。</p>
    <ul>${rows}</ul>
    <div class="planhint">${i('shield',18)}<span><b>仍需验证　${e(x.pending.join('、'))}</b><br>保留本次分支、对话和已产生的用量。撤回后仍暂停，点击「继续」才会执行。</span></div>
    <details><summary>为什么会改派给 ${e(x.root)}？</summary><p class="prewrap">${e(x.reason)}</p></details>
    </div>${foot('撤回并恢复已通过版本','','history')}</form>`,{symbol:'history',sub:'只影响当前项目的本轮编排'});
};
F.undoRepair=async d=>{
  if(!d.token||d.token!==s.run?.repair_preview?.token)throw new Error('本轮已更新，请重新查看影响范围。');
  const r=await operate('withdraw_repair',{token:d.token});
  close();await refresh();toast(r.summary+'。'+r.detail);
};
A.parallel=()=>{
  const r=s.run;
  if(!r?.parallel_limit||r.id!==s.job.run_id)throw new Error('请回到当前运行再调整。');
  const {active,nodes}=runSummary();
  const opts=Array.from({length:r.parallel_limit},(_,i)=>i+1).map(n=>
    `<option value="${n}" ${n===r.max_parallel?'selected':''}>${n} 项</option>`).join('');
  panel('调整并行数',`<form data-form="parallel"><div class="diabody formgrid">
    <input type="hidden" name="job" value="${e(s.jobId)}"><input type="hidden" name="run" value="${e(r.id)}"><input type="hidden" name="version" value="${e(r.plan_ref.version)}">
    <p>正在执行 ${active.length} 项，另有 ${nodes.filter(n=>n.state==='ready').length} 项已就绪。</p>
    <label>本轮同时执行的任务上限<select name="max_parallel">${opts}</select></label>
    <small class="hint">调高后，有可派发的任务就会补位。调低时已启动的任务会继续。暂停中的项目仍保持暂停。</small>
    <small class="hint">并行运行会增加内存占用，执行时间分别计入预算。仅本轮生效。</small>
    </div>${foot('保存并行数')}</form>`,{symbol:'sliders',kind:'compact'});
};
F.parallel=async d=>{
  if(!s.run?.active||d.job!==s.jobId||d.run!==s.run.id||d.run!==s.job.run_id||+d.version!==s.run.plan_ref.version)
    throw new Error('当前编排已更新，请重新查看并行数。');
  const result=await operate('parallel',{version:+d.version,max_parallel:+d.max_parallel});
  close();await refresh();toast('本轮并行上限为 '+result.max_parallel+' 项。');
};
A.budget=()=>{
  const u=s.job.resource_usage||s.job.settings;
  s.budgetAtOpen={phase:s.job.phase,run_id:s.job.run_id,previous:{max_calls:u.max_calls,max_seconds:u.max_seconds}};
  panel('资源预算',`<form data-form="budget"><div class="diabody formgrid">
    <p>已调用 ${num(u.calls||0)} 次，累计执行 ${duration(u.seconds||0)}。</p>${S.budgetFields(u)}
    </div>${foot('保存预算')}</form>`,{symbol:'sliders',kind:'compact'});
};
F.budget=async d=>{
  const limits={max_calls:+d.max_calls,max_seconds:+d.minutes*60};
  await jobRequest('budget',{...s.budgetAtOpen,...limits});
  close();await refresh();toast('预算已更新。');
};
A.timeline=()=>{
  panel('工作记录',`<div class="diabody" id="jobTimeline">
    <div class="between wrap"><div class="row wrap">
      <button class="btn small" type="button" data-stream="events">主理人事件</button>
      <button class="btn small" type="button" data-stream="messages">主理人对话</button>
    </div><button class="btn flat small" type="button" data-archive-refresh>刷新</button></div>
    <p role="status" class="muted"></p><ol class="eventlist"></ol>
    <button type="button" class="btn small" data-older hidden>加载更早的记录</button></div>`,
    {kind:'wide',symbol:'history',sub:'最新在前 · 节点执行过程请查看「提示词与日志」'});
  const host=$('#jobTimeline'),list=$('ol',host),status=$('[role="status"]',host),older=$('[data-older]',host);
  const job=s.jobId,scope=s.scope;
  let kind='events',cursor,serial=0;
  const render=(entry,pos)=>kind==='messages'
    ?`<li><small>${date(entry.time,'full')}　${entry.role==='user'?'我':'项目主理人'}</small><div class="markdown compact">${markdown(pretty(entry.text||''),'history-'+pos).html}</div></li>`
    :`<li><small>${date(entry.time,'full')}　${e(label(entry.stage))}</small><b>${e(entry.title)}</b>${entry.detail?`<pre>${e(pretty(entry.detail))}</pre>`:''}</li>`;
  async function loadPage(before){
    const id=++serial;
    const current=()=>host.isConnected&&id===serial&&job===s.jobId&&scope===s.scope;
    if(!before){list.replaceChildren();cursor=null;older.hidden=true;}
    status.textContent='正在读取记录…';older.disabled=true;
    for(const tab of $$('[data-stream]',host)){
      tab.classList.toggle('primary',tab.dataset.stream===kind);
      tab.setAttribute('aria-pressed',String(tab.dataset.stream===kind));
    }
    try{
      const page=await get('timeline',{kind,...(before?{before}:{})});
      if(!current())return;
      list.insertAdjacentHTML('beforeend',page.items.map((item,i)=>render(item,page.end-i)).join(''));
      status.textContent=page.total?`已显示 ${num(list.children.length)} 条 · 已保存 ${num(page.total)} 条`:'还没有记录';
      cursor=page.before;older.hidden=!cursor;
    }catch(err){if(current())status.textContent=err.message||'工作记录暂时不可用，请刷新。';}
    finally{if(current())older.disabled=false;}
  }
  for(const tab of $$('[data-stream]',host))tab.onclick=()=>{kind=tab.dataset.stream;loadPage();};
  older.onclick=()=>loadPage(cursor);
  $('[data-archive-refresh]',host).onclick=()=>loadPage();
  return loadPage();
};

function docButtons(){
  const docs=s.docs?.documents||{};
  return Object.entries(docs).map(([k,d])=>`<button type="button" class="docbutton" data-action="readDoc" data-kind="${k}">${i(k==='product'?'document':'graph',21)}<div><strong>${e(d.title)}</strong><small>修订 ${d.revision} · ${num(d.content.length)} 字符</small></div>${i('next',14)}</button>`).join('');
}
A.readDoc=el=>{s.docKind=el.dataset.kind;s.docOpen=null;if(s.page==='proposal')renderDocuments();else jump('proposal');};
function groupsView(){
  const groups=s.job.groups||[],room=s.job.proposal_room||{},docs=s.docs||{};
  if(!groups.length)return empty('people','正在规划讨论路线','建立小组后，可以查看每个角色的提示词、方案与评审意见。',b('prompts','terminal','查看主理人提示词'));
  const g=groups.find(g=>s.currentGroup===g.id)||groups[0];s.currentGroup=g.id;
  const draft=(room.drafts||docs.drafts||[]).find(d=>d.id===g.id);
  const evals=(room.evaluations||docs.evaluations||[]);const review=(Array.isArray(evals)?evals:Object.values(evals)).find(x=>x.draft_id===g.id);
  const messages=(room.turns||[]).filter(x=>x.group_id===g.id);
  return `<div class="groupview"><nav class="stack">${groups.map(p=>`<button class="groupoption ${g.id===p.id?'active':''}" data-action="group" data-id="${e(p.id)}"><span>${e(p.id)}</span><div><b>${e(p.focus)}</b><small>${e(p.finished?'已交案':p.step||'讨论中')}</small></div></button>`).join('')}</nav>
  <div class="stack groupdetails"><div class="between"><h2>${e(g.id)} 组 · ${e(g.focus)}</h2>${b('groupPrompts','terminal','调用详情','small')}</div>
    <details class="promptcard"><summary>主理人分配的完整提示词</summary><pre>${e(g.prompt)}</pre></details>
    ${draft?`<section class="markdown"><h3>${e(draft.title)}</h3>${markdown(draft.summary,'draft').html}
    ${draft.claims?.length>1?`<ul>${draft.claims.map(d=>`<li>${fmt(d.text)}</li>`).join('')}</ul>`:''}</section>`:`<p class="muted">${e(g.step||'还没有收到提案。')}</p>`}
    ${review?`<section><h3>独立评审</h3><div class="markdown compact">${markdown(review.assessment||review.summary||pretty(review),'evaluation').html}</div></section>`:''}
    ${messages.length?`<section><h3>小组对话</h3>${messages.map(m=>`<div class="qa"><b>${e(m.text)}</b><p>${e(m.answer||'等待回复')}</p></div>`).join('')}</section>`:''}
    ${!['plan','start','develop','delivery'].includes(s.job.stage)&&!['completed','cancelled'].includes(s.job.status)?
      `<form class="row askgroup" data-form="group"><input name="group" type="hidden" value="${e(g.id)}"><input name="text" placeholder="对本组的方案进行追问…" aria-label="向小组提问" required><button class="btn primary" type="submit">提问</button></form>`:''}
  </div></div>`;
}
function decisionsView(){
  const d=s.docs||{},spec=d.specification,answers=d.answers||[];
  if(!answers.length&&!spec)return empty('chat','反问与决定会显示在这里','小组会检查边界、冲突、权限和失败时的处理方式。',jobLink('home','回到对话','chat'));
  return `<div class="decisionlist">
   ${answers.length?`<h2>小组反问</h2>${answers.map(a=>`<div class="qa"><b>${e(a.question)}</b><p>${lines(a.answer)}</p></div>`).join('')}`:''}
   ${spec?.open_items?.length?`<h2>开放问题</h2>${spec.open_items.map(a=>`<div class="qa">${badge(a.resolution?'done':a.blocking?'gate':'ready',a.resolution?'已解决':a.blocking?'待决定':'实施中验证')} <b>${e(a.question)}</b><p>${e(a.resolution||'保留在当前规划中，后续可发起技术复议。')}</p></div>`).join('')}`:''}
   ${spec?.decisions?.length?`<h2>产品决定 · v${spec.version}</h2>${spec.decisions.map(d=>`<div class="qa"><small>${e(d.id)}</small><b>${e(d.scope)}</b><p>${lines(d.choice)}</p><small>${e(d.reason)}</small></div>`).join('')}`:''}
   <details><summary>原始需求</summary><p>${lines(s.job.markdown)}</p></details></div>`;
}
// Remember each revision separately. Only explicit navigation restores a bookmark.
const bookmarks=new Map();
function rememberReading(root){
  const key=$('.docs',root)?.dataset.bookmark;
  if(!key)return;
  bookmarks.delete(key);
  bookmarks.set(key,[root.scrollTop,$('.outline',root)?.scrollTop||0]);
  if(bookmarks.size>50)bookmarks.delete(bookmarks.keys().next().value);
}
function updateReading(){
  const root=$('#content'),bar=$('.readmeter',root);
  if(!bar)return;
  const size=root.scrollHeight-root.clientHeight;
  const percent=size>0?Math.min(100,Math.max(0,Math.round(root.scrollTop/size*100))):100;
  bar.style.setProperty('--read',percent+'%');
  bar.textContent='↑ '+percent+'%';
  const heads=$$('.toc',root);
  if(!heads.length)return;
  const line=$('.docs .toolbar').getBoundingClientRect().bottom+30;
  let active=heads[0];
  for(const btn of heads){
    const target=document.getElementById(btn.dataset.ref);
    if(!target||target.getBoundingClientRect().top>line)break;
    active=btn;
  }
  if(size>0&&root.scrollTop>=size-1)active=heads.at(-1);
  if(active.matches('.current'))return;
  for(const btn of heads){
    btn.classList.toggle('current',active===btn);
    if(active===btn)btn.setAttribute('aria-current','location');else btn.removeAttribute('aria-current');
  }
  const outline=$('.outline',root);
  if(outline.matches(':focus-within')&&outline.contains(document.activeElement)&&document.activeElement.matches(':focus-visible'))return;
  const a=active.getBoundingClientRect(),o=outline.getBoundingClientRect();
  if(a.top<o.top||a.bottom>o.bottom)outline.scrollTop+=a.top-o.top-o.height/3;
}
let readFrame;
function scheduleReading(){
  if(s.page!=='proposal'||readFrame)return;
  readFrame=requestAnimationFrame(()=>{readFrame=0;updateReading();});
}
$('#content').addEventListener('scroll',scheduleReading,{passive:true});
window.addEventListener('resize',scheduleReading);
A.docTop=()=>{$('#content').scrollTop=0;$('#content').focus({preventScroll:true});};
function uiPage(doc,docs,history){
  const old=s.docOpen,late=Math.max(docs.product?.revision||0,docs.technology?.revision||0)>doc.revision;
  return `<div class="uid-wrap"><div class="uid-meta">
    <strong>${old?'历史界面稿':'当前界面稿'}</strong>
    <span>修订 ${e(doc.revision)} · ${e(doc.author)} · ${e(date(doc.created))}</span>
    ${history.length>1?`<select aria-label="界面稿历史修订" id="uidRevision">${history.map(h=>`<option value="${h.revision}" ${doc.revision===h.revision?'selected':''}>修订 ${h.revision} · ${e(h.reason?.slice(0,32)||h.author)}</option>`).join('')}</select>`:''}
    ${b('uiZoom','monitor','展开试用','small uid-zoom')}
    </div>
    ${late&&!old?'<p class="tip">企划或技术规划在这份界面稿之后有新修订。请核对受影响的页面，按最新确认的决定执行。</p>':''}
    <div id="uiPlayer"><div class="boot"><span class="spin"></span> 正在准备界面…</div></div></div>`;
}
async function loadUI(doc){
  const root=$('#uiPlayer'),select=$('#uidRevision');
  if(!root)return;
  if(select)select.onchange=()=>A.revision({dataset:{v:select.value}}).catch(err=>toast(err.message,true));
  try{
    const model=await get('interface',{revision:doc.revision});
    if(root.isConnected)SEInterface.mount(root,model);
  }catch(err){
    if(root.isConnected)root.innerHTML=empty('monitor','这份界面稿暂时无法显示',err.message,b('uiReload','repeat','重新加载'));
  }
}
A.uiReload=()=>loadUI(s.docOpen||s.docs.documents.interface);
A.uiZoom=el=>{
  const full=el.closest('.uid-wrap').classList.toggle('uid-full');
  el.textContent=full?'收起试用':'展开试用';
  el.setAttribute('aria-expanded',String(full));
};
window.addEventListener('keydown',ev=>{
  if(ev.key==='Escape'&&s.page==='proposal'&&!$('#panel').open)$('.uid-full .uid-zoom')?.click();
});
A.uiDraft=()=>{
  const redraw=s.docs?.documents?.interface;
  if(!isSpec(s.job)||s.docOpen)throw new Error('请回到当前待确认方案。');
  s.uiRequest={confirmation:s.job.confirmation,job:s.jobId};
  panel(redraw?'调整界面稿':'补充界面试用',`<form data-form="uiDraft"><div class="diabody formgrid">
    <div class="tip">主理人将按当前企划和技术规划生成可点击的页面，保留已有修订。生成后仍在此等你确认。</div>
    <label>希望试哪些操作或调整哪些细节<textarea name="feedback" maxlength="8000" rows="5" placeholder="例如，先看列表为空时怎么新建。提交失败时保留填写内容，给出可点击的重试。"></textarea></label>
    <small>涉及范围和权限变化，请在主理人对话中修改产品方案。</small>
    </div>${foot('生成界面稿','','monitor')}</form>`,{kind:'editing',symbol:'monitor',focus:'textarea'});
};
F.uiDraft=async d=>{
  if(s.uiRequest?.job!==s.jobId)throw new Error('已切换项目，请返回原方案。');
  await post('interface',{feedback:d.feedback,confirmation:s.uiRequest.confirmation});
  close();s.docOpen=null;s.docKind='interface';await refresh();
  toast('正在准备可点击的界面，完成后可和企划一起确认。');
};
A.exportInterface=async()=>{
  const doc=s.docOpen||s.docs?.documents.interface;
  if(!doc||doc.kind!=='interface')throw new Error('请先选择界面修订。');
  const title=s.title;
  const result=await get('interface',{revision:doc.revision,export:'1'});
  S.download(title+'-界面试用-v'+doc.revision+'.html',result.html,'text/html;charset=utf-8');
};
function renderDocuments(keepScroll=false){
  const j=s.job,data=s.docs||{},docs=data.documents||{};
  const preparing=data.pending?.includes('interface');
  const types={product:'产品企划书',...(docs.interface||preparing?{interface:docs.interface?.preview_pages===0?'视觉说明':'界面试用'}:{}),technology:'技术规划',decisions:'反问与决定',groups:'小组讨论'};
  if(!s.docKind||!Object.hasOwn(types,s.docKind))s.docKind=docs.product||data.specification?'product':'groups';
  const kind=s.docKind;
  const present=docs[kind];
  const draft=!s.docOpen&&data.drafting?.kind===kind&&(!present||data.drafting?.content)?data.drafting:null;
  const doc=s.docOpen?.kind===kind?s.docOpen:draft?null:present;
  const revising=!s.docOpen&&present&&data.pending?.includes(kind);
  const bookmark=[s.jobId,kind,doc?.revision||draft?.node||s.currentGroup||''].join('/');
  const text=doc?.content||(draft?draft.content:kind==='product'?data.specification?.markdown:'');
  const history=(data.history||[]).filter(h=>h.kind===kind);
  const nav=Object.entries(types).map(([k,n])=>b('readDoc','',n,'tab '+(k===kind?'active':''),`data-kind="${k}"`)).join('');
  const canEdit=!!present&&isSpec(j)&&!s.docOpen;
  let inside,tools='',left='';
  const isUI=kind==='interface'&&(doc?.preview_pages!==0||preparing);
  const uiKey=JSON.stringify([bookmark,j.status,j.gate,j.confirmation,docs.product?.revision,docs.technology?.revision,!!s.docOpen]);
  if(keepScroll&&isUI&&doc&&$('#uiPlayer')?.dataset.key===uiKey)return;
  if(isUI&&preparing&&!s.docOpen)inside=empty('monitor','正在准备新版交互原型','先看已保存的文档。新版交互原型完成后会自动显示。',b('draftPrompts','terminal','本次提示词'));
  else if(isUI&&doc){
    inside=uiPage(doc,docs,history);
    tools=`${s.docOpen?b('latestDoc','repeat','回到当前版本','small'):''}
      ${canEdit?b('uiDraft','chat','让主理人调整','small')+b('editDoc','edit','编辑原稿','small'):''}
      ${b('exportInterface','download','导出离线试用','small')}${b('exportDoc','document','原稿','small')}`;
  }
  else if(kind==='groups')inside=groupsView();
  else if(kind==='decisions')inside=decisionsView();
  else if(draft&&!text)inside=empty('pulse','正在编写'+types[kind],'执行器还没有返回正文。收到后这里会自动显示，可先查看已完成的部分。',b('draftPrompts','terminal','查看本次提示词'));
  else if(!text)inside=empty(kind==='product'?'document':'graph',
    ['completed','cancelled'].includes(j.status)?'这个历史版本没有独立文档':'正在等待'+types[kind],
    '工作台会保留已经完成的部分。可以先查看小组讨论及产品决定。',b('readDoc','people','查看小组讨论','','data-kind="groups"'));
  else{
    const parsed=markdown(text);
    inside=`<div class="docmeta"><span>${draft?'正在编写 · 草稿':doc?e(kind==='interface'?'视觉说明':label(kind)):'讨论形成的产品方案'}</span>
       ${revising&&!draft?`<span>上次保存的版本 · ${j.status==='running'?'新版正在准备，保存后自动显示':'本次修订尚未完成'}</span>`:''}
       ${draft?`<span>已收到 ${num(text.length)} 字符 · 完成后保存修订</span>`:''}
       ${doc?`<span>${e(doc.author)} · ${date(doc.created)} · 修订 ${doc.revision}</span>`:''}</div>
      <article class="markdown docbody">${parsed.html}</article>
      ${draft?'':`<footer class="docend row wrap">
        ${!isSpec(j)?b('docTop','','返回顶部','small flat'):''}
        <span class="grow"></span>
        ${kind==='product'&&docs.interface?b('readDoc','monitor',docs.interface.preview_pages===0?'查看视觉说明':'试用关键页面','small','data-kind="interface"'):''}
        ${kind==='product'&&docs.technology?b('nextPlan','graph','阅读技术规划','small'):''}
        ${isSpec(j)?b('docTop','','返回方案确认区','small primary'):''}</footer>`}`;
    left=`<aside class="card outline"><h4>文档目录</h4>${parsed.toc.filter(t=>t.depth<5).map(t=>
      `<button class="toc d${t.depth}" data-action="heading" data-ref="${e(t.id)}">${e(t.name)}</button>`).join('')||'<p class="hint">暂无章节标题</p>'}
      ${history.length?`<hr><h4>修订记录</h4>${history.map(h=>`<button class="revision ${doc?.revision===h.revision?'selected':''}" data-action="revision" data-v="${h.revision}"><b>修订 ${h.revision}</b> · ${e(h.author)}<small>${e(h.reason)}</small></button>`).join('')}`:''}</aside>`;
    tools=`${s.docOpen?b('latestDoc','repeat','回到当前版本','small'):''}${canEdit?b('editDoc','edit','编辑','small'):''}
      ${kind==='technology'&&s.run?.active?b('rethink','people','发起技术复议','small'):''}
      ${draft?b('draftPrompts','terminal','本次提示词','small'):b('exportDoc','download','导出','small')}`;
  }
  if(kind==='interface'&&!isUI&&!s.docOpen)
    tools=jobLink('atelier','查看美术稿','panels','btn small')+(canEdit?b('uiDraft','monitor','补充界面试用','small'):'')+tools;
  if(isSpec(j)&&!s.docOpen&&!docs.interface&&docs.technology&&kind==='product')
    tools=b('uiDraft','monitor','补充界面试用','small')+tools;
  const root=$('#content'),old=root.scrollTop,focused=$('.askgroup input[name=text]')?.value;
  const oldOutline=$('.outline',root)?.scrollTop||0,sel=window.getSelection();
  if(keepScroll&&draft&&sel&&!sel.isCollapsed&&root.contains(sel.anchorNode))return;
  if(keepScroll&&focused&&!isSpec(j))return;
  const oldBody=$('.docbody',root)?.getBoundingClientRect().top;
  const oldToolbar=$('.docs .toolbar',root)?.getBoundingClientRect().bottom;
  if(!keepScroll)rememberReading(root);
  const saved=bookmarks.get(bookmark);
  root.innerHTML=`<div class="page docs" data-bookmark="${e(bookmark)}"><div class="pagetitle"><div><h1>企划与规划</h1><p>产品决定用于验收。技术规划可以根据实测结果调整。</p></div>
    <div class="row wrap">${S.visualDesk.back(j)}${j.gate==='design'?jobLink('atelier','查看视觉与技能','panels','btn primary'):''}${b('prompts','terminal','完整提示词')}${j.gate==='boundary'?jobLink('home','回答反问','chat','btn primary'):''}</div></div>
    ${isSpec(j)?`<div class="signoff"><div class="row gap12">${i('document',21)}<div><b>产品方案 v${e(j.confirmation?.version)} 等待确认</b><p>${s.docOpen?'当前正在查看历史修订。':docs.interface?'将一并确认企划、技术规划和'+(docs.interface.preview_pages===0?'视觉说明':'界面稿')+'修订 '+docs.interface.revision+'。':'确认后自动开发和验收。开放问题仍可保留。'}</p></div></div><div class="row">
      ${jobLink('home','提修改意见','chat')}${j.executor_conflict?jobLink('home','核对执行器','terminal','btn primary'):!s.docOpen?S.visualDesk.inspect(j)+b('confirm','check','确认方案并开发','primary'):b('latestDoc','repeat','查看当前版本','primary')}</div></div>`:''}
    <div class="toolbar"><div class="tabs">${nav}</div><div class="row">${text&&left?b('docTop','','↑ 0%','small readmeter','title="阅读进度 · 点击回到顶部" aria-label="回到文档顶部"'):''}${tools}</div></div>
    ${!s.docOpen&&docs.technology?S.workshopPanel(data.workshop,kind,isSpec(j)):''}
    ${!s.docOpen&&kind==='technology'&&j.source_summary?`<div class="ws-line ws-callout"><span>按需查阅本轮资料来源、使用条件与制作记录。</span>
      ${b('sources','search','调研与资源','small')}${j.can_route_models&&isSpec(j)?b('modelSetup','terminal','任务模型','small'):''}</div>`:''}
    <div class="doclayout ${left?'hasoutline':isUI?'ui-layout':''}">${left}<div class="card sheet">${inside}</div></div>
    </div>`;
  if(isUI&&doc&&$('#uiPlayer',root)){
    $('#uiPlayer',root).dataset.key=uiKey;
    loadUI(doc);
  }
  const newBody=$('.docbody',root)?.getBoundingClientRect().top;
  const shift=old>0&&oldBody<oldToolbar&&newBody!=null?newBody+root.scrollTop-oldBody-old:0;
  root.scrollTop=keepScroll?old+shift:saved?.[0]||0;
  if($('.outline',root))$('.outline',root).scrollTop=keepScroll?oldOutline:saved?.[1]||0;
  updateReading();
}
V.proposal=()=>renderDocuments();
A.draftPrompts=()=>S.prompts({node:s.docs?.drafting?.node||'confirm:'+s.docKind,scope:'workflow'});
A.heading=el=>{document.getElementById(el.dataset.ref)?.scrollIntoView({block:'start'});updateReading();};
A.nextPlan=()=>{s.docKind='technology';s.docOpen=null;renderDocuments();};
A.group=el=>{s.currentGroup=el.dataset.id;renderDocuments();};
F.group=async d=>{await jobRequest('discussion',{action:'group_chat',group_id:d.group,text:d.text,request_id:key()});await refresh();renderDocuments();};
A.groupPrompts=()=>S.prompts({node:'race:'+s.currentGroup,scope:'workflow'});
A.revision=async el=>{
  const rev=Number(el.dataset.v);
  s.docOpen=s.docs.documents[s.docKind]?.revision===rev&&!s.docs.pending?.includes(s.docKind)?null:await get('documents',{revision:rev});
  renderDocuments();
};
A.latestDoc=()=>{s.docOpen=null;renderDocuments();};
A.editDoc=()=>{
  const d=s.docs.documents[s.docKind];s.edited={kind:s.docKind,confirmation:s.job.confirmation};
  panel('编辑'+label(s.docKind),`<form data-form="editDoc"><div class="diabody formgrid">
      <div class="tip">保存会创建新修订。变更用户可见的需求时，请在主理人对话中提出，确保同步更新产品决定。</div>
      ${s.docKind==='technology'&&s.docs.workshop?.programs?.length?'<small>修改技术规划后会重新查找本机工具。之前选中的便携程序需在新修订中重新选择。</small>':''}
      <textarea name="content" class="doceditor" required aria-label="Markdown 正文">${e(d.content)}</textarea>
      <input name="reason" placeholder="这次修改了什么（可选）" aria-label="修改说明"></div>${foot('保存新修订','','save')}</form>`,
      {kind:'wide editing',symbol:'edit',sub:'当前修订 '+d.revision+' · Markdown'});
};
F.editDoc=async d=>{await post('edit',{...s.edited,...d});s.docOpen=null;close();await refresh();toast('新修订已保存。');};
A.exportDoc=()=>{
  const d=s.docOpen||s.docs?.documents?.[s.docKind]||s.docs?.specification;
  S.download(s.title+'-'+label(s.docKind)+'-v'+(d.revision||d.version)+'.md',d.content||d.markdown);
};
Object.assign(S,{jobLink,runSummary,loadWorkspace,updateWorkspace,renderDocuments,chat,chatMessage});
})(Studio);
