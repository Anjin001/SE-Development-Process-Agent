/* Read the selected Git point only on demand. These controls never mark a task approved. */
'use strict';
((S)=>{
const {$,esc:e,button:b,icon:i,state:s,actions:A,forms:F}=S;
const short=x=>e(String(x||'').slice(0,10));
const type={candidate:'候选版本',handback:'人工交还',preserved:'已保护的现场'};
const kind={added:'新增',deleted:'删除',modified:'修改'};
const state={adopted:'采用备选',testing:'对照中',retained:'保留原方案',superseded:'现场已更新',interrupted:'已中断',adopting:'核对采用结果'};
const valid=t=>t&&t===s.inspector&&t.tab==='compare'&&t.uid===s.modalId&&t.job===s.jobId&&t.run===s.run?.id;
const pathList=xs=>(xs||[]).map(x=>`<code>${e(x)}</code>`).join(' ');
const attempt=(t,p)=>p?'第 '+p.number+' 次 · '+(type[p.kind]||'版本')+' · '+S.date(p.created,'full'):'';
function trials(items){
  if(!items?.length)return '';
  return `<section class="rc-trials"><h3>其他路线</h3><small>同一组检查分别运行。只有采用的代码能继续复验。</small>
  ${items.map(v=>`<details class="rc-trial"><summary>${e(state[v.state]||v.state)}　${e(v.question)}</summary>
    <p>${e(v.reason||'等待比较结果')}</p>
    <div class="rc-sides">${['base','alternative'].map(side=>`<div><b>${side==='base'?'原实现':'备选'} · ${short(v[side])||'未保存'}</b>
      ${(v.probes||[]).filter(p=>p.side===side).map(p=>`<div class="rc-probe"><b>${e(({passed:'通过',failed:'未通过'})[p.status]||'未确认')}</b>
        <code>${short(p.check)}</code><p>${e(p.detail)}</p></div>`).join('')||'<p>暂无实测</p>'}</div>`).join('')}</div>
    <small>${Number(v.calls)||0} 次调用 · ${e(S.duration(v.seconds||0))} · 计入本轮预算</small></details>`).join('')}</section>`;
}
function handoff(d,v){
  const h=v.handoff?.handoff_scope,m=v.handoff?.impact_comparison;
  if(!h&&!m)return '';
  return `<details class="rc-explain"><summary>上游变更后如何复验</summary>
    <p>${e(h?.summary||'')}</p>
    ${h?.changed?.length?`<p>上游变化　${pathList(h.changed)}</p>`:''}
    ${h?.restored?.length?`<p>沿用实现　${pathList(h.restored)}</p>`:''}
    ${h?.conflicts?.length?`<p>需要联调　${pathList(h.conflicts)}</p>`:''}
    ${m?`<p>原范围 ${m.complete} 项 · 建议 ${m.suggested} 项 · 实际记录 ${m.executed} 项</p>
      <p>${m.missed?.length?'建议以外仍有异常，已保留全量复验范围。':'缩小范围仅作比较，未据此跳过检查。'}</p>`:''}</details>`;
}
function measured(t,p,v){
  const proof=v.evidence,history=v.approved_then?'此提交有当时的批准记录。':'没有找到此提交的批准记录。';
  return `<div class="rc-proof"><div><b>当时的检查</b>
    <p>${proof?.plan?`同批通过 ${proof.passed} 项 · 失败 ${proof.failed} 项${proof.other?' · 未确认 '+proof.other+' 项':''}`:'没有能对应到这次提交的检查。'}</p>
    <small>${history}旧结论不会用于新版本。</small></div>
    ${proof?.seq?b('traceRecord','shield','查看原实测','small',`data-attempt="${e(p.attempt)}" data-tab="tests" data-seq="${proof.seq}"`):
      b('taskTab','history','处理经过','small','data-tab="trace"')}</div>`;
}
function details(t,v){
  const p=v.points.find(x=>x.id===v.selected);
  const header=`<div class="rc-head"><div><h3>版本对照</h3><small>查看记录和差异不调用模型，也不修改文件。</small></div>
    ${b('rcReload','repeat','重新核对','small')}</div>`;
  if(!p)return header+`<div class="rc-empty">${e(v.reason||'此处还没有保存的版本。')}</div>`;
  const inputs=Object.keys(p.inputs||{}),changed=v.changes||[];
  const from=`<label class="rc-label">从保存的版本看向当前工作区<select id="rc-points">
    ${v.points.map(x=>`<option value="${e(x.id)}" ${x.id===p.id?'selected':''}>${e(attempt(t,x))} · ${short(x.candidate)}</option>`).join('')}</select></label>`;
  const why=v.reason||(v.archived?'这条路线已撤回，仍可回看。':!v.same_inputs?'上游或企划已变化，不能直接沿用这个候选。':'');
  return header+from+`<div class="rc-sides rc-versions">
    <div><span>保存时</span><strong>${short(p.candidate)}</strong><small>基于 ${short(p.checkout)}${inputs.length?' · '+inputs.length+' 项输入':''}</small></div>
    <div><span>当前</span><strong>${short(v.head)||'暂时无法核对'}</strong>
    <small>${v.state_id?changed.length+' 个文件不同 · '+v.pending.length+' 项未提交':'保留原工作区'}</small></div></div>
    ${why?`<div class="rc-warning">${e(why)}</div>`:''}
    ${measured(t,p,v)}${handoff(t.detail,v)}
    ${v.pending?.length?`<details class="rc-explain"><summary>查看尚未提交的内容 · ${v.pending.length}</summary>${pathList(v.pending)}</details>`:''}
    ${v.state_id&&!changed.length?'<p class="rc-equal">文件内容一致，无需回退代码。</p>':''}
    ${changed.length?`<div class="rc-diff"><div class="rc-paths" role="group" aria-label="变更文件">
    ${changed.map((x,j)=>`<button type="button" data-action="rcFile" data-index="${j}" aria-pressed="false">
      <span class="rc-${x.kind}">${kind[x.kind]}</span><code>${e(x.path)}${x.pending?' · 未提交':''}</code></button>`).join('')}</div>
    <div id="rc-code" tabindex="0" aria-live="polite"><p>选择文件查看差异。红色为保存时的行，绿色为当前行。</p></div></div>`:''}`;
}
function choices(t,v){
  const d=t.detail,n=s.run?.nodes.find(n=>n.id===t.id);
  if(!s.run?.active||!n)return '<p class="rc-empty">这是历史运行。需要修改时，可从已交付版本发起迭代。</p>';
  if(!v.current||!d.checkpoint?.checkout)return '';
  if(v.current!==n.attempt||d.attempt?.id!==v.current)return b('rcLatest','history','回到最新尝试再选择恢复方式','small');
  const pending=d.actions?.find(x=>x.state==='queued'&&x.payload?.recovery);
  const why=d.hold?'已接管。交还前不会切换工作区。':pending?'已登记恢复请求。等待执行者接收。':
    d.busy||n.state==='running'?'当前任务正在执行。进度停稳后可选择恢复方式。':
    S.pendingChoice?.(t.id)?'有一项产品决定待讨论，请先核对最新要求。':'';
  if(why)return `<p class="rc-empty">${e(why)}</p>`;
  const pick=v.same_inputs&&v.available&&v.state_id&&!v.archived&&v.changes?.length;
  const count=d.impact?.revalidate?.length;
  const flag=(name,title,explain)=>`<label><input type="checkbox" name="${name}"><span><b>${title}</b><small>${explain}</small></span></label>`;
  return `<form data-form="rcContinue" class="rc-next"><h3>如何继续</h3>
    <p>可组合选择。沿用最新需求和决定。${count?'另有 '+count+' 个下游节点需要复验。':''}</p>
    ${flag('observe','先补测','先在副本上核对现象，再决定是否改动代码。')}
    ${flag('fresh','重新分析','保留反例和用户意见，放下之前的推断。')}
    ${pick?flag('point','从所选版本继续','另建分支，当前工作区保留。当前更改不会自动带入所选版本。'):''}
    <textarea name="text" rows="2" maxlength="16000" placeholder="可补充希望优先检查的现象或线索" aria-label="恢复说明"></textarea>
    <div class="rc-head"><small>提交后可能使用模型和测试预算。${s.job?.status==='paused'?'暂停时仅登记。':''}</small>
      <button type="submit" class="btn primary">${i('play',15)} 提交并复验</button></div></form>`;
}
function applyChoices(t,v){
  const box=$('#rc-options');
  if(!box)return;
  const html=choices(t,v);
  if(t.rc.choices!==html){box.innerHTML=html;t.rc.choices=html;}
}
function highlight(raw){
  return raw.split('\n').map((line,k)=>{
    const style=k<2||line.startsWith('@@')?'head':line[0]==='+'?'add':line[0]==='-'?'del':'ctx';
    return `<span class="rc-${style}line">${e(line)||' '}</span>`;
  }).join('');
}
function validView(t,req){
  return valid(t)&&t.rc===req&&!req.controller.signal.aborted;
}
async function read(t,body,point){
  if(!valid(t))return;
  t.rc?.controller.abort();
  const r=t.rc={controller:new AbortController(),version:s.run.plan_ref.version,file:0,attempt:t.attempt};
  body.innerHTML='<div class="boot"><span class="spin"></span> 正在对照本机代码…</div>';
  try{
    const v=await S.outcome('recovery',{task:t.id,attempt:t.attempt,point},r.controller.signal);
    if(!validView(t,r))return;
    r.view=v;
    body.innerHTML=`<section class="rc-body">${details(t,v)}<div id="rc-trials">${trials(t.detail.trials)}</div><div id="rc-options"></div></section>`;
    const picker=$('#rc-points');
    if(picker)picker.onchange=()=>read(t,body,picker.value);
    r.trials=JSON.stringify(t.detail.trials);
    applyChoices(t,v);
  }catch(err){
    if(validView(t,r)&&err.name!=='AbortError')body.innerHTML=S.empty('alert','暂时无法核对版本',err.message,b('rcReload','repeat','重新核对'));
  }
}
A.rcFile=async el=>{
  const t=s.inspector,r=t?.rc,v=r?.view;
  if(!v||!validView(t,r)||!el.isConnected)return;
  const entry=v.changes[+el.dataset.index],path=entry.path,number=++r.file;
  const box=$('#rc-code');
  for(const x of document.querySelectorAll('.rc-paths button'))x.setAttribute('aria-pressed',String(x===el));
  box.textContent='正在读取差异…';
  try{
    const more=await S.outcome('recovery',{task:t.id,attempt:r.attempt,point:v.selected,path},r.controller.signal);
    if(!validView(t,r)||number!==r.file)return;
    if(more.state_id!==v.state_id||v.current!==more.current)throw new Error('当前文件已变化，请重新核对后查看。');
    box.innerHTML=`<p><code>${e(path)}</code></p>`+(more.diff?`<pre>${highlight(more.diff)}</pre>`:'')+
      `<p>${e(more.notice||(more.truncated?'仅展示前段差异，请在分支中查看完整文件。':!more.diff?'内容为空或仅文件属性、换行有变化。':''))}</p>`;
    box.scrollTop=0;
  }catch(err){
    if(validView(t,r)&&number===r.file)box.textContent=err.message;
  }
};
A.rcReload=()=>{const t=s.inspector;if(valid(t))return read(t,$('#nodebody'),t.rc?.view?.selected);};
A.rcLatest=()=>{const t=s.inspector;if(valid(t))return S.showTask(t.id,'compare',null,null,t.step,t.drafts);};
F.rcContinue=async(data,form)=>{
  const t=s.inspector,r=t?.rc,v=r?.view,n=s.run?.nodes?.find(x=>x.id===t?.id);
  if(!v||!validView(t,r)||!form.isConnected||!s.run?.active||!v.current||v.current!==n?.attempt||
     v.current!==t.detail.attempt?.id||r.version!==s.run.plan_ref.version)throw new Error('节点或企划已变化，请重新核对。');
  const recovery={},parts=[];
  if(data.observe){parts.push('先在独立副本补测');recovery.observe=true;}
  if(data.fresh){parts.push('根据当前事实重新分析');recovery.fresh=true;}
  if(data.point){parts.push('从所选代码版本另建分支');Object.assign(recovery,{point:v.selected,state_id:v.state_id});}
  if(!parts.length)throw new Error('请先选择希望如何继续。');
  const text=[parts.join('，')+'。',data.text?.trim()].filter(Boolean).join('\n');
  const signature=JSON.stringify([recovery,text]);
  if(signature!==r.signature){r.request=S.key();r.signature=signature;}
  const receipt=await S.operate('repair',{task:t.id,attempt_id:v.current,version:r.version,subtask:t.step||undefined,
    text,recovery,request_id:r.request});
  if(!validView(t,r))return;
  S.toast(receipt.paused?'已登记，恢复运行后复验。':'已登记，正在等待复验结果。');
  $('#rc-options').textContent='已登记，等待新的执行记录。';
  await S.refresh();
};
S.stopCompare=t=>t?.rc?.controller.abort();
S.compareTask=(t,body,reset)=>{
  if(reset||!t.rc||t.rc.controller.signal.aborted)return read(t,body);
  if(!t.rc.view)return;
  applyChoices(t,t.rc.view);
  const box=$('#rc-trials'),next=JSON.stringify(t.detail.trials);
  if(box&&t.rc.trials!==next){box.innerHTML=trials(t.detail.trials);t.rc.trials=next;}
};
})(Studio);
