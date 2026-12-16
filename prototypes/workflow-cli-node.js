(() => {
  'use strict';
  const endpoint = '/workspace/node-cli';
  let active;
  const key = ({scope,owner,node}) => [scope,owner,node].join('/');
  const el = (tag,text,cls) => {
    const node=document.createElement(tag);
    if(text != null) node.textContent=text;
    if(cls) node.className=cls;
    return node;
  };
  const button = (text,run,cls='wb-node-button') => {
    const node=el('button',text,cls);
    node.type='button';
    node.addEventListener('click',run);
    return node;
  };
  async function request(target, params, action, signal) {
    const url=action ? endpoint : endpoint+'?'+new URLSearchParams({...target,...params});
    const response=await fetch(url,action ? {method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...target,...params,action})} : {cache:'no-store',signal});
    const data=await response.json();
    if(!response.ok) throw new Error(data.message || '节点请求失败');
    return data;
  }
  function record(entry) {
    const value=entry.body;
    const labels={prompt:'完整提示词',human:'人工补充',cli:'CLI',diagnostic:'诊断',status:'状态',recovery:'恢复检查点'};
    const responseType=value?.type;
    const isReply=entry.kind==='cli' && responseType==='assistant';
    const row=el('article',null,'wb-node-record');
    row.dataset.kind=isReply || responseType==='result' ? 'reply' : entry.kind;
    const stamp=new Date(entry.time.replace(' ','T')+'Z').toLocaleString('zh-CN',{hour12:false});
    row.append(el('small',stamp+' · #'+entry.seq+' · '+(isReply?'模型回复':labels[entry.kind] || entry.kind)));
    if(entry.kind!=='cli') {
      const text=typeof value==='string'?value:value?.text || JSON.stringify(value);
      if(entry.kind==='prompt') {
        const content=el('details');
        content.append(el('summary','展开原始提示词'),el('pre',text));
        row.append(content);
      } else row.append(el('p',text));
      return row;
    }
    if(responseType==='result' && typeof value.result==='string'){
      let reply=value.result;
      try{
        const data=JSON.parse(reply);
        reply=data.summary || data.reason || (data.modules && Array.isArray(data.modules) && data.modules.map(m=>m.title).join('、')) || reply;
      }catch{}
      row.append(el('p',reply.length>450?reply.slice(0,450)+'…':reply));
      if(reply!==value.result || reply.length>450){
        const full=el('details');
        full.append(el('summary','查看完整回复'),el('pre',value.result));
        row.append(full);
      }
      return row;
    }
    const labelsByType={'thread.started':'已建立 CLI 会话','turn.started':'正在处理任务','turn.completed':'本轮调用结束','turn.failed':'本轮调用失败'};
    if(labelsByType[responseType]) row.append(el('p',labelsByType[responseType]));
    if(value?.item){
      const tool=value.item;
      const phase=responseType==='item.started'?'开始':'完成';
      const desc={command_execution:'运行命令',file_change:'更新文件',mcp_tool_call:'调用工具',agent_message:'收到回复'};
      const label=desc[tool.type];
      if(label) row.append(el('p',phase+' · '+label+' '+(tool.command || tool.tool || tool.changes?.map(c=>c.path).join('、') || '')));
    }
    const parts=Array.isArray(value?.message?.content)?value.message.content:[];
    const text=parts.filter(p=>p.type==='text').map(p=>p.text || '').join('');
    if(text) row.append(el('p',text));
    if(!text || parts.some(p=>p.type!=='text')) {
      const detail=el('details');
      const titles={result:value.is_error?'CLI 调用失败':'CLI 已返回结果',
        control_request:'工具权限请求',system:'会话状态'};
      detail.append(el('summary',titles[responseType] || parts.find(x=>x.name)?.name || responseType || '详细记录'),
        el('pre',JSON.stringify(value,null,2)));
      row.append(detail);
    }
    return row;
  }
  const stageLabel=node=>{
    const parts=node.split(':');
    const labels={steward:'项目主理人',questions:'小组提问',review:'方案评估',plan:'任务编排',boundaries:'产品边界'};
    return parts.slice(1).map(v=>labels[v]||(/^[A-Z]$/.test(v)?v+' 组':v)).join(' · ');
  };
  function create(subject, entries) {
    const root=el('section',null,'wb-node-page');
    root.setAttribute('aria-label','节点会话工作区');
    const header=el('header',null,'wb-node-header');
    const heading=el('h2','节点会话');
    heading.tabIndex=-1;
    header.append(button('返回工作台',()=>document.dispatchEvent(new Event('se-node-close'))),heading,
      el('p',subject || '当前运行'));
    const grid=el('div',null,'wb-node-grid');
    const rail=el('aside',null,'wb-node-rail');
    const nav=el('nav',null,'wb-node-nav');
    nav.setAttribute('aria-label','阶段和任务');
    const groupLabel=el('label','并行小组','wb-node-group');
    const groups=el('select');
    groups.setAttribute('aria-label','并行小组');
    groupLabel.append(groups);
    rail.append(el('h3','阶段与任务'),nav,groupLabel);
    const detail=el('section',null,'wb-node-detail');
    const bar=el('header',null,'wb-node-detail-bar');
    const title=el('h3');
    const state=el('p','','wb-node-status');
    state.setAttribute('role','status');
    const filters=el('div',null,'wb-node-filters');
    const filter=el('select');
    filter.setAttribute('aria-label','筛选节点记录');
    filter.replaceChildren(...[['dialogue','对话记录'],['status','分支与复验进度'],['all','全部运行日志'],['prompt','提示词'],['reply','模型回复'],['human','人工补充']].map(([k,v])=>new Option(v,k)));
    const logs=el('div',null,'wb-node-log');
    logs.tabIndex=0;
    logs.setAttribute('aria-label','节点记录');
    logs.setAttribute('role','region');
    const tail=button('跳到最新',()=>{logs.scrollTop=logs.scrollHeight;});
    filters.append(filter,tail);
    bar.append(title,state,filters);
    const form=el('form',null,'wb-node-compose');
    const hint=el('p','','wb-node-hint');
    const input=el('textarea');
    input.setAttribute('aria-label','给此节点追加要求');
    input.setAttribute('aria-describedby','wb-node-compose-hint');
    input.placeholder='写给当前选中的节点或小组';
    input.required=true;
    input.maxLength=10000;
    hint.id='wb-node-compose-hint';
    const actions=el('div',null,'wb-node-actions');
    const send=el('button','追加要求','wb-node-button wb-node-primary');
    send.type='submit';
    const take=button('申请接管',()=>act('takeover'));
    const resume=button('交还并继续',()=>act('continue'));
    const outcome=el('p','','wb-node-outcome');
    outcome.setAttribute('role','status');
    const stop=button('停止本次调用',()=>{
      stopConfirm.hidden=false;
      stopYes.focus();
    });
    const stopConfirm=el('div',null,'wb-node-actions');
    stopConfirm.hidden=true;
    const stopYes=button('确认停止这个节点',()=>act('stop_call'));
    const stopNo=button('不停止',()=>{stopConfirm.hidden=true;stop.focus();});
    stopConfirm.append(el('span','只结束这次 CLI 调用，保留已写文件。不会自动重试。'),stopYes,stopNo);
    actions.append(send,take,resume,stop);
    const visit=button('打开节点对话与接管',()=>{
      const route=latest?.outcome;
      if(!route)return;
      if(active?.openDesk?.(route))return;
      const query=new URLSearchParams({discussion:route.job,ow:'graph',rid:route.run,node:route.task,panel:'chat'});
      location.assign('/?'+query);
    },'wb-node-button wb-node-primary');
    form.append(hint,input,actions,stopConfirm,outcome,visit);
    detail.append(bar,logs,form);
    grid.append(rail,detail);
    root.append(header,grid);
    let parent,chosen,after=0,timer,controller,visible=false,busy=false,reply;
    let latest;
    const drafts=new Map();
    const controls=new Map();
    function filterRows(){
      for(const row of logs.children){
        const kinds=filter.value==='dialogue'?['prompt','reply','human','recovery','status']:[filter.value];
        row.hidden=!!row.dataset.kind && filter.value!=='all' && !kinds.includes(row.dataset.kind);
      }
    }
    function updateActions(){
      const routed=latest?.outcome;
      visit.hidden=!routed;input.hidden=actions.hidden=!!routed;
      if(routed){
        visit.textContent=routed.active?'打开节点对话与接管':'查看节点对话与产物';
        hint.textContent=routed.active?'本页展示原始调用。打开节点对话可提问、追加要求或接管当前工作。':'这是历史记录，可查看该节点的对话、文件和实测结果。';
        stopConfirm.hidden=true;
        return;
      }
      const mayNote=(latest?.active===true || latest?.recovery_pending===true) && !latest?.stop_pending;
      stop.hidden=!latest?.stop_token;
      stop.disabled=busy;
      if(stop.hidden) stopConfirm.hidden=true;
      send.disabled=busy || !mayNote;
      input.disabled=!mayNote;
      take.hidden=!mayNote || latest.pending_takeover || latest.waiting;
      resume.hidden=!latest?.waiting;
      take.disabled=resume.disabled=busy;
      const text=!latest?'正在读取节点状态。':latest.stop_pending?'正在结束本次调用，先保留已有记录和文件。':
        latest.recovery_pending?'可以补充恢复要求；回主理人选择继续，才会从保留的节点重试。':
        !mayNote?'该节点现在没有运行中的调用。已结束的记录可以阅读，不能向它发送。':
        latest.waiting?'调用已停稳。你可接管工作区，完成后交还。':'追加要求不会中断当前调用，将带入该节点的后续调用。';
      if(hint.textContent!==text) hint.textContent=text;
    }
    function choose(entry,child){
      if(parent && chosen) drafts.set(key(chosen),input.value);
      clearTimeout(timer);
      controller?.abort();
      const sameParent=parent===entry;
      parent=entry;
      chosen={...entry.target,node:child || entry.target.node};
      latest=null;
      after=0;
      reply=null;
      title.textContent=entry.label+(child && child!==entry.target.node?' · '+stageLabel(child):'');
      state.textContent='正在读取节点记录…';
      outcome.textContent='';
      stopConfirm.hidden=true;
      logs.replaceChildren();
      logs.scrollTop=0;
      input.value=drafts.get(key(chosen)) || '';
      for(const [id,b] of controls) b.setAttribute('aria-current',id===key(entry.target)?'true':'false');
      if(!sameParent) groupLabel.hidden=true;
      updateActions();
      refresh();
    }
    function renderGroups(data){
      const options=[parent.target.node,...(data.children || [])];
      if(options.join()!==Array.from(groups.options,o=>o.value).join()){
        groups.replaceChildren(...options.map(v=>new Option(v===parent.target.node?'阶段总览':stageLabel(v),v)));
      }
      groups.value=chosen.node;
      groupLabel.hidden=options.length<2;
    }
    async function refresh(){
      clearTimeout(timer);
      if(!visible || !chosen || !root.isConnected) return;
      controller?.abort();
      const ctl=new AbortController(), target=chosen;
      controller=ctl;
      const expires=setTimeout(()=>ctl.abort(),12000);
      try{
        const data=await request(target,{after,parent:parent.target.node},null,ctl.signal);
        if(!visible || target!==chosen || ctl!==controller) return;
        latest=data;
        renderGroups(data);
        const status=data.stop_pending?'正在停止本次 CLI 调用':data.recovery_pending?'已停在恢复检查点':
          data.quiet_warning?'已有 '+data.quiet_seconds+' 秒没有 CLI 新事件 · 可查看日志或停止本次调用':
          data.waiting?'已停稳，可接管'+(data.workspace?' · '+data.workspace:''):
          data.pending_takeover?'接管已申请 · 等当前调用结束':data.active?'正在执行 · 记录实时更新':
          after || data.events?.length?'当前无运行中的调用 · 可查看历史记录':'这个节点还没有 CLI 记录';
        if(state.textContent!==status) state.textContent=status;
        const follow=after>0 && logs.scrollHeight-logs.scrollTop-logs.clientHeight<55;
        for(const entry of data.events || []){
          if(entry.seq<=after) continue;
          const parts=entry.kind==='cli' && entry.body?.type==='assistant' ? entry.body.message?.content : null;
          const fragment=Array.isArray(parts) && parts.every(p=>p.type==='text') ? parts.map(p=>p.text || '').join(''):'';
          if(fragment && reply && reply.sid===(entry.body.session_id || '') && logs.lastElementChild===reply.row){
            reply.row.lastElementChild.append(document.createTextNode(fragment));
          } else {
            const row=record(entry);
            logs.append(row);
            reply=fragment?{sid:entry.body.session_id || '',row}:null;
          }
          after=entry.seq;
        }
        filterRows();
        if(follow) logs.scrollTop=logs.scrollHeight;
        updateActions();
      }catch(error){
        if(visible && target===chosen && ctl===controller){
          latest=null;
          state.textContent=error.name==='AbortError'?'读取超时 · 正在重试':'同步中断 · 正在重试';
          updateActions();
        }
      }finally{
        clearTimeout(expires);
        if(ctl===controller && visible && target===chosen) timer=setTimeout(refresh,1500);
      }
    }
    async function act(action,message){
      if(busy || !chosen || latest?.outcome || (action==='note' && !latest?.active && !latest?.recovery_pending) ||
        (action==='stop_call' && !latest?.stop_token)) return;
      const target=chosen, call_token=latest?.stop_token;
      stopConfirm.hidden=true;
      busy=true;
      updateActions();
      try{
        await request(target,action==='stop_call'?{call_token}:{message},action);
        if(action==='note'){
          drafts.delete(key(target));
          if(target===chosen && input.value===message) input.value='';
        }
        if(target===chosen) outcome.textContent=action==='note'?'已登记到此节点。':action==='stop_call'?'已请求停止；等待候选文件保全。':'操作已记录。';
      }catch(error){
        if(target===chosen) outcome.textContent=error.message;
      }finally{busy=false;updateActions();refresh();}
    }
    groups.addEventListener('change',()=>choose(parent,groups.value));
    filter.addEventListener('change',filterRows);
    form.addEventListener('submit',e=>{e.preventDefault();if(input.value.trim()) act('note',input.value);});
    for(const item of entries){
      const b=button(item.label,()=>choose(item));
      controls.set(key(item.target),b);
      nav.append(b);
    }
    updateActions();
    return {root,choose,heading,
      show(host){if(root.parentNode!==host) host.replaceChildren(root); if(!visible){visible=true;refresh();}},
      leave(){visible=false;clearTimeout(timer);controller?.abort();}};
  }
  window.openWorkflowCliNode=(target,label,options={})=>{
    active?.leave();
    const entries=options.entries?.length ? options.entries : [{target,label}];
    const item=entries.find(x=>key(x.target)===key(target)) || {target,label};
    const identity=options.sessionKey && JSON.stringify([options.sessionKey,entries.map(x=>key(x.target))]);
    if(!identity || active?.identity!==identity){
      active=create(options.subject,entries);
      active.identity=identity;
      active.choose(item);
    } else if(options.explicitNode) active.choose(item);
    active.openDesk=options.openDesk;
    document.dispatchEvent(new Event('se-node-open'));
    active.heading.focus({preventScroll:true});
  };
  window.renderWorkflowCliPage=host=>active?.show(host);
  window.leaveWorkflowCliPage=()=>active?.leave();
})();
