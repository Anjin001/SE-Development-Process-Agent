/* Keep the conversation, run summary and evidence consistent. Never stringify diagnostics here. */
window.readTaskFailure = function (raw) {
  let failure = raw;
  if (typeof raw === 'string') {
    try { failure = JSON.parse(raw); }
    catch {
      // A truncated diagnostic object belongs in the raw disclosure, not the summary.
      if (/^\s*(?:\{|\[\s*[{"])/.test(raw)) failure = null;
    }
  }
  const text = value => typeof value === 'string' ? value.trim() : '';
  const direct = text(failure) || text(failure?.message);
  const code = text(failure?.code);
  let message = direct;
  if (!message) {
    // Store can report plain validation errors or {message, details} records.
    const problems = failure?.problems;
    for (const problem of Array.isArray(problems) ? problems : [problems]) {
      const reason = text(problem) || text(problem?.message);
      if (reason) { message = reason.split(/\r?\n/,1)[0]; break; }
    }
  }
  return {code, details:failure?.details, direct, message:message || code};
};

/* Build a readable summary from the stored check. Preserve full output as evidence. */
window.describeTaskIssue = function (attempt) {
  if (!attempt?.error && !attempt?.validation_checks?.some(check => ['failed','blocked'].includes(check.status))) return null;
  const failure = window.readTaskFailure(attempt.error);
  const checks = attempt.validation_checks || [];
  const check = checks.find(item => item.status === 'blocked') || checks.find(item => item.status === 'failed');
  const message = failure.message || '执行器未记录具体原因。';
  // Nested output validation problems are not a test transcript.
  const raw = [check?.detail, failure.direct].filter(Boolean).join('\n');
  const counts = /Ran\s+(\d+)\s+tests?/i.exec(raw);
  const failed = /failures=(\d+)/i.exec(raw);
  const errors = /errors=(\d+)/i.exec(raw);
  if (failure.code==='EXECUTION_FAILED' && message === "'format'") {
    return {title:'执行器读取交接文档时中断', detail:'这个版本的执行器把应用交接文档当成 HTTP 接口清单，读取时找不到 format。任务尚未进入代码生成。',
      scope:'task', repair:'保留本次运行已通过的上游交付。按当前任务的验收条件重新执行，并运行本任务的检查。'};
  }
  if (failure.details?.plan_dependency_conflict) {
    return {title:'测试缺少上游文件', detail:message, scope:'plan'};
  }
  if (failure.details?.environment_blocked || check?.status === 'blocked') {
    return {title:'验证环境受阻', detail:message.slice(0,360), scope:'environment'};
  }
  if (check?.kind === 'unit_tests' || counts) {
    const totals = [counts && '共运行 ' + counts[1] + ' 项测试',
      failed && failed[1] + ' 项断言失败', errors && errors[1] + ' 项执行报错'].filter(Boolean);
    return {title:'单元测试未通过', detail:totals.join('，') + (totals.length ? '。' : '请查看本次失败的测试记录。'),
      path:check?.path || failure.details?.path, scope:'task'};
  }
  const firstLine = message.split(/\r?\n/, 1)[0];
  return {title:'任务执行失败', detail:firstLine.slice(0,360), scope:'task'};
};

/* Project conversations assembled from recorded messages, handoffs and run events. */
window.createProjectConversations = function ({el, get, submit, steward, openTaskThread, openVersion, openPlan, openBranch, askSteward, dialog}) {
  const root = el('section', null, 'project-rooms');
  root.setAttribute('aria-label', '项目会话');
  const channels = el('nav', null, 'project-room-list');
  channels.setAttribute('aria-label', '私聊和群聊');
  const column = el('div', null, 'project-room-column');
  const heading = el('header', null, 'project-room-heading');
  const title = el('h2');
  title.tabIndex = -1;
  const line = el('div');
  line.append(title);
  const roundSelect = el('select');
  roundSelect.setAttribute('aria-label', '选择讨论轮次');
  const runSelect = el('select');
  runSelect.setAttribute('aria-label', '选择运行记录');
  heading.append(line, roundSelect, runSelect);
  const thread = el('div', null, 'project-room-thread');
  thread.setAttribute('aria-label', '会话消息');
  thread.tabIndex = 0;
  const composer = el('form', null, 'project-room-composer');
  const suggestion = el('textarea');
  suggestion.rows = 2;
  suggestion.maxLength = 1500;
  const label = el('label');
  const composeLabel = el('span','给当前会话的建议');
  label.append(composeLabel,suggestion);
  const topic = el('select');
  topic.setAttribute('aria-label', '建议适用的议题');
  const output = el('p');
  output.setAttribute('role', 'status');
  const send = el('button', '发送建议');
  send.type = 'submit';
  const controls = el('div', null, 'project-room-controls');
  controls.append(topic, output, send);
  composer.append(label, controls);
  column.append(heading, thread, composer);
  root.append(channels, column);

  let job, active = 'project', shown = '', navKey = '', round = '', selectedRun = '';
  let runKey = '', cursor = 0, eventRows = [], fetching = false, eventError = '', pending = false;
  let runContext = null;
  const drafts = new Map();
  const roomLabels = {project:'项目群聊', steward:'项目主理人', exchange:'组间评审群',
                      handoff:'开发交接群', returns:'审查与返工群', releases:'项目交付'};
  const knownEvents = {
    'run.started':'启动开发', 'task.dispatched':'派发任务', 'task.reused':'复用已批准的产物',
    'artifact.submitted':'提交产物', 'artifact.approved':'审查放行', 'artifact.rejected':'退回修改',
    'task.retry_requested':'重新排队', 'worker.repair_started':'已读取修复上下文', 'task.failed':'执行失败', 'run.completed':'工作流执行完成',
  };
  const stageLabels = {groups:'需求与分组', race:'独立出案', evaluate:'独立评审', merge:'方案整合',
    discussion:'组间收敛', decisions:'规格修订', confirm:'发布规格', plan:'任务编排',
    start:'启动执行', develop:'开发与复核', delivery:'交付'};
  const groupName = id => id + ' 组';
  const isGroup = () => active.startsWith('group:');
  const isRunChannel = () => active === 'handoff' || active === 'returns';
  const name = id => roomLabels[id] || groupName(id.slice(6)) + '群聊';
  const timestamp = time => time ? new Date(typeof time === 'number' ? time * 1000 : time)
    .toLocaleTimeString('zh-CN', {hour:'2-digit', minute:'2-digit'}) : '';
  const sameNote = (a,b) => a.time === b.time && a.text === b.text && a.group_id === b.group_id && a.topic_id === b.topic_id;

  function button(text, callback) {
    const node = el('button', text, 'project-room-ref');
    node.type = 'button';
    node.addEventListener('click', callback);
    return node;
  }
  function message(who, text, opts = {}) {
    if (!text) return;
    const box = el('article', null, 'project-room-message');
    if (who === '你') box.classList.add('is-user');
    if (opts.kind) box.dataset.kind = opts.kind;
    const avatar = el('span', who === '你' ? '你' : who.slice(0, 1), 'project-room-avatar');
    avatar.setAttribute('aria-hidden', 'true');
    const body = el('div');
    const meta = el('p', null, 'project-room-meta');
    meta.append(el('strong', who));
    if (opts.to) meta.append(el('span', '→ ' + opts.to));
    if (opts.time) meta.append(el('span', timestamp(opts.time)));
    body.append(meta, el('p', text, 'project-room-bubble'));
    if (opts.links?.length) {
      const refs = el('div', null, 'project-room-refs');
      refs.append(...opts.links.filter(Boolean));
      body.append(refs);
    }
    if (opts.status) body.append(opts.status);
    box.append(avatar, body);
    thread.append(box);
  }
  function divider(label) {
    thread.append(el('h3', label, 'project-room-divider'));
  }
  function snapshotLink(label, load, render, originalRevision = false) {
    const action = el('details', null, 'project-room-version');
    const summary = el('summary', label);
    const body = el('div');
    action.append(summary, body);
    action.ontoggle = async () => {
      if (!action.open || body.dataset.loaded) return;
      body.dataset.loaded = 'true';
      body.textContent = '正在读取记录…';
      try {
        const snapshot = await load();
        body.replaceChildren();
        render(body, snapshot);
      } catch(error) {
        delete body.dataset.loaded;
        body.textContent = originalRevision && error.message==='服务返回 503。请确认工作台已正常启动后重试。'
          ? '暂时无法读取原版本。可收起后再展开重新读取。' : error.message;
      }
    };
    return action;
  }
  function specLink(version, id, label = '查看方案 v' + version, originalRevision = false) {
    const projectId = job?.project_id;
    const spec = id || job?.discussion?.latest?.id;
    if (!version || !projectId || !spec) return null;
    return snapshotLink(label, () => openVersion(projectId, spec, version), (body, snapshot) => {
      const value = snapshot.specification || snapshot;
      for (const choice of value.decisions || []) {
        body.append(el('strong', choice.id + ' · ' + choice.scope), el('p', choice.choice));
      }
      if (value.notes_markdown) body.append(el('strong', '方案备注'), el('p', value.notes_markdown));
      if (!body.childElementCount) body.append(el('p',value.markdown || '此版本没有已记录的决策。'));
    }, originalRevision);
  }
  function planLink(ref, label, originalRevision = false) {
    if (!ref || !job?.project_id) return null;
    const path = '/api/v2/projects/' + job.project_id + '/plans/' + ref.id + '/versions/' + ref.version;
    return snapshotLink(label + ' · ' + ref.id + ' v' + ref.version, () => get(path), (body, {plan}) => {
      body.append(el('p', '来自方案 v' + plan.spec_ref.version));
      for (const task of plan.tasks) {
        body.append(el('strong', task.id + ' · ' + task.title));
        body.append(el('p', task.completion_condition));
      }
    }, originalRevision);
  }
  function taskLink(id) {
    if (!id || !selectedRun || !job?.project_id) return null;
    const projectId = job.project_id;
    const runId = selectedRun;
    const current = runId === job.run_id;
    return button((current ? '与任务 AI 对话 · ' : '查看历史记录 · ') + id,
      () => openTaskThread(projectId, runId, id, !current));
  }
  function recordedRounds() {
    const data = job?.discussion;
    if (!data) return [];
    const activeRound = data.active;
    const items = data.rounds || [];
    return activeRound?.results ? [...items, activeRound] : items;
  }
  function projectMessages() {
    let prior = '';
    for (const row of job?.events || []) {
      if (row.stage && row.stage !== prior) {
        divider(stageLabels[row.stage] || '项目进展');
        prior = row.stage;
      }
      const version = /方案 v(\d+) 已同步/.exec(row.title)?.[1];
      const links = [specLink(version)];
      if (row.title.startsWith('计划已发布') && job?.summary?.plan_version) links.push(button('打开任务分解', openPlan));
      const detail = row.detail?.trim();
      if (detail && (detail.length>300 || /Traceback|\battempt\//.test(detail))) {
        links.push(snapshotLink('查看事件详情', async () => detail, (body,value)=>body.append(el('pre',value,'task-proof-log'))));
      }
      message('项目进展', [row.title,detail?.length<=300 && !/Traceback|\battempt\//.test(detail) && detail].filter(Boolean).join('\n'), {time:row.time, links});
    }
    renderNotes((job?.discussion?.notes || []).filter(note=>!note.group_id));
    const messages = (job?.messages || []).filter(row=>row.role==='user' || row.role==='steward').slice(-12);
    if (messages.length) divider('与项目主理人的对话');
    for (const row of messages) message(row.role==='user' ? '你' : '项目主理人',row.text,{time:row.time});
  }
  function groupMessages(id) {
    const data = job?.discussion;
    if (!data) return;
    if (!round) {
      const material = data.materials?.[id];
      const proposal = data.drafts?.find(item => item.id === id);
      divider('独立出案');
      for (const idea of material?.ideas || []) message(idea.role || groupName(id), idea.proposal);
      if (material?.challenge) message('组内质疑', material.challenge);
      if (proposal) message(groupName(id), proposal.title + '\n' + proposal.summary, {to:'评审主理人'});
      const review = data.evaluations?.find(item => item.draft_id === id);
      for (const criterion of review?.criteria || []) {
        const name = {value:'价值',feasibility:'可行性',cost:'成本'}[criterion.criterion] || criterion.criterion;
        message('独立评审', name + ' ' + criterion.score + '/5 · ' + criterion.reason, {to:groupName(id)});
      }
    }
    for (const row of recordedRounds().filter(item=>!round || String(item.number)===round)) renderRound(row, id);
    const notes = (data.notes || []).filter(note => (!note.group_id || note.group_id === id) &&
      (!round || note.from_round === Number(round)));
    renderNotes(notes);
  }
  function renderNotes(notes) {
    if (!notes.length) return;
    divider('人工反馈及去向');
    for (const note of notes) {
      const applied = recordedRounds().find(row => row.notes?.some(entry => sameNote(entry, note)));
      const subject = job?.discussion?.topics?.find(entry=>entry.id===note.topic_id)?.question;
      const receipt = applied ? '已列入第 ' + applied.number + ' 轮输入' :
        '已保存，适用第 ' + note.from_round + ' 轮起';
      message('你', [note.text, subject, receipt].filter(Boolean).join('\n'), {
        to:note.group_id ? groupName(note.group_id) : '主理人与各组',
        time:note.time, links:[specLink(applied?.version)],
      });
    }
  }
  function renderRound(row, group) {
    divider('第 ' + row.number + ' 轮' + (row.based_on ? ' · 输入方案 v' + row.based_on : ''));
    for (const result of row.results || []) {
      const votes = result.votes.filter(vote => !group || group === vote.group_id || vote.ask?.to === group);
      if (!votes.length) continue;
      message('讨论议题', result.question);
      for (const vote of votes) {
        const discussion = row.deliberations?.[vote.group_id]?.[result.id];
        if (discussion?.summary) message(groupName(vote.group_id), discussion.summary);
        const choice = result.options?.find(item => item.id === vote.option_id);
        message(groupName(vote.group_id), [choice?.text, vote.reason, '估算牌 ' + (vote.points ?? '？')].filter(Boolean).join('\n'));
        if (vote.ask) {
          message(groupName(vote.group_id), vote.ask.text, {to:groupName(vote.ask.to)});
          const answer = row.answers?.[result.id + '/' + vote.group_id];
          if (answer) message(groupName(vote.ask.to), answer, {to:groupName(vote.group_id)});
        }
      }
      const conclusion = [result.finding, result.discussion].filter(Boolean).join('\n');
      if (conclusion) message('讨论主理人', conclusion, {links:[specLink(row.version)]});
    }
  }
  function unappliedRevision(item) {
    const current=job?.spec_return;
    return job?.status==='failed' && job.stage==='decisions' && !job.run_id &&
      job.error==='方案退回意见已保存，请配置模型后重试，或在方案页修改。' &&
      current?.kind==='revision' && current.pending===true && item?.kind==='revision' && item.pending===true &&
      !current.confirmed_version && !current.revised_version && !current.result_plan &&
      typeof current.handoff_id==='string' && current.handoff_id && item.handoff_id===current.handoff_id &&
      current.spec_id && item.spec_id===current.spec_id &&
      Number.isSafeInteger(current.source_version) && item.source_version===current.source_version &&
      current.source_plan?.id && item.source_plan?.id===current.source_plan.id &&
      Number.isSafeInteger(current.source_plan.version) && item.source_plan.version===current.source_plan.version;
  }
  function returnMessages() {
    const transfers = job?.spec_handoffs || (job?.spec_return ? [job.spec_return] : []);
    if (transfers.length) divider('方案版本与处理回执');
    for (const item of transfers) {
      const revised = item.confirmed_version || item.revised_version;
      const before = item.source_plan?.version ? '计划 v' + item.source_plan.version + ' → ' : '';
      const version = before + '原方案 v' + item.source_version +
        (revised ? ' → 新方案 v' + revised : item.version !== item.source_version ? ' → 待处理草稿 v' + item.version : '');
      const links = [planLink(item.source_plan, '查看原编排',true), specLink(item.source_version,item.spec_id,undefined,true),
        item.version !== item.source_version && !revised ? specLink(item.version,item.spec_id) : null];
      message(['revision','manual_revision','inheritance'].includes(item.kind) ? '你' : '编排复核', version + '\n' + item.reason,
        {kind:'return', to:'方案主理人', time:item.created_at, links});
      const state = item.result_plan ? '规格 v' + item.confirmed_version + ' 已同步到新编排' :
        item.confirmed_version ? '规格 v' + item.confirmed_version + ' 已确认，交回编排' :
        item.revised_version ? (item.kind === 'inheritance' ? '已生成继承草稿 v' : '已修订为方案 v') + item.revised_version + '，等待确认' :
        unappliedRevision(item) ? '修改要求已保存，尚未应用到规格。' :
        item.question || (item.pending ? '已接收，正在按反馈修订。' : '等待在方案页保存修改。');
      message('方案主理人', [state, ...(item.changes || [])].join('\n'),
        {links:[specLink(revised,item.spec_id), planLink(item.result_plan,'查看新编排')]});
    }
    const planReviews = (job?.events || []).filter(row => row.title === '计划被退回，自动修复相关任务');
    if (planReviews.length) divider('编排复核');
    for (const row of planReviews) {
      message('编排复核', row.detail, {kind:'return', to:'任务编排', time:row.time});
    }
  }
  // Only a matching run can inherit the current mode. Older releases may belong to another run.
  function releaseOverview(item) {
    const simulated = !!item.run_id && job?.run_id === item.run_id && job?.summary?.mode === 'mock';
    const files = item.release_files || item.files || [];
    const executable = files.filter(name=>/\.exe$/i.test(name));
    const readyArchive = !!(item.source_archive && item.release_directory && job?.project_id);
    const formats = [readyArchive && '源码 ZIP', executable.length && 'Windows 程序'].filter(Boolean);
    const label = simulated ? '演示记录' : formats.length ? '交付包' : '交付资料';
    const summary = simulated && !formats.length ? '仅有流程文件，不含可运行产品。' :
      formats.length ? '已登记：' + formats.join('、') : '未登记可下载的程序或源码包。';
    return {simulated,files,executable,readyArchive,label,summary};
  }

  function releaseStatus() {
    const status = el('p', '', 'project-room-meta');
    status.setAttribute('role','status');
    return status;
  }
  function releaseLinks(item, status, {includeSource = true} = {}) {
    const files = item.release_files || item.files || [];
    const links = [];
    if (item.release_directory && job?.project_id) {
      const executable = files.filter(name => /\.exe$/i.test(name));
      for (const name of [includeSource && item.source_archive, ...executable].filter(Boolean)) {
        const link = el('a', name === item.source_archive ? '下载源码 ZIP' : '下载 ' + name, 'project-room-ref');
        link.href = '/workspace/projects/' + job.project_id + '/releases/' + item.release_id + '/files/' + encodeURIComponent(name);
        link.download = name;
        link.addEventListener('click',()=>{
          status.textContent = '已向浏览器请求下载 ' + name + '。也可以在交付目录中打开原文件。';
        });
        links.push(link);
      }
    }
    const path = item.release_directory || item.directory;
    if (path) links.push(button('复制交付路径', async () => {
      try {
        await navigator.clipboard.writeText(path);
        status.textContent = '交付目录已复制。';
      } catch {
        status.textContent = '无法自动复制。可以选中目录路径，粘贴到文件资源管理器。';
      }
    }));
    return links;
  }
  const releaseCheckStates = Object.freeze({passed:'通过',failed:'未通过',blocked:'环境受阻',not_run:'未运行'});
  function releaseSection(name) {
    const panel = el('section',null,'wb-release-section');
    panel.setAttribute('aria-label',name);
    panel.append(el('h3',name));
    const content = el('div',null,'wb-release-section-body');
    panel.append(content);
    return {panel,content};
  }
  function readReleaseSection(content, open, read, failureLabel, focusResult = null) {
    let pending=false;
    async function load(event) {
      if(pending || !open())return;
      pending=true;
      const retained=focusResult && event?.currentTarget instanceof HTMLButtonElement ? event.currentTarget : null;
      const waiting = el('p','正在读取…','wb-soft');
      waiting.setAttribute('role','status');
      if(retained){
        retained.setAttribute('aria-disabled','true');
        retained.previousElementSibling?.remove();
        retained.before(waiting);
      }else content.replaceChildren(waiting);
      try {
        const children = await read();
        if (open()) {
          const restore=retained && document.activeElement===retained;
          content.replaceChildren(...children);
          if(restore)focusResult()?.focus({preventScroll:true});
        }
      } catch (error) {
        if (!open()) return;
        const warning = el('p',typeof failureLabel==='function' ? failureLabel(error) : failureLabel,'wb-release-warning');
        warning.setAttribute('role','status');
        if(retained){
          retained.removeAttribute('aria-disabled');
          if(waiting.isConnected)waiting.replaceWith(warning);
        }else{
          const retry = button('重新读取',load);
          retry.classList.add('wb-chip');
          content.replaceChildren(warning,retry);
        }
      } finally {pending=false;}
    }
    return load();
  }
  function evidenceCounts(checks) {
    const nodes = el('ul',null,'wb-check-counts');
    const counts = {};
    for (const check of checks) {
      const status = Object.hasOwn(releaseCheckStates,check.status) || check.status==='no_cases' ? check.status : 'unknown';
      counts[status] = (counts[status] || 0) + 1;
    }
    for (const [status,label] of [...Object.entries(releaseCheckStates),['no_cases','未见通过用例'],['unknown','证据不足或未知状态']]) {
      if (!counts[status]) continue;
      const row = el('li');
      row.dataset.status = status;
      row.dataset.count = String(counts[status]);
      row.append(el('span',label),el('strong',String(counts[status])));
      nodes.append(row);
    }
    return nodes;
  }
  const releaseBehaviorKinds = new Set(['unit_tests','browser','desktop_gui_test']);
  function releaseBehaviorState(check) {
    const detail = typeof check.detail === 'string' ? check.detail.trim() : '';
    const explicitNoTests = /(?:^|\n)\s*Ran 0 tests?\s+in\b/i.test(detail) ||
      /^(?:没有|未)观测到实际通过的(?:行为测试|测试用例|用例)(?:[。？！:：\s]|$)/.test(detail);
    const tapNoTests = /^TAP version \d+\s*$/mi.test(detail) &&
      /^\s*(?:1\.\.0|#\s*(?:tests|pass)\s+0)\s*$/mi.test(detail) &&
      !/^\s*#\s*pass\s+[1-9]\d*\s*$/mi.test(detail);
    if (check.kind==='unit_tests' && ['passed','failed'].includes(check.status) &&
        (explicitNoTests || tapNoTests)) return {...check,status:'no_cases'};
    // Browser probes report a successful browser result, not a subprocess code.
    const browserProbe = check.kind==='browser' && check.exit_code==null;
    if (check.status==='passed' && !browserProbe && check.exit_code!==0) return {...check,status:'unknown'};
    return check;
  }
  function releaseEvidenceGroups(checks) {
    const behavior = checks.filter(check=>releaseBehaviorKinds.has(check.kind)).map(releaseBehaviorState);
    const others = checks.filter(check=>!releaseBehaviorKinds.has(check.kind));
    const parts = [];
    if (behavior.length) {
      parts.push(el('strong','行为测试记录 · '+behavior.length+' 组'),evidenceCounts(behavior));
    } else {
      const noEvidence = others.some(check=>check.kind==='test_environment' && check.status==='blocked') ?
        '测试环境受阻，未取得行为测试结果。' :
        others.some(check=>['test_environment','windows_acceptance_pending'].includes(check.kind) && check.status==='not_run') ?
          '已有未运行记录，未取得行为测试结果。' :
          '没有行为测试结果；语法、入口等检查通过不等于功能通过。';
      parts.push(el('p',noEvidence,'wb-soft'));
    }
    if (others.length) parts.push(el('strong','其他检查 · '+others.length+' 项'),evidenceCounts(others));
    return parts;
  }
  async function readReleaseEvidence(projectId,item,simulated) {
    if (!projectId || !item.run_id || !item.plan_ref?.id || item.plan_ref.version == null) {
      return [el('p','这份交付没有关联可查阅的运行记录。','wb-soft')];
    }
    const ref = item.plan_ref;
    const project = encodeURIComponent(projectId);
    const [run, snapshot] = await Promise.all([
      get('/workspace/projects/' + project + '/runs/' + encodeURIComponent(item.run_id)),
      get('/api/v2/projects/' + project + '/plans/' + encodeURIComponent(ref.id) + '/versions/' +
        encodeURIComponent(ref.version)),
    ]);
    if (run.id!==item.run_id || run.project_id!==projectId ||
        run.plan_ref?.id!==ref.id || run.plan_ref?.version!==ref.version ||
        snapshot.plan?.id!==ref.id || snapshot.plan?.version!==ref.version) {
      return [el('p','运行和交付绑定的计划版本不一致，不能把这份检查当作本版证据。','wb-release-warning')];
    }
    const rows = snapshot.plan.tasks.flatMap(task => {
      const stored = run.tasks[task.id];
      const attempt = stored?.attempts?.at(-1);
      return attempt?.validation_checks?.length ? [{task,attempt,checks:attempt.validation_checks}] : [];
    });
    if (!rows.length) {
      return [el('p',simulated?'本轮为模拟开发，未记录实测结果。':'本版没有记录自动检查，交付完成不等于验证通过。','wb-soft')];
    }
    rows.sort((a,b) => Number(b.checks.some(c=>c.status==='failed' || c.status==='blocked')) -
      Number(a.checks.some(c=>c.status==='failed' || c.status==='blocked')));
    const all = rows.flatMap(row=>row.checks);
    const intro = el('div',null,'wb-release-section-body');
    const recorded = new Set(rows.map(row=>row.task.id));
    const missing = snapshot.plan.tasks.filter(task=>!recorded.has(task.id));
    intro.append(el('strong',rows.length+' / '+snapshot.plan.tasks.length+' 个任务有检查记录 · 共 '+all.length+' 项检查'));
    if (missing.length) {
      const absent = missing.slice(0,5).map(task=>task.id).join('、')+(missing.length>5?' 等 '+missing.length+' 个任务':'');
      intro.append(el('p','最近一次执行未附检查：'+absent,'wb-soft'));
    }
    intro.append(el('p',simulated ? '模拟记录，不作为实测结果。' :
      '下方为最近执行记录，行为测试按组计，不是用例数，也不证明交付包已独立验收。','wb-soft'));
    const overview = el('div',null,'wb-release-section-body');
    if (!simulated) overview.append(...releaseEvidenceGroups(all));
    const list = el('ul',null,'wb-release-checks');
    for (const {task,attempt,checks} of rows) {
      const row = el('li',null,'wb-release-check');
      row.dataset.task = task.id;
      const openTask = button('查看 '+task.id+' 检查记录',()=>openTaskThread(projectId,item.run_id,task.id,true,'evidence',ref));
      openTask.classList.add('wb-link');
      const header = el('div',null,'wb-release-check-head');
      header.append(el('strong',task.id+' · '+task.title),openTask);
      const paths = [...new Set(checks.map(c=>c.path).filter(Boolean))];
      const location = el('p','第 '+attempt.number+' 次执行'+(paths.length?' · '+paths.slice(0,2).join('、'):'')+
        (paths.length>2?' 等 '+paths.length+' 个路径':''),'wb-soft');
      const evidence = el('div',null,'wb-release-section-body');
      evidence.append(...(simulated ? [evidenceCounts(checks)] : releaseEvidenceGroups(checks)));
      row.append(header,location,evidence);
      list.append(row);
    }
    return [intro,simulated ? evidenceCounts(all) : overview,list];
  }
  function releasePdfExample(payload,item,url,status) {
    if (!payload.pdf_example) return null;
    const sample = button('运行示例并下载 PDF',async()=>{
      sample.disabled=true;
      status.textContent='正在临时目录运行本版示例…';
      try {
        const response=await fetch(url+'/example',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
        if(!response.ok){
          const issue=await response.json();
          throw new Error(issue.error?.message || '示例生成失败');
        }
        const link=el('a','下载 PDF');
        link.href=URL.createObjectURL(await response.blob());
        link.download=item.run_id+'-example.pdf';
        link.click();
        setTimeout(()=>URL.revokeObjectURL(link.href),60000);
        status.textContent='已生成本版 PDF 并请求下载。';
      } catch(error) { status.textContent=error.message; }
      finally { sample.disabled=false; }
    });
    const tools=el('div',null,'wb-release-section-body');
    tools.append(el('pre',payload.pdf_example,'project-room-bubble'),sample);
    return tools;
  }
  async function showRelease(item = job?.releases?.[0]) {
    if (!item) return;
    const projectId = job?.project_id;
    const {simulated,files,executable,label,summary} = releaseOverview(item);
    const readyArchive = !simulated && item.source_archive==='source.zip' && files.includes('source.zip') &&
      Boolean(item.release_directory) && /^[a-f0-9]{32}$/.test(projectId || '') &&
      /^[a-f0-9]{16}$/.test(item.release_id || '');
    const {body,close} = dialog(label+' · '+(item.run_id || item.release_id));
    const modal = body.closest('dialog');
    modal.classList.add('wb-release-dialog');
    body.className = 'wb-release';
    const releaseKey = item.release_id || item.run_id;
    modal.addEventListener('close', () => {
      // The home shortcut changes views before opening this dialog; its original button
      // can be hidden by the time native focus restoration runs. Use only this release's card.
      if (!releaseKey || job?.project_id !== projectId || active !== 'releases' ||
          document.querySelector('dialog[open]')) return;
      const focus = document.activeElement;
      if (focus && focus !== document.body && focus !== document.documentElement &&
          focus.isConnected && focus.getClientRects().length) return;
      const target = [...thread.querySelectorAll('[data-release-open]')]
        .find(entry => entry.dataset.releaseOpen === releaseKey && entry.getClientRects().length && !entry.disabled);
      target?.focus();
    }, {once:true});
    const open = () => modal.open && body.isConnected;
    const heading = el('header',null,'wb-release-head');
    const title = body.firstElementChild;
    close.className = 'wb-chip';
    const context = el('div',null,'min-w-0');
    const attribution = [simulated ? '已保存的演示记录' : '已保存的交付记录'];
    if (/^[a-f0-9]{32}$/i.test(projectId || '')) attribution.push('项目 '+projectId.slice(0,8));
    const planRef=item.plan_ref;
    if (/^PLAN-[A-Za-z0-9_-]{1,36}$/.test(planRef?.id || '') &&
        Number.isSafeInteger(planRef?.version) && planRef.version>0) {
      attribution.push('编排 '+planRef.id+' v'+planRef.version);
    }
    const subtitle=el('p',attribution.join(' · '),'wb-soft text-xs break-words');
    subtitle.dataset.releaseAttribution='';
    context.append(title,subtitle);
    heading.append(context,close);
    const main = el('div',null,'wb-release-main');
    const status = releaseStatus();
    const path = item.release_directory || item.directory;
    const actions = el('div', null, 'project-room-refs wb-release-actions');
    actions.append(...releaseLinks(item,status,{includeSource:readyArchive}));
    // Assign no new download target: prioritize the already-authorized download link.
    const downloads = [...actions.children].filter(child=>child.matches('a[download]'));
    const first = downloads.find(link=>/\.exe$/i.test(link.download)) || downloads[0];
    first?.classList.add('wb-release-primary');
    const contents = releaseSection(simulated ? '模拟流程 · 非实测交付' :
      executable.length ? '如何打开 Windows 程序' : readyArchive ? '如何打开源码 ZIP' : '本版资料');
    const checks = releaseSection(simulated ? '模拟验收说明' : '本版验收记录');
    const filesList = el('details',null,'wb-release-disclosure');
    const filePanel = el('ul',null,'wb-release-files');
    filePanel.append(...files.map(name=>el('li',name)));
    filesList.append(el('summary',(simulated ? '流程文件' : '交付目录文件')+' · '+files.length+' 个'),filePanel);
    if (path) {
      const saved = el('p',null,'wb-release-location');
      saved.append(el('span','本地交付目录'),el('code',path));
      filesList.append(saved);
    }
    if (readyArchive || executable.length) contents.panel.append(actions,status);
    else if (path) filesList.append(actions,status);
    main.append(contents.panel,checks.panel,filesList);
    body.append(heading,main);
    if (executable.length) {
      const label = executable.length===1 ? executable[0] : executable.join('、');
      contents.content.append(el('p',label,'wb-release-filename'),
        el('p','下载后在 Windows 中打开。具体启动条件见交付说明。','wb-soft'));
    } else if (!readyArchive) {
      contents.content.append(el('strong',summary),
        el('p',simulated ? '展开下方流程文件可查阅需求、方案和任务记录。需要真实产品时，请使用真实开发模式。' :
          '展开下方文件列表查看已登记的资料。','wb-soft'));
    }
    const loads = [readReleaseSection(checks.content,open,
      ()=>readReleaseEvidence(projectId,item,simulated),'验收记录暂时无法读取。下载和使用说明不受影响。')];
    if (readyArchive) {
      const url = '/workspace/projects/'+encodeURIComponent(projectId)+'/releases/'+encodeURIComponent(item.release_id);
      const archive = executable.length ? el('div',null,'wb-release-archive') : contents.content;
      if (executable.length) filesList.append(archive);
      const sourceLink = downloads.find(link => link.download === item.source_archive);
      const sourceSlot = document.createComment('source-download-slot');
      if(sourceLink)sourceLink.replaceWith(sourceSlot);
      const sameArchive=()=>open() && job?.project_id===projectId &&
        job.releases?.some(release=>release.release_id===item.release_id && release.run_id===item.run_id &&
          release.source_archive===item.source_archive && release.release_directory===item.release_directory);
      let archiveMissing = false;
      const setArchiveMissing = missing => {
        archiveMissing = missing;
        if (!sourceLink) return;
        if (missing) {
          sourceLink.remove();
          if (status.textContent.startsWith('已向浏览器请求下载 ' + item.source_archive + '。'))
            status.textContent = '';
        } else if (!sourceLink.isConnected && sourceSlot.isConnected) {
          sourceSlot.after(sourceLink);
        }
      };
      loads.push(readReleaseSection(archive,sameArchive,async ()=>{
        const payload = await get(url+'/contents');
        const entries=payload?.files;
        if(!Array.isArray(entries) || !Number.isSafeInteger(payload?.count) || payload.count<1 ||
           entries.length!==Math.min(payload.count,100) ||
           !entries.every(name=>typeof name==='string' && name.trim()) || typeof payload.readme!=='string') {
          throw new Error('源码 ZIP 内容尚未确认。');
        }
        if(sameArchive())setArchiveMissing(false);
        const start = entries.find(name=>/^index\.html?$/i.test(name)) ||
          entries.find(name=>/^(?:web|public|dist)\/index\.html?$/i.test(name));
        const intro = el('div',null,'wb-release-section-body');
        if (!executable.length) {
          if (start) intro.append(el('p',start,'wb-release-filename'),
            el('p','下载并解压源码 ZIP，在浏览器中打开此文件。若项目需要本地服务，先按使用说明启动。','wb-soft'));
          else intro.append(el('p','下载并解压源码 ZIP，再按使用说明启动项目。','wb-soft'));
        }
        const paths = el('details',null,'wb-release-disclosure');
        const names = el('ul',null,'wb-release-files');
        names.append(...entries.map(name=>el('li',name)));
        const count = Number.isInteger(payload.count) ? payload.count : entries.length;
        const label = '源码包内文件 · '+count+' 个'+(entries.length<count?'，显示前 '+entries.length+' 个':'');
        paths.append(el('summary',label),names);
        const guide = el('details',null,'wb-release-disclosure wb-release-guide');
        const example = releasePdfExample(payload,item,url,status);
        guide.append(el('summary','使用说明（项目生成）'));
        if (payload.readme) guide.append(el('pre',payload.readme,'project-room-bubble max-h-64 overflow-auto text-xs'));
        if (example) guide.append(example);
        // Keep details next to their subject without replacing usable entry/download controls.
        if (open()) {
          main.querySelector('.wb-release-archive-details')?.remove();
          const metadata = el('div',null,'wb-release-archive-details');
          if (payload.readme || example) metadata.append(guide);
          metadata.append(paths);
          filesList.before(metadata);
        }
        return intro.childElementCount ? [intro] : [];
      },error=>{
        if (error.httpStatus===404) {
          setArchiveMissing(true);
          return '找不到源码 ZIP。将原文件放回交付目录后，重新读取。';
        }
        return archiveMissing
          ? '暂时无法确认源码 ZIP 是否已恢复。请重新读取。'
          : '暂时无法确认源码 ZIP，下载入口尚未开放。请重新读取。';
      },()=>sourceLink?.isConnected ? sourceLink : close));
    }
    await Promise.all(loads);
  }
  function releaseMessages() {
    for (const item of job?.releases || []) {
      const path = item.release_directory || item.directory;
      const description = [item.run_id || '历史交付', item.spec_ref && '方案 v' + item.spec_ref.version,
        item.plan_ref && '编排 ' + item.plan_ref.id + ' v' + item.plan_ref.version].filter(Boolean).join(' · ');
      const {label,summary,simulated,files} = releaseOverview(item);
      const status = releaseStatus();
      const launch = button('打开这版'+label,()=>showRelease(item));
      launch.dataset.releaseOpen = item.release_id || item.run_id || '';
      const links = [launch,...releaseLinks(item,status,{includeSource:false}),
        specLink(item.spec_ref?.version, item.spec_ref?.id), planLink(item.plan_ref, '查看交付编排')];
      const metadata = [path, item.source_archive && '源码包 ' + item.source_archive,
        files.length && '文件 ' + files.join('、'),
        item.git_commit && '交付提交 ' + item.git_commit, item.baseline && '基于提交 ' + item.baseline].filter(Boolean);
      if (metadata.length) {
        const details = el('details',null,'project-room-version');
        const body = el('div');
        body.append(...metadata.map(line=>el('p',line)));
        details.append(el('summary','目录与版本信息'),body);
        links.push(details);
      }
      message(simulated ? '模拟流程' : '交付主理人', [summary,description].join('\n'), {links,status});
    }
  }
  function runMessages() {
    if (eventError) message('读取运行记录', eventError);
    if (!runContext) return;
    const {run, plan} = runContext;
    const current = selectedRun === job.run_id;
    const reviewing = active === 'returns';
    const latest = new Map();
    const repairs = new Map();
    const notes = new Map();
    const relevant = new Set(['artifact.rejected','artifact.approved','task.failed','task.retry_requested']);
    for (const row of eventRows) {
      if (row.task_id && relevant.has(row.type)) latest.set(row.task_id, row);
      if (row.type === 'worker.repair_started') repairs.set(row.attempt_id, row.payload);
      if (row.type === 'task.retry_requested' && row.payload?.note) notes.set(row.seq, row.payload.note);
    }
    const labels = {ready:'可派发',running:'正在开发',review:'待审查',done:'已通过',failed:'失败',
      waiting:'等待前置任务',blocked:'等待上游修复',input_required:'等待补充信息',cancelled:'已停止'};
    const rank = {failed:0, review:1, running:2, ready:3, input_required:4, done:5};
    const entries = plan.tasks.map(definition => ({definition, task:run.tasks[definition.id]}))
      .filter(({definition,task}) => task && (reviewing
        ? ['failed','review'].includes(task.state) || latest.has(definition.id)
        : !['waiting','blocked'].includes(task.state)))
      .sort((a,b) => (rank[a.task.state] ?? 6) - (rank[b.task.state] ?? 6));
    const intro = current ? (reviewing ? '先处理失败和待审查的任务。' : '打开任务即可追问、查看交付和提交修复要求。')
      : '正在查看历史运行。切换到当前运行即可跟进新的修复。';
    divider(selectedRun + ' · 计划 v' + run.plan_ref.version + (current ? '' : ' · 历史'));
    thread.append(el('p',intro,'project-room-empty'));
    if (!entries.length) thread.append(el('p',reviewing ? '这次运行还没有审查或返工记录。' : '这次运行尚未派发任务。','project-room-empty'));
    for (const {definition,task} of entries) {
      const id = definition.id;
      const row = latest.get(id);
      const payload = row?.payload || {};
      const source = payload.verification_task_id || payload.integration_task_id || payload.development_task_id;
      const attempt = task.attempts.at(-1);
      const issue = task.state === 'failed' ? window.describeTaskIssue(attempt) : null;
      const finding = run.findings?.find(item=>item.code==='TASK_FAILED' && item.ref_id===id);
      const affected = (finding?.affected_task_ids || payload.affected_task_ids || []).filter(item=>item!==id);
      const parts = [issue ? issue.title + '。' + issue.detail :
        row?.type === 'artifact.rejected' ? '审查已退回。' + (payload.note || '等待修订。') :
        task.state === 'review' ? '产物已经提交，等待审查。' :
        task.state === 'done' && task.reused_from ? '沿用之前已批准的产物。' :
        row?.type === 'task.retry_requested' && payload.note ? '已提交修复要求。' + payload.note :
        definition.outputs.map(item=>item.path).filter(Boolean).join('、')];
      if (attempt?.number > 1) parts.push('已执行 ' + attempt.number + ' 次');
      const repair = repairs.get(attempt?.id);
      if (repair?.candidate_attempt_id) parts.push('沿用 ' + repair.candidate_attempt_id + ' 的候选代码继续修复');
      const repairNote = notes.get(repair?.note_event);
      if (repairNote) parts.push('本次收到的修复要求：' + repairNote);
      if (source) {
        const versions = Object.entries(payload.versions || {}).map(([out,v])=>out+' v'+v);
        parts.push('由 ' + source + ' 退回' + (versions.length ? ' · 原产物 ' + versions.join('、') : ''));
      }
      if (affected.length) parts.push('等待修复的后续任务 ' + affected.join('、'));
      if (!parts[0]) parts[0] = labels[task.state] || '等待任务更新';
      message(id + ' · ' + definition.title + ' · ' + (labels[task.state] || '待更新'),
        parts.filter(Boolean).join('\n'), {kind: issue || source ? 'return' : '', time:row?.created_at, links:[taskLink(id)]});
    }
  }
  function feedbackMode() {
    if (!job) return '';
    const discussion = job.discussion;
    const discussing = active === 'exchange' || isGroup();
    const canSuggest = !!discussion && ['race','evaluate','merge','discussion'].includes(job.stage) &&
      !['completed','cancelled'].includes(job.status);
    if (canSuggest && (active==='project' || discussing)) return 'suggest';
    if (active==='project') return 'ask';
    const version = recordedRounds().find(row=>String(row.number)===round)?.version || discussion?.latest?.version;
    return discussing && version ? 'fork' : '';
  }
  function setChannel(id) {
    active = id; round = ''; output.textContent = '';
    const draft = drafts.get(active);
    suggestion.value = draft?.text || '';
    shown = ''; build(true);
  }
  function updateRuns() {
    const runs = new Map((job?.runs || []).map(row => [row.id, row]));
    const ids = [...new Set([job?.run_id, ...runs.keys(), ...(job?.spec_handoffs || []).map(row => row.source_run)].filter(Boolean))];
    const key = JSON.stringify([ids, job?.run_id, ...runs.values()]);
    if (runSelect.dataset.key !== key) {
      runSelect.dataset.key = key;
      if (!ids.includes(selectedRun)) selectedRun = ids[0] || '';
      runSelect.replaceChildren(...ids.map(id => {
        const run = runs.get(id);
        return new Option(id + (run ? ' · ' + run.plan_id + ' v' + run.plan_version : '') +
          (id===job?.run_id ? ' · 当前运行' : ''), id);
      }));
      runSelect.value = selectedRun;
    }
    runSelect.hidden = !isRunChannel() || ids.length < 2;
  }
  async function fetchEvents() {
    if (root.hidden || !root.isConnected || !isRunChannel() || !job?.project_id || !selectedRun || fetching) return;
    const projectId = job.project_id;
    const runId = selectedRun;
    const key = projectId + '/' + runId;
    if (key !== runKey) {runKey = key; cursor = 0; eventRows = []; runContext = null; eventError = ''; build(false);}
    fetching = true;
    try {
      const base = '/workspace/projects/' + projectId + '/runs/' + runId;
      if (!runContext || runId === job.run_id) {
        const run = await get(base);
        if (job?.project_id + '/' + selectedRun !== key) return;
        const ref = run.plan_ref;
        const plan = runContext?.plan || (await get('/api/v2/projects/' + projectId + '/plans/' +
          ref.id + '/versions/' + ref.version)).plan;
        if (job?.project_id + '/' + selectedRun !== key) return;
        runContext = {run,plan};
      }
      let page;
      do {
        page = await get('/api/v2/projects/' + projectId + '/runs/' + runId + '/events?after=' + cursor + '&limit=100');
        if (job?.project_id + '/' + selectedRun !== key) return;
        eventRows.push(...page.items.filter(item => knownEvents[item.type]));
        const next = page.next_after;
        if (next <= cursor) break;
        cursor = next;
      } while (page.has_more);
      eventError = '';
    } catch(error) {
      if (job?.project_id + '/' + selectedRun === key) eventError = error.message;
    } finally {
      fetching = false;
      if (!root.hidden && isRunChannel()) build(false);
    }
  }
  function build(load) {
    const groups = job?.groups || [];
    const key = groups.map(group=>group.id).join('|')+'|'+active;
    if (navKey !== key) {
      navKey = key;
      channels.replaceChildren();
      for (const [label,ids] of [['项目',['project','steward']],
        ['方案讨论',[...groups.map(group=>'group:'+group.id),'exchange']],
        ['开发交接',['handoff','returns','releases']]]) {
        channels.append(el('h3', label));
        for (const id of ids) {
          const item = button(name(id), ()=>setChannel(id));
          item.setAttribute('aria-pressed',String(id===active));
          channels.append(item);
        }
      }
    }
    updateRuns();
    title.textContent = name(active);
    if (steward.parentNode === column) steward.hidden = active !== 'steward';
    thread.hidden = active === 'steward';
    const discussing = active === 'exchange' || isGroup();
    const rounds = discussing ? recordedRounds() : [];
    const roundKey = rounds.map(row=>row.number).join(',');
    if (roundSelect.dataset.key !== roundKey) {
      roundSelect.dataset.key = roundKey;
      roundSelect.replaceChildren(new Option('全部轮次',''),...rounds.map(row=>new Option('第 '+row.number+' 轮',String(row.number))));
    }
    roundSelect.value = round;
    roundSelect.hidden = !rounds.length;
    const mode = feedbackMode();
    composer.hidden = !mode;
    composeLabel.textContent = mode==='ask' ? '问项目主理人' : mode==='fork' ? '基于这一版提出新的讨论方向' : '给当前会话的建议';
    suggestion.placeholder = mode==='ask' ? '例如：哪些任务还在等修复？' :
      mode==='fork' ? '描述要重新讨论的决定。新分支会保留这版作为起点。' :
      isGroup() ? '仅发送给 ' + groupName(active.slice(6)) : '发送给主理人和参与讨论的各组';
    send.textContent = mode==='ask' ? '发送问题' : mode==='fork' ? '开启讨论分支' : '发送建议';
    send.disabled = pending || !suggestion.value.trim();
    suggestion.disabled = pending;
    topic.hidden = mode!=='suggest';
    const topics = job?.discussion?.topics || [];
    const topicsKey = JSON.stringify(topics.map(item=>[item.id,item.question]));
    if (topic.dataset.key !== topicsKey) {
      topic.dataset.key = topicsKey;
      topic.replaceChildren(new Option('整个方案',''),...topics.map(item=>new Option(item.question,item.id)));
    }
    topic.value = drafts.get(active)?.topic || '';
    const fingerprint = JSON.stringify([active, round, job?.id, job?.events, job?.spec_return, job?.spec_handoffs,
      job?.discussion, job?.messages, job?.releases, active==='returns' && Boolean(unappliedRevision(job?.spec_return)), selectedRun, runContext?.run.revision, eventRows.length, eventError]);
    if (shown !== fingerprint) {
      shown = fingerprint;
      const bottom = thread.scrollHeight-thread.scrollTop-thread.clientHeight<40;
      const top = thread.scrollTop;
      thread.replaceChildren();
      if (active === 'project') projectMessages();
      else if (active === 'releases') releaseMessages();
      else if (isGroup()) groupMessages(active.slice(6));
      else if (active === 'exchange') {
        for (const row of rounds.filter(item=>!round || String(item.number)===round)) renderRound(row);
        renderNotes((job?.discussion?.notes || []).filter(note=>!note.group_id && (!round || note.from_round===Number(round))));
      } else if (isRunChannel()) {
        if (active === 'returns') returnMessages();
        if (runKey === job?.project_id + '/' + selectedRun) runMessages();
      }
      if (!thread.childElementCount) thread.append(el('p', job ? '这一步还没有可查看的记录。' :
        '请在主理人会话里发出需求，流程启动后会显示记录。', 'project-room-empty'));
      thread.scrollTop = bottom ? thread.scrollHeight : top;
    }
    if (load) void fetchEvents();
  }
  roundSelect.onchange = () => {round = roundSelect.value; build(false);};
  runSelect.onchange = () => {selectedRun = runSelect.value; build(true);};
  suggestion.oninput = topic.onchange = () => {
    drafts.set(active, {text:suggestion.value, topic:topic.value});
    send.disabled = pending || !suggestion.value.trim();
  };
  composer.onsubmit = async event => {
    event.preventDefault();
    const text = suggestion.value.trim();
    const mode = feedbackMode();
    if (!text || !job || pending || !mode) return;
    const id = job.id;
    const channel = active;
    pending = true; output.textContent = mode==='ask' ? '主理人正在回复…' : '正在保存…'; build(false);
    try {
      const version = recordedRounds().find(row=>String(row.number)===round)?.version || job.discussion?.latest?.version;
      const result = mode==='ask' ? await askSteward(id,'查询当前项目：' + text.replace(/[?？]$/,'') + '？') :
        await submit(id, mode==='fork'
          ? {action:'fork',version,text:(isGroup() ? groupName(channel.slice(6)) + ' · ' : '') + text,
             expected_revision:job.discussion.revision}
          : {action:'suggest',text,group_id:isGroup()?channel.slice(6):null,
             topic_id:topic.value || null,expected_revision:job.discussion.revision});
      if (job?.id === id) {
        drafts.delete(channel);
        if (channel === active) {
          suggestion.value = '';
          const receipt = result.discussion?.notes?.at(-1);
          output.textContent = mode==='ask' ? '主理人的答复已加入会话。' : mode==='fork' ? '讨论分支已创建。' :
            '已记录' + (receipt?.from_round ? ' · 第 ' + receipt.from_round + ' 轮起使用' : '');
        }
      }
      if (mode==='fork' && active===channel && job?.id===id) {
        const child = result.discussion?.branches?.at(-1)?.job_id;
        if (child) await openBranch(child);
      }
    } catch(error) {
      if (job?.id === id && channel === active) output.textContent = error.message;
    } finally {
      pending = false; build(false);
    }
  };
  return {
    root, channel:setChannel, showRelease,
    reveal() {
      title.focus({preventScroll:true});
      title.scrollIntoView({block:'nearest'});
    },
    mountSteward() {column.append(steward); build(true);},
    render(value) {
      if (job?.id !== value?.id) {
        selectedRun = ''; runKey = ''; cursor = 0; eventRows = []; runContext = null; roundsReset();
      }
      job = value;
      build(true);
    },
  };
  function roundsReset() {
    round = ''; shown = ''; suggestion.value = ''; drafts.clear(); output.textContent = '';
    runSelect.dataset.key = ''; eventError = '';
    if (isGroup()) active = 'project';
  }
};
