/* Open a live reader without mounting, locking or recovering the target workbench. */
'use strict';
((S)=>{
const {$,esc:e,icon:i,label,date,empty}=S;
let view;
const box=()=>$('#streambody'),panel=()=>$('#panel');
const recent=()=>{box().scrollTop=0;$('#fresh').hidden=true;const first=$('.conversation',box());if(first)first.open=true;};
async function update(v,older=false){
  if(view!==v||v.busy||!panel().open)return;
  v.busy=true;
  try{
    const all=v.stream==='issues',params=new URLSearchParams({library:v.library,job:v.id,scope:v.scope,stream:v.stream});
    if(v.node)params.set('node',v.node);
    if(all)params.set('layout',v.layout);
    if(v.rows.length)params.set(older?'before':'after',older?v.rows[0].seq:v.rows.at(-1).seq);
    const r=await fetch('/native/progress/records?'+params,{cache:'no-store',signal:AbortSignal.timeout(12000)});
    if(!r.ok)throw Error();
    const data=await r.json();
    if(view!==v||!panel().open)return;
    const log=box(),top=log.scrollTop,height=log.scrollHeight,previous=S.folds(log);
    const counts=S.issueCounts(data.issues);
    v.problems=data.issues;
    S.issueCount($('#watchcount'),counts);
    if(older)v.rows.unshift(...data.events);else v.rows.push(...data.events);
    if(data.older!=null)$('#earlier').hidden=!data.older;
    const source=JSON.stringify(data.issues);
    if((all&&source!==v.snapshot)||data.events.length||!v.snapshot){
      const html=all?S.issuePanel(data.issues,v.tasks,'all',false,v.layout==='single'):v.stream==='tools'?[...v.rows].reverse().map(row=>S.eventBlock(row)).join(''):S.dialogue(v.rows,'watch',false,previous);
      const traces=new Map([...log.querySelectorAll('.ev-view[data-issue]')].map(t=>[t.dataset.issue,t]));
      log.innerHTML=html||empty('history','暂时还没有此类记录','新记录会自动出现在最上面。');
      if(all&&traces.size)for(const link of log.querySelectorAll('[data-action=watchTrace]')){
        const entry=v.problems[+link.dataset.n],prior=traces.get(JSON.stringify([entry.task,entry.attempt,entry.seq]));
        if(prior){link.closest('.casefile').append(prior);link.textContent='收起处理经过';}
      }
      S.restoreFolds(log,previous);
      if(older)log.scrollTop=top;
      else if(top>25){log.scrollTop=top+log.scrollHeight-height;$('#fresh').hidden=false;}
      else log.scrollTop=0;
      v.snapshot=source;
    }
    const stamp=all?data.issues[0]?.created:v.rows.at(-1)?.stamp;
    $('#watchstatus').textContent=label(data.provider)+' · '+(all?S.issueStats(counts):'已显示 '+v.rows.length+' 条')+
      (stamp?' · '+(all?'最近问题 ':v.stream==='tools'?'最近调用 ':'最近对话 ')+date(stamp,'full'):'')+
      (v.stream==='tools'?'':S.activityHint(data,all?null:v.scope));
    if(data.more&&!older)setTimeout(()=>update(v),0);
  }catch{if(view===v&&panel().open)$('#watchstatus').textContent='暂时无法刷新，保留上次读取的结果。';}
  finally{v.busy=false;}
}
S.watchLog=(p,stream='full',scope=p.tasks.length?'task':'workflow',node='',layout='group')=>{
  const task=scope==='task'&&p.tasks.find(t=>t.id===node);
  view={...p,scope,stream,layout,node:task?.id,rows:[],busy:false};
  panel().innerHTML=`<div class="diahead"><div><h2 id="watchtitle">${e(task?task.id+' · '+task.title:p.title)}</h2><small>实时记录 · 最新在前 · 只读查看</small></div>
    <button type="button" class="ib" data-act="close" aria-label="关闭">${i('close',18)}</button></div>
    <div class="logtabs">${[['full','对话与提示词'],['issues','问题与异常'],['tools','工具调用']].map(([k,name])=>`<button data-tab="${k}" aria-pressed="${k===stream}">${name}${k==='issues'?'<span id="watchcount"></span>':''}</button>`).join('')}</div>
    <div class="logstatus"><div class="row">${stream==='issues'||task?'':`<select aria-label="阶段" id="watchscope"><option value="task" ${scope==='task'?'selected':''}>开发与验收</option><option value="workflow" ${scope==='workflow'?'selected':''}>讨论与规划</option></select>`}
      ${stream==='issues'?`<select aria-label="问题归组" id="watchlayout"><option value="group">按现象归组</option><option value="single" ${layout==='single'?'selected':''}>逐条查看</option></select>`:''}
      <span id="watchstatus">正在读取…</span></div><button data-act="latest" id="fresh" class="btn small primary" hidden>有更新，回到最新</button></div>
    <div class="diabody" id="streambody"></div>
    <div class="diafoot"><small class="grow">每 4 秒刷新 · 如需跟进任务，请进入项目工作台</small>
      <button class="btn small" data-act="earlier" id="earlier" hidden>加载更早记录</button><button class="btn small" data-act="refresh">刷新</button></div>`;
  if(!panel().open)panel().showModal();
  panel().onclick=async ev=>{
    const b=ev.target.closest('button');if(!b)return;
    const {act,tab,action}=b.dataset;
    if(tab)return S.watchLog(p,tab,scope,node);
    if(act==='close')panel().close();
    if(act==='latest')recent();
    if(act==='refresh'||act==='earlier')await update(view,act==='earlier');
    if(action==='watchTrace')return S.traceWatch(view,b);
    if(action==='watchIssue'){
      const item=view.problems[+b.dataset.n];
      if(item&&S.openFromOverview?.(p,item))b.textContent='已请求定位';
      return;
    }
    if(action==='watchCopy'){
      const x=view.problems[+b.dataset.n];
      const note=S.issueDraft(x,x.follow==='待跟进'&&!x.processing?'steward':'question',p.tasks);
      try{await navigator.clipboard.writeText(note);b.textContent='已复制，可带到工作台';}
      catch{const area=document.createElement('textarea');area.value=note;area.readOnly=true;b.parentElement.append(area);area.select();}
    }
    if(action==='copy'){
      try{await navigator.clipboard.writeText(document.getElementById(b.dataset.for).textContent);b.textContent='已复制';}
      catch{b.textContent='请手动复制';}
    }
  };
  if($('#watchscope'))$('#watchscope').onchange=ev=>S.watchLog(p,stream,ev.target.value);
  if($('#watchlayout'))$('#watchlayout').onchange=ev=>S.watchLog(p,stream,scope,node,ev.target.value);
  update(view);
};
setInterval(()=>{if(view&&panel().open)update(view);},4000);
})(Studio);
