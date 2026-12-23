/* The desktop and its read-only monitor use the same event view. */
'use strict';
((S)=>{
const {esc:e,button:b,icon:i,date,attemptName,label}=S;
const actions={check:'检查',check_plan:'计划',consultation:'协调',reply:'回复'};
const when={planned:'本批安排',remaining:'修好后验收',shared:'同批实测',deferred:'暂缓'};
const tone=s=>['approved','passed'].includes(s)?'positive':['attention','failed','blocked','unrun'].includes(s)?'attention':'';
const ref=(seq,title)=>`<button type="button" class="ev-jump" data-trace-go="${+seq}">${e(title)} #${+seq}</button>`;
const elapsed=t=>typeof t==='number'&&Number.isFinite(t)?(t<60?t+' 秒':Math.floor(t/60)+' 分 '+Math.round(t%60)+' 秒'):'';
function budget(info={}){
  if(!Number.isFinite(info.max_calls))return '';
  const then=info.at_stop?.max_calls;
  const adjusted=then&&then!==info.max_calls;
  const left=Math.max(0,info.max_calls-info.calls);
  return `<div class="ev-resource"><span>${i('pulse',15)} 本轮调用 <b>${info.calls} / ${info.max_calls}</b> · 剩余 ${left} 次</span>
    ${adjusted?`<span>暂停时上限 ${e(then)} 次，之后已调整</span>`:''}
    ${info.stop?`<small>${adjusted?'当时的暂停原因 · ':''}${e(info.stop)}</small>`:''}</div>`;
}
function summary(data,ctx){
  const f=data.summary?.finding,s=data.summary||{};
  const title=s.approved?'本节点有已通过的版本':s.awaiting?'已收到协调建议，之后尚无新的实测记录':
    s.saved&&data.budget?.stop?'已保存交接，等待继续':f?'最近一次诊断':'本节点处理经过';
  const plain=t=>t?.replace(/\*\*|\x60/g,'').replace(/\b[0-9a-f]{40}\b/gi,v=>v.slice(0,9));
  const note=plain(f?.note)?.replace(/^独立复核反馈[：:]\s*/,'');
  const diff=f?.expected&&f?.actual?`预期「${f.expected}」，实际「${f.actual}」`:f?.impact;
  const a=s.after||{},plan=a.plan;
  const later=a.last?`${e(a.passed)} 条通过${a.failed?'，'+e(a.failed)+' 条失败':''} ${ref(a.last,'最近回执')}`:'';
  const delayed=plan?.deferred>0?ref(plan.seq,'最近计划当时暂缓 '+plan.deferred+' 项'):'';
  return `<div class="ev-summary"><div class="ev-title"><div><small>${e(ctx.id)} · ${e(ctx.step||ctx.attempt&&attemptName(ctx.attempt)||'全部尝试')}</small>
    <h3>${e(title)}</h3></div>${ctx.live?b('lead','chat','找主理人','small',`data-task="${e(ctx.id)}" data-step="${e(ctx.step||'')}"`):''}</div>
    ${note?`<p><b>${s.approved?'历史诊断':'上次诊断'}</b>　${f.command?e(f.command)+' · ':''}${e(note)} ${ref(f.seq,'当时记录')}</p>`:''}
    ${f?.check?`<p><b>当时的结果</b>　${e(diff||'请查看实际记录')} ${ref(f.check,'对应实测')}</p>`:''}
    ${f?.advice&&!s.approved&&!s.advice&&!s.after?.passed?`<p><b>建议核对</b>　${e(f.advice)}</p>`:''}
    ${later||delayed?`<p><b>这次尝试的后续记录</b>　${[later,delayed].filter(Boolean).join(' · ')}</p>`:''}
    ${s.advice?`<p><b>协调建议</b>　${e(plain(s.advice))} ${ref(s.awaiting||s.unlinked||s.followup?.advice,'查看建议')}</p>`:''}
    ${s.followup?`<p><b>建议采纳后的实测</b>　${s.followup.passed} 项通过 · ${s.followup.failed} 项失败
      ${ref(s.followup.prompt,'发出的提示词')} ${ref(s.followup.plan,'检查计划')} ${ref(s.followup.seq,'实测结果')}</p>`:
      s.unlinked?'<p>后来有检查记录，无法确认与这条建议有关。</p>':''}
    ${budget(data.budget)}</div>`;
}
function details(r,entries){
  const lines=(r.items||[]).map(item=>{
    const actual=entries.find(x=>x.source===r.seq&&x.plan_item===item.key);
    const status=actual?ref(actual.seq,actual.title):e(when[item.when]||'计划');
    return `<li><div><b>${e(item.label)}</b><small>${e(item.reason)}</small></div><span>${status}</span></li>`;
  }).join('');
  const launch=r.launch;
  const run=launch?`<div class="ev-package">${i('box',15)} ${e(launch.product)} · ${e(launch.entry)}
    <code>${e(launch.sha256?.slice(0,12))}</code> ${r.state==='passed'?'该次指纹已记录':'未通过，不能作为交付依据'}</div>`:'';
  const pair=r.concurrent;
  const overlap=pair?`<div class="ev-package">${pair.observed?'已观察到两个进程同时运行':'未确认两个进程同时运行'} · 第二条命令 ${e(pair.command)} · ${e(label(pair.status))}</div>`:'';
  return run+overlap+(lines?`<details class="ev-checks" data-fold="plan-${r.seq}"><summary>逐项查看检查范围和安排原因 · ${r.items.length} 项</summary>
    <ul>${lines}</ul><small>计划与实测分开记录。已载入且能核实的回执可直接定位。</small></details>`:'');
}
function row(r,ctx,entries){
  const origin=r.source?ref(r.source,r.kind==='check'?'本批计划':r.kind==='reply'?'发出的提示词':'当时的问题'):
    r.unlinked?'<span>关联未确认</span>':'';
  const context=ctx.edit&&r.kind==='prompt'?b('knowledgeJump','document','完整提示词与资料','flat small',
    `data-tab="calls" data-seq="${r.seq}" data-task="${e(r.task)}"`):'';
  const jump=ctx.edit&&r.attempt?b('traceRecord','','查看原始记录','flat small',
    `data-tab="${r.kind==='check'?'tests':'log'}" data-attempt="${e(r.attempt)}" data-seq="${r.seq}"`):'';
  const meta=[r.attempt&&attemptName(r.attempt),r.steps?.join('、'),r.batch?'第 '+r.batch+' 批':'',
    r.commit?.slice(0,9),elapsed(r.elapsed),r.steps_total?'浏览器操作 '+(r.progress||0)+' / '+r.steps_total:''].filter(Boolean);
  return `<article class="ev-row ${tone(r.state)}" data-trace-seq="${r.seq}" tabindex="-1">
    <header><strong>${e(r.title)}</strong><span>#${r.seq} · ${date(r.stamp,'full')}</span></header>
    ${r.note?`<p>${e(r.note)}</p>`:''}${r.next_test?`<p>建议补测 · ${e(r.next_test)}</p>`:''}
    ${r.reason?`<p>${e(r.reason)}</p>`:''}${details(r,entries)}
    <footer><span>${e(meta.join(' · '))}</span>${origin}${context}${jump}</footer></article>`;
}
function render(box,ctx,load,anchor){
  let history=[],before=null,mode='all',ticket=0,origin=null;
  const locate=seq=>{
    const item=box.querySelector('[data-trace-seq="'+Number(seq)+'"]');
    if(item){
      box.querySelector('.ev-row.current')?.classList.remove('current');
      item.classList.add('current');item.focus({preventScroll:true});item.scrollIntoView({block:'nearest'});
    }
    return item;
  };
  const paint=()=>{
    const previous=S.folds(box);
    const shown=history.filter(r=>mode==='all'||(mode==='tests'?r.kind.startsWith('check'):
      ['strategy','consult_request','consultation','diagnosis','blocked','change','test_change','handoff','verified','coordination'].includes(r.kind)));
    box.innerHTML=summary(origin,ctx)+`<div class="ev-navigation"><div class="ev-filter">
      ${[['all','全部'],['decisions','处理与交接'],['tests','实测与计划']].map(([k,label])=>
      `<button type="button" data-trace-filter="${k}" aria-pressed="${mode===k}">${label}</button>`).join('')}</div>
      <button class="ev-jump" type="button" data-trace-go="0">回到最新</button></div>
      <div class="ev-list">${shown.map(r=>row(r,ctx,history)).join('')||'<p class="hint">本页没有相应记录。</p>'}</div>
      ${before?'<button type="button" class="btn small ev-earlier" data-trace-older>加载更早记录</button>':''}
      <span class="ev-caption">最新在前 · 已载入 ${history.length} 条 · 浏览记录不会启动任务</span>`;
    S.restoreFolds(box,previous);
  };
  const fetchPage=async(seq=0,older=false)=>{
    const id=++ticket;
    try{
      const data=await load({...seq?{anchor:seq}:{},...older?{before}:{}});
      if(!box.isConnected||id!==ticket)return;
      if(!origin||!older&&!seq){
        origin=data;box.dataset.latest=data.events[0]?.seq||0;
      }
      if(older)history.push(...data.events);
      else history=data.events;
      before=data.before;
      paint();
      if(seq)locate(seq);
    }catch(err){
      if(box.isConnected&&id===ticket){
        box.querySelector('.ev-error')?.remove();
        box.insertAdjacentHTML('afterbegin',`<div class="ev-error">${e(err.message||'暂时无法读取记录。')} <button class="ev-jump" type="button" data-trace-go="0">重新加载</button></div>`);
      }
    }
  };
  box.onclick=async event=>{
    const btn=event.target.closest('button');if(!btn)return;
    if(btn.hasAttribute('data-trace-filter')){mode=btn.dataset.traceFilter;paint();}
    if(btn.hasAttribute('data-trace-older')){btn.disabled=true;await fetchPage(0,true);btn.disabled=false;}
    if(btn.hasAttribute('data-trace-go')){
      const seq=Number(btn.dataset.traceGo);
      if(seq&&locate(seq))return;
      mode='all';await fetchPage(seq);
      if(!seq)box.scrollIntoView({block:'start'});
    }
  };
  return fetchPage().then(async()=>{
    if(box.isConnected&&origin&&anchor&&!locate(anchor))await fetchPage(anchor);
  });
}
S.traceView=render;
S.traceNode=async(t,body,reset)=>{
  const view=body.querySelector('.ev-view');
  if(!reset&&view){
    const jump=view.querySelector('[data-trace-go="0"]');
    if(jump&&t.after>+view.dataset.latest)jump.textContent='有新记录 · 回到最新';
    return;
  }
  body.innerHTML='<div class="ev-view"><div class="boot"><span class="spin"></span> 正在读取处理记录…</div></div>';
  const anchor=t.traceAnchor;t.traceAnchor=null;
  await render(body.firstElementChild,{id:t.id,attempt:t.attempt,step:t.step,edit:true,live:S.state.run.active},
    options=>S.get('trace',{node:t.id,attempt:t.attempt,step:t.step,...options}),anchor);
};
S.traceWatch=async(v,button)=>{
  const entry=v.problems[+button.dataset.n];if(!entry)return;
  const item=button.closest('.casefile');
  const found=item.querySelector('.ev-view');
  if(found){found.remove();button.textContent='处理经过';return;}
  const box=document.createElement('div');box.className='ev-view';item.append(box);
  box.dataset.issue=JSON.stringify([entry.task,entry.attempt,entry.seq]);
  button.textContent='收起处理经过';
  await render(box,{id:entry.task},async options=>{
    const params=new URLSearchParams({library:v.library,job:v.id,node:entry.task,stream:'trace',...options});
    const r=await fetch('/native/progress/records?'+params,{cache:'no-store',signal:AbortSignal.timeout(12000)});
    if(!r.ok)throw Error('暂时无法读取本轮原始记录。');
    return r.json();
  },entry.seq);
};
})(Studio);
