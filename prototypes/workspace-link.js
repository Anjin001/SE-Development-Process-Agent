/* Bind the QLM interface to the combined workspace services. */
window.createWorkspaceLink = function (hooks) {
  const { q, el, open, action, toast, getPlan, accept, setSpecification,
    clearPlan, isDirty, renderGantt, stewardViews, download, showTask, editTask, showPlanVersion } = hooks;
  const nav = q('#left-sidebar nav');
  const stageBounds = {
    'intake-race':[0,1], 'review-synthesis':[2,6], 'task-planner':[7,7], workbench:[8,10],
  };
  const stages = ['groups','race','evaluate','merge','discussion','decisions','confirm','plan','start','develop','delivery'];
  const stageBadges = new Map(Object.keys(stageBounds).map(key=>{
    const navItem=q('.nav-item[data-module="'+key+'"]');
    const badge=el('span',null,'sb-hide-on-collapse text-[10px] shrink-0');
    navItem?.append(badge); return [key,badge];
  }));
  const primaryNav = action('项目主理人',()=>{state.followSteward=true;open('steward');},true);
  primaryNav.dataset.module='steward';
  primaryNav.dataset.title='项目主理人';
  primaryNav.classList.add('nav-item','w-full');
  if (window.createStewardLink && !nav.querySelector('[data-module=steward]')) nav.prepend(primaryNav);
  const sidebarBody = q('#steward-sidebar-body');
  const workflowLoop=q('#btn-auto-loop');
  const revisionHeaderStatus=el('span','修改未应用','wb-soft text-xs');
  revisionHeaderStatus.id='wb-offline-revision-status';
  revisionHeaderStatus.hidden=true;
  revisionHeaderStatus.tabIndex=-1;
  revisionHeaderStatus.setAttribute('role','status');
  workflowLoop.after(revisionHeaderStatus);
  const cardClass = 'bg-white border border-slate-200 rounded-xl p-5 space-y-3 shadow-2xs';
  const inputClass = 'w-full border border-slate-300 rounded-lg px-3 py-2 bg-white text-xs text-slate-800';
  const oldPicker = q('#select-project');
  const picker = oldPicker.cloneNode(false);
  picker.style.display = '';
  picker.setAttribute('aria-label', '当前项目');
  oldPicker.replaceWith(picker);
  const projectIdentity = action('项目名', showProjectIdentity);
  projectIdentity.id = 'wb-project-identity';
  projectIdentity.setAttribute('aria-label','查看当前项目全名');
  projectIdentity.setAttribute('aria-haspopup','dialog');
  projectIdentity.hidden = true;
  const pickerLoading = el('span','', 'wb-soft text-xs');
  pickerLoading.id = 'wb-project-loading';
  pickerLoading.setAttribute('role','status');
  pickerLoading.setAttribute('aria-live','polite');
  picker.after(projectIdentity,pickerLoading);
  const pickerIssue = el('section',null,'wb-project-read-issue');
  pickerIssue.id='wb-project-read-issue';
  pickerIssue.hidden=true;
  const pickerIssueText=el('p','项目资料未同步。对话可能已打开，工作区尚未同步。');
  pickerIssueText.setAttribute('role','status');
  const pickerRetry=action('重试读取',()=>changeProject(failedProject,true));
  pickerIssue.append(pickerIssueText,pickerRetry);
  q('#wb-workspace').before(pickerIssue);
  let failedProject=null, failedJob=null, failedFromHistory=false;
  function showPickerIssue(id,fromHistory=false) {
    const job=steward?.current();
    failedFromHistory=Boolean(id && job?.project_id===id && (fromHistory ||
      failedFromHistory && failedProject===id && failedJob===job.id));
    failedProject=id;
    failedJob=id ? job?.id : null;
    pickerRetry.hidden=false;
    pickerIssue.hidden=!id;
    // The linked-stage waiting panel already protects history navigation.
    // Keep that panel visible while adding the same scoped top retry.
    if(failedFromHistory)state.syncError=jobKey(job);
    document.body.toggleAttribute('data-wb-project-read-failed',Boolean(id && !failedFromHistory));
  }
  const originalVersion = q('#select-engine');
  const versionPicker = originalVersion.cloneNode(false);
  versionPicker.style.display = '';
  versionPicker.disabled = true;
  versionPicker.setAttribute('aria-label','计划版本');
  originalVersion.replaceWith(versionPicker);
  const state = {
    module: 'steward', config: null, project: null, run: null, runPlan: null, reviewTab: 'handoff',
    spec: null, dirty: false, selection: 'merge', inspection: null, pending: false, error: '',
    markdown: '# 设备预约系统\n\n- 用户可以查看设备并提交预约。\n- 管理员可以停用设备，停用后不能新增预约。\n- 用户可以在我的预约中查看状态。',
    version: 1, frozen: null, groups: [], extraPrompt: '', paused: false, queue: false,
    simulateFailure: false, selectedTask: null, edits: new Map(), feedback: '', feedbackGroup: '',
    target: null, runQuestions: [], activity: null, eventTrail: [], runSync:blankRunSync(),
    projects: [],
    followSteward: true, selectedJobId: null, syncedJob: '', syncInFlight: null, syncError: '',
  };
  const specDrafts = new Map();
  let epoch = 0;

  // One browser-local, same-origin reading position; no content or drafts.
  const resumeStorage = 'se-agent.workbench.reading-position.v1';
  const resumeTabs = new Map([
    ['graph','依赖图'], ['details','任务详情'], ['monitor','排期监控'],
    ['activity','活动记录'], ['review','代码审查'],
  ]);
  const projectIdPattern = /^[a-f0-9]{32}$/;
  const initialRoute = new URLSearchParams(location.search);
  const resumeBar = el('section',null,'wb-reading-position');
  resumeBar.setAttribute('aria-label','上次查看');
  resumeBar.id = 'wb-reading-position';
  resumeBar.hidden = true;
  const resumeProject = el('p');
  resumeProject.id = 'wb-reading-position-project';
  const resumeButton = action('接着查看',resumeLastView);
  resumeButton.className = 'wb-chip';
  resumeButton.setAttribute('aria-describedby',resumeProject.id);
  resumeBar.append(resumeProject,resumeButton);
  q('#wb-header').after(resumeBar);
  let readingPosition = null, resumeGeneration = 0;
  try {
    const value = JSON.parse(localStorage.getItem(resumeStorage));
    if (typeof value?.projectId==='string' && projectIdPattern.test(value.projectId) && resumeTabs.has(value.tab)) {
      readingPosition = {projectId:value.projectId,tab:value.tab};
    }
  } catch (_) {}

  function saveReadingPosition(tab) {
    const projectId = state.project?.id;
    // The loaded snapshot is authoritative here; a project created in this tab
    // may not be in the original catalogue until the next launch.
    if (!projectIdPattern.test(projectId || '') || !resumeTabs.has(tab) || state.viewedPlan) return;
    if (readingPosition?.projectId===projectId && readingPosition.tab===tab) return;
    readingPosition = {projectId,tab};
    try { localStorage.setItem(resumeStorage,JSON.stringify(readingPosition)); } catch (_) {}
  }

  function resumeCandidate() {
    if (!readingPosition || document.body.dataset.wbView!=='steward') return null;
    if (['new','configure','view','room','cli','run'].some(key=>initialRoute.has(key)) ||
        new URLSearchParams(location.search).has('new')) return null;
    if (initialRoute.has('discussion') && steward?.current()?.project_id!==readingPosition.projectId) return null;
    return state.projects.find(project=>project.id===readingPosition.projectId);
  }

  function renderReadingPosition() {
    const candidate = resumeCandidate();
    resumeBar.hidden = !candidate;
    if (!candidate) return;
    const name = '上次查看 · '+candidate.title;
    if (resumeProject.textContent!==name) resumeProject.textContent = resumeProject.title = name;
    const label = '接着查看 · '+resumeTabs.get(readingPosition.tab);
    if (resumeButton.textContent!==label) resumeButton.textContent=label;
    resumeButton.disabled = state.pending;
  }

  async function resumeLastView() {
    const candidate = resumeCandidate();
    if (!candidate || state.pending) return;
    if (state.dirty || isDirty()) { toast('请先保存当前编辑再返回上次查看的位置。'); return; }
    const {projectId,tab} = readingPosition;
    const generation = ++resumeGeneration;
    const current = () => generation===resumeGeneration && document.body.dataset.wbView==='steward'
      && !state.dirty && !isDirty();
    let opened = false;
    state.pending = true;
    renderReadingPosition();
    try {
      if (steward && steward.current()?.project_id!==projectId) {
        const selected = await steward.selectProject(projectId,current);
        if (!selected || (steward.current() && steward.current().project_id!==projectId)) {
          if (current()) toast('暂时读不到上次查看的项目对话，请先核对项目再试。');
          return;
        }
      }
      if (!current() || !await load(projectId,current) || !current()) return;
      if (!getPlan()) { toast('这个项目现在没有可查看的任务计划。'); return; }
      state.followSteward = true;
      const job = linkedJob();
      if (job?.project_id===projectId) state.syncedJob=jobKey(job);
      state.syncError = '';
      opened = true;
    } catch (error) { if (current()) toast(error.message); }
    finally { state.pending=false; renderReadingPosition(); }
    if (!opened) return;
    open('workbench');
    const button = q('#wb-tab-'+tab);
    if (button && !button.disabled) {
      button.click();
      if (!button.getBoundingClientRect().width) return;
      button.focus({preventScroll:true});
    }
  }

  document.addEventListener('wb:view',()=>{
    const {wbView,wbTab,wbWaiting} = document.body.dataset;
    if (wbView!=='steward') resumeGeneration++;
    if (wbView==='workbench' && wbWaiting==='false' && !state.pending) saveReadingPosition(wbTab);
    renderReadingPosition();
  });
  // Persistent banner sits outside any optional rail and never clears cached evidence.
  const runSyncBanner = el('div',null,'wb-run-sync');
  runSyncBanner.id='wb-run-sync';
  runSyncBanner.hidden=true;
  const runSyncText = el('p');
  runSyncText.setAttribute('role','status');
  const runSyncButton = action('立即重读',()=>pollRun(true));
  runSyncButton.className='wb-chip';
  runSyncButton.setAttribute('aria-describedby','wb-run-sync-message');
  runSyncText.id='wb-run-sync-message';
  runSyncBanner.append(runSyncText,runSyncButton);
  q('#wb-header').after(runSyncBanner);
  const statusBar = el('div', null, 'p-3 bg-slate-50 border border-slate-200 rounded-xl text-xs');
  statusBar.id = 'workspace-live-status';
  const targetButton = action('代码仓库与交付位置', () => showTarget());
  const helpButton = action('使用答疑 AI', () => showHelp());
  targetButton.id = 'wb-target';
  helpButton.id = 'wb-help';
  let pickerNavigationEpoch = 0;
  const steward = window.createStewardLink?.({
    q,el,action,get,post,open,dialog,modelMode:()=>state.config?.discussion_mode,executionBackend:()=>state.config?.execution_backend,limits:()=>state.config?.limits,
    qaPlanReviewEnabled:()=>state.config?.qa_plan_review_status_enabled===true,
    existingProject:()=>state.project, pickerNavigationEpoch:()=>pickerNavigationEpoch, views:stewardViews,
    runEvidence:job => job?.project_id && job.project_id===state.project?.id && job.run_id===state.run?.id
      ? state.run : null,
    visibleConfirmation:(gate, projectId)=>{
      if(state.project?.id!==projectId || state.syncInFlight) return {};
      const artifact=gate==='spec'?state.spec:(state.viewedPlan || getPlan())?.plan;
      return artifact?{gate,project_id:projectId,id:artifact.id,version:artifact.version}:{};
    },
    openDocument:()=>{state.reviewTab='spec';open('review-synthesis');},
    editSpec:showSpecDraft,
    openLocations:showTarget, openTaskThread:showTaskThread, openModelSettings:showModelSettings,
    onJobChange:handleJobChange, notify:toast, startNew:()=>{picker.value='';picker.onchange();},
    canContinue:()=>!(state.dirty || isDirty()),
    openProject: (id, taskId)=>{
      if(state.dirty || isDirty()){toast('请先保存当前编辑。');return;}
      state.followSteward=true;
      open(steward.current()?.run_id?'workbench':'task-planner');
      if(taskId) inspect(taskId);
    },
  });
  // The original canvas remains available for older runs. A native run has its own
  // live graph and a single node controller shared with the steward conversation.
  q('#wb-nav [data-module="workbench"]')?.addEventListener('click',event=>{
    const job=steward?.current();
    if (!job?.run_id || job.execution_policy!=='outcome-v1' || !steward.openRun ||
        (state.project && job.project_id!==state.project.id) || state.viewedPlan) return;
    event.preventDefault();event.stopImmediatePropagation();
    if(state.dirty || isDirty())return toast('请先保存正在编辑的内容。');
    steward.openRun();
  },true);
  const split = value => value.split(/[,，、\s]+/).filter(Boolean);
  const text = (value, cls = 'text-xs text-slate-600 leading-relaxed') => el('p', value, cls);
  const card = title => {
    const node = el('section', null, cardClass);
    if (title) node.append(el('h2', title, 'text-sm font-bold text-slate-900'));
    return node;
  };
  const field = (parent, label, value, update, multiline = false) => {
    const wrapper = el('label', label, 'block text-xs text-slate-600 space-y-1');
    const input = el(multiline ? 'textarea' : 'input', null, inputClass);
    if (multiline) input.rows = 4;
    input.value = value ?? '';
    if (update) input.oninput = () => update(input.value);
    wrapper.append(input); parent.append(wrapper);
    return input;
  };
  const line = (...nodes) => {
    const row = el('div', null, 'flex flex-wrap items-center gap-2');
    row.append(...nodes); return row;
  };
  async function request(path, options) {
    const writing = options.method === 'POST';
    let response;
    try {
      response = await fetch(path, options);
    } catch (error) {
      if (error.name === 'AbortError') throw error;
      const failure = new Error(writing
        ? '与本地工作台的连接已断开。提交结果未知，请恢复连接并核对进度后再试，不要重复提交。'
        : '未连接到本地工作台。请确认服务仍在运行，然后重新读取。');
      if (writing) failure.submissionOutcomeUnknown = true;
      throw failure;
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      const detail = data?.error;
      const reason = typeof detail === 'string' ? detail : detail?.message;
      const status = response.ok ? '返回内容无法读取' : '服务返回 ' + response.status;
      const error = new Error(reason || status + (writing ? '。请核对当前进度，避免重复提交。' : '。请确认工作台已正常启动后重试。'));
      if (!writing && !response.ok) error.httpStatus = response.status;
      if (writing && (response.ok || response.status >= 500)) error.submissionOutcomeUnknown = true;
      throw error;
    }
    return data;
  }
  function get(path) {
    return request(path, {cache:'no-store'});
  }
  function post(path, body, headers = {}) {
    return request(path, {
      method:'POST', headers:{'Content-Type':'application/json', ...headers},
      body:JSON.stringify(body),
    });
  }
  function write(path, body) {
    return post(path, body, { 'Idempotency-Key': crypto.randomUUID() });
  }
  let documentRequest = 0;
  for (const [id, title, path] of [
    ['btn-doc', '整合运行说明', '/workspace/docs/runtime'],
    ['btn-changelog', '接口契约 v2', '/workspace/docs/contract'],
  ]) {
    const previous = q('#' + id);
    const button = previous.cloneNode(true);
    previous.replaceWith(button);
    button.onclick = async () => {
      try {
        const request = ++documentRequest;
        const data = await get(path);
        if (request !== documentRequest) return;
        q('#info-modal-title').textContent = title;
        const body = q('#info-modal-body');
        body.replaceChildren(el('pre', data.markdown, 'whitespace-pre-wrap mono text-xs'));
        body.scrollTop = 0;
        const modal = q('#info-modal');
        if (!modal.open) modal.showModal();
      } catch (error) {
        toast(error.message);
      }
    };
  }
  function refresh() { open(state.module); }
  function linkedJob() { return state.followSteward ? steward?.current() : null; }
  function jobKey(job) {
    return [job.id,job.project_id,job.stage,job.status,job.gate,job.run_id,
      job.confirmation?.id,job.confirmation?.version].join(':');
  }
  function handleJobChange() {
    const selected=steward?.current();
    if(selected?.id && selected.id!==state.selectedJobId) {
      state.selectedJobId=selected.id;state.followSteward=true;state.syncError='';state.reviewTab='spec';
    }else if(!selected){
      state.selectedJobId=null;state.syncedJob='';
    }
    updateStageBadges();
    updateWorkflowControls();
    const job=linkedJob();
    if(job?.project_id && !state.dirty && !isDirty()) syncLinkedProject(job);
    if(job && state.module!=='steward' && stageBounds[state.module] && !state.dirty && !isDirty()) refresh();
    renderReadingPosition();
  }
  function updateStageBadges() {
    const job=linkedJob();
    // The initial question gate shares confirm/spec with the post-race gate,
    // but the backend marks only the former pre_groups. Empty event/group
    // lists during a reload are not evidence that the workflow moved back.
    const preGroups=job?.stage==='confirm' && job.clarification?.pre_groups===true;
    const intake=job?.stage==='intake' || preGroups;
    const phase=job?stages.indexOf(intake?'groups':job.stage):-1;
    for(const [module,badge] of stageBadges){
      if(!job){badge.textContent='';continue;}
      const [start,end]=stageBounds[module];
      const done=phase>end || (!intake && job.status==='completed');
      const current=phase>=start && phase<=end && !done;
      const pendingIntake=preGroups && job.status==='gate'
        ? (job.clarification.ready===true ? '待进入讨论' : '待澄清') : '';
      badge.textContent=done?'完成':current?(pendingIntake || (job.status==='gate'?'待确认':job.status==='paused'?'暂停':
        job.status==='failed'?'卡住':job.status==='cancelled'?'停止':job.status==='pausing'?'收尾':intake?'澄清中':'进行中')):'待开始';
      badge.className='sb-hide-on-collapse text-[10px] shrink-0 rounded px-1 '+(done?'text-emerald-700 bg-emerald-50':
        current?'text-indigo-700 bg-indigo-50':'text-slate-500');
    }
  }
  function syncLinkedProject(job) {
    if(!job?.project_id || state.dirty || isDirty() || state.pending) return;
    const previousFailure=failedProject;
    if(previousFailure && (job.project_id===previousFailure || job.id===failedJob))return;
    if(previousFailure)pickerRetry.hidden=true;
    if(job.project_id!==state.project?.id){
      picker.value=Array.from(picker.options).some(option=>option.value===job.project_id) ? job.project_id : '';
      syncProjectIdentity();
    }
    const key=jobKey(job);
    if(state.syncedJob===key || state.syncInFlight || state.syncError===key) return;
    const current=()=>{
      const latest=linkedJob();
      return latest?.id===job.id && latest.project_id===job.project_id && jobKey(latest)===key &&
        !state.dirty && !isDirty() && !state.pending;
    };
    state.syncInFlight=key;
    load(job.project_id,current).then(loaded=>{
      if(loaded && current()){
        state.syncedJob=key;
        if(previousFailure && failedProject===previousFailure)showPickerIssue(null);
      }
    }).catch(()=>{
      if(current()){
        state.syncError=key;
        if(failedProject===previousFailure)showPickerIssue(job.project_id,true);
      }
    }).finally(()=>{
      state.syncInFlight=null;
      if(linkedJob() && !state.dirty && !isDirty() && !state.pending) refresh();
    });
  }
  function clearStageError() {
    const job=linkedJob();
    if (failedProject && job?.project_id===failedProject && job.id===failedJob)
      return changeProject(failedProject,true);
    state.syncError='';refresh();
  }
  function permission(module) {
    const job=linkedJob();
    if(!job) return true;
    if(!job.project_id || state.project?.id!==job.project_id || state.syncedJob!==jobKey(job)) return false;
    if(module==='review-synthesis') return state.spec?.status==='draft' &&
      (job.status==='gate' && job.gate==='spec' || job.status==='paused' && job.stage==='confirm');
    if(module==='task-planner') return !!getPlan() &&
      (job.status==='gate' && job.gate==='plan' || job.status==='paused' || job.status==='completed');
    if(module==='workbench') return state.run?.mode==='manual' ||
      (job.status==='gate' && job.gate==='verification') ||
      state.runPlan?.plan.tasks.some(task=>task.phase==='verification' &&
        ['review','failed'].includes(state.run?.tasks[task.id]?.state)) ||
      (job.status==='paused' && state.run?.dispatch==='paused');
    return false;
  }
  function stageActions(module) {
    const job=linkedJob();
    if(!job) return [];
    const display=({running:'主理人正在推进',gate:'已停在你设置的确认点',paused:'主理人已暂停',
      pausing:'主理人正在收尾',failed:'执行遇到问题',completed:job.summary?.mode==='mock'?'模拟流程完成 · 未生成真实源码':'本轮已完成',cancelled:'本轮已停止'})[job.status] || job.status;
    const controls=[text(display+' · '+job.activity,'text-xs font-semibold text-indigo-800')];
    if(permission(module)) {
      controls.push(text(module==='review-synthesis'?'可编辑方案，保存后主理人会使用新版本。':
        module==='task-planner'?(job.run_id?'可保存新的计划版本；已启动的运行继续使用原计划。':
          state.target?.repo?'可编辑任务、依赖和估时。主理人会在开工前复审你保存的版本，修复后会请你确认新版。':
            '可编辑任务、依赖和估时。保存后主理人将使用最新计划。'):'暂停期间可审阅或修订待审核产物。'));
    } else if(module!=='intake-race'){
      controls.push(text('此处可查看结果。需要修改时，可以回主理人对话提出要求，或在相应确认点手动编辑。'));
    }
    const actions=[];
    if(job.status==='running'){
      const phase=stages.indexOf(job.stage);
      if(module==='review-synthesis' && phase<=6 && !job.settings.gates.includes('spec'))
        actions.push(action('在方案确认前暂停让我编辑',()=>steward.enableGate('spec'),true));
      if(module==='task-planner' && phase<=7 && !job.settings.gates.includes('plan'))
        actions.push(action('在开工前暂停让我编辑',()=>steward.enableGate('plan'),true));
      actions.push(action('暂停主理人',()=>steward.control('pause')));
    }
    if(job.status==='paused' || job.status==='gate'){
      const ref=job.confirmation;
      const confirmLabel=ref?'确认'+(ref.gate==='spec'?'方案':'工作流')+' v'+ref.version:'交回主理人继续';
      actions.push(action(missingDecisions(job)?'处理待决定议题':jobCommand(job)==='answer'?'回答方案问题':confirmLabel,()=>{
        if(state.dirty || isDirty()){toast('请先保存手动修改。');return;}
        toggleLoop();
      },true));
    }
    actions.push(action('返回主理人对话',()=>open('steward')));
    controls.push(line(...actions));
    return controls;
  }
  function linkedStageWaiting(module) {
    const job=linkedJob();
    if(!job || !stageBounds[module] || module==='intake-race')return false;
    if(!job.project_id || state.project?.id!==job.project_id || !state.syncedJob.startsWith(job.id+':'))return true;
    if(module==='task-planner' && !getPlan())return true;
    if(module==='workbench' && !getPlan())return true;
    return false;
  }
  function appendWaitingControls(parent, module) {
    const job = linkedJob();
    const failed = job?.project_id && state.syncError === jobKey(job);
    if (window.workbenchContent) return window.workbenchContent.waiting({
      parent, module, failed, job, controls:job ? stageActions(module) : [],
      retry:clearStageError, start:() => open('steward'),
      intake:() => open('intake-race'), review:() => open('review-synthesis'),
      planner:() => open('task-planner'), hasProject:!!state.project, hasSpec:state.spec?.status==='confirmed',
    });
    parent.append(text(failed ? '暂时读不到当前项目。' :
      module !== 'review-synthesis' ? '任务计划生成后会显示在这里。' : '等待赛马草案交接。'));
    if (job) parent.append(...stageActions(module));
    if (failed) parent.append(action('重新读取项目', clearStageError));
  }

  async function operate(callback) {
    if (state.pending) return;
    state.pending = true; state.error = ''; refresh();
    try { await callback(); }
    catch (error) { state.error = error.message; }
    finally { state.pending = false; refresh(); }
  }
  function setProject(project) {
    state.project = project;
    state.spec = project.specification ? structuredClone(project.specification) : null;
    state.selection = project.specification?.selection || 'merge';
    state.dirty = false; state.inspection = null;
    const spec = project.specification;
    setSpecification(spec?.status === 'confirmed'
      ? { review_id: project.id, id: spec.id, version: spec.version } : null);
  }
  function dirty() {
    state.dirty = true; state.inspection = null;
    document.querySelectorAll('[data-requires-clean-spec]').forEach(button => { button.disabled = true; });
  }
  function projectURL(suffix = '') {
    if (!state.project) throw new Error('请先完成赛马交接。');
    return '/workspace/projects/' + state.project.id + suffix;
  }
  async function reviewAction(name, body = {}) {
    if(linkedJob() && (!permission('review-synthesis') || name!=='save'))
      throw new Error('请在方案确认点编辑并保存，由主理人负责确认。');
    const path = '/preview/projects/' + state.project.id + '/actions/' + name;
    const labels = {evaluate: '主理人组织独立评审', propose: '主理人汇总各组建议', confirm: '保存确认版方案'};
    setProject(await tracked(labels[name] || '核对方案修改', path, body));
    state.reviewTab = name === 'evaluate' ? 'eval' : 'spec';
  }
  function projectOption(id, title) {
    const fullName = title || '未命名项目';
    const option = el('option', id.slice(0,6) + ' · ' + fullName);
    option.value = id;
    option.dataset.projectTitle = fullName;
    return option;
  }
  function identityInScope(id) {
    const linked=linkedJob()?.project_id;
    return !!id && id===state.project?.id && (!linked || linked===id) && !state.pending &&
      !(failedProject===id && failedJob===linkedJob()?.id);
  }
  function syncProjectIdentity() {
    const current = picker.selectedOptions[0];
    const name = current?.dataset.projectTitle;
    projectIdentity.hidden = !name;
    projectIdentity.disabled = !identityInScope(current?.value);
    if (name) picker.title = name;
    else picker.removeAttribute('title');
  }
  function showProjectIdentity() {
    const current = picker.selectedOptions[0];
    if (!current?.dataset.projectTitle || !identityInScope(current.value)) return;
    const {body,close} = dialog('当前项目全名');
    const name = el('p',current.dataset.projectTitle,'text-sm leading-relaxed text-slate-900 break-words');
    name.dataset.currentProjectName = '';
    name.style.overflowWrap = 'anywhere';
    const code = el('p','项目编号 · '+current.value.slice(0,6),'text-sm font-semibold text-slate-600');
    body.append(name,code,close);
    close.focus();
  }
  async function load(projectId, current = () => true) {
    const data = await get('/workspace/projects/' + projectId);
    const runPlan = data.run ? await get('/api/v2/projects/' + projectId + '/plans/' +
      data.run.plan_ref.id + '/versions/' + data.run.plan_ref.version) : null;
    if(!current())return false;
    epoch++;
    setProject(data.review); clearPlan();
    if (data.planning) accept(data.planning);
    state.run = data.run; state.target = data.target || null;
    state.selectedTask = null; state.runQuestions = []; state.eventTrail = []; state.activity = null;
    resetRunSync(state.run);
    state.runPlan = runPlan;
    state.modelBudget = data.model_budget;
    state.planVersions = data.plan_versions || [];
    state.viewedPlan = null;
    state.markdown = data.review.requirement.markdown;
    state.version = data.review.requirement.version;
    state.frozen = data.review.requirement;
    state.groups = data.review.drafts.map(draft => ({
      id: draft.id, prompt: '复核本组既有草案，逐条对齐需求并补充边界情况。',
      status: 'done', result: { draft, ideas: [], challenge: '' },
    }));
    if (!Array.from(picker.options).some(option=>option.value===projectId)) {
      picker.append(projectOption(projectId,data.review.requirement.items[0]?.title));
    }
    picker.value = projectId;
    syncProjectIdentity();
    if (state.run) await readRunDetails(state.run);
    return true;
  }
  let configRead = null, configUnreadable = false, configReadError = null;
  function updateProjects() {
    if(configRead)return configRead;
    configRead=readWorkspaceConfig().catch(error=>{
      if(!state.config){configUnreadable=true;configReadError=error.message;}
      throw error;
    }).finally(()=>{configRead=null;});
    return configRead;
  }
  async function readWorkspaceConfig() {
    const data=await get('/workspace/config');
    if (!data || !Array.isArray(data.projects) || !data.projects.every(item=>
          typeof item?.id==='string' && typeof item?.title==='string') ||
        !['model','mock'].includes(data.discussion_mode) || !['api','codebuddy','codex'].includes(data.execution_backend) ||
        typeof data.real_available!=='boolean' || typeof data.key_set!=='boolean' ||
        !['base_url','discussion_model','low_cost_model','high_capability_model'].every(field=>typeof data[field]==='string')) {
      throw new Error('执行配置暂时无法确认。');
    }
    configUnreadable=false;configReadError=null;
    state.config=data;
    showModelMode();
    state.projects = state.config.projects;
    picker.replaceChildren();
    const blank = el('option', '＋ 新建需求'); blank.value = ''; picker.append(blank);
    for (const project of state.projects) {
      picker.append(projectOption(project.id,project.title));
    }
    picker.value = state.project?.id || '';
    syncProjectIdentity();
  }
  function showModelMode() {
    const badge = q('#planner-model-mode');
    const backend = steward?.current()?.execution_backend || state.config?.execution_backend;
    badge.textContent = backend === 'codex' ? '主流程 · Codex CLI' : backend === 'codebuddy' ? '主流程 · CodeBuddy CLI' : state.config?.discussion_mode === 'model' ? '真实使用 · 模型已配置' : '工作台 · 配置 API';
  }
  picker.onchange = () => changeProject(picker.value);
  function changeProject(id,retry=false) {
    if(retry && (!id || failedProject!==id || steward?.current()?.id!==failedJob))return;
    if ((state.dirty || isDirty()) && !confirm('切换项目会清除当前未保存的编辑，是否继续？')) {
      picker.value = state.project?.id || ''; syncProjectIdentity(); return;
    }
    if (state.pending) return;
    const wasRetryFocused=retry && document.activeElement===pickerRetry;
    let retryJob=steward?.current()?.id;
    const retryCurrent=()=>!retry || failedProject===id && steward?.current()?.id===retryJob;
    function discardRetry(){
      if(failedProject===id && steward?.current()?.project_id && steward.current().project_id!==id)pickerRetry.hidden=true;
    }
    pickerRetry.disabled=true;
    const view = state.module;
    const wasFocused = document.activeElement===picker;
    let moved = false;
    const noteMove = event => { if (event.target!==picker && event.target!==pickerRetry) moved = true; };
    if (wasFocused || wasRetryFocused) {
      document.addEventListener('focusin',noteMove,true);
      document.addEventListener('pointerdown',noteMove,true);
    }
    picker.disabled = true;
    picker.setAttribute('aria-describedby',pickerLoading.id);
    pickerLoading.textContent = '正在切换项目…';
    operate(async () => {
      try {
      if (id) {
        const option=picker.selectedOptions[0];
        if(id!==state.project?.id && option?.value===id && !option.disabled)pickerNavigationEpoch++;
        if(steward && steward.current()?.project_id!==id){
          const opened=await steward.selectProject(id,retryCurrent,true);
          if(retry && steward.current()?.project_id===id)retryJob=steward.current().id;
          if(!retryCurrent()){discardRetry();return;}
          if(opened===false){showPickerIssue(id);return;}
        }
        state.followSteward=true;
        state.syncedJob='';state.syncError='';
        if(!await load(id,retryCurrent) || !retryCurrent()){discardRetry();return;}
        showPickerIssue(null);
        if(state.module!=='steward') state.module = state.run ? 'workbench' : getPlan() ? 'task-planner' : 'review-synthesis';
      }
      else {
        state.followSteward=true;state.syncedJob='';state.syncError='';
        epoch++; state.project = state.viewedPlan = state.run = state.runPlan = state.spec = state.frozen = null;
        state.version = 1; state.target = null;
        state.runQuestions = []; state.eventTrail = []; state.selectedTask = null; state.activity = null;
        resetRunSync(null);
        state.groups.forEach(group => { group.status = 'idle'; group.result = null; });
        clearPlan(); setSpecification(null); state.module = steward ? 'steward' : 'intake-race';
        steward?.newProject();
        showPickerIssue(null);
      }
      }catch(error){
        if(!id)throw error;
        if(!retryCurrent()){discardRetry();return;}
        showPickerIssue(id);
      }
    }).finally(()=>{
      document.removeEventListener('focusin',noteMove,true);
      document.removeEventListener('pointerdown',noteMove,true);
      picker.disabled = false;
      pickerRetry.disabled=false;
      if(wasRetryFocused && !moved && (document.activeElement===document.body || document.activeElement===pickerRetry)){
        (failedProject?pickerRetry:picker).focus({preventScroll:true});
      }
      picker.removeAttribute('aria-describedby');
      pickerLoading.textContent = '';
      if (wasFocused && !moved && view===state.module && document.activeElement===document.body &&
          !q('dialog[open]') && picker.isConnected) picker.focus({preventScroll:true});
    });
  };
  async function runGroup(group) {
    if (!state.frozen || state.paused || group.status === 'running') return;
    const current = epoch;
    const frozen = structuredClone(state.frozen);
    group.status = 'running'; group.error = ''; refresh();
    try {
      const result = await tracked(group.id + ' 组开始出案', '/preview/group', {
        markdown: frozen.markdown, version: frozen.version, group_id: group.id,
        prompt: group.prompt, simulate_failure: state.simulateFailure && group.id === 'B' && !group.failedOnce,
      });
      if (current !== epoch) return;
      group.result = result; group.status = 'done';
    } catch (error) {
      if (current !== epoch) return;
      group.status = 'failed'; group.failedOnce = true; group.error = error.message;
    }
    refresh();
  }
  async function race() {
    if (state.queue || !state.frozen) return;
    if (state.groups.some(group => !group.prompt.trim())) { toast('每个小组都需要提示词。'); return; }
    state.queue = true;
    const currentEpoch = epoch;
    const pending = state.groups.filter(group=>group.status!=='done' && group.status!=='running');
    const worker = async () => {
      while (!state.paused && epoch === currentEpoch && pending.length) await runGroup(pending.shift());
    };
    try { await Promise.all(Array.from({length: Math.min(3,pending.length)}, worker)); }
    finally { state.queue = false; refresh(); }
  }
  async function handoff() {
    const payload = { requirement: state.frozen, drafts: state.groups.map(group => group.result.draft) };
    const same = state.project && JSON.stringify(state.project.requirement) === JSON.stringify(state.frozen);
    if (same) await reviewAction('update-drafts', { ...payload, expected_round: state.project.round });
    else {
      setProject(await tracked('保存赛马记录并交接评审', '/preview/projects', payload));
      clearPlan(); state.run = state.runPlan = state.target = null;
      state.runQuestions = []; state.eventTrail = []; state.selectedTask = null;
      resetRunSync(null);
    }
    await updateProjects(); state.reviewTab = 'handoff'; state.module = 'review-synthesis';
  }
  function intakePage() {
    const job = linkedJob();
    if (job) {
      const project = state.project?.id === job.project_id ? state.project : null;
      const drafts = new Map((project?.drafts || []).map(draft => [draft.id, draft]));
      return {
        busy: true, managed: true, complete: job.groups.length >= 2 && job.groups.every(group => group.finished),
        locked: true, markdown: job.markdown, version: project?.requirement.version || job.phase,
        dispatchPaused: job.status === 'paused', simulateBFailure: false,
        items: (project?.requirement.items || []).map(item => ({
          id: item.id, text: item.text, line: item.source.start_line,
        })),
        groups: job.groups.map(group => ({
          id: group.id, prompt: group.prompt, status: group.status, defaultGroup: true,
          draftTitle: drafts.get(group.id)?.title || group.id + ' 组方案草案',
          summary: drafts.get(group.id)?.summary || group.step,
        })),
        appendControls: parent => parent.append(...stageActions('intake-race')),
      };
    }
    const busy = state.pending || state.groups.some(group => group.status === 'running');
    const complete = state.groups.length >= 2 && state.groups.every(group => group.status === 'done');
    return {
      busy, complete, locked: Boolean(state.frozen), markdown: state.markdown,
      version: state.version, dispatchPaused: state.paused, simulateBFailure: state.simulateFailure,
      items: (state.frozen?.items || []).map(item => ({
        id: item.id, text: item.text, line: item.source.start_line,
      })),
      groups: state.groups.map(group => ({
        ...group, defaultGroup: ['A', 'B'].includes(group.id),
        draftTitle: complete ? group.result.draft.title : group.id + ' 组方案草案',
        summary: complete ? group.result.draft.summary : group.error ||
          (group.status === 'done' ? '本组已提交，等待其他组完成。' : ''),
      })),
      input: value => { state.markdown = value; },
      freeze: () => operate(async () => {
        state.frozen = await tracked('检查需求正文并锁定快照', '/preview/snapshot', {
          markdown: state.markdown, version: state.version,
        });
        q('#sidebar-req-ver').textContent = state.frozen.id + '@v' + state.version;
      }),
      unlock() {
        epoch++; state.version++; state.frozen = null;
        for (const group of state.groups) Object.assign(group, {status:'idle', result:null, error:''});
        refresh();
      },
      add() {
        const id = [...'ABCDEFGHIJKLMNOPQRSTUVWXYZ'].find(key => !state.groups.some(group => group.id === key));
        if (!id) return;
        state.groups.push({id, prompt:state.extraPrompt, status:'idle'});
        refresh();
      },
      remove(id) { state.groups = state.groups.filter(group => group.id !== id); refresh(); },
      prompt(id, value) {
        const group = state.groups.find(row => row.id === id);
        Object.assign(group, {prompt:value, status:'idle', result:null, error:''});
      },
      fail: value => { state.simulateFailure = value; },
      race, retry: id => runGroup(state.groups.find(group => group.id === id)),
      handoff: () => operate(handoff),
    };
  }

  const discussionAnswers=new Map();
  function discussionCheckpoint(job){
    return job?.stage==='discussion' && job.gate==='discussion' && job.status==='gate' &&
      job.discussion && !job.discussion.active;
  }
  function missingDecisions(job){
    return discussionCheckpoint(job) && job.discussion.rounds.length>=job.settings.discussion_rounds &&
      job.discussion.topics.some(topic=>!topic.resolved);
  }
  function discussionReview(job){
    const data=job.discussion;
    const pending=data.topics.filter(topic=>!topic.resolved);
    return {
      waiting:true,busy:state.pending,managed:true,subStep:'spec',
      tab(key){state.reviewTab=key;refresh();},
      appendControls(parent){
        parent.append(el('h2',pending.length?'本轮还有 '+pending.length+' 项待决定':'本轮议题已全部确定','font-semibold text-base'));
        if(state.error)parent.append(text(state.error,'text-red-700'));
        for(const topic of pending){
          const box=card(topic.id+' · '+topic.question);
          const key=JSON.stringify([job.id,topic.id]);
          const answer=field(box,'你的决定',discussionAnswers.get(key) || '',value=>discussionAnswers.set(key,value),true);
          answer.maxLength=1500;
          const apply=action('确认这项决定',()=>operate(async()=>{
            const value=answer.value.trim();
            if(!value)throw new Error('请填写你希望采用的做法。');
            await steward.submitDiscussion(job.id,{action:'resolve',topic_id:topic.id,text:value,
              reason:'负责人在评审页确认本轮做法',expected_revision:data.revision});
            discussionAnswers.delete(key);
            await load(job.project_id,()=>linkedJob()?.id===job.id);
            toast(topic.id+' 已写入方案。');
          }),true);
          apply.disabled=state.pending;box.append(apply);parent.append(box);
        }
        if(!missingDecisions(job)){
          const advance=action(pending.length?'继续讨论':'继续当前流程',()=>steward.control('continue'),true);
          advance.disabled=state.pending;parent.append(advance);
        }
        const decided=data.topics.filter(topic=>topic.resolved);
        if(decided.length){
          const list=el('details');list.append(el('summary','查看已确定的 '+decided.length+' 项'));
          for(const topic of decided)list.append(text(topic.id+' · '+topic.question),text(topic.resolved.text));
          parent.append(list);
        }
      }
    };
  }

  function reviewPage() {
    const project = state.project;
    const spec = state.spec;
    const job = linkedJob();
    if (!project || linkedStageWaiting('review-synthesis')) {
      return {
        waiting:true, busy:true, managed:!!job, subStep:state.reviewTab,
        tab(key) { state.reviewTab = key; refresh(); },
        appendControls:parent => appendWaitingControls(parent, 'review-synthesis'),
      };
    }
    if(discussionCheckpoint(job) && state.reviewTab==='spec')return discussionReview(job);
    const ref = job?.confirmation;
    const clarification = job?.clarification;
    const draftGuard = clarification?.ready && !clarification.pre_groups &&
      !clarification.pending_answer && job.status === 'gate' && job.stage === 'confirm' &&
      job.gate === 'spec' && !job.run_id && job.project_id === project.id &&
      ref?.project_id === project.id && ref?.gate === 'spec' &&
      spec?.id === ref.id && spec?.version === ref.version
        ? {job_id:job.id, spec:{...ref}} : null;
    const editable = !state.pending && !!spec && spec.status !== 'confirmed' &&
      permission('review-synthesis') && (!clarification || !!draftGuard);
    const evaluations = Object.fromEntries(project.evaluations.map(evaluation => [
      evaluation.draft_id, {
        ...Object.fromEntries(evaluation.criteria.map(item => [item.criterion, item.score])),
        claims: [...new Set(evaluation.criteria.flatMap(item => item.claim_ids))].join('、'),
        reason: evaluation.criteria.map(item => item.reason).join('；'),
      },
    ]));
    return {
      editable, busy: state.pending, error: state.error, managed: !!job, hasSpec: !!spec,
      groupIds: Object.keys(evaluations), evaluations, subStep: state.reviewTab,
      currentVersion: spec?.version || 0, confirmed: spec?.status === 'confirmed',
      specMarkdown: spec?.markdown || '', notes: spec?.notes_markdown || '',
      requirement: project.requirement, drafts: project.drafts,
      openItems: spec?.open_items.map(item => ({
        ...item, affectedReq: item.affected_requirement_ids.join('、'), answer: item.resolution || '',
      })) || [],
      decisions: spec?.decisions || [],
      historyVersions: (project.versions || []).slice().reverse().map(version => ({
        ver: version.version, time: '', note: version.status === 'confirmed' ? '已确认定稿' : '草稿',
      })),
      tab(key) { state.reviewTab = key; refresh(); },
      change: dirty,
      notesInput(value) { spec.notes_markdown = value; dirty(); },
      evaluate: () => operate(() => reviewAction('evaluate')),
      propose: () => operate(async () => {
        if (!project.evaluations.length) await reviewAction('evaluate');
        await reviewAction('propose', {selection:'merge', expected_version:state.project.latest_version});
      }),
      example: () => operate(async () => {
        if (state.dirty || isDirty()) throw new Error('请先保存当前编辑。');
        const payload = await get('/preview/examples/conflict');
        const next = await post('/preview/projects', payload);
        await load(next.id);
        state.reviewTab = 'handoff';
      }),
      resolve(id, answer) {
        const item = spec.open_items.find(row => row.id === id);
        item.resolution = answer;
        const decisionId = item.decision_id || 'DEC-HUMAN-' + id;
        item.decision_id = decisionId;
        const decision = {id:decisionId, scope:item.question, choice:answer, reason:'负责人确认待决问题',
          requirement_ids:[...item.affected_requirement_ids], draft_ids:project.drafts.map(draft => draft.id)};
        const prior = spec.decisions.find(row => row.id === decisionId);
        if (prior) Object.assign(prior, decision);
        else spec.decisions.push(decision);
        dirty(); refresh();
      },
      addDecision() {
        spec.decisions.push({id:'DEC-HUMAN-' + crypto.randomUUID().slice(0,8),scope:'',choice:'',reason:'',
          requirement_ids:[project.requirement.items[0].id],draft_ids:project.drafts.map(draft=>draft.id)});
        dirty(); refresh();
      },
      save: () => operate(() => reviewAction('save', {
        expected_version:spec.version, markdown:spec.markdown, notes_markdown:spec.notes_markdown || '',
        decisions:spec.decisions, open_items:spec.open_items,
        ...(draftGuard ? {draft_guard:draftGuard} : {}),
      })),
      confirm: () => operate(async () => {
        if (state.dirty) throw new Error('请先保存人工编辑。');
        if (spec.status !== 'confirmed') await reviewAction('confirm', {expected_version:spec.version});
        await window.openTaskPlanner({review_id:project.id,version:state.project.specification.version});
        state.module = 'task-planner';
      }),
      appendControls: parent => {
        parent.append(...stageActions('review-synthesis'));
        if (draftGuard) parent.append(text('只保存草稿：可修改非答复类决定的措辞。已保存答复和来源不会改动，也不会开始编排。'));
        if (spec?.status !== 'confirmed' || state.run?.state === 'active') return;
        if (job && (job.project_id !== project.id ||
            !['confirm','plan','start','delivery'].includes(job.stage) ||
            !['gate','paused','failed','completed'].includes(job.status))) return;
        parent.append(action('编辑新版方案', () => {
          if (job) return steward.openSpecEdit(project.id);
          return operate(() => reviewAction('save', {
            expected_version:spec.version, markdown:spec.markdown, notes_markdown:spec.notes_markdown || '',
            decisions:spec.decisions, open_items:spec.open_items,
          }));
        },true));
      },
    };
  }

  function canRetrySession(id) {
    return !state.pending && state.run?.state === 'active' &&
      state.run.tasks[id]?.state === 'failed' && permission('workbench');
  }

  async function runAction(name, body = {}) {
    const previous = state.run;
    state.run = await write(projectURL('/runs/' + previous.id + '/actions/' + name),
      {...body,expected_revision:previous.revision});
    resetRunSync(state.run);
    await readRunDetails(state.run);
  }
  function canEditNode() {
    if (state.pending || !getPlan()) return false;
    if (permission('task-planner')) return true;
    const job = linkedJob();
    return !!job?.run_id && job.project_id === state.project?.id && job.run_id === state.run?.id &&
      (state.run.dispatch === 'paused' || state.run.state !== 'active') &&
      ['failed', 'paused', 'cancelled', 'gate'].includes(job.status);
  }

  function checkNodeRerun() {
    if (state.run?.state === 'active') {
      throw new Error('当前运行仍在进行。请结束当前运行后再启动修改后的计划。');
    }
    const job = linkedJob();
    if (job && !['completed', 'cancelled'].includes(job.status)) {
      throw new Error('主理人正在管理本轮流程。请在开工确认点保存，再由主理人继续。');
    }
  }

  async function startNodeRerun(snapshot) {
    checkNodeRerun();
    try {
      state.run = await write(projectURL('/runs'), {
        plan_ref: {id: snapshot.plan.id, version: snapshot.plan.version},
        mode: 'auto', steward: true,
      });
    } catch (error) {
      throw new Error('新版计划已保存。启动失败：' + error.message);
    }
    state.runPlan = structuredClone(snapshot);
    state.runQuestions=[]; state.eventTrail=[];
    resetRunSync(state.run);
    await readRunDetails(state.run);
  }

  function planActions(parent, snapshot, draftDirty) {
    const controls = el('div', null, 'pt-3 border-t border-slate-200 space-y-2');
    const job=linkedJob();
    if(job) {
      const form=parent.closest('form');
      if(!permission('task-planner') && form) {
        queueMicrotask(()=>{
          for(const input of form.querySelectorAll('input,textarea,select,fieldset,button[type="submit"]')) input.disabled=true;
          for(const button of form.querySelectorAll('button')){
            if(/新增任务|移除未保存的任务/.test(button.textContent))button.disabled=true;
          }
        });
        form.addEventListener('submit',event=>{
          if(permission('task-planner'))return;
          event.preventDefault();event.stopImmediatePropagation();
          toast('请在开工确认点手动修改任务。');
        },true);
      }
      controls.append(...stageActions('task-planner'));
      if(state.run)controls.append(action('查看本次运行',()=>open('workbench')));
      parent.append(controls);
      return;
    }
    const real = !!snapshot.plan.base_commit && (!!state.target?.repo || state.config?.mode === 'real');
    controls.append(text(real ? '真实代码执行 · '+(state.target?.repo || '启动时配置的 Git 仓库')
      : '模拟执行 · 不会生成应用源码。'));
    controls.append(action(state.target?.path ? '查看或修改产物位置' : '选择产物保存位置', showTarget));
    const start = mode => operate(async () => {
      if (draftDirty()) throw new Error('请先保存任务修改。');
      state.run = await localStep('绑定计划版本并启动开发', () => write(projectURL('/runs'), {
        plan_ref:{id:snapshot.plan.id,version:snapshot.plan.version}, mode, steward:mode==='auto',
      }));
      state.selectedTask = null; state.runQuestions=[]; state.eventTrail=[];
      resetRunSync(state.run);
      await readRunDetails(state.run);
      state.runPlan = structuredClone(snapshot);
      state.module = 'workbench';
    });
    const manual = action('启动开发 · 手动单步', () => start('manual'), true);
    const automatic = action('主理人启动自动开发', () => start('auto'), true);
    manual.disabled = automatic.disabled = state.pending || state.run?.state === 'active';
    controls.append(line(manual, automatic));
    if (state.run) controls.append(action('查看当前运行', () => open('workbench')));
    parent.append(controls);
  }
  function inspect(id) { state.selectedTask = id; showTask(id); }
  const taskThreads = new Map();
  const taskTabs = new Map();
  const readOnlyEvidenceRefresh = new WeakMap();
  const taskEvidenceOpen = new Map();

  function cliHistory(run,task,chat,panel) {
    const target={scope:'task',owner:run.id,node:task.id};
    const box=el('section',null,'cli-history');
    const head=el('div',null,'cli-history-header');
    const title=el('strong','主理人 ↔ CLI');
    const list=el('div',null,'cli-history-list');
    const hint=el('small','正在读取执行对话…');
    head.append(title);
    if(window.openWorkflowCliNode) head.append(action('查看工具日志',()=>window.openWorkflowCliNode(target,task.title)));
    box.append(head,list,hint);
    const history=chat.cliHistory ||= {rows:[],open:new Set()};
    let rounds=0,review=false, pending=false;
    function append(entry){
      const raw=entry.body;
      let data;
      const payload=raw.split('\n\n人工补充要求：')[0];
      try{data=JSON.parse(payload);}catch{
        const index=payload.indexOf('\n{');
        if(index>=0)try{data=JSON.parse(payload.slice(index+1));}catch{}
      }
      const stamp=new Date(entry.time.replace(' ','T')+'Z').toLocaleString('zh-CN',{hour12:false});
      const row=el('article',null,'cli-turn');
      let label,body,detail;
      if(entry.kind==='prompt'){
        rounds++;
        review=raw.includes('你在复核') || raw.includes('你是代码审查');
        pending=true;
        const retry=data?.repair_notes;
        label=review?'主理人 · 请求复核':retry?'主理人 · 返修要求':'主理人 · 下发任务';
        body=data?.steward_repair || retry || data?.task?.completion_condition ||
          raw.split('当前输入：')[0];
        detail='完整提示词';
        row.classList.add('cli-request');
      }else if(entry.kind==='human'){
        label='人工介入';body=data?.text || raw;
      }else{
        pending=false;
        label=entry.kind==='error'?'CLI · 调用失败':review?'CLI · 复核'+
          (data?.approved===true?'通过':data?.approved===false?'退回':'结果'):'CLI · 执行回复';
        body=data?.summary || data?.reason || raw;
        if(body!==raw)detail='原始回复';
      }
      row.append(el('strong',label),el('small','第 '+rounds+' 轮 · '+stamp));
      const content=el('p',String(body));
      row.append(content);
      if(String(body).length>230){
        const key='body'+entry.seq;
        const toggle=el('button');toggle.type='button';
        function render(){
          const expanded=history.open.has(key);
          content.textContent=expanded?body:String(body).slice(0,230)+'…';
          toggle.textContent=expanded?'收起正文':'展开正文';
        }
        toggle.onclick=()=>{if(history.open.has(key))history.open.delete(key);else history.open.add(key);render();};
        render();row.append(toggle);
      }
      if(detail){
        const full=el('details');
        full.open=history.open.has(entry.seq);
        full.append(el('summary',detail),el('pre',raw,'task-proof-log'));
        full.ontoggle=()=>{if(full.open)history.open.add(entry.seq);else history.open.delete(entry.seq);};
        row.append(full);
      }
      list.append(row);
    }
    history.rows.forEach(append);
    async function load(){
      if(!panel.isConnected)return;
      try{
        let page;
        do{
          const after=history.rows.at(-1)?.seq || 0;
          page=await get('/workspace/node-cli?'+new URLSearchParams({...target,view:'conversation',after}));
          if(!panel.isConnected)return;
          for(const entry of page.events){
            if(entry.seq<=(history.rows.at(-1)?.seq||0))continue;
            history.rows.push(entry);append(entry);
          }
        }while(page.more);
        title.textContent='主理人 ↔ CLI · '+rounds+' 轮';
        hint.textContent=!history.rows.length?'本节点尚无 CLI 对话记录。':pending?'这轮尚未记录最终回复，请查看工具日志。':'';
      }catch(e){hint.textContent='读取执行对话失败。'+e.message;}
      if(panel.isConnected && run.state==='active')setTimeout(load,3000);
    }
    queueMicrotask(load);
    return box;
  }

  function renderTaskConversation(container, task, taskRun, context) {
    const {run, plan, projectId, historical} = context;
    const job = linkedJob();
    const managed = job?.run_id === run.id && job.project_id === projectId && job.stage === 'develop';
    const attempt = taskRun.attempts.at(-1);
    const issue = taskRun.state === 'failed' ? window.describeTaskIssue(attempt) : null;
    const scope = projectId + '/' + run.id + '/' + task.id;
    const endpoint = '/workspace/projects/' + projectId + '/runs/' + run.id + '/tasks/' + task.id + '/conversation';
    if (!taskThreads.has(scope)) taskThreads.set(scope, {items:[], draft:'', sending:false, repair:new Map()});
    const chat = taskThreads.get(scope);
    const panel = el('section', null, 'task-chat');
    const turns = el('div', null, 'task-chat-stream');
    turns.setAttribute('aria-label','任务对话记录');
    const input = el('textarea', null, 'task-chat-input');
    input.rows = 2;
    input.maxLength = 1500;
    input.placeholder = '问失败在哪里、如何验证，或描述你的修改要求';
    input.setAttribute('aria-label', '给任务 AI 的消息');
    input.value = chat.draft;
    input.oninput = () => { chat.draft = input.value; };
    const status = el('p', '', 'task-chat-status');
    status.setAttribute('role','status');
    const actionable = !historical && run.state==='active' && !!attempt &&
      (managed ? ['failed','paused','running'].includes(job.status) : permission('workbench'));
    const repairable = actionable && taskRun.state==='failed' && issue?.scope!=='plan' && issue?.scope!=='environment';
    const ancestors = new Set();
    const definitions = new Map(plan.tasks.map(item=>[item.id,item]));
    const pending = [...task.depends_on];
    while (pending.length) {
      const id = pending.pop();
      if (ancestors.has(id)) continue;
      ancestors.add(id);
      pending.push(...(definitions.get(id)?.depends_on || []));
    }
    const targets = plan.tasks.filter(item=>ancestors.has(item.id) && run.tasks[item.id]?.state==='done');
    const canHandoff = actionable && ['development','integration','verification'].includes(task.phase) &&
      (taskRun.state==='failed' || (taskRun.state==='review' && task.phase!=='integration')) &&
      issue?.scope!=='environment' && targets.length>0;
    const editor = el('details', null, 'task-chat-repair');
    editor.append(el('summary', '提交修复要求'));
    const note = field(editor, '执行者将收到的修改与验证要求', chat.repair.get(attempt?.id) ?? issue?.repair ?? '',
      value=>chat.repair.set(attempt.id,value), true);
    note.maxLength = 1000;
    note.rows = 3;
    editor.open = chat.openRepair === attempt?.id;
    editor.ontoggle = () => { if (editor.isConnected) chat.openRepair = editor.open ? attempt?.id : null; };
    const upstreamEditor = el('details',null,'task-chat-repair');
    upstreamEditor.append(el('summary','把问题交给上游'));
    const upstream = el('select',null,inputClass);
    upstream.setAttribute('aria-label','上游负责人');
    upstream.append(...targets.map(item=>new Option(item.id + ' · ' + item.title,item.id)));
    const upstreamDraft = chat.upstream || {};
    if (targets.some(item=>item.id===upstreamDraft.target)) upstream.value = upstreamDraft.target;
    const upstreamNote = field(upstreamEditor,'问题、证据和期望结果',upstreamDraft.note || '',
      value=>{chat.upstream = {target:upstream.value,note:value};},true);
    upstreamEditor.insertBefore(upstream,upstreamNote.parentElement);
    upstreamNote.maxLength = 2000;
    upstreamNote.rows = 3;
    upstream.onchange = () => {chat.upstream = {target:upstream.value,note:upstreamNote.value};};
    upstreamEditor.open = !!chat.openUpstream;
    upstreamEditor.ontoggle = () => {if (upstreamEditor.isConnected) chat.openUpstream=upstreamEditor.open;};
    const apply = action(run.mode === 'manual' ? '保存要求并等待派发' : '提交给 ' + task.id + ' 修复并复验',
      ()=>submitRepair(note),true);
    const sendUpstream = action('发送给上游并安排返工',()=>submitRepair(upstreamNote,upstream.value),true);
    async function submitRepair(input, target) {
      if (!input.value.trim()) { status.textContent = '请填一句要改什么、如何验证。'; input.focus(); return; }
      if (chat.applying) return;
      chat.applying = true;
      renderTurns();
      try {
        const latest = await get('/workspace/projects/' + projectId + '/runs/' + run.id);
        if (latest.state!=='active' || latest.tasks[task.id]?.attempts.at(-1)?.id !== attempt.id) {
          throw new Error('这个任务已有更新，请重新打开最新记录。');
        }
        const repair = {task_id:task.id,attempt_id:attempt.id,note:input.value.trim(),expected_revision:latest.revision,
          ...(target ? {target_task_id:target} : {})};
        const result = managed
          ? (await write('/workspace/steward/' + job.id + '/task-repair',{...repair,run_id:run.id})).run
          : await write('/workspace/projects/' + projectId + '/runs/' + run.id + '/actions/' +
            (target ? 'upstream-return' : 'retry'),repair);
        chat.repair.delete(attempt.id);
        chat.applied = attempt.id;
        chat.receipt = target ? '问题已交给 ' + target + '，原产物版本和反馈已记录。' :
          run.mode==='manual' ? '已记录修复要求，等待单步派发。' : '修复要求已发给 ' + task.id + '，任务已重新排队。';
        if (state.project?.id === projectId && state.run?.id === run.id) {
          state.run = result;
          resetRunSync(result);
          await readRunDetails(result);
          refresh();
        }
      } catch (error) {
        chat.receipt = error.message;
      } finally {
        chat.applying = false;
        chat.render?.();
      }
    }
    editor.append(apply);
    upstreamEditor.append(text('将重新验证依赖该产物的节点，其他已通过的任务沿用原产物。'),sendUpstream);

    function bubble(actor, body, own=false) {
      const entry = el('article', null, 'task-chat-message' + (own ? ' is-user' : ''));
      entry.append(el('strong', actor));
      if (/Traceback \(most recent call last\)|^FAILED \(failures=/m.test(body)) {
        entry.append(text('这条答复包含测试输出。可展开原始记录。'));
        const raw = el('details');
        raw.append(el('summary','展开原始答复'),el('pre',body,'task-proof-log'));
        entry.append(raw);
      } else entry.append(el('p',body));
      return entry;
    }
    const transcript=['codex','codebuddy'].includes((job?.execution_backend || state.config?.execution_backend))
      ? cliHistory(run,task,chat,panel) : null;
    function renderTurns() {
      if (!panel.isConnected) return;
      const position=turns.scrollTop;
      turns.replaceChildren();
      if(transcript) turns.append(transcript);
      if (issue) {
        const report = bubble('执行报告 · 第 ' + attempt.number + ' 次', issue.title + '。' + issue.detail);
        report.classList.add('is-failure');
        if (issue.path) report.append(el('small',issue.path));
        const findings = run.findings?.find(row=>row.code==='TASK_FAILED' && row.ref_id===task.id);
        const blocked = findings?.affected_task_ids?.filter(id=>id!==task.id) || [];
        if (blocked.length) report.append(el('p','等待本任务通过的后续节点 ' + blocked.join('、')));
        if (!historical && issue.scope==='plan') {
          report.append(action('查看节点依赖与任务配置',context.editNode));
        }
        if (issue.scope==='environment') report.append(text('先处理验证环境。修复要求可在环境恢复后提交。'));
        turns.append(report);
      }
      for (const transfer of run.rework_edges || []) {
        if (transfer.to !== task.id && transfer.from !== task.id) continue;
        const versions = Object.entries(transfer.versions || {}).map(([id,v])=>id+'@v'+v).join('、');
        const reply = bubble('审查退回 · ' + transfer.from + ' → ' + transfer.to,
          [transfer.note, versions && '退回的产物版本 ' + versions].filter(Boolean).join('\n'));
        if (!historical) reply.append(action('打开 ' + (transfer.to===task.id ? transfer.from : transfer.to),
          ()=>context.openTask(transfer.to===task.id ? transfer.from : transfer.to)));
        turns.append(reply);
      }
      if (!turns.childElementCount && !chat.items.length && !chat.loading) {
        turns.append(text(historical ? '这次运行没有任务对话。' : '可以问任务 AI 做了什么，或告诉它具体要改哪里。'));
      }
      for (const turn of chat.items) {
        const number = taskRun.attempts.find(item=>item.id===turn.attempt_id)?.number;
        turns.append(bubble('你',turn.message,true),bubble('任务 AI' + (number ? ' · 第 ' + number + ' 次' : ''),turn.answer));
      }
      const latest = chat.items.at(-1);
      if (repairable && latest?.attempt_id===attempt.id && latest.repair_note && chat.applied!==attempt.id) {
        turns.append(action('把建议带入修复要求',()=>{
          editor.open = true; note.value = latest.repair_note; note.oninput(); note.focus();
        }));
      }
      const suggestion = latest?.upstream_handoff;
      if (canHandoff && latest?.attempt_id===attempt.id && chat.applied!==attempt.id &&
          targets.some(item=>item.id===suggestion?.target_task_id)) {
        turns.append(action('查看发给 ' + suggestion.target_task_id + ' 的建议',()=>{
          upstreamEditor.open = true;
          upstream.value = suggestion.target_task_id;
          upstreamNote.value = suggestion.note;
          upstreamNote.oninput();
          upstreamNote.focus();
        }));
      }
      if (chat.sending) turns.append(bubble('你 · 正在发送',chat.draft,true));
      if (document.activeElement !== input) input.value = chat.draft;
      input.disabled = send.disabled = chat.sending;
      apply.disabled = chat.applying || chat.applied===attempt?.id || !!state.pending;
      sendUpstream.disabled = apply.disabled;
      status.textContent = chat.sending ? '任务 AI 正在查看记录并回复…' :
        chat.applying ? '正在提交交接…' : chat.loading ? '正在读取对话…' : chat.receipt || '';
      if (chat.receipt === '已收到任务 AI 的回复。' || chat.sending) turns.scrollTop = turns.scrollHeight;
      else turns.scrollTop=position;
    }

    const composer = el('form', null, 'task-chat-composer');
    const send = action('发送给任务 AI',()=>{},true);
    send.type = 'submit';
    composer.onsubmit = async event => {
      event.preventDefault();
      if (historical || chat.sending) return;
      const message = input.value.trim();
      if (!message) { input.focus(); return; }
      chat.sending = true;
      renderTurns();
      try {
        const data = await post(endpoint,{message});
        chat.items = data.items || [];
        chat.loaded = true;
        chat.draft = '';
        chat.receipt = '已收到任务 AI 的回复。';
        if (panel.isConnected) input.value = '';
      } catch (error) {
        chat.receipt = '发送失败，草稿已保留。' + error.message;
      } finally {
        chat.sending = false;
        chat.render?.();
      }
    };
    input.onkeydown = event => {
      if (event.key==='Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
        event.preventDefault(); composer.requestSubmit();
      }
    };
    composer.append(input,send);
    panel.append(turns);
    if (!historical) panel.append(composer);
    if (repairable) panel.append(editor);
    if (canHandoff) panel.append(upstreamEditor);
    if (historical) panel.append(text('历史运行 · 可查阅记录和证据。修复要求请提交给当前运行的任务。'));
    panel.append(status);
    chat.render = renderTurns;
    container.append(panel);
    // The caller may attach the room to the document after rendering it.
    queueMicrotask(renderTurns);
    if (!chat.loaded && !chat.loading) {
      chat.loading = true;
      get(endpoint).then(data=>{
        if (!chat.loaded) chat.items = data.items || [];
        chat.loaded = true;
      }).catch(error=>{ chat.receipt = '无法读取任务对话。' + error.message; })
        .finally(()=>{ chat.loading = false; chat.render?.(); });
    }
  }

  async function showTaskThread(projectId,runId,id,historical,initialTab,releaseRef) {
    const fromRelease = initialTab==='evidence' && historical;
    const {body,close,dismiss} = dialog((fromRelease ? '验收证据' : '任务会话') + ' · ' + id + ' · ' + runId);
    const room = el('div', null, 'task-thread-dialog');
    room.append(text('正在读取任务记录…'));
    if (fromRelease) {
      body.closest('dialog').classList.add('wb-release-dialog');
      body.className='wb-release';
      const head=el('header',null,'wb-release-head');
      close.className='wb-chip';
      close.textContent='返回交付包';
      head.append(body.firstElementChild,close);
      room.classList.add('wb-release-task-room');
      body.append(head,room);
    } else body.append(room,close);
    const modal = body.closest('dialog');
    const open = () => modal.open && body.isConnected;
    const loading = () => {
      const status = text('正在读取任务记录…');
      status.setAttribute('role','status');
      return status;
    };
    async function read({restoreFocus = false} = {}) {
      room.replaceChildren(loading());
      if (restoreFocus) close.focus({preventScroll:true});
      try {
        const project = encodeURIComponent(projectId), runKey = encodeURIComponent(runId);
        const run = await get('/workspace/projects/' + project + '/runs/' + runKey);
        if (!open()) return;
        const ref = run.plan_ref;
        if (fromRelease && (!ref || run.id!==runId || run.project_id!==projectId ||
            (releaseRef && (ref.id!==releaseRef.id || ref.version!==releaseRef.version)))) {
          throw new Error('返回的运行不属于这份交付保存的编排版本。');
        }
        const {plan} = await get('/api/v2/projects/' + project + '/plans/' + encodeURIComponent(ref.id) +
          '/versions/' + encodeURIComponent(ref.version));
        if (!open()) return;
        if (fromRelease && (plan?.id!==ref.id || plan?.version!==ref.version)) {
          throw new Error('返回的编排与这份交付保存的编排版本不一致。');
        }
        const task = plan.tasks.find(item=>item.id===id);
        if (!task || !run.tasks[id]) throw new Error('该版本没有这个节点。');
        room.replaceChildren();
        const panes = taskWorkspace(room,task,run.tasks[id],run,projectId,initialTab);
        const context = {run,plan,projectId,historical,
          editNode:()=>{dismiss();editTask(id);},
          openTask:other=>{dismiss();showTaskThread(projectId,runId,other,historical);}};
        renderTaskConversation(panes.chat,task,run.tasks[id],context);
        renderAttemptEvidence(panes.evidence,run.tasks[id],run,plan);
        renderTaskArtifactsSummary(panes.outputs,task,run.tasks[id]);
        if (!historical) panes.outputs.append(action('在工作台审查产物',()=>{dismiss();inspect(id);}));
        if (restoreFocus && document.activeElement===close)
          room.querySelector('button[aria-pressed="true"]')?.focus({preventScroll:true});
      } catch (error) {
        if (!open()) return;
        const warning = el('p',fromRelease ? '验收记录读取失败。' + error.message : error.message,'wb-release-warning');
        warning.setAttribute('role','status');
        room.replaceChildren(warning);
        if (fromRelease) {
          const retry = action('重新读取验收记录',()=>read({restoreFocus:true}),true);
          retry.dataset.evidenceRetry = '';
          room.append(retry);
          if (restoreFocus && document.activeElement===close) retry.focus({preventScroll:true});
        }
      }
    }
    if (fromRelease) close.focus({preventScroll:true});
    return read();

  }
  function taskWorkspace(parent,task,taskRun,run,projectId,initialTab) {
    const room = el('section', null, 'task-workspace');
    const header = el('header', null, 'task-workspace-heading');
    const title = el('h2', task.id + ' · ' + task.title);
    const label = taskRun ? taskLabels[taskRun.state] || taskRun.state : '尚未启动';
    const badge = el('span',label,'task-workspace-status');
    badge.dataset.state = taskRun?.state || '';
    const runMetadata = record => record ? '计划 v' + record.plan_ref.version + ' · 运行 ' + record.id.slice(0,8) +
      (record.state==='stopped' ? ' · 已停止' : record.state==='completed' ? ' · 已完成' : '') : '任务计划';
    const runLabel = text(runMetadata(run));
    if (run) runLabel.title = '运行编号：' + run.id;
    header.append(runLabel, line(title,badge));
    const stats = el('div',null,'wb-task-stats');
    const checks = taskRun?.attempts?.at(-1)?.validation_checks || [];
    const counts = [
      ['前置', task.depends_on?.length ? task.depends_on.join('、') : '无'],
      ['执行', (taskRun?.attempts?.length || 0) + ' 次'],
      ['产物', (taskRun?.artifacts?.length || 0) + ' 份'],
    ];
    const values = counts.map(([name,value]) => {
      const row = el('span');
      const number = el('strong',value);
      row.append(el('span',name),number);
      stats.append(row);
      return number;
    });
    header.append(stats);
    const rail = el('nav',null,'task-workspace-tabs');
    rail.setAttribute('aria-label','任务详情分区');
    const sections = el('div',null,'task-workspace-content');
    const scope = projectId + '/' + (run?.id || 'plan') + '/' + task.id;
    const panes = {}, tabs = {};
    for (const [id,name] of [['chat','对话与修复'],['evidence','测试与执行记录'],['outputs','交付与审查']]) {
      panes[id] = el('section');
      panes[id].setAttribute('aria-label',name);
      tabs[id] = action(name,()=>select(id));
      rail.append(tabs[id]);
      sections.append(panes[id]);
    }
    function select(id,remember = true) {
      if (remember) taskTabs.set(scope,id);
      for (const key of Object.keys(panes)) {
        panes[key].hidden = key!==id;
        tabs[key].setAttribute('aria-pressed',String(key===id));
      }
    }
    const latest = el('div',null,'wb-task-validation');
    const evidenceButton = action('查看记录',()=>{
      select('evidence');
      tabs.evidence.focus({preventScroll:true});
    });
    evidenceButton.className = 'wb-link wb-selftest-link';
    evidenceButton.setAttribute('aria-label','查看节点自测与重试记录');
    tabs.evidence.dataset.nodeEvidenceFocus = '';
    let testBadge = selfTestBadge(nodeSelfTest(taskRun));
    latest.append(el('span','节点自测','wb-selftest-label'),testBadge,evidenceButton);
    header.append(latest);
    function selectDefault() {
      const preferred = taskTabs.get(scope);
      const hasIssue = checks.some(c=>['failed','blocked'].includes(c.status));
      // A fresh failed task opens its evidence by default; explicit tab choices win.
      select(initialTab || preferred || (hasIssue ? 'evidence' : 'chat'),false);
    }
    selectDefault();
    room.append(header,rail,sections);
    parent.append(room);
    return { ...panes, evidenceTab:tabs.evidence, showPlanConditions(details) {
      select('outputs');
      details.open = true;
      details.querySelector('summary')?.focus();
    }, updateEvidenceHeader(next,nextRun) {
      runLabel.textContent = runMetadata(nextRun);
      badge.textContent = taskLabels[next.state] || next.state;
      badge.dataset.state = next.state;
      values[1].textContent = next.attempts.length + ' 次';
      values[2].textContent = next.artifacts.length + ' 份';
      const latest = selfTestBadge(nodeSelfTest(next));
      testBadge.replaceWith(latest);
      testBadge = latest;
    }};
  }

  function renderTaskArtifactsSummary(parent,task,taskRun) {
    const files = task.outputs.filter(item=>item.path);
    if (files.length) parent.append(text('计划交付 ' + files.map(item=>item.path).join('、')));
    if (!taskRun.artifacts.length) parent.append(text('这次运行还没有提交该任务的产物。'));
    const labels = {draft:'待审查',approved:'已批准',rejected:'已退回',superseded:'已替换'};
    for (const artifact of taskRun.artifacts) {
      const name = files.find(item=>item.id===artifact.output_id)?.path || artifact.output_id;
      parent.append(text(name + ' · v' + artifact.version + ' · ' + (labels[artifact.status] || artifact.status)));
    }
  }

  const CHECK_STATUSES = Object.freeze({passed:'通过', failed:'未通过', blocked:'环境受阻', not_run:'未运行'});
  const CHECK_KINDS = Object.freeze({
    unit_tests:'单元测试', browser:'浏览器场景测试', desktop_gui_test:'桌面交互测试',
    web_health:'网页启动验证', cli_help:'命令行启动验证', library_import:'库入口导入验证',
    desktop_window:'桌面窗口启动验证', syntax:'语法检查', json:'格式检查', json_parse:'JSON 格式检查',
    python_compile:'Python 语法检查', python_upstream:'上游接口核对', source_validation:'源码检查',
    reportlab_api:'PDF 库接口检查', test_environment:'测试环境检查',
    test_environment_before_repair:'环境修复前记录', windows_acceptance_pending:'Windows 实机验收',
    agent_cli:'本机执行器',
  });
  const BEHAVIOR_CHECKS = new Set(['unit_tests','browser','desktop_gui_test']);
  const SELFTEST_STATUS = Object.freeze({
    waiting:'等待执行', running:'执行中，暂无结果', no_cases:'未见通过用例',
    passed:'自测通过', failed:'自测未通过', blocked:'环境受阻',
    not_run:'自测未运行', unknown:'自测状态未知', unrecorded:'无自测记录',
  });
  function missingTestEvidence(check) {
    // Recognize only recorded, unsuccessful unit-test evidence. Exit 0 by itself says nothing.
    if (check.kind!=='unit_tests' || check.status!=='failed' || typeof check.detail!=='string') return false;
    return /^(?:没有|未)观测到实际通过的(?:行为测试|测试用例|用例)(?:[。？！:：\s]|$)/.test(check.detail.trim()) ||
      /(?:^|\r?\n)\s*Ran 0 tests?\s+in\b/i.test(check.detail);
  }
  function nodeSelfTest(taskRun, attempt = taskRun?.attempts?.at(-1)) {
    const checks = attempt?.validation_checks || [];
    const results = checks.filter(check=>BEHAVIOR_CHECKS.has(check.kind));
    if (results.length) {
      const counts = new Map();
      for (const check of results) {
        const key = missingTestEvidence(check) ? 'no_cases' :
          (Object.hasOwn(CHECK_STATUSES,check.status) ? check.status : 'unknown');
        counts.set(key, (counts.get(key) || 0) + 1);
      }
      if (checks.some(check=>check.kind==='test_environment' && check.status==='blocked') && !counts.has('blocked'))
        counts.set('setup_blocked',1);
      const order = ['failed','no_cases','blocked','setup_blocked','not_run','unknown','passed'];
      const titles = {failed:'未通过',no_cases:'未见通过用例',blocked:'环境受阻',setup_blocked:'另有环境阻断记录',
        not_run:'未运行',unknown:'状态未知',passed:'通过'};
      const key = order.find(id=>counts.has(id));
      const summary = order.filter(id=>counts.has(id)).map(id=>id==='setup_blocked' ? titles[id] :
        titles[id]+' '+counts.get(id)+' 组').join(' · ');
      return {state:key==='setup_blocked' ? 'blocked' : key, detail:summary+'。只统计本次的行为检查组，不是用例数。'+
        (results.some(check=>missingTestEvidence(check) && check.exit_code===0) ? ' 命令退出正常不等于有通过的用例。' : '')};
    }
    if (checks.some(check=>check.kind==='test_environment' && check.status==='blocked'))
      return {state:'blocked',detail:'测试环境有阻断记录，未收到行为自测结果。'};
    if (checks.some(check=>['test_environment','windows_acceptance_pending'].includes(check.kind) && check.status==='not_run'))
      return {state:'not_run',detail:'有明确的测试未运行记录，尚未获得行为自测结果。'};
    if (attempt?.state==='running' || (!attempt && taskRun?.state==='running'))
      return {state:'running',detail:'节点正在执行，尚未记录自测结果。'};
    if (!attempt && (!taskRun || ['waiting','ready','blocked','input_required'].includes(taskRun.state)))
      return {state:'waiting',detail:'尚无本节点的执行记录。'};
    if (!attempt && taskRun?.reused_from)
      return {state:'unrecorded',detail:'沿用既有产物，不表示本次再次执行了自测。'};
    return {state:'unrecorded',detail:checks.length
      ? '只有其他检查记录；语法或入口通过不能代替行为自测。' : '这次没有可核对的行为自测记录。'};
  }
  function selfTestBadge({state}) {
    const badge = el('strong',SELFTEST_STATUS[state],'wb-selftest-state');
    badge.dataset.status = state;
    return badge;
  }

  function evidenceDisclosure(scope,key,label,cls = '') {
    const details = el('details',null,cls);
    const open = taskEvidenceOpen.get(scope)?.has(key);
    details.open = !!open;
    details.append(el('summary',label));
    if (!scope) return details;
    details.addEventListener('toggle', () => {
      if (!details.isConnected) return;
      const expanded = taskEvidenceOpen.get(scope) || new Set();
      if (details.open) expanded.add(key);
      else expanded.delete(key);
      if (expanded.size) taskEvidenceOpen.set(scope,expanded);
      else taskEvidenceOpen.delete(scope);
    });
    return details;
  }

  function renderAttemptEvidence(parent, taskRun, run, plan, selected = null) {
    const attempts = selected ? [selected] : [...taskRun.attempts].reverse();
    if (!attempts.length) {
      parent.append(text(selfTestSummary(taskRun).text,'wb-selftest-note'));
      const blockers = (taskRun.blockers || []).filter(item=>typeof item?.message === 'string' && item.message.trim());
      if (blockers.length) {
        const reason = el('section',null,'wb-check-issues');
        reason.setAttribute('aria-label','为什么还没执行');
        const list = el('ul',null,'wb-check-problems');
        for (const item of blockers) {
          const ref = typeof item.ref_id === 'string' && item.ref_id.trim() ? item.ref_id.trim()+' · ' : '';
          list.append(el('li',ref + item.message.trim(),'wb-check-diagnosis'));
        }
        reason.append(el('h4','为什么还没执行'),list);
        parent.append(reason);
      }
      return;
    }
    const scope = selected ? null : run.project_id + '/' + run.id + '/' + taskRun.task_id;
    const section = el('section', null, 'wb-attempts');
    section.setAttribute('aria-label','任务检查证据');
    const inputsById = new Map();
    for (const task of plan.tasks) {
      for (const artifact of run.tasks[task.id]?.artifacts || []) {
        const output = task.outputs.find(item=>item.id===artifact.output_id);
        const name = output?.path || output?.id;
        if (name) inputsById.set(artifact.id,task.id + ' · ' + name);
      }
    }
    const states = {running:'执行中', succeeded:'已提交', failed:'失败', cancelled:'已停止',
      input_required:'等待业务确认'};
    const titleOf = check => Object.hasOwn(CHECK_KINDS,check.kind) ? CHECK_KINDS[check.kind] : '其他检查';
    const attemptLabel = attempt => '第 ' + attempt.number + ' 次 · ' + (states[attempt.state] || attempt.state);
    const previous = attempts.slice(1);
    // Only subsequent recorded attempts count. Never infer a retry from an error, a lease or a model request.
    const recordedRetries = new Set(attempts.filter(attempt=>attempt.id && Number.isInteger(attempt.number) &&
      attempt.number>1).map(attempt=>attempt.id)).size;
    // Count prior attempts, not checks; the current result remains separate.
    const previousIssues = previous.filter(attempt=>attempt.state === 'failed' ||
      (attempt.validation_checks || []).some(check=>check.status === 'failed' || check.status === 'blocked')).length;
    const history = previous.length ? evidenceDisclosure(scope,'history',
      '历史尝试 · ' + previous.length + ' 次' +
      (previousIssues ? '（其中 ' + previousIssues + ' 次有异常）' : ''),'wb-attempt-history') : null;

    function metadata(attempt) {
      const details = evidenceDisclosure(scope,attempt.id+'/metadata','执行信息与产物','wb-attempt-meta');
      const inputs = (attempt.input_versions || []).flatMap(ref => {
        const label = inputsById.get(ref.id) || [ref.task_id,ref.output_id].filter(Boolean).join(' · ') || ref.id;
        return label ? [label + (ref.version != null ? ' · v' + ref.version : '')] : [];
      });
      const artifacts = taskRun.artifacts.filter(artifact => artifact.attempt_id === attempt.id);
      if (attempt.model) details.append(text('执行模型：' + attempt.model));
      if (inputs.length) details.append(text('接收的上游产物：' + inputs.join('、')));
      if (artifacts.length) {
        const approved = {approved:'已批准', rejected:'已退回', superseded:'已被新版替换', draft:'待审查'};
        for (const artifact of artifacts) {
          details.append(text(artifact.output_id + '@v' + artifact.version + ' · ' + (approved[artifact.status] || artifact.status)));
        }
      }
      return details.childElementCount > 1 ? details : null;
    }

    function renderCheck(check, key, problem) {
      const report = evidenceDisclosure(scope,key,'','wb-check-row');
      report.dataset.check = check.status;
      const summary = report.firstElementChild;
      summary.append(el('span',missingTestEvidence(check) ? '未见通过用例' :
        (CHECK_STATUSES[check.status] || '状态未知'),'wb-check-state'), el('strong',titleOf(check)));
      if (check.path) summary.append(el('code',check.path,'wb-check-path'));

      // Keep command lines and untrusted logs behind an explicit disclosure.
      const payload = el('div',null,'wb-check-payload');
      if (Number.isInteger(check.exit_code))
        payload.append(text('命令退出码：' + check.exit_code + (check.exit_code===0 && check.status==='failed'
          ? '（命令退出正常，但不代表验证通过）' : '')));
      if (Array.isArray(check.command)) payload.append(text(check.command.join(' '),'mono text-xs break-words'));
      if (check.detail) payload.append(el('pre',check.detail,'task-proof-log'));
      if (!payload.childElementCount) payload.append(text('这项检查没有附加日志。'));
      report.append(payload);

      if (!problem) return report;
      const wrapper = el('li',null,'wb-check-problem');
      // A one-line diagnosis only; full output, commands and later lines require opening the row.
      const firstLine = typeof check.detail==='string' ? check.detail.split(/\r?\n/).find(line=>line.trim())?.trim() : '';
      const hint = firstLine ? firstLine.slice(0,210)+(firstLine.length>210?'…':'') :
        (check.status==='blocked' ? '检查无法执行。展开查看环境记录。' : '检查未通过。展开查看原始证据。');
      wrapper.append(report,text(hint,'wb-check-diagnosis'));
      return wrapper;
    }

    attempts.forEach((attempt,index) => {
      const checks = attempt.validation_checks || [];
      const issues = checks.map((check,i)=>({check,i})).filter(({check})=>['failed','blocked'].includes(check.status));
      issues.sort((left,right)=>Number(left.check.status!=='failed')-Number(right.check.status!=='failed'));
      const rest = checks.map((check,i)=>({check,i})).filter(({check})=>!['failed','blocked'].includes(check.status));
      const observation = nodeSelfTest(taskRun,attempt);
      const box = index===0 ? el('article',null,'wb-attempt-latest') :
        evidenceDisclosure(scope,attempt.id+'/attempt','','wb-attempt-previous');
      if (index===0) {
        const h = el('div',null,'wb-attempt-heading');
        const state = el('span',states[attempt.state] || attempt.state,'wb-attempt-state');
        state.dataset.state = attempt.state;
        h.append(el('h3',selected ? '本次执行' : '最近一次执行'),state,el('span','第 '+attempt.number+' 次','wb-soft'));
        if (recordedRetries && previous.length) h.append(el('span','已记录重试 '+recordedRetries+' 次','wb-attempt-retry'));
        box.append(h);
      } else {
        box.firstElementChild.append(el('span',attemptLabel(attempt)),selfTestBadge(observation));
      }
      box.append(text(selfTestSummary(taskRun,attempt).text,'wb-selftest-note'));
      if (issues.length) {
        const list = el('ul',null,'wb-check-problems');
        for (const {check,i} of issues) list.append(renderCheck(check,attempt.id+'/check/'+i,true));
        const issueGroup = el('section',null,'wb-check-issues');
        issueGroup.setAttribute('aria-label','异常检查');
        issueGroup.append(el('h4','优先查看 · 异常检查'),list);
        box.append(issueGroup);
      }
      if (rest.length) {
        const other = evidenceDisclosure(scope,attempt.id+'/checks',
          (issues.length ? '其余检查' : '查看检查详情') + ' · ' + rest.length + ' 项','wb-check-results');
        for (const {check,i} of rest) other.append(renderCheck(check,attempt.id+'/check/'+i,false));
        box.append(other);
      }
      let parsedError = attempt.error;
      if (typeof parsedError === 'string') {
        try { parsedError = JSON.parse(parsedError); } catch { /* Keep plain-text errors. */ }
      }
      const hasError = parsedError && (typeof parsedError !== 'object' || Object.keys(parsedError).length > 0);
      if (hasError) {
        const raw = evidenceDisclosure(scope,attempt.id+'/error','查看原始执行错误','task-proof');
        raw.append(el('pre',typeof attempt.error==='string' ? attempt.error :
          JSON.stringify(attempt.error,null,2),'task-proof-log'));
        if (!issues.length) {
          const message = selected ? activityFailureReason({error:attempt.error}) || '具体原因请查看原始执行错误。'
            : errorMessage(attempt.error);
          box.append(text(message.length > 175 ? message.slice(0,175)+'…' : message,'wb-note'));
        }
        box.append(raw);
      }
      const info = metadata(attempt);
      if (info) box.append(info);
      if (index===0) section.append(box);
      else history.append(box);
    });
    if (history) {
      const historyLink = action('跳到历史尝试（' + previous.length + ' 次）',()=>{
        const summary = history.firstElementChild;
        history.open = true;
        summary.focus({preventScroll:true});
        summary.scrollIntoView({block:'nearest'});
      });
      historyLink.className = 'wb-link wb-selftest-link';
      historyLink.dataset.nodeHistoryJump = '';
      section.prepend(historyLink);
      section.append(history);
    }
    parent.append(section);
  }
  function renderNodeEvidence(pane,taskRun,run,plan) {
    renderAttemptEvidence(pane,taskRun,run,plan);
    const trace = taskRun.attempts.at(-1)?.execution_trace || [];
    if (trace.length) {
      const details = el('details', null, 'space-y-1 text-xs');
      details.append(el('summary', '本次模型、经验和检查点', 'cursor-pointer text-indigo-700'));
      for (const step of trace) details.append(text(executionTraceText(step)));
      pane.append(details);
    }
  }

  function currentNodeSources(plan, task) {
    const current = getPlan(), job = linkedJob(), ref = job?.confirmation;
    const spec = state.project?.specification, req = state.project?.requirement;
    const id = state.project?.id;
    if (!id || state.dirty || state.run || state.runPlan || state.viewedPlan ||
        current?.review_id!==id || current.plan!==plan ||
        job?.project_id!==id || job.status!=='gate' || job.gate!=='plan' ||
        ref?.project_id!==id || ref.gate!=='plan' || ref.id!==plan.id || ref.version!==plan.version ||
        spec?.status!=='confirmed' || !spec.id || spec.id!==plan.spec_ref?.id ||
        !Number.isInteger(spec.version) || spec.version!==plan.spec_ref?.version ||
        !req?.id || req.id!==spec.requirement_ref?.id ||
        !Number.isInteger(req.version) || req.version!==spec.requirement_ref?.version) return null;
    const pick = (ids, rows, key) => {
      if (!Array.isArray(ids) || !Array.isArray(rows)) return null;
      const matches = [...new Set(ids)].map(id => rows.filter(row => row?.id===id));
      if (matches.some(items => items.length!==1 || typeof items[0][key]!=='string' || !items[0][key].trim())) return null;
      return matches.map(items=>items[0]);
    };
    const requirements = pick(task.requirement_ids,req.items,'text');
    const decisions = pick(task.decision_ids,spec.decisions,'choice');
    if (!requirements || !decisions || !requirements.length && !decisions.length) return null;
    const details = el('details', null, 'space-y-2 text-xs');
    details.append(el('summary','查看需求来源','cursor-pointer text-indigo-700'));
    details.append(text('仅表示关联，不是计划检查或通过证明。','wb-selftest-note'));
    const list = el('dl',null,'space-y-1');
    for (const [rows,label,key] of [[requirements,'需求','text'],[decisions,'已确认决策','choice']]) {
      for (const row of rows) {
        list.append(el('dt',label+' '+row.id,'font-semibold'),el('dd',row[key],'break-words'));
      }
    }
    details.append(list);
    return details;
  }

  function historicalNodeSources(plan, task) {
    const run = state.run, project = state.project?.id, binding = state.runPlan;
    const spec = plan?.spec_ref;
    if (!project || !/^[a-f0-9]{32}$/.test(project) || !run?.id ||
        !['completed','stopped'].includes(run.state) || run.project_id!==project ||
        state.viewedPlan || state.dirty || binding?.plan!==plan || binding.review_id && binding.review_id!==project ||
        run.plan_ref?.id!==plan.id || run.plan_ref.version!==plan.version ||
        !/^SPEC-[a-f0-9]{8}$/.test(spec?.id || '') ||
        !Number.isInteger(spec.version) || spec.version<1 ||
        !Array.isArray(task.requirement_ids) || !Array.isArray(task.decision_ids) ||
        !(task.requirement_ids.length || task.decision_ids.length) || !run.tasks?.[task.id]) return null;
    const details=el('details',null,'space-y-2 text-xs');
    details.append(el('summary','查看本次运行的需求来源','cursor-pointer text-indigo-700'));
    details.append(text('仅表示历史关联，不是验收检查或通过证明。','wb-selftest-note'));
    const status=text('');status.setAttribute('role','status');
    const list=el('dl',null,'space-y-1');
    details.append(status,list);
    const same=()=>details.isConnected && state.project?.id===project &&
      state.run?.id===run.id && state.run?.project_id===project &&
      state.run?.plan_ref?.id===plan.id && state.run?.plan_ref?.version===plan.version &&
      state.runPlan===binding &&
      (plan.tasks.find(item=>item.id===state.selectedTask) || plan.tasks[0])?.id===task.id &&
      !state.viewedPlan && !state.dirty;
    let requested=false;
    details.addEventListener('toggle',async()=>{
      if(!details.open || requested || !same())return;
      requested=true;
      status.textContent='正在读取本次运行关联的规格…';
      try {
        const path='/preview/projects/'+project+'/specifications/'+spec.id+'/versions/'+spec.version+'/handoff';
        const data=await get(path), historical=data?.specification, req=data?.requirement;
        if (!same()) return;
        if(historical?.id!==spec.id || historical.version!==spec.version || historical.status!=='confirmed')throw new Error();
        const pick=(ids,rows,key,pattern)=>{
          if(!Array.isArray(rows) || new Set(ids).size!==ids.length || ids.some(id=>!pattern.test(id)))return null;
          const matches=ids.map(id=>rows.filter(x=>x?.id===id));
          return matches.every(x=>x.length===1 && typeof x[0][key]==='string' && x[0][key].trim())
            ? matches.map(x=>x[0]) : null;
        };
        const decisions=pick(task.decision_ids,historical.decisions,'choice',/^DEC-[0-9]+$/);
        const requirements=req?.id && req.id===historical.requirement_ref?.id &&
          Number.isInteger(req.version) && req.version===historical.requirement_ref?.version
          ? pick(task.requirement_ids,req.items,'text',/^REQ-[0-9]+$/) : null;
        if(!decisions || !requirements)throw new Error();
        status.textContent='本次运行绑定规格 v'+spec.version+'，需求 v'+req.version+'。';
        for(const [rows,label,key] of [[requirements,'需求','text'],[decisions,'历史决策','choice']]){
          for(const row of rows)list.append(el('dt',label+' '+row.id,'font-semibold'),el('dd',row[key],'break-words'));
        }
      } catch {
        if(same()){
          status.textContent='未能核验本次运行的原始需求与决策；不会用当前版本替代。可收起后再展开重读。';
          requested=false;
        }
      }
    });
    return details;
  }

  function renderDetails(container) {
    const plan = state.runPlan?.plan || getPlan()?.plan;
    if (!plan) return;
    state.selectedTask ||= plan.tasks[0].id;
    const task = plan.tasks.find(task => task.id === state.selectedTask) || plan.tasks[0];
    const taskRun = state.run?.tasks[task.id];
    const canEdit=permission('workbench');
    const current = getPlan(), job = linkedJob(), ref = job?.confirmation;
    if (!state.run && !state.runPlan && !state.viewedPlan && current?.plan===plan &&
        current.review_id===state.project?.id && job?.status==='gate' && job.gate==='plan' &&
        ref?.gate==='plan' && ref.project_id===current.review_id &&
        ref.id===plan.id && ref.version===plan.version &&
        state.spec?.status==='confirmed' && state.spec.id===plan.spec_ref?.id &&
        state.spec.version===plan.spec_ref?.version && typeof task.completion_condition==='string' &&
        task.completion_condition.trim() && Array.isArray(task.outputs) && task.outputs.length>0 && task.outputs.every(output=>
          typeof output?.path==='string' && output.path.trim() &&
          Array.isArray(output.validation?.checks) && output.validation.checks.length===0)) {
      container.append(text('此节点的计划未列出结构化验收项；仍可查看文字验收条件。','wb-selftest-note'));
    }
    const sources = currentNodeSources(plan,task) || historicalNodeSources(plan,task);
    if (sources) container.append(sources);
    const panes = taskWorkspace(container,task,taskRun,state.run,state.project?.id);
    const box = panes.outputs;
    const technical = el('details', null, 'space-y-2 text-xs');
    technical.append(el('summary', '查看任务验收条件和计划文件', 'cursor-pointer text-indigo-700'));
    technical.append(text('验收条件 ' + task.completion_condition), text('计划改动的文件 ' + task.write_paths.join('、')));
    box.append(technical);
    if (!taskRun) {
      panes.chat.append(text('启动开发后，这里会显示节点对话、进度和修复记录。'));
      if (state.run === null && !state.runPlan) {
        panes.evidence.append(text('尚未开始运行，没有测试与执行记录。计划验收条件不是测试结果。','wb-selftest-note'));
        if (typeof task.completion_condition === 'string' && task.completion_condition.trim()) {
          const planned = action('查看本节点的计划验收条件',()=>panes.showPlanConditions(technical));
          planned.className = 'wb-link wb-selftest-link';
          panes.evidence.append(planned);
        }
      } else panes.evidence.append(text(selfTestSummary(taskRun).text,'wb-selftest-note'));
      return;
    }
    const context = {run:state.run,plan,projectId:state.project.id,historical:state.run.state==='stopped',
      editNode:()=>editTask(task.id),openTask:inspect};
    renderTaskConversation(panes.chat,task,taskRun,context);
    renderNodeEvidence(panes.evidence,taskRun,state.run,plan);
    // A focused selected tab is safe to refresh from below; disclosures, editors,
    // conversations and the rest of the workspace still use the normal deferral.
    const currentRun = state.run;
    const evidenceKey = (record,run) => JSON.stringify([run.state,record.state,record.blockers,record.attempts,
      record.artifacts,record.reused_from]);
    const snapshotKey = run => JSON.stringify([run.revision,run.latest_event_seq,run.state]);
    let examined = snapshotKey(currentRun);
    let painted = evidenceKey(taskRun,currentRun);
    readOnlyEvidenceRefresh.set(panes.evidenceTab,()=>{
      const nextRun = state.run;
      if (state.module!=='workbench' || state.selectedTask!==task.id || nextRun?.id!==currentRun.id ||
          state.project?.id!==context.projectId || nextRun.project_id!==currentRun.project_id ||
          nextRun.plan_ref.id!==currentRun.plan_ref.id ||
          nextRun.plan_ref.version!==currentRun.plan_ref.version || panes.evidence.hidden) return;
      const record = nextRun.tasks[task.id];
      if (!record) return;
      const snapshot = snapshotKey(nextRun);
      if (snapshot===examined) return;
      examined = snapshot;
      const key = evidenceKey(record,nextRun);
      if (key===painted) return;
      painted = key;
      panes.updateEvidenceHeader(record,nextRun);
      panes.evidence.replaceChildren();
      renderNodeEvidence(panes.evidence,record,nextRun,plan);
    });
    if (taskRun.reused_from) box.append(text('沿用 ' + taskRun.reused_from.from_run + ' 的已批准产物'));
    for (const blocker of taskRun.blockers || []) {
      panes.chat.prepend(text('正在等待 ' + blocker.ref_id + ' · ' + blocker.message, 'task-waiting'));
    }
    if (taskRun.artifacts.some(artifact=>artifact.status==='rejected')) {
      const history=el('div',null,'p-3 rounded-lg bg-red-50 text-red-800 space-y-2');
      history.append(el('strong','评审退回记录','text-sm')); box.append(history);
      const finding=state.run.findings?.find(item=>item.code==='TASK_FAILED' && item.ref_id===task.id);
      const affected=finding?.affected_task_ids?.filter(id=>id!==task.id) || [];
      if(affected.length) history.append(text('等待返工的下游：'+affected.join('、')));
      const endpoint='/api/v2/projects/'+state.project.id+'/runs/'+state.run.id+'/events';
      const loadReviews=async () => {
        let after=0;
        do {
          const data=await get(endpoint+'?limit=100&after='+after);
          if(!history.isConnected)return;
          for(const event of data.items || []) {
            if(event.task_id===task.id && event.type==='artifact.rejected')
              history.append(text('#'+event.seq+' · '+(event.payload?.note || '已退回修改')));
          }
          if(!data.has_more || data.next_after<=after)break;
          after=data.next_after;
        } while(history.isConnected);
      };
      loadReviews().catch(error=>{if(history.isConnected)history.append(text(error.message));});
    }
    if (taskRun.activity?.length) panes.chat.prepend(text(taskRun.activity.at(-1).label,'task-waiting'));
    if (taskRun.missing_input_ids.length) {
      const item = state.runQuestions.find(item => item.tasks.includes(task.id));
      if (item && state.run.state === 'active' && canEdit) renderQuestion(panes.chat, item);
      else panes.chat.append(text('当前输入尚未就绪，暂停向下派发。'));
    }
    const candidate=taskRun.artifacts.filter(artifact=>artifact.status==='draft');
    const expected=Object.fromEntries(candidate.map(artifact=>[artifact.output_id,artifact.version]));
    const revisions={};
    for(const artifact of taskRun.artifacts) {
      const entry=el('div',null,'p-3 border border-slate-200 rounded-lg space-y-2');
      const artifactStatus = {draft:'待审查', approved:'已批准', rejected:'已退回'};
      const title = artifact.kind === 'text' ? '文本产物' : '代码提交';
      entry.append(el('strong', title + ' · 第 ' + artifact.version + ' 版 · ' +
        (artifactStatus[artifact.status] || '状态待同步'), 'text-xs text-indigo-700'));
      const raw = el('details', null, 'space-y-2');
      raw.append(el('summary', '查看产物原文与技术细节', 'cursor-pointer text-indigo-700'));
      entry.append(raw);
      if(artifact.kind==='text') {
        const key=state.run.id+':'+artifact.id+':'+artifact.version;
        const original=state.edits.has(key)?state.edits.get(key):artifact.content;
        const input=field(raw,'产物正文 '+artifact.output_id,original,value=>{
          state.edits.set(key,value);revisions[artifact.output_id]={content:value};
        },true);
        input.rows=6; input.readOnly=artifact.status!=='draft' || !canEdit;
        if(state.edits.has(key))revisions[artifact.output_id]={content:original};
      } else {
        raw.append(el('code',artifact.commit_sha || '','mono block text-xs break-all'));
        const attempt = taskRun.attempts.find(row=>row.id===artifact.attempt_id) || taskRun.attempts.at(-1);
        if (attempt?.checkout_commit && state.target?.repo) {
          raw.append(text('目标仓库：'+state.target.repo),
            text('任务分支：attempt/'+state.run.id+'/'+attempt.id));
        } else if (!attempt?.checkout_commit) entry.append(text('模拟提交，不对应本地源码。'));
        raw.append(text('改动文件 '+artifact.changed_paths.join(', ')));
        if(canEdit && artifact.status==='draft' && (state.target?.repo || state.config?.real_available)) {
          field(raw,'人工修订提交 '+artifact.output_id,artifact.commit_sha,value=>{
            revisions[artifact.output_id]={commit_sha:value.trim()};
          });
        }
      }
      box.append(entry);
    }
    if(candidate.length && state.run.state === 'active' && canEdit) {
      const isVerification = task.phase === 'verification';
      const noteKey = 'review-note:'+state.project.id+':'+state.run.id+':'+task.id;
      let note = state.edits.get(noteKey) || '';
      field(box,isVerification?'审核备注（必填：实际验证步骤和结果）':'审核备注',note,value=>{
        note=value; state.edits.set(noteKey,value);
      });
      if (state.error) {
        const feedback = text(state.error,'text-sm p-3 rounded-lg bg-red-50 text-red-700');
        feedback.setAttribute('role','alert');
        box.append(feedback);
      }
      const submitReview = decision => operate(async()=>{
        if (isVerification && decision !== 'reject' && !note.trim()) {
          throw new Error('请记录实际验证的步骤和结果，再批准验收。');
        }
        await runAction('review',{task_id:task.id,decision,expected_versions:expected,note,
          ...(decision==='revise'?{revisions}:{})});
        state.edits.delete(noteKey);
      });
      box.append(line(
        action('批准产物',()=>submitReview('approve'),true),
        action('保存修改并批准',()=>submitReview('revise')),
        action('退回修改',()=>submitReview('reject'))
      ));
    }
    if(task.phase==='verification' && linkedJob()?.gate==='verification' && state.run.state==='active' && canEdit &&
       ['review','failed'].includes(taskRun.state)) {
      const ancestors=new Set();
      const byId=new Map(plan.tasks.map(item=>[item.id,item]));
      const visit=id=>{
        for(const before of byId.get(id)?.depends_on || []){
          if(ancestors.has(before))continue;
          ancestors.add(before); visit(before);
        }
      };
      visit(task.id);
      const targets=plan.tasks.filter(item=>ancestors.has(item.id) && state.run.tasks[item.id]?.state==='done');
      if (targets.length) {
        const rework=el('div',null,'p-3 border border-rose-200 rounded-lg space-y-2');
        rework.append(el('strong','按验收问题退回责任任务','text-sm'));
        const target=el('select',null,inputClass);
        target.setAttribute('aria-label','返工目标');
        for(const item of targets){
          const option=el('option',item.id+' · '+item.title); option.value=item.id; target.append(option);
        }
        rework.append(target);
        let evidence='';
        field(rework,'失败步骤、实际结果与修改要求','',value=>{evidence=value;},true);
        rework.append(action('退回到选中的任务',()=>{
          if(!evidence.trim()){toast('请填写验收证据和修改要求。');return;}
          operate(async()=>{
            await runAction('verification-return',{task_id:task.id,target_task_id:target.value,note:evidence});
            inspect(target.value);
          });
        }));
        box.append(rework);
      }
    }
  }
  const taskDisplayStatus = {
    done:'completed', review:'in_progress', failed:'failed', running:'running',
    ready:'ready', waiting:'pending', blocked:'blocked', input_required:'input_required',
  };

  function reviewFlow() {
    const job = linkedJob();
    const run = state.run;
    const idle = message => ({message});
    const action = (code, label) => ({label, key:JSON.stringify([
      state.project?.id, job?.id, run?.id, job?.status, job?.gate, run?.state, code
    ])});
    if (job?.status === 'completed')
      return idle(job.summary?.mode === 'mock'
        ? '模拟流程已完成，可以查看模拟审查记录。' : '流程已完成，可以查看审查记录。');
    if (job?.status === 'cancelled' || (!job && run?.state === 'stopped'))
      return idle('流程已停止，可以查看已有审查记录。');
    if (state.pending || job?.status === 'pausing') return idle('正在处理流程操作。');
    if (job) {
      if (job.project_id !== state.project?.id || (job.run_id && job.run_id !== run?.id))
        return idle('正在同步当前流程，暂不能操作。');
      const command = jobCommand(job);
      const labels = {decide:'处理待决定议题', answer:'回答方案问题', pause:'暂停流程',
        'configure-model':'配置模型 API', retry:'从当前步骤重试', continue:job.gate === 'spec' ? '继续确认方案' : '继续当前流程'};
      return command && Object.hasOwn(labels,command) ? action(command,labels[command])
        : idle('当前流程没有可用的操作。');
    }
    if (run?.state === 'completed') return idle('运行已完成，可以查看审查记录。');
    if (run?.state !== 'active') return idle('没有可操作的运行。');
    if (run.mode === 'auto' && run.dispatch === 'active') return action('pause','暂停派发');
    if (run.mode === 'auto' && run.dispatch === 'paused') return action('resume','恢复派发');
    if (run.mode === 'manual') return idle(run.dispatch === 'paused'
      ? '手动派发已暂停。' : '手动派发模式。');
    return idle('当前运行没有可用的操作。');
  }

  // Structural approval and execution evidence are independent. A startup/syntax check
  // does not establish behavior, and a task test does not verify all requirements.
  function selfTestSummary(taskRun, attempt = taskRun?.attempts?.at(-1)) {
    const {state, detail} = nodeSelfTest(taskRun,attempt);
    const scope = Number.isInteger(attempt?.number)
      ? '第 ' + attempt.number + ' 次执行 · 行为自测'
      : '本次运行 · 行为自测';
    return {state,text:scope + '：' + SELFTEST_STATUS[state] + '。' + detail};
  }

  function reviewDashboard() {
    const plan = (state.runPlan || getPlan())?.plan;
    const run = state.run;
    const job = steward?.current();
    const simulated = !!(run && job?.project_id === run.project_id && job?.run_id === run.id &&
      job.summary?.mode === 'mock');
    const tasks = (plan?.tasks || []).map(task => {
      const record = run?.tasks[task.id];
      const artifacts = record?.artifacts || [];
      const latest = new Map();
      for (const artifact of artifacts) {
        const previous = latest.get(artifact.output_id);
        if (!previous || artifact.version >= previous.version) latest.set(artifact.output_id, artifact);
      }
      const checks = [...latest.values()].map(artifact => ({name:artifact.output_id,
        detail:({approved:'产物已放行', rejected:'产物已退回', draft:'产物等待审查'})[artifact.status] || '等待更新',
        status:({approved:'passed', rejected:'failed'})[artifact.status] || 'pending'}));
      const findings = (run?.findings || []).filter(finding => finding.ref_id === task.id ||
        finding.affected_task_ids?.includes(task.id)).map(finding => ({
        id:finding.code, line:finding.ref_id || task.id, text:finding.summary,
        severity:finding.severity === 'error' ? 'blocker' : 'warning', resolved:false,
      }));
      const texts = artifacts.filter(artifact => artifact.kind === 'text' && typeof artifact.content === 'string');
      const current = texts.at(-1);
      const previous = current && texts.filter(artifact => artifact.output_id === current.output_id).at(-2);
      const commit = artifacts.filter(artifact => artifact.commit_sha).at(-1)?.commit_sha;
      const history = artifacts.filter(artifact => ['approved','rejected'].includes(artifact.status)).map(artifact => ({
        round:artifact.version, action:artifact.status === 'approved' ? '产物审查放行' : '产物退回',
        agent:'执行记录', commit:artifact.commit_sha || '—', time:'', note:artifact.output_id,
      })).reverse();
      // A completed task is not itself an approval record.
      const verdict = checks.some(check => check.status === 'failed') || record?.state === 'failed'
        ? 'needs_fix' : record?.state !== 'done' ? 'pending'
        : checks.length > 0 && checks.every(check => check.status === 'passed') ? 'recorded'
        : 'not_recorded';
      return {id:task.id, name:task.title, owner:task.role, deps:task.depends_on,
        spec:[...task.requirement_ids, ...task.decision_ids].join(' · '),
        status:taskDisplayStatus[record?.state] || 'planned',
        isReviewNode:task.review_required || ['review','verification'].includes(task.phase) || record?.state === 'review' || !!commit || checks.some(check => check.status === 'failed'),
        review:{reviewerAgent:task.role, checks, findings, history,
          verdict, behaviorEvidence:simulated || !record ? null : selfTestSummary(record),
          round:record?.attempts.length || 0, commitSha:commit || '—',
          excerptRange:current?.output_id || '暂无文本差异', origCode:previous?.content,
          fixedCode:previous ? current.content : undefined,
          patchOutputs:[...new Set(artifacts.filter(artifact => artifact.commit_sha).map(artifact => artifact.output_id))],
          loadPatch:commit && state.project && run ? (output, against) => get('/workspace/projects/' +
            encodeURIComponent(state.project.id) + '/runs/' + encodeURIComponent(run.id) +
            '/tasks/' + encodeURIComponent(task.id) + '/patch?' + new URLSearchParams({output, against})) : null}};
    });
    const flow = reviewFlow();
    const stepScope = () => JSON.stringify([state.project?.id, linkedJob()?.id, state.run?.id]);
    const expectedStepScope = stepScope();
    const stepAllowed = canStep() && !['completed','cancelled','pausing'].includes(linkedJob()?.status);
    return {tasks, simulated, canStep:stepAllowed, flow:{...flow, activate:()=>{
      if (flow.key && reviewFlow().key === flow.key) return toggleLoop();
      toast('流程状态已变化，请使用当前显示的操作。');
    }}, advance:()=>{
      if (stepAllowed && stepScope() === expectedStepScope &&
          !['completed','cancelled','pausing'].includes(linkedJob()?.status)) return step();
    }};
  }

  function renderTab(tab, selection) {
    if (selection && (state.runPlan || getPlan())?.plan.tasks.some(t=>t.id===selection)) state.selectedTask = selection;
    if(tab==='graph')return false;
    const panels = {details:'#panel-details', monitor:'#panel-monitor',
      activity:'#panel-activity'};
    if (!panels[tab]) return false;
    const container = q(panels[tab]);
    container.replaceChildren();
    const wrap=el('div',null,'p-5 space-y-4 max-w-5xl mx-auto'); container.append(wrap);
    if (tab === 'details') renderDetails(wrap);
    else if(tab==='monitor') {
      const snapshot=state.runPlan || getPlan();
      if(snapshot?.schedule)wrap.append(renderGantt(snapshot.plan,snapshot.schedule,state.run,inspect));
      const summary=card('开发运行');
      summary.append(text(runStatus().title));
      if(state.run)for(const task of Object.values(state.run.tasks)) summary.append(action(task.task_id+' · '+(taskLabels[task.state] || task.state),()=>inspect(task.task_id)));
      wrap.append(summary);
    } else {
      const events=card('运行记录'); wrap.append(events);
      if (!window.workbenchContent) return false;
      const plan = (state.runPlan || getPlan())?.plan;
      const run = state.run;
      const projectId = state.project?.id;
      window.workbenchContent.renderJournal({
        parent:events, get, run, projectId,
        describe:items => describeEvents(items,plan,run),
        taskIds:new Set((plan?.tasks || []).map(task => task.id)), inspect,
        attemptLink:event => activityAttemptControl(event,projectId,run,plan),
      });
    }
    return true;
  }
  function renderSidebar(module) {
    sidebarBody.replaceChildren(el('strong','当前进度','text-xs text-indigo-700'), statusBar, line(targetButton, helpButton));
    q('#steward-case-label').textContent=state.project?.requirement.id || '新建需求';
    q('#steward-parallel-label').textContent='并发上限 '+(getPlan()?.plan.max_parallel || 2);
    if(state.error)sidebarBody.append(text(state.error,'text-xs p-3 rounded-lg bg-red-50 text-red-700'));
    if(state.pending)sidebarBody.append(text('正在处理…'));
    if(linkedJob() && stageBounds[module]) {
      sidebarBody.append(...stageActions(module));
      if(module==='workbench' && state.run){
        sidebarBody.append(text(runStatus().title));
        if(state.run.mode==='manual' && state.run.state==='active'){
          const paused=state.run.dispatch==='paused';
          const step=action('单步派发',()=>operate(()=>runAction('advance',{single:true})),true);
          step.disabled=!!state.pending || paused || !Object.values(state.run.tasks).some(task=>task.state==='ready');
          sidebarBody.append(line(step,action(paused?'恢复单步派发':'暂停派发',
            ()=>operate(()=>runAction(paused?'resume':'pause')))));
        }
        const review=Object.values(state.run.tasks).find(task=>task.state==='review');
        if(review)sidebarBody.append(action('查看待审核产物 '+review.task_id,()=>inspect(review.task_id)));
      }
      return;
    }
    if (['intake-race', 'review-synthesis'].includes(module)) return;
    {
      sidebarBody.append(el('h3','编排与执行主理','text-sm font-bold'));
      const displayed = state.runPlan || getPlan();
      if(displayed)sidebarBody.append(text('计划 v'+displayed.plan.version+' · '+displayed.plan.tasks.length+' 项任务 · '+
        (displayed.plan.base_commit?'真实代码执行':'模拟执行')));
      if(state.target?.path)sidebarBody.append(text('保存位置：'+state.target.path), action('查看或导出产物',showTarget));
      if(state.run) {
        sidebarBody.append(text(runStatus().title));
        const advance=action('推进一轮派发',()=>operate(()=>runAction('advance')),true);
        advance.disabled=state.pending || state.run.state!=='active' || state.run.mode!=='manual' || state.run.dispatch!=='active';
        const pause=action(state.run.dispatch==='active'?'暂停后续派发':'继续派发',
          ()=>operate(()=>runAction(state.run.dispatch==='active'?'pause':'resume')));
        pause.disabled=state.pending || state.run.state!=='active'; sidebarBody.append(line(advance,pause));
        const stop = action('结束本次运行', () => {
          if (confirm('结束本次运行并保留已生成的产物？之后可以启动新一轮。')) operate(()=>runAction('stop'));
        });
        stop.disabled = state.pending || state.run.state !== 'active'
          || Object.values(state.run.tasks).some(task=>task.state==='running');
        sidebarBody.append(stop);
        if (state.run.state === 'active') {
          if (state.runQuestions.some(item => item.default)) {
            sidebarBody.append(action('主理人处理常规卡点', ()=>operate(()=>runAction('steward-defaults')), true));
          }
          const first = state.runQuestions.find(item=>!item.default) || state.runQuestions[0];
          if (first) {
            const pane = card('只需先处理这一项');
            renderQuestion(pane, first, true); sidebarBody.append(pane);
            if(state.runQuestions.length>1) sidebarBody.append(text('另有 '+(state.runQuestions.length-1)+' 项，回答后依次显示。'));
          }
          const failed = Object.values(state.run.tasks).find(task=>task.state==='failed');
          if (failed) sidebarBody.append(text(errorMessage(failed.attempts.at(-1)?.error)),action('查看失败任务 '+failed.task_id,()=>inspect(failed.task_id)));
        }
        const review=Object.values(state.run.tasks).find(task=>task.state==='review');
        if(review && state.run.state === 'active')sidebarBody.append(action('审阅并放行 '+review.task_id,()=>inspect(review.task_id),true));
        if(state.run.state==='completed')sidebarBody.append(action('记录本次经验',()=>open('exp-memory')));
      } else sidebarBody.append(text('核对需求覆盖、任务边界与待决问题，再保存和启动开发。'));
    }
  }
  let profiles;
  function loadProfiles(force = false) {
    const id = state.project?.id;
    const previous = profiles?.id === id ? profiles : null;
    if (previous && (!force || previous.pending)) return;
    const view = profiles = previous || {id, agents: [], pending: !!id};
    if (!id) return;
    view.pending = true;
    get(projectURL('/profiles')).then(data => { view.agents = data.items; view.error = null; })
      .catch(error => { view.error = error.message; })
      .finally(() => {
        view.pending = false;
        if (profiles === view && state.module === 'agents-profile') refresh();
      });
  }

  async function saveProfile(body) {
    const view = profiles;
    if (!view?.id) throw new Error('请先选择项目。');
    const saved = await write(projectURL('/profiles'), body);
    if (profiles !== view) return;
    if (!body.id) view.agents.push(saved);
    else Object.assign(view.agents.find(agent => agent.id === body.id), saved);
    if (body.field === 'task_role') loadProfiles(true);
  }

  let memory;
  const evidenceLabels = {pending:'待验证', simulated:'模拟验证', walkthrough:'方案走查', pilot:'单测验证', production:'真实代码执行'};
  function applyMemory(view, data) {
    view.baseline = data.baseline;
    view.observations = data.observations || [];
    view.cards = data.items.map(record => {
      const body = record.body;
      return {id:record.id, version:record.version, domain:body.domain, phenomenon:body.problem || '',
        trigger:body.trigger, action:body.correction, counterExample:body.counter_example || '',
        aliases:(body.tags || []).join('、'), cause:body.cause || '', verification:body.pass_condition,
        evidence:body.evidence || '', pubStatus:record.visibility === 'published' ? '已发布' : '草稿',
        evidStatus:evidenceLabels[body.evidence_state] || '待验证', readOnly:record.project !== view.id,
        managed:body.origin === 'runtime_memory' && record.id.startsWith('EXP-AUTO-'), recoveries:body.recoveries || 0,
        inBaseline:data.baseline?.some(ref => ref.id === record.id && ref.version === record.version)};
    });
  }

  function loadMemory(force = false) {
    const id = state.project?.id;
    const previous = memory?.id === id ? memory : null;
    if (previous && (!force || previous.pending)) return;
    const view = memory = previous || {id, cards:[], pending:!!id};
    if (!id) return;
    view.pending = true;
    get(projectURL('/memory')).then(data => {
      const edits = new Map(view.cards.filter(card => !card.readOnly).map(card => [card.id, card]));
      applyMemory(view, data);
      view.cards = view.cards.map(card => {
        const edited = edits.get(card.id);
        return edited?.version === card.version ? {...edited, inBaseline:card.inBaseline} : card;
      });
      view.cards.unshift(...[...edits.values()].filter(card => card.local));
      view.error = null;
    })
      .catch(error => { view.error = error.message; })
      .finally(() => {
        view.pending = false;
        if (memory === view && state.module === 'exp-memory') refresh();
      });
  }

  async function updateMemory(cards) {
    const view = memory;
    if (!view?.id || view.pending) throw new Error('请先选择项目并等待读取完成。');
    const url = projectURL('/memory');
    const toPublish = cards && cards.map(card => ({
      ref:card.local ? null : {id:card.id, version:card.version},
      content:{domain:card.domain, problem:card.phenomenon, trigger:card.trigger,
        correction:card.action, counter_example:card.counterExample, tags:split(card.aliases),
        cause:card.cause, pass_condition:card.verification, evidence:card.evidence,
        evidence_state:Object.keys(evidenceLabels).find(level => evidenceLabels[level] === card.evidStatus)},
    }));
    view.pending = true;
    try {
      await write(url + (toPublish ? '/publish-cards' : '/baseline'), toPublish ? {cards:toPublish} : {});
      const untouched = view.cards.filter(card => !cards?.includes(card));
      const edits = new Map(untouched.filter(card => !card.local).map(card => [card.id, card]));
      applyMemory(view, await get(url));
      view.cards = view.cards.map(card => {
        const edited = edits.get(card.id);
        return edited?.version === card.version ? {...edited, inBaseline:card.inBaseline} : card;
      });
      view.cards.unshift(...untouched.filter(card => card.local));
    } finally {
      view.pending = false;
    }
  }

  let modelConnectionRevision = 0;
  let modelSettingsWritePending = false;
  function routingScope(settings = state.config) {
    if (settings?.discussion_mode !== 'model' || settings.execution_backend !== 'api' ||
        !settings.base_url || !settings.discussion_model) return null;
    return JSON.stringify([modelConnectionRevision, settings.base_url, settings.discussion_model,
      settings.key_set, settings.low_cost_model, settings.high_capability_model]);
  }

  function renderModelSettings(wrap, reread = null) {
    const settings = state.config;
    if(settings?.execution_backend==='codex'){
      wrap.append(action('Codex CLI · 打开执行器配置',()=>document.getElementById('cli-settings').click()));
      return;
    }
    if(settings && (steward?.current()?.execution_backend || settings.execution_backend)==='codebuddy'){
      const box=card('CodeBuddy CLI · 模型与思考深度');
      const model=el('select',null,inputClass), effort=el('select',null,inputClass);
      const fields=el('div',null,'grid grid-cols-1 sm:grid-cols-2 gap-3');
      for(const [label,input] of [['模型',model],['思考深度',effort]]){
        input.setAttribute('aria-label',label);
        const field=el('label',null,'block space-y-1 text-xs font-semibold text-slate-700');
        field.append(el('span',label),input); fields.append(field);
      }
      const detail=text(''), controls=el('div',null,'flex flex-wrap gap-2');
      const names={minimal:'最低',low:'低',medium:'中',high:'高',xhigh:'极高',max:'最高'};
      let models=[], ready=false;
      const status=text('');
      status.setAttribute('role','status');
      function levels(value=''){
        const current=models.find(m=>m.id===model.value);
        effort.replaceChildren(new Option('跟随模型默认值',''));
        for(const id of current?.levels || [])effort.add(new Option(names[id]+' · '+id,id));
        effort.value=current?.levels.includes(value)?value:'';
        effort.disabled=!current?.levels.length;
        detail.textContent=current ? [current.id,current.cost,current.tokens && '输入上限 '+Number(current.tokens).toLocaleString()+' tokens'].filter(Boolean).join('  ·  ') :
          '由本机 CLI 选择模型和思考深度。';
      }
      function lock(busy){
        reload.disabled=busy;
        test.disabled=save.disabled=model.disabled=busy||!ready;
        effort.disabled=busy||!ready||effort.options.length<2;
      }
      async function load(refresh){
        lock(true); status.textContent='正在读取本机账号可用模型…';
        try{
          const data=await post('/workspace/model-settings',{action:'catalog',refresh});
          models=data.models;
          model.replaceChildren(new Option('跟随 CLI'+(data.default?' · '+data.default:''),''));
          for(const m of models)model.add(new Option(m.name+' · '+m.id,m.id));
          const [id,depth]=data.selection;
          model.value=models.some(m=>m.id===id)?id:'';
          levels(depth); ready=true;
          status.textContent=id!==model.value||depth!==effort.value?'原配置不可用，请重新选择并保存。':'共 '+models.length+' 个模型，档位随模型变化。';
        }catch(error){status.textContent=error.message;}
        finally{lock(false);}
      }
      model.onchange=()=>{levels();status.textContent='更改尚未保存。';};
      effort.onchange=()=>{status.textContent='更改尚未保存。';};
      async function apply(kind){
        lock(true);
        status.textContent=kind==='test'?'正在测试所选模型…':'正在保存…';
        try{
          const result=await post('/workspace/model-settings',{action:kind,model:model.value,effort:effort.value});
          if(kind==='test')status.textContent=result.ok?'连接成功，已收到模型回复。测试不会保存设置。':'未收到预期回复。';
          else{
            state.config.cli_selection=[result.model,result.effort];
            status.textContent='已保存，后续模型调用将使用新设置。';
            if(state.module==='model-router')refresh();
          }
        }catch(error){status.textContent=error.message;}
        finally{lock(false);}
      }
      const reload=action('刷新列表',()=>load(true));
      const test=action('测试本机 CodeBuddy',()=>apply('test'));
      const save=action('保存配置',()=>apply('save'),true);
      controls.append(reload,test,save);
      box.append(text('适用于当前工作台的主理人、评审与开发。连接测试会调用所选模型。'),fields,detail,controls,status);
      wrap.append(box);
      load(false);
      return;
    }
    const box = card('模型 API 配置');
    box.append(text('接入兼容 OpenAI Chat Completions 的服务。赛马与评审使用指定模型，开发执行按角色选择高低配模型。'));
    if (!settings) {
      const status=text(configUnreadable?'无法读取执行配置。尚不能确认模型是否已配置。':'正在读取模型设置。');
      status.setAttribute('role','status');
      box.append(status);
      if(reread) {
        const retry=action('重新读取配置',async()=>{
          if(retry.getAttribute('aria-disabled')==='true')return;
          retry.setAttribute('aria-disabled','true');
          status.textContent='正在重新读取配置…';
          try { await reread(retry); }
          catch {
            if(status.isConnected)status.textContent='无法读取执行配置。尚不能确认模型是否已配置。';
          } finally { retry.removeAttribute('aria-disabled'); }
        });
        box.append(retry);
      }
      wrap.append(box);
      return;
    }
    const base = field(box, 'API 基础地址', settings.base_url);
    base.type = 'url';
    base.placeholder = 'https://api.openai.com/v1';
    const discussion = field(box, '赛马与评审模型', settings.discussion_model);
    discussion.placeholder = '填写服务商提供的模型 ID';
    const key = field(box, 'API Key', '');
    key.type = 'password';
    key.autocomplete = 'off';
    key.placeholder = settings.key_set ? '同一地址留空可沿用当前密钥' : '本地服务无需密钥时可留空';
    const workerModels = el('div', null, 'grid grid-cols-1 sm:grid-cols-2 gap-3');
    const low = field(workerModels, '低成本执行模型', settings.low_cost_model);
    const high = field(workerModels, '高能力执行模型', settings.high_capability_model);
    box.append(workerModels);
    if (settings.saved_settings_unavailable) box.append(text('当前进程无法读取已保存的模型设置。请重新填写并保存 API Key。'));
    box.append(text('保存后，下次打开同一工作台会自动载入地址、密钥和三个模型。选择「恢复启动配置」会清除这份保存记录。'));
    const activeJob = steward?.current();
    const realNotStarted = activeJob?.settings?.mode==='real' && !activeJob.run_id &&
      settings.discussion_mode==='mock';
    box.append(text(realNotStarted ? '已选择真实开发。尚未配置模型 API，本轮未开工，也没有转为模拟。' :
      settings.real_available || (settings.discussion_mode==='model' && state.target?.repo)
        ? '已配置目标 Git 仓库。绑定仓库基线的计划可运行开发执行模型。'
        : '开发执行尚未启用真实模型。启用真实代码执行需配置模型 API、目标 Git 仓库和执行模式。'));
    const status = text('');
    status.setAttribute('role', 'status');
    const submit = async name => {
      const writesSettings = name !== 'test';
      if (writesSettings && modelSettingsWritePending) {
        status.textContent = '正在保存模型设置，请稍后重试。';
        return;
      }
      if (writesSettings) {
        modelSettingsWritePending = true;
        if (state.module === 'model-router') refresh();
      }
      const current = {action: name, base_url: base.value, discussion_model: discussion.value,
        api_key: key.value, low_cost_model: low.value, high_capability_model: high.value};
      const controls = [base, discussion, key, low, high, test, save, restore];
      controls.forEach(control => { control.disabled = true; });
      status.textContent = name === 'test' ? '正在发送连接测试…' : '正在应用模型设置…';
      try {
        const result = await post('/workspace/model-settings', name === 'restore' ? {action: name} : current);
        if (name === 'test') {
          status.textContent = '赛马与评审模型连接测试通过。';
        } else {
          modelConnectionRevision++;
          Object.assign(state.config, result);
          key.value = '';
          showModelMode();
          updateWorkflowControls();
          status.textContent = name === 'restore' ? '已恢复启动配置。' : '模型设置已保存。';
          toast(status.textContent);
        }
      } catch (error) {
        status.textContent = (name === 'test' ? '连接测试失败 · ' : name === 'save' ? '保存失败 · ' : '') + error.message;
      } finally {
        controls.forEach(control => { control.disabled = false; });
        if (writesSettings) {
          modelSettingsWritePending = false;
          if (state.module === 'model-router' || state.module === 'code-review') refresh();
        }
      }
    };
    const test = action('测试赛马与评审连接', () => submit('test'));
    const save = action('保存模型设置', () => submit('save'), true);
    const restore = action('恢复启动配置', () => submit('restore'));
    box.append(line(save, test, restore), status);
    wrap.append(box);
  }

  const taskLabels = {done:'已完成', running:'正在执行', waiting:'等前置任务', ready:'等派发',
    input_required:'等确认', blocked:'被上游阻塞', failed:'失败', review:'等审阅'};
  const eventLabels = {'run.started':'已启动', 'run.paused':'已暂停派发', 'run.resumed':'已恢复派发',
    'run.stopped':'已结束本次运行', 'run.completed':'已完成',
    'task.dispatched':'开始执行', 'task.reused':'沿用已批准产物', 'task.failed':'执行失败', 'task.retry_requested':'已请求重试',
    'artifact.submitted':'生成产物', 'artifact.approved':'产物通过', 'artifact.rejected':'产物退回',
    'task.input_supplied':'已记录决定', 'task.input_required':'等待业务决定'};

  function errorMessage(error) {
    if (!error) return '任务失败，打开详情查看并重试。';
    return window.readTaskFailure(error).message || '任务失败';
  }

  function showModelSettings() {
    if (modelSettingsWritePending) { toast('正在保存模型设置，请稍后再打开。'); return; }
    const backend=steward?.current()?.execution_backend || state.config?.execution_backend;
    const {body, close} = dialog(['codex','codebuddy'].includes(backend)?'本机执行器':'模型 API 配置');
    const content=el('div');
    let paintedRequest=null;
    async function reread(retry, inFlight=null) {
      const priorError=configReadError;
      const request=inFlight || updateProjects();
      await request;
      if(priorError && state.error===priorError)state.error='';
      if(!inFlight)refresh();
      if(paintedRequest===request || !content.isConnected || !content.closest('dialog')?.open)return;
      paintedRequest=request;
      if(!retry)retry=content.querySelector('[aria-disabled=true]');
      const keepFocus=document.activeElement===retry;
      content.replaceChildren();
      renderModelSettings(content,reread);
      if(keepFocus)close.focus({preventScroll:true});
    }
    renderModelSettings(content,reread);
    body.append(content,close);
    if(!state.config && configRead)void reread(null,configRead).catch(()=>{});
  }

  function elapsed(seconds) {
    const n = Math.max(0, Math.floor(seconds || 0));
    return n < 60 ? n+' 秒' : Math.floor(n/60)+' 分 '+n%60+' 秒';
  }

  function pausedTaskRepair() {
    const {run, project, runPlan, runSync} = state;
    const job = linkedJob();
    const recovery = job?.execution_recovery;
    if (state.viewedPlan || runSync.snapshot || !project?.id || !run?.id || !job?.id ||
        state.syncedJob !== jobKey(job) ||
        job.project_id !== project.id || run.project_id !== project.id ||
        job.run_id !== run.id || recovery?.run_id !== run.id ||
        job.status !== 'failed' || job.stage !== 'develop' ||
        run.state !== 'active' || run.dispatch !== 'paused' ||
        recovery.kind !== 'task_repair' || !Array.isArray(recovery.task_ids) ||
        Object.values(run.tasks).some(task => task.state === 'running')) return null;
    const taskId = recovery.task_ids.find(id => typeof id === 'string' &&
      Object.hasOwn(run.tasks,id) && run.tasks[id]?.state === 'failed' &&
      runPlan?.plan.tasks.some(task => task.id === id));
    return taskId ? {taskId, projectId:project.id, runId:run.id, jobId:job.id} : null;
  }

  function runStatus() {
    const run = state.run;
    if (!run) return {title:getPlan()?'任务计划已保存 · 尚未启动开发':'尚未启动开发', detail:''};
    const tasks = Object.values(run.tasks);
    const count = key => tasks.filter(task => task.state === key).length;
    const running = tasks.filter(task => task.state==='running');
    const totals = ' · '+count('done')+'/'+tasks.length+' 项完成';
    if(run.state==='stopped') return {title:run.id+' · 已结束'+totals,detail:'已生成的产物仍可查看和导出。'};
    if(run.state==='completed') return {title:run.id+' · 已完成'+totals,detail:'可以导出交付记录。'};
    if (running.length) {
      const task = running[0], activity = task.activity?.at(-1);
      const started = Date.parse(task.attempts.at(-1)?.started_at || '');
      const duration = Number.isFinite(started) ? ' · 当前任务已用 '+elapsed((Date.now()-started)/1000) : '';
      const left = (state.runPlan?.schedule || []).filter(row =>
        run.tasks[row.task_id]?.state!=='done' && Number.isFinite(row.early_start_seconds) && Number.isFinite(row.early_finish_seconds));
      const estimate = left.length
        ? ' · 计划剩余约 '+elapsed(Math.max(...left.map(row=>row.early_finish_seconds))-Math.min(...left.map(row=>row.early_start_seconds)))
        : '';
      return {title:run.id+' · '+(run.dispatch==='paused'?'暂停派发，'+running.length+' 项正在收尾':running.length+' 项正在执行')+totals,
        detail:task.task_id+' · '+(activity?.label || 'Worker 处理中')+duration+estimate+'。实际时间受模型和审核影响。',
        steps:task.activity || []};
    }
    const repair = pausedTaskRepair();
    if (repair) return {title:run.id+' · '+repair.taskId+' 执行失败，派发已暂停'+totals,
      detail:'先查看失败任务的检查记录，再决定如何修复。'};
    if(run.dispatch==='paused') return {title:run.id+' · 已暂停，当前没有任务在跑'+totals,
      detail:'继续派发后才会推进。还在等确认的事项不会自动放行。'};
    if(count('failed')) return {title:run.id+' · '+count('failed')+' 项失败，当前没有任务在跑'+totals,
      detail:errorMessage(tasks.find(t=>t.state==='failed').attempts.at(-1)?.error)};
    if(count('ready')) return {title:run.id+' · '+count('ready')+' 项待派发'+totals,
      detail:run.mode==='manual'?'点击右侧「推进一轮派发」。':'主理人会自动派发已满足前置条件的任务。'};
    if(count('input_required')) return {title:run.id+' · 等待业务确认，当前没有任务在跑'+totals,
      detail:'先看右侧问题。等待确认期间无法预计完成时间。'};
    if(count('review')) return {title:run.id+' · '+count('review')+' 项待审核，当前没有任务在跑'+totals,
      detail:'核对右侧产物后放行。等待审核期间无法预计完成时间。'};
    return {title:run.id+' · 等待前置条件'+totals,detail:'当前没有任务在跑。查看依赖图找阻塞点。'};
  }

  const statusTitle = el('strong', '', 'text-slate-900');
  statusTitle.setAttribute('role','status');
  const statusDetail = text('');
  const statusHistory = el('details', null, 'text-slate-600');
  statusHistory.append(el('summary','最近步骤与事件','cursor-pointer'));
  const statusSteps = el('ul',null,'ml-4 list-disc text-slate-600');
  statusHistory.append(statusSteps);
  statusBar.append(statusTitle,statusDetail,statusHistory);
  let lastRows = '';
  versionPicker.onchange = () => {
    const value = versionPicker.value;
    if (!value) { state.viewedPlan = null; refresh(); return; }
    const [id, version] = value.split(':');
    if (!state.project) return;
    const project = state.project.id;
    operate(async () => {
      const view = await get('/api/v2/projects/' + project + '/plans/' + id + '/versions/' + version);
      if (state.project?.id !== project) return;
      state.viewedPlan = view;
      showPlanVersion();
    });
  };

  const planOrigin = el('section', null, 'shrink-0 px-3 py-2 bg-slate-50 border-b border-slate-200 text-xs text-slate-800');
  planOrigin.setAttribute('aria-label','计划与方案的版本归属');
  planOrigin.hidden = true;
  Object.assign(planOrigin.style,{width:'100%',maxWidth:'100%',minWidth:'0',boxSizing:'border-box',whiteSpace:'normal',overflowWrap:'anywhere'});
  const planOriginText = el('p', '', 'break-words');
  planOriginText.setAttribute('role','status');
  Object.assign(planOriginText.style,{whiteSpace:'normal',overflowWrap:'anywhere'});
  planOriginText.tabIndex = -1;
  const currentPlanView = action('查看基于当前方案的计划', () => {
    const latest = getPlan(), spec = state.spec, projectId = state.project?.id;
    if(!projectId || state.pending || state.dirty || isDirty() ||
       !matchesConfirmedSpec(latest?.plan,spec) || latest.review_id && latest.review_id!==projectId) return;
    // Display only; neither the locked run nor the stored plan is replaced.
    state.viewedPlan = latest;
    showPlanVersion();
    requestAnimationFrame(() => { if(!planOrigin.hidden) planOriginText.focus({preventScroll:true}); });
  });
  currentPlanView.type = 'button';
  planOrigin.append(planOriginText,currentPlanView);
  q('#workbench-split-view > section:last-child').prepend(planOrigin);
  function matchesConfirmedSpec(plan,spec){
    return spec?.status==='confirmed' && typeof spec.id==='string' && Number.isInteger(spec.version) &&
      plan?.spec_ref?.id===spec.id && plan.spec_ref.version===spec.version;
  }
  function planRefLabel(plan){return plan.id+' v'+plan.version;}
  function renderPlanOrigin(){
    const latest=getPlan(), runPlan=state.runPlan?.plan, current=state.spec, pid=state.project?.id;
    const viewed=state.viewedPlan||state.runPlan||latest, shown=viewed?.plan;
    const ref=shown?.spec_ref;
    planOrigin.hidden=state.module!=='workbench' || !pid || !shown || !ref?.id ||
      !Number.isInteger(ref.version) || current?.status!=='confirmed' || !current.id ||
      !Number.isInteger(current.version) || Boolean(viewed.review_id && viewed.review_id!==pid);
    if(planOrigin.hidden)return;
    const match=matchesConfirmedSpec(shown,current);
    const locked=state.run?.project_id===pid && runPlan?.id && state.run.plan_ref?.id===runPlan.id &&
      state.run.plan_ref?.version===runPlan.version;
    const sameAsRun=locked && shown.id===runPlan.id && shown.version===runPlan.version;
    const label=sameAsRun ? '本次运行绑定' : state.viewedPlan && !match ? '历史计划' : '正在查看';
    const labelSpec=ref.id===current.id?'规格 v'+ref.version:ref.id+' v'+ref.version;
    const labelCurrent=ref.id===current.id?'规格 v'+current.version:current.id+' v'+current.version;
    const maySwitch=!match && matchesConfirmedSpec(latest?.plan,current) && (!latest.review_id || latest.review_id===pid);
    const statement=label+' '+planRefLabel(shown)+' · '+labelSpec+'；当前方案 '+labelCurrent+'。'+
      (match?'版本匹配，不代表已验收。':maySwitch?'所看计划不对应当前方案。':'最新读到的计划尚未与当前方案匹配。')+
      (locked && !sameAsRun?' 本次运行仍绑定 '+planRefLabel(runPlan)+'，查看不会切换运行。':'');
    if(planOriginText.textContent!==statement)planOriginText.textContent=statement;
    currentPlanView.hidden=!maySwitch;
    currentPlanView.disabled=!maySwitch || state.pending || state.dirty || isDirty();
  }

  function renderStatus() {
    renderPlanOrigin();
    const plan = (state.runPlan || getPlan())?.plan;
    const versions = state.project ? state.planVersions || [] : [];
    const refs = new Map(versions.map(ref => [ref.id + ':' + ref.version, ref]));
    for (const extra of [plan, getPlan()?.plan]) {
      if (extra) refs.set(extra.id + ':' + extra.version, {id:extra.id, version:extra.version, spec_id:extra.spec_ref.id});
    }
    if (state.project) state.planVersions = [...refs.values()];
    const keyFor = ref => ref && ref.id + ':' + ref.version;
    const labelFor = ref => '计划 v' + ref.version + ' · ' + ref.id.slice(0,8);
    const currentKey = keyFor(plan);
    const latestKey = keyFor(getPlan()?.plan);
    const labels = [['', plan ? labelFor(refs.get(currentKey)) + (state.runPlan ? ' · 运行版本' : ' · 当前计划') : '等待计划'],
      ...[...refs].filter(([key]) => key !== currentKey)
        .map(([key, ref]) => [key, labelFor(ref) + (key === latestKey ? ' · 最新计划' : ' · 历史快照')])];
    const versionSignature = JSON.stringify(labels);
    if (versionPicker.dataset.versions !== versionSignature) {
      versionPicker.dataset.versions = versionSignature;
      versionPicker.replaceChildren(...labels.map(([value, label]) => {
        const option = el('option', label); option.value = value;
        const ref = refs.get(value || currentKey);
        if (ref) option.title = '需求 ' + ref.spec_id + ' · 计划 ' + ref.id + ' v' + ref.version;
        return option;
      }));
    }
    const viewed = state.viewedPlan?.plan;
    versionPicker.value = viewed ? viewed.id + ':' + viewed.version : '';
    versionPicker.disabled = state.pending || labels.length < 2;
    const badge = q('#nav-review-badge');
    const pendingReviews = Object.values(state.run?.tasks || {}).filter(task => task.state === 'review').length;
    badge.hidden = pendingReviews === 0;
    badge.textContent = pendingReviews ? pendingReviews + ' 待审查' : '';

    targetButton.textContent = '代码仓库与交付位置';
    targetButton.title = state.target?.path || '选择项目的本地保存位置';
    if (!state.project) targetButton.disabled = true;
    else targetButton.disabled = false;
    const lastJob = state.activity;
    const job = lastJob?.running || (lastJob && state.module===lastJob.module && Date.now()-lastJob.ended<12000)
      ? lastJob : null;
    const current = job?.steps?.at(-1);
    let status = runStatus();
    const raceActive = state.module==='intake-race' && !linkedJob()
      ? state.groups.filter(group=>group.status==='running') : [];
    if(raceActive.length>1){
      status={title:raceActive.map(group=>group.id+' 组').join('、')+'并发出案',
        detail:'每组读同一份需求快照；已完成的小组不会重跑。',steps:job?.steps};
    } else if (job) {
      const duration = (Date.now()-job.started)/1000;
      status = {title:(job.running?'正在处理 · ':job.failed?'执行失败 · ':'已完成 · ')+job.label,
        detail:job.failed || (job.running ? (current ? current.label+' · ' : '')+'已用 '+elapsed(duration)
           +(job.expected ? ' · '+Math.min(job.steps.length,job.expected)+'/'+job.expected+' 步已开始' : '')
          +(current?.timeout_seconds ? ' · 单步请求超时设置 '+current.timeout_seconds+' 秒' : '')+'；还需多久取决于实际调用。'
          : '整体用时 '+elapsed(job.duration)),
        steps:job.steps};
    } else if (state.module === 'intake-race' && state.groups.some(g=>g.status==='failed')) {
      const failures = state.groups.filter(g=>g.status==='failed').map(g=>g.id+' 组');
      status = {title:failures.join('、')+'出案失败',detail:'已提交的组仍保留，可单独重试失败组。'};
    }
    const title = status.title + (state.run && isStale(state.runSync) ? ' · 状态未同步' : '');
    if (statusTitle.textContent !== title) statusTitle.textContent=title;
    if (statusDetail.textContent!==status.detail) statusDetail.textContent=status.detail;
    renderRunSync();
    const rows = [...(status.steps || []).map(step=>step.label),
      ...state.eventTrail.slice(-5).map(event => (event.task_id ? event.task_id+' · ' : '')+
        (eventLabels[event.type] || event.type))];
    const signature = JSON.stringify(rows);
    if(lastRows!==signature) {
      statusSteps.replaceChildren(...rows.map(row=>el('li',row)));
      lastRows=signature;
    }
    statusHistory.hidden=!rows.length;
  }

  async function localStep(label, callback, withProgress=false, expected=0) {
    const job = {label,id:crypto.randomUUID(),module:state.module,started:Date.now(),running:true,steps:[],expected};
    state.activity=job; renderStatus();
    let fetching=false;
    const poll = async () => {
      if(fetching || !job.running) return;
      fetching=true;
      try {job.steps=(await get('/workspace/progress/'+job.id)).steps; renderStatus();}
      catch { /* state remains visible through the local clock */ }
      finally {fetching=false;}
    };
    const timer = withProgress ? setInterval(poll,800) : null;
    try {
      const result = await callback(job.id);
      if(withProgress) await poll();
      return result;
    } catch(error) {
      job.failed=error.message;
      if(withProgress) await poll();
      throw error;
    } finally {
      if(timer)clearInterval(timer);
      job.running=false; job.ended=Date.now(); job.duration=(job.ended-job.started)/1000;
      renderStatus();
    }
  }

  function tracked(label,path,body) {
    const expected = path==='/preview/group' ? 4 :
      path.endsWith('/evaluate') ? state.project?.drafts.length : path.endsWith('/propose') ? 1 : 0;
    return localStep(label, id=>post(path,{...body,progress_id:id}), true, expected);
  }

  // Keep the last successful values when an auxiliary endpoint is unavailable.
  // Do not let a response for a previous run/project change the current view.
  async function readRunDetails(run, {current = () => state.run === run, questions = true, events = true} = {}) {
    const projectId = state.project?.id;
    if (!projectId) return null;
    const path = '/workspace/projects/'+projectId+'/runs/'+run.id;
    const [questionResult, eventResult] = await Promise.allSettled([
      questions && run.state==='active' ? readRunResource(path+'/questions') : null,
      events ? readRunResource('/api/v2/projects/'+projectId+'/runs/'+run.id+'/events?after='+
        Math.max(0,run.latest_event_seq-7)+'&limit=7') : null,
    ]);
    if (state.project?.id!==projectId || !current()) return null;
    const markQuestions = questions && run.state==='active' &&
      (questionResult.status!=='fulfilled' || !Array.isArray(questionResult.value?.items));
    const markEvents = events && (eventResult.status!=='fulfilled' || !Array.isArray(eventResult.value?.items));
    let updated = false;
    if (questions && !markQuestions) {
      const items = questionResult.value?.items || [];
      updated ||= JSON.stringify(state.runQuestions) !== JSON.stringify(items);
      state.runQuestions = items;
    }
    if (events && !markEvents) {
      const items = eventResult.value.items;
      updated ||= JSON.stringify(state.eventTrail) !== JSON.stringify(items);
      state.eventTrail = items;
    }
    state.runSync.questions = questions ? markQuestions : state.runSync.questions;
    state.runSync.events = events ? markEvents : state.runSync.events;
    return {updated};
  }

  function renderQuestion(parent,item,sidebar=false) {
    parent.append(text(item.question,'text-xs font-semibold text-slate-900'));
    if(item.detail && item.question.replace(/？$/,'')!==item.detail.replace(/？$/,'')) {
      const detail = el('details',null,'text-xs text-slate-600');
      detail.append(el('summary','查看原始问题'),text(item.detail)); parent.append(detail);
    }
    if(item.note) parent.append(text('主理人处理：'+item.note));
    if(item.default){
      parent.append(text('主理人建议：'+item.default),
        action('采用主理人建议',()=>operate(()=>runAction('steward-apply',{item_id:item.id})),true));
      return;
    }
    const submit = answer => operate(async()=> {
      if(!answer.trim()) throw new Error('请先写一句答复。');
      await runAction('steward-answer',{item_id:item.id,answer});
    });
    for(const option of item.options.slice(0,6))
      parent.append(action(option.label,()=>submit(option.value),true));
    const input = field(parent,'一句话答复','');
    input.maxLength=1000;
    parent.append(action('提交答复',()=>submit(input.value),!item.options.length));
    if(sidebar) parent.append(text('一次答复会应用到这项决定涉及的 '+item.tasks.length+' 个任务。'));
  }

  function dialog(title) {
    const modal = el('dialog',null,'rounded-xl border border-slate-200 p-5 mx-auto my-auto w-[min(92vw,560px)] bg-white text-slate-900 shadow-lg');
    modal.style.cssText = 'position:fixed;inset:0;max-height:82vh;overflow:auto;margin:auto;';
    const body = el('div',null,'space-y-4');
    body.append(el('h2', title,'text-base font-bold text-slate-900'));
    modal.setAttribute('aria-label',title);
    modal.append(body);
    modal.addEventListener('close',()=>modal.remove());
    document.body.append(modal); modal.showModal();
    return {body, dismiss:()=>modal.close(), close:action('关闭',()=>modal.close())};
  }

  async function showSpecDraft(projectId, apply) {
    const modal = dialog('编辑当前方案');
    const {body, close, dismiss} = modal;
    const status = text('正在读取方案…');
    status.setAttribute('role', 'status');
    body.append(status, close);
    try {
      const {review} = await get('/workspace/projects/' + projectId);
      if (!body.isConnected) return;
      const spec = review.specification;
      if (!spec) throw new Error('当前没有可编辑的方案。');
      const original = {decisions:spec.decisions, notes_markdown:spec.notes_markdown || ''};
      let draft = specDrafts.get(projectId);
      if (draft?.expected_version !== spec.version) {
        draft = {expected_version:spec.version,...structuredClone(original)};
        specDrafts.set(projectId, draft);
      }
      status.textContent = '';
      const editor = el('div', null, 'space-y-3');
      editor.append(text('基于方案 v' + spec.version + ' 编辑。草稿留在当前页面。点击「保存并确认规格」会保存并确认修改，再重新编排；开始开发需另行确认。'));
      const commit = action('保存并确认规格', async () => {
        commit.disabled = true;
        status.textContent = '正在保存并确认规格…';
        try {
          const result = await apply(draft);
          if (!result) throw new Error('主理人正在处理另一条操作，草稿已保留。');
          specDrafts.delete(projectId);
          dismiss();
          toast('已保存并确认规格。重新编排后，开始开发仍需另行确认。');
        } catch (error) {
          status.textContent = error.message;
        } finally {
          update();
        }
      }, true);
      function update() {
        commit.disabled = draft.notes_markdown === original.notes_markdown &&
          JSON.stringify(draft.decisions) === JSON.stringify(original.decisions);
      }
      for (const decision of draft.decisions) {
        const item = el('details', null, 'rounded-lg border border-slate-200 p-3 space-y-2');
        item.append(el('summary', decision.scope || decision.id, 'cursor-pointer font-semibold text-sm'));
        field(item, '决定内容', decision.choice, value=>{decision.choice=value;update();}, true);
        field(item, '取舍说明', decision.reason, value=>{decision.reason=value;update();}, true);
        editor.append(item);
      }
      field(editor, '方案补充说明', draft.notes_markdown, value=>{draft.notes_markdown=value;update();}, true);
      update();
      body.insertBefore(editor,status);
      body.append(line(close, commit));
    } catch (error) {
      status.textContent = error.message;
    }
  }

  async function showTarget(requestedId) {
    const job = linkedJob();
    const projectId = requestedId === null ? null :
      typeof requestedId === 'string' ? requestedId : job?.project_id || state.project?.id;
    const base = projectId ? '/workspace/projects/'+projectId : null;
    const modal = dialog('代码仓库与交付位置');
    const {body,close} = modal;
    const status = text(base ? '正在读取本项目的位置…' : '');
    status.setAttribute('role','status');
    body.append(status,close);
    let data;
    try {
      if (base) data = await get(base);
      if (!body.isConnected) return;
    } catch(error) {
      status.textContent = error.message;
      return;
    }
    const chosen = data?.target || {};
    const pending = projectId ? {} : steward.pendingLocations();
    const form = el('div',null,'space-y-3');
    form.append(text('代码仓库保存 Git 历史。交付目录用来打开源码 ZIP、可执行文件和验收记录。'));
    const mode = el('select',null,inputClass);
    mode.setAttribute('aria-label','仓库选择方式');
    const lockedRepo = Boolean(chosen.repo && data?.planning?.plan?.base_commit);
    const methods = lockedRepo ? [['bound','沿用这个项目的仓库']] :
      [['new','在空文件夹新建仓库'],['existing','使用已有仓库'],['output','仅选择交付目录']];
    for(const [value,label] of methods) mode.add(new Option(label,value));
    if (pending.repository_intent) mode.value = pending.repository_intent;
    else if (chosen.repo && !lockedRepo) mode.value='existing';
    else if (!projectId && pending.delivery_directory && !pending.directory) mode.value='output';
    form.append(mode);
    const repo = field(form,'代码仓库文件夹',chosen.repo || pending.directory || '');
    repo.placeholder='例如 D:\\Projects\\MathSheet';
    repo.readOnly=lockedRepo;
    const output = field(form,'交付保存文件夹',chosen.path || pending.delivery_directory || '');
    output.placeholder='例如 D:\\Deliveries\\MathSheet';
    function showRepo(){repo.parentElement.hidden=mode.value==='output';}
    mode.onchange=showRepo;
    showRepo();
    status.textContent = chosen.delivery_directory ? '交付文件目录：'+chosen.delivery_directory :
      '本项目还没有交付目录。';
    if(!base) status.textContent='位置会用于这次项目，选好后可继续提交需求。';
    body.insertBefore(form,status);
    const exportFiles = base ? action('导出项目文件',async()=>{
      try{
        const result=await write(base+'/export',{});
        status.textContent='已导出到 '+(result.release_directory || result.directory);
      }catch(error){status.textContent=error.message;}
    }):null;
    if (exportFiles) exportFiles.disabled=!chosen.path;
    const resume = job?.id && projectId ? action('继续编排',()=>{
      modal.dismiss();
      if(steward.current()?.id===job.id)steward.control('retry');
    },true) : null;
    if(resume)resume.hidden=true;
    const save=action('保存位置',async()=>{
      save.disabled=true;
      status.textContent='正在保存本项目的位置…';
      const repoPath=repo.value.trim(), outputPath=output.value.trim();
      const bind=mode.value==='new'||mode.value==='existing';
      try{
        if (!outputPath || bind && !repoPath) throw new Error('请填写所选方式需要的本机文件夹路径。');
        if(!base){
          await steward.savePendingLocations({
            directory:bind?repoPath:'',delivery_directory:outputPath,repository_intent:bind?mode.value:null,
          });
          status.textContent='已保存本次项目的位置。';
          return;
        }
        const result=await write(base+'/target',bind && repoPath!==chosen.repo
          ? {path:repoPath,real:true,intent:mode.value,delivery_path:outputPath} : {path:outputPath,real:false});
        status.textContent='已保存。交付文件目录：'+result.target.delivery_directory;
        if(state.project?.id===projectId){
          state.target=result.target;
          if(result.planning && !state.dirty && !isDirty()) accept(result.planning);
          refresh();
        }
        steward.updateLocations(projectId,result.target);
        if(exportFiles)exportFiles.disabled=false;
        if(resume && job.stage==='plan' && job.status==='failed' && result.target.repo)resume.hidden=false;
      }catch(error){status.textContent=error.message;}
      finally{save.disabled=false;}
    },true);
    close.remove();
    body.append(line(...[save,resume,exportFiles,close].filter(Boolean)));
  }

  function showHelp() {
    const modal = dialog('工作台使用答疑 AI'), body=modal.body;
    const current = runStatus();
    body.append(text(current.title+'。'+current.detail));
    const input=field(body,'你想了解什么？',''); input.maxLength=500;
    body.append(text('使用说明未覆盖的问题会交给当前配置的模型。'));
    const answer=text('可以问：怎么让 Agent 真的写代码？产物存在哪里？为什么显示等待确认？');
    answer.setAttribute('role','status');
    let composingQuestion = false;
    input.addEventListener('compositionstart',()=>{ composingQuestion = true; });
    input.addEventListener('compositionend',()=>{ composingQuestion = false; });
    async function ask(question) {
      if (questionButton.disabled || !question.trim()) return;
      input.value=question; questionButton.disabled=true; answer.textContent='正在查找使用说明…';
      try {
        const result=await post('/workspace/help',{question,project_id:state.project?.id || null});
        answer.textContent=result.answer+(result.source==='model'?'（模型根据工作台说明回答）':'');
      } catch(error){answer.textContent=error.message;}
      finally {questionButton.disabled=false;}
    }
    const questionButton=action('提问',()=>ask(input.value),true);
    input.addEventListener('keydown',event=>{
      if (event.key !== 'Enter' || event.isComposing || composingQuestion ||
          event.keyCode === 229 || event.repeat) return;
      event.preventDefault();
      ask(input.value);
    });
    body.append(line(...['产物存在哪里？','怎么开始真实执行？','任务为什么没动？'].map(question=>action(question,()=>ask(question)))));
    body.append(answer,line(questionButton,modal.close));
    input.focus();
  }

  function canPrepareWorktree(id) {
    return canStep() && !!state.target?.repo && !!state.runPlan?.plan.base_commit &&
      state.run.tasks[id]?.state === 'ready' &&
      state.runPlan.plan.tasks.some(task => task.id === id && task.outputs.some(output => output.kind === 'git_commit'));
  }

  function canStep() {
    return !state.pending && state.run?.state === 'active' && state.run.mode === 'manual' &&
      state.run.dispatch === 'active' && permission('workbench') &&
      Object.values(state.run.tasks).some(task => task.state === 'ready');
  }

  function jobCommand(job){
    if(job?.gate==='boundary') return 'answer';
    if(steward?.needsModelForRealPlan?.(job))return 'configure-model';
    if(steward?.mockExeDeliveryBlocked?.(job))return null;
    if(missingDecisions(job))return 'decide';
    if(steward?.pendingQuestion() && (!job?.spec_return || !state.spec || state.spec.version===job.spec_return.version))return 'answer';
    return ({running:'pause',failed:'retry',paused:'continue',gate:'continue'})[job?.status];
  }

  function updateWorkflowControls() {
    syncProjectIdentity();
    q('#btn-step-sim').disabled = Boolean(failedProject) || !canStep();
    const job = linkedJob();
    const run = state.run;
    const autoActive = run?.state === 'active' && run.mode === 'auto';
    const loop=workflowLoop;
    const unavailable=Boolean(job && steward?.offlineRevisionIsUnapplied?.(job));
    const priorFocus=document.activeElement;
    loop.hidden=unavailable;
    revisionHeaderStatus.hidden=!unavailable;
    if(unavailable && priorFocus===loop)revisionHeaderStatus.focus({preventScroll:true});
    const command=jobCommand(job);
    const mockDevelopment = !state.viewedPlan && job?.stage === 'develop' && job.summary?.mode === 'mock' &&
      !!run && !!state.project && job.project_id === state.project.id && job.run_id === run.id &&
      run.project_id === state.project.id;
    const pauseLabel = mockDevelopment ? '暂停模拟' : '暂停流程';
    const continueLabel = job?.gate === 'spec' ? '继续确认方案' :
      mockDevelopment && job.status === 'paused' ? '继续模拟' : '继续当前流程';
    loop.textContent=job && steward?.mockExeDeliveryBlocked?.(job) ? '模拟未生成 EXE' :
      job ? ({decide:'处理待决定议题',answer:'回答方案问题',pause:pauseLabel,'configure-model':'配置模型 API',retry:'从当前步骤重试',continue:continueLabel})[command] ||
      ({completed:job.summary?.mode==='mock'?'模拟完成':'已完成',cancelled:'已停止',pausing:'正在暂停'})[job.status] || '等待流程' :
      autoActive ? (run.dispatch==='paused'?'恢复派发':'暂停派发') : '启动开发';
    loop.disabled=unavailable || Boolean(failedProject) || !!state.pending || (job ? !command : !autoActive && (!getPlan() || isDirty()));
    if(!unavailable && priorFocus===revisionHeaderStatus && !loop.disabled)loop.focus({preventScroll:true});
    // linkedJob is the same steward instance that owns the home card, not a historical plan.
    loop.toggleAttribute('data-mirrors-spec-gate', !loop.disabled && !state.viewedPlan &&
      !!job?.project_id && job.project_id === state.project?.id &&
      job.status === 'gate' && job.gate === 'spec' && command === 'continue');
  }

  function step() {
    if (canStep()) return operate(() => runAction('advance', {single: true}));
    toast('当前没有可单步派发的任务。');
  }

  function toggleLoop() {
    const job = linkedJob();
    if(job){
      const command=jobCommand(job);
      if(command==='decide'){state.reviewTab='spec';open('review-synthesis');return;}
      if(command==='answer'){open('steward');return steward.answer();}
      if(command==='configure-model'){showModelSettings();return;}
      if(command)return steward.control(command);
      return toast('当前流程没有可继续的步骤。');
    }
    if (state.run?.state === 'active' && state.run.mode === 'auto') {
      return operate(() => runAction(state.run.dispatch === 'paused' ? 'resume' : 'pause'));
    }
    const plan = getPlan();
    if (plan && !state.pending && !isDirty() && !job && state.run?.state !== 'active') {
      return operate(() => startNodeRerun(plan));
    }
    open(plan ? 'task-planner' : 'steward');
  }

  function render(module) {
    state.module = module;
    renderStatus();
    updateStageBadges();
    updateWorkflowControls();
    const job = linkedJob();
    if (job?.project_id) syncLinkedProject(job);
    if (module !== 'steward') steward?.hide();
    q('#btn-fit-graph').style.display = module === 'workbench' ? '' : 'none';
    if (module === 'agents-profile') loadProfiles();
    if (module === 'exp-memory') loadMemory();
    renderSidebar(module);
  }

  async function initialize() {
    try {
      const defaults=await get('/preview/config');state.extraPrompt=defaults.extra_prompt;
      state.groups=Object.entries(defaults.prompts).map(([id,prompt])=>({id,prompt,status:'idle'}));
      await updateProjects();
      if(!steward && state.projects.length) {
        await load(state.projects[0].id);
        state.module=steward?'steward':state.run?'workbench':getPlan()?'task-planner':'review-synthesis';
      }refresh();
    }catch(error){state.error=error.message;refresh();}
  }
  const RUN_POLL_DELAY = 1500;
  let pollTimer;
  let pollStopped = false;
  let runRead;
  function blankRunSync() {
    return {runId:'',lastRead:0,snapshot:false,questions:false,events:false,deferred:false,terminalRetry:0};
  }
  function resetRunSync(run) {
    state.runSync = blankRunSync();
    if (run) {
      state.runSync.runId = run.id;
      state.runSync.lastRead = Date.now();
      state.runSync.terminalRetry = run.state==='active' ? 0 : 1;
    }
  }
  const isStale = sync => sync.snapshot || sync.questions || sync.events;
  function noteRunSync(run, updated, {snapshot = false} = {}) {
    if (state.runSync.runId!==run.id) state.runSync.runId=run.id;
    if (snapshot) {
      state.runSync.snapshot=false;
      state.runSync.lastRead = Date.now();
    }
    state.runSync.deferred ||= updated;
  }
  function scheduleRunPoll(delay = RUN_POLL_DELAY) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      try { await pollRun(); } finally { if (!pollStopped) scheduleRunPoll(); }
    },delay);
  }
  async function readRunResource(path) {
    return request(path,{cache:'no-store',signal:AbortSignal.timeout(6000)});
  }
  function preserveRunEditor() {
    // Avoid rebuilding a task form, evidence, or a dialog while it is in use.
    const active = document.activeElement;
    return state.pending || state.dirty || isDirty() || !!q('dialog[open]') ||
      !!active?.closest('#panel-details input, #panel-details textarea, #panel-details select, #panel-details .wb-attempts summary, #panel-details .wb-selftest-link, #panel-details [data-node-evidence-focus], #panel-activity input, #panel-activity details, #panel-activity summary, #panel-activity [data-activity-attempt], #storage-after-seq, #steward-sidebar-body input, #steward-sidebar-body textarea, #steward-sidebar-body select');
  }
  function flushRunView() {
    if (!state.runSync.deferred) return;
    if (preserveRunEditor()) {
      if (!state.pending && !state.dirty && !isDirty() && !q('dialog[open]'))
        readOnlyEvidenceRefresh.get(document.activeElement)?.();
      return;
    }
    if (!['workbench','code-review','autogen-resume','git-worktree','sqlite-store','model-router'].includes(state.module)) return;
    state.runSync.deferred=false;
    refresh();
  }
  function renderRunSync() {
    const run = state.run, sync = state.runSync;
    const stale = run && isStale(sync);
    runSyncBanner.hidden = !stale;
    if (!stale) {
      // Keep keyboard focus predictable when the successful read hides its own button.
      if (document.activeElement===runSyncButton) q('#wb-workspace').focus({preventScroll:true});
      return;
    }
    const sending = runRead?.projectId===state.project?.id && runRead?.runId===run.id;
    const failure = sync.snapshot ? '状态未同步，正在显示上次读取的运行。' :
      sync.questions && sync.events ? '待确认事项和最近事件仍未同步。' :
      sync.questions ? '待确认事项仍未同步。' : '最近事件仍未同步。';
    const checkedAt = sync.lastRead ? ' 上次读取运行：'+new Date(sync.lastRead).toLocaleTimeString('zh-CN',{hour12:false})+'。' : '';
    const help = sending ? ' 正在重新读取，只读，不会重复提交。' :
      ' 仅重新读取，不会重复提交。';
    const label = failure+checkedAt+help;
    if (runSyncText.textContent!==label) runSyncText.textContent=label;
    runSyncButton.setAttribute('aria-disabled',String(!!sending || state.pending));
  }
  async function pollRun(force = false) {
    renderStatus();
    updateWorkflowControls();
    if (runRead || state.pending || !state.run || !state.project) return;
    const previous=state.run, sync=state.runSync, projectId=state.project.id, readEpoch=epoch;
    if (!force && (document.hidden || previous.state!=='active' && (!isStale(sync) || !sync.terminalRetry))) {
      flushRunView();
      renderStatus();
      return;
    }
    if (!force && previous.state!=='active') sync.terminalRetry--;
    const ticket={runId:previous.id,projectId};
    runRead=ticket;
    const owns = () => epoch===readEpoch && state.project?.id===projectId && state.runSync===sync;
    const fresh = () => owns() && !state.pending && state.run === previous;
    renderRunSync();
    try {
      const run = await readRunResource(projectURL('/runs/'+previous.id));
      if (!fresh()) return;
      if (run.id!==previous.id || run.project_id!==projectId) throw new Error('Unexpected run snapshot');
      const changed = run.revision!==previous.revision || run.state!==previous.state;
      const traceChanged = run.latest_event_seq!==previous.latest_event_seq;
      let details;
      if (changed || traceChanged || isStale(sync) || force) {
        details=await readRunDetails(run,{current:fresh,questions:force || changed || sync.snapshot || sync.questions,
          events:force || changed || traceChanged || sync.snapshot || sync.events});
      }
      if (!fresh()) return;
      state.run=run;
      noteRunSync(run,changed || traceChanged || !!details?.updated,{snapshot:true});
      if (previous.state==='active' && run.state!=='active') sync.terminalRetry=1;
      if (!isStale(sync)) sync.terminalRetry=0;
    } catch {
      if (fresh()) sync.snapshot=true;
    } finally {
      runRead=null;
      if (owns()) {
        flushRunView();
        renderStatus();
        updateWorkflowControls();
      }
    }
  }
  initialize();
  scheduleRunPoll();
  window.addEventListener('online',()=>scheduleRunPoll(0));
  document.addEventListener('visibilitychange',()=>{ if (!document.hidden) scheduleRunPoll(0); });
  window.addEventListener('pagehide',event=>{
    if (!event.persisted) {
      pollStopped=true;
      clearTimeout(pollTimer);
    }
  });
  return {render,renderTab,planActions,inspect,step,toggleLoop,intakePage,reviewPage,
    appendLiveDetails(container, id) {
      state.selectedTask = id;
      renderDetails(container);
    },
    nodeRunInfo(id) {
      const attempt = state.run?.tasks[id]?.attempts.at(-1);
      return {
        version: state.run?.state === 'active' ? state.run.plan_ref.version : null,
        worktree: attempt?.checkout_commit ? 'attempt/' + state.run.id + '/' + attempt.id : '',
      };
    },
    canEditPlan: () => permission('task-planner'), canEditNode, checkNodeRerun, startNodeRerun,
    historicalPlan: () => state.module === 'workbench' ? state.viewedPlan : null,
    executionSnapshot:()=>state.module === 'workbench' ? state.viewedPlan || state.runPlan : null,
    monitorState: () => ({snapshot: state.runPlan || getPlan(), run: state.run}),
    studioGraphContext() {
      const job = linkedJob();
      const project = state.project?.id;
      if (state.module !== 'workbench' || !project || job?.project_id !== project ||
          state.syncedJob !== jobKey(job) || state.pending || state.dirty || isDirty()) return null;
      const version = state.viewedPlan || state.runPlan || getPlan();
      const latest = getPlan();
      const shown = version?.plan;
      if (!shown || (version.review_id && version.review_id !== project)) return null;
      // Explicitly viewing a plan snapshot is not viewing a run, even if a
      // run currently exists. Only publish the current plan as a plan link.
      const run = state.viewedPlan ? null : state.run;
      if (run && !state.runPlan?.plan) return null;
      const current = latest?.review_id === project && matchesConfirmedSpec(latest.plan,state.spec)
        ? latest.plan : null;
      return {
        project,
        shown: {id:shown.id,version:shown.version},
        latest: current ? {id:current.id,version:current.version} : null,
        run: run ? {id:run.id,project_id:run.project_id,plan_ref:run.plan_ref} : null,
        job: {id:job.id,project_id:job.project_id,status:job.status,gate:job.gate,
          confirmation:job.confirmation,runs:job.runs},
      };
    },
    workbenchWaiting: () => !(state.viewedPlan?.plan && state.project?.id &&
      (!state.viewedPlan.review_id || state.viewedPlan.review_id===state.project.id)) &&
      (!getPlan() || linkedStageWaiting('workbench')),
    plannerWaiting: () => !getPlan() || linkedStageWaiting('task-planner'),
    appendWaitingControls,
    stageSidebar(module) {
      const plan = (state.runPlan || getPlan())?.plan;
      const intake = intakePage();
      const project = state.project;
      return {
        title:project?.requirement.items[0]?.title || '当前项目', parallel:plan?.max_parallel,
        intake, feedback:state.feedback, group:state.feedbackGroup, selection:state.selection,
        setFeedback:value => { state.feedback = value; },
        setGroup:value => { state.feedbackGroup = value; },
        selectRoute:value => { state.selection = value; },
        canPauseRace:module === 'intake-race' && !intake.managed && !state.pending,
        toggleRace() {
          state.paused = !state.paused;
          refresh();
          if (!state.paused) race();
        },
        rerunGroup(id, note) {
          if (intake.managed || intake.busy || !intake.locked || state.paused) return;
          const group = state.groups.find(row => row.id === id);
          if (!group) return;
          group.prompt += '\n负责人补充指令：' + note;
          group.status = 'idle'; group.result = null; state.feedback = '';
          return runGroup(group);
        },
        drafts:project?.drafts || [],
        canGenerate:!!project?.evaluations.length && !state.pending && (!linkedJob() || permission('review-synthesis')),
        generate:() => operate(() => reviewAction('propose', {
          selection:state.selection, expected_version:project.latest_version,
        })),
        rework(note) {
          const group = state.groups[1] || state.groups[0];
          if (group && !linkedJob()) {
            group.prompt += '\n评审退回补充：' + note;
            group.status = 'idle'; group.result = null;
          }
          open('intake-race');
        },
      };
    },
    workbenchSidebar() {
      const plan = (state.runPlan || getPlan())?.plan;
      const run = state.run;
      const repair = pausedTaskRepair();
      const taskRepairPause = repair && {taskId:repair.taskId, open:() => {
        const current = pausedTaskRepair();
        if (!current || current.taskId !== repair.taskId || current.projectId !== repair.projectId ||
            current.runId !== repair.runId || current.jobId !== repair.jobId) return;
        return showTaskThread(repair.projectId,repair.runId,repair.taskId,false,'evidence');
      }};
      return {title:state.project?.requirement.items[0]?.title || '当前项目', version:plan?.version,
        parallel:plan?.max_parallel, taskRepairPause, paused:run?.dispatch === 'paused',
        canPause:run?.state === 'active' && !state.pending && permission('workbench'),
        togglePause:() => operate(() => runAction(run.dispatch === 'paused' ? 'resume' : 'pause')),
        configure:() => open('task-planner')};
    },
    reviewDashboard, showSteward: container => steward?.show(container),
    memory: () => memory, updateMemory, refreshMemory: () => loadMemory(true),
    async recallMemory(phrase) {
      return (await get(projectURL('/memory?recall=' + encodeURIComponent(phrase)))).items;
    },
    profiles: () => profiles, refreshProfiles: () => loadProfiles(true),
    saveProfile,
    modelRouting() {
      return { modelMode: state.config?.discussion_mode, backend: state.config?.execution_backend,
        cliSelection: state.config?.cli_selection,
        canSaveModels: !!routingScope(),
        routingScope: routingScope(), settingsWritePending: modelSettingsWritePending,
        lowCostModel: state.config?.low_cost_model || '', highCapModel: state.config?.high_capability_model || '',
        budgetLimit: (state.project ? state.modelBudget : null) ?? state.config?.router?.max_cost_usd_per_attempt,
        canSaveBudget: !!state.project, maxParallel: getPlan()?.plan.max_parallel ?? 2 };
    },
    async saveModelBudget(value) {
      const project = state.project?.id;
      const result = await write(projectURL('/model-budget'), {model_budget:value});
      if (state.project?.id === project) state.modelBudget = result.model_budget;
      return result.model_budget;
    },
    showModelSettings,
    async saveModelRouting(lowCostModel, highCapModel) {
      const settings = state.config;
      const scope = routingScope(settings);
      if (!scope) throw new Error('模型连接已变化，请确认后重新填写路由名称。');
      if (modelSettingsWritePending) throw new Error('正在保存模型设置，请稍后重试。');
      modelSettingsWritePending = true;
      try {
        const result = await post('/workspace/model-settings', {action: 'save',
          base_url: settings.base_url, discussion_model: settings.discussion_model,
          low_cost_model: lowCostModel, high_capability_model: highCapModel});
        if (routingScope() !== scope) throw new Error('模型配置状态已变化，请重新核对当前名称。');
        Object.assign(state.config, result);
        showModelMode();
        return result;
      } finally {
        modelSettingsWritePending = false;
      }
    },
    taskCliNode(id) {
      return ['codex','codebuddy'].includes((steward?.current()?.execution_backend || state.config?.execution_backend)) && state.run?.id ?
        {scope:'task',owner:state.run.id,node:id,project_id:state.project?.id} : null;
    },
    taskStatusActions(id, {worktree = false} = {}) {
      const task = state.run?.tasks[id];
      const {body, close, dismiss} = dialog((worktree ? '纳入上游提交并派发 · ' : '切换任务状态 · ') + id);
      if (worktree) body.append(text('派发时，执行器会在独立工作区纳入已批准的上游提交，再执行当前任务。'));
      const label = task ? taskLabels[task.state] || task.state : '未启动';
      body.append(text('当前状态：' + label));
      const transition = async (name) => {
        const buttons = [...body.querySelectorAll('button')];
        buttons.forEach(button => { button.disabled = true; });
        try {
          await runAction(name, {task_id:id, single:true});
          dismiss();
          refresh();
          toast(name === 'retry' ? '任务已重新排队。' : '已派发当前任务。');
        } catch (error) {
          body.append(text(error.message, 'text-xs text-red-700'));
        } finally {
          buttons.forEach(button => { button.disabled = false; });
        }
      };
      if (task?.state === 'ready' && canStep() && (!worktree || canPrepareWorktree(id))) {
        body.append(action(worktree ? '纳入上游并派发' : '派发当前任务', () => transition('advance'), true));
      }
      if (canRetrySession(id)) body.append(action('重新排队', () => transition('retry'), true));
      body.append(line(action('查看任务详情', () => { dismiss(); inspect(id); }), close));
    },
    retrySession(id) {
      if (!canRetrySession(id)) return;
      return operate(() => runAction('retry', {task_id:id}));
    },
    storageState() {
      return {plan: (state.runPlan || getPlan())?.plan, run: state.run,
        displayStatus: id => taskDisplayStatus[state.run?.tasks[id]?.state] || 'planned',
        canRetrySession, canPrepareWorktree, worktreeInputs: id => get(projectURL('/runs/' + encodeURIComponent(state.run.id) +
          '/tasks/' + encodeURIComponent(id) + '/worktree-inputs')),
        title: state.project?.requirement.items[0]?.title || '当前项目'};
    },
    async storageEvents(after) {
      const project = state.project;
      const run = state.run;
      if (!project || !run) return [];
      const data = await get('/api/v2/projects/' + project.id + '/runs/' + run.id + '/events?after=' + after + '&limit=500');
      return describeEvents(data.items, (state.runPlan || getPlan())?.plan);
    },
    activityRows() {
      return describeEvents(state.eventTrail, (state.runPlan || getPlan())?.plan,state.run);
    },
    reworkEdges:()=>state.viewedPlan && state.module === 'workbench' ? [] : state.run?.rework_edges || [],
    taskReused:id=>!state.viewedPlan && !!state.run?.tasks[id]?.reused_from,
    taskStatus:id=>state.module === 'workbench' && state.viewedPlan ? 'planned' : taskDisplayStatus[state.run?.tasks[id]?.state] || 'planned'};

  function activityCheckTitle(payload) {
    const kind = Object.hasOwn(CHECK_KINDS,payload?.kind) ? CHECK_KINDS[payload.kind] : '验证检查';
    const status = Object.hasOwn(CHECK_STATUSES,payload?.status) ? CHECK_STATUSES[payload.status] : '';
    return status ? kind + status : kind + ' · 状态未记录';
  }

  function activityFailureReason(payload) {
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return '';
    // Prefer the explanation recorded on the event over its matching execution record.
    for (const report of [payload, payload.error, {message:payload.note}]) {
      const {message,code} = window.readTaskFailure(report);
      if (!message || message === code) continue;
      const first = message.split(/\r?\n/,1)[0].trim();
      // Leave diagnostic fields, trace headers and obvious local paths in the raw record.
      if (!first || /^(?:Traceback\b|at\s)|\bfile:\/\/|(?:^|[\s"'‘“(（:：])(?:[a-z]:[\\/]|\\\\|\/(?!\/)\S)/i.test(first))
        continue;
      return first.length > 150 ? first.slice(0,150)+'…' : first;
    }
    return '';
  }

  function failedActivityAttempt(event, run) {
    if (!run?.id || event.run_id !== run.id || typeof event.task_id !== 'string' ||
        !event.task_id || typeof event.attempt_id !== 'string' || !event.attempt_id ||
        !run.tasks || !Object.hasOwn(run.tasks,event.task_id)) return '';
    const task = run.tasks[event.task_id];
    if (task?.task_id !== event.task_id || !Array.isArray(task.attempts)) return '';
    // Older failure events may contain just a code. A later retry is not evidence for them.
    return task.attempts.find(row => row?.id === event.attempt_id && row.state === 'failed');
  }

  function activityAttemptContext(event, projectId, run, plan) {
    if (event.type !== 'task.failed' || !projectId || run?.project_id !== projectId ||
        !plan?.id || !Number.isInteger(plan.version) || plan.version < 1 ||
        run.plan_ref?.id !== plan.id || run.plan_ref.version !== plan.version ||
        !Array.isArray(plan.tasks)) return null;
    const attempt = failedActivityAttempt(event,run);
    const task = plan.tasks.find(item=>item.id===event.task_id);
    return task && Number.isInteger(attempt?.number) && attempt.number > 0
      ? {task, attempt, taskRun:run.tasks[event.task_id]} : null;
  }

  function activityAttemptControl(event, projectId, run, plan) {
    const context = activityAttemptContext(event,projectId,run,plan);
    if (!context) return null;
    const label = '查看第 ' + context.attempt.number + ' 次执行';
    const opener = action(label, () => {
      const current = state.run, currentPlan = (state.runPlan || getPlan())?.plan;
      const target = opener.isConnected && state.project?.id === projectId && current?.id === run.id &&
        currentPlan?.id === plan.id && currentPlan.version === plan.version &&
        activityAttemptContext(event,projectId,current,currentPlan);
      if (!target || target.attempt.number !== context.attempt.number) return;
      const {body,close} = dialog(target.task.id + ' · 第 ' + target.attempt.number + ' 次执行');
      const heading = body.firstElementChild;
      const modal = body.closest('dialog');
      heading.tabIndex = -1;
      body.append(text(target.task.title + ' · ' + current.id + ' · 计划 v' + currentPlan.version,'wb-soft'));
      renderAttemptEvidence(body,target.taskRun,current,currentPlan,target.attempt);
      body.append(close);
      heading.focus();
      modal.addEventListener('close', () => {
        if (opener.isConnected) opener.focus({preventScroll:true});
      },{once:true});
    });
    opener.className = 'wb-link';
    opener.dataset.activityAttempt = '';
    return opener;
  }

  function describeEvents(events, plan, run) {
    const labels = {
      'run.started':'启动开发', 'run.completed':'开发完成', 'run.stopped':'停止运行',
      'run.paused':'暂停派发', 'run.resumed':'继续派发', 'task.dispatched':'派发任务',
      'task.failed':'任务失败', 'task.retry_requested':'任务重新排队',
      'task.reused':'沿用已批准产物', 'task.conversation':'任务对话', 'task.revalidation_requested':'请求重新验证',
      'task.input_required':'等待补充信息', 'task.input_supplied':'已补充信息',
      'artifact.submitted':'提交产物', 'artifact.approved':'审查放行', 'artifact.rejected':'审查退回',
      'worker.model_requested':'请求模型', 'worker.checkpoint_saved':'保存检查点',
      'worker.checkpoint_restored':'恢复检查点', 'worker.checkout_prepared':'工作区已准备',
    };
    const names = new Map((plan?.tasks || []).map(task => [task.id, task.title]));
    return events.map(event => ({
      seq: event.seq,
      actor: event.type === 'worker.check_finished' ? activityCheckTitle(event.payload) : labels[event.type] || '运行更新',
      time: event.created_at ? new Date(event.created_at).toLocaleTimeString() : '',
      text: [names.get(event.task_id) || event.task_id, event.type.startsWith('worker.')
        ? executionTraceText({...event.payload, type:event.type}) : event.type === 'task.failed'
        ? activityFailureReason(event.payload) || activityFailureReason({error:failedActivityAttempt(event,run)?.error})
        : event.payload?.note || event.payload?.error?.message]
        .filter(Boolean).join(' · '),
    }));
  }

  function executionTraceText(step) {
    if (step.type === 'worker.checkout_prepared') return [step.branch, step.commit?.slice(0, 12)].filter(Boolean).join(' · ');
    if (step.type === 'worker.checkpoint_saved') return '已保存 · ' + step.path;
    if (step.type === 'worker.checkpoint_restored') return '已恢复 · ' + step.path + ' · 来源 ' + step.from_attempt;
    const tier = {low_cost:'低成本', high_capability:'高能力'}[step.tier] || step.tier;
    const profile = step.profile ? step.profile.name + ' ' + step.profile.id + '@v' + step.profile.version : '';
    const lessons = (step.profile?.applied_lessons || []).map(lesson => '档案经验 ' + lesson.id + '@v' + lesson.version);
    const cards = (step.experiences || []).map(card => card.id + '@v' + card.version + '（' + card.matched.join('、') + '）');
    return [step.path, tier, step.model, profile, ...lessons, ...cards].filter(Boolean).join(' · ');
  }
};
