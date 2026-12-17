/* Open a live reader without mounting, locking or recovering the target workbench. */
'use strict';
((S)=>{
const {$,esc:e,icon:i,label,date,empty}=S;
let view;
const box=()=>$('#streambody'),panel=()=>$('#panel');
const recent=()=>{box().scrollTop=0;$('#fresh').hidden=true;const first=$('.conversation',box());if(first)first.open=true;};
function issues(items){
  return items.map(x=>`<article class="casefile"><header><span class="issuekind">${i('alert',15)}${e(x.category)}</span>
    <b>${e(label(x.task))}　${e(S.attemptName(x.attempt))}</b>
    <span class="turnstate ${x.follow==='节点已通过'||x.follow==='后续已有回复'?'success':''}">${e(x.follow)}</span></header>
    <p>${e(x.reason.split('\n').filter(Boolean).at(-1)?.slice(0,175))}</p>
    <details data-fold="case-${x.scope}-${x.seq}"><summary>查看诊断与实测</summary>
      ${[...new Set([x.reason,x.analysis,x.block].filter(Boolean))].map(v=>`<p>${e(v)}</p>`).join('')}
      ${x.checks.map(c=>`<div class="brokencheck"><code>${e(c.command)}　${e(c.detail)}</code></div>`).join('')}</details>
    <small>${date(x.created,'full')}</small></article>`).join('');
}
async function update(v,older=false){
  if(view!==v||v.busy||!panel().open)return;
  v.busy=true;
  try{
    const all=v.stream==='issues',params=new URLSearchParams({library:v.library,job:v.id,scope:v.scope,stream:v.stream});
    if(v.rows.length)params.set(older?'before':'after',older?v.rows[0].seq:v.rows.at(-1).seq);
    const r=await fetch('/native/progress/records?'+params,{cache:'no-store',signal:AbortSignal.timeout(12000)});
    if(!r.ok)throw Error();
    const data=await r.json();
    if(view!==v||!panel().open)return;
    const log=box(),top=log.scrollTop,height=log.scrollHeight,previous=S.folds(log);
    $('#watchcount').textContent=data.issues.length;
    if(older)v.rows.unshift(...data.events);else v.rows.push(...data.events);
    if(data.older!=null)$('#earlier').hidden=!data.older;
    const source=JSON.stringify(data.issues);
    if((all&&source!==v.snapshot)||data.events.length||!v.snapshot){
      const html=all?issues(data.issues):v.stream==='tools'?[...v.rows].reverse().map(row=>S.eventBlock(row)).join(''):S.dialogue(v.rows,'watch',false,previous);
      log.innerHTML=html||empty('history','暂时还没有此类记录','新记录会自动出现在最上面。');
      S.restoreFolds(log,previous);
      if(older)log.scrollTop=top;
      else if(top>25){log.scrollTop=top+log.scrollHeight-height;$('#fresh').hidden=false;}
      else log.scrollTop=0;
      v.snapshot=source;
    }
    const stamp=all?data.issues[0]?.created:v.rows.at(-1)?.stamp;
    $('#watchstatus').textContent=label(data.provider)+' · '+(all?'共 '+data.issues.length+' 条，含历史问题':'已显示 '+v.rows.length+' 条')+
      (stamp?' · 最新 '+date(stamp,'full'):'');
    if(data.more&&!older)setTimeout(()=>update(v),0);
  }catch{if(view===v&&panel().open)$('#watchstatus').textContent='暂时无法刷新，保留上次读取的结果。';}
  finally{v.busy=false;}
}
S.watchLog=(p,stream='full',scope=p.tasks.length?'task':'workflow')=>{
  view={...p,scope,stream,rows:[],busy:false};
  panel().innerHTML=`<div class="diahead"><div><h2 id="watchtitle">${e(p.title)}</h2><small>实时记录 · 最新在前 · 只读查看</small></div>
    <button type="button" class="ib" data-act="close" aria-label="关闭">${i('close',18)}</button></div>
    <div class="logtabs">${[['full','对话与提示词'],['issues','问题与异常'],['tools','工具调用']].map(([k,name])=>`<button data-tab="${k}" aria-pressed="${k===stream}">${name}${k==='issues'?'<span id="watchcount"></span>':''}</button>`).join('')}</div>
    <div class="logstatus"><div class="row">${stream==='issues'?'':`<select aria-label="阶段" id="watchscope"><option value="task" ${scope==='task'?'selected':''}>开发与验收</option><option value="workflow" ${scope==='workflow'?'selected':''}>讨论与规划</option></select>`}
      <span id="watchstatus">正在读取…</span></div><button data-act="latest" id="fresh" class="btn small primary" hidden>有更新，回到最新</button></div>
    <div class="diabody" id="streambody"></div>
    <div class="diafoot"><small class="grow">每 4 秒刷新 · 如需跟进任务，请进入项目工作台</small>
      <button class="btn small" data-act="earlier" id="earlier" hidden>加载更早记录</button><button class="btn small" data-act="refresh">刷新</button></div>`;
  if(!panel().open)panel().showModal();
  panel().onclick=async ev=>{
    const b=ev.target.closest('button');if(!b)return;
    const {act,tab,action}=b.dataset;
    if(tab)return S.watchLog(p,tab,scope);
    if(act==='close')panel().close();
    if(act==='latest')recent();
    if(act==='refresh'||act==='earlier')await update(view,act==='earlier');
    if(action==='copy'){
      try{await navigator.clipboard.writeText(document.getElementById(b.dataset.for).textContent);b.textContent='已复制';}
      catch{b.textContent='请手动复制';}
    }
  };
  if($('#watchscope'))$('#watchscope').onchange=ev=>S.watchLog(p,stream,ev.target.value);
  update(view);
};
setInterval(()=>{if(view&&panel().open)update(view);},4000);
})(Studio);
