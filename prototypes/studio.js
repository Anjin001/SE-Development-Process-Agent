(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const query = new URLSearchParams(location.search);
  const missingRunNotice = '链接中的运行不在此项目中。已切到当前计划，没有打开其它运行。';
  const readingVersion = '正在读取所选版本…';
  const unreadVersion = '没能读取所选版本，仍显示原来查看的记录。可以重新选择。';
  let versionRead = null;
  const state = {jobs:[], coordination:{}, turns:[], generation:0, view:"chat", room:"group", panel:innerWidth > 900, drafts:new Map(), groupInputs:new Map(), groupSending:new Set(), groupErrors:new Map()};
  const labels = {goal:'目标卡',groups:'分组',evaluate:'评审',merge:'整合',confirm:'目标确认',group:'分组',race:'出案',review:'评审',synthesize:'整合',discussion:'讨论',
    decisions:'方案确认',spec:'规格',plan:'编排',start:'开工',develop:'开发与验收',delivery:'交付'};
  const statuses = {done:'已完成',failed:'待修复',running:'执行中',blocked:'等待前置',ready:'可执行',
    queued:'待派发',review:'待审查',input_required:'需要信息',waiting:'等待前置',planned:'已规划',cancelled:'已取消'};
  const decisions = {amend:'发布新约定',keep:'维持契约',defer:'留到下轮'};
  const jobURL = () => '/workspace/steward/' + state.job.id;
  const projectURL = () => '/workspace/projects/' + state.job.project_id;
  const runURL = () => projectURL() + '/runs/' + state.run.id;
  const active = () => state.run?.state === 'active' && state.run.id === state.job?.run_id;
  const tasks = () => state.plan?.tasks || [];
  const title = id => tasks().find(item => item.id === id)?.title || id;
  const snapshot = id => state.run?.tasks?.[id];
  const latest = id => snapshot(id)?.attempts?.at(-1);
  const runRecord = id => (state.job?.runs || []).find(item=>item.id === id);
  function el(tag, text, cls) {
    const result = document.createElement(tag);
    if (text != null) result.textContent = text;
    if (cls) result.className = cls;
    return result;
  }
  function button(label, click, cls = 'quiet') {
    const result = el('button',label,cls);
    result.type = 'button';
    result.onclick = click;
    return result;
  }
  function link(label, href) {
    const result = el('a',label,'quiet'); result.href = href; return result;
  }
  function short(text, limit = 60) {
    text = String(text || '').trim();
    return text.length > limit ? text.slice(0,limit) + '…' : text;
  }
  function pick(select, pairs) {
    for (const [value,label] of pairs) {
      const option = el('option',label); option.value = value; select.append(option);
    }
    return select;
  }
  function field(form,label,tag,value='',type) {
    const wrapper = el('label',label), input = el(tag);
    if (type) input.type = type;
    input.value = value || '';
    wrapper.append(input); form.append(wrapper);
    return input;
  }
  function collapse(label, content) {
    const detail = el('details'); detail.append(el('summary',label),content); return detail;
  }
  function card(label, extra) {
    const wrap = el('section',null,'card'), head = el('div',null,'section-head');
    head.append(el('h2',label));
    if (extra) head.append(extra);
    wrap.append(head); return wrap;
  }
  function bubble(label, message, kind = '') {
    const wrap = el('article',null,'bubble ' + kind);
    const avatar = el('span',label.startsWith('你') ? '你' : label[0] || '主','avatar');
    avatar.setAttribute('aria-hidden','true');
    const content = el('div',null,'bubble-content');
    content.append(el('h3',label),el('p',message));
    wrap.append(avatar,content);
    return wrap;
  }
  async function request(path, body) {
    const response = await fetch(path,body === undefined ? {cache:'no-store'} : {method:'POST',
      headers:{'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},body:JSON.stringify(body)});
    const result = await response.json().catch(() => null);
    if (!response.ok || result === null) throw new Error(result?.error?.message || '请求失败（HTTP ' + response.status + '）。');
    return result;
  }
  function say(text, error = false) {
    const notice = byId('notice');
    notice.textContent = text || ''; notice.hidden = !text; notice.dataset.error = error;
  }
  function operation(label, fn, cls) {
    return button(label,async event => {
      const control = event.currentTarget;
      control.disabled = true; say('正在处理…');
      try { say(await fn()); } catch (error) { say(error.message,true); }
      finally { control.disabled = false; }
    },cls);
  }
  let studioDialogOrigin = null;
  function dialog(title, origin = null) {
    studioDialogOrigin = origin;
    byId('dialog-title').textContent = title;
    byId('dialog').classList.remove('arbiter-dialog');
    const content = byId('dialog-content'); content.replaceChildren();
    if (!byId('dialog').open) byId('dialog').showModal();
    return content;
  }
  function submit(form, label, fn) {
    const control = el('button',label,'primary'), status = el('p','','message-status');
    control.type = 'submit'; status.setAttribute('role','status'); form.append(control,status);
    form.onsubmit = async event => {
      event.preventDefault();
      control.disabled = true; status.textContent = '正在处理…';
      try { await fn(status); } catch (error) { status.textContent = error.message; }
      finally { control.disabled = false; }
    };
  }
  function closeDialog() { byId('dialog').close(); }
  byId('dialog').addEventListener('close',()=>{
    // Native dialog focus restoration handles the unchanged-button case.
    // Never use a stale opening token when another overlay is already showing.
    if (document.querySelector('dialog[open]')) return;
    const origin=studioDialogOrigin;
    studioDialogOrigin=null;
    if (!origin || releaseView!==origin.scope) return;
    const host=byId('dialog');
    const visible=control=>control?.isConnected && !control.disabled &&
      !control.closest('[hidden],[inert],dialog:not([open])') &&
      control.getClientRects().length && getComputedStyle(control).visibility==='visible';
    const active=document.activeElement;
    if (active!==document.body && active!==document.documentElement &&
        !host.contains(active) && visible(active)) return;
    const updated=[...byId('page').querySelectorAll('[data-delivery-focus]')]
      .find(control=>control.dataset.deliveryFocus===origin.key && visible(control));
    updated?.focus({preventScroll:true});
  });
  async function command(command, message) {
    await request(jobURL()+'/chat',{command,message,confirmation:state.job.confirmation});
    await refresh();
  }
  async function jobs() {
    state.jobs = (await request('/workspace/steward')).items; rail();
  }
  const views = [
    ['chat','项目主理人','◌'],['discussion','需求与赛马','◇'],['spec','约束规格','▤'],
    ['board','本轮黑板','▧'],['logs','运行日志','≡'],['versions','产品版本','⑂'],['graph','编排画布','▦'],['arbitration','契约仲裁','⇄'],['delivery','项目交付','↓']
  ];
  function mount() {
    const shell = document.querySelector('.studio'), rail = shell.querySelector('.rail');
    const navigation = el('nav',null,'nav-stack'); navigation.id = 'navigation';
    navigation.setAttribute('aria-label','研发流程');
    const settings = byId('settings'), create = byId('new-project');
    settings.textContent = '模型与渠道';
    rail.replaceChildren(rail.querySelector('.brand'),el('div','研发流程','nav-caption'),navigation,
      el('div',null,'rail-bottom'));
    rail.lastChild.append(create,settings);
    const top = shell.querySelector('.top');
    const projects = el('select'); projects.id = 'projects';
    projects.setAttribute('aria-label','选择项目');
    projects.onchange = () => select(projects.value);
    const toolbar = el('div',null,'toolbar');
    byId('controls').before(toolbar);
    toolbar.append(projects,byId('controls'));
    const more = el('details',null,'toolbar-more'); more.id = 'project-menu';
    const menuLabel = el('summary','⋯');
    menuLabel.setAttribute('aria-label','项目选项');
    const menu = el('div',null,'menu-sheet'); menu.id = 'project-options';
    more.append(menuLabel,menu);
    toolbar.append(more);
    const toggle = button('节点面板',() => { state.panel = !state.panel; render(); });
    toggle.id = 'toggle-panel'; toolbar.append(toggle);
    const context = el('div',null,'run-strip'); context.id = 'run-strip';
    top.after(context);
    const composer = byId('composer'), thread = byId('thread'), targets = byId('room-tabs');
    const inspector = byId('inspector');
    const reports = el('section',null,'panel-scroll'); reports.id = 'reports';
    inspector.replaceChildren(inspector.querySelector('.inspector-head'),reports);
    const chat = el('section',null,'chat-card');
    chat.id = 'chat-card';
    chat.setAttribute('aria-label','项目对话');
    chat.append(targets,thread,composer);
    byId('page').before(chat);
    byId('close-room').onclick = () => { state.panel = false; render(); };
    document.body.dataset.redesign = 'true';
  }
  function historyOptionText(item) {
    const text = item.title || item.markdown || item.id;
    const kind = item.status === 'completed' ?
      (item.execution_mode === 'mock' ? '模拟完成 · ' : '流程完成 · ') : '';
    return kind+short(projectName(text),26)+' · '+(item.project_id || item.id).slice(0,6);
  }
  function updateCurrentProjectOption(job) {
    const item = state.jobs.find(entry => entry.id === job.id);
    if (!item) return;
    Object.assign(item,{status:job.status,execution_mode:job.summary?.mode ?? null});
    const option = [...byId('projects').options].find(entry=>entry.value === job.id);
    const label = historyOptionText(item);
    if (option && option.textContent !== label) option.textContent = label;
  }
  function rail() {
    const projects = byId('projects');
    projects.replaceChildren();
    const shortlist = state.jobs.map(item => [item.id,historyOptionText(item)]);
    if (!shortlist.length) shortlist.push(['','尚无项目']);
    pick(projects,shortlist);
    projects.value = state.selected || shortlist[0][0];
    projects.disabled = !state.jobs.length;
  }
  function projectName(text) {
    return String(text || '').replace(/^#+\s*/,'').split(/[。！？\n]/)[0].trim();
  }
  function saveView() {
    if (state.selected) query.set('discussion',state.selected);
    for (const [name,value] of [['view',state.view],['run',state.runChoice],['task',state.task],['room',state.room]]) {
      if (value && value !== 'group') query.set(name,value); else query.delete(name);
    }
    history.replaceState(null,'',location.pathname+'?'+query);
  }
  async function select(id, initial = {}) {
    versionRead = null;
    Object.assign(state,{selected:id, job:null, run:null, plan:null, spec:null, coordination:{}, turns:[],
      runChoice:initial.runChoice || '', view:initial.view || 'chat', room:initial.room || 'group',
      task:initial.task || null, threadKey:null, reportKey:null, missingRun:false});
    saveView();
    byId('message').value = ''; byId('message-status').textContent = '';
    rail(); render(); say('正在读取项目…');
    try { if (await refresh() && !state.missingRun) say(''); } catch (error) { say(error.message,true); }
  }
  let modelSettingsRevision = 0, modelSettingsSaving = false;
  const modelSaveWait = '正在保存模型设置，请等保存结束后再打开。';
  function modelRequired(job) {
    return job?.status === 'failed' && job.stage === 'plan' && job.settings?.mode === 'real' &&
      !['codex','codebuddy'].includes(job.execution_backend) &&
      (job.failure?.failure_code === 'REAL_MODEL_REQUIRED' ||
        (!job.failure?.failure_code && job.error === '你选择了真实开发，请配置模型 API，然后对主理人说「重试」。'));
  }
  function readyModel(config) {
    return config?.discussion_mode === 'model' || ['codex','codebuddy'].includes(config?.execution_backend);
  }
  function needsModelSetup(job) {
    return modelRequired(job) && state.modelReady !== true;
  }
  function openView(view) {
    state.view = view;
    if (view === 'chat' && state.room === 'arbitration') state.room = 'group';
    saveView(); render();
  }
  async function refresh(requested = null) {
    if (!state.selected || (requested && versionRead !== requested)) return;
    const generation = ++state.generation;
    const job = await request('/workspace/steward/'+state.selected);
    if (generation !== state.generation) return;
    if (requested && requested.jobId !== job.id) return;
    const choice = requested ? requested.value : state.runChoice;
    const missing = Boolean(choice && choice !== 'plan' && !job.runs?.some(item => item.id === choice));
    const runId = missing || choice === 'plan' ? null : choice || job.run_id;
    let run = null, plan = null, spec = null, coordination = {}, turns = [], planKey;
    if (job.project_id) {
      const base = '/workspace/projects/'+job.project_id;
      if (runId) {
        const path = base+'/runs/'+runId;
        [run,coordination] = await Promise.all([request(path),request(path+'/coordination')]);
        const ref = run.plan_ref;
        planKey = job.project_id+'/'+ref.id+'/'+ref.version;
        plan = state.planKey === planKey && state.plan ? state.plan :
          (await request('/api/v2/projects/'+job.project_id+'/plans/'+ref.id+'/versions/'+ref.version)).plan;
        if (state.job?.project_id === job.project_id && state.spec?.id === plan.spec_ref?.id &&
            state.spec?.version === plan.spec_ref?.version) spec = state.spec;
        else if (state.view === 'spec' && plan?.spec_ref) {
          const {id,version} = plan.spec_ref;
          spec = await request('/preview/projects/'+job.project_id+'/specifications/'+id+'/versions/'+version);
        }
        if (!requested && state.room === 'task' && state.view === 'chat' && run.tasks?.[state.task]) {
          turns = (await request(path+'/tasks/'+state.task+'/conversation')).items;
        }
      } else {
        const project = await request(base);
        plan = project.planning?.plan;
        spec = project.review?.specification;
      }
    }
    const modelRevision = modelSettingsRevision;
    let modelReady = false;
    if (modelRequired(job)) {
      try { modelReady = readyModel(await request('/workspace/model-settings')); }
      catch { /* If configuration cannot be verified, offer the read-only setup dialog. */ }
    }
    if (generation !== state.generation || (requested && versionRead !== requested)) return;
    if (requested?.gateRead) {
      const loaded = versionedApproval(job,{view:requested.view,run,runChoice:choice,missingRun:missing,plan,spec});
      if (job.project_id !== requested.gateRead.projectId || job.gate !== requested.gateRead.gate ||
          !loaded?.binding || (requested.gateRead.ref && !sameApprovalRef(loaded.ref,requested.gateRead.ref)))
        throw new Error('当前内容与待确认版本不一致。');
    }
    if (modelRevision === modelSettingsRevision) state.modelReady = modelReady;
    Object.assign(state,{job,run,plan,spec,planKey,coordination,turns});
    updateCurrentProjectOption(job);
    if (requested && !missing) {
      Object.assign(state,{runChoice:choice,missingRun:false,task:null,room:'group',threadKey:null,
        view:requested.view || state.view});
      byId('message').value = ''; byId('message-status').textContent = '';
      saveView();
    }
    if (missing) {
      Object.assign(state,{runChoice:'plan',missingRun:true,task:null,room:'group',threadKey:null});
      saveView();
      say(missingRunNotice);
    }
    if (state.task && !tasks().some(item => item.id === state.task)) {
      state.room = 'group'; state.task = null;
    }
    if (state.room === 'arbitration' && !run) state.room = 'group';
    render(); return true;
  }
  function sameApprovalRef(left, right) {
    return left && right && left.project_id === right.project_id && left.gate === right.gate &&
      left.id === right.id && left.version === right.version;
  }
  function visibleAmendmentBinding(job, {view,run,runChoice,missingRun,plan}) {
    const pending = job?.plan_amendment, binding = pending?.binding;
    if (job?.status !== 'gate' || job.gate !== 'plan' || job.run_id || pending?.state !== 'ready' ||
        view !== 'graph' || run || missingRun || (runChoice && runChoice !== 'plan') ||
        !binding || binding.project_id !== job.project_id || !binding.draft_plan || !binding.spec_ref ||
        binding.draft_plan.id !== plan?.id || binding.draft_plan.version !== plan?.version ||
        binding.spec_ref.id !== plan?.spec_ref?.id || binding.spec_ref.version !== plan?.spec_ref?.version) return null;
    return binding;
  }
  function studioStageLabel(job, hasActiveRun, fallback = '项目推进') {
    if (job.status === 'gate' && job.gate === 'plan' && !job.run_id && !hasActiveRun) return '待开工';
    return labels[job.stage] || fallback;
  }
  function versionedApproval(job, {view,run,runChoice,missingRun,plan,spec}) {
    if (job?.status !== 'gate' || !['plan','spec'].includes(job.gate) || job.plan_amendment ||
        job.clarification?.questions?.[0]?.question || job.spec_return?.question) return null;
    const {id:jobId,project_id:projectId,gate} = job;
    const pending = job.confirmation;
    const ref = jobId && projectId && pending?.project_id === projectId && pending.gate === gate &&
      typeof pending.id === 'string' && pending.id && Number.isInteger(pending.version) && pending.version > 0
      ? {project_id:projectId,gate,id:pending.id,version:pending.version}
      : null;
    const entity = gate === 'plan' ? plan : spec;
    const visibleRef = [entity?.id,entity?.version];
    const shownView = gate === 'plan' ? 'graph' : 'spec';
    const sameSpec = gate === 'spec' ? ['draft','confirmed'].includes(spec?.status) :
      spec?.status === 'confirmed' && typeof spec.id === 'string' && !!spec.id &&
      plan?.spec_ref?.id === spec.id && plan?.spec_ref?.version === spec.version;
    const binding = ref && view === shownView && !run && !missingRun && (!runChoice || runChoice === 'plan') &&
      visibleRef[0] === ref.id && visibleRef[1] === ref.version && sameSpec ? {jobId,ref} : null;
    return {ref,binding,visibleRef};
  }
  function currentChatApproval(context) {
    const {job,reviewedApproval} = context;
    // The chat view is not itself proof of what was reviewed.
    const read = versionedApproval(job,{...context,view:job?.gate === 'plan' ? 'graph' : 'spec'})?.binding;
    return read && reviewedApproval?.jobId === read.jobId && sameApprovalRef(reviewedApproval.ref,read.ref)
      ? reviewedApproval.ref : null;
  }
  function stewardChatPayload(message, context, reading) {
    const {job} = context;
    // Structured clarification has its own question and preview submission flow.
    if (job?.status === 'gate' && job.gate === 'spec' && job.clarification) return {message};
    return {message,confirmation:(!reading && currentChatApproval(context)) || {}};
  }
  async function chooseVersion(requested, origin) {
    versionRead = requested;
    if (state.view === 'chat') renderRoom();
    const wasFocused = document.activeElement === origin;
    say(readingVersion);
    const stillHere = () => versionRead === requested && state.job?.id === requested.jobId;
    try {
      const applied = await refresh(requested);
      if (!stillHere()) return;
      if (byId('notice').textContent === readingVersion) say(applied ? '' : unreadVersion,!applied);
      if (applied && wasFocused && !origin.isConnected && document.activeElement === document.body) {
        const picker = byId('run-strip').querySelector('select:not([hidden])');
        const fallback = picker || byId('project-title');
        if (!picker) fallback.tabIndex = -1;
        fallback.focus({preventScroll:true});
      }
    } catch {
      if (stillHere()) say(unreadVersion,true);
    } finally {
      if (versionRead === requested) {
        versionRead = null;
        if (state.view === 'chat') renderRoom();
      }
    }
  }
  function currentApprovalView(job, ref) {
    const version = ref ? ' v'+ref.version : '';
    const gate = job.gate;
    const handoff = gate === 'spec' && job.spec_return?.kind;
    const name = gate === 'plan' ? '查看当前待确认计划' :
      handoff === 'inheritance' ? '查看继承草稿' :
      handoff === 'product_goals' ? '查看目标卡' : '查看当前待确认方案';
    return button(name+version,event=>{
      if (!event.currentTarget.isConnected || state.job?.id !== job.id ||
          state.job?.project_id !== job.project_id || state.job?.gate !== gate || versionRead) return;
      return chooseVersion({value:'plan',jobId:job.id,view:gate === 'plan' ? 'graph' : 'spec',
        gateRead:{projectId:job.project_id,gate,ref}},event.currentTarget);
    },'primary');
  }
  function boundApprovalControl(label, binding) {
    const control = operation(label+' v'+binding.ref.version,async () => {
      const current = versionedApproval(state.job,state)?.binding;
      if (!control.isConnected || versionRead || current?.jobId !== binding.jobId ||
          !sameApprovalRef(current.ref,binding.ref))
        throw new Error('待确认版本已变化。请先查看当前版本，尚未提交。');
      await request('/workspace/steward/'+binding.jobId+'/chat',{
        command:'continue',message:label,confirmation:binding.ref,
      });
      await refresh();
      return '已提交推进请求。';
    },'primary');
    return control;
  }
  function releaseMatchesRun(entry, runId, ref) {
    return entry?.run_id === runId && typeof entry.release_id === 'string' && !!entry.release_id.trim() &&
      typeof ref?.id === 'string' && !!ref.id.trim() && Number.isSafeInteger(ref?.version) &&
      entry.plan_ref?.id === ref.id && entry.plan_ref?.version === ref.version;
  }
  function versionReleaseRecorded(job, run) {
    return (job.releases || []).some(entry =>
      releaseMatchesRun(entry,run.id,{id:run.plan_id,version:run.plan_version}));
  }
  function versionRunStatus(job, run) {
    if (run.state !== 'completed') return run.state === 'active' ? '执行中' : '已归档';
    const recorded = versionReleaseRecorded(job,run);
    if (run.id === job.run_id && job.summary?.mode === 'mock') {
      return recorded ? '模拟运行完成 · 有演示记录' : '模拟运行完成 · 无真实交付';
    }
    return recorded ? '有交付记录' : '运行完成 · 无匹配交付记录';
  }
  function logPlanSelected() {
    return Boolean(state.job && state.view === 'logs' && state.runChoice === 'plan' && !state.run);
  }
  function render() {
    const {job,run} = state;
    const currentView = views.find(([key]) => key === state.view);
    byId('project-title').textContent = currentView?.[1] || '项目主理人';
    const completed = Object.values(run?.tasks || {}).filter(item=>item.state === 'done').length;
    byId('phase').textContent = logPlanSelected() ? '当前计划 · 未选运行' :
      run ? completed+' / '+tasks().length+' 完成' :
      job ? '第 '+job.phase+' 轮 · '+studioStageLabel(job,active()) : '';
    const nav = byId('navigation');
    if (nav.dataset.view !== state.view) {
      nav.dataset.view = state.view;
      nav.replaceChildren(...views.map(([key,label,icon]) => {
        const control = button(null,() => {
          openView(key);
          if (key === 'spec' && !state.spec) refresh().catch(error=>say(error.message,true));
        },'nav-link');
        const mark = el('span',icon,'nav-icon'); mark.setAttribute('aria-hidden','true');
        control.append(mark,el('span',label));
        if (key === state.view) control.setAttribute('aria-current','page');
        return control;
      }));
    }
    byId('chat-card').hidden = !job || state.view !== 'chat';
    byId('page').hidden = !!job && state.view === 'chat';
    const panel = byId('toggle-panel');
    panel.hidden = !job || !['chat','graph'].includes(state.view);
    panel.setAttribute('aria-pressed',String(state.panel));
    panel.textContent = state.panel ? '收起节点面板' : '展开节点面板';
    renderRunStrip();
    const approval = versionedApproval(job,state);
    const amendmentBinding = visibleAmendmentBinding(job,state);
    const headerKey = JSON.stringify([state.view,state.runChoice,job?.id,job?.status,job?.stage,job?.gate,job?.next_iteration_at,job?.spec_return,job?.clarification,job?.waiting_for_verification,job?.waiting_for_dispatch,job?.restart,job?.execution_recovery,run?.id,needsModelSetup(job),approval,job?.plan_amendment,amendmentBinding]);
    if (headerKey !== state.headerKey) {
      state.headerKey = headerKey;
      const controls = byId('controls'); controls.replaceChildren();
      if (job) {
        if (job.plan_amendment) {
          const review = job.plan_amendment, binding = amendmentBinding;
          if (binding) {
            controls.append(operation('仅复核当前修改计划',async () => {
              const current = visibleAmendmentBinding(state.job,state);
              if (state.job?.id !== job.id || !current || JSON.stringify(current) !== JSON.stringify(binding))
                throw new Error('计划已更新，请重新核对。');
              await request('/workspace/steward/'+job.id+'/plan-amendment',binding);
              await refresh(); return '已请求独立复核，未开工。';
            },'primary'));
          } else if (review.state === 'ready' && state.view !== 'graph') {
            controls.append(button('查看当前修改草稿',()=>openView('graph')));
          } else {
            const note=el('span',review.message || (review.state === 'ready' ? '当前计划与待复核版本不一致，请刷新核对。' : '正在独立复核计划修改，未开工。'),'muted');
            note.setAttribute('role','status'); controls.append(note);
          }
        } else if (active() && job.waiting_for_verification) {
          controls.append(button('查看待验收节点',() => openRoom('task',job.waiting_for_verification),'primary'));
        } else if (active() && job.waiting_for_dispatch) {
          controls.append(operation('单步派发',async () => {
            await request(runURL()+'/actions/advance',{expected_revision:state.run.revision,single:true});
            await refresh(); return '已请求单步派发。';
          },'primary'));
        } else if (job.status === 'running') {
          controls.append(operation('暂停派发',async () => { await command('pause','暂停派发'); return '已请求暂停派发。'; }));
        } else if (job.status === 'completed') {
          controls.append(button(job.next_iteration_at ? '追加下一轮要求' : '发起下一轮',iterate,'primary'));
          if (job.next_iteration_at) controls.append(operation('暂停自动迭代',async () => {
            await command('pause','暂停自动迭代'); return '已停止自动开启下一轮。';
          }));
        } else if (job.execution_recovery && active()) {
          if (state.view !== 'arbitration') controls.append(button('处理执行问题',() => openView('arbitration'),'primary'));
        } else if (needsModelSetup(job)) {
          controls.append(button('配置模型 API',openModelSettings,'primary'));
        } else if (['gate','paused','failed'].includes(job.status)) {
          const label = job.status === 'failed' ? '从检查点继续' :
            ({plan:'确认开工',spec:'确认方案',verification:'确认验收',delivery:'确认交付'}[job.gate] || '继续推进');
          const issue = job.clarification?.questions?.[0];
          const question = job.status === 'gate' && (issue?.question || job.spec_return?.question);
          if (approval && !question) {
            controls.append(approval.binding ? boundApprovalControl(label,approval.binding) :
              currentApprovalView(job,approval.ref));
          } else if (job.gate === 'spec' && ['inheritance','product_goals'].includes(job.spec_return?.kind) &&
              (state.view !== 'spec' || state.runChoice)) {
            const name = job.spec_return.kind === 'product_goals' ? '查看目标卡 v' : '查看继承草稿 v';
            controls.append(operation(name+job.confirmation.version,async () => {
              state.runChoice = null;
              openView('spec');
              await refresh();
            },'primary'));
          } else controls.append(question ? button('答复待确认问题',() => answerGate(question,issue),'primary') :
            operation(label,async () => {
              await command(job.status === 'failed' ? 'retry' : 'continue',label); return '已提交推进请求。';
            },'primary'));
        }
      }
      if (job?.restart?.can_replan && job.execution_recovery?.kind !== 'desktop_replan') {
        controls.append(button('重新编排',() => confirmRestart('replan')));
      }
      if (job?.restart && !job.clarification) controls.append(button('重新出案',() => confirmRestart('rerace')));
    }
    const flowScope = state.view === 'graph' ? JSON.stringify([job?.id,job?.project_id,state.plan?.id,state.plan?.version,run?.id]) : null;
    if (flowScope && flowScope !== state.handoffScope) {
      state.handoffScope = flowScope; state.handoffMode = 'focus';
    }
    const flowKey = flowScope && [flowScope,state.handoffMode,focusTask(),run?.revision];
    const graphKey = JSON.stringify([state.view,headerKey,flowKey,job?.releases,state.view === 'delivery' && run?.plan_ref,
      state.view === 'versions' && [job?.run_id,job?.summary?.mode],job?.discussion?.revision,
      state.view === 'discussion' && [job?.groups,job?.proposal_room,state.discussionGroup],
      job?.delivery_scope,job?.iteration_base,job?.runs,state.view === 'board' && run?.revision,state.spec?.version,state.plan?.tasks,state.coordination.amendments,
      state.view === 'arbitration' && [state.coordination.issues,run?.revision],
      Object.values(run?.tasks || {}).map(item=>item.state),state.room === 'task' && state.task,state.runChoice]);
    const pageKey = state.view === 'logs' ?
      JSON.stringify(['logs',job?.id,run?.id,logPlanSelected()]) : graphKey;
    if (pageKey !== state.graphKey) {
      state.graphKey = pageKey;
      const before = byId('page').querySelector('.diagram');
      const scroll = [before?.scrollLeft || 0,before?.scrollTop || 0];
      const focused = document.activeElement?.id === 'group-message' ? document.activeElement : null;
      const caret = focused && [focused.selectionStart, focused.selectionEnd];
      const oldControl=document.activeElement;
      const focusKey=byId('page').contains(oldControl) ? oldControl?.dataset?.deliveryFocus : null;
      const beforeReleaseScope=releaseView;
      const flowFocusKey = flowScope && byId('page').contains(oldControl) ? oldControl?.dataset?.graphFocus : null;
      renderPage();
      if (flowFocusKey && !oldControl.isConnected && document.activeElement===document.body) {
        [...byId('page').querySelectorAll('[data-graph-focus]')].find(control=>
          control.dataset.graphFocus===flowFocusKey && control.getClientRects().length)?.focus({preventScroll:true});
      }
      if (focusKey && beforeReleaseScope && releaseView===beforeReleaseScope &&
          !oldControl.isConnected && document.activeElement===document.body) {
        const replacement=[...byId('page').querySelectorAll('[data-delivery-focus]')]
          .find(control=>control.dataset.deliveryFocus===focusKey && !control.disabled && control.getClientRects().length);
        replacement?.focus({preventScroll:true});
      }
      const editor = caret && byId('group-message');
      if (editor && !editor.disabled) { editor.focus({preventScroll:true}); editor.setSelectionRange(...caret); }
      const after = byId('page').querySelector('.diagram');
      if (after) [after.scrollLeft,after.scrollTop] = scroll;
    }
    if (approval?.binding && !document.hidden && !byId('page').hidden) {
      state.reviewedApproval = approval.binding;
    } else if (!currentChatApproval(state)) state.reviewedApproval = null;
    renderRoom(); renderReports();
  }
  function renderRunStrip() {
    const root = byId('run-strip'), {job,run} = state;
    if (!job) { root.hidden = true; return; }
    root.hidden = false;
    const selection = JSON.stringify([job.id,job.runs,state.runChoice,job.project_id,Boolean(job.restart)]);
    if (selection !== root.dataset.selection) {
      root.dataset.selection = selection;
      const picker = pick(el('select'),[['','当前流程'],['plan','当前计划'],
        ...(job.runs || []).map(item => [item.id,item.id+' · 计划 v'+item.plan_version+
          (item.state === 'stopped' ? ' · 已归档' : '')])]);
      picker.setAttribute('aria-label','运行版本');
      picker.value = state.runChoice || '';
      picker.onchange = () => {
        const requested = {value:picker.value,jobId:job.id};
        picker.value = state.runChoice || '';
        return chooseVersion(requested,picker);
      };
      picker.hidden = !job.runs?.length;
      const message = el('span',null,'run-message'); message.id = 'run-message';
      root.replaceChildren(picker,message);
      const menu = byId('project-options');
      menu.replaceChildren(button('查看完整需求',() => {
        byId('project-menu').open = false;
        dialog('完整需求').append(el('div',job.markdown,'document-text'));
      }));
      if (job.project_id) menu.append(button('仓库与交付位置',() => {
        byId('project-menu').open = false; locations();
      }));
      if (job.restart) menu.append(button('精简为产品目标卡',openGoalDraft));
    }
    const message = byId('run-message');
    const failed = active() && tasks().find(item=>snapshot(item.id)?.state === 'failed');
    const planOnly = logPlanSelected(), showJobError = !planOnly && (!run || active());
    const summary = planOnly ? '当前计划 · 未选运行' : run && !active() ? run.id+' · '+({stopped:'已归档',completed:'已完成'}[run.state] || '运行记录') :
      job.error && failed ? failed.id+' · '+summarizeAttempt(latest(failed.id)) :
      (job.error ? conciseError(job.error) : conciseError(job.activity)) || studioStageLabel(job,active(),'正在准备');
    const selectedRun = !planOnly && run?.id && run.id === job.run_id ? runRecord(run.id) : null;
    const scheduled = job.status === 'completed' && run?.state === 'completed' &&
      Number.isFinite(job.next_iteration_at) && job.next_iteration_at > 0;
    const presentation = selectedRun?.state === 'completed' && scheduled
      ? versionRunStatus(job,selectedRun)+' · '+new Date(job.next_iteration_at*1000).toLocaleTimeString()+' 后主理人继续迭代'
      : summary;
    message.classList.toggle('error',!!job.error && showJobError);
    message.textContent = short(presentation,67);
    message.title = presentation;
    message.onclick = () => {
      const details = dialog('运行状态');
      details.append(el('p',presentation));
      if (job.error && job.error !== presentation && showJobError) details.append(collapse('原始记录',el('pre',job.error)));
    };
    message.tabIndex = 0; message.setAttribute('role','button');
    message.onkeydown = event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); message.click(); }
    };
  }
  // Keep a check across normal polling, but never share it across a view, project or run change.
  let releaseView = null;
  function studioSourceCheck(panel, scope, releaseId, href) {
    let status = scope.sources.get(releaseId);
    if (!status) {
      status = {kind:'waiting'};
      scope.sources.set(releaseId,status);
      queueMicrotask(read);
    }
    const checked = el('div',null,'row');
    const notice = el('span',null,'muted');
    notice.setAttribute('role','status');
    const retry = button('重新读取',()=>{
      if (releaseView!==scope || status.kind==='waiting') return;
      status.kind='waiting'; paint(); read();
    });
    function paint() {
      const keepFocus = document.activeElement===retry;
      notice.textContent = status.kind==='waiting' ? '正在核对源码 ZIP…' : status.kind==='missing'
        ? '找不到源码 ZIP。将原文件放回交付目录后，重新读取。'
        : '暂时无法核对源码 ZIP，请重新读取。';
      retry.setAttribute('aria-disabled',String(status.kind==='waiting'));
      if (status.kind==='waiting' && checked.contains(retry)) return;
      if (status.kind==='ready') {
        const download = link('下载源码 ZIP',href);
        // A removed file must not navigate away after the check.
        download.download = 'source.zip';
        download.dataset.deliveryFocus='source:'+href;
        checked.replaceChildren(download);
        if (keepFocus) download.focus({preventScroll:true});
      } else if (status.kind==='waiting') {
        checked.replaceChildren(notice);
      } else if (!checked.contains(retry)) {
        checked.replaceChildren(notice,retry);
      }
    }
    status.paint=paint;
    paint();
    panel.append(checked);
    async function read() {
      if (releaseView!==scope) return;
      let next;
      try {
        const response = await fetch(scope.projectURL+'/releases/'+encodeURIComponent(releaseId)+'/contents',
          {cache:'no-store'});
        if (response.status===404) next='missing';
        else if (!response.ok) next='undetermined';
        else {
          const payload = await response.json();
          const entries=payload?.files;
          next=Array.isArray(entries) && Number.isSafeInteger(payload?.count) && payload.count>=1 &&
            entries.length===Math.min(payload.count,100) &&
            entries.every(name=>typeof name==='string' && name.trim()) && typeof payload.readme==='string'
            ? 'ready' : 'undetermined';
        }
      } catch {
        next='undetermined';
      }
      if (releaseView!==scope || scope.sources.get(releaseId)!==status) return;
      status.kind=next; status.paint?.();
    }
  }
  function renderPage() {
    const root = byId('page'), {job,run,plan,coordination,view} = state;
    const scopeKey = view==='delivery' && job?.project_id
      ? JSON.stringify([job.id,job.project_id,state.runChoice,run?.id,run?.plan_ref,job.run_id]) : null;
    if (scopeKey!==releaseView?.key) {
      releaseView = scopeKey ? {key:scopeKey,projectURL:projectURL(),sources:new Map()} : null;
    }
    if (view !== 'graph') state.graphObserver?.disconnect();
    root.replaceChildren();
    if (!job) {
      root.append(card(state.selected ? '正在读取项目' : '新建项目后开始协作'));
      return;
    }
    if (view === 'chat') return;
    if (view === 'discussion') { renderDiscussion(root); return; }
    if (view === 'board') { root.append(renderBoard()); return; }
    if (view === 'logs') { executionLog(root); return; }
    if (view === 'versions') { root.append(renderVersions()); return; }
    if (view === 'spec') {
      const spec = state.spec || (!run ? job.discussion?.latest : null);
      const allowed = spec && !job.run_id && ['gate','failed','paused'].includes(job.status);
      const goalOnly = spec?.selection === 'goal';
      const wrap = card(goalOnly ? '目标卡' : '方案与约束',
        allowed && state.spec ? button(goalOnly ? '编辑目标' : '编辑当前方案',openSpec) : null);
      if (!spec) wrap.append(el('p',run ? '正在读取本次运行所用规格。' : '方案生成后可查看。','muted'));
      else {
        if (!goalOnly && job.restart && !state.runChoice && !run) {
          wrap.firstChild.append(button('精简为产品目标卡',openGoalDraft));
        }
        const handoff = job.spec_return;
        if (handoff?.kind === 'inheritance' && !run && (!state.runChoice || state.runChoice === 'plan') &&
            spec.version >= handoff.revised_version) {
          const status = spec.status === 'confirmed' ? '已确认' : '等待确认';
          wrap.append(el('p','方案 v'+spec.version+' 沿用已确认的 v'+handoff.source_version+' · '+status,'muted'));
          wrap.append(operation('查看继承来源 v'+handoff.source_version,async () => {
            const source = await request('/preview/projects/'+job.project_id+'/specifications/'+
              handoff.spec_id+'/versions/'+handoff.source_version);
            renderSpecification(dialog('已确认的来源方案'),source);
          }));
        }
        const baseline = job.iteration_base;
        if (baseline && !state.runChoice) {
          wrap.append(el('p','续作源码 · '+(baseline.run_id ? baseline.run_id+' · ' : '')+
            baseline.commit.slice(0,7),'muted'));
        }
        renderSpecification(wrap,spec);
      }
      root.append(wrap);
      return;
    }
    if (view === 'arbitration') {
      if (active() && job.execution_recovery?.run_id === run.id) root.append(executionRecovery(job));
      const wrap = card('契约仲裁');
      if (run) renderIssues(wrap);
      else wrap.append(el('p','选中一次开发运行后，可查看这轮提报的契约问题。','muted'));
      root.append(wrap); return;
    }
    if (view === 'graph') {
      const wrap = card('任务依赖');
      const expectedRun = state.missingRun || state.runChoice === 'plan' ? null : state.runChoice || job.run_id;
      const model = graphHandoffModel(plan,run,job.project_id,expectedRun);
      if (plan?.tasks?.length) {
        const tool = el('div',null,'graph-toolbar');
        const zoom = el('span','100%','zoom-label');
        const graph = diagram(factor=>{ zoom.textContent = Math.round(factor*100)+'%'; },model);
        tool.append(button('−',()=>graph.zoom(.8)),zoom,button('＋',()=>graph.zoom(1.25)),
          button('适应画布',()=>graph.fit()),button('定位当前节点',()=>graph.locate(focusTask())));
        tool.firstChild.setAttribute('aria-label','缩小画布');
        tool.children[2].setAttribute('aria-label','放大画布');
        wrap.classList.add('graph-card','has-flow-summary');
        if (graph.compact) wrap.classList.add('flow-compact');
        const activeCount = tasks().filter(task=>snapshot(task.id)?.state === 'running').length;
        const limit = Number.isSafeInteger(plan.max_parallel) && plan.max_parallel > 0 ?
          '计划并行上限 '+plan.max_parallel : '并行上限未登记';
        const parallel = el('span',model.bound ? '当前执行 '+activeCount+' 项 · '+limit : limit,'muted');
        const goto = button('查看直接交接',() => {
          const handoff = byId('studio-handoffs');
          handoff?.scrollIntoView({block:'start'});
          handoff?.querySelector('h2')?.focus({preventScroll:true});
        });
        goto.classList.add('flow-jump');
        goto.dataset.graphFocus = 'handoff-jump';
        wrap.firstChild.append(parallel,goto);
        wrap.append(renderGraphPlanSummary(plan,model),graph.element,tool);
      } else wrap.append(el('p','编排完成后会显示节点和依赖。','muted'));
      root.append(wrap,renderGraphHandoffs(model),renderGraphContract());
      return;
    }
    const locationButton = job.project_id ? button('仓库与交付位置',event=>{
      const key=event.currentTarget.dataset.deliveryFocus;
      locations(releaseView && key ? {scope:releaseView,key} : null);
    }) : null;
    if(locationButton) locationButton.dataset.deliveryFocus='locations';
    const shipping = card('交付文件',locationButton);
    const runReleases = run ? (job.releases || []).filter(item => item?.run_id === run.id) : [];
    const releases = runReleases.filter(item => releaseMatchesRun(item,run.id,run.plan_ref));
    if (!releases.length) {
      shipping.append(el('p',runReleases.length ?
        '未找到与所选编排版本匹配的交付记录，暂不提供下载。' : '所选版本还没有生成交付包。','muted'));
      if (!run && job.releases?.some(item=>job.runs?.some(prior=>prior.id===item.run_id)))
        shipping.append(el('p','要查看历史交付，请在上方选中对应的运行。','muted'));
    }
    for (const item of releases) {
      const release = el('section',null,'release');
      release.append(el('strong',item.run_id || '项目交付'),el('p',item.release_directory || item.path || '','file-path'));
      if (item.git_branch && item.git_commit) release.append(el('p',
        '续作分支 '+item.git_branch+' · '+item.git_commit.slice(0,7),'muted'));
      const row = el('div',null,'row');
      const files = (item.release_files || []).filter(name => /\.exe$/i.test(name));
      for (const name of new Set(files)) {
        if (name && item.release_id && /^[A-Za-z0-9._-]{1,200}$/.test(name)) row.append(
          link('下载 '+name,projectURL()+'/releases/'+item.release_id+'/files/'+name));
      }
      release.append(row);
      if (releaseView && item.source_archive==='source.zip' && /^[a-f0-9]{16}$/.test(item.release_id || ''))
        studioSourceCheck(release,releaseView,item.release_id,projectURL()+'/releases/'+item.release_id+'/files/source.zip');
      shipping.append(release);
    }
    root.append(shipping);
  }
  function renderBoard() {
    const {job,run,coordination} = state;
    const entry = runRecord(run?.id), version = entry?.product_version;
    const parent = runRecord(entry?.parent_run);
    const board = card('本轮黑板',parent ? button('对比来源版本',() => compareVersion(entry,parent)) : null);
    if (version?.goal || (!run && job.delivery_scope?.path)) {
      board.append(el('p',version?.goal || job.delivery_scope.path,'document-text'));
    }
    if (!tasks().length) {
      board.append(el('p','任务编排完成后会出现在这里。','muted'));
      return board;
    }
    const columns = el('div',null,'board-columns');
    const categories = [
      ['待接手',item=>!['running','review','failed','input_required','done'].includes(snapshot(item.id)?.state)],
      ['执行与验收',item=>['running','review'].includes(snapshot(item.id)?.state)],
      ['待解决',item=>['failed','input_required'].includes(snapshot(item.id)?.state)],
      [statuses.done,item=>snapshot(item.id)?.state === 'done']
    ];
    for (const [label,filter] of categories) {
      const column = el('section',null,'board-column');
      column.append(el('h3',label));
      for (const item of tasks().filter(filter)) {
        const task = button(null,()=>openRoom('task',item.id),'board-task');
        task.append(el('strong',item.id+' · '+item.title),el('small','负责人：'+
          (({plan:'规划 Agent',develop:'开发 Agent',review:'验收 Agent',document:'交付 Agent'})[item.role] || item.role || '主理人')));
        const status = summarizeAttempt(latest(item.id));
        if (status) task.append(el('small',status,'short-reason'));
        const issue = (coordination.issues || []).find(entry=>entry.source === item.id && !entry.decision);
        if (issue) task.append(el('small','证据已交仲裁'));
        const environment = (latest(item.id)?.validation_checks || []).filter(check=>check.kind === 'test_environment').at(-1);
        if (environment) task.append(el('small','环境 · '+short(environment.detail,100)));
        column.append(task);
      }
      columns.append(column);
    }
    board.append(columns);
    return board;
  }
  async function compareVersion(entry,parent) {
    const wrap = dialog('对比来源版本');
    const versionLabel = item => item.product_version ? '产品 v'+item.product_version.number : item.id;
    wrap.append(el('h3',versionLabel(parent)),el('p',parent.product_version?.goal || '历史运行'),
      el('h3',versionLabel(entry)),el('p',entry.product_version?.goal || '历史运行'));
    const prefix = projectURL()+'/runs/';
    try {
      const [before,after] = await Promise.all([request(prefix+parent.id),request(prefix+entry.id)]);
      if (!byId('dialog').open || byId('dialog-title').textContent !== '对比来源版本') return;
      const counts = version => Object.values(version.tasks).filter(item=>item.state === 'done').length;
      const reused = Object.values(after.tasks).filter(item=>item.reused_from).length;
      wrap.append(el('p','通过节点 '+counts(before)+' → '+counts(after)+'，沿用 '+reused+' 项已批准成果。','muted'));
    } catch (error) { wrap.append(el('p',error.message,'muted')); }
  }
  function renderVersions() {
    const {job,run} = state;
    const graph = card('产品版本');
    const runs = [...(job.runs || [])].reverse();
    const byRun = new Map(runs.map(item=>[item.id,item]));
    const children = new Map();
    for (const item of runs) {
      const parent = byRun.has(item.parent_run) ? item.parent_run : null;
      if (!children.has(parent)) children.set(parent,[]);
      children.get(parent).push(item);
    }
    if (!runs.length) graph.append(el('p','启动首轮后，这里会显示该版本。','muted'));
    function branch(parent) {
      const list = el('ul',null,'version-branch');
      for (const item of children.get(parent) || []) {
        const row = el('li');
        const version = item.product_version;
        const status = versionRunStatus(job,item);
        const control = button(null,async () => {
          state.runChoice = item.id; state.task = null; state.room = 'group'; state.view = 'board';
          byId('message').value = ''; saveView();
          try { await refresh(); } catch (error) { say(error.message,true); }
        },'version-node');
        control.setAttribute('aria-pressed',String(run?.id === item.id));
        control.append(el('strong',version ? '产品 v'+version.number : item.id),
          el('span',status),el('small',version?.goal || '计划 v'+item.plan_version));
        row.append(control);
        if (children.has(item.id)) row.append(branch(item.id));
        list.append(row);
      }
      return list;
    }
    if (runs.length) graph.append(branch(null));
    if (run && state.coordination.issues?.length) {
      const timeline = card('本版修复与复验',button('查看完整仲裁',()=>openView('arbitration')));
      const diagnosis = {test:'测试问题',implementation:'实现问题',contract:'契约问题',
        environment:'环境问题',uncertain:'待补证据'};
      const lastPerTask = new Map(state.coordination.issues.map(item=>[item.source,item]));
      for (const issue of [...lastPerTask.values()].reverse()) {
        const decision = issue.decision;
        const owner = decision?.repair_task_id || issue.source;
        const original = snapshot(issue.source);
        const ownerDone = snapshot(owner)?.state === 'done';
        const verified = ownerDone && original?.state === 'done' && (!issue.attempt_id ||
          original.attempts?.at(-1)?.id !== issue.attempt_id);
        const label = decision ? (diagnosis[decision.diagnosis] || decisions[decision.outcome]) : '待仲裁';
        const detail = [decision?.reason || conciseError(issue.evidence),
          decision?.repair_paths?.length ? '修复文件 '+decision.repair_paths.join('、') : '',
          decision && decision.outcome !== 'defer' ? (verified ? '已通过复验' :
            ownerDone ? owner+' 已修复，等待 '+issue.source+' 复验' : '等待 '+owner+' 修复') : ''];
        timeline.append(bubble(issue.source+' · '+label,detail.filter(Boolean).join('\n')));
      }
      graph.append(timeline);
    }
    const selectedVersion = run && byRun.get(run.id);
    if (selectedVersion && versionReleaseRecorded(job,selectedVersion)) {
      graph.append(button('查看本版交付',()=>openView('delivery')));
    }
    return graph;
  }
  function focusTask() {
    return state.task || tasks().find(item=>snapshot(item.id)?.state === 'failed')?.id ||
      tasks().find(item=>snapshot(item.id)?.state === 'running')?.id || tasks()[0]?.id;
  }
  function renderSpecification(parent,spec) {
    if (spec.version) parent.append(el('p','方案 v'+spec.version,'eyebrow'));
    for (const item of spec.decisions || []) {
      const box = el('section',null,'decision-card');
      box.append(el('h3',item.scope || item.title || item.id),el('p',item.choice));
      if (item.reason && spec.selection !== 'goal') box.append(collapse('决策依据',el('p',item.reason)));
      parent.append(box);
    }
    if (spec.notes_markdown) parent.append(collapse('补充说明',el('div',spec.notes_markdown,'document-text')));
    if (state.job.delivery_scope?.path) parent.append(el('h3','本轮交付范围'),el('p',state.job.delivery_scope.path));
  }
  const proposalScoreLabels = {value:'用户价值',feasibility:'可行性',cost:'成本'};
  function showScores(container, evaluation) {
    const scores = el('div',null,'proposal-scores');
    for (const item of evaluation?.criteria || []) {
      const row = el('div',null,'proposal-score');
      const meter = el('meter');
      meter.min = 0; meter.max = 5; meter.value = item.score;
      const label = proposalScoreLabels[item.criterion] || '评分';
      meter.setAttribute('aria-label',label);
      row.append(el('strong',label+' '+item.score+'/5'),meter);
      if (item.reason) row.append(el('p',item.reason,'muted'));
      scores.append(row);
    }
    if (scores.childElementCount) container.append(scores);
  }
  function showDraft(container,draft) {
    if (!draft) return;
    container.append(el('h3',draft.title),el('p',draft.summary));
    const claims = el('ul');
    for (const claim of draft.claims || []) claims.append(el('li',claim.text));
    if (claims.childElementCount) container.append(claims);
  }
  function viewProposalVersion(job,version) {
    const path = '/preview/projects/'+job.project_id+'/specifications/'+version.id+'/versions/'+version.version+'/handoff';
    return request(path).then(value => {
      const panel = dialog('方案 v'+version.version);
      const earlier = (job.proposal_room?.versions || []).find(item=>item.version===version.version-1);
      if (earlier) panel.append(operation('对照上一版',async () => {
        const old = await request('/preview/projects/'+job.project_id+'/specifications/'+earlier.id+'/versions/'+earlier.version);
        const comparison = el('div',null,'proposal-comparison');
        const left = card('上一版'), right = card('选中版本');
        renderSpecification(left,old); renderSpecification(right,value.specification);
        comparison.append(left,right);
        dialog('比较方案 v'+earlier.version+' 和 v'+version.version).append(comparison);
      }));
      renderSpecification(panel,value.specification);
      for (const draft of value.drafts || []) {
        const record = card(draft.id+' 组的原始草案和评分');
        showDraft(record,draft);
        showScores(record,(value.evaluations || []).find(item=>item.draft_id===draft.id));
        panel.append(collapse(draft.id+' 组 · 草案与评分',record));
      }
      if (version.group_count && value.specification.selection !== 'goal') {
        const form = el('form',null,'form');
        const direction = field(form,'分支讨论方向','input'); direction.required = true; direction.maxLength = 500;
        panel.append(collapse('从这版开讨论分支',form));
        submit(form,'创建讨论分支',async () => {
          await request('/workspace/steward/'+job.id+'/discussion',{action:'fork',version:version.version,text:direction.value});
          closeDialog(); await jobs(); await refresh();
          say('分支已建立，可以在方案版本下打开。');
        });
      }
    });
  }
  function renderDiscussion(root) {
    const {job} = state, data = job.proposal_room || {}, groups = job.groups || [];
    const live = groups.find(item=>item.id===state.discussionGroup) || groups[0];
    const routes = card('讨论路线');
    const track = el('ol',null,'proposal-track');
    const stages = [['groups','分组'],['race','独立出案'],['evaluate','独立评分'],['merge','整合']];
    if (job.settings.discussion_mode === 'poker') stages.push(['discussion','多轮讨论']);
    stages.push(['decisions','整理规格']);
    const index = ['confirm','plan','start','develop','delivery'].includes(job.stage) && groups.length
      ? stages.length : stages.findIndex(([key])=>key===job.stage);
    for (const [position,[key,title]] of stages.entries()) {
      const step = el('li',title);
      if (key===job.stage) step.setAttribute('aria-current','step');
      else if (index > position) step.classList.add('finished');
      track.append(step);
    }
    routes.append(track);
    if (!groups.length) routes.append(el('p',job.stage === 'groups' ? '正在确定各组的讨论方向。' :
      '本轮暂无小组路线。选择「重新出案」可以启动多组讨论。','muted'));
    const team = el('div',null,'proposal-routes'); team.setAttribute('aria-label','选择讨论小组');
    for (const group of groups) {
      const evaluation = data.evaluations?.find(item=>item.draft_id===group.id);
      const tab = button(group.id+' 组',() => { state.discussionGroup=group.id; render(); },'proposal-route');
      tab.setAttribute('aria-pressed',String(live?.id===group.id));
      tab.append(el('strong',group.focus),el('small',evaluation ? '已评分' : group.step || '等待出案'));
      team.append(tab);
    }
    if (team.childElementCount) routes.append(team);
    root.append(routes);

    if (live) {
      const layout = el('div',null,'proposal-columns');
      const record = card(live.id+' 组讨论');
      const material = data.materials?.[live.id] || {};
      if (!material.ideas?.length && !data.drafts?.some(item=>item.id===live.id)) {
        record.append(el('p',live.step || '小组开始构思后，讨论内容会在这里逐条出现。','muted'));
      }
      for (const idea of material.ideas || []) {
        record.append(bubble(idea.role,idea.proposal));
        if (idea.risk) record.append(bubble('需要核对的风险',idea.risk));
      }
      if (material.challenge) record.append(bubble('组内质疑',material.challenge));
      showDraft(record,data.drafts?.find(item=>item.id===live.id));
      const discussion = job.discussion;
      const rounds = [...(discussion?.rounds || []), ...(discussion?.active?.results ? [discussion.active] : [])];
      for (const round of rounds) {
        for (const [id,item] of Object.entries(round.deliberations?.[live.id] || {})) {
          const topic = (discussion?.topics || []).find(entry=>entry.id===id);
          record.append(bubble('第 '+round.number+' 轮 · '+(topic?.question || id),item.summary));
        }
        for (const result of round.results || []) {
          const vote = (result.votes || []).find(item=>item.group_id===live.id);
          if (vote) record.append(bubble('第 '+(round.number || round.round)+' 轮 · '+(result.question || result.id),vote.reason));
        }
      }
      const scoring = card('独立评分');
      const evaluated = (data.evaluations || []);
      for (const group of groups) {
        const block = el('section',null,'decision-card');
        block.append(el('h3',group.id+' 组'));
        const evaluation = evaluated.find(item=>item.draft_id===group.id);
        if (evaluation) showScores(block,evaluation);
        else block.append(el('p',group.finished ? '等待评审结果' : '等待小组提交草案','muted'));
        scoring.append(block);
      }
      const chat = card('与 '+live.id+' 组对话');
      const key = job.id+'/'+live.id, status = el('p',state.groupErrors.get(key) || '', 'muted');
      status.setAttribute('role','status');
      const turns = (data.turns || []).filter(item=>item.group_id===live.id);
      for (const item of turns) {
        chat.append(bubble('你',item.text,'mine'));
        if (item.answer) chat.append(bubble(item.state==='answered' ? live.id+' 组' : '系统回执',item.answer));
        else chat.append(el('p','消息已记录，等待小组答复…','muted'));
      }
      const form = el('form',null,'form');
      const input = field(form,'给 '+live.id+' 组发消息','textarea',state.groupInputs.get(key) || '');
      input.id='group-message'; input.rows=3; input.required=true; input.maxLength=1500;
      input.oninput=() => state.groupInputs.set(key,input.value);
      const send = button(state.groupSending.has(key) ? '正在发送…' : '发送',null,'primary');
      send.type='submit'; send.disabled=state.groupSending.has(key);
      form.append(send,status);
      form.onsubmit = async event => {
        event.preventDefault();
        const text = input.value.trim();
        if (!text || state.groupSending.has(key)) return;
        state.groupSending.add(key); state.groupErrors.delete(key); send.disabled=true; status.textContent='正在发送…';
        try {
          await request('/workspace/steward/'+job.id+'/discussion',{action:'group_chat',group_id:live.id,text});
          if (state.groupInputs.get(key)?.trim()===text) state.groupInputs.delete(key);
        } catch(error) { state.groupErrors.set(key,error.message); }
        finally {
          state.groupSending.delete(key);
          if (state.job?.id===job.id) { state.graphKey=null; await refresh(); }
        }
      };
      chat.append(form);
      const aside = el('div',null,'proposal-aside');
      aside.append(scoring,chat);
      layout.append(record,aside); root.append(layout);
    }

    const versions = card('方案版本');
    const timeline = el('ol',null,'proposal-versions');
    for (const version of data.versions || []) {
      const row = el('li');
      row.append(operation('v'+version.version+' · '+(version.status==='confirmed' ? '已确认' : '草稿'),
        () => viewProposalVersion(job,version)),el('small',version.label || '第 '+version.round+' 轮','muted'));
      timeline.append(row);
    }
    if (timeline.childElementCount) versions.append(timeline);
    else versions.append(el('p','整合草案发布后，就能在这里查看它和后续修订。','muted'));
    for (const branch of data.branches || []) {
      const row = el('div',null,'proposal-branch');
      row.append(el('span','从 v'+branch.version+' 开出'),button(branch.title,()=>select(branch.job_id,{view:'discussion'})));
      row.append(operation('对比分支',async () => {
        const endpoint = '/workspace/steward/'+job.id+'/discussion';
        const preview = await request(endpoint,{action:'compare_branch',branch_id:branch.job_id});
        const form = el('form',null,'form'), panel = dialog('对比分支决定');
        if (!preview.changes.length) {
          panel.append(el('p','分支还没有可采纳的议题变化。'));
          return;
        }
        const canAdopt = job.stage === 'discussion' && ['gate','paused','failed'].includes(job.status) &&
          !job.discussion?.active;
        const checks = preview.changes.map(item => {
          const select = field(form,item.question,'input','', 'checkbox');
          select.disabled = !canAdopt;
          form.append(el('p','主线：'+(item.main || '未决定')),el('p','分支：'+item.branch));
          return [select,item.id];
        });
        panel.append(form);
        if (canAdopt) submit(form,'采纳所选决定',async () => {
          const selected = checks.filter(([toggle])=>toggle.checked).map(([,id])=>id);
          if (!selected.length) throw new Error('请勾选要采纳的决定。');
          await request(endpoint,{action:'merge_branch',branch_id:branch.job_id,selected,
            main_version:preview.main_version,branch_version:preview.branch_version});
          closeDialog(); await refresh();
        });
      }));
      versions.append(row);
    }
    if (data.parent) versions.append(button('返回原讨论 v'+data.parent.version,()=>select(data.parent.job_id,{view:'discussion'})));
    root.append(versions);
  }
  function openGoalDraft() {
    byId('project-menu').open = false;
    const form = el('form',null,'form');
    form.append(el('p','从原需求和你追加的要求整理一份待确认的目标卡。历史方案、编排和源码仍可查。'));
    dialog('精简方案').append(form);
    submit(form,'生成目标卡',async () => {
      state.runChoice = null;
      await command('product_goals','精简为产品目标卡');
      closeDialog(); openView('spec');
    });
  }
  function confirmRestart(action, {desktop = false} = {}) {
    const job = state.job, checkpoint = job.restart, redesign = action === 'rerace';
    const label = desktop ? '按 Windows 流程重新编排' : redesign ? '重新出案' : '重新编排';
    const form = el('form',null,'form'), panel = dialog(label);
    form.append(el('p',redesign
      ? '各组将按现有需求重新出案。新方案和开工计划分别等你确认。'
      : desktop
        ? '沿用已确认的方案和可继承的源码。新计划会把源码测试安排在开发阶段，把 EXE 验收安排在打包之后。新计划等你确认后才开工。'
        : '沿用已确认的方案，重新生成任务、依赖和排期。新计划等你确认后才开工。'));
    form.append(el('p','本项目的方案、计划版本和运行记录都会保留。'+
      (checkpoint.run_id ? '操作适用于当前流程 '+checkpoint.run_id+'。' : ''),'muted'));
    form.append(button('取消',closeDialog));
    panel.append(form);
    submit(form,'确认'+label,async () => {
      await request('/workspace/steward/'+job.id+'/chat',{
        command:action,message:'确认'+label,confirmation:{restart:checkpoint}});
      closeDialog();
      state.runChoice = null;
      openView(redesign ? 'discussion' : 'graph');
      await refresh();
      say('已开始'+label+'。');
    });
  }

  function executionLog(root) {
    const {run,job} = state, project = job.project_id, jobId = job.id;
    const panel = el('div',null,'run-log-page');
    const now = card('当前进展',job.groups?.length ?
      button('查看小组讨论与评分',()=>openView('discussion')) : null);
    const currentBody = el('div',null,'run-log-current');
    now.append(currentBody);
    const status = el('span','正在读取记录…','muted');
    status.setAttribute('role','status');
    const records = card('执行记录',status), history = el('ol',null,'execution-log');
    history.setAttribute('aria-label','运行日志，最新记录在前');
    const older = button('加载较早记录',() => loadOlder());
    older.hidden = true;
    const olderStatus = el('p','','muted');
    olderStatus.setAttribute('role','status');
    olderStatus.hidden = true;
    records.append(history,older,olderStatus);
    panel.append(now,records);
    root.append(panel);
    if (logPlanSelected()) {
      currentBody.append(el('p','当前计划 · 要查看执行记录，请先选择一个运行。','run-log-overview'));
      status.hidden = true;
      history.append(el('li','未选择运行，不显示运行日志。','run-log-empty'));
      return;
    }
    const definitions = new Map(tasks().map(task=>[task.id,task]));
    const titleFor = id => definitions.get(id)?.title;
    const outcomes = {passed:'通过',failed:'未通过',blocked:'遇到阻塞',not_run:'未执行'};
    const actions = {
      'run.started':'开始本轮运行','run.paused':'暂停派发新任务','run.resumed':'恢复派发',
      'run.stopped':'本轮已归档','run.completed':'本轮完成','task.dispatched':'开始执行',
      'worker.progress':'正在执行','worker.check_finished':'检查结束',
      'worker.checkout_prepared':'已创建隔离分支并纳入前置产物',
      'worker.model_requested':'正在处理文件','worker.checkpoint_saved':'已保存候选文件',
      'worker.checkpoint_restored':'已从检查点取回文件','worker.repair_scope':'已确定追加修复的文件',
      'worker.repair_started':'已接手修复','task.failed':'本次未通过','task.retry_requested':'已安排复验',
      'task.revalidation_requested':'旧产物需要重新验证','task.reused':'沿用已验收产物',
      'artifact.rejected':'已交回修改','contract.issue':'发现问题，提交仲裁',
      'contract.decision':'已作出仲裁决定','task.conversation':'节点对话','room.message':'协作消息'
    };
    const failures = {OUTPUT_INVALID:'候选产物检查未通过',MERGE_CONFLICT:'前置分支合并冲突',
      EXECUTION_FAILED:'执行未完成',WORKER_TIMEOUT:'执行超时',CONTRACT_UPDATED:'执行期间收到新版约定'};
    const path = run ? '/api/v2/projects/'+project+'/runs/'+run.id+'/events' : null;
    const pageSize = 60;
    let cursor = Math.max(0,(run?.latest_event_seq || 0)-pageSize), first = cursor, loading = false;
    const rows = new Map();
    const visible = () => panel.isConnected && state.view === 'logs' && state.job?.id === jobId;
    function artifactTransition(event) {
      if (event.type !== 'artifact.submitted' && event.type !== 'artifact.approved') return null;
      const data = event.payload || {}, definition = definitions.get(event.task_id);
      // Only the selected run's plan and the saved event can establish the review path.
      const known = run && event.run_id === run.id && typeof data.artifact_id === 'string' &&
        !!data.artifact_id.trim() && Number.isSafeInteger(data.version) && data.version > 0;
      const hasAttempt = typeof event.attempt_id === 'string' && !!event.attempt_id.trim();
      const reviewed = known && definition?.review_required === true;
      const automatic = known && definition?.review_required === false;
      if (event.type === 'artifact.submitted') {
        if (reviewed && hasAttempt) return ['候选已提交审查','产物已保存，提交时需要审查。'];
        if (automatic && hasAttempt) return ['候选产物已登记','已保存候选产物，本任务不要求审查。'];
        return ['候选产物已登记','已保存候选产物，未确认审查要求。'];
      }
      if (reviewed && event.attempt_id === null) return ['产物已通过审查','这版产物通过了审查，可交接给依赖它的任务。'];
      if (automatic && hasAttempt) return ['产物已自动放行','本任务不要求审查，产物可交接；不代表功能已验收。'];
      return ['已记录产物放行','已有放行记录，未确认放行方式。'];
    }
    function describe(event) {
      const data = event.payload || {};
      switch (event.type) {
        case 'worker.check_finished': {
          const verb = data.kind === 'unit_tests' ? '自动测试' : '检查';
          return [verb+' '+(outcomes[data.status] || '已完成'), data.path].filter(Boolean).join(' · ');
        }
        case 'task.failed': return failures[data.code] || '这次尝试未完成。失败证据可在任务详情中查看。';
        case 'contract.decision': return [
          decisions[data.outcome],
          data.repair_task_id ? '由 '+(titleFor(data.repair_task_id) || data.repair_task_id)+' 接手' : '',
          short(data.reason,180)
        ].filter(Boolean).join(' · ');
        case 'worker.repair_started': return data.candidate_attempt_id
          ? '本次沿用上一次的候选和失败证据继续修。' : '本次已收到修复要求。';
        case 'task.conversation': return short(data.answer || data.message,180);
        case 'contract.issue': return conciseError(data.evidence);
        default: return short(data.message || data.note || data.reason || data.path || data.paths?.join('、'),180);
      }
    }
    function currentActivity() {
      const current = state.run?.id === run?.id ? state.run : run;
      const liveJob = !state.runChoice || state.job.run_id === run?.id ? state.job : null;
      const counts = Object.values(current?.tasks || {});
      const running = counts.filter(task=>task.state === 'running');
      const reviewing = counts.filter(task=>task.state === 'review');
      const blocked = counts.filter(task=>['failed','blocked','input_required'].includes(task.state));
      const phase = labels[liveJob?.stage] || '开发与验收';
      const message = liveJob?.error ? conciseError(liveJob.error) : liveJob?.gate
        ? ({spec:'等待确认方案。',plan:'等待确认任务编排后开工。',verification:'等待确认验收。',delivery:'等待确认交付。',discussion:'等待确认讨论结果。'})[liveJob.gate]
        : liveJob?.status === 'completed' || current?.state === 'completed' && !liveJob
          ? '本轮已完成。' : liveJob?.status === 'cancelled' || current?.state === 'stopped'
            ? '这是已归档的运行。' : liveJob?.activity || '等待可以执行的任务。';
      currentBody.replaceChildren(el('p',phase+' · '+(message || '等待下一步。'),'run-log-overview'));
      if (counts.length) currentBody.append(el('p',
        running.length+' 项执行中 · '+reviewing.length+' 项待审查 · '+blocked.length+' 项待处理 · '+
        counts.filter(task=>task.state === 'done').length+' / '+counts.length+' 项完成','muted'));
      const active = el('ul',null,'run-log-active');
      for (const task of [...running,...reviewing,...blocked]) {
        const label = task.activity?.at(-1)?.label || (task.state === 'failed' ? summarizeAttempt(task.attempts?.at(-1)) : '');
        const item = el('li');
        item.append(el('strong',titleFor(task.task_id) || task.task_id),
          el('span',label || statuses[task.state] || '等待更新'));
        active.append(item);
      }
      if (active.childElementCount) currentBody.append(active);
    }
    function makeRow(key,time,label,action,description,details,sequence = 0) {
      if (rows.has(key)) return;
      const row = el('li',null,'run-log-row');
      const when = el('time',new Date(time).toLocaleTimeString());
      when.dateTime = new Date(time).toISOString();
      const summary = el('div',null,'run-log-step');
      summary.append(el('span',label,'muted'),el('strong',action));
      if (description) summary.append(el('p',description));
      if (details) summary.append(collapse('查看技术详情',el('pre',details)));
      row.append(when,summary);
      const sourceOrder = key.startsWith('stage:') ? 0 : 1;
      const seq = Number.isSafeInteger(sequence) && sequence > 0 ? sequence : 0;
      rows.set(key,{time,sourceOrder,seq,row});
    }
    function addEvents(events) {
      for (const event of events) {
        const at = Date.parse(event.created_at);
        if (!Number.isFinite(at)) continue;
        const [label,description] = artifactTransition(event) || [actions[event.type] || '补充记录',describe(event)];
        makeRow('run:'+event.seq,at,titleFor(event.task_id) || '本轮流程',label,description,
          JSON.stringify({event:event.type,attempt:event.attempt_id,...event.payload},null,2),event.seq);
      }
    }
    function addStageEvents() {
      if (state.runChoice && state.job.run_id !== run?.id) return;
      for (const event of state.job.events || []) {
        const applyingExperience = /使用项目档案或经验/.test(event.title);
        const failed = /失败|退回|未能推进/.test(event.title);
        const message = applyingExperience ? '参考已有项目记录处理当前步骤。'
          : failed ? conciseError(event.detail) : short(event.detail,180);
        makeRow('stage:'+event.time,event.time*1000,'项目主理人 · '+(labels[event.stage] || '流程'),
          event.title,message,event.detail);
      }
    }
    function renderRows() {
      // At an equal time, keep stage rows grouped first; run rows have a stored sequence.
      const content = [...rows.values()].sort((left,right)=>right.time-left.time ||
        left.sourceOrder-right.sourceOrder || right.seq-left.seq).map(item=>item.row);
      if (!content.length) history.replaceChildren(el('li','尚无运行记录。','run-log-empty'));
      else for (const [index,row] of content.entries()) {
        if (history.children[index] !== row) history.insertBefore(row,history.children[index] || null);
      }
      for (const empty of history.querySelectorAll('.run-log-empty')) {
        if (content.length) empty.remove();
      }
      older.hidden = !path || first === 0;
    }
    async function loadOlder() {
      if (loading || first === 0) return;
      loading = true; older.setAttribute('aria-disabled','true');
      const before = Math.max(0,first-pageSize);
      olderStatus.hidden = false;
      olderStatus.textContent = '正在读取较早的记录…';
      try {
        const page = await request(path+'?after='+before+'&limit='+(first-before));
        if (!visible()) return;
        addEvents(page.items);
        first = before;
        const focusWasOnOlder = document.activeElement === older;
        renderRows();
        olderStatus.textContent = '';
        olderStatus.hidden = true;
        if (focusWasOnOlder && older.hidden) {
          const heading = records.querySelector('h2');
          heading.tabIndex = -1;
          heading.focus();
        }
      } catch (error) {
        if (visible()) olderStatus.textContent = '没能读取较早的记录，可以再试一次。';
      } finally { loading = false; older.removeAttribute('aria-disabled'); }
    }
    async function next() {
      if (!visible()) return;
      currentActivity();
      addStageEvents();
      try {
        if (path && !loading) {
          let page;
          do {
            page = await request(path+'?after='+cursor+'&limit='+pageSize);
            if (!visible()) return;
            addEvents(page.items);
            cursor = page.next_after;
          } while (page.has_more);
        }
        renderRows();
        status.textContent = '最新在前 · 自动更新';
      } catch (error) {
        renderRows();
        status.textContent = '日志暂时读不到，正在重连。';
      }
      setTimeout(next,2500);
    }
    next();
  }

  function plannedOutputs(task) {
    return (task.outputs || []).map(output => {
      if (output.path) return output.path;
      if (output.kind === 'text') return output.id ? '文本 ' + output.id : '文本';
      return '';
    }).filter(Boolean);
  }
  // Mirror candidate_checks.test_paths and planner._acceptance_commands.
  // These are plans, not evidence that a command ran or passed.
  function plannedAcceptanceCommands(task) {
    const commands = new Set();
    for (const output of task.outputs || []) {
      const path = output.path;
      if (!path) continue;
      const parts = path.split('/');
      const name = parts.pop();
      if (parts.some(part => (part !== '.' && part.startsWith('.')) ||
          ['node_modules','vendor','fixtures','__pycache__'].includes(part))) continue;
      if (/^(test_.*|.*_test)\.py$/.test(name)) {
        const parent = parts.join('/') || 'tests';
        commands.add('python -m unittest discover -s ' + parent + ' -p ' + name);
      } else if (/\.(test|spec)\.(mjs|cjs|js)$/.test(name)) {
        commands.add('node --test ' + path);
      }
    }
    return [...commands];
  }
  function hasPlannedNpmProject(task) {
    if (!(task.outputs || []).some(out => /\.(js|mjs|cjs|ts|tsx|jsx)$/.test(out.path || ''))) return false;
    return tasks().some(item => (item.outputs || []).some(out =>
      out.kind === 'git_commit' && (out.path || '').replace(/^(?:\.\/+)+/, '') === 'package.json'));
  }
  function taskFixtures(task) {
    return (task.outputs || []).map(item => item.path).filter(path => path &&
      path.split('/').some(part => ['fixtures','testdata','test_data'].includes(part)));
  }
  const roleLabels = {plan:'规划 Agent',develop:'开发 Agent',integrate:'集成 Agent',review:'验收 Agent',docs:'交付 Agent'};
  const graphPhaseNames = {planning:'规划',development:'业务开发',integration:'集成',verification:'验收',documentation:'说明'};
  // Snapshot id/version pairs are exact claim receipts; producer and output
  // ownership come from the selected run's artifact records, never from IDs.
  function recordedRefKey(ref) {
    return typeof ref?.id === 'string' && ref.id && Number.isSafeInteger(ref.version) && ref.version > 0
      ? JSON.stringify([ref.id,ref.version]) : null;
  }
  function claimedArtifactIndex(tasks) {
    const index = new Map();
    for (const [taskId,task] of Object.entries(tasks)) {
      for (const record of Array.isArray(task?.artifacts) ? task.artifacts : []) {
        const key = recordedRefKey(record);
        if (key === null) continue;
        // Refuse duplicate keys anywhere in the received run, even if only
        // one copy looks approved or belongs to a direct predecessor.
        if (index.has(key)) index.set(key,null);
        else index.set(key,{taskId,record,ownerMatches:
          (!Object.hasOwn(task,'task_id') || task.task_id === taskId) &&
          (!Object.hasOwn(record,'task_id') || record.task_id === taskId)});
      }
    }
    return index;
  }
  function graphHandoffModel(plan, run, projectId, expectedRunId) {
    const list = Array.isArray(plan?.tasks) ? plan.tasks : [];
    const byId = new Map(list.map(task=>[task.id,task]));
    const phases = new Map();
    for (const task of list) {
      const phase = Object.hasOwn(graphPhaseNames,task.phase) ? task.phase : 'other';
      phases.set(phase,(phases.get(phase) || 0)+1);
    }
    const groups = [...Object.entries(graphPhaseNames),['other','其它阶段']]
      .map(([key,label])=>({label,count:phases.get(key) || 0})).filter(group=>group.count);
    const bound = Boolean(run && projectId && expectedRunId && run.id === expectedRunId &&
      run.project_id === projectId && run.plan_ref?.id === plan?.id && run.plan_ref?.version === plan?.version);
    const scopedTasks = bound ? run.tasks || {} : {};
    const recordIndex = claimedArtifactIndex(scopedTasks);
    const edges = [];
    let missing = 0;
    for (const consumer of list) {
      for (const id of new Set(Array.isArray(consumer.depends_on) ? consumer.depends_on : [])) {
        const producer = byId.get(id);
        if (!producer || producer === consumer) { missing++; continue; }
        const planned = (producer.outputs || []).map(out=>({id:out.id,
          label:out.path || (out.kind === 'text' ? (out.id ? '文本 '+out.id : '文本') : '')}));
        const paths = new Map(planned.filter(out=>out.id && out.label).map(out=>[out.id,out.label]));
        const format = out=>(paths.get(out.output_id) || out.output_id+'（计划路径未登记）')+' · v'+out.version+
          (typeof out.commit_sha === 'string' && /^[a-f0-9]{40}$/i.test(out.commit_sha) ? ' · '+out.commit_sha.slice(0,8) : '');
        const records = (scopedTasks[id]?.artifacts || []).filter(out=>typeof out?.id === 'string' && out.id &&
          typeof out.output_id === 'string' && out.output_id && Number.isSafeInteger(out.version) && out.version > 0);
        const approved = new Map();
        for (const out of records) if (out.status === 'approved' &&
            (approved.get(out.output_id)?.version || 0) < out.version) approved.set(out.output_id,out);
        const runningTask = scopedTasks[consumer.id];
        const attempt = runningTask?.attempts?.at(-1);
        const inputs = typeof attempt?.id === 'string' && attempt.id &&
          Number.isSafeInteger(attempt.number) && attempt.number > 0 &&
          (!Object.hasOwn(runningTask,'task_id') || runningTask.task_id === consumer.id) &&
          (!Object.hasOwn(attempt,'task_id') || attempt.task_id === consumer.id) &&
          Array.isArray(attempt.input_versions) ? attempt.input_versions : [];
        const consumed = new Set();
        for (const input of inputs) {
          const match = recordIndex.get(recordedRefKey(input));
          if (!match?.ownerMatches || match.taskId !== id) continue;
          const exact = match.record;
          if (exact.status !== 'approved' || !paths.has(exact.output_id) ||
              Object.keys(input).some(key=>!['id','version','task_id','output_id'].includes(key)) ||
              (Object.hasOwn(input,'task_id') && input.task_id !== id) ||
              (Object.hasOwn(input,'output_id') && input.output_id !== exact.output_id)) continue;
          consumed.add(format(exact));
        }
        edges.push({producer,consumer,planned:planned.map(out=>out.label).filter(Boolean),
          approved:[...approved.values()].map(format),consumed:[...consumed],attempt:attempt?.number});
      }
    }
    return {bound,groups,edges,missing};
  }
  function renderGraphPlanSummary(plan, model) {
    const wrap = el('div',null,'flow-summary');
    const version = [plan.id,Number.isSafeInteger(plan.version) ? 'v'+plan.version : ''].filter(Boolean).join(' ');
    const pending = state.job.confirmation;
    const waiting = state.job.status === 'gate' && state.job.gate === 'plan' &&
      pending?.project_id === state.job.project_id && pending?.id === plan.id && pending?.version === plan.version;
    const amended = state.job.plan_amendment;
    const runLabel = model.bound ? '所选运行 '+state.run.id :
      state.run ? '计划与所选运行不匹配 · 不显示运行证据' :
      amended ? (amended.state === 'reviewing' ? '仅复核计划修改 · 未开工' : '修改草稿 · 尚未复核 · 未开工') :
      waiting ? '待确认计划 · 未选运行' :
      state.job.stage === 'plan' && state.job.status !== 'completed' ? '编排草案 · 未选运行' :
      '当前计划快照 · 未选运行';
    wrap.append(el('p',version+' · '+runLabel,'flow-scope'));
    const groups = el('ul',null,'flow-stages');
    groups.setAttribute('aria-label','按计划阶段统计任务');
    for (const group of model.groups) groups.append(el('li',group.label+' '+group.count));
    wrap.append(groups);
    return wrap;
  }
  function renderGraphHandoffs(model) {
    const wrap = card('直接交接');
    wrap.classList.add('flow-handoffs');
    wrap.id = 'studio-handoffs';
    wrap.querySelector('h2').tabIndex = -1;
    if (!tasks().length) {
      wrap.append(el('p','编排完成后才显示直接前置和交接。','muted'));
      return wrap;
    }
    const all = state.handoffMode === 'all', selected = focusTask();
    const toggle = button(all ? '只看所选节点' : '查看全部交接',() => {
      state.handoffMode = all ? 'focus' : 'all'; render();
    });
    toggle.dataset.graphFocus = 'handoff-mode';
    wrap.firstChild.append(toggle);
    const controls = el('label','聚焦节点','flow-focus');
    const select = pick(el('select'),tasks().map(t=>[t.id,t.id+' · '+t.title]));
    select.dataset.graphFocus = 'handoff-node';
    select.value = selected || '';
    select.onchange = () => {
      state.task = select.value;
      state.handoffMode = 'focus'; saveView(); render();
    };
    controls.append(select); wrap.append(controls);
    const simulated = model.bound && (state.run.mode === 'mock' ||
      (state.run.id === state.job.run_id && state.job.summary?.mode === 'mock'));
    wrap.append(el('p',model.edges.length+' 条直接前置；'+
      (simulated ? '以下运行记录来自模拟，不代表真实交付。' :
      '计划产物、批准记录与实际领用分开显示。'),'muted'));
    if (model.missing) wrap.append(el('p','有 '+model.missing+' 条前置没有可识别的任务，不列为交接。','muted'));
    function edgeLine(edge) {
      const li = el('li',null,'flow-edge');
      li.append(el('h4',edge.producer.id+' · '+edge.producer.title+' → '+edge.consumer.id+' · '+edge.consumer.title));
      li.append(el('p','上游计划产物：'+(edge.planned.join('、') || '未登记，交接对象未知')));
      if (model.bound) {
        li.append(el('p','本运行已批准：'+(edge.approved.join('、') || '没有对应批准记录'),'muted'));
        const attempt = Number.isSafeInteger(edge.attempt) && edge.attempt > 0 ? '第 '+edge.attempt+' 次尝试' : '所选下游';
        li.append(el('p',attempt+'领用：'+(edge.consumed.join('、') || '未登记具体交接对象'),'muted'));
      }
      return li;
    }
    function section(title, edges, empty) {
      const section = el('section',null,'flow-direction'); section.append(el('h3',title+' · '+edges.length+' 条'));
      if (!edges.length) section.append(el('p',empty,'muted'));
      else { const list = el('ul',null,'flow-edge-list'); list.append(...edges.map(edgeLine)); section.append(list); }
      return section;
    }
    const grid = el('div',null,all ? 'flow-directions all' : 'flow-directions');
    if (all) grid.append(section('全部直接交接',model.edges,'当前计划没有直接前置。'));
    else grid.append(section('上游',model.edges.filter(edge=>edge.consumer.id===selected),'没有直接上游。'),
      section('下游',model.edges.filter(edge=>edge.producer.id===selected),'没有直接下游。'));
    wrap.append(grid);
    return wrap;
  }
  function renderGraphContract() {
    const wrap = card('节点契约');
    const task = tasks().find(item => item.id === focusTask()) || tasks()[0];
    if (!task) {
      wrap.append(el('p','编排完成后，选中节点会显示角色、产物、验收命令和测试数据。','muted'));
      return wrap;
    }
    const attempt = latest(task.id);
    const status = snapshot(task.id)?.state || 'planned';
    wrap.append(el('h3', task.id + ' · ' + task.title));
    wrap.append(el('p','阶段：'+(task.phase || '—')+' · 角色：'+(roleLabels[task.role] || task.role || '执行')+
      ' · 状态：'+(statuses[status] || '已规划')));
    wrap.append(el('p','前置：'+((task.depends_on || []).join('、') || '无')));
    const outputs = plannedOutputs(task);
    wrap.append(el('p','计划产物：'+(outputs.join('、') || '未登记')));
    if (task.completion_condition) wrap.append(el('p','验收条件：'+task.completion_condition));
    const commands = plannedAcceptanceCommands(task);
    if (commands.length) {
      wrap.append(el('p','计划验收命令：'+commands.length+' 条（实际执行见运行记录）'));
      wrap.append(el('pre',commands.join('\n')));
    } else {
      wrap.append(el('p','计划验收命令：本任务未单列自动测试，按验收条件执行'));
      if (hasPlannedNpmProject(task)) {
        wrap.append(el('p','可选 npm 验收：仅在根 package.json 配置 scripts.test 时可用 npm test，不是实跑记录。','muted'));
      }
    }
    const fixtures = taskFixtures(task);
    wrap.append(el('p','测试数据：'+(fixtures.length ? fixtures.join('、') : '未登记样例数据')));
    const checks = (attempt?.validation_checks || []).filter(check => !['agent_tool'].includes(check.kind));
    if (checks.length) {
      const summary = checkSummary(checks);
      summary.append(el('span','（非用例数，不代表产物已验收） · 第 '+(attempt?.number || 1)+' 次执行','muted'));
      wrap.append(summary);
    }
    const agentChecks = (attempt?.validation_checks || []).filter(check => check.kind === 'agent_tool');
    if (agentChecks.length) {
      const tools = agentChecks.slice(-6).map(check => check.detail).join('\n');
      wrap.append(collapse('最近 Agent 工具调用', el('pre', tools)));
    }
    if (attemptError(attempt)) wrap.append(el('p','最近失败：'+short(conciseError(attemptError(attempt)),180)));
    wrap.append(button('打开任务对话', () => chooseTask(task.id), 'text-link'));
    return wrap;
  }
  function diagram(onZoom, model) {
    const wrap = el('div',null,'diagram'), size = el('div',null,'diagram-size');
    const layers = el('div',null,'layers'), canvas = el('canvas');
    canvas.setAttribute('aria-hidden','true'); layers.append(canvas); size.append(layers); wrap.append(size);
    const depths = new Map(), columns = new Map(), nodes = new Map(), remaining = new Set(tasks());
    let validLayers = true;
    while (remaining.size) {
      const ready = [...remaining].filter(task => (task.depends_on || []).every(id => depths.has(id)));
      if (!ready.length) { validLayers = false; for (const task of remaining) depths.set(task.id,0); break; }
      for (const task of ready) {
        depths.set(task.id,Math.max(0,...(task.depends_on || []).map(id=>depths.get(id)+1))); remaining.delete(task);
      }
    }
    for (const task of tasks()) {
      const depth = depths.get(task.id), status = (model.bound ? snapshot(task.id)?.state : null) || 'planned';
      if (!columns.has(depth)) columns.set(depth,el('div',null,'layer'));
      const control = button(null,() => chooseTask(task.id),'node '+status);
      control.append(el('strong',task.title));
      control.title = task.title;
      control.dataset.graphFocus = 'flow-node:'+task.id;
      control.setAttribute('aria-pressed',String(focusTask() === task.id));
      const phase = Object.hasOwn(graphPhaseNames,task.phase) ? graphPhaseNames[task.phase] : '其它阶段';
      control.prepend(el('small',task.id+' · '+phase+' · '+(statuses[status] || '已规划')));
      control.append(el('small','角色：'+(roleLabels[task.role] || task.role || '执行')));
      const outputs = plannedOutputs(task);
      if (outputs.length) control.append(el('small','计划产物：'+short(outputs.join('、'),46)));
      const commands = plannedAcceptanceCommands(task);
      if (commands.length) {
        const summary = commands.length === 1 ? short(commands[0],46) : commands.length+' 条';
        control.append(el('small','计划验收命令：'+summary));
        control.title += '\n计划验收命令：\n'+commands.join('\n');
      }
      const attempt = latest(task.id);
      if (attempt?.number) control.append(el('small','第 '+attempt.number+' 次执行'));
      const agentChecks = (attempt?.validation_checks || []).filter(check => check.kind === 'agent_tool');
      if (agentChecks.length) control.append(el('small','Agent 工具 '+agentChecks.length+' 步'));
      if (task.depends_on?.length) control.append(el('small','前置 '+task.depends_on.join('、')));
      if (status === 'failed') control.append(el('small',short(conciseError(attemptError(attempt)),72)));
      const amendment = (state.coordination.amendments || []).filter(item=>item.audience.includes(task.id)).at(-1);
      if (amendment) control.append(el('small','收到契约 v'+amendment.version));
      columns.get(depth).append(control); nodes.set(task.id,control);
    }
    for (const [,column] of [...columns].sort(([a],[b])=>a-b)) layers.append(column);
    let factor = 1;
    function display(value) {
      factor = Math.max(.25,Math.min(1.6,value));
      layers.style.transform = 'scale('+factor+')';
      size.style.width = Math.ceil(layers.offsetWidth*factor)+'px';
      size.style.height = Math.ceil(layers.offsetHeight*factor)+'px';
      onZoom(factor);
    }
    function fit() {
      state.graphScale = null;
      display(Math.min(1,wrap.clientWidth/layers.offsetWidth,(wrap.clientHeight-6)/layers.offsetHeight));
    }
    function draw() {
      if (!layers.isConnected) return;
      const ctx = canvas.getContext('2d'), scale = window.devicePixelRatio || 1;
      if (!ctx) return;
      canvas.width = layers.offsetWidth*scale; canvas.height = layers.offsetHeight*scale;
      Object.assign(canvas.style,{width:layers.offsetWidth+'px',height:layers.offsetHeight+'px'});
      ctx.scale(scale,scale); ctx.strokeStyle = '#adbdcf'; ctx.fillStyle = ctx.strokeStyle;
      for (const task of tasks()) {
        const to = nodes.get(task.id);
        if (!to) continue;
        for (const id of task.depends_on || []) {
          const from = nodes.get(id);
          if (!from) continue;
          const x = from.offsetLeft+from.offsetWidth, y = from.offsetTop+from.offsetHeight/2;
          const end = to.offsetLeft, ey = to.offsetTop+to.offsetHeight/2;
          if (x >= end) continue;
          const middle = (x+end)/2;
          ctx.beginPath(); ctx.moveTo(x,y); ctx.lineTo(middle,y); ctx.lineTo(middle,ey); ctx.lineTo(end,ey); ctx.stroke();
          ctx.beginPath(); ctx.moveTo(end,ey); ctx.lineTo(end-6,ey-3); ctx.lineTo(end-6,ey+3); ctx.fill();
        }
      }
      if (state.graphScale) display(state.graphScale); else fit();
    }
    state.graphObserver?.disconnect();
    state.graphObserver = new ResizeObserver(draw);
    state.graphObserver.observe(wrap);
    requestAnimationFrame(draw);
    const compact = validLayers && nodes.size <= 6 && columns.size <= 5 &&
      [...columns.values()].every(column=>column.childElementCount <= 2);
    return {element:wrap,compact,fit,zoom(multiplier) { state.graphScale = factor*multiplier; display(state.graphScale); },
      locate(id) {
        const target = nodes.get(id);
        if (!target) return;
        target.focus({preventScroll:true});
        target.scrollIntoView({block:'nearest',inline:'center'});
      }};
  }
  function attemptError(attempt) {
    const raw = attempt?.error;
    if (!raw) return '';
    let issue = raw;
    if (typeof raw === 'string') {
      try { issue = JSON.parse(raw); }
      catch { return raw; }
    }
    if (typeof issue === 'string') return issue;
    const message = item => {
      const text = typeof item === 'string' ? item : item?.message;
      return typeof text === 'string' && text.trim() ? text : '';
    };
    const summary = message(issue);
    if (summary) return summary;
    const problems = issue?.problems;
    if (problems == null) return '';
    if (Array.isArray(problems) && !problems.length) return '';
    // Store sends both text and {message, details}. Only display the message.
    const entries = Array.isArray(problems) ? problems : [problems];
    return entries.map(message).filter(Boolean).join('\n') || '未能读取具体失败原因。';
  }
  function conciseError(text) {
    const clean = String(text || '').replace(/\x1b\[[0-9;]*m/g,'').trim();
    if (!clean) return '';
    const lines = clean.split(/\r?\n/).map(line=>line.trim()).filter(Boolean);
    if (/系统中文字体缺失或缺字/.test(clean)) return 'PDF 测试报告中文字体缺失或缺字。';
    const test = lines.find(line=>/^not ok\s+\d+\s*-\s*/i.test(line));
    if (test) return '未通过：'+short(test.replace(/^not ok\s+\d+\s*-\s*/i,''),115);
    const specific = lines.find(line=>/^(?:AssertionError|TypeError|ReferenceError|OSError|Error)[:：]/.test(line));
    if (specific && !/<\w|\b(?:actual|expected):/.test(specific)) return short(specific,137);
    const passed = clean.match(/^\s*# pass\s+(\d+)/m)?.[1];
    const failed = clean.match(/^\s*# fail\s+(\d+)/m)?.[1];
    if (passed != null && failed != null) return passed+' 项测试通过，'+failed+' 项未通过。';
    if (/<\/?[a-z][^>]*>|\n\s*at\s|\bTraceback\b/i.test(clean)) return '执行检查未通过，详细记录可展开查看。';
    return short(lines[0],135);
  }
  function summarizeAttempt(attempt) {
    const error = attemptError(attempt);
    const failed = (attempt?.validation_checks || []).find(check=>check.status === 'failed');
    const raw = failed?.detail || error;
    if (!raw && !failed) return '';
    const summary = conciseError(raw);
    const path = failed?.path || '';
    return [path && !summary.includes(path) ? path : '',summary || '检查未通过'].filter(Boolean).join(' · ');
  }
  function checkName(check) {
    const names = {unit_tests:'单元测试',json_parse:'JSON 格式检查',syntax:'语法检查'};
    return [names[check.kind] || check.name || check.kind || '执行检查',check.path].filter(Boolean).join(' · ');
  }
  function nodeStatus(id) {
    return statuses[snapshot(id)?.state] || (state.run ? '等待前置' : '已规划');
  }
  function chooseTask(id) {
    if (state.view === 'graph') {
      state.task = id; state.handoffMode = 'focus'; state.panel = true; saveView(); render(); return;
    }
    openRoom('task',id);
  }
  function draftKey(room,task) {
    return [state.selected,state.run?.id,room,task].join('/');
  }
  async function openRoom(room, task = state.task) {
    if (room === 'arbitration') { openView('arbitration'); return; }
    state.drafts.set(draftKey(state.room,state.task),byId('message').value);
    const next = state.drafts.get(draftKey(room,task)) || '';
    Object.assign(state,{room,task,view:'chat',turns:[],threadKey:null});
    byId('message').value = next;
    byId('message-status').textContent = '';
    state.panel = true;
    saveView(); render();
    if (room === 'task' && state.run) {
      try { await refresh(); } catch (error) { byId('message-status').textContent = error.message; }
    }
  }
  function renderRoom() {
    const {job,run,room,task,coordination,turns} = state;
    if (!job || state.view !== 'chat') return;
    const stewardRoom = room !== 'task' && (room === 'steward' || !run);
    const read = stewardRoom && !versionRead && currentChatApproval(state);
    const suffix = read ? ' · '+(read.gate === 'plan' ? '计划' : '方案')+' v'+read.version : '';
    byId('message-label').textContent = room === 'task' ? '给 '+task+' 发消息' :
      stewardRoom ? '给主理人发消息'+suffix : '给本轮所有节点发消息';
    const key = JSON.stringify([job.id,run?.id,room,task,coordination,turns,
      Object.entries(run?.tasks || {}).map(([id,value])=>[id,value.state,latest(id)?.id,latest(id)?.error]),
      job.messages,job.waiting_for_verification]);
    if (key === state.threadKey) return;
    state.threadKey = key;
    const identity = [job.id,run?.id,room,task].join('/');
    const same = state.lastRoom === identity;
    state.lastRoom = identity;
    const tabs = [['group','项目群聊'],['steward','项目主理人'],...(task ? [['task',task+' · '+short(title(task),16)]] : [])];
    byId('room-tabs').replaceChildren(...tabs.map(([tab,label]) => {
      const item = button(label,() => openRoom(tab),'recipient');
      item.setAttribute('aria-pressed',String(tab === room));
      return item;
    }));
    const thread = byId('thread'), scroll = thread.scrollTop;
    const atEnd = thread.scrollHeight-thread.clientHeight-scroll < 40;
    thread.replaceChildren();
    byId('composer').hidden = room === 'task' && !run;
    byId('message').placeholder = room === 'task' ? '询问失败原因、验证结果，或提出修复要求…' :
      room === 'steward' || !run ? '询问项目进展，或说明要处理的问题…' : '发给全组，或用 @T3 向节点提问';
    byId('recipient-label').textContent = run?.id || '';
    if (room === 'task') {
      const intro = bubble(task+' · '+title(task),nodeStatus(task));
      const reason = summarizeAttempt(latest(task));
      if (reason) intro.lastChild.append(el('p',reason,'short-reason'));
      thread.append(intro);
      for (const item of (coordination.amendments || []).filter(item=>item.audience.includes(task))) {
        thread.append(bubble('仲裁 · 契约 v'+item.version,item.clause));
      }
      for (const item of turns) {
        if (item.message) thread.append(bubble('你',item.message,'mine'));
        if (item.answer) {
          const reply = bubble(item.model ? '节点 Agent' : '节点答复',item.answer);
          if (active() && snapshot(task)?.state === 'failed' && item.attempt_id === latest(task)?.id) {
            if (item.repair_note) reply.lastChild.append(button('提交此修复并复验',() => repair(task,item.repair_note)));
            if (item.upstream_handoff) reply.lastChild.append(button('将此问题交给仲裁',
              () => reportIssue(task,item.upstream_handoff.note)));
          }
          thread.append(reply);
        }
      }
    } else {
      const entries = [];
      const staged = !run || active();
      if (room === 'steward' || !run) {
        if (staged) for (const item of (job.messages || []).slice(-24)) {
          const message = bubble(item.role === 'user' ? '你' : '项目主理人',short(item.text,300),item.role === 'user' ? 'mine' : '');
          if ((item.text || '').length > 300) message.lastChild.append(collapse('查看完整消息',el('div',item.text,'document-text')));
          entries.push(message);
        }
      } else {
        for (const item of tasks()) {
          const execution = snapshot(item.id), attempt = latest(item.id);
          if (!attempt && !execution?.reused_from) continue;
          const message = bubble(item.id+' · '+item.title,nodeStatus(item.id)+
            (attempt ? ' · 第 '+execution.attempts.length+' 次执行' : ' · 沿用已验收成果'));
          const reason = summarizeAttempt(attempt);
          if (reason) message.lastChild.append(el('p',reason,'short-reason'));
          message.lastChild.append(button('查看节点',() => chooseTask(item.id),'text-link'));
          entries.push(message);
        }
        for (const item of coordination.messages || []) {
          const sender = item.author || '你';
          entries.push(bubble(sender === '你' ? '你' + (item.recipient === 'team' ? '' : ' → '+item.recipient) :
            sender + ' · '+title(sender),item.message,sender === '你' ? 'mine' : ''));
        }
        for (const issue of coordination.issues || []) {
          const result = issue.decision, message = bubble(result?.author || '契约仲裁',
            issue.source+' · '+(result ? decisions[result.outcome]+' · '+short(result.reason,130) : '已提报，等待裁决'));
          message.lastChild.append(button('查看仲裁',() => openView('arbitration'),'text-link'));
          entries.push(message);
        }
      }
      thread.append(...entries);
      if (!entries.length) thread.append(el('p',room === 'steward' && !staged ?
        '历史运行可查阅项目群聊和节点对话。' : '等待第一条消息。','empty'));
    }
    byId('composer').hidden ||= room === 'steward' && !!run && !active();
    thread.scrollTop = same ? (atEnd ? thread.scrollHeight : scroll) : (room === 'task' ? 0 : thread.scrollHeight);
  }
  const blockedCheckColor = '#85491b';
  function checkBreakdown(checks) {
    const count = key => checks.filter(check => check?.status === key).length;
    const labels = [['passed','通过'],['failed','未通过'],['blocked','受阻'],['not_run','未运行']];
    const unknown = checks.length - labels.reduce((sum,[key])=>sum+count(key),0);
    const counts = labels.filter(([key])=>count(key)).map(([key,label])=>count(key)+' 项'+label);
    if (unknown) counts.push(unknown+' 项状态未记录');
    const color = count('failed') ? 'var(--error)' : count('blocked') ? blockedCheckColor :
      checks.length && count('passed') === checks.length ? 'var(--green)' : 'var(--dim)';
    return {counts,color};
  }
  function checkSummary(checks, cls) {
    const {counts,color} = checkBreakdown(checks);
    const summary = el('p','执行检查：'+(counts.length > 1 ? '共 '+checks.length+' 项 · ' : ''),cls);
    summary.style.color = color;
    counts.forEach((text,i) => {
      const part = el('span',text+(i+1 < counts.length ? '，' : ''));
      part.style.whiteSpace = 'nowrap';
      summary.append(part);
    });
    return summary;
  }
  function historicalAttemptLine(item) {
    let error = item.error;
    if (typeof error === 'string') {
      try { error = JSON.parse(error); } catch { error = null; }
    }
    const result = item.state === 'failed' && error?.code === 'WORKER_TIMEOUT' ? '已超时' :
      ({succeeded:'已完成',failed:'未通过',running:'执行中',cancelled:'已取消'}[item.state] || '状态未记录');
    const checks = Array.isArray(item.validation_checks) ? item.validation_checks : [];
    const {counts} = checkBreakdown(checks);
    const number = Number.isSafeInteger(item.number) && item.number > 0 ? '第 '+item.number+' 次执行' : '一次历史执行';
    return [number,result,counts.length ? counts.join('，') : '没有检查记录'].join(' · ');
  }
  function renderReports() {
    const {job,run,task,view} = state, inspector = byId('inspector');
    const visible = !!job && state.panel && ['chat','graph'].includes(view);
    inspector.hidden = !visible;
    if (!visible) return;
    byId('room-title').textContent = '节点汇报';
    byId('room-label').textContent = run ? run.id : '当前计划';
    const id = focusTask();
    const definition = tasks().find(item=>item.id === id), execution = snapshot(id), attempt = latest(id);
    const attempts = execution?.attempts || [];
    const historical = attempts.slice(0,-1).filter(Boolean).reverse().map(historicalAttemptLine);
    const scopedMock = Boolean(run && run.id === job.run_id && run.project_id === job.project_id &&
      job.summary?.mode === 'mock');
    const historyScope = JSON.stringify([job.id,job.project_id,run?.id,run?.plan_ref,view,id]);
    const key = JSON.stringify([historyScope,definition,execution?.state,attempt?.id,attempt?.number,attempt?.error,
      attempt?.validation_checks,historical,scopedMock,tasks().map(item=>[item.id,nodeStatus(item.id)]),
      state.coordination.version,job.waiting_for_verification]);
    if (key === state.reportKey) return;
    state.reportKey = key;
    const reports = byId('reports'), scroll = reports.scrollTop;
    const previousHistory = state.reportHistoryScope === historyScope &&
      reports.querySelector('details[data-node-attempt-history]');
    const wasOpen = previousHistory?.open === true;
    const restoreHistoryFocus = !!previousHistory && document.activeElement === previousHistory.querySelector('summary');
    state.reportHistoryScope = historyScope;
    reports.replaceChildren();
    const index = el('section',null,'report-card');
    index.append(el('h3','全部节点'));
    const controls = el('div',null,'node-index');
    for (const item of tasks()) {
      const control = button(null,() => chooseTask(item.id),'index-link');
      control.append(el('span',item.id,'node-code'),el('span',item.title,'node-name'),
        el('small',nodeStatus(item.id),'state-tag '+(snapshot(item.id)?.state || '')));
      control.setAttribute('aria-pressed',String(id === item.id));
      controls.append(control);
    }
    if (!controls.children.length) controls.append(el('p','等待任务编排。','muted'));
    index.append(controls); reports.append(index);
    if (!definition) return;
    const detail = el('section',null,'report-card');
    detail.append(el('div',id+' · '+nodeStatus(id),'eyebrow'),el('h3',definition.title));
    const reason = attemptError(attempt), checks = attempt?.validation_checks || [];
    if (historical.length) detail.append(el('p',Number.isSafeInteger(attempt?.number) &&
      attempt.number > 0 ? '最新一次 · 第 '+attempt.number+' 次执行' : '最新一次执行','muted'));
    if (reason || checks.some(item=>item.status === 'failed')) detail.append(el('p',summarizeAttempt(attempt),'short-reason'));
    const progress = execution?.activity?.at(-1)?.label;
    if (progress) detail.append(el('p',short(progress,100),'muted'));
    if (checks.length) {
      detail.append(checkSummary(checks,'check-summary'));
      detail.append(el('p',scopedMock ? '以下是模拟检查记录，不代表真实产物通过验收。' :
        '以下是检查记录，不是测试用例数，也不代表产物通过验收。','muted'));
      const evidence = el('div',null,'checks');
      for (const check of checks) {
        const row = el('div',null,'check-row');
        const label = ({passed:'通过',failed:'未通过',blocked:'受阻',not_run:'未运行'})[check.status];
        const tag = el('small',label || '状态未记录','state-tag '+(check.status === 'passed' ? 'done' : label ? check.status : ''));
        if (check.status === 'blocked') tag.style.color = blockedCheckColor;
        row.append(el('span',checkName(check)),tag);
        evidence.append(row);
      }
      detail.append(evidence);
    }
    const evidence = el('div',null,'evidence');
    let history;
    if (historical.length) {
      const content = el('div');
      content.append(el('p',scopedMock ?
        '模拟运行的检查记录，不代表真实产物已验收。' :
        '只列已保存的检查项，不代表具体测试用例或产物验收。','muted'));
      const list = el('ul');
      list.append(...historical.map(line=>el('li',line)));
      content.append(list);
      history = collapse('历史尝试 · '+historical.length+' 次',content);
      history.dataset.nodeAttemptHistory = '';
      history.open = wasOpen;
      evidence.append(history);
    }
    if (definition.completion_condition) evidence.append(collapse('完整边界约定',el('div',definition.completion_condition,'document-text')));
    const outputs = plannedOutputs(definition);
    if (outputs.length) evidence.append(collapse('计划产物',el('p',outputs.join('\n'),'file-path')));
    if (reason) evidence.append(collapse('原始测试或执行记录',el('pre',reason)));
    detail.append(evidence);
    const row = el('div',null,'row');
    if (view === 'graph') row.append(button('打开节点对话',() => openRoom('task',id),'text-link'));
    else row.append(button('画布定位',() => {
      state.task = id; openView('graph');
      requestAnimationFrame(()=>byId('page').querySelector('.node[aria-pressed="true"]')?.scrollIntoView({block:'nearest',inline:'center'}));
    },'text-link'));
    if (run) row.append(button('发给仲裁',() => reportIssue(id,conciseError(reason)),'text-link'));
    if (execution?.state === 'failed' && active() && attempt?.id) {
      row.append(['desktop_replan','workbench_fault'].includes(job.execution_recovery?.kind)
        ? button('查看恢复步骤',() => openView('arbitration'),'quiet')
        : button('提交修复并复验',()=>repair(id),'quiet'));
    }
    if (active() && job.waiting_for_verification === id && execution?.state === 'review') {
      row.append(button('记录验收并批准',()=>verify(id),'primary'));
    }
    detail.append(row); reports.append(detail);
    if (restoreHistoryFocus && history && document.activeElement === document.body) {
      history.querySelector('summary').focus({preventScroll:true});
    }
    reports.scrollTop = scroll;
  }
  function executionRecovery(job) {
    const recovery = job.execution_recovery;
    const wrap = card('下一步怎么处理');
    if (recovery.kind === 'desktop_replan') {
      wrap.append(el('p','旧计划的验收顺序有问题。Windows EXE 需要先打包，才能运行 EXE 验收。在旧计划里复验还会卡在同一处。'));
      wrap.append(job.restart?.can_replan
        ? button('按 Windows 流程重新编排',() => confirmRestart('replan',{desktop:true}),'primary')
        : button('查看方案并确认',() => openView('spec'),'primary'));
    }
    if (recovery.kind === 'workbench_fault') {
      wrap.append(el('p','工作台执行器出错。项目分支和运行记录已保留，工作台修复后可以从这里继续。'),
        operation('从原运行恢复',async () => {
          await command('retry','从原运行恢复'); return '已请求恢复原运行。';
        },'primary'));
    }
    for (const id of recovery.task_ids) {
      const row = el('div',null,'arbiter-issue');
      const evidence = conciseError(latest(id)?.error || job.error);
      row.append(el('h3',id+' · '+title(id)));
      if (evidence) row.append(el('p',evidence));
      const actions = el('div',null,'arbiter-actions');
      actions.append(button('查看 '+id+' 的执行记录',() => openRoom('task',id)));
      if (recovery.kind === 'task_repair' && latest(id)?.id) {
        actions.append(button('提交修复并复验',() => repair(id,evidence),'primary'));
      }
      row.append(actions);
      wrap.append(row);
    }
    if (recovery.kind === 'task_repair' && !recovery.task_ids.length) {
      wrap.append(el('p',job.error || '这一步需要结合已有执行记录处理。'),
        button('查看运行日志',() => openView('logs')));
    }
    return wrap;
  }
  function renderIssues(thread) {
    const issues = state.coordination.issues || [];
    const toolbar = el('div',null,'arbiter-toolbar');
    toolbar.append(el('p','契约 v'+(state.coordination.version || 1)+' · '+issues.filter(item=>!item.decision).length+' 项待裁决','muted'),
      button('提交问题',() => reportIssue(state.task)));
    thread.append(toolbar);
    if (!issues.length) thread.append(el('p','本轮暂无仲裁问题。','muted'));
    for (const issue of [...issues].reverse()) {
      const decision = issue.decision;
      const entry = el('article',null,'arbiter-issue');
      const header = el('div',null,'arbiter-toolbar');
      header.append(el('h3',issue.source+' · '+title(issue.source)),
        el('span',decision ? decisions[decision.outcome] : '待裁决',decision ? 'arbiter-status' : 'arbiter-status pending'));
      entry.append(header,el('p',issue.author === '主理人' ? conciseError(issue.evidence) : short(issue.evidence,180)));
      if (issue.owner) entry.append(el('p','关联节点 '+issue.owner+' · '+title(issue.owner),'muted'));
      const actions = el('div',null,'arbiter-actions');
      if (decision) {
        const detail = el('div',null,'arbiter-reason');
        detail.append(el('p',decision.reason));
        if (decision.repair_task_id) detail.append(el('p','修复负责人 '+decision.repair_task_id,'muted'));
        if (decision.repair_paths?.length) detail.append(el('p','修复文件 '+decision.repair_paths.join('、'),'muted'));
        if (decision.clause) detail.append(el('p','契约 v'+decision.version+' · '+decision.clause+'\n已通知 '+decision.audience.join('、')));
        entry.append(collapse('裁决理由 · '+decision.author,detail));
        if (active() && !['desktop_replan','workbench_fault'].includes(state.job.execution_recovery?.kind) &&
            snapshot(issue.source)?.state === 'failed' && decision.outcome !== 'defer') {
          actions.append(button('让 '+issue.source+' 复验',() => repair(issue.source,decision.clause || decision.reason)));
        }
      } else {
        actions.append(operation('交给仲裁 Agent',async () => {
          const result = await request(runURL()+'/coordination',{action:'arbitrate',issue_id:issue.id,diagnose_before_retry:true});
          await refresh(); return receipt(result,issue.id);
        }),button('人工裁决',() => decide(issue)));
      }
      entry.append(collapse('原始证据',el('pre',[issue.attempt_id,issue.evidence].filter(Boolean).join('\n'))));
      actions.prepend(button('与仲裁 Agent 对话',() => arbitrateChat(issue),'primary'));
      entry.append(actions);
      thread.append(entry);
    }
  }
  function arbitrateChat(issue) {
    const path = runURL()+'/coordination';
    const wrap = dialog(issue.source+' · 仲裁对话 #'+issue.id);
    byId('dialog').classList.add('arbiter-dialog');
    const history = el('div',null,'thread arbiter-history');
    history.setAttribute('aria-label','仲裁对话记录');
    const form = el('form',null,'form arbiter-composer');
    wrap.append(history,form);
    function show(items) {
      const exchanges = items.filter(item=>item.issue_id === issue.id);
      history.replaceChildren(...exchanges.map(item=>bubble(item.author,item.message,item.author === '你' ? 'mine' : '')));
      if (!exchanges.length) history.append(el('p','可以追问哪条约定冲突，或补充新的证据。','muted'));
      history.scrollTop = history.scrollHeight;
      return exchanges.at(-1);
    }
    const last = show(state.coordination.messages || []);
    const question = field(form,'发给仲裁 Agent','textarea');
    question.required = true; question.maxLength = 3000; question.rows = 2;
    if (last?.author === '你') question.value = last.message;
    submit(form,last?.author === '你' ? '重试或发送' : '发送',async status => {
      const message = question.value.trim();
      if (!message) { status.textContent = '请输入问题。'; return; }
      status.textContent = '等待仲裁 Agent 回复…';
      question.readOnly = true;
      try {
        const result = await request(path,{action:'ask_arbiter',issue_id:issue.id,message});
        state.coordination = result;
        show(result.messages);
        if (!result.reply_error) question.value = '';
        status.textContent = result.reply_error || '已收到仲裁回复。';
      } finally {
        question.readOnly = false;
        if (wrap.contains(question)) question.focus({preventScroll:true});
      }
    });
    question.focus({preventScroll:true});
  }
  function receipt(result,id) {
    const decision = result.issues.find(item => item.id === id)?.decision;
    return decision ? decisions[decision.outcome]+(decision.clause ? ' · 契约 v'+decision.version : '')+
      (result.resume_message ? '。'+result.resume_message : '。') : '裁决已记录。';
  }
  function reportIssue(source, example) {
    const path = runURL()+'/coordination', form = el('form',null,'form');
    dialog('把问题交给仲裁').append(form);
    const reports = tasks().map(item => [item.id,item.id+' · '+item.title]);
    const from = pick(field(form,'发现问题的节点','select'),reports);
    if (source) from.value = source;
    const owner = pick(field(form,'关联节点（可选）','select'),[['','由仲裁判断'],...reports]);
    const evidence = field(form,'问题和证据','textarea',short(example,970));
    evidence.required = true; evidence.maxLength = 3000; evidence.rows = 4;
    submit(form,'提交问题',async () => {
      await request(path,{action:'report',source:from.value,owner:owner.value,attempt_id:latest(from.value)?.id,evidence:evidence.value});
      closeDialog(); await openRoom('arbitration'); await refresh(); say('问题和证据已送达仲裁。');
    });
  }
  function decide(issue) {
    const path = runURL()+'/coordination', version = state.coordination.version, form = el('form',null,'form');
    dialog('裁决 '+issue.source+' 提出的问题').append(form);
    const outcome = pick(field(form,'裁决','select'),[['keep','维持契约'],
      ...(state.run.state === 'active' ? [['amend','发布兼容的新约定']] : []),['defer','留到下轮']]);
    const reason = field(form,'理由','textarea'); reason.required = true; reason.maxLength = 1600;
    const amendment = el('div',null,'form'), clause = field(amendment,'新边界约定','textarea');
    clause.maxLength = 2000;
    const compatible = field(amendment,'新约定兼容本轮已通过的成果','input','','checkbox');
    const audience = pick(field(amendment,'通知节点（可多选）','select'),tasks().map(item => [item.id,item.id+' · '+item.title]));
    audience.multiple = true; audience.size = Math.min(5,tasks().length);
    for (const option of audience.options) option.selected = [issue.source,issue.owner].includes(option.value);
    outcome.onchange = () => {
      amendment.hidden = outcome.value !== 'amend'; clause.required = compatible.required = !amendment.hidden;
    };
    outcome.onchange(); form.append(amendment);
    submit(form,'发布裁决',async () => {
      const result = await request(path,{action:'decide',issue_id:issue.id,version,outcome:outcome.value,
        reason:reason.value,clause:clause.value,compatible:compatible.checked,
        audience:Array.from(audience.selectedOptions,option => option.value)});
      closeDialog(); await refresh(); say(receipt(result,issue.id));
    });
  }
  function repair(id, suggestion) {
    if (active() && ['desktop_replan','workbench_fault'].includes(state.job.execution_recovery?.kind)) {
      openView('arbitration');
      return;
    }
    const runId = state.run.id, attemptId = latest(id)?.id, path = runURL(), steward = jobURL();
    const form = el('form',null,'form'); dialog('修复 '+id+' · '+title(id)).append(form);
    const note = field(form,'要修的问题和复验标准','textarea',short(suggestion,650));
    note.required = true; note.rows = 4; note.maxLength = 1000;
    const paths = tasks().find(task => task.id === id)?.outputs
      ?.filter(output => output.kind === 'git_commit' && output.path) || [];
    const choices = paths.map(output => {
      const checkbox = el('input');
      checkbox.type = 'checkbox';
      checkbox.value = output.path;
      const label = el('label');
      label.append(checkbox, document.createTextNode(' '+output.path));
      return label;
    });
    if (choices.length > 1) {
      const scope = el('fieldset');
      scope.append(el('legend','指定要修的文件（可选）'), ...choices);
      form.append(scope);
    }
    submit(form,'提交修复并复验',async () => {
      const run = await request(path);
      if (run.tasks[id]?.attempts?.at(-1)?.id !== attemptId) throw new Error('任务已有新的尝试，请刷新。');
      await request(steward+'/task-repair',{run_id:runId,task_id:id,attempt_id:attemptId,
        expected_revision:run.revision,note:note.value,
        repair_paths:choices.flatMap(label => label.firstChild.checked ? [label.firstChild.value] : [])});
      closeDialog(); await refresh(); say(id+' 已收到修复要求。');
    });
  }
  function verify(id) {
    const path = runURL(), initial = snapshot(id);
    const versions = Object.fromEntries(initial.artifacts.filter(item=>item.status === 'draft')
      .map(item=>[item.output_id,item.version]));
    const form = el('form',null,'form'); dialog('记录验收 '+id).append(form);
    const note = field(form,'实际验证的步骤和结果','textarea'); note.required = true; note.rows = 4;
    submit(form,'提交验收记录',async () => {
      const run = await request(path);
      await request(path+'/actions/review',{task_id:id,expected_revision:run.revision,expected_versions:versions,
        decision:'approve',note:note.value});
      closeDialog(); await refresh(); say('验收记录已提交。');
    });
  }
  function iterate() {
    const form = el('form',null,'form'), wrap = dialog('从本轮交付继续迭代');
    const backlog = [...(state.job.delivery_scope?.backlog || []),
      ...(state.coordination.issues || []).filter(item => item.decision?.outcome === 'defer').map(item=>item.decision.reason)];
    if (backlog.length) wrap.append(collapse('下轮待办',el('p',backlog.join('\n'),'preline')));
    wrap.append(form);
    const message = field(form,'下一轮要完成的改进','textarea'); message.required = true; message.rows = 4;
    submit(form,'开始迭代',async () => {
      state.runChoice = null; await command('revise',message.value); closeDialog();
      say('已开始下一轮。可以从运行版本菜单查看上一轮。');
    });
  }
  function specReturnReply(job) {
    const ref=job?.confirmation, handoff=job?.spec_return, spec=state.spec;
    const question=typeof handoff?.question==='string' ? handoff.question.trim() : '';
    if (!job?.id || job.id!==state.selected || !job.project_id || job.stage!=='confirm' ||
        job.status!=='gate' || job.gate!=='spec' || job.clarification || state.run ||
        ref?.gate!=='spec' || ref.project_id!==job.project_id || !ref.id ||
        !Number.isSafeInteger(ref.version) || ref.version<1 || spec?.id!==ref.id || spec.version!==ref.version ||
        !question || handoff.pending || handoff.revised_version || !handoff.handoff_id ||
        handoff.spec_id!==ref.id || handoff.version!==ref.version) return null;
    const confirmation={project_id:ref.project_id,gate:ref.gate,id:ref.id,version:ref.version};
    const settings={handoff_id:handoff.handoff_id,question};
    return {id:job.id,confirmation,settings,key:JSON.stringify([job.id,confirmation,settings])};
  }
  function answerGate(question,issue) {
    const job = state.job, binding = issue ? null : specReturnReply(job);
    const form = el('form',null,'form'); dialog(issue?'开工前澄清':'确认方案').append(
      el('p',issue?issue.id+' · '+question:question),form);
    const reply = field(form,'处理意见','textarea'); reply.required = true;
    submit(form,'提交意见',async () => {
      if(issue){
        await request('/workspace/steward/'+job.id+'/chat',{command:'answer_clarification',message:reply.value,
          confirmation:job.confirmation,settings:{issue_id:issue.id}});
        await refresh();
      }else{
        if (!binding || binding.settings.question!==question.trim() || specReturnReply(state.job)?.key!==binding.key)
          throw new Error('问题或方案版本已变化。答复未提交，请保留原文，关闭后重新打开当前问题。');
        await request('/workspace/steward/'+binding.id+'/chat',{command:'answer_spec_return',message:reply.value,
          confirmation:binding.confirmation,settings:binding.settings});
        await refresh();
      }
      closeDialog(); say('处理意见已提交。');
    });
  }
  function openSpec() {
    const spec = state.spec, job = state.job, url = jobURL()+'/chat';
    const editable = !state.run && !job.run_id && !job.clarification && ['gate','failed','paused'].includes(job.status);
    const wrap = dialog('方案 v'+spec.version), form = el('form',null,'form');
    wrap.append(form);
    const choices = (spec.decisions || []).map(item => {
      const section = el('section',null,'card');
      section.append(el('h3',item.id+' · '+(item.scope || item.title || '方案决策')));
      const choice = field(section,'约定','textarea',item.choice);
      choice.required = true; choice.readOnly = !editable;
      if (item.reason) section.append(el('p',item.reason,'muted'));
      form.append(section);
      return [item,choice];
    });
    if (!editable) return;
    const notes = field(form,'补充说明','textarea',spec.notes_markdown);
    submit(form,'应用修改并复核',async () => {
      await request(url,{command:'apply_spec_edit',message:'应用方案修改',settings:{
        project_id:job.project_id,expected_version:spec.version,notes_markdown:notes.value,
        decisions:choices.map(([item,choice])=>({...item,choice:choice.value.trim()}))
      }});
      closeDialog(); await refresh(); say('方案修改已提交，等待编排复核。');
    });
  }
  function locations(origin) {
    const job = state.job, current = job.target || {}, form = el('form',null,'form');
    dialog('仓库与交付位置',origin).append(form);
    const repo = field(form,'代码仓库文件夹','input',current.repo || job.settings.directory);
    const kind = pick(field(form,'仓库类型','select'),[['new','创建新仓库'],['existing','接手已有 Git 仓库']]);
    kind.value = job.settings.repository_intent || (current.takeover ? 'existing' : 'new');
    const output = field(form,'交付保存文件夹','input',job.settings.delivery_directory || current.path);
    if (current.delivery_directory) form.append(el('p',current.delivery_directory,'muted'));
    submit(form,'保存位置',async () => {
      const chosen = repo.value.trim(), pathValue = output.value.trim();
      const {target} = await request('/workspace/steward/'+job.id+'/locations',{
        directory:chosen,delivery_directory:pathValue,repository_intent:kind.value
      });
      closeDialog(); await refresh();
      say(target?.delivery_directory ? '位置已保存。交付目录：'+target.delivery_directory : '位置已保存。');
    });
  }
  byId('new-project').onclick = () => {
    const form = el('form',null,'form'); dialog('新建项目').append(form);
    const requirement = field(form,'希望用户能完成什么？有硬约束可以一并写明','textarea'); requirement.required = true; requirement.rows = 6;
    const discussion = pick(field(form,'形成方案的方式','select'),
      [['goal','直接整理目标卡'],['poker','小组出案、评分和讨论']]);
    const repo = field(form,'代码仓库文件夹（可稍后选择）','input');
    const kind = pick(field(form,'仓库类型','select'),[['new','创建新仓库'],['existing','接手已有 Git 仓库']]);
    kind.onchange = () => { repo.required = kind.value === 'existing'; };
    const output = field(form,'交付保存文件夹（可留空）','input');
    const rounds = field(form,'交付后自动追加轮数','input','0','number');
    rounds.min = 0; rounds.max = 5; rounds.required = true;
    rounds.setAttribute('aria-describedby','new-project-auto-rounds-note');
    const roundsNote = el('p','默认不自动追加。填 1–5 才会在本轮流程完成后自动启动后续轮次。','muted');
    roundsNote.id = 'new-project-auto-rounds-note';
    form.append(roundsNote);
    submit(form,'提交需求',async () => {
      const directory = repo.value.trim();
      const grouped = discussion.value === 'poker';
      const job = await request('/workspace/steward',{markdown:requirement.value,settings:{
        delivery_strategy:'minimum',discussion_mode:grouped ? 'poker' : 'classic',goal_only:!grouped,
        gates:grouped ? ['spec'] : [],auto_iterations:Number(rounds.value),directory,
        repository_intent:kind.value,delivery_directory:output.value.trim()
      }});
      closeDialog(); await jobs(); await select(job.id,grouped ? {view:'discussion'} : {});
    });
  };
  async function openModelSettings() {
    if (modelSettingsSaving) { say(modelSaveWait); return; }
    const wrap = dialog('模型设置');
    const loading = el('p','正在读取…');
    wrap.append(loading);
    // The dialog reuses its content element: the pending node belongs only to this opening.
    const currentRead = () => byId('dialog').open && loading.parentElement === wrap;
    try {
      const config = await request('/workspace/model-settings');
      if (!currentRead()) return;
      const form = el('form',null,'form'); wrap.replaceChildren(form);
      const base = field(form,'API 基础地址','input',config.base_url,'url');
      const model = field(form,'讨论与仲裁模型','input',config.discussion_model);
      const low = field(form,'低成本执行模型','input',config.low_cost_model);
      const high = field(form,'高能力执行模型','input',config.high_capability_model);
      const key = field(form,'API Key','input','','password');
      key.placeholder = config.key_set ? '同一地址留空可沿用' : '按服务商要求填写';
      key.autocomplete = 'off';
      [base,model,low,high].forEach(input => {input.required = true;});
      const payload = action => ({action,base_url:base.value,discussion_model:model.value,
        low_cost_model:low.value,high_capability_model:high.value,api_key:key.value});
      const status = el('p','','message-status'); status.setAttribute('role','status');
      form.append(button('测试连接',async event => {
        const control = event.currentTarget; control.disabled = true; status.textContent = '测试连接中…';
        try { await request('/workspace/model-settings',payload('test')); status.textContent = '模型连接通过。'; }
        catch (error) { status.textContent = error.message; }
        finally { control.disabled = false; }
      }),status);
      submit(form,'保存模型设置',async status => {
        if (modelSettingsSaving) { status.textContent = modelSaveWait; return; }
        const data = payload('save'), inputs = [base,model,low,high,key];
        modelSettingsSaving = true;
        inputs.forEach(input => { input.readOnly = true; });
        let outcome = '模型设置已保存。';
        try {
          const config = await request('/workspace/model-settings',data);
          modelSettingsRevision++;
          state.modelReady = readyModel(config);
          key.value = ''; status.textContent = outcome;
          render();
        } catch (error) {
          outcome = '模型设置未确认保存：' + error.message;
          status.textContent = outcome;
        } finally {
          modelSettingsSaving = false;
          inputs.forEach(input => { input.readOnly = false; });
          if (byId('notice').textContent === modelSaveWait) say(outcome);
        }
      });
    } catch (error) {
      if (currentRead()) wrap.replaceChildren(el('p',error.message));
    }
  }
  byId('settings').onclick = openModelSettings;
  byId('composer').onsubmit = async event => {
    event.preventDefault();
    const input = byId('message'), status = byId('message-status'), send = byId('send');
    const message = input.value.trim(), room = state.room, run = state.run?.id, job = state.job?.id, task = state.task;
    const current = () => state.room === room && state.run?.id === run && state.job?.id === job && state.task === task;
    if (!message || send.disabled) return;
    if (!run && room !== 'task' && needsModelSetup(state.job) &&
        /^(?:重试|再试一次|重新尝试)[。！! ]*$/.test(message)) {
      status.textContent = '尚未确认模型配置，未提交重试。保存模型设置后可再重试当前步骤。';
      openModelSettings();
      return;
    }
    send.disabled = true; status.textContent = '正在发送…';
    try {
      if (room === 'task') await request(runURL()+'/tasks/'+task+'/conversation',{message});
      else if (run && room === 'group') {
        const mention = /^@([^\s]+)\s+([\s\S]+)/.exec(message);
        const recipient = mention ? Object.keys(state.run.tasks).find(id=>id.toUpperCase() === mention[1].toUpperCase()) || mention[1] : 'team';
        if (mention && !snapshot(recipient)) throw new Error('这一版没有 '+recipient+' 节点。');
        if (mention) status.textContent = '正在等待 '+recipient+' 回复…';
        await request(runURL()+'/coordination',{action:'message',message:mention ? mention[2] : message,
          recipient,request_reply:!!mention});
      }
      else await request(jobURL()+'/chat',stewardChatPayload(message,state,versionRead));
      if (current()) {
        if (input.value.trim() === message) input.value = '';
        status.textContent = room === 'task' ? '已收到节点答复。' :
          run && room === 'group' ? '群聊已更新。' : '主理人已处理消息。';
        await refresh();
      }
    } catch (error) { if (current()) status.textContent = error.message; }
    finally { send.disabled = false; }
  };
  byId('dismiss').onclick = closeDialog;
  let polling = false;
  async function tick() {
    if (polling || versionRead || !state.selected || document.hidden) return;
    polling = true;
    try { await refresh(); }
    catch (error) { say(error.message,true); }
    finally { polling = false; }
  }
  async function start() {
    try {
      await jobs();
      const id = query.get('discussion') || state.jobs[0]?.id;
      const remembered = query.get('view');
      const oldViews = {conversations:'chat',workbench:'graph',workflow:'graph',review:'spec',wbs:'graph',intake:'discussion',releases:'delivery'};
      const room = query.get('room'), task = query.get('task');
      const view = room === 'returns' ? 'arbitration' : room === 'releases' ? 'delivery' :
        (views.some(([key])=>key === remembered) ? remembered : oldViews[remembered] || 'chat');
      if (id) await select(id,{view,runChoice:query.get('run'),task,room:room === 'steward' ? 'steward' : task && view === 'chat' ? 'task' : 'group'});
      else render();
    } catch (error) { say(error.message,true); }
    setInterval(tick,3500);
  }
  mount();
  start();
})();
