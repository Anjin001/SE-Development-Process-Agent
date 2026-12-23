/* Read-only, independent from the active workspaces and their routing. */
'use strict';
(() => {
  const {$,esc:e,icon:i,label}=window.Studio;
  if(Studio.liveProject?.())return;
  // Forward an address, never commands, database paths, or a message draft.
  if(document.body.dataset.occupied){
    $('.watch-head p').textContent='项目库已在另一进程打开 · 只读查看';
    $('.watch-foot').textContent='点「打开」实时查看节点和对话，不会重复执行。原进程退出后，重新启动工作台即可编辑。';
    Studio.openFromOverview=(p,issue)=>{Studio.focusProject(p.library,p.id,!!issue);return true;};
    window.chrome?.webview?.addEventListener('message',({data})=>{
      if(data?.action!=='openTarget')return;
      const hit=/^(default|[a-f0-9]{24}):([a-f0-9]{32}):(project|task|cli|workflow):\d+$/.exec(data.target);
      if(hit)Studio.focusProject(hit[1],hit[2],hit[3]!=='project');
    });
  }else if(window.parent!==window||window.chrome?.webview){
    Studio.openFromOverview=(p,issue)=>{
      const origin=issue?Studio.issueOrigin(issue):'project';
      const target=[p.library||'default',p.id,origin,issue?.checks[0]?.seq||issue?.seq||0].join(':');
      const message={action:'openTarget',target};
      if(window.parent!==window)window.parent.postMessage(message,location.origin);
      else window.chrome.webview.postMessage(message);
      return true;
    };
  }
  const groups=[['all','全部项目'],['active','执行中'],['attention','待处理'],['done','已交付'],['other','已结束']];
  const bucket=p=>p.host_closed||p.choices?.length?'attention':({running:'active',pausing:'active',gate:'attention',failed:'attention',paused:'attention',completed:'done'}[p.status]||'other');
  const taskState=(p,t)=>p.host_closed&&t.state==='running'?'上次执行中':t.state==='blocked'?'等待前置':label(t.state);
  const ranks=new Map(groups.map(([id],n)=>[id,n]));
  const records=new Map();
  let filter='all', data=null, pending=false;
  const time=epoch=>{
    if(!epoch)return '暂无记录';
    const d=new Date(epoch*1000),today=new Date().toDateString()===d.toDateString();
    return (today?'':(d.getMonth()+1)+'/'+d.getDate()+' ')+d.toTimeString().slice(0,8);
  };
  $('#sync').innerHTML=i('repeat',15)+'刷新';
  $('#filters').innerHTML=groups.map(([id,title])=>`<button type="button" data-view="${id}" aria-pressed="${filter===id}">${title}<b>0</b></button>`).join('');
  function summary(p) {
    const active=p.tasks.filter(t=>['running','failed','input_required'].includes(t.state));
    const head=active.map(t=>t.id+' · '+t.title).join('、')||label(p.gate||p.stage);
    const caption=p.choices?.length?'产品取舍待确认 · '+p.choices.join('、'):
      p.status==='completed'?'已生成交付版本':head||label(p.status);
    const waiting=p.tasks.filter(t=>t.state==='blocked').length;
    const sub=p.host_closed?'仅显示上次记录，打开后可能续跑并使用额度':p.status==='completed'?'全部步骤已结束':p.activity||label(p.status);
    const done=p.tasks.filter(t=>t.state==='done').length;
    const nodes=p.tasks.map(t=>`<span class="part ${p.host_closed&&t.state==='running'?'paused':e(t.state)}" title="${e(t.id+' · '+t.title+' · '+taskState(p,t))}"></span>`).join('');
    return `<div class="project">
      <h2>${i('next',14)}<span title="${e(p.title)}">${e(p.title||'未命名项目')}</span></h2>
      <div class="meta"><strong>${p.host_closed?'工作台已关闭':e(label(p.status))}</strong><span>${e(label(p.provider))}${p.rounds>1?' · 第 '+e(p.rounds)+' 轮':''}</span></div>
    </div><div class="current"><h3 title="${e(caption)}">${e(caption)}</h3>
      <p title="${e(sub)}"><time>${e(time(p.updated))}</time>${e(sub)}</p></div>
    <div class="progress-cell"><div>${p.tasks.length?`<b>${done}</b> / ${p.tasks.length} <small>${waiting?waiting+' 项等待':'完成'}</small>`:'规划中'}</div>
      <div class="segments">${nodes}</div></div>
    <div class="calls" title="已用调用次数 / 本轮调用上限"><b>${e(p.calls??0)}</b> / ${e(p.limit??'—')}</div>`;
  }
  function render() {
    if(!data)return;
    const keys=new Set(), counts={all:data.projects.length};
    const sorted=data.projects.slice().sort((x,y)=>ranks.get(bucket(x))-ranks.get(bucket(y)));
    for(const p of sorted){
      const key=p.library+'/'+p.id,group=bucket(p);
      keys.add(key);counts[group]=(counts[group]||0)+1;
      let row=records.get(key);
      if(!row){
        row=document.createElement('article');
        row.className='watch-grid watch-row';
        row.innerHTML=`<div class="facts"></div>
          <button type="button" class="expand" aria-expanded="false"></button>
          <div class="watch-actions"><button type="button" class="view-log">看记录</button>
          <button type="button" class="open-work">打开 ${i('arrow',15)}</button></div><ol class="node-list" hidden></ol>`;
        const toggle=row.querySelector('.expand'),list=row.querySelector('.node-list');
        toggle.addEventListener('click',()=>{
          list.hidden=!list.hidden;toggle.setAttribute('aria-expanded',String(!list.hidden));
        });
        row.querySelector('.view-log').addEventListener('click',()=>Studio.watchLog(row.project));
        row.querySelector('.open-work').addEventListener('click',()=>Studio.openFromOverview?.(row.project));
        records.set(key,row);$('#rows').append(row);
      }
      row.querySelector('.expand').setAttribute('aria-label','展开或收起 '+p.title+' 的任务列表');
      row.querySelector('.open-work').setAttribute('aria-label','打开 '+p.title+' 所在工作台');
      row.querySelector('.open-work').title=p.host_closed?'打开工作台可能恢复任务并使用额度':p.choices?.length?'到工作台与主理人讨论产品取舍':'查看项目工作台';
      row.project=p;row.dataset.group=group;
      row.hidden=filter!=='all'&&filter!==group;
      const html=summary(p);
      const change=JSON.stringify(p.tasks);
      if(row.output!==html||row.snapshot!==change){
        row.snapshot=change;
        row.querySelector('.facts').innerHTML=html;
        row.querySelector('.node-list').innerHTML=p.tasks.length?p.tasks.map(t=>
          `<li><b>${e(t.id)}</b> <span>${e(t.title)}</span><em>${e(taskState(p,t))}</em></li>`
        ).join(''):'<li>项目正在准备中，尚未建立任务。</li>';
        row.output=html;
      }
    }
    for(const [k,row] of records)if(!keys.has(k)){row.remove();records.delete(k);}
    for(const button of $('#filters').children){
      const id=button.dataset.view;
      button.hidden=id==='other'&&!counts.other&&filter!==id;
      button.setAttribute('aria-pressed',String(filter===id));
      button.querySelector('b').textContent=counts[id]||0;
    }
    $('#blank').hidden=!!counts[filter];
    $('#blank').textContent=counts.all?'此状态下暂无项目。':'暂无可展示的项目。可先在工作台的项目列表中打开已有项目库。';
    $('#issues').innerHTML=data.issues.map(v=>`<p>${i('alert',15)} ${e(v.title)} · ${e(v.reason)}</p>`).join('');
  }
  $('#filters').addEventListener('click',event=>{
    const b=event.target.closest('button');
    if(b){filter=b.dataset.view;render();}
  });
  async function refresh(){
    if(pending||Studio.inProject||document.hidden)return;
    pending=true;
    try{
      const response=await fetch('/native/progress',{cache:'no-store',signal:AbortSignal.timeout(12000)});
      if(!response.ok)throw new Error();
      data=await response.json();
      render();
      $('#stamp').textContent='更新于 '+time(data.checked);
      $('#alert').textContent='';
      document.body.classList.remove('stale');
    }catch{
      document.body.classList.add('stale');
      $('#alert').textContent=data?'暂时无法刷新，仍显示上一次读取的记录。':'暂时无法读取本地记录，稍后会自动重试。';
      if(!data)$('#blank').textContent='等待本地工作台响应…';
    }finally{pending=false;}
  }
  $('#sync').addEventListener('click',refresh);
  setInterval(refresh,4000);
  refresh();
})();
