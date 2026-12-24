/* A committed snapshot of a single iteration. No writer, recovery or automatic reconnect. */
'use strict';
((S)=>{
  const {$,esc:e,icon:i,label}=S;
  const occupied=document.body.dataset.occupied==='true';
  let current=null;
  const stateName=(t,closed)=>closed&&t.state==='running'?'上次执行中':
    ({checked:'已验证',pending:'待执行',blocked:'等待前置',ready:'待执行',waiting:'等待前置'})[t.state]||label(t.state)||'待执行';
  const clock=epoch=>new Date(epoch*1000).toTimeString().slice(0,8);
  function node(t,closed){
    const steps=t.steps||[],ok=steps.filter(s=>s.state==='checked').length;
    return `<summary><b>${e(t.id)}</b><span>${e(t.title)}</span>
      <small>${steps.length?ok+' / '+steps.length+' 项已验证':''}</small><em>${e(stateName(t,closed))}</em></summary>
      <div class="live-detail"><p>${e(t.goal||'展开记录可查看任务要求和执行结果。')}</p>
      ${t.dependencies?.length?`<p class="live-deps">依赖 ${e(t.dependencies.join('、'))}</p>`:''}
      ${steps.length?`<ol>${steps.map(step=>`<li><b>${e(step.id)}</b><span>${e(step.title)}</span><small>${e(stateName(step,closed))}</small></li>`).join('')}</ol>`:''}
      <button type="button" class="btn small" data-log="full">提示词与对话</button>
      <button type="button" class="btn small" data-log="issues">问题与异常</button>
      <button type="button" class="btn small" data-log="tools">工具调用</button></div>`;
  }
  function show(v,p){
    const root=v.root;
    const completed=p.tasks.filter(t=>t.state==='done').length;
    const active=p.tasks.filter(t=>t.state==='running'&&!p.host_closed);
    const status=p.host_closed?'上次执行记录':label(p.status);
    $('h1',root).textContent=p.title;
    $('.live-label',root).textContent='第 '+p.round+' 轮 · '+status+(p.provider?' · '+label(p.provider):'');
    $('.live-activity',root).textContent=(p.updated?clock(p.updated)+'  ':'')+(p.activity||label(p.gate||p.stage));
    $('.live-state',root).textContent=active.length?active.map(t=>t.id+' '+t.title).join('、'):status;
    $('.live-total',root).textContent=p.tasks.length?completed+' / '+p.tasks.length+' 个任务已完成':'正在准备任务';
    $('.live-budget',root).textContent='调用 '+(p.calls??0)+' / '+(p.limit??'—');
    const list=$('.live-tasks',root),keys=new Set();
    for(const t of p.tasks){
      keys.add(t.id);
      let item=v.items.get(t.id);
      if(!item){
        item=document.createElement('details');
        item.dataset.node=t.id;
        item.open=['running','failed'].includes(t.state);
        item.ontoggle=()=>{item.dataset.opened=String(item.open);};
        list.append(item);
        v.items.set(t.id,item);
      }
      const html=node(t,p.host_closed);
      if(html!==item.content){
        if(t.state==='running'&&!item.dataset.opened)item.open=true;
        item.dataset.state=p.host_closed?'closed':t.state;
        item.innerHTML=html;item.content=html;
      }
    }
    for(const [key,item] of v.items)if(!keys.has(key)){item.remove();v.items.delete(key);}
    v.project=p;
    for(const b of root.querySelectorAll('[data-log]'))b.disabled=false;
    if(v.issues){v.issues=false;S.watchLog(p,'issues');}
  }
  async function read(v){
    if(current!==v||v.busy)return;
    v.busy=true;
    try{
      const r=await fetch('/native/progress/project?'+v.query,{cache:'no-store',signal:AbortSignal.timeout(12000)});
      if(!r.ok)throw Error();
      const data=await r.json();
      if(current!==v)return;
      show(v,data.project);
      $('.live-stamp',v.root).textContent='更新于 '+clock(data.checked);
      $('.live-error',v.root).textContent='';
    }catch{
      if(current!==v)return;
      $('.live-error',v.root).textContent=v.project?'连接暂时中断，已保留上次进度。':'暂时读不到这一轮。可以点刷新，或从项目列表重新进入。';
    }finally{v.busy=false;}
  }
  function leave(){
    const v=current;if(!v)return;
    clearInterval(v.timer);
    if($('#panel').open)$('#panel').close();
    v.root.remove();current=null;
    S.openFromOverview=v.open;
    $('.overview').hidden=false;
    S.inProject=false;
  }
  S.focusProject=(library,job,issues=false)=>{
    leave();
    if($('#panel').open)$('#panel').close();
    const root=document.createElement('main');
    const v={root,query:new URLSearchParams({library,job}),items:new Map(),issues,open:S.openFromOverview};
    current=v;S.inProject=true;
    S.openFromOverview=null;
    $('.overview').hidden=true;
    root.className='live-view';
    root.innerHTML=`<div class="live-banner">
      <strong>${i('pulse',16)} 实时只读</strong><span>${occupied?'当前项目库由其他进程使用。原进程退出后，重新启动工作台即可编辑。':'当前项目正在另一个工作台中运行。打开原窗口即可操作，原进程退出后可点「重新连接」。'}</span>
      ${occupied?'<button class="btn small" data-return>全部项目</button>':''}</div>
      <div class="live-header"><div><div class="live-label">正在读取本轮进度…</div><h1></h1></div>
      <span class="live-stamp"></span><button class="btn small" data-sync>${i('repeat',15)} 刷新</button></div>
      <div class="live-error" role="status"></div>
      <section class="live-summary"><h2 class="live-state"></h2><p class="live-activity"></p>
      <div><b class="live-total"></b><span class="live-budget"></span></div></section>
      <nav aria-label="本轮记录"><button class="btn small primary" data-log="full" disabled>全部对话与提示词</button>
      <button class="btn small" data-log="issues" disabled>问题与异常</button>
      <button class="btn small" data-log="tools" disabled>工具调用</button>
      <small>每 4 秒刷新 · 展开节点查看子任务和记录</small></nav>
      <section class="live-tasks" aria-label="节点与子任务"></section>`;
    document.body.insertBefore(root,$('#panel'));
    root.onclick=evt=>{
      const button=evt.target.closest('button');if(!button)return;
      if(button.hasAttribute('data-return')){leave();$('#sync').click();return;}
      if(button.hasAttribute('data-sync')){read(v);return;}
      if(button.dataset.log&&v.project){
        const node=button.closest('details')?.dataset.node;
        S.watchLog(v.project,button.dataset.log,node?'task':undefined,node);
      }
    };
    v.timer=setInterval(()=>{if(!document.hidden)read(v);},4000);
    read(v);
  };
  S.liveProject=()=>{
    const params=new URLSearchParams(location.search);
    if(window.parent===window||!params.get('library')||!params.get('job'))return false;
    S.focusProject(params.get('library'),params.get('job'));
    return true;
  };
})(Studio);
