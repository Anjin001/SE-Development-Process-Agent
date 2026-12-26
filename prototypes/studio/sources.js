'use strict';
((S)=>{
const {$,esc:e,button:b,icon:i,date,num,state:s,actions:A,forms:F,get,post,panel,close,foot,toast,refresh}=S;
const permissions={
  local:'仅本地制作', read:'查阅公开资料', acquire:'查资料并获取资源'
};
const types={all:'全部',file:'资源',read:'查阅',search:'搜索',tool:'本机工具',issue:'异常'};
const stages={product:'产品企划',technology:'技术规划',plan:'任务编排',implement:'开发',repair:'修复',steward:'主理人',reconsider:'技术复议',merge:'联调',intake:'需求',decisions:'讨论',groups:'讨论'};
const services={tools:'GitHub 项目',zh:'中文百科',en:'英文百科',media:'维基共享资源',papers:'Crossref 论文',web:'网页'};
const tiers={light:'轻量',normal:'常规',deep:'深度'};
const tierNames={...tiers,custom:'单独指定'};
const effortNames={low:'低',medium:'中',high:'高',xhigh:'极高',max:'最高',ultra:'最高并自动分派',persistent:'持续执行'};
const editable=()=>!['completed','cancelled'].includes(s.job?.status);
const select=(options,active)=>Object.entries(options).map(([key,text])=>
  `<option value="${e(key)}" ${key===active?'selected':''}>${e(text)}</option>`).join('');
S.effortOptions=active=>select(Object.fromEntries(Object.entries(effortNames).map(([k,v])=>[k,v+' · '+k])),active);
S.accessFields=(mode='acquire')=>`<label class="src-choice">资料与资源
  <select name="research_mode">${select(permissions,mode)}</select>
  <small>主理人按需用公开关键词查文档和工具。允许获取时，开发节点可将已说明使用条件的公开资源保存到项目。不会自动安装软件。此项只控制工作台的资料工具。</small></label>`;

function modelFields(config){
  const preset=config||{light:{model:'gpt-6-luna',effort:'low'},deep:{model:'gpt-6.3-astra',effort:'max'}};
  const group=key=>`<div class="src-assign">
    <label>${tiers[key]}任务<input name="${key}_model" maxlength="200" spellcheck="false" value="${e(preset[key].model)}" autocomplete="off"></label>
    <label>思考与执行<select name="${key}_effort">${S.effortOptions(preset[key].effort)}</select></label></div>`;
  return `<div class="src-profiles">
    <label class="ds-permit"><input type="checkbox" name="auto_models" value="yes" ${config?'checked':''}> 让主理人按任务难度分配 Codex 模型</label>
    <div class="formgrid src-options">
      ${group('light')}<p class="hint">常规工作、主理人和独立评审沿用当前执行器设置。</p>${group('deep')}
      <label>优先交给深度模型的工作 <small>可选</small>
        <input name="model_focus" placeholder="例如，复杂的几何处理或数据迁移" maxlength="750" value="${e(preset.focus||'')}"></label>
      <small>同一档位共用设置。Max 用于最高思考深度，Persistent 用于长时间持续执行，可能增加用量。可用模式取决于账号与 CLI，仍受项目预算限制。</small>
    </div></div>`;
}
S.modelFields=modelFields;
S.modelValues=data=>data.auto_models==='yes'?{
  light:{model:data.light_model?.trim(),effort:data.light_effort},
  deep:{model:data.deep_model?.trim(),effort:data.deep_effort},focus:data.model_focus?.trim()||''
}:null;
A.modelSetup=()=>{
  const current=s.job.settings?.task_models||null;
  const tip=s.job.run_id?'编排已完成。现有节点保留原建议，单独指定的节点仍优先。调整从下一次开发调用生效。':
    '独立分支可以同时用不同模型。可在确认企划前设置，之后在执行画布查看分配依据。';
  panel('任务模型',`<form data-form="modelSetup"><div class="diabody formgrid">
    <div class="tip">${e(tip)}</div>${modelFields(current)}</div>${foot('保存本轮设置','','check')}</form>`,
    {kind:'editing',symbol:'terminal',sub:'只影响本轮 Codex · 不更换账号或执行器'});
  const form=$('#panel form');form._config=current;form.dataset.job=s.jobId;
};
F.modelSetup=async(data,form)=>{
  if(form.dataset.job!==s.jobId)throw new Error('项目已切换，请重新打开设置。');
  await post('task_models',{config:S.modelValues(data),previous:form._config});
  if(!form.isConnected)return;
  close();await refresh();toast('已更新本轮任务模型');
};
const modelText=choice=>[choice.model||'执行器默认',choice.effort].filter(Boolean).join(' · ');
S.tierLabel=n=>tierNames[(n.state==='done'?n.model_call:n.model_choice)?.tier]||'';
S.taskProfile=n=>{
  const picked=n.model_choice,last=n.model_call;
  const can=s.job?.can_route_models&&s.run?.active&&n.state!=='done'&&editable();
  if(!picked&&!last&&!can)return '';
  const config=s.job?.settings?.task_models;
  const direct=picked?.tier==='custom';
  const preset=direct?picked:config?.deep||{};
  const options={auto:'按主理人建议',...tiers};
  const planned=picked&&n.state!=='done'?`<p>下次开发 · ${e(tierNames[picked.tier]||'')} · ${e(modelText(picked))}</p><small>${e(picked.reason)}</small>`:'';
  const target=can?`data-task="${e(n.id)}" data-run="${e(s.run.id)}" data-job="${e(s.jobId)}" data-plan="${e(JSON.stringify(s.run.plan_ref))}"`:'';
  return `<section class="ev-examples src-task" ${target}><h4>任务模型</h4>
    ${last?`<p>上次派发 · ${e(modelText(last))}</p><small>${e(last.reason)}</small>`:''}
    ${planned}
    ${can&&config&&!direct?`<div class="ws-line"><select aria-label="本节点模型档位" name="tier">${select(options,picked?.source==='operator'?picked.tier:'auto')}</select>
      ${b('modelOverride','check','应用到节点','small')}<small>从下次开发调用起生效</small></div>`:''}
    ${can&&!config&&!direct?b('modelSetup','sliders','设置本轮任务模型','small'):''}
    ${can?`<details class="src-direct" ${direct?'open':''}><summary>仅为此节点指定模型</summary>
      <div class="src-assign"><label>模型标识<input name="nodeModel" maxlength="200" spellcheck="false" placeholder="例如 gpt-6.3-astra" value="${e(preset.model||'')}"></label>
      <label>思考与执行<select name="nodeEffort">${S.effortOptions(preset.effort||'medium')}</select></label></div>
      <small>只影响该任务后续开发调用。Persistent 适合持续工作，可能增加用量，仍受项目预算和执行器限制。</small>
      <div class="row wrap">${b('modelDirect','check','仅应用到此节点','small primary')}
      ${direct?b('modelReset','back','恢复默认分配','small'):''}</div></details>`:''}</section>`;
};
async function setNodeModel(el,mode){
  const box=el.closest('.src-task'),{task,run,job,plan}=box.dataset;
  if(job!==s.jobId||run!==s.run?.id||!plan)throw Error('项目或运行已切换，请重新打开任务。');
  const tier=mode||$('[name=tier]',box).value;
  const profile=tier==='custom'?{model:$('[name=nodeModel]',box).value.trim(),effort:$('[name=nodeEffort]',box).value}:undefined;
  if(profile&&!profile.model)throw Error('请填写此节点使用的 Codex 模型。');
  await post('task_models',{task,tier,profile,run,plan:JSON.parse(plan)});
  if(s.jobId!==job||s.run?.id!==run)return;
  await refresh();toast('已保存，从下次开发调用起生效。');
  if(s.jobId===job&&s.run?.id===run&&box.isConnected&&$('#panel').open)await S.showTask(task,'detail');
}
A.modelOverride=el=>setNodeModel(el);
A.modelDirect=el=>setNodeModel(el,'custom');
A.modelReset=el=>setNodeModel(el,'auto');
const count=(r,key)=>key==='all'?Object.values(r.counts||{}).reduce((a,v)=>a+v,0):r.counts?.[key]||0;
S.sourceCard=job=>{
  const entry=job.source_summary;
  if(!entry)return '';
  const models=job.can_route_models&&editable();
  return `<div class="card pad src-card">
    <div class="between"><h3>调研与资源</h3>${b('sources','next','查看','flat small')}</div>
    <div class="src-mode">${i('search',15)} ${e(permissions[entry.mode])}</div>
    <div class="src-counts">${[['资料',count(entry,'read')+count(entry,'search')],['工具查询',count(entry,'tool')],['文件登记',count(entry,'file')]].map(([t,k])=>`<div><strong>${num(k)}</strong><small>${t}</small></div>`).join('')}</div>
    ${models?`<div class="between src-setup"><span>任务模型 · ${job.settings?.task_models?'按难度':job.individual_models?'执行器默认':'统一'}${job.individual_models?' · 单独指定 '+job.individual_models+' 项':''}</span>${b('modelSetup','sliders','设置','flat small')}</div>`:''}
  </div>`;
};
const size=bytes=>bytes>=1048576?(bytes/1048576).toFixed(1)+' MiB':bytes>=1024?(bytes/1024).toFixed(1)+' KiB':num(bytes)+' B';
const copyLine=(label,url)=>url?`<div class="src-url"><small>${label}</small><code>${e(url)}</code>${b('copySource','','复制','small flat')}</div>`:'';
A.copySource=async el=>{
  const code=$('code',el.parentElement);
  try{await navigator.clipboard.writeText(code.textContent);toast('已复制');}
  catch{const range=document.createRange();range.selectNodeContents(code);const selected=getSelection();selected.removeAllRanges();selected.addRange(range);toast('已选中，可按 Ctrl + C 复制。');}
};
const statuses={PATH:'已在系统路径中',project:'本轮已选',changed:'文件已变化',unselected:'发现候选，尚未选用',unavailable:'未找到'};
function record(row){
  const file=row.kind==='file', search=row.kind==='search', tool=row.kind==='tool', issue=row.kind==='issue';
  const label=file?(row.url?(row.reused?'核对复用':'获取文件'):'本地文件'):types[row.kind];
  const title=file?row.path:search?row.query:tool?row.programs.map(p=>p.command).join('、'):issue?(row.tool==='project_resource'?'资源处理未完成':'公开资料未读到'):row.title||row.url;
  const note=file?row.method:issue?row.detail:search?`${services[row.source]||'公开检索'} · ${row.results.length} 条线索`:
    tool?row.programs.map(p=>p.command+' · '+(statuses[p.source]||p.source)).join('，'):row.url;
  return `<article class="src-entry" data-seq="${row.seq}">
    <div class="src-meta"><span class="src-tag ${e(row.kind)}">${e(label)}</span><span>${e([row.task,stages[row.stage]||row.stage].filter(Boolean).join(' · '))}</span>
      <time>${e(date(row.recorded,'full'))}</time></div>
    <h4>${e(title)}</h4>${note?`<p>${e(note)}</p>`:''}
    ${file?`<div class="src-evidence"><code>${size(row.bytes)} · SHA-256 ${e(row.sha256.slice(0,12))}…</code>
      ${row.preview?b('resourcePreview','monitor','查看预览','small flat',`data-seq="${row.seq}"`):''}</div>
      ${row.preview_note?`<small>${e(row.preview_note)}</small>`:''}
      ${row.license?`<p>登记的使用条件 · ${e(row.license)}</p>`:''}${row.credit?`<p>署名 · ${e(row.credit)}</p>`:''}
      <details><summary>来源和完整校验值</summary>${copyLine('来源',row.source)}${copyLine('原件',row.url)}
      ${row.resolved!==row.url?copyLine('最终地址',row.resolved):''}${copyLine('摘要',row.sha256)}</details>`:''}
    ${search&&row.results.length?`<details><summary>查看搜索结果</summary>${row.results.map(x=>`<div class="src-result"><b>${e(x.title||x.url)}</b>
        ${x.summary?`<p>${e(x.summary)}</p>`:''}${x.license?`<small>${e([x.license,x.credit].filter(Boolean).join(' · '))}</small>`:''}${copyLine('来源',x.url)}</div>`).join('')}</details>`:''}
    ${row.kind==='read'?copyLine('原文',row.url):''}
  </article>`;
}
A.resourcePreview=async el=>{
  const card=el.closest('.src-entry'), existing=$('figure',card);
  if(existing){existing.hidden=!existing.hidden;return;}
  const data=await get('source_preview',{seq:el.dataset.seq});
  if(!el.isConnected)return;
  const figure=document.createElement('figure');
  figure.innerHTML=`<img src="${e(data.image)}" alt="登记时的资源预览"><figcaption>${e(data.path)} · 登记时的预览，最终效果以成品实测为准</figcaption>`;
  el.closest('.src-evidence').after(figure);
};
let requestNo=0;
const pageEnd=rows=>rows.more?b('earlierSources','','查看更多记录','small',`data-before="${rows.items.at(-1).seq}"`):'';
async function showSources(kind='all'){
  const job=s.jobId,request=++requestNo;
  const rows=await get('sources',{kind});
  if(s.jobId!==job||request!==requestNo)return;
  const controls=editable()?`<details class="src-policy"><summary>调整使用范围</summary>
    <form data-form="sourcePolicy" class="formgrid" data-previous="${rows.mode}" data-job="${e(job)}">
      ${S.accessFields(rows.mode)}<div class="between"><small>从下一次调用起生效，保留本轮已生成的文件。</small>
       <button type="submit" class="btn primary small">保存本轮设置</button></div></form></details>`:'';
  panel('调研与资源',`<div class="src-hub" data-kind="${e(kind)}" data-job="${e(job)}" data-seq="${rows.seq}">
    <div class="src-hub-top"><div class="between"><strong>${e(permissions[rows.mode])}</strong>
      <div class="row">${b('sources','repeat','刷新','small flat',`data-kind="${e(kind)}"`)}</div></div>
      ${controls}
      <div class="src-nav" aria-label="记录类型">${Object.entries(types).map(([k,title])=>`<button type="button" data-action="sources" data-kind="${k}" aria-pressed="${k===kind}">${title} <span>${num(count(rows,k))}</span></button>`).join('')}</div>
      <button class="btn flat src-new" data-action="sources" data-kind="${e(kind)}" hidden>有新记录，点此查看</button></div>
    <div class="diabody"><div class="src-feed">${rows.items.map(record).join('')||`<div class="src-empty">${i(kind==='issue'?'check':'folder',25)}
      <b>${kind==='all'?'本轮还没有调研或文件记录':'暂无这类记录'}</b>
      <p>主理人按项目需要调用工具，实际查询和文件登记会显示在这里。</p></div>`}</div>
      <div class="src-more">${pageEnd(rows)}</div></div></div>
    <p class="src-footnote">记录仅覆盖工作台的资料与资源工具。文件摘要可核对内容，授权与最终使用效果仍需对照来源和实测。</p>`,
    {kind:'source-panel',symbol:'search',sub:'第 '+s.job.phase+' 轮 · 最新在前'});
}
A.sources=el=>showSources(el?.dataset.kind||'all');
S.newSources=job=>{
  const root=$('#panel .src-hub');
  if(root&&root.dataset.job===job.id&&job.source_summary?.seq>Number(root.dataset.seq))$('.src-new',root).hidden=false;
};
A.earlierSources=async el=>{
  const root=el.closest('.src-hub'),holder=el.parentElement;
  const rows=await get('sources',{kind:root.dataset.kind,before:el.dataset.before});
  if(!root.isConnected||root.dataset.job!==s.jobId)return;
  $('.src-feed',root).insertAdjacentHTML('beforeend',rows.items.map(record).join(''));
  holder.innerHTML=pageEnd(rows);
};
F.sourcePolicy=async(data,form)=>{
  if(s.jobId!==form.dataset.job)throw new Error('请在当前项目重新选择。');
  await post('source_mode',{mode:data.research_mode,previous:form.dataset.previous});
  if(!form.isConnected)return;
  await refresh();
  if(form.isConnected)await showSources(form.closest('.src-hub').dataset.kind);
  toast('本轮使用范围已更新');
};
})(Studio);
