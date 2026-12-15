(() => {
  'use strict';
  const panel = document.getElementById('cli-module');
  if (!panel) return;
  const by = id => document.getElementById('cli-'+id);
  const root = '/workspace/cli-runs';
  const captions = {planning:'主理人出案', developing:'开发和分支自测', integrating:'合并复验', delivered:'已交付', needs_attention:'需要处理'};
  const model = {visible:false, parent:null, key:null, run:null, seq:0, events:[], node:null, drawn:0, unseen:0, timer:null, sending:false};
  const make = (tag, content) => {const element=document.createElement(tag); if(content!==undefined) element.textContent=content; return element;};
  async function request(path, body) {
    const response = await fetch(path, body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || data.error?.message || '工作台操作失败');
    return data;
  }
  function showError(error) { by('notice').textContent=error?.message || ''; }
  async function loadRuns() {
    const data = await request(root);
    by('cli').textContent = data.cli.codex ? '已发现 Codex CLI' : '未找到 Codex CLI';
    const options = [new Option('新建运行',''), ...data.runs.map(run => {
      const version=run.next_version || run.versions.at(-1)?.name;
      return new Option((version && version!=='起点' ? version+' · ' : '')+run.goal.slice(0,48),run.id);
    })];
    by('runs').replaceChildren(...options);
    by('runs').value=model.key || '';
  }
  function current(run) {
    return run.phase === 'planning' ? 'plan' : run.phase === 'integrating' ? 'integration' : 'task-'+(run.index+1);
  }
  function nodes(run) {
    return [['plan','主理人'], ...run.tasks.map((task,index)=>['task-'+(index+1),task.title]), ['integration','集成验收'], ...(run.release_check ? [['release-check','交付复验']] : [])];
  }
  function nearBottom() {const view=by('timeline'); view.scrollTop=view.scrollHeight;}
  const followStatus = make('span');
  followStatus.id = 'cli-follow-status';
  followStatus.className = 'muted';
  followStatus.setAttribute('role','status');
  by('follow').closest('label').after(followStatus);
  function updateFollowStatus() {
    const label = by('follow').checked ? '' : '已暂停跟随' +
      (model.unseen ? ' · 此节点有 '+model.unseen+' 条新日志' : ' · 可继续查看旧记录');
    if (followStatus.textContent!==label) followStatus.textContent = label;
  }
  function setFollow(enabled) {
    by('follow').checked = enabled;
    if (enabled) { model.unseen=0; nearBottom(); }
    updateFollowStatus();
  }
  by('timeline').addEventListener('scroll', () => {
    const view = by('timeline');
    if (by('follow').checked && view.clientHeight>0 &&
        view.scrollHeight-view.scrollTop-view.clientHeight>32) setFollow(false);
  }, {passive:true});

  function logEntry(event) {
    const entry=make('article');
    entry.className='entry';
    const time=new Date(event.time.replace(' ','T')+'Z').toLocaleTimeString();
    const head=make('small', time+' · #'+event.seq+' · '+({prompt:'完整派发提示词',cli:'CLI',human:'人工操作',status:'进度',error:'错误',stdout:'输出',stderr:'诊断'}[event.kind] || event.kind));
    entry.append(head);
    if (event.kind === 'cli') {
      let info;
      try {info=JSON.parse(event.text);} catch {info={};}
      const item=info.item || {};
      const labels={'thread.started':'已建立或恢复会话','turn.started':'Agent 开始处理',
        'turn.completed':'本次 Agent 调用结束','turn.failed':'本次 Agent 调用失败','error':'CLI 报告异常'};
      const itemLabels={reasoning:'正在分析任务',file_change:'修改了工作区文件',
        todo_list:'更新了执行计划',mcp_tool_call:'调用了外部工具',web_search:'查找了资料',error:'CLI 报告异常'};
      const command=item.command?.replace(/^.*?\s(?:-Command|-lc)\s/i,'');
      const text=command ? '执行 '+command.slice(0,250)+(item.exit_code == null ? '' : ' · 退出码 '+item.exit_code) :
        item.text?.slice(0,350) || labels[info.type] || itemLabels[item.type] || 'CLI 事件';
      const details=make('details');
      const raw=item.command ? [item.command,item.aggregated_output].filter(Boolean).join('\n') :
        item.text || JSON.stringify(info,null,2);
      details.append(make('summary', text),make('pre',raw));
      entry.append(details);
    } else if (event.kind==='stderr') {
      const details=make('details');
      details.append(make('summary','查看原始诊断'),make('pre',event.text));
      entry.append(details);
    } else {
      entry.append(make(event.kind==='prompt' ? 'pre' : 'p',event.text));
    }
    return entry;
  }
  function drawTimeline(reset=false) {
    const view=by('timeline');
    if(reset) {view.replaceChildren(); model.drawn=0; model.unseen=0;}
    const selected=model.node || (model.run.release_check ? 'release-check' : current(model.run));
    let count=0;
    for (const event of model.events.slice(model.drawn)) {
      if(event.node===selected) {view.append(logEntry(event));count++;}
    }
    model.drawn=model.events.length;
    // An empty poll or another node's output must not move the reading position.
    if(by('follow').checked && (reset || count)) nearBottom();
    else if (!by('follow').checked && !reset) model.unseen+=count;
    updateFollowStatus();
  }

  function draw(previous) {
    const run=model.run;
    const selected=model.node || (run.release_check ? 'release-check' : current(run));
    by('title').textContent=run.goal;
    by('status').textContent=(run.waiting?(run.busy?'接管请求已记录，等待本次 CLI 停稳':'等待人工交还'):captions[run.status] || run.status)
      +(run.release_check ? ' · '+({running:'CLI 复验中',passed:'CLI 自动复验通过',failed:'CLI 复验需要处理'}[run.release_check.status] || '') : '')
      +(run.error?' · '+run.error:'')+(run.notice&&!run.waiting?' · '+run.notice:'');
    const flow=nodes(run);
    const activeIndex=flow.findIndex(([node])=>node===current(run));
    by('steps').replaceChildren(...flow.map(([node,label],index)=>{
      const progress=node==='release-check' ? '' : run.status==='delivered' || index<activeIndex ? ' · 已完成' : index===activeIndex ? ' · 当前' : '';
      const button=make('button',label+progress);
      button.setAttribute('aria-selected', String(selected===node));
      button.onclick=()=>{model.node=node; draw(node===selected? node : selected);};
      return button;
    }));
    by('node-title').textContent=(nodes(run).find(([node])=>node===selected)?.[1] || '节点')+' · 记录';
    by('assignment').textContent=selected.startsWith('task-') ? run.tasks[Number(selected.slice(5))-1]?.goal || '' : '';
    const canAct=run.status!=='delivered' && selected===current(run);
    by('note').hidden=!canAct;
    by('take').hidden=!canAct || run.waiting;
    by('continue').hidden=!canAct || !(run.waiting || !run.busy);
    by('continue').disabled=run.busy || model.sending;
    by('manual-review').hidden=!canAct || !run.manual_review_available;
    by('manual-release').disabled=!by('reviewed').checked || model.sending;
    by('handoff').textContent=run.status==='delivered' ? '本轮已交付。' : !canAct ? '切换到当前节点即可跟进。' :
      run.waiting&&!run.busy ? '现在可以在下方工作区手动修改。完成后交还，工作台会重新验证。' :
        '追加要求后，当前 CLI 调用结束时会把新要求发进同一会话。';
    const folder=selected.startsWith('task-') ? selected : 'product';
    const separator=run.workspace.includes('\\') ? '\\' : '/';
    by('workspace').textContent=run.workspace+separator+folder;
    by('iterate').hidden=run.status!=='delivered' || model.parent!==null;
    by('recheck-release').hidden=run.status!=='delivered';
    by('recheck-release').disabled=run.busy || model.sending;
    by('workspace').hidden=selected==='release-check';
    const versions=[];
    for(const [index, version] of run.versions.entries()) {
      if(index) versions.push(make('span','→'));
      const card=make('div'); card.className='version';
      card.append(make('strong',version.name),make('div',version.commit.slice(0,12)));
      if(version.goal) {
        const details=make('details');
        details.append(make('summary','本轮改动目标'),make('p',version.goal));
        card.append(details);
      }
      if(version.run_id && version.run_id!==run.id) {
        const link=make('a','查看该轮日志');
        link.href='/?cli=1&run='+version.run_id;
        link.onclick=event=>{event.preventDefault();select(version.run_id);};
        card.append(link);
      }
      for (const file of (version.files || [])) {
        const link=make('a',file); link.href=root+'/'+run.id+'/pdf?'+new URLSearchParams({path:file,commit:version.commit});
        link.target='_blank'; link.rel='noopener'; card.append(make('br'),link);
      }
      versions.push(card);
    }
    if(run.status!=='delivered' && run.parent_id) {
      const target=make('div',run.next_version+' · 进行中');
      target.className='version';
      versions.push(make('span','→'),target);
    }
    by('versions').replaceChildren(...versions);
    drawTimeline(previous!==selected);
  }
  async function refresh() {
    clearTimeout(model.timer);
    const key=model.key;
    if(!key || !model.visible) return;
    try {
      const result=await request(root+'/'+key+'?after='+model.seq);
      if(key!==model.key) return;
      const previous=model.node || (model.run && (model.run.release_check ? 'release-check' : current(model.run)));
      for(const event of result.events) {
        if(event.seq>model.seq) {model.events.push(event);model.seq=event.seq;}
      }
      model.run=result;
      by('run').hidden=false;
      draw(previous);
    } catch(error) {showError(error);}
    if(key===model.key && model.visible && (model.run?.status!=='delivered' || model.run.busy || model.run.events.length===500)) {
      model.timer=setTimeout(refresh,model.run?.busy ? 900 : 3000);
    }
  }
  function select(key) {
    clearTimeout(model.timer);
    Object.assign(model,{parent:null,key:key || null, run:null, seq:0, events:[], node:null, drawn:0, unseen:0});
    by('run').hidden=true;
    renderForm();
    by('runs').value=key || '';
    by('timeline').replaceChildren();
    updateFollowStatus();
    by('input').value='';
    by('reviewed').checked=false;
    showError();
    const url=new URL(location.href);
    if(key) url.searchParams.set('run',key); else url.searchParams.delete('run');
    history.replaceState(null,'',url);
    refresh();
  }
  function renderForm() {
    const base=model.parent;
    by('new').hidden=Boolean(model.key) && !base;
    by('base').hidden=!base;
    by('base').textContent=base ? '从 '+base.version.name+' · '+base.version.commit.slice(0,12)+' 继续' : '';
    by('cancel-base').hidden=!base;
    by('submit').textContent=base ? '启动下一轮' : '启动本地 CLI';
    by('iterate').hidden=Boolean(base) || model.run?.status!=='delivered';
  }
  async function act(action,text) {
    if(model.sending) return false;
    model.sending=true;
    try {
      showError();
      await request(root+'/'+model.key,{action,text,node:current(model.run)});
      return true;
    } catch(error) {showError(error);return false;}
    finally {model.sending=false;refresh();}
  }
  by('runs').onchange=event=>select(event.target.value);
  by('new').onsubmit=async event=>{
    event.preventDefault();
    const button=by('submit');button.disabled=true;
    try {
      const run=await request(root,{goal:by('goal').value,hold:by('hold').checked,parent_id:model.parent?.id});
      by('goal').value='';
      by('hold').checked=false;
      select(run.id);
      await loadRuns();
    } catch(error) {showError(error);}
    finally {button.disabled=false;}
  };
  by('note').onsubmit=async event=>{event.preventDefault();if(await act('note',by('input').value)) by('input').value='';};
  by('take').onclick=()=>act('takeover');
  by('continue').onclick=()=>act('continue');
  by('recheck-release').onclick=()=>{
    const previous=model.node;
    model.node=null;
    if(previous) draw(previous);
    act('recheck_release');
  };
  by('reviewed').onchange=()=>{by('manual-release').disabled=!by('reviewed').checked;};
  by('manual-release').onclick=async ()=>{
    if(by('reviewed').checked && await act('manual_release')) by('reviewed').checked=false;
  };
  by('latest').onclick=()=>setFollow(true);
  by('follow').onchange=()=>setFollow(by('follow').checked);
  by('iterate').onclick=()=>{
    const run=model.run;
    if(run?.status!=='delivered') return;
    model.parent={id:run.id,version:run.versions.at(-1)};
    showError();
    renderForm();
    by('goal').focus();
  };
  by('cancel-base').onclick=()=>{model.parent=null;renderForm();};
  function visibility(visible) {
    model.visible=visible;
    if (!visible) {clearTimeout(model.timer);return;}
    const key=new URLSearchParams(location.search).get('run') || model.key;
    if (!model.run || key!==model.key) select(key);
    else {
      const url=new URL(location.href);
      url.searchParams.set('run',key);
      history.replaceState(null,'',url);
      refresh();
    }
    loadRuns().catch(showError);
  }
  document.addEventListener('se-cli-visibility',event=>visibility(event.detail));
  visibility(!panel.classList.contains('hidden'));
})();
