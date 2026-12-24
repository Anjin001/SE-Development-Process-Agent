/* Discussion is deliberately separate from requests that modify a running branch. */
'use strict';
((S)=>{
const {$,esc:e,icon:i,button:b,empty,state:s,actions:A,forms:F,date,get,post,close,panel,markdown,toast,refresh}=S;
const node=id=>s.run?.nodes.find(n=>n.id===id);
const btn=(x,text='讨论并决定')=>b('decisions','people',text,'primary small',`data-uid="${e(x.uid)}"`);
const choiceRequests=j=>j.decisions_waiting.map(x=>`<section class="decision d-case">
  <div class="between"><b>${i('people',16)} ${e(x.task)} · ${x.visual?'美术评审':'产品取舍'}</b><small>${j.decision_wait?'已保留执行现场':'其他独立工作可以继续'}</small></div>
  <h3>${e(x.question)}</h3>${x.recommendation?`<p>主理人建议　${e(x.recommendation)}</p>`:''}
  <div class="k-tags">${btn(x)}${b('node','graph','查看受影响节点','small',`data-task="${e(x.task)}" data-tab="detail"`)}</div>
</section>`).join('');
const pendingChoice=id=>(s.job?.decisions_waiting||[]).find(x=>x.task===id)||
  (s.job?.decisions_waiting||[]).find(x=>x.affected?.includes(id));
function nodeDiscussion(t){
  const request=pendingChoice(t.id);
  if(request)return `<div class="d-inline"><b>产品取舍待确认</b><p>${e(request.question)}</p>${btn(request)}</div>`;
  if(!s.run.active||t.detail.hold||t.attempt&&t.attempt!==node(t.id)?.attempt)return '';
  if(t.detail.task.state==='done')return `<div class="k-tags">${b('openChoice','people','发起产品讨论','small',`data-task="${e(t.id)}"`)}</div>`;
  if(t.detail.task.state!=='failed')return '';
  return `<div class="d-inline"><b>先由主理人排查</b><p>实现或联调问题可以交给主理人。只有涉及产品取舍才需要另开讨论。</p>
   <div class="k-tags">${b('delegateFix','sliders','交给主理人','small primary',`data-task="${e(t.id)}"`)}
   ${b('openChoice','people','发起产品讨论','small',`data-task="${e(t.id)}"`)}</div></div>`;
}
A.delegateFix=el=>S.openLead({task:el.dataset.task,text:'请核对这个节点的改动和实测，判断问题是否仍在，找出原因并协调修复、复验。保留原需求。'});
A.openChoice=el=>{
  const task=el.dataset.task;
  panel('发起产品讨论',`<form data-form="openChoice"><div class="diabody"><input type="hidden" name="task" value="${e(task)}">
    <label>需要决定什么<textarea name="text" required rows="4" placeholder="描述两个要求之间的冲突，或需要确认的产品行为…"></textarea></label>
    <p>将暂时保留 ${e(task)} 的现场。其他可以独立开展的工作继续进行，讨论草稿不会进入执行指令。</p></div>
    ${S.foot('开始讨论')}</form>`,{kind:'editing',symbol:'people'});
};
F.openChoice=async data=>{
  const item=await post('decision_open',{...data,run:s.job.run_id});
  await refresh();await openDiscussion(item.uid);
};
let opened=null;
const draftKey=x=>'se-decision-'+s.jobId+'-'+x.uid;
const valid=x=>x===opened&&s.jobId===x.job&&s.job.run_id===x.run&&$('#panel').open&&$('#d-root');
const tags=items=>items.map(id=>`<span class="k-pill" title="${e(node(id)?.title||id)}">${e(id)}</span>`).join(' ');
const lines=text=>e(text).replace(/\n/g,'<br>');
function thread(x){
  return x.messages.concat((x.late||[]).map(m=>({...m,obsolete:true}))).map((m,j)=>`<div class="d-msg">
    <strong>${m.obsolete?'旧版本的延迟答复 · 仅供回看':'我的问题'}</strong><p>${lines(m.question)}</p>
    <strong>主理人 · ${date(m.at)}</strong><div class="markdown compact">${markdown(m.answer,'discuss-'+j).html}</div></div>`).join('');
}
function render(item,prefill=''){
  const x=opened={...item,job:s.jobId};
  const blocked=x.state!=='open';
  const options=[...new Set([x.recommendation,...x.options].filter(Boolean))];
  const text=sessionStorage.getItem(draftKey(x))||'';
  const content=`<div class="diabody k-dialog" id="d-root">
    <div class="d-sub">${i('people',16)} ${e(x.task)} · ${e(node(x.task)?.title||'产品选择')} · ${x.state==='withdrawn'?'已撤回':blocked?'已确认':'等待决定'}</div>
    <h2>${e(x.question)}</h2>
    ${x.changed?'<div class="k-note">讨论开始后编排或规划有更新。下方已按当前版本重新计算影响，请核对后再决定。</div>':''}
    ${x.background?`<p>${lines(x.background)}</p>`:''}${x.impact?`<p><b>对使用者的影响　</b>${lines(x.impact)}</p>`:''}
    <div class="d-affected"><div><small>需要复验</small><div class="k-tags">${tags(x.affected||[])}</div></div>
      <div><small>保留进度</small><div class="k-tags">${tags(x.retained||[])||'当前无独立分支'}</div></div></div>
    ${options.length?`<h3>${blocked?'讨论过的选择':'选择后可继续修改'}</h3><div class="d-options">${options.map((o,k)=>`<button type="button" data-action="dFill" data-index="${k}" ${blocked?'disabled':''}>
     <span>${o===x.recommendation?'主理人建议':'可选方案'}</span><div>${lines(o)}</div>${i('next',15)}</button>`).join('')}</div>`:''}
    <section class="d-discuss"><h3>和主理人讨论</h3><p>这里的问答单独保存。未确认的设想和建议不会发给开发 Agent。</p>
      <div id="d-thread">${thread(x)}</div>
      ${blocked?'':`<form data-form="dDiscuss" id="d-ask"><input aria-label="讨论问题" name="question" value="${e(prefill)}" placeholder="先问清影响、代价或其他选择…" required autocomplete="off">
        <button class="btn" type="submit">${i('chat',16)} 只讨论</button></form><small>每次讨论会使用一次主理人调用。</small>`}</section>
    ${x.state==='withdrawn'?'<p>讨论已撤回，沿用原方案。</p>':blocked?`<h3>确认的决定</h3><p>${lines(x.resolution)}</p>`:
      `<form data-form="dConfirm" id="d-confirm">${x.visual?S.visualControls():''}<label>最终决定<textarea name="text" rows="3" required placeholder="写清采用的做法和保留的行为，避免只写“选第二种”。">${e(text)}</textarea></label>
        <small>相关任务只收到最终决定，讨论记录留在这里。企划和规划将更新并保留旧版，独立成果继续沿用，系统权限保持不变。</small></form>`}
    </div><div class="diafoot">${b('close','',blocked?'关闭':'稍后再看','quiet')}${!blocked&&x.manual?b('dWithdraw','history','撤回讨论','small'):''}${blocked?'':b('dReload','repeat','刷新范围','small')}
    ${blocked?'':`<button class="btn primary" type="submit" form="d-confirm">${i('check',17)} 确认决定并复验</button>`}</div>`;
  panel(x.visual?'美术评审':'产品讨论',content,{kind:'editing d-modal'+(x.visual?' ds-large':''),symbol:'people'});
  if(x.visual&&!blocked)S.visualEvidence(x);
  x.choices=options;
  if(!blocked)$('#d-confirm textarea').oninput=ev=>sessionStorage.setItem(draftKey(x),ev.target.value);
  if(prefill)$('#d-ask input')?.focus();
}
function chooseDiscussion(text=''){
  const available=s.job.decisions_waiting||[];
  panel('选择要讨论的产品取舍',`<div class="diabody stack">
    ${available.map(x=>b('chooseCase','people',x.task+' · '+x.question,'',`data-uid="${e(x.uid)}"`)).join('')}
  </div>`,{symbol:'people',sub:'草稿只会带到你选择的讨论，不会派给执行者。'});
  $('#panel').dataset.choiceDraft=text;
}
A.chooseCase=el=>openDiscussion(el.dataset.uid,$('#panel').dataset.choiceDraft||'');
async function openDiscussion(uid,prefill=''){
  if(!uid&&s.job.decisions_waiting?.length>1)return chooseDiscussion(prefill);
  const job=s.jobId,generation=s.generation,slot=$('#panel').firstElementChild;
  const cases=await get('decisions');
  if(job!==s.jobId||generation!==s.generation||slot!==$('#panel').firstElementChild)return;
  const item=uid?cases.find(c=>c.uid===uid):cases.find(c=>c.state==='open');
  if(!item)throw new Error('当前没有待处理的产品讨论。');
  render(item,prefill);
}
A.dHistory=async()=>{
  const rows=await get('decisions');
  const content=rows.length?rows.map(r=>`<div class="d-inline"><b>${e(r.task)} · ${r.state==='open'?'待讨论':r.state==='decided'?'已决定':'已撤回'} · ${date(r.created)}</b>
    <p>${lines(r.question)}</p>${r.resolution?`<p>${lines(r.resolution)}</p>`:''}${btn(r,r.state==='open'?'讨论并决定':'回看讨论')}</div>`).join(''):
   empty('people','没有需要你决定的分歧','日常修复与团队内部的技术复议由主理人负责。影响产品取舍的问题会单独出现在这里。');
  panel('产品讨论记录',`<div class="diabody stack">${content}</div>`,{symbol:'people'});
};
A.decisions=el=>openDiscussion(el.dataset.uid);
A.dReload=()=>openDiscussion(opened.uid,$('#d-ask input')?.value||'');
A.dFill=el=>{
  const area=$('#d-confirm textarea');area.value=opened.choices[+el.dataset.index]||'';
  area.dispatchEvent(new Event('input'));area.focus();area.scrollIntoView({block:'nearest'});
};
F.dDiscuss=async({question},form)=>{
  const x=opened;
  if(!valid(x)||x.inFlight)return;
  x.inFlight=true;
  const submit=$('[form="d-confirm"]');
  submit.disabled=true;
  try{
    const result=await post('decision_discuss',{run:x.run,task:x.task,uid:x.uid,token:x.token,text:question,request_id:S.key()});
    if(!valid(x))return;
    if(result.state!=='open'){render(result);return;}
    Object.assign(x,result);
    $('#d-thread').innerHTML=thread(x);
    if(form.elements.question.value===question)form.reset();
    if(form.elements.question.value===question)form.elements.question.value='';
    $('#d-ask').scrollIntoView({block:'nearest'});
    if($('#compose')?.value.trim()===question)$('#compose').value='';
  }finally{x.inFlight=false;if(submit.isConnected)submit.disabled=false;}
};
A.dWithdraw=async()=>{
  const x=opened;
  if(!valid(x)||x.inFlight||!x.manual)return;
  x.inFlight=true;
  try{
    await post('decision_withdraw',{run:x.run,task:x.task,uid:x.uid,token:x.token,request_id:S.key()});
    sessionStorage.removeItem(draftKey(x));
    if(valid(x)){close();await refresh();toast('讨论已撤回，沿用原方案，记录仍可回看。');}
  }finally{x.inFlight=false;}
};
F.dConfirm=async({text,visual_action,shot,card})=>{
  const x=opened;if(!valid(x)||x.inFlight)return;
  x.inFlight=true;
  try{
    const evidence=shot&&x.shots?.[shot]||undefined;
    await post('decision_confirm',{run:x.run,task:x.task,uid:x.uid,token:x.token,text,visual_action,evidence,
      card:visual_action==='history'?card:undefined,request_id:S.key()});
    sessionStorage.removeItem(draftKey(x));
    if(valid(x)){close();await refresh();toast('已保存最终决定，保留未受影响的成果。');}
  }finally{x.inFlight=false;}
};
Object.assign(S,{choiceRequests,nodeDiscussion,openDiscussion,pendingChoice,chooseDiscussion});
})(Studio);
