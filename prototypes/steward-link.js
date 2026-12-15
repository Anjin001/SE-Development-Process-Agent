/* Primary workspace: one conversation, with inspectable execution milestones. */
window.createStewardLink = function ({q,el,action,get,post,open,modelMode,executionBackend,limits,existingProject,visibleConfirmation,openProject,openTaskThread,openDocument,editSpec,openLocations,onJobChange,canContinue,notify,startNew,views,dialog}) {
  const small = message => el('p',message,'text-xs text-slate-600 leading-relaxed');
  const strong = message => el('strong',message,'text-sm text-slate-900');
  const line = (...items) => {const node=el('div',null,'flex flex-wrap items-center gap-2'); node.append(...items); return node;};
  const field = (label, initial, multiline=false) => {
    const wrap=el('label',label,'block text-xs text-slate-700 space-y-1');
    const input=el(multiline?'textarea':'input',null,'w-full bg-white border border-slate-300 rounded-md px-3 py-2 text-sm text-slate-900');
    input.value=initial || ''; wrap.append(input); return [wrap,input];
  };
  const phases = [
    ['groups','分组'],['race','出案'],['evaluate','评审'],['merge','整合'],['discussion','讨论收敛'],
    ['decisions','定规则'],['confirm','需求规格'],['plan','编排'],['start','开工'],['develop','开发'],['delivery','交付'],
  ];
  const statuses = {running:'运行中',pausing:'正在收尾',paused:'已暂停',gate:'等你选定的确认点',
                    failed:'执行遇到问题',completed:'已交付',cancelled:'已停止'};
  const gateLabels = {spec:'发布需求规格前',plan:'开始开发前',verification:'集成验收时',delivery:'交付前',discussion:'讨论检查点'};


  let selected=null, busy=false, syncing=false, visible=false, refreshFailed=false, history=[], shown=null;
  const query = new URLSearchParams(location.search);
  const linkedDiscussion=query.get('discussion');
  let picked=linkedDiscussion || '', jobFingerprint='', canReplan=false;
  const defaultGates = ['spec','plan'];
  const emptyLocations = {directory:'',delivery_directory:'',repository_intent:null};
  const cfg = {gates:[...defaultGates],group_count:0,parallel:0,race_parallel:3,prompts:[],mode:'auto',guidance:'',...emptyLocations};
  const buttons=el('div',null,'sw-project-actions');
  function remember(id){
    picked=id;
    const url=new URL(location.href);
    if(id){url.searchParams.set('discussion',id);url.searchParams.delete('new');}
    else {url.searchParams.delete('discussion');url.searchParams.set('new','1');}
    window.history.replaceState(null,'',url);
  }
  function resetChat(){
    selection++;selected=null;cfg.gates=[...defaultGates];Object.assign(cfg,emptyLocations);
    remember('');input.value='';messageContent('');render();
  }
  const newButton=action('新对话',startNew);
  const historyPicker=el('select',null,'text-xs border border-slate-200 bg-white rounded-md px-2 py-2 max-w-xs');
  historyPicker.setAttribute('aria-label','历史对话');
  historyPicker.onchange=()=> { if(historyPicker.value) select(historyPicker.value); };
  const adopt=action('接管当前项目',()=>send('接管当前项目',null,true));
  const discussButton=action('用当前草案开始讨论',()=>startFromDrafts());
  const mapPanel=el('section',null,'sw-empty-canvas');
  const emptyTitle=el('h2','方案版本');
  const mapHint=small('');
  const waitingMap=el('ol',null,'sw-empty-flow');
  for(const label of ['独立出案','讨论收敛','方案定稿']) waitingMap.append(el('li',label));
  const begin=action('输入项目需求',()=>{showPane('chat');input.focus();},true);
  const emptyContent=el('div',null,'sw-empty-content');
  emptyContent.append(emptyTitle,mapHint,waitingMap,begin);
  mapPanel.append(emptyContent);
  buttons.append(historyPicker,newButton,action('代码仓库与交付位置',()=>openLocations(selected?.project_id || null)),
    adopt,discussButton);
  const progress=el('section',null,'sw-progress');
  const locationSummary=el('div',null,'sw-location-summary');
  locationSummary.hidden=true;
  const log=el('details',null,'border border-slate-200 rounded-xl bg-white p-4 text-xs text-slate-600');
  const eventView=el('ul',null,'ml-4 mt-2 list-disc space-y-1');
  log.append(el('summary','执行记录','font-semibold cursor-pointer'), eventView);
  const overview=el('div',null,'sw-stages');
  let overviewKey='';
  let activeKey='';
  const activity=el('div',null,'space-y-1');
  activity.setAttribute('role','status');
  const taskList=el('div',null,'text-xs text-slate-600 space-y-1');
  const controls=line();
  const returnCard=el('section',null,'rounded-lg border border-amber-300 bg-amber-50 p-4 space-y-2');
  returnCard.setAttribute('aria-label','任务分解给方案主理人的反馈');
  let displayedReturn='', displayedMessages='';
  const counts=el('div',null,'sw-runtime-counts');
  counts.append(taskList);
  const conversation=el('section',null,'sw-conversation');
  const msgs=el('div',null,'sw-messages');
  msgs.style.overflowAnchor='auto';
  conversation.append(msgs);
  const {row:compose, input, button:sendBtn}=views.composer(value=>send(value));
  const alert=el('p',null,'text-sm text-rose-700'); alert.setAttribute('role','alert'); alert.hidden=true;
  const composeArea=el('div',null,'sw-compose');
  input.rows=3;
  compose.classList.add('sw-compose-row');
  composeArea.append(compose,alert);
  conversation.append(composeArea);

  const summaryBox = el('details',null,'border border-slate-200 rounded-xl bg-white p-4 text-xs text-slate-600');
  summaryBox.append(el('summary','查看综合方案、工作流和交付','font-semibold cursor-pointer'));
  const summaryBody=el('div',null,'space-y-2 mt-3'); summaryBox.append(summaryBody);
  const advanced=el('details',null,'border border-slate-200 rounded-xl bg-white p-4 text-xs text-slate-600');
  advanced.append(el('summary','高级设置 · 可选','font-semibold cursor-pointer'));
  let savingGates = false;
  const {bar:gateBar, inputs:gateInputs}=views.gates({
    title:'流程确认门禁', options:Object.entries(gateLabels), selected:cfg.gates,
    change(key, checked) {
      cfg.gates = checked ? [...new Set([...cfg.gates, key])] : cfg.gates.filter(item => item !== key);
      if (selected) updateGates();
    },
  });
  const settings=el('div',null,'pt-3 space-y-3');
  settings.append(small('这些设置用于新对话或从需求重新出案。'));
  const [groupWrap,groupCount]=field('分组数（0 代表自动）','0');
  groupCount.type='number';groupCount.min=0;groupCount.max=5;groupCount.oninput=()=>cfg.group_count=Number(groupCount.value);
  const [raceWrap,raceParallel]=field('出案并发上限','3');
  raceParallel.type='number'; raceParallel.min=1; raceParallel.max=5;
  raceParallel.oninput=()=>cfg.race_parallel=Number(raceParallel.value);
  const [parallelWrap,parallel]=field('开发并发上限（0 代表自动）','0');
  parallel.type='number';parallel.min=0;parallel.max=6;parallel.oninput=()=>cfg.parallel=Number(parallel.value);
  const type=el('select',null,'text-xs bg-white border border-slate-300 rounded px-2 py-2');
  for (const [id,title] of [['auto','自动 · 已接入模型时真实开发'],['mock','离线演示 · 不写源码'],['real','真实开发 · 需要模型 API']]) {
    const opt=el('option',title); opt.value=id; type.append(opt);
  }
  type.setAttribute('aria-label','开发模式');
  type.onchange=()=>cfg.mode=type.value;
  const [prefWrap,pref]=field('给主理人的流程偏好','',true);
  pref.placeholder='比如：A 组偏最小版本，B 组偏可维护性；把接口验证放在开发前。';
  pref.oninput=()=>cfg.guidance=pref.value;
  const routes=el('div',null,'grid grid-cols-1 sm:grid-cols-2 gap-3 mt-2');
  const promptFields=[];
  for(let i=0;i<5;i++){
    const [wrap,f]=field(String.fromCharCode(65+i)+' 组的提示词覆盖（可留空）','',true);
    f.rows=2; f.oninput=()=>{cfg.prompts=promptFields.map(r=>r.value);}; promptFields.push(f); routes.append(wrap);
  }
  const prompts=el('details',null,'space-y-2');
  prompts.append(el('summary','分组提示词覆盖','cursor-pointer'),routes);
  const generated=el('div',null,'space-y-2');
  const modeWrap = el('label','开发模式','block text-xs text-slate-700 space-y-1');
  type.className = 'block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs';
  modeWrap.append(type);
  const grid = el('div',null,'grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3');
  grid.append(groupWrap,raceWrap,parallelWrap,modeWrap);
  const scheduling = el('div',null,'rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2');
  scheduling.append(strong('分组与并发'),grid);
  const output = el('div',null,'rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2');
  output.append(strong('流程偏好'),prefWrap);
  const groupPrompts = el('div',null,'rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2');
  groupPrompts.append(prompts,generated);
  settings.append(scheduling,output,groupPrompts,
    line(action('从已确认方案编排并单步',()=>send('从任务编排开始，单步调试','replan_manual')),
      action('从需求重新出案',()=>restart()),action('打开任务分解',()=>open('task-planner'))));
  advanced.append(settings);
  advanced.append(gateBar);
  const root=el('div',null,'sw-workspace');
  const projectTitle=el('h2',null,'sw-title');
  const workflowLink=action('开发工作流',()=>openProject(selected.project_id));
  workflowLink.classList.add('sw-workflow-link');
  const projectBar=el('div',null,'sw-project-bar');
  projectBar.append(projectTitle,buttons);
  const runtime=el('section',null,'sw-runtime');
  const hasReturn=el('div',null,'sw-return-summary');
  const returnLabel=small('');
  const readReturn=action('查看修订记录',()=>{
    if (rooms) switchView('rooms','returns');
    else {
      showPane('activity',true);
      runtime.scrollTop=0;
    }
  });
  hasReturn.append(returnLabel,readReturn);
  runtime.append(counts,returnCard,log,summaryBox,advanced);
  const versionPanel=el('section',null,'sw-version-panel dp-board');
  const versionEmpty=small('点击画布上的版本，查看这个版本的讨论、方案和改动。');
  versionEmpty.classList.add('sw-version-empty');
  versionPanel.append(versionEmpty);
  const panes={chat:conversation,version:versionPanel,activity:runtime};
  const tabs=new Map();
  const dock=el('aside',null,'sw-dock');
  dock.setAttribute('aria-label','主理人和版本详情');
  const dockNav=el('nav',null,'sw-dock-nav');
  dockNav.setAttribute('aria-label','工作台面板');
  let currentPane='chat';
  function showPane(name,reveal=false) {
    currentPane=name;
    for (const [key,tab] of tabs){
      panes[key].hidden=key!==name;
      tab.setAttribute('aria-pressed',String(key===name));
    }
    if(name==='chat') msgs.scrollTop=msgs.scrollHeight;
    if(reveal && dock.getBoundingClientRect().top>=window.innerHeight-48)
      dock.scrollIntoView({block:'start',behavior:'smooth'});
  }
  for(const [key,label] of [['chat','主理人'],['version','版本详情'],['activity','运行记录']]){
    const tab=el('button',label);
    tab.type='button';
    panes[key].id='sw-pane-'+key;
    tab.setAttribute('aria-controls',panes[key].id);
    tab.addEventListener('click',()=>showPane(key));
    tabs.set(key,tab);
    dockNav.append(tab);
  }
  dock.append(dockNav,...Object.values(panes));
  const discussion = window.createDiscussionLink?.({submit:submitDiscussion, pause:()=>send('暂停','pause'),
    openJob:async id=>{await select(id);loadHistory();},
    openDocument:openDocument || (()=>open('review-synthesis')),
    inspector:versionPanel,
    onInspect:()=>{
      versionEmpty.hidden=true;
      versionPanel.scrollTop=0;
      showPane('version',true);
      versionPanel.querySelector('.dp-inspector-head h3')?.focus({preventScroll:true});
    },
    onClose:()=>{
      versionEmpty.hidden=false;
      if(currentPane==='version') showPane('chat');
    },
    loadVersion:(project,spec,version)=>get('/preview/projects/'+project+'/specifications/'+spec+'/versions/'+version+'/handoff')});
  const canvas=el('div',null,'sw-canvas');
  canvas.append(mapPanel);
  if(discussion) canvas.append(discussion.root);
  const main=el('div',null,'sw-main');
  main.append(canvas,dock);
  const rooms = window.createProjectConversations?.({el,get,dialog,submit:submitDiscussion,steward:conversation,openTaskThread,
    openBranch:select,
    askSteward: async (id,message) => {
      if (busy || savingGates) throw new Error('正在同步，请稍后提交。');
      busy = true;
      try {
        const data = await post('/workspace/steward/' + id + '/chat',{message});
        if (selected?.id === id) selected = data;
        return data;
      } finally {busy = false; render();}
    },
    openVersion:(pid,spec,version)=>get('/preview/projects/'+pid+'/specifications/'+spec+'/versions/'+version+'/handoff'),
    openPlan:()=>open('task-planner')});
  const modeNav = el('nav',null,'sw-mode-navigation');
  modeNav.setAttribute('aria-label','项目工作台视图');
  const roomButton = el('button','项目会话');
  const boardButton = el('button','方案版本图');
  const productButton = el('button','产品版本图');
  const productGraph = el('section',null,'sw-product-versions');
  productGraph.setAttribute('aria-label','产品版本图');
  productGraph.hidden=true;
  let viewMode = 'board';
  function switchView(mode, channel, reveal=false) {
    viewMode = mode;
    if (!rooms) return;
    const chat = mode==='rooms';
    roomButton.setAttribute('aria-pressed',String(chat));
    boardButton.setAttribute('aria-pressed',String(mode==='board'));
    productButton.setAttribute('aria-pressed',String(mode==='product'));
    rooms.root.hidden = !chat;
    main.hidden = mode!=='board';
    productGraph.hidden = mode!=='product';
    if (chat) {
      rooms.mountSteward();
      if (channel) rooms.channel(channel);
      if (reveal) requestAnimationFrame(()=>rooms.reveal());
    } else if(mode==='board') {
      dock.insertBefore(conversation,versionPanel);
      showPane(currentPane);
    }
  }
  roomButton.type = boardButton.type = productButton.type = 'button';
  roomButton.onclick = ()=>switchView('rooms');
  boardButton.onclick = ()=>switchView('board');
  productButton.onclick = ()=>switchView('product');
  modeNav.append(boardButton,productButton,roomButton);
  if (rooms) projectBar.append(modeNav);
  const progressActions=el('div',null,'sw-progress-actions');
  const actionStatus=small('');
  actionStatus.setAttribute('role','status');
  actionStatus.hidden=true;
  progressActions.append(controls,workflowLink);
  progress.append(activity,progressActions,actionStatus,hasReturn,locationSummary);
  root.append(projectBar,overview,progress,main);
  if (rooms) root.append(rooms.root);
  root.append(productGraph);
  let shownProductGraph;
  function renderProductGraph(job) {
    const signature=JSON.stringify([job?.id,job?.runs,job?.releases,job?.execution?.nodes]);
    if(signature===shownProductGraph) return;
    shownProductGraph=signature;
    const runs=[...(job?.runs || [])].reverse();
    const byRun=new Set(runs.map(run=>run.id));
    const releases=new Map((job?.releases || []).map(item=>[item.run_id,item]));
    const children=new Map();
    for(const run of runs){
      const parent=byRun.has(run.parent_run) && run.parent_run!==run.id ? run.parent_run : null;
      if(!children.has(parent)) children.set(parent,[]);
      children.get(parent).push(run);
    }
    productGraph.replaceChildren(el('h2','产品版本图','font-bold'));
    if(job?.execution?.nodes?.length && job.run_id && window.openWorkflowCliNode && (job.execution_backend || executionBackend?.())==='codebuddy'){
      const board=el('div',null,'grid gap-2 my-3');
      board.style.gridTemplateColumns='repeat(auto-fit,minmax(min(100%,210px),1fr))';
      const states={running:'执行中',review:'复核中',waiting:'等待前置',blocked:'受阻',ready:'待派发',failed:'待修复',done:'已通过'};
      for(const n of job.execution.nodes){
        const b=el('button',null,'rounded-lg border p-3 text-left bg-white');
        b.style.borderLeft='4px solid '+({done:'#16a34a',running:'#2563eb',failed:'#dc2626',review:'#d97706'}[n.state]||'#cbd5e1');
        b.append(strong(n.id+' · '+n.title),el('p',(states[n.state]||n.state)+(n.attempts?' · 第 '+n.attempts+' 次':'')));
        if(n.step && n.state!=='done') b.append(small(n.step));
        b.append(el('p','提示词、日志与接管 →','text-blue-600 text-xs mt-2'));
        b.onclick=()=>window.openWorkflowCliNode({scope:'task',owner:job.run_id,node:n.id},n.title);
        board.append(b);
      }
      productGraph.append(board);
    }
    if(!runs.length){
      productGraph.append(small('开工后这里会显示执行版本与交付记录。'));
      return;
    }
    function branch(parent) {
      const list=el('ul',null,'sw-product-branch');
      for(const run of children.get(parent) || []){
        const row=el('li');
        const release=releases.get(run.id);
        const version=run.product_version;
        const title=version?.number ? '产品 v'+version.number : run.id;
        const node=el('article',null,'sw-product-version');
        node.append(strong(title),small(release?'已交付':({completed:'已验收',active:'执行中',stopped:'已停止'})[run.state] || '已归档'));
        node.append(el('p',version?.goal || '计划 v'+run.plan_version));
        if(release){
          if(release.git_commit) node.append(small('交付提交 '+release.git_commit.slice(0,12)));
          node.append(action('查看本版交付',()=>{
            switchView('rooms','releases');
            rooms.showRelease(release);
          }));
        }
        row.append(node);
        if(children.has(run.id)) row.append(branch(run.id));
        list.append(row);
      }
      return list;
    }
    productGraph.append(branch(null));
  }
  showPane('chat');
  if (rooms) {
    const room = query.get('room');
    switchView(query.get('view')==='conversations'?'rooms':'board',
      ['releases','returns','handoff','steward','exchange'].includes(room) ? room : undefined);
  }

  function pendingQuestion(job){
    if(job?.status!=='gate' || job.gate!=='spec')return '';
    if(job.spec_return) return job.spec_return.question || '';
    // Older servers expose the clarification in chat but omit the return record.
    if(!job.events?.some(e=>e.title==='主理人正在按任务分解意见修改方案'))return '';
    const last=job.messages?.filter(m=>m.role==='steward').at(-1)?.text || '';
    return /[？?]$/.test(last.trim()) ? last.split('\n').at(-1).trim() : '';
  }

  function focusSteward(){
    if(viewMode==='rooms') rooms?.channel('steward');
    else showPane('chat',true);
    input.focus();
  }
  function actionFeedback(value){
    actionStatus.textContent=value || '';
    actionStatus.hidden=!value;
  }
  function messageContent(value){
    alert.textContent=value || '';
    alert.hidden=!value;
    actionFeedback(value);
    if(value)notify(value);
  }
  function elapsed(seconds){
    const n=Math.max(0,Math.floor(seconds || 0)); return n<60?n+' 秒':Math.floor(n/60)+' 分 '+n%60+' 秒';
  }
  async function send(raw,command=null,takeover=false,settings=null){
    const needsAnswer=pendingQuestion(selected) && (!selected.spec_return || !existingProject()?.specification ||
      selected.spec_return.version===existingProject().specification.version);
    if(needsAnswer && (command==='continue' || (!command && /^(继续|确认|重试)[。！! ]*$/.test(raw.trim())))){
      messageContent(pendingQuestion(selected));input.focus();return;
    }
    if(!command && needsAnswer &&
       !/^(继续|确认|重试)$/.test(raw.trim()) && !/[?？]$/.test(raw.trim())) command='revise';
    if(busy || savingGates) return messageContent('上一条操作正在提交，请稍候。');
    if(!raw.trim())return;
    if(selected && (command==='retry' || command==='continue' || /^(?:继续|开始|同意|确认|通过|确认继续|继续推进|继续未完成的?任务|继续剩余任务|继续派发|恢复运行)[。！! ]*$/.test(raw.trim()))
        && !canContinue()) return messageContent('请先回到对应栏目保存手动修改，再继续。');
    const maxBytes = limits()?.max_input_bytes;
    if (maxBytes && new TextEncoder().encode(raw.trim()).length > maxBytes) return messageContent('输入超过 '+maxBytes.toLocaleString()+' 字节（UTF-8）。');
    const project=takeover?existingProject():null;
    const currentConfirmation=selected?.confirmation;
    const visible=currentConfirmation ? visibleConfirmation(selected.gate,selected.project_id) : {};
    const checkpointAction = command === 'continue' || command === 'retry';
    if (checkpointAction && currentConfirmation && visible.id &&
        (visible.id!==currentConfirmation.id || visible.version!==currentConfirmation.version)) {
      return messageContent('当前查看的版本和待确认版本不同。请核对 v'+currentConfirmation.version+' 后再确认。');
    }
    const confirmation=currentConfirmation || {};
    const submittingSettings = !selected || takeover || command === 'redo';
    busy=true; messageContent('');
    if (checkpointAction) actionFeedback('正在提交「'+raw+'」…');
    render();
    try {
      const value=takeover
        ? await post('/workspace/steward',{project_id:project?.id,settings:cfg})
        : selected ? await post('/workspace/steward/'+selected.id+'/chat',{message:raw,command,settings,confirmation})
        : await post('/workspace/steward',{markdown:raw,settings:{...cfg,discussion_mode:'poker'}});
      remember(value.id); selected=value; refreshFailed=false;
      if (submittingSettings) displaySettings(value.settings);
      if(command && ['continue','retry','pause'].includes(command)){
        const note=value.messages?.at(-1);
        const feedback=value.error || (note?.role==='steward' ? note.text : statuses[value.status]);
        actionFeedback(feedback);
        notify(feedback);
      }
      if(raw===input.value)input.value='';
      loadHistory();
      return value;
    }catch(err){
      if(command==='apply_spec_edit')throw err;
      messageContent(err.message);
    }
    finally{busy=false; render();}
  }
  function openSpecEdit(projectId) {
    if (selected?.project_id !== projectId) return messageContent('请先打开这个项目的主理人对话。');
    const jobId = selected.id;
    return editSpec(projectId, changes => {
      if (selected?.id !== jobId) throw new Error('当前项目已切换。请重新打开原项目后再应用草稿。');
      return send('应用手动修改后的方案', 'apply_spec_edit', false, {project_id:projectId,...changes});
    });
  }
  async function restart(){
    if(!selected || busy) return;
    if(['running','pausing'].includes(selected.status)){messageContent('先在对话中暂停，再用这些设置重跑。');return;}
    await send('按高级设置重新运行','redo',false,cfg);
  }
  async function updateGates() {
    if (!selected || savingGates) return;
    const id = selected.id;
    const previous = selected.settings.gates;
    savingGates = true;
    render();
    try {
      const updated = await post('/workspace/steward/' + id + '/gates', {gates:cfg.gates});
      if (selected?.id === id) {
        selected = updated;
        cfg.gates = updated.settings.gates;
      }
    } catch (error) {
      if (selected?.id === id) {
        cfg.gates = previous;
        messageContent(error.message);
      }
    } finally {
      savingGates = false;
      render();
    }
  }
  function displaySettings(settings) {
    Object.assign(cfg, settings);
    groupCount.value = cfg.group_count;
    raceParallel.value = cfg.race_parallel;
    parallel.value = cfg.parallel;
    type.value = cfg.mode;
    pref.value = cfg.guidance;
    promptFields.forEach((field, index) => { field.value = cfg.prompts[index] || ''; });
  }

  let selection = 0;
  async function select(id) {
    const request = ++selection;
    try {
      const data = await get('/workspace/steward/' + id);
      if (request !== selection || busy || savingGates) return;
      selected = data;
      remember(id);
      displaySettings(data.settings);
      render();
    } catch (error) {
      if (request === selection) messageContent(error.message);
    }
  }
  async function submitDiscussion(id, payload) {
    if (busy || savingGates) throw new Error('正在同步，请稍后提交。');
    busy = true;
    try {
      const value = await post('/workspace/steward/' + id + '/discussion', payload);
      if (selected?.id === id) selected = value;
      return value;
    } finally {
      busy = false;
      render();
    }
  }
  async function startFromDrafts() {
    const project = existingProject();
    if (busy || savingGates || !project || (project.drafts || []).length < 2) return;
    busy = true;
    messageContent('');
    render();
    try {
      const value = await post('/workspace/steward', {source_project_id: project.id,
        settings: {discussion_mode: 'poker', gates: [...defaultGates]}});
      remember(value.id);
      selected = value;
      displaySettings(value.settings);
      refreshFailed = false;
      loadHistory();
    } catch (error) {
      messageContent(error.message);
    } finally {
      busy = false;
      render();
    }
  }
  async function loadHistory(){
    try{
      const index=await get('/workspace/steward');
      history=index.items;
      canReplan=index.team_plan===true;
      render();
      const empty=el('option','历史对话');empty.value=''; historyPicker.replaceChildren(empty);
      for(const item of history){const opt=el('option',item.title.slice(0,32)+' · '+(statuses[item.status] || item.status));opt.value=item.id;historyPicker.append(opt);}
      historyPicker.value=selected?.id || '';
    }catch(err){messageContent(err.message);}
  }
  function render(){
    const s=selected;
    const repository=s?.project_id?s.target?.repo:cfg.directory;
    const delivery=s?.project_id?s.target?.delivery_directory:cfg.delivery_directory;
    const locations=s?.project_id
      ? ['代码仓库 '+(repository || '未选择'),'交付目录 '+(delivery || '未选择')]
      : [repository && '本项目拟用仓库 '+repository,delivery && '本项目拟用交付目录 '+delivery].filter(Boolean);
    const locationKey=locations.join('\n');
    if(locationSummary.dataset.paths!==locationKey){
      locationSummary.dataset.paths=locationKey;
      locationSummary.replaceChildren(...locations.map(small));
      locationSummary.hidden=!locations.length;
    }
    input.placeholder=pendingQuestion(s)?'回复你的选择，主理人将据此修订方案':'告诉主理人你的需求或修改意见';
    historyPicker.value=s?.id || '';
    const handoff=s?.spec_return;
    const question=pendingQuestion(s);
    const pastReturn=s?.events?.filter(e=>['编排复核已退回方案','任务分解已将具体问题交回方案主理人'].includes(e.title)).at(-1);
    const chatReturn=s?.messages?.filter(m=>m.role==='steward' && m.text.startsWith('编排时发现方案需要取舍：')).at(-1);
    const reason=handoff?.reason || pastReturn?.detail || chatReturn?.text;
    const signature=JSON.stringify([s?.id,handoff,reason,question]);
    if(signature!==displayedReturn){
      displayedReturn=signature;
      const inheritance=handoff?.kind==='inheritance';
      const revision=inheritance || ['revision','manual_revision'].includes(handoff?.kind);
      const returnedTitle=inheritance?'沿用已确认方案':revision?'本项目迭代':'任务分解退回方案';
      hasReturn.hidden=!reason && !question;
      returnLabel.textContent=returnedTitle+(handoff?.revised_version?(inheritance?' · 已生成草稿 v':' · 已修订为 v')+handoff.revised_version:' · '+(question?'等待答复':'已记录具体问题'));
      returnCard.hidden=hasReturn.hidden;
      returnCard.replaceChildren();
      if(reason || question){
        const from=handoff?.source_version ? ' · 原方案 v'+handoff.source_version : '';
        returnCard.append(strong(returnedTitle+from),small(question || reason));
        if(handoff?.revised_version){
          returnCard.append(strong((inheritance?'已生成草稿 v':'已修订为方案 v')+handoff.revised_version));
          for(const change of handoff.changes || []) returnCard.append(small(change));
        }else if(question){
          if(reason && reason!==question){const details=el('details');details.append(el('summary',revision?'查看原始修改要求':'查看编排退回原文'),small(reason));returnCard.append(details);}
        }else{
          returnCard.append(small(handoff?.pending?'已交给主理人修订。':
            handoff?'等待修改方案。':'历史退回记录 · 这次记录没有关联的修订回执。'));
        }
      }
    }
    const fingerprint=JSON.stringify([s?.id,s?.project_id,s?.stage,s?.status,s?.gate,s?.settings.gates,s?.run_id]);
    if(fingerprint!==jobFingerprint){
      jobFingerprint=fingerprint;
      queueMicrotask(()=>onJobChange?.());
    }
    const index=s?phases.findIndex(([key])=>key===s.stage):-1;
    const firstMessage=s?.messages?.find(message=>message.role==='user')?.text || '';
    const projectName=firstMessage.match(/^#{1,3}\s+([^\n]+)/)?.[1].trim() ||
      s?.title || history.find(item=>item.id===s?.id)?.title || firstMessage.split('\n')[0].trim();
    const branchOrigin=s?.discussion?.parent?.version;
    const branchSuffix=' · 从 v'+branchOrigin;
    projectTitle.textContent=branchOrigin && !projectName.includes(branchSuffix)
      ? (projectName || '方案分支')+branchSuffix+' 分出'
      : projectName || (s?'当前项目':'新项目');
    projectTitle.title=projectTitle.textContent;
    workflowLink.hidden=!s?.project_id || !['plan','start','develop','delivery'].includes(s.stage);
    workflowLink.textContent=s?.run_id?'开发工作流':'任务分解与编排';
    const nextOverviewKey=JSON.stringify([index,s?.id,s?.status,s?.stage,executionBackend?.()]);
    if(overviewKey!==nextOverviewKey){
      overviewKey=nextOverviewKey;
      const strip=el('ol');
      strip.setAttribute('aria-label','项目流程');
      phases.forEach(([key,label],phaseIndex)=>{
        const phase=el('li');
        if(s?.id && (s.execution_backend || executionBackend?.())==='codebuddy' && window.openWorkflowCliNode){
          const node=el('button',label,'hover:underline focus:underline text-inherit');
          node.type='button';
          node.title='查看该阶段的 CLI 提示词与日志';
          node.onclick=()=>window.openWorkflowCliNode({scope:'workflow',owner:s.id,node:key},label);
          phase.append(node);
        } else phase.textContent=label;
        if(key===s?.stage && s.status!=='completed'){
          phase.dataset.state=s.status;
          phase.setAttribute('aria-current','step');
        }else if(s?.status==='completed' || phaseIndex<index){
          phase.dataset.state='done';
        }
        strip.append(phase);
      });
      overview.replaceChildren(strip);
    }
    const current=s?.waiting_for_verification ? '等待人工验收 · '+s.waiting_for_verification :
      s?.waiting_for_dispatch ? '等待手动派发' :
      s ? (statuses[s.status] || s.status) + ' · ' + (s.activity || phases[index]?.[1]) :
      busy ? '正在交接给主理人' : '等待你的需求';
    let duration='';
    if(s?.status==='running'){
      duration='当前步骤已用 '+elapsed(Date.now()/1000-s.activity_at);
      if(s.timeout) duration+=' · 单次模型请求超时设置 '+s.timeout+' 秒';
      if(s.execution?.estimated_seconds>0)duration+=' · 按排期预计剩余约 '+elapsed(s.execution.estimated_seconds);
    }
    root.dataset.runStatus=s?.status || 'idle';
    const mainText=current+(refreshFailed?' · 暂时无法同步':'');
    const contractReadError = /^([A-Z]+\d+(?:\.\d+)?)\s*[：:]\s*'format'\s*$/.exec(s?.error || '');
    const explanation=(contractReadError ? contractReadError[1] + ' 在读取上游交接文档时中断。打开失败任务可以查看原因、提交修复并复验。' : s?.error) || (s?.waiting_for_verification
      ? '在开发流程工作台打开该任务，记录实测结果后审批。'
      : s?.waiting_for_dispatch ? '请点击右上角「单轮推进」。'
      : s?.gate==='discussion' ? '在版本图中打开当前版本，查看待议事项或补充建议。'
      : question?'在主理人对话中回复你的选择，主理人会修订方案。':s?.status==='gate'?'等待确认'+gateLabels[s.gate]+
        (s.confirmation?' v'+s.confirmation.version:'')+'。可以确认，或在对话里说要改哪里。':duration);
    if(activity.dataset.title!==mainText || activity.dataset.detail!==explanation){
      activity.dataset.title=mainText;
      activity.dataset.detail=explanation;
      activity.replaceChildren(strong(mainText));
      if(explanation){
        if(s?.error && explanation.length>165){
          activity.append(small(explanation.slice(0,165)+'…'));
          const details=el('details');
          details.append(el('summary','查看完整原因'),small(explanation));
          activity.append(details);
        }else activity.append(small(explanation));
      }
    }
    const stageLabel = s?.stage === 'plan' ? '任务分解与编排' :
      s?.stage === 'race' ? '各组独立出案' : phases[index]?.[1] || '准备中';
    let indicator=s? '第 '+s.phase+' 轮 · '+stageLabel :
      (executionBackend?.()==='codebuddy'?'CodeBuddy CLI 已配置 · 可直接交给主理人':
        modelMode()==='model'?'已配置真实模型 · 可直接交给主理人':'未配置模型 API · 可先跑离线演示');
    if(s?.stage==='race' && s.groups.length){
      const racing=s.groups.filter(g=>g.status==='running').length;
      indicator+=' · '+s.groups.filter(g=>g.finished).length+'/'+s.groups.length+' 组交案';
      if(racing)indicator+=' · '+racing+' 组正在并发出案';
    }
    if(s?.execution)indicator+=' · '+s.execution.done+'/'+s.execution.total+' 项任务完成';
    const running=(s?.execution?.running || []).map(t=>t.id+' · '+t.step);
    if(s?.stage==='race')running.push(...s.groups.filter(g=>g.status==='running' || g.status==='failed').map(g=>g.step));
    if(taskList.textContent!==indicator+running.join('')) taskList.replaceChildren(small(indicator),...running.map(small));
    const fontFailure=['REQUIRED_FONT_ASSETS_MISSING','REQUIRED_FONT_BASELINE_NO_REPO'].includes(s?.failure?.failure_code);
    const locationBlocked=s?.stage==='plan' && (['PROJECT_LOCATION_REQUIRED','PROJECT_REPOSITORY_CONFLICT'].includes(s.failure?.failure_code) ||
      s.error?.includes('Git 仓库已绑定另一个项目'));
    const key=JSON.stringify([s?.id,s?.stage,s?.status,existingProject()?.id,existingProject()?.specification?.version,
      busy,canReplan,s?.waiting_for_verification,fontFailure,locationBlocked,!!repository,s?.gate,Boolean(question),s?.releases?.length]);
    if(key!==activeKey){
      activeKey=key;controls.replaceChildren();
      if(s?.waiting_for_verification)controls.append(action('打开验收任务',
        ()=>openProject(s.project_id,s.waiting_for_verification),true));

      if(s?.status==='running') controls.append(action('暂停',()=>send('暂停','pause')));
      if(['failed','paused','gate'].includes(s?.status)){
        const isRetry=s.status==='failed';
        const label=isRetry?'从当前步骤重试':s.status==='paused'?'继续运行':s.gate==='spec'?'确认方案':s.gate==='plan'?'确认工作流':'继续';
        if(locationBlocked && !repository) controls.append(action('选择本项目位置',()=>openLocations(s.project_id),true));
        else if(question) controls.append(action('回复主理人',focusSteward,true));
        else if(s.gate==='discussion' && s.discussion) controls.append(action('处理待议事项',()=>{
          switchView('board');discussion?.inspect('agenda');
        },true));
        else if(isRetry && s.stage==='develop' && s.run_id && rooms) {
          controls.append(action('处理失败任务',()=>switchView('rooms','returns',true),true));
          if (s.failure?.failure_code!=='TASK_RECOVERY_EXHAUSTED') {
            controls.append(action(label,()=>send(label,'retry')));
          }
        }
        else controls.append(action(label,()=>send(label,isRetry?'retry':'continue'),true));
      }
      if(s?.status==='failed'){
        if(fontFailure)controls.append(action('改为系统字体（保留当前方案）',()=>{
          if(!window.confirm('会把方案里的随包字体决策改为使用系统字体，并重新编排。继续？'))return;
          send('改为系统字体，不随包分发','font_system');
        }));
        if(canReplan && s?.project_id && s?.run_id)controls.append(action('按模块重新拆分',()=>send('按模块重新拆分','replan')));
      }
      if (s?.project_id && existingProject()?.id === s.project_id && existingProject()?.specification &&
          ['confirm','plan','start','develop','delivery'].includes(s.stage)) {
        controls.append(action('编辑当前方案',()=>openSpecEdit(s.project_id)));
      }
      if(rooms && s?.releases?.length) controls.append(action('查看交付包',()=>{
        switchView('rooms','releases');
        rooms.showRelease(s.releases[0]);
      }));
      if(s?.status==='completed' && s.project_id){
        controls.append(action('在此项目继续迭代',()=>{
          if(!input.value.trim())input.value='修改当前项目：';
          focusSteward();
        },true));
        if(!s.settings.gates.length){
          const mode=el('select',null,'border rounded px-2 py-1');
          mode.setAttribute('aria-label','本轮入口');
          for(const [label,value] of [['沿用项目入口',''],['新增网页并实测','web'],['命令行','cli']])mode.add(new Option(label,value));
          mode.value=controls.dataset.interface||'';
          mode.onchange=()=>{controls.dataset.interface=mode.value;};
          controls.append(mode,action('按输入要求无人值守迭代',()=>{
          const goal=input.value.trim();
          if(!goal || goal==='修改当前项目：'){messageContent('请先输入本轮改进要求。');input.focus();return;}
          send(goal,'revise',false,{follow_gates:true,interface:mode.value});
        }));}
      }
    }
    const messagesKey=JSON.stringify([s?.id,s?.messages]);
    if(messagesKey!==displayedMessages){
      displayedMessages=messagesKey;
      const atBottom=msgs.scrollHeight-msgs.scrollTop-msgs.clientHeight<50;
      const previousTop=msgs.scrollTop;
      msgs.replaceChildren(...(s?.messages || [{role:'steward',text:'把需求发给我。默认只在方案定稿和工作流开工前请你确认。'}]).map(views.message));
      msgs.scrollTop=atBottom?msgs.scrollHeight:previousTop;
    }
    renderProductGraph(s);
    const changes=JSON.stringify([s?.id,s?.events,s?.summary,s?.target,s?.delivery,s?.groups]);
    if(changes!==shown){
      shown=changes;
      eventView.replaceChildren(...(s?.events || []).slice(-25).map(e=>el('li',e.title+(e.detail?' · '+e.detail:''))));
      log.hidden=!s?.events.length;
      summaryBox.hidden=!s?.summary && !s?.project_id;
      summaryBody.replaceChildren();
      if(s?.summary?.markdown)summaryBody.append(el('pre',s.summary.markdown,'bg-slate-50 p-2 rounded whitespace-pre-wrap max-h-64 overflow-auto'));
      if(s?.summary?.tasks?.length){
        const tasks=el('ul',null,'list-disc ml-5');
        for(const t of s.summary.tasks)tasks.append(el('li',t.id+' · '+t.title+' · '+elapsed(t.estimate_seconds)+(t.depends_on.length?' · 前置 '+t.depends_on.join('、'):'')+(t.outputs?.length?' · 产物 '+t.outputs.join('、'):'')));
        summaryBody.append(strong('已生成的任务与依赖'),tasks);
      }
      if(s?.target?.repo)summaryBody.append(small('代码仓库：'+s.target.repo));
      if(s?.delivery){
        summaryBody.append(small('交付目录：'+(s.delivery.release_directory || s.delivery.directory)));
        const deliveredFiles=s.delivery.release_files || s.delivery.files;
        if(deliveredFiles?.length){
          const files=el('ul',null,'list-disc ml-5');
          for(const name of deliveredFiles)files.append(el('li',name));
          summaryBody.append(files);
        }
      }
      if(s?.delivery?.git_commit)summaryBody.append(small('交付源码提交：'+s.delivery.git_commit));
      if(s?.delivery?.git_branch)summaryBody.append(small('交付分支：'+s.delivery.git_branch));
      if(s?.project_id)summaryBody.append(action('打开任务图、甘特图与产物',()=>openProject(s.project_id)));
      generated.replaceChildren();
      if(s?.groups.length) {
        const detail=el('details',null,'space-y-2 text-xs');
        detail.append(el('summary','查看主理人生成的分工与提示词','cursor-pointer'));
        for (const g of s.groups) detail.append(small(g.id+' 组 · '+g.focus),el('pre',g.prompt,'whitespace-pre-wrap p-2 bg-slate-50 rounded'));
        generated.append(detail);
      }
    }
    newButton.disabled=busy || savingGates; sendBtn.disabled=busy || savingGates;
    historyPicker.disabled=busy || savingGates;
    adopt.hidden=!existingProject() || !!s;
    adopt.disabled=busy || savingGates;
    mapPanel.hidden=Boolean(s?.discussion && discussion);
    begin.hidden=Boolean(s);
    waitingMap.hidden=Boolean(s);
    mapHint.textContent=s?'此对话暂无方案版本。可在「历史对话」打开已保存的版本图。':
      '发出需求后，各组独立出案。每轮讨论的结果会同步到版本图。';
    tabs.get('version').disabled=!mapPanel.hidden;
    controls.hidden=!controls.childElementCount;
    for(const button of controls.querySelectorAll('button')) button.disabled=busy || savingGates;
    const source=existingProject();
    discussButton.hidden=(source?.drafts || []).length < 2 ||
      Boolean(s && (s.discussion || source?.id !== s.project_id || !['failed','paused','completed','gate'].includes(s.status)));
    discussButton.textContent=s ? '用已有草案新开版本讨论' : '用当前草案开始讨论';
    discussButton.disabled=busy || savingGates;
    sendBtn.textContent=busy?'正在处理…':'发送给主理人';
    discussion?.render(s && s.discussion ? s : null);
    rooms?.render(s);
    gateInputs.forEach(({key,input})=>{input.checked=cfg.gates.includes(key); input.disabled=busy || savingGates;});
  }
  let initialized=false;
  const timer=setInterval(async()=>{
    if(!picked || syncing || busy || savingGates || ['completed','cancelled'].includes(selected?.status))return;
    syncing=true;
    const id=picked, previous=selected;
    try{
      const value=await get('/workspace/steward/'+id);
      if(id===picked && selected===previous && !busy && !savingGates){selected=value;refreshFailed=false;render();}
    }catch{refreshFailed=true;render();}
    finally{syncing=false;}
  },1300);
  window.addEventListener('pagehide',event=>{if(!event.persisted)clearInterval(timer);});
  return {
    show(wrap){visible=true;if(root.parentNode!==wrap)wrap.append(root);render();
      if(!initialized){
        initialized=true;
        const token=selection;
        loadHistory().then(()=>{
          if(token!==selection || selected || busy)return;
          const id=picked || (!query.has('new') && history[0]?.id);
          if(id)select(id);
        });
      }
    },
    hide(){visible=false;},
    current(){return selected;},
    pendingLocations(){return {directory:cfg.directory,delivery_directory:cfg.delivery_directory,repository_intent:cfg.repository_intent};},
    async savePendingLocations(locations){
      const id=selected?.id;
      if(id){
        const result=await post('/workspace/steward/'+id+'/locations', locations);
        if(selected?.id!==id)throw new Error('已切换对话，请回到原项目查看保存的位置。');
        selected=result;
        displaySettings(result.settings);
      }else Object.assign(cfg,locations);
      render();
    },
    updateLocations(projectId, target){
      if(selected?.project_id!==projectId) return;
      selected={...selected,target};
      render();
    },
    openSpecEdit,
    submitDiscussion,
    pendingQuestion(){return pendingQuestion(selected);},
    answer(){focusSteward();input.placeholder='告诉主理人你选哪种处理方式，以及要保留的行为';messageContent(pendingQuestion(selected));},
    control(command){
      if(!selected)return messageContent('请先选择项目对话。');
      return send(({pause:'暂停',retry:'重试',continue:'继续'})[command],command);
    },
    async selectProject(projectId){
      const entries=(await get('/workspace/steward')).items;
      for(const item of entries){
        const pid=item.project_id === undefined ? (await get('/workspace/steward/'+item.id)).project_id : item.project_id;
        if(pid===projectId){await select(item.id);return;}
      }
      resetChat();
    },
    async enableGate(name){
      if(!selected || busy || savingGates || cfg.gates.includes(name))return;
      cfg.gates=[...cfg.gates,name];
      await updateGates();
    },
    load(id){open('steward');select(id);},
    newProject(){resetChat();open('steward');},
  };
};
