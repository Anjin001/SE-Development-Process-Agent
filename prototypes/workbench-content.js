/* The dashboard presents the same jobs and controls as the live workbench.
   It has no sample runs, timers, persistence, or write endpoints of its own. */
(() => {
  'use strict';
  const node = (tag, text, cls) => {
    const element = document.createElement(tag);
    if (text != null) element.textContent = text;
    if (cls) element.className = cls;
    return element;
  };
  const button = (label, run, cls = 'wb-chip') => {
    const el = node('button', label, cls);
    el.type = 'button';
    el.addEventListener('click', run);
    return el;
  };
  const icons = {
    bot: 'M8 4h8M12 4v3M6 7h12a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2ZM2 11v4m20-4v4M9 11v2m6-2v2m-5 3h4',
    user: 'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 20a8 6 0 0 1 16 0',
    tasks: 'm3 6 1.5 1.5L7.5 4m-4.5 8 1.5 1.5L7.5 10M11 6h10m-10 6h10M3 18h4m4 0h10',
    info: 'M5 4h10l4 4v12H5ZM14 4v5h5m-10 3h6m-6 4h5',
    send: 'M12 20V4m-7 7 7-7 7 7',
    done: 'm5 12 4 4L19 6',
    chat: 'M5 18a9 9 0 1 1 4 2l-6 1zM8 10h8m-8 4h5',
    folder: 'M3 6V5h6l2 2h10v12H3ZM3 10h18',
    code: 'm8 7-5 5 5 5m8-10 5 5-5 5M14 4l-4 16',
  };
  function icon(key) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const path = document.createElementNS(svg.namespaceURI, 'path');
    for (const [k, v] of Object.entries({viewBox:'0 0 24 24', fill:'none', stroke:'currentColor',
      'stroke-linecap':'round', 'stroke-linejoin':'round','stroke-width':1.8, width:18, height:18, 'aria-hidden':true})) {
      svg.setAttribute(k, v);
    }
    path.setAttribute('d', icons[key]);
    svg.append(path);
    return svg;
  }
  const clock = time => {
    if (!time) return '';
    const d = new Date(typeof time === 'number' ? time * 1000 : time);
    return Number.isFinite(+d) ? d.toLocaleTimeString('zh-CN', {hour:'2-digit', minute:'2-digit', hour12:false}) : '';
  };
  const examples = [
    ['HTML 网页', '# 专注计时器\n\n制作一个浏览器中直接打开的单页 HTML。支持开始、暂停、重置 25 分钟倒计时，结束后提示休息。无需联网，手机和电脑都能使用。'],
    ['Windows EXE · 真实构建', '# 桌面换算器\n\n制作一个 Windows 桌面程序 UnitConverter.exe，支持厘米和英寸双向换算。提供输入框、换算和清空按钮，非法输入显示中文说明，并附使用说明和测试记录。'],
    ['命令行工具', '# 文本统计工具\n\n用 Python 制作离线命令行工具，输入一个 UTF-8 文本文件路径，输出行数、字数和非空字符数。文件不存在时给出提示，并附示例和自动化测试。'],
  ];
  const labels = {done:'已完成', running:'执行中', ready:'待派发', blocked:'受阻', review:'待审核',
    failed:'失败', input_required:'待答复', queued:'排队中', waiting:'等待前置', planned:'未开始', cancelled:'已停止'};
  const caution = new Set(['failed', 'review', 'blocked', 'input_required']);
  const title = (label, symbol) => {
    const el = node('h3', label);
    el.prepend(icon(symbol));
    return el;
  };
  const tagged = (value, status) => {
    const el = node('span', value, 'wb-tag');
    el.dataset.state = status;
    return el;
  };
  function message(view, item) {
    // Keep the original text and disclosure control, including messages that look like HTML.
    const el = view(item);
    const body = node('div', null, 'wb-message-body');
    const avatar = node('span', null, 'wb-avatar');
    avatar.append(icon(el.dataset.author === 'user' ? 'user' : 'bot'));
    body.append(...el.childNodes);
    const time = clock(item.time);
    if (time) body.querySelector('strong')?.append(node('time', time));
    el.append(avatar, body);
    return el;
  }
  function createHome({conversation, msgs, compose, input, sendBtn, showSettings, showLogs, showBoard, showPlan,
      openTask, openReview, openDelivery, openLocations, openModels, showNodeActivity, toolbar, getEvidence}) {
    const root = node('section', null, 'wb-home');
    root.setAttribute('aria-label', '主理人工作区');
    const chat = node('section', null, 'wb-home-chat');
    const bar = node('header', null, 'wb-chat-bar');
    const filters = node('nav', null, 'wb-segments');
    filters.setAttribute('aria-label', '消息筛选');
    const counts = node('span', '', 'wb-message-count');
    counts.setAttribute('role', 'status');
    let role = 'all', currentJob = null, latest = '', picked = '', focusKey = '';
    function filter(value) {
      role = value;
      for (const el of filters.children) el.setAttribute('aria-pressed', String(el.dataset.role === role));
      let total = 0;
      for (const el of msgs.querySelectorAll('.sw-message')) {
        el.hidden = role !== 'all' && el.dataset.author !== role;
        if (!el.hidden) total++;
      }
      counts.textContent = total ? total + ' 条消息' : '暂无消息';
      if (role !== 'all' && !total) msgs.append(emptyMessages);
      else emptyMessages.remove();
    }
    const emptyMessages = node('p', '还没有这类消息。选择「全部」查看完整对话。', 'wb-soft');
    for (const [key, label] of [['all', '全部'], ['steward', '主理人'], ['user', '我的消息']]) {
      const item = button(label, () => { filter(key); msgs.scrollTop = msgs.scrollHeight; });
      item.dataset.role = key;
      filters.append(item);
    }
    const logs = button('运行记录', showLogs, 'wb-link');
    const idleTitle = node('p','新需求','wb-home-label');
    const idleViews = node('details',null,'wb-idle-views');
    idleViews.append(node('summary','工作区视图'));
    bar.append(idleTitle,idleViews);
    const start = node('section', null, 'wb-start');
    const startMode = node('strong');
    const startNote = node('span', '', 'wb-cover-note');
    const modeStrip = node('div', null, 'wb-home-mode');
    modeStrip.id = 'wb-home-mode';
    modeStrip.setAttribute('role','status');
    modeStrip.append(startMode,startNote);
    start.append(node('h2','你想做什么项目？'),node('p','说说谁会用、需要哪些功能，以及怎样算完成。'),modeStrip);
    const quick = node('div', null, 'wb-quick');
    const examplesHint = node('p','选一个示例填入，再按你的需要修改。不会自动发送。','wb-template-hint');
    const templates = node('div', null, 'wb-templates');
    const exampleTray = node('details',null,'wb-home-examples');
    exampleTray.append(node('summary','选择示例'),examplesHint,templates);
    const toolsTray = node('details',null,'wb-home-tools');
    const toolsBody = node('div',null,'wb-home-tool-body');
    toolsTray.append(node('summary','对话工具'),toolsBody);
    const prerequisites = node('p',
      '正式交付 EXE 需启用真实开发，配置模型、本地代码仓库和交付目录，并准备 Windows 构建环境。模拟执行不会生成 EXE。', 'wb-note');
    prerequisites.id = 'wb-exe-prerequisites';
    prerequisites.setAttribute('role', 'status');
    prerequisites.hidden = true;
    const checkPrerequisites = () => {
      const needsBuild = /(?:\.exe\b|\bexe\b|Windows\s*桌面程序)/i.test(input.value);
      prerequisites.hidden = !needsBuild;
      const refs = ['wb-send-hint'];
      if (needsBuild) refs.push('wb-exe-prerequisites');
      if (!currentJob && chat.contains(conversation)) refs.push('wb-home-mode');
      input.setAttribute('aria-describedby',refs.join(' '));
    };
    input.addEventListener('input', checkPrerequisites);
    const insert = value => {
      if (input.value.trim() && !examples.some(([, text]) => text === input.value) &&
          !window.confirm('替换输入框中尚未发送的内容？')) return;
      input.value = value;
      input.dispatchEvent(new Event('input', {bubbles:true}));
      exampleTray.open = false;
      input.focus();
    };
    for (const [label, example] of examples) {
      const display = label.startsWith('Windows EXE') ? 'Windows EXE' : label;
      const item = button(display, () => insert(example));
      item.setAttribute('aria-label',display);
      item.append(node('span',example.split('\n')[0].replace(/^# /,''),'wb-template-name'));
      item.title = '填入示例需求，不会自动发送';
      item.prepend(icon(label === '命令行工具' ? 'code' : 'info'));
      templates.append(item);
    }
    const board = button('方案版本图', showBoard);
    const review = button('查看方案', openReview);
    const plan = button('任务分解', showPlan);
    const delivery = button('查看交付包', openDelivery);
    const settings = button('流程设置', showSettings);
    const shortcuts = node('div', null, 'wb-shortcuts');
    shortcuts.append(board, review, plan, delivery);
    toolsBody.append(logs,filters,counts,shortcuts);
    const nodeActivity=button('节点会话',showNodeActivity,'wb-chip');
    nodeActivity.hidden=true;
    bar.append(nodeActivity,toolsTray);
    quick.append(exampleTray,settings);
    compose.before(quick,prerequisites);
    const keyHint = node('span', 'Enter 发送 · Shift + Enter 换行', 'wb-key-hint');
    keyHint.id = 'wb-send-hint';
    input.setAttribute('aria-describedby', keyHint.id);
    compose.append(keyHint);
    sendBtn.setAttribute('aria-label', '发送给主理人');
    sendBtn.title = '发送给主理人（Enter）';
    chat.append(bar, start);
    const rail = node('aside', null, 'wb-home-rail');
    const queue = node('section', null, 'wb-queue');
    const project = node('section', null, 'wb-project');
    const progressCard = node('section', null, 'wb-current');
    const mode = tagged('', 'planned');
    const projectHead = node('header');
    projectHead.append(title('项目与位置','folder'),mode);
    const projectFold = node('details',null,'wb-home-project-fold');
    const foldLabel = node('summary','历史对话与项目位置');
    projectFold.append(foldLabel);
    project.append(projectHead,projectFold);
    const head = node('header');
    const queueTitle = title('任务队列', 'tasks');
    const progress = node('span', '', 'wb-soft');
    const list = node('div', null, 'wb-queue-list');
    list.setAttribute('aria-label', '任务队列');
    head.append(queueTitle, progress);
    queue.append(head, list);
    const detail = node('section', null, 'wb-detail');
    const detailHead = node('header');
    const detailTitle = title('当前任务详情', 'info');
    const follow = button('跟随进度', () => { picked = ''; latest = ''; update(currentJob, lastContext); }, 'wb-link');
    const content = node('div', null, 'wb-detail-content');
    detailHead.append(detailTitle, follow);
    detail.append(detailHead, content);
    rail.append(queue, detail, progressCard, project);
    root.append(chat, rail);
    const pair = (label, value) => {
      const row = node('div', null, 'wb-pair');
      row.append(node('span', label), node('span', value));
      return row;
    };
    function placeHomeControls() {
      const active = !!currentJob;
      const target = active ? bar : idleViews;
      if (toolbar.modeNav.parentElement !== target) target.prepend(toolbar.modeNav);
      // Keep a native summary first for keyboard and assistive technology.
      if (!active && idleViews.firstChild !== idleViews.querySelector('summary'))
        idleViews.prepend(idleViews.querySelector('summary'));
      idleTitle.hidden = idleViews.hidden = active;
      if (active) {
        projectHead.hidden = false;
        foldLabel.hidden = true;
        projectFold.open = true;
      } else {
        projectHead.hidden = true;
        foldLabel.hidden = false;
      }
      logs.hidden = !active;
      filters.hidden = !active;
      toolsTray.hidden = !active;
    }
    let lastContext;
    function update(job, context) {
      lastContext = context;
      if (job?.id !== currentJob?.id) {
        picked = '';
        role = 'all';
        list.scrollTop = 0;
        exampleTray.open = toolsTray.open = projectFold.open = false;
      }
      currentJob = job;
      nodeActivity.hidden=!['codex','codebuddy'].includes(job?.execution_backend) || !job?.id;
      const active = !!job;
      root.dataset.start = String(!active);
      start.hidden = active;
      if (chat.contains(conversation)) placeHomeControls();
      if (!active) {
        const label = context.simulated ? (context.offlineOnly ? '离线演示' : '模拟开发') : context.mode;
        const note = context.simulated ? (context.offlineOnly
          ? '不生成源码或 EXE。'
          : '不生成源码。讨论和评审仍可能调用已配置的模型。')
          : context.native ? '发送后将调用所选执行器。可在下方设置本轮预算与项目位置。'
          : context.modelReady ? '发送后可能调用模型，请先确认代码仓库和交付位置。'
            : context.offlineOnly ? '请先配置执行模型，再提交真实开发需求。' : '请等待执行方式确认后再发送。';
        if (startMode.textContent !== label) startMode.textContent = label;
        if (startNote.textContent !== note) startNote.textContent = note;
      }
      exampleTray.hidden = active;
      shortcuts.hidden = !active;
      review.hidden = !job?.project_id;
      board.hidden = !job?.discussion;
      plan.hidden = !job?.summary?.tasks?.length;
      delivery.hidden = !job?.releases?.length;
      const currentRelease = job?.status==='completed' && job.stage==='delivery' && job.run_id &&
        job.releases?.find(item=>item.run_id===job.run_id);
      delivery.textContent = currentRelease
        ? (context.simulated ? '查看演示记录' : '查看交付包') : '查看历史交付记录';
      for (const el of templates.children) el.disabled = context.busy;
      const sendLabel = context.busy ? '正在处理' : '发送给主理人';
      if (sendBtn.dataset.label !== sendLabel) {
        sendBtn.replaceChildren(icon('send'), node('span', context.busy ? '处理中' : '发送'));
        sendBtn.dataset.label = sendLabel;
        sendBtn.setAttribute('aria-label', sendLabel);
      }
      checkPrerequisites();
      mode.textContent = context.mode;
      mode.title = context.simulated
        ? context.offlineOnly ? '未接入讨论模型，演示模式不会生成源码或 EXE。'
          : '仅模拟代码执行。需求讨论、评审和编排仍可能调用已配置的模型。'
        : '执行方式由已配置的模型、代码仓库和本轮开发模式共同决定。';
      mode.dataset.state = context.simulated ? 'review' : 'planned';
      // A fresh offline demo has no downloadable release. Keep its result and run record
      // ahead of the queue without moving real deliverables or archived demonstration bundles.
      const completedMockWithoutRelease = job?.status === 'completed' && job.stage === 'delivery' &&
        job.summary?.mode === 'mock' && !!job.run_id &&
        job.runs?.some(run => run.id === job.run_id && run.state === 'completed') &&
        !job.releases?.length;
      root.dataset.priority = String(['gate','failed','paused','pausing'].includes(job?.status) ||
        !!job?.waiting_for_dispatch || !!job?.waiting_for_verification || !!completedMockWithoutRelease);
      // On short desktop displays, make the existing release action easy to find.
      // Match the current run and the same release the original action opens.
      root.dataset.releaseReady = String(job?.status === 'completed' && job.stage === 'delivery' &&
        job.summary?.mode === 'real' && !!job.run_id &&
        job.runs?.some(run => run.id === job.run_id && run.state === 'completed') &&
        !!currentRelease);
      progressCard.hidden = toolbar.progress.dataset.hasNotice === 'false';
      const actions = toolbar.progress.querySelectorAll('.sw-progress-actions button');
      const first = Array.from(actions).find(item => {
        const label = item.textContent;
        if (completedMockWithoutRelease) return label === '查看本轮模拟运行记录';
        if (root.dataset.releaseReady === 'true') return label === '查看交付包';
        return /^(打开验收任务|确认|继续|从当前步骤重试|处理失败任务|处理待议事项|回复主理人|选择本项目位置|配置模型 API)/.test(label);
      });
      root.dataset.hasNextAction = String(!!first);
      for (const action of actions) action.classList.toggle('wb-home-next', action === first);
      filter(role);
      const plans = job?.summary?.tasks || [];
      const nodes = job?.execution?.nodes || [];
      const groups = !nodes.length && !plans.length && job?.groups?.length;
      const rows = nodes.length ? nodes : plans.length ? plans.map(p => ({...p, state:'planned'})) :
        (job?.groups || []).map(g => ({id:g.id + ' 组', title:g.focus || '独立出案', state:g.finished ? 'done' : g.status, step:g.step}));
      const evidence = getEvidence?.(job);
      const signature = JSON.stringify([job?.id, job?.run_id, rows, plans, picked, context,
        job?.stage, job?.status, job?.gate, evidence?.revision, evidence?.latest_event_seq]);
      if (signature === latest) return;
      latest = signature;
      const label = groups ? '出案小组' : '任务队列';
      queueTitle.lastChild.textContent = label;
      list.setAttribute('aria-label', label);
      progress.textContent = rows.length ? rows.filter(t => t.state === 'done').length + ' / ' + rows.length + ' 完成' : '0 项';
      const selected = rows.find(t => t.id === picked) || rows.find(t => t.state === 'failed') ||
        rows.find(t => t.state === 'running' || caution.has(t.state)) || rows.find(t => t.state === 'ready') ||
        rows.find(t => t.state !== 'done') || rows.at(-1);
      follow.hidden = !picked || !selected || picked !== selected.id;
      const previousScroll = list.scrollTop;
      const focused = list.contains(document.activeElement) ? document.activeElement.dataset.key : null;
      list.replaceChildren();
      queue.hidden = !active;
      if (!rows.length) {
        const empty = node('div', null, 'wb-queue-empty');
        empty.append(icon('tasks'), node('strong', active ? '正在等待任务计划' : '还没有任务'),
          node('p', active ? '任务拆分完成后，可在这里查看每项进度。' : '发送需求后，这里会显示出案小组和开发任务。'));
        list.append(empty);
      }
      let selectedEl;
      for (const row of rows) {
        const item = button('', () => { picked = row.id; update(currentJob, lastContext); }, 'wb-queue-item');
        item.dataset.key = row.id;
        item.dataset.state = row.state;
        item.setAttribute('aria-pressed', String(row === selected));
        const state = labels[row.state] || row.state || '未开始';
        const name = node('span', row.title || '任务');
        name.title = row.title || '';
        item.append(node('span', row.id, 'wb-ref'), name, tagged(state, row.state));
        list.append(item);
        if (row === selected) selectedEl = item;
        if (focused === row.id) item.focus({preventScroll:true});
      }
      list.scrollTop = previousScroll;
      if (focusKey !== selected?.id && selectedEl) {
        if (selectedEl.offsetTop < list.scrollTop ||
            selectedEl.offsetTop + selectedEl.offsetHeight > list.scrollTop + list.clientHeight) {
          list.scrollTop = Math.max(0, selectedEl.offsetTop - 24);
        }
        focusKey = selected.id;
        content.scrollTop = 0;
      }
      content.replaceChildren();
      detailTitle.lastChild.textContent = !active ? '接下来' : groups ? '小组详情' : '当前任务详情';
      if (selected) {
        const planRow = plans.find(p => p.id === selected.id);
        const heading = node('h4', selected.id + ' · ' + selected.title);
        content.append(heading);
        if (selected.step) content.append(node('p', selected.step));
        if (planRow) {
          if (planRow.estimate_seconds) content.append(pair('预计用时', Math.ceil(planRow.estimate_seconds / 60) + ' 分钟'));
          content.append(pair('前置任务', planRow.depends_on?.join('、') || '无'));
          if (planRow.outputs?.length) content.append(pair('计划产物', planRow.outputs.join('、')));
        }
        if (selected.attempts != null) content.append(pair('执行次数', selected.attempts + ' 次'));
        const record = evidence?.tasks?.[selected.id];
        const attempt = record?.attempts?.at(-1);
        const checks = attempt?.validation_checks || [];
        if (attempt?.model && !context.simulated) content.append(pair('执行模型', attempt.model));
        if (checks.length) {
          const names = {entry:'真实入口',browser:'浏览器操作',setup:'配置依赖',inspect:'环境检查',test:'功能测试',unit_tests:'单元测试', web_health:'网页启动', cli_help:'命令行启动', syntax:'语法',
            json:'数据格式', python_compile:'Python 编译', python_upstream:'上游接口', source_validation:'源码', reportlab_api:'PDF 接口'};
          const statuses = {passed:'通过', failed:'未通过', blocked:'受阻', not_run:'未运行'};
          const proof = node('div', null, 'wb-proof');
          for (const check of checks.slice(0,4)) {
            const command=Array.isArray(check.command)?check.command.join(' '):'';
            const row = pair((names[check.kind] || '验证')+(command?' · '+command:''), statuses[check.status] || check.status);
            row.dataset.check = check.status;
            row.title=command || check.path || '';
            proof.append(row);
          }
          if (checks.length > 4) proof.append(node('p','另有 ' + (checks.length-4) + ' 项，请在任务详情中查看。','wb-soft'));
          content.append(proof);
        } else if (record) {
          content.append(node('p', context.simulated ? '模拟开发结果，未实测源码。' : '暂无实测记录。','wb-soft'));
        }
        if (job.run_id && nodes.length) content.append(button('打开任务详情', () => openTask(selected.id), 'wb-primary'));
        else if (plans.length) content.append(button('查看任务分解', showPlan, 'wb-primary'));
        else if (job.discussion) content.append(button('查看方案版本图', showBoard, 'wb-primary'));
      } else {
        if (active) content.append(node('h4','项目进度'),pair('执行方式',context.mode));
        else content.append(node('p', context.simulated
          ? '发送后，主理人会先整理方案。回到这里查看模拟进度。'
          : '发送后，主理人会先整理方案。回到这里查看执行进度。'));
        content.append(pair('确认节点', context.gates));
        if (!active && !context.modelReady) content.append(button('配置执行模型',openModels,'wb-link'));
        else if (!active && context.simulated) content.append(button('修改开发模式',showSettings,'wb-link'));
        else if (!active) content.append(button('设置代码与交付位置',openLocations,'wb-link'));
      }
    }
    return {
      root, update, quick,
      mount() {
        // Reuse the actual controls; never clone inputs or duplicate action handlers.
        progressCard.append(toolbar.progress);
        projectFold.append(toolbar.projectBar);
        chat.append(conversation);
        toolsBody.append(shortcuts);
        compose.before(prerequisites);
        compose.after(quick);
        placeHomeControls();
        checkPrerequisites();
        conversation.hidden = false;
        msgs.scrollTop = msgs.scrollHeight;
      },
      leave() {
        filter('all');
        toolsTray.hidden = true;
        quick.insertBefore(shortcuts,settings);
        compose.before(quick,prerequisites);
        input.setAttribute('aria-describedby', prerequisites.hidden ? 'wb-send-hint' : 'wb-send-hint wb-exe-prerequisites');
        toolbar.projectBar.append(toolbar.modeNav);
        toolbar.overview.before(toolbar.projectBar);
        toolbar.overview.after(toolbar.progress);
      },
    };
  }

  // Page by the server's per-run, contiguous event sequence, newest first.
  // Keep filters and older page boundaries stable while a running project polls.
  let journal;
  function renderJournal({parent, get, run, projectId, describe, taskIds, inspect, attemptLink}) {
    if (!run) {
      parent.append(node('p', '尚未启动开发。启动后，可在这里按任务查阅运行与验收记录。','wb-soft'));
      return;
    }
    const scope = projectId + '/' + run.id;
    if (journal?.scope !== scope) journal = {scope, query:'', problems:false, end:null};
    const view = journal, size = 100;
    const latest = Number(run.latest_event_seq) || 0;
    const toolbar = node('div', null, 'wb-journal-tools');
    const search = node('input');
    search.type = 'search';
    search.placeholder = '搜索本页任务、事件或说明';
    search.setAttribute('aria-label', search.placeholder);
    search.value = view.query;
    const problems = button('只看异常与待处理', () => {
      view.problems = !view.problems;
      filter();
    });
    const count = node('span', '', 'wb-soft');
    count.setAttribute('role', 'status');
    toolbar.append(search, problems, count);
    const list = node('div', null, 'wb-journal');
    const pagination = node('div', null, 'wb-pagination');
    const previous = button('较早记录', event => {
      if (busy || previous.disabled) return;
      view.end = view.page.after;
      load(event.detail === 0 ? previous : null);
    });
    const next = button('较新记录', event => {
      if (busy || next.disabled) return;
      view.end = view.page.end + size >= latest ? null : view.page.end + size;
      load(event.detail === 0 ? next : null);
    });
    const range = node('span', '', 'wb-soft');
    const first = button('回到最新', event => {
      if (busy || first.disabled) return;
      view.end = null;
      load(event.detail === 0 ? first : null);
    });
    pagination.append(previous, range, next, first);
    parent.append(toolbar, pagination, list);
    let rows = [], request = 0, busy = false;
    const status = node('p', '', 'wb-soft');
    status.setAttribute('role', 'status');
    const retry = button('重新读取本页', () => load());
    retry.dataset.journalRetry = '';
    pagination.append(retry);
    parent.insertBefore(status, list);

    function filter() {
      const term = view.query.trim().toLowerCase();
      problems.setAttribute('aria-pressed', String(view.problems));
      let visible = 0;
      for (const row of rows) {
        row.element.hidden = (view.problems && !row.problem) || !row.key.includes(term);
        if (!row.element.hidden) visible++;
      }
      count.textContent = view.page ? '本页 ' + visible + ' / ' + rows.length + ' 条' : '';
      list.querySelector('.wb-no-events')?.remove();
      if (!visible && rows.length) list.append(node('p', '本页没有匹配项。请换关键词、取消筛选或查看其他页。','wb-no-events wb-soft'));
    }
    search.oninput = () => { view.query = search.value; filter(); };

    function paint(page) {
      rows = [];
      list.replaceChildren();
      if (!page) return;
      const {events, after, end, total} = page;
      const descriptions = describe(events);
      for (let i = events.length - 1; i >= 0; i--) {
        const event = events[i], item = descriptions[i];
        const row = node('article', null, 'wb-event');
        const problem = /failed|rejected|input_required|blocked|revalidation_requested/.test(event.type) ||
          (event.type==='worker.check_finished' && ['failed','blocked'].includes(event.payload?.status));
        row.dataset.state = problem ? 'issue' : /approved|completed/.test(event.type) ? 'done' : 'normal';
        const heading = node('header');
        heading.append(node('span', '#' + item.seq, 'wb-ref'), node('strong', item.actor));
        if (event.task_id && taskIds.has(event.task_id)) {
          heading.append(button(event.task_id, () => inspect(event.task_id), 'wb-link'));
        }
        heading.append(node('time', item.time));
        row.append(heading);
        if (item.text) row.append(node('p', item.text));
        const attempt = attemptLink?.(event);
        if (attempt) row.append(attempt);
        const detail = node('details');
        detail.append(node('summary', '原始记录'));
        detail.ontoggle = () => {
          if (detail.open && !detail.querySelector('pre')) detail.append(node('pre', JSON.stringify(event, null, 2)));
        };
        row.append(detail);
        list.append(row);
        rows.push({element:row, problem, key:[item.seq, item.actor, item.text, event.type, event.task_id].join(' ').toLowerCase()});
      }
      range.textContent = total ? '#' + (after + 1) + ' 至 #' + end + ' · 共 ' + total + ' 条' : '暂无记录';
      if (!rows.length) list.append(node('p', '本次运行尚无事件。', 'wb-soft'));
      filter();
    }

    function syncControls() {
      const page = view.page;
      previous.disabled = !page || page.after === 0;
      next.disabled = first.disabled = !page || page.end >= latest;
      // Keep the focused button in the tab order during a request.
      for (const control of [previous,next,first,retry])
        control.setAttribute('aria-disabled', String(busy || control.disabled));
    }

    async function load(keyboardTrigger = null) {
      if (busy) return;
      const token = ++request;
      const end = Math.min(view.end ?? latest, latest);
      const after = Math.max(0, end - size);
      busy = true;
      syncControls();
      status.textContent = view.page ? '正在读取，保留当前记录。' : '正在读取运行记录…';
      try {
        const path = '/api/v2/projects/' + encodeURIComponent(projectId) + '/runs/' + encodeURIComponent(run.id) + '/events?';
        const data = end ? await get(path + new URLSearchParams({after, limit:end-after})) : {items:[]};
        if (!parent.isConnected || token !== request || view !== journal) return;
        if (!Array.isArray(data?.items) || data.items.length !== end-after ||
            data.items.some((event, index) => event?.seq !== after+index+1 || event.run_id !== run.id)) {
          throw new Error('事件范围不完整，请重新读取。');
        }
        const keepRows = view.page?.after === after && view.page?.end === end &&
          view.page?.total === latest && JSON.stringify(view.page.events) === JSON.stringify(data.items);
        view.page = {events:data.items, after, end, total:latest};
        if (!keepRows) paint(view.page);
        status.textContent = '';
      } catch (error) {
        if (!parent.isConnected || token !== request || view !== journal) return;
        status.textContent = view.page
          ? '读取失败。仍显示上次成功读取的记录，可能不是最新内容。请重新读取本页。'
          : '读取失败，尚无可显示的记录。请重新读取本页。';
      } finally {
        busy = false;
        if (parent.isConnected && view === journal) {
          const stillFocused = keyboardTrigger && document.activeElement === keyboardTrigger;
          syncControls();
          if (stillFocused && keyboardTrigger.disabled) {
            [previous,next,first,retry].find(control => !control.disabled)?.focus();
          }
        }
      }
    }
    paint(view.page);
    load();

  }

  function waiting({parent, module, failed, job, controls, retry, start, intake, review, planner, hasProject, hasSpec}) {
    const card = node('section', null, 'wb-empty');
    const badge = node('span', null, 'wb-avatar');
    badge.append(icon(failed ? 'info' : module === 'workbench' ? 'code' : 'tasks'));
    card.append(badge);
    let heading, hint, goto;
    if (failed) {
      heading = '项目暂时无法同步';
      hint = '请确认本地工作台仍在运行，再重新读取项目。无需重复提交需求。';
      goto = button('重新读取项目', retry, 'wb-primary');
    } else if (module === 'review-synthesis') {
      heading = '等待方案草案';
      hint = '各组完成出案并移交草案后，这里可以对比评分、解决分歧并确认最终方案。';
      if (!job) goto = button('查看需求与出案', intake, 'wb-primary');
    } else if (module === 'task-planner') {
      heading = '还没有任务计划';
      hint = '确认需求方案后，主理人会拆分任务。随后可在这里调整依赖、估时和并发上限。';
      if (!job && hasProject) goto = button('查看评审方案', review, 'wb-primary');
    } else {
      heading = '等待开发计划';
      hint = '任务计划就绪后，这里会显示依赖图、排期、执行记录和待审核产物。';
      if (!job && hasSpec) goto = button('查看任务分解', planner, 'wb-primary');
    }
    const actions = node('div', null, 'wb-empty-actions');
    if (!job) actions.append(button('打开项目主理人', start, goto ? 'wb-chip' : 'wb-primary'));
    if (goto) actions.append(goto);
    card.append(node('h3', heading), node('p', hint), ...controls, actions);
    parent.append(card);
  }

  window.workbenchContent = Object.freeze({createHome, message, renderJournal, waiting});
})();
