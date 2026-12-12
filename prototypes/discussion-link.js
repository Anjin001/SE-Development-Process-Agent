/* Live Planning Poker board for the steward workflow. */
window.createDiscussionLink = function ({submit, pause, loadVersion, openJob, openDocument, inspector, onInspect, onClose}) {
  const root = document.createElement('section');
  root.className = 'dp-board';
  root.hidden = true;
  root.setAttribute('aria-label', '方案讨论工作台');
  const labels = {draft:'小组草案', human:'人工新增', steward:'综合备选', baseline:'原方案'};
  let current, shown, selectedNode = '', selectedRound = 0, selectedTopic = '', busy = false;
  let selectedVersion = null, historical = null, versionError = '';
  let expanded = false, targetGroup = '';
  let comparison = null, branchDraft = '', showFork = false;

  function node(tag, value, classes) {
    const result = document.createElement(tag);
    if (value != null) result.textContent = value;
    if (classes) result.className = classes;
    return result;
  }

  function button(label, handle, primary = false) {
    const item = node('button', label, primary ? 'dp-button dp-primary' : 'dp-button');
    item.type = 'button';
    item.addEventListener('click', handle);
    return item;
  }

  function field(label, input) {
    const wrap = node('label', label, 'dp-field');
    input.setAttribute('aria-label', label);
    wrap.append(input);
    return wrap;
  }

  function options(select, items, value) {
    select.replaceChildren(...items.map(([id, name]) => {
      const option = node('option', name);
      option.value = id;
      return option;
    }));
    select.value = value;
  }

  function list(container, rows, render) {
    for (const row of rows) container.append(render(row));
  }

  const header = node('header', null, 'dp-header');
  const heading = node('h2','方案版本');
  const version = node('strong', '', 'dp-version');
  const status = node('span', '', 'dp-muted');
  status.setAttribute('aria-live', 'polite');
  const badgeRow = node('div', null, 'dp-badge-row');
  badgeRow.append(version, status);
  const overall = button('给整个项目提建议', () => {
    selectedTopic = ''; targetGroup = ''; showNode('version'); suggestion.focus();
  });
  const readLatest = button('方案正文 →', () => openDocument(current.project_id), true);
  header.append(heading, badgeRow, overall, readLatest);
  const history = node('nav', null, 'dp-history');
  history.setAttribute('aria-label', '方案版本图');
  history.className = 'dp-version-map';
  const body = node('div', null, 'dp-body');
  body.hidden = true;
  const details = node('section', null, 'dp-detail');
  details.setAttribute('aria-label', '讨论节点详情');
  const side = node('aside', null, 'dp-human');
  side.setAttribute('aria-label', '人工操作');
  side.append(node('h3', '反馈与推进'));
  const topicSelect = node('select');
  topicSelect.onchange = () => { selectedTopic = topicSelect.value; paint(true); };
  const recipient = node('select');
  recipient.onchange = () => { targetGroup = recipient.value; };
  const suggestion = node('textarea');
  suggestion.rows = 3;
  suggestion.maxLength = 1500;
  suggestion.placeholder = '例如：停用设备时需要区分未开始和已开始的预约。';
  const suggestButton = button('发送建议', () => act('suggest', {topic_id:selectedTopic || null, group_id:targetGroup || null, text:suggestion.value},
    () => { suggestion.value = ''; }));
  const error = node('p', '', 'dp-error');
  error.setAttribute('role', 'alert');
  const intervention = node('div', null, 'dp-intervention');
  const pendingHint = node('p', '', 'dp-muted');
  const settings = node('details', null, 'dp-settings');
  const pauseBetween = node('input');
  pauseBetween.type = 'checkbox';
  const roundLimit = node('input');
  roundLimit.type = 'number';
  roundLimit.min = '1';
  roundLimit.max = '5';
  const saveSettings = button('保存讨论设置', () => act('settings', {rounds:Number(roundLimit.value), pause:pauseBetween.checked}));
  const syncSpec = button('同步评审页的新版本', () => act('sync_spec'));
  settings.append(node('summary', '轮次与推进方式'), field('轮数上限', roundLimit),
    field('每轮同步后暂停', pauseBetween), saveSettings, syncSpec);
  const primary = button('', () => act('advance'), true);
  const pauseButton = button('暂停讨论', pause);
  const editButton = button('修改议题或决定', openEditor);
  const controls = node('div', null, 'dp-controls');
  controls.append(primary, pauseButton, editButton);
  const adviceList = node('div', null, 'dp-advice');
  side.append(controls, field('发送给', recipient), field('建议适用的议题', topicSelect), field('给讨论补充建议', suggestion), suggestButton,
    pendingHint, intervention, settings, error, adviceList);
  body.append(details, side);
  const desk = node('div', null, 'dp-desk');
  const canvas = node('section',null,'dp-canvas');
  history.tabIndex = 0;
  const tools = node('div',null,'dp-canvas-tools');
  tools.setAttribute('aria-label','画布缩放与定位');
  let drag;
  history.addEventListener('pointerdown',event=>{
    if(event.pointerType==='touch' || event.button!==0 || event.target.closest('button'))return;
    drag={id:event.pointerId,x:event.clientX,y:event.clientY,left:history.scrollLeft,top:history.scrollTop};
    history.setPointerCapture(event.pointerId);
    history.classList.add('dp-panning');
  });
  history.addEventListener('pointermove',event=>{
    if(drag?.id!==event.pointerId)return;
    history.scrollLeft=drag.left+drag.x-event.clientX;
    history.scrollTop=drag.top+drag.y-event.clientY;
  });
  history.addEventListener('lostpointercapture',()=>{
    drag=null;
    history.classList.remove('dp-panning');
  });
  let zoom=1;
  const resetZoom=button('100%',()=>scale(1));
  function scale(value) {
    zoom=Math.max(.6,Math.min(1.6,Math.round(value*10)/10));
    history.style.setProperty('--canvas-zoom',zoom);
    resetZoom.textContent=Math.round(zoom*100)+'%'; requestAnimationFrame(drawEdges);
  }
  resetZoom.setAttribute('aria-label','重置缩放');
  const findLatest=button('定位最新版',()=>{
    history.querySelector('.dp-version-node[data-latest="true"]')?.scrollIntoView({inline:'center',block:'nearest'});
  });
  tools.append(button('缩小',()=>scale(zoom-.1)),resetZoom,button('放大',()=>scale(zoom+.1)),findLatest);
  canvas.append(history,tools); desk.append(canvas);
  (inspector || desk).append(body);
  root.append(header, desk);

  function showNode(key, round = 0) {
    expanded = true;
    selectedNode = key;
    selectedRound = round;
    selectedVersion = null;
    comparison = null;
    paint(true);
    onInspect?.();
  }

  async function showVersion(mark, tab='exchange', round=0) {
    const job = current;
    expanded = true;
    comparison = null;
    selectedVersion = mark;
    selectedNode = tab;
    selectedRound = round;
    historical = null;
    versionError = '';
    paint(true);
    onInspect?.();
    try {
      const value = await loadVersion(job.project_id, job.discussion.latest.id, mark.version);
      if (current?.id === job.id && selectedVersion === mark) historical = value;
    } catch (err) {
      if (current?.id === job.id && selectedVersion === mark) versionError = err.message;
    } finally {
      if (current?.id === job.id && selectedVersion === mark) paint(true);
    }
  }

  async function act(action, payload = {}, after = null) {
    if (busy || !current?.discussion) return;
    const jobId = current.id;
    busy = true;
    error.textContent = '';
    updateControls();
    try {
      const value = await submit(jobId, {action, ...payload, expected_revision:current.discussion.revision});
      if (current?.id === jobId && after) after(value);
    } catch (err) {
      if (current?.id === jobId) error.textContent = err.message;
    } finally {
      busy = false;
      updateControls();
    }
  }

  function activeNode() {
    if (current.discussion.step === 'preparing') return current.stage === 'merge' ? 'agenda' : 'source';
    return ({agenda:'agenda', vote:'vote', discuss:'discuss', checkpoint:'version', handoff:'version'})[current.discussion.step];
  }

  function updateControls() {
    const data = current?.discussion;
    if (!data) return;
    const editable = ['groups','race','evaluate','merge','discussion'].includes(current.stage) &&
      !['completed','cancelled'].includes(current.status);
    const ready = current.stage === 'discussion' && ['gate','failed','paused'].includes(current.status);
    const pending = data.topics.filter(topic => !topic.resolved).length;
    const exhausted = pending > 0 && data.rounds.length >= current.settings.discussion_rounds && !data.active;
    const between = ready && !data.active;
    primary.hidden = !ready;
    primary.disabled = busy || exhausted;
    primary.textContent = data.active ? '继续当前轮' : !pending ? '确认并交接方案' :
      data.rounds.length ? '发起下一轮' : '开始第一轮';
    pauseButton.hidden = current.stage !== 'discussion' || current.status !== 'running';
    pauseButton.disabled = busy;
    editButton.hidden = !editable || !data.latest;
    editButton.disabled = busy || !between;
    editButton.title = between ? '' : '在轮次开始前或结果同步后修改';
    topicSelect.disabled = !editable || busy;
    suggestion.disabled = !editable || busy;
    suggestButton.disabled = !editable || busy;
    readLatest.hidden = !data.latest; overall.hidden = !editable; recipient.disabled = !editable || busy;
    settings.hidden = !editable;
    saveSettings.disabled = busy;
    syncSpec.hidden = !ready;
    syncSpec.disabled = busy;
    pendingHint.textContent = exhausted ? '讨论已到设定轮数。可以在「议题」里选定做法，或在「轮次与推进方式」中追加一轮。' :
      data.active ? '当前轮牌面已锁定，刚提交的建议会用于下一轮。' :
      editable && data.mode === 'mock' ? '离线演示会保留建议。可补充候选做法，查看下一轮的变化。' :
      editable ? '建议会保留在讨论记录，并用于后续出牌。' : '历史方案和讨论记录可查阅。';
    intervention.hidden = !between;
    for (const trigger of intervention.querySelectorAll('button')) trigger.disabled = busy;
  }

  function openEditor() {
    const topics = current.discussion.topics;
    if (!selectedTopic) selectedTopic = (topics.find(topic => !topic.resolved) || topics[0])?.id || '';
    paint(true);
    const editor = intervention.querySelector('details');
    if (!editor) return;
    editor.open = true;
    editor.querySelector('select')?.focus();
  }

  function sourcePanel(data) {
    const container = node('div', null, 'dp-source');
    if (selectedVersion && !historical) { container.append(node('p', versionError || '正在读取当时的小组方案…')); return container; }
    if (!current.groups.length) container.append(node('p', '正在准备分组与需求快照。', 'dp-muted'));
    for (const group of current.groups) {
      const draft = (selectedVersion ? historical.drafts : data.drafts).find(row => row.id === group.id);
      const material = !selectedVersion && data.materials[group.id];
      const review = (selectedVersion ? historical.evaluations : data.evaluations).find(row => row.draft_id === group.id);
      const card = node('details', null, 'dp-card');
      card.open = current.groups.length === 1;
      card.append(node('summary', group.id + ' 组 · ' + group.focus), node('p', selectedVersion ? '此版本保存的小组草案' : group.step, 'dp-muted'));
      if (group.prompt) card.append(node('p', '路线：' + group.prompt, 'dp-muted'));
      for (const idea of material?.ideas || []) {
        card.append(node('strong', idea.role), node('p', idea.proposal), node('p', '风险：' + idea.risk, 'dp-muted'));
      }
      if (material?.challenge) card.append(node('p', '组内质疑：' + material.challenge));
      if (draft) {
        card.append(node('h4', draft.title), node('p', draft.summary));
        list(card, draft.claims, claim => node('p', claim.id + ' · ' + claim.text + '（' + claim.requirement_ids.join('、') + '）'));
      }
      if (review) list(card, review.criteria, row => node('p',
        ({value:'价值',feasibility:'可行性',cost:'成本'}[row.criterion] || row.criterion)
        + ' ' + row.score + '/5 · ' + row.reason, 'dp-muted'));
      card.append(groupFeedback(group.id));
      container.append(card);
    }
    return container;
  }

  function groupFeedback(id) {
    const wrap = node('div', null, 'dp-stack');
    const editable = !selectedVersion && ['race','evaluate','merge','discussion'].includes(current.stage) &&
      !['completed','cancelled'].includes(current.status);
    if (!editable) return wrap;
    wrap.append(button('反馈给 ' + id + ' 组', () => {
      targetGroup = id; recipient.value = id; suggestion.focus();
    }));
    return wrap;
  }

  function exchangePanel(data, round) {
    const record = round;
    const container = node('div', null, 'dp-stack');
    for (const result of record?.results || []) {
      const card = node('article', null, 'dp-card');
      card.append(node('h4', result.question));
      for (const vote of result.votes) {
        const report = record.deliberations?.[vote.group_id]?.[result.id];
        if (report) {
          card.append(node('strong', vote.group_id + ' 组 · 读完其他小组后'),
            node('p', report.summary));
          const sources = result.options.filter(option => report.source_option_ids.includes(option.id));
          if (sources.length) {
            const refs = node('details', null, 'dp-card');
            refs.append(node('summary', '查看该组引用的做法'));
            list(refs, sources, option => node('p', option.groups.map(id=>id + ' 组').join('、') + ' · ' + option.text));
            card.append(refs);
          }
        }
        const choice = result.options.find(o => o.id === vote.option_id);
        const event = node('article', null, 'dp-thread');
        event.append(node('strong',vote.group_id + ' 组 · ' + (choice ? '支持的做法' : '尚未选定')), node('p',choice?.text || vote.reason));
        if (choice) event.append(node('small',vote.reason));
        card.append(event);
        if (vote.ask) {
          const question = node('article', null, 'dp-thread dp-question');
          question.append(node('strong',vote.group_id + ' 组 → ' + vote.ask.to + ' 组 · 追问'), node('p',vote.ask.text));
          card.append(question);
          const answer = record.answers?.[result.id + '/' + vote.group_id];
          card.append(node('strong',vote.ask.to + ' 组 · ' + (answer ? '回应' : '等待回应')));
          if (answer) card.append(node('p',answer));
        }
      }
      const reveal = node('div',null,'dp-reveal');
      reveal.append(node('strong','第 ' + record.number + ' 轮 · 已翻牌'));
      for (const vote of result.votes) reveal.append(node('span',vote.group_id + '  ' + (vote.points ?? '？')));
      card.append(reveal, node('p',result.finding,'dp-muted'));
      if (!selectedVersion) card.append(button('反馈这个议题', () => targetTopic(result.id)));
      if (result.discussion) card.append(node('strong', '主理人归纳'), node('p', result.discussion));
      container.append(card);
    }
    if (!container.childElementCount) container.append(node('p', selectedVersion ? '这个版本没有已公开的讨论。' : data.active ? '各组独立出牌中，已提交 ' + data.active.submitted.length + '/' + current.groups.length + ' 组。' : '各组交牌后会在这里公开取舍和投票理由。'));
    const feedback = node('div', null, 'dp-controls');
    for (const group of current.groups) feedback.append(groupFeedback(group.id));
    container.append(feedback);
    return container;
  }

  function branchPanel(data, versionNumber) {
    const panel = node('div',null,'dp-card');
    panel.append(node('h4','探索其他做法'));
    if (data.parent) panel.append(button('返回父方案 v' + data.parent.version, () => openJob(data.parent.job_id)));
    if (!showFork) panel.append(button('从这版开分支', () => {showFork = true; paint(true);}));
    else {
      const input = node('textarea');
      input.rows = 2;
      input.maxLength = 500;
      input.value = branchDraft;
      input.oninput = () => {branchDraft = input.value;};
      panel.append(field('想试哪种做法？', input), button('创建分支', () => act('fork',
        {version:versionNumber,text:input.value}, value => {
          showFork = false; branchDraft = ''; openJob(value.discussion.branches.at(-1).job_id);
        }), true), button('取消', () => {showFork = false; branchDraft = ''; paint(true);}));
    }
    for (const branch of (data.branches || []).filter(item=>item.version === versionNumber)) {
      const line = node('div',null,'dp-controls');
      line.append(node('span',branch.title), button('打开分支',()=>openJob(branch.job_id)),
        button('与主线对比', () => act('compare_branch',{branch_id:branch.job_id}, value => {
          comparison = {branchId:branch.job_id, ...value, selected:new Set()}; paint(true);
        })));
      panel.append(line);
    }
    if (comparison) {
      panel.append(node('strong','主线 v' + comparison.main_version + ' 与分支 v' + comparison.branch_version));
      if (!comparison.changes.length) panel.append(node('p','共同议题里没有新的分支定案可以采纳。'));
      for (const row of comparison.changes) {
        const choice = node('input');
        choice.type = 'checkbox';
        choice.checked = comparison.selected.has(row.id);
        choice.onchange = () => {if(choice.checked) comparison.selected.add(row.id); else comparison.selected.delete(row.id);};
        const card = node('article',null,'dp-card');
        card.append(node('strong',row.question), node('p','分叉时 · ' + (row.base || '待决定')),
          node('p','主线 · ' + (row.main || '待决定')), node('p','分支 · ' + row.branch),
          field(row.conflict ? '两边都改了，采纳分支做法' : '采纳分支做法',choice));
        panel.append(card);
      }
      if (comparison.changes.length) panel.append(button('确认采纳选中决定', () => act('merge_branch',{
        branch_id:comparison.branchId, main_version:comparison.main_version,branch_version:comparison.branch_version,
        selected:[...comparison.selected]
      }, () => {comparison = null; showNode('version');}),true));
      panel.append(button('关闭对比', () => {comparison = null; paint(true);}));
    }
    return panel;
  }

  function targetTopic(id) {
    selectedTopic = id; targetGroup = '';
    paint(true);
    suggestion.focus();
  }

  function agendaPanel(data) {
    const container = node('div', null, 'dp-stack');
    if (!data.topics.length) {
      container.append(node('p', data.latest ? '暂无待议问题。可以把草案中的决定送回讨论。' :
        '各组交案后，主理人会把有分歧的做法整理成议题。', 'dp-muted'));
    }
    for (const topic of data.topics) {
      const card = node('article', null, 'dp-card');
      card.append(node('h4', topic.id + ' · ' + topic.question),
        node('p', topic.refs.join('、') + ' · ' + (topic.resolved ? '已有决定' : '待收敛'), 'dp-muted'));
      for (const option of topic.options) {
        const source = option.claim_ids.length ? option.claim_ids.join('、') : labels[option.source];
        card.append(node('p', option.id + ' · ' + option.text),
          node('small', '来源 · ' + source + (option.needs_human ? ' · 需人工定案' : ''), 'dp-muted'));
      }
      if (topic.resolved) card.append(node('p', '当前决定：' + topic.resolved.text, 'dp-result'));
      card.append(button('针对 ' + topic.id + ' 给建议或修改', () => targetTopic(topic.id)));
      container.append(card);
    }
    return container;
  }

  function resultsPanel(results) {
    const container = node('div', null, 'dp-stack');
    if (!results.length) {
      container.append(node('p', '全组提交后才会一起公开做法、估算与依据。', 'dp-muted'));
      return container;
    }
    for (const row of results) {
      const card = node('article', null, 'dp-card');
      card.append(node('h4', row.id + ' · ' + row.question),
        node('p', row.finding, row.agreed ? 'dp-result' : 'dp-split'));
      const ballots = node('div', null, 'dp-ballots');
      for (const vote of row.votes) {
        const choice = row.options.find(option => option.id === vote.option_id);
        const entry = node('div', null, 'dp-ballot');
        entry.append(node('strong', vote.group_id + ' 组 · ' + (vote.points ?? '？') + ' 牌'),
          node('p', choice ? choice.text : '信息不足'), node('p', vote.reason, 'dp-muted'));
        ballots.append(entry);
      }
      card.append(ballots);
      if (row.extremes.length) card.append(node('p', '估算两端：' + row.extremes.map(v => v.group_id + ' 组 ' + v.points).join(' / '), 'dp-muted'));
      if (row.discussion) card.append(node('p', '主理人小结：' + row.discussion));
      if (row.proposed) card.append(node('p', '下轮备选：' + row.proposed.text, 'dp-result'));
      if (current.stage === 'discussion' && current.discussion.topics.some(topic=>topic.id === row.id)) {
        card.append(button('给 ' + row.id + ' 提建议', () => targetTopic(row.id)));
      }
      container.append(card);
    }
    return container;
  }

  function versionPanel(data, round) {
    const proposal = selectedVersion ? historical?.specification : round?.proposal || data.latest;
    const result = selectedVersion ? null : round || data.rounds.at(-1);
    const container = node('div', null, 'dp-stack');
    if (!proposal) {
      const message = selectedVersion ? versionError || '正在读取方案版本…' : '综合草稿生成后会显示在这里。';
      container.append(node('p', message, versionError ? 'dp-error' : 'dp-muted'));
      return container;
    }
    const caption = round ? '第 ' + round.number + ' 轮 · v' + round.based_on + ' → v' + round.version
      : (selectedVersion?.label || '当前方案') + ' v' + proposal.version;
    container.append(node('h3', caption));
    if (result) container.append(node('p', (round ? '' : '最近一轮 · ') + result.summary));
    const rules = node('div', null, 'dp-card');
    rules.append(node('h4', '已经形成的规则'));
    if (!proposal.decisions.length) rules.append(node('p', '本版本还没有通过的规则。', 'dp-muted'));
    for (const decision of proposal.decisions) {
      rules.append(node('strong', decision.id + ' · ' + decision.scope), node('p', decision.choice),
        node('p', decision.reason + ' · ' + [...decision.requirement_ids, ...decision.draft_ids].join('、'), 'dp-muted'));
    }
    container.append(rules);
    const waiting = proposal.open_items.filter(item => item.resolution === null);
    if (waiting.length) {
      const card = node('div', null, 'dp-card');
      card.append(node('h4', '仍待讨论的议题'));
      list(card, waiting, item => node('p', item.id + ' · ' + item.question, 'dp-split'));
      container.append(card);
    }
    if (result?.notes.length) {
      const included = node('details', null, 'dp-card');
      included.append(node('summary', '第 ' + result.number + ' 轮接收的人工建议'));
      list(included, result.notes, item => node('p', (item.topic_id || '整个方案') + ' · ' + item.text));
      container.append(included);
    }
    if (result) container.append(resultsPanel(result.results));
    return container;
  }

  function interventionPanel(data) {
    const topic = data.topics.find(item => item.id === selectedTopic);
    const protectedIds = new Set(data.latest?.open_items.map(item=>item.decision_id) || []);
    const candidates = data.latest?.decisions.filter(item=>!protectedIds.has(item.id)) || [];
    const form = node('details', null, 'dp-settings');
    form.append(node('summary', topic ? '修改 ' + topic.id + ' 的议题或决定' : '把已有决定送回讨论'));
    if (topic) {
      const operation = node('select');
      options(operation, [['add_option','增加候选做法'], ['edit_topic','改写议题'], ['resolve','人工确定做法'],
        ...(topic.resolved ? [['reopen','撤回决定并重新讨论']] : [])], 'add_option');
      const value = node('textarea');
      value.rows = 2;
      const selected = node('select');
      options(selected, [['','手动填写决定'],...topic.options.map(o=>[o.id,o.id+' · '+o.text.slice(0,65)])], '');
      const reason = node('input');
      const valueField = field('内容', value), reasonField = field('决定理由', reason);
      const optionField = field('选定做法', selected);
      function change() {
        const resolving = operation.value === 'resolve';
        reasonField.hidden = !resolving;
        optionField.hidden = !resolving;
        valueField.hidden = operation.value === 'reopen' || (resolving && !!selected.value);
        if (operation.value === 'edit_topic') value.value = topic.question;
      }
      operation.onchange = change;
      selected.onchange = change;
      change();
      form.append(field('修改方式', operation), optionField, valueField, reasonField, button('保存议题修改', () =>
        act(operation.value, {topic_id:topic.id, text:value.value, option_id:selected.value || null, reason:reason.value})));
    } else if (candidates.length) {
      const selected = node('select');
      options(selected, candidates.map(row=>[row.id,row.id+' · '+row.scope.slice(0,60)]), candidates[0].id);
      const question = node('textarea');
      question.rows = 2;
      form.append(field('草案决定', selected), field('需要重新讨论的问题', question),
        button('加入讨论议题', () => act('create_topic', {decision_id:selected.value,text:question.value})));
    } else {
      return node('p', '选中一个议题后，可以修改做法、直接定案或撤回决定。', 'dp-muted');
    }
    return form;
  }

  const snapshots = new Map();
  function snapshot(version) {
    const job = current, key = job.id + '/' + version;
    if (!snapshots.has(key)) snapshots.set(key, loadVersion(job.project_id,job.discussion.latest.id,version)
      .catch(err => {snapshots.delete(key); throw err;}));
    return snapshots.get(key);
  }
  function diffPanel(number) {
    const panel = node('div',null,'dp-stack');
    if (!number) return panel;
    const mark = current.discussion.version_marks.find(m => m.version === number);
    for (const row of mark?.adopted || []) {
      panel.append(node('strong','从分支采纳 · ' + row.question), node('p',row.branch));
    }
    const changes = node('div',null,'dp-stack'); panel.append(changes);
    changes.textContent = '正在读取版本差异…';
    Promise.all([snapshot(number), number>1 ? snapshot(number-1) : null]).then(([now,old]) => {
      changes.replaceChildren(node('h4', old ? 'v' + (number-1) + ' → v' + number : '初版决定'));
      const before = new Map((old?.specification.decisions || []).map(r=>[r.id,r]));
      for (const decision of now.specification.decisions) {
        const prev = before.get(decision.id); before.delete(decision.id);
        if (prev?.choice === decision.choice && prev?.reason === decision.reason) continue;
        const row = node('article',null,'dp-card');
        row.append(node('strong',decision.scope));
        if (prev) row.append(node('del',prev.choice));
        row.append(node('p',decision.choice),node('small',decision.reason)); changes.append(row);
      }
      for (const removed of before.values()) changes.append(node('del',removed.choice));
      if (changes.childElementCount===1) changes.append(node('p',old ? '这一版的决定与上一版相同。' : '初版还没有定案。'));
    }).catch(err=>{changes.textContent=err.message;});
    return panel;
  }

  function drawEdges() {
    const track = history.firstElementChild;
    if (!track || !track.offsetWidth) return;
    track.querySelector('svg')?.remove();
    const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns,'svg');
    svg.setAttribute('aria-hidden','true'); svg.classList.add('dp-edges'); track.prepend(svg);
    const box = track.getBoundingClientRect();
    svg.setAttribute('viewBox','0 0 '+box.width+' '+box.height);
    function connect(a,b,branch=false) {
      const ar=a.getBoundingClientRect(), br=b.getBoundingClientRect();
      const down = branch && ar.top < br.top;
      const x=(down ? ar.left+ar.width/2 : ar.right)-box.left;
      const y=(down ? ar.bottom : ar.top+ar.height/2)-box.top;
      const endX=(down ? br.left+br.width/2 : br.left)-box.left;
      const endY=(down ? br.top : br.top+br.height/2)-box.top;
      const mid=(x+endX)/2;
      const path=document.createElementNS(ns,'path');
      path.setAttribute('d',down ? 'M'+x+' '+y+' V'+((y+endY)/2)+' H'+endX+' V'+endY :
        'M'+x+' '+y+' H'+mid+' V'+endY+' H'+endX);
      path.setAttribute('class',branch?'branch':'main');svg.append(path);
      const arrow = document.createElementNS(ns,'path');
      arrow.setAttribute('class',branch?'branch':'main');
      arrow.setAttribute('d',down ? 'M'+(endX-4)+' '+(endY-6)+' L'+endX+' '+endY+' l4 -6' :
        'M'+(endX-6)+' '+(endY-4)+' L'+endX+' '+endY+' l-6 4');
      svg.append(arrow);
    }
    const mains=[...track.querySelectorAll('[data-version]')];
    mains.forEach((item,i)=>{
      if (i) connect(mains[i-1],item);
      for (const child of item.parentElement.querySelectorAll('[data-branch]')) connect(item,child,true);
      const source = [...track.querySelectorAll('[data-branch]')].find(b=>b.dataset.branch===item.dataset.merged);
      if (source) connect(source,item,true);
    });
  }
  new ResizeObserver(drawEdges).observe(history);

  function paint(force = false) {
    const data = current?.discussion;
    root.hidden = !data;
    if (!data) {body.hidden = true; return;}
    const fingerprint = JSON.stringify([current.id,current.stage,current.status,current.settings.discussion_rounds,
      current.settings.discussion_pause,current.groups,data]);
    if (!force && shown === fingerprint) return;
    shown = fingerprint;
    const active = activeNode();
    const round = data.rounds.find(item => item.number === selectedRound);
    const focus = selectedNode || active;
    const pending = data.topics.filter(topic => !topic.resolved).length;
    version.textContent = data.latest ? '方案 v' + data.latest.version : '等待草案';
    status.textContent = data.step === 'handoff' ? '已交接' : data.active ? '第 ' + data.active.number + ' 轮' :
      data.latest ? pending + ' 项待议 · ' + data.rounds.length + ' 轮已同步' : '分组与出案';
    if (data.mode === 'mock') status.textContent += ' · 离线演示';
    const versions = new Map(data.version_marks.map(entry => [entry.version,entry]));
    for (const entry of data.rounds) if (!versions.has(entry.version))
      versions.set(entry.version, {version:entry.version,label:'更新讨论决定'});
    const nodes = node('div', null, 'dp-version-track');
    const cards = [...versions.values()].sort((a,b)=>a.version-b.version);
    for (const entry of cards) {
      const isLatest = entry.version === data.latest?.version;
      const detailTab = entry.revised ? 'diff' : 'exchange';
      const item = button('', () => isLatest ? showNode(detailTab) : showVersion(entry, detailTab));
      item.className = 'dp-version-node';
      const settled = data.rounds.filter(r=>r.version===entry.version && r.based_on!==r.version)
        .flatMap(r=>r.results.filter(result=>result.agreed));
      const title = entry.adopted?.[0]?.branch || settled[0]?.options.find(o=>o.id===settled[0].selected)?.text || entry.label;
      item.title = title;
      const meta = node('span',null,'dp-node-meta');
      meta.append(node('small','v' + entry.version));
      if(isLatest) meta.append(node('span','最新版','dp-latest'));
      item.append(meta, node('strong',title),
        node('span', entry.status === 'confirmed' ? '已确认' : entry.revised ? '等待确认' :
          entry.adopted?.length ? '已采纳分支决定' : '查看讨论与改动', 'dp-muted'));
      item.setAttribute('aria-pressed', String(expanded && (selectedVersion?.version ?? data.latest?.version) === entry.version));
      const lane = node('div', null, 'dp-version-lane');
      item.dataset.version = entry.version;
      item.dataset.latest = String(isLatest);
      if(!entry.revised && current.groups.length){
        const avatars = node('span',null,'dp-avatars');
        avatars.setAttribute('aria-label','参与小组');
        for (const g of current.groups) avatars.append(node('i',g.id));
        item.append(avatars);
      }
      lane.append(item);
      const completedRounds=data.rounds.filter(round=>round.version===entry.version);
      if(completedRounds.length){
        const checkpoints=node('div',null,'dp-round-checkpoints');
        for(const round of completedRounds){
          const checkpoint=button('第 '+round.number+' 轮',()=>isLatest
            ? showNode('exchange',round.number) : showVersion(entry,'exchange',round.number));
          checkpoint.setAttribute('aria-label','查看方案 v'+entry.version+' 的第 '+round.number+' 轮讨论');
          checkpoints.append(checkpoint);
        }
        lane.append(checkpoints);
      }
      for (const branch of (data.branches || []).filter(row=>row.version === entry.version)) {
        const link = button('分支 · ' + branch.title, () => openJob(branch.job_id));
        link.dataset.branch = branch.job_id; link.classList.add('dp-fork-node'); lane.append(link);
      }
      if (entry.branch_id) {
        item.dataset.merged = entry.branch_id;
        lane.append(button('查看合入内容', () => isLatest ? showNode('diff') : showVersion(entry,'diff')));
      }
      nodes.append(lane);
    }
    if (!cards.length) {
      const working = button('各组独立出案', () => showNode('source'));
      working.className = 'dp-version-node';
      nodes.append(working);
    }
    findLatest.hidden = !cards.length;
    history.replaceChildren(nodes);
    body.hidden = !expanded;
    if(!inspector) desk.classList.toggle('dp-inspecting',expanded);
    requestAnimationFrame(drawEdges);
    const visibleResults = selectedVersion ? [] : data.active?.results || data.rounds.at(-1)?.results || [];
    const caption = selectedVersion ? '方案 v' + selectedVersion.version : data.latest ? '方案 v' + data.latest.version : '赛马出案';
    const close = button('关闭详情', () => {
      const number=selectedVersion?.version ?? data.latest?.version;
      expanded=false;
      paint(true);
      onClose?.();
      [...history.querySelectorAll('button')].find(item=>item.dataset.version===String(number))?.focus();
    });
    const nav = node('div', null, 'dp-tabs');
    const choose = key => () => {
      selectedNode = key; selectedRound = 0; paint(true);
      details.querySelector('.dp-tabs [aria-pressed=true]')?.focus({preventScroll:true});
    };
    for (const [key,label] of [['source','小组方案'],['exchange','组间讨论'],['diff','版本差异'],['version','完整方案'],['agenda','议题']]) {
      if (selectedVersion && key === 'agenda') continue;
      const tab = button(label, choose(key)); tab.setAttribute('aria-pressed',String(focus===key)); nav.append(tab);
    }
    const visibleRounds = data.rounds.filter(item => item.version === (selectedVersion?.version ?? data.latest?.version));
    const roundPicker = node('div', null, 'dp-controls');
    for (const item of visibleRounds) roundPicker.append(button('第 ' + item.number + ' 轮', () => {
      selectedRound = item.number; selectedNode = 'exchange'; paint(true);
    }));
    const detailHead = node('div',null,'dp-inspector-head');
    const detailTitle = node('h3',caption);
    detailTitle.tabIndex = -1;
    detailHead.append(detailTitle,close);
    details.replaceChildren(detailHead, nav, roundPicker);
    if (focus === 'source') details.append(sourcePanel(data));
    else if (focus === 'agenda') details.append(agendaPanel(data));
    else if (focus === 'vote') {
      const submitted = new Set(data.active?.submitted || (visibleResults[0]?.votes || []).map(v=>v.group_id));
      details.append(node('p', '估算牌 1 · 2 · 3 · 5 · 8 · 13。信息不足可出「？」。', 'dp-muted'));
      details.append(node('p', '各组选择同一做法，并且估算牌相同或相邻时收敛。', 'dp-muted'));
      for (const group of current.groups) details.append(node('p', group.id + ' 组 · ' +
        (submitted.has(group.id) ? (data.active?.results || !data.active ? '已公开' : '已封牌') : '等候出牌')));
      if (data.active && !data.active.results) details.append(node('p', '牌面将在全部小组提交后同时公开。', 'dp-muted'));
    } else if (focus === 'diff') {
      details.append(diffPanel(selectedVersion?.version ?? data.latest?.version));
    } else if (focus === 'exchange') {
      details.append(exchangePanel(data, round || (!selectedVersion && data.active ? data.active : visibleRounds.at(-1))));
    } else if (focus === 'discuss') details.append(resultsPanel(visibleResults));
    else details.append(versionPanel(data, round));
    if (data.latest) details.append(branchPanel(data, selectedVersion?.version ?? data.latest.version));
    if (selectedVersion) details.append(error);
    else side.append(error);
    options(recipient,[['','所有小组'], ...current.groups.map(g=>[g.id,'仅发给 ' + g.id + ' 组'])],targetGroup);
    options(topicSelect, [['','整个方案'],...data.topics.map(topic=>[topic.id,topic.question.slice(0,70)])], selectedTopic);
    const editKey = JSON.stringify([current.id, selectedTopic, data.topics, data.latest?.version]);
    if (intervention.dataset.key !== editKey) {
      const wasOpen = intervention.querySelector('details')?.open;
      const editor = interventionPanel(data);
      if (wasOpen && editor.tagName === 'DETAILS') editor.open = true;
      intervention.dataset.key = editKey;
      intervention.replaceChildren(editor);
    }
    const prefsKey = current.id + ':' + current.settings.discussion_rounds + ':' + current.settings.discussion_pause;
    if (settings.dataset.key !== prefsKey) {
      settings.dataset.key = prefsKey;
      roundLimit.value = current.settings.discussion_rounds;
      pauseBetween.checked = current.settings.discussion_pause;
    }
    adviceList.replaceChildren();
    if (data.notes.length) {
      adviceList.append(node('h4', '已记录建议'));
      list(adviceList, data.notes.slice().reverse(), item => {
        const line = node('div', null, 'dp-advice-item');
        line.append(node('p', (item.group_id ? item.group_id + ' 组' : item.topic_id || '整个方案') + ' · 自第 ' + item.from_round + ' 轮起', 'dp-muted'),
          node('p', item.text));
        return line;
      });
    }
    updateControls();
    side.hidden = !!selectedVersion;
  }

  return {root, inspect(tab='exchange'){if(current?.discussion) showNode(tab);}, render(job) {
    if (current?.id !== job?.id) {
      if(expanded) onClose?.();
      snapshots.clear();
      selectedNode = ''; selectedRound = 0; selectedTopic = ''; selectedVersion = null; shown = null;
      expanded = false; targetGroup = '';
      comparison = null; showFork = false; branchDraft = '';
      suggestion.value = ''; error.textContent = '';
    }
    current = job;
    paint();
  }};
};
