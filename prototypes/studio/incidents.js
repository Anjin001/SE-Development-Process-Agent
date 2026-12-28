/* Incident cards distinguish unmet expectations, recorded facts and possible next steps. */
'use strict';
((S)=>{
const {esc:e,icon:i,date,attemptName,label,button:b}=S;
const settled=x=>['节点已通过','后续已有回复'].includes(x.follow);
// The local executor transcript and the workbench journal have independent sequence numbers.
const issueOrigin=x=>x.scope==='task'&&!x.attempt?'cli':x.scope;
const reviewing=x=>!!x.processing&&!settled(x);
const totals=items=>({open:items.filter(x=>!settled(x)&&!reviewing(x)).length,working:new Set(items.filter(reviewing).map(x=>x.task)).size,history:items.filter(settled).length});
const issueStats=c=>'待跟进 '+c.open+' 组'+(c.working?' · 系统处理中 '+c.working+' 个节点':'')+' · 历史 '+c.history+' 组';
function issueCount(el,c){
  el.textContent=String(c.open);
  el.classList.toggle('quietcount',!c.open);
  el.title=issueStats(c);
}
function progressText(x){
  const v=x.processing;
  if(!v)return '';
  const round=(v.attempt?attemptName(v.attempt)+' · ':'')+(v.batch?'当前第 '+v.batch+' 批 · ':'');
  if(!v.planned)return round+'节点正在执行';
  const result=v.passed+' / '+v.planned+' 项实测通过';
  if(v.total>v.passed)return round+'本批已测 '+v.total+' 项，'+(v.total-v.passed)+' 项未通过';
  if(v.total>v.planned)return round+'本批已测 '+v.total+' 项';
  return round+result+(v.passed===v.planned?'，等待复核':'');
}
const titleOf=(x,tasks)=>[label(x.task),tasks?.find(n=>n.id===x.task)?.title].filter(Boolean).join(' · ');
const detail=(term,text)=>text?`<div><dt>${e(term)}</dt><dd>${e(text)}</dd></div>`:'';
const proof=x=>{
  const v=x.verified;
  if(!v)return '';
  return `${date(v.at,'full')}　${e(attemptName(v.attempt))}${v.total?' · '+v.passed+' / '+v.total+' 项通过':''} · 已复核`;
};
function nextStep(x){
  if(x.verified)return '这个节点后来已通过复核，无需重开。若成品仍有问题，可附上复现步骤再跟进。';
  if(settled(x))return '同一节点后来已有回复。可以核对后续对话，确认原问题是否仍有影响。';
  if(x.paused)return x.paused==='pausing'?'正在保存进度。请等当前操作结束，再决定如何继续。':'项目已暂停。先核对中断原因和已有成果，处理后可在项目顶部点「继续」。';
  if(reviewing(x)){
    const batch=x.checks[0]?.batch,v=x.processing;
    if(batch&&v.batch>batch&&v.attempt===x.attempt)return '第 '+batch+' 批留下的记录。当前正在复验，暂时不用介入。';
    return '系统正在跟进，无需重复派发。有新的复现线索时，可以补充给主理人。';
  }
  if(x.follow==='节点执行中')return '这个节点还在执行，无需重新派发。';
  if(x.follow==='已有后续尝试')return '已有后续尝试，先查看最新一次的实测和诊断。';
  return x.context.advice;
}
const position=c=>c?.position?'浏览器第 '+c.position[0]+' 步，共 '+c.position[1]+' 步':'';
function origin(c){
  return c?.batch?'第 '+c.batch+' 批'+(c.carried_from?' · 检查方法来自'+c.carried_from:''):'';
}
function draft(x,mode,tasks){
  const info=x.context;
  const evidence=[titleOf(x,tasks),attemptName(x.attempt),origin(x.checks[0]),position(x.checks[0]),date(x.created,'full'),x.checks[0]?.step?.join('、')].filter(Boolean).join(' · ');
  const facts=[info.title,info.expected?'预期为“'+info.expected+'”':'',info.actual?'实际为“'+info.actual+'”':'',
    info.impact,x.checks[0]?.command?'检查命令　'+x.checks[0].command:'',x.checks[0]?.check_id?'记录 '+x.checks[0].check_id:''].filter(Boolean).join('\n');
  const receipt=[x.follow,progressText(x),x.change?.empty&&x.change.command?'后续由 '+x.change.task+' 补上命令 '+x.change.command:'',proof(x)].filter(Boolean).join(' · ');
  const ask=mode==='steward'&&reviewing(x)?'请主理人结合当前进展核对这条补充线索，保留正在执行的工作。若已解决，请告知结果，无需重复派发。\n补充线索：':
    mode==='steward'?'请主理人核对最近一次实测和已有改动。若问题仍在，协调受影响的节点并复验，保留已通过的成果。只有产品目标相互冲突时再发起讨论。':
    mode==='note'?'请在当前进度上核对这条记录，若已解决请沿用现有成果。':
    mode==='question'?'请先解释哪里出了问题、影响哪些功能、是否已解决，并根据测试记录和当前代码说明下一步，不修改文件。':
    '请先检查当前分支和这条记录，确认问题仍存在再处理。'+info.advice+' 保留其他已通过的成果，报告实际运行的检查和结果。';
  return [evidence,facts,receipt,ask].join('\n');
}
function renderCase(x,n,tasks,canAct){
  const ctx=x.context,done=settled(x),fix=x.change;
  const jump=(tab,caption,seq='',occurrence=0)=>b('inspectIssue',tab==='tests'?'shield':tab==='log'?'history':'chat',caption,'small',
    `data-n="${n}" data-tab="${tab}" data-seq="${seq}" data-occurrence="${occurrence}"`);
  const target=tasks?.find(q=>q.id===x.task);
  const inspect=canAct&&x.attempt&&target;
  const controls=inspect?`${jump('trace','处理经过',x.seq)}${jump('compare','版本对照')}${jump('chat','查看本轮对话')}${jump('log','过程日志',x.seq)}`:x.attempt?'':jump('stream','相关对话');
  const action=(name,text,primary='')=>b('issueMessage',name==='question'?'chat':'send',text,'small '+primary,`data-n="${n}" data-mode="${name}"`);
  const canNote=target&&target.state!=='done';
  const choice=canAct&&S.pendingChoice?.(x.task);
  const primary=choice?b('decisions','people','讨论产品取舍','small primary',`data-uid="${e(choice.uid)}"`):
    (!done&&canNote&&reviewing(x)?action('steward','给主理人补充线索'):
    !done&&canNote&&!['节点执行中','已有后续尝试'].includes(x.follow)?action('steward','交给主理人','primary'):'');
  const input=inspect&&S.state.run?.active?
    `${primary}${action('leadAsk','问主理人原因')}
    <details class="direct-tools" data-fold="direct-${e(x.scope)}-${x.seq}"><summary>直接跟进节点</summary>
      <div class="row wrap">${action('question','只读问执行者')}${!done&&canNote?action('note','给执行者补充线索'):''}${done?'':action('repair','起草定向修复')}</div></details>`:'';
  const tip=input?(done?'只读提问不会重开任务。主理人如需转问，会多用一次调用。':'点击只生成草稿，发送后生效。只读提问由主理人先看，转问会多用一次调用。'):
    (!canAct&&!done?'在工作台可只读提问、交给主理人或参与产品讨论。':'');
  const context=ctx.actual||ctx.expected?`<div class="expectpair"><div><small>预期</small><p>${e(ctx.expected)}</p></div>
      <div><small>当时实际情况</small><p>${e(ctx.actual)}</p></div></div>`:'';
  const batches=[...new Set(x.checks.map(c=>c.batch).filter(Boolean))].sort((a,b)=>a-b);
  const where=batches.length>1?'第 '+batches.join('、')+' 批出现相同现象':origin(x.checks[0]);
  const repeat=x.distinct_checks===1?'同一项检查，'+x.failed_count+' 次未通过':
    x.distinct_checks?x.distinct_checks+' 项不同检查，合计 '+x.failed_count+' 次未通过':'';
  const count=[x.checks[0]?.step?.join('、'),x.occurrences.length>1?x.occurrences.length+(x.attempt?' 次尝试':' 条记录'):attemptName(x.attempt),repeat||(x.failed_count?'曾有 '+x.failed_count+' 项未通过':'')].filter(Boolean).join(' · ');
  const solution=fix?.empty&&fix.command?`${e(fix.task)} 把空白检查换成了可执行的测试命令 <code>${e(fix.command)}</code>。`:'';
  const records=x.occurrences.map((r,m)=>{
    const details=r.checks||[];
    const unique=[...new Set([r.reason,r.analysis,r.block,...details.map(c=>c.detail)].filter(Boolean)
      .flatMap(v=>v.split('\n').map(l=>l.trim()).filter(Boolean)))].join('\n');
    return `<div class="erroroccurrence"><div class="between">
      <b>${e(attemptName(r.attempt))}　${date(r.created,'full')}</b>
      ${inspect?jump('trace','查看当时的处理',r.seq,m)+jump('log','原始日志',r.seq,m):''}</div>
      ${details.map((c,k)=>`<div class="brokencheck"><span>${e([c.step?.join('、')||'检查 '+(k+1),origin(c),position(c)].filter(Boolean).join(' · '))}　<code>${e(c.command||'未提供可执行命令')}</code></span>
        ${inspect?jump('tests','定位实测',c.seq,m):''}</div>`).join('')}
      <pre>${e(unique)}</pre></div>`;
  }).join('');
  const key=x.scope+'-'+x.seq;
  const state=done?x.follow:reviewing(x)?'系统处理中':x.paused?'暂停中':x.follow;
  const archived=canAct&&S.state.job?.status==='completed';
  const next=choice&&!done?'已有产品分歧待确认。讨论内容单独保存，只有确认后的决定会交给执行节点。':archived&&x.verified?'后续复验已通过。若仍能复现，可从交付版本发起下一轮迭代。':nextStep(x);
  const archiveLink=archived&&S.state.page!=='versions'?S.jobLink('versions','查看交付与迭代','branch','btn small'):'';
  const followLink=!canAct&&S.openFromOverview?b('watchIssue',done?'next':'chat',done?'在工作台查看':'到工作台跟进',done?'small':'small primary',`data-n="${n}"`):'';
  const callout=`<div class="issuenext ${done?'resolved':reviewing(x)?'processing':'attention'}">
    <div>${reviewing(x)?'<strong>'+e(progressText(x))+'</strong>':x.verified?'<strong>'+proof(x)+'</strong>':''}
    <span>${e(next)}</span></div>
    ${!canAct?followLink:archiveLink||(input?'<div class="row wrap">'+input+'</div>':'')}</div>`;
  const content=`<header><b>${e(titleOf(x,tasks))}</b> <small>${e(count)}</small>
    <span class="turnstate ${done?'success':reviewing(x)?'':'attention'}">${e(state)}</span></header>
    <h3>${e(ctx.title)}</h3>
    ${context}
    ${inspect&&target?.depends_on?.length?`<div class="lead-proof">上游　${target.depends_on.map(e).join('、')}<small>查看实测和版本对照只读取本地记录</small></div>`:''}
    ${callout}
    ${context?'':'<p class="impact">'+e(ctx.impact)+'</p>'}
    <dl class="receipt">
      ${context?detail('具体情况',ctx.impact):''}
      ${detail('实测批次',where)}
      ${repeat?detail('如何区分',x.distinct_checks===1?'检查声明相同。代码版本或前置数据可能不同。':'显示的现象相同，但启动方式、步骤或断言等有差别。展开实测记录可逐次核对。'):''}
      ${detail('停止位置',position(x.checks[0]))}
      ${x.adjustment?detail('后来怎么改','第 '+x.adjustment.step+' 步改为'+x.adjustment.action+'。这条检查的启动方式'+(x.adjustment.total>1?'和其余 '+(x.adjustment.total-1)+' 步':'')+'保持不变。'):''}
      ${!x.adjustment&&!solution&&fix?.explicit&&fix.note?detail('调整依据',fix.note.length>160?fix.note.slice(0,154)+'…':fix.note):''}
      ${solution?`<div><dt>处理经过</dt><dd>${solution}</dd></div>`:''}
      ${!done&&x.follow!=='待跟进'?detail('仍失败时',ctx.advice):''}
    </dl>
    ${fix?.note&&!solution?`<details data-fold="change-${key}"><summary>查看 Agent 写下的检查调整说明</summary><p>${e(fix.note)}</p></details>`:''}
    <details class="issuetrace" data-fold="proof-${key}"><summary>${x.occurrences.length>1?'分开查看 '+x.occurrences.length+' 次记录':'查看各次实测和诊断记录'}</summary>${records}</details>
    <div class="between"><small>最近出现　${date(x.created,'full')}</small>
    <div class="row wrap">${!canAct&&x.attempt?b('watchTrace','history','处理经过','small',`data-n="${n}"`):''}${canAct?controls:b('watchCopy','copy','复制跟进建议','small',`data-n="${n}"`)}</div></div>
    ${tip?`<small class="issuetip">${e(tip)}</small>`:''}`;
  return `<article class="casefile" data-case="${n}" tabindex="-1">${content}</article>`;
}
function panel(items,tasks,mode='all',canAct=false,separate=false){
  const relevant=items.map((x,n)=>({x,n})).filter(({x})=>mode==='checks'?x.checks.length:mode==='cli'?!x.attempt:true);
  const open=relevant.filter(({x})=>!settled(x)&&!reviewing(x)),history=relevant.filter(({x})=>settled(x));
  const active=relevant.filter(({x})=>reviewing(x));
  const list=rows=>rows.map(({x,n})=>renderCase(x,n,tasks,canAct)).join('');
  const showOpen=!['processing','history'].includes(mode),showActive=!['open','history'].includes(mode);
  const header=!showOpen?'':open.length?`<div class="neednow">${i('alert',16)} 待跟进 ${open.length} 组</div>`:
    showActive&&active.length?'':`<div class="allclear">${i('ok',18)}<div><b>${mode==='all'?'当前没有待跟进的异常':'这个分类暂无待跟进项'}</b>
    <small>${active.length?'仍有节点正在执行，可在「系统处理中」查看。':history.length?'历史记录已收起，后续状态以每组的复验结果为准。':'有新的失败或中断时，会在这里提示。'}</small></div></div>`;
  // Newest first. Folding earlier records never implies that those checks passed.
  const tasksSeen=new Set(),visible=[],prior=[];
  for(const row of active){
    (!separate&&tasksSeen.has(row.x.task)?prior:visible).push(row);
    tasksSeen.add(row.x.task);
  }
  const earlier=prior.length?`<details data-fold="earlier-processing" class="olderissues">
    <summary>这些节点的较早记录 · ${prior.length} 组<small>保留原始失败与修复说明，节点仍待复核。</small></summary>
    <div class="journalitems">${list(prior)}</div></details>`:'';
  const hint=separate?'逐条显示原始问题。切换查看方式不会派工或修改记录。':'每个节点先显示最近一次异常。技术问题由团队处理，产品取舍才需要你确认。';
  const working=!showActive?'':active.length?`<div class="neednow inprogress">${i('pulse',17)}<div><b>系统处理中 · ${tasksSeen.size} 个节点</b><small>${hint}</small></div></div>${list(visible)}${earlier}`:
    mode==='processing'?'<div class="allclear">当前没有正在处理的异常</div>':'';
  const older=!history.length||!['all','checks','cli'].includes(mode)?'':`<details data-fold="older-issues" class="olderissues">
    <summary>查看历史问题 · ${history.length} 组<small>最近　${e(history[0].x.task)}　${e(history[0].x.context.title)} · ${e(history[0].x.follow)}</small></summary>
    <div class="journalitems">${list(history)}</div></details>`;
  if(mode==='history')return history.length?list(history):'<div class="allclear">没有历史问题</div>';
  return header+(showOpen?list(open):'')+working+older;
}
function activityHint(summary,scope){
  const tools=summary.tools||{};
  const latest=scope?tools[scope]:Object.values(tools).sort((a,b)=>b.stamp.localeCompare(a.stamp))[0];
  return latest?'　最近动作 '+date(latest.stamp,'time')+'　'+label(latest.node)+' · '+latest.title:'';
}
Object.assign(S,{issuePanel:panel,issueCounts:totals,issueOrigin,issueCount,issueStats,issueDraft:draft,activityHint});
})(Studio);
