'use strict';
((S)=>{
const {$,esc:e,button:b,icon:i,state:s,actions:A,post,refresh,toast}=S;
const phases={probe:'技术验证',slice:'最小可用版'};
S.workPhase=n=>phases[n.milestone?.kind]||'';
S.checkpointInfo=n=>{
  const label=S.workPhase(n);
  if(!label)return '';
  const result=s.run?.workshop?.verified?.find(v=>v.task===n.id&&v.commit===n.commit);
  return `<section class="ev-examples"><h4>${label} · ${result?'已有实测记录':'等待实测与复核'}</h4>
    ${n.milestone.objective?`<p>${e(n.milestone.objective)}</p>`:''}
    ${result?`<p>${e(result.summary)}</p><small>${result.checks.length} 项功能检查 · 版本 ${e(result.commit.slice(0,8))} · 详见实测记录</small>`
      :'<small>仅发现工具或展示原型，还不能证明这条路径可用。</small>'}</section>`;
};
function program(p,editable){
  const picked=p.chosen, local=!!p.options.length;
  const status=picked?'本轮已选':p.direct?'命令可用性待实测':local?'有本机候选':'暂未找到';
  const choices=picked?[picked]:p.options;
  return `<div class="ws-program">
    <div class="ws-line"><code>${e(p.command)}</code><span class="ws-state ${picked?'chosen':!p.direct?'check':''}">${status}</span>
    <span>${e(p.purpose||'')}</span>${!picked&&p.direct?`<small>PATH · ${e(p.direct.file)}</small>`:''}</div>
    ${choices.map(x=>`<div class="ws-line ws-location"><span>${e(x.path)}${picked?` <small>SHA-256 · ${e(picked.sha.slice(0,12))}</small>`:''}</span>
      ${editable?b('toolBind',picked?'repeat':'check',picked?'取消选择':'本轮使用','small',`data-command="${e(p.command)}" data-id="${picked?'':e(x.id)}"`):''}</div>`).join('')}
    </div>`;
}
S.workshopPanel=(ws,kind,editable)=>{
  if(!['technology','product'].includes(kind))return '';
  const programs=ws?.programs||[], choices=programs.filter(p=>p.options.length&&!p.chosen&&!p.direct);
  const steps=Object.entries(phases).filter(([key])=>ws?.[key]);
  if(kind==='product')return !choices.length||!editable?'':`<div class="ws-line ws-callout">${i('terminal',17)}
    <span>发现 ${choices.length} 种未加入系统路径的工具，可随方案选用。未选择时主理人可考虑其他路线。</span>
    ${b('readDoc','','查看候选','small','data-kind="technology"')}</div>`;
  if(!steps.length&&!programs.length&&!editable)return '';
  return `<details class="card ws-panel" ${programs.length||steps.length||$('#ws-command')?.closest('details')?.open?'open':''}>
    <summary>专业工具与先行验证 <small>${programs.length?`${programs.length} 种工具 · `:''}${editable?'随方案确认，可选':'本轮规划'}</small></summary>
    ${steps.length?`<div class="ws-stages">${steps.map(([key,label])=>`<div><b>${label}</b><p>${e(ws[key])}</p></div>`).join('')}</div>`:''}
    ${programs.map(p=>program(p,editable)).join('')}
    ${editable?`<div class="ws-line ws-find"><input id="ws-command" aria-label="查找工具命令名" maxlength="64" placeholder="输入命令名，补充或重新查找">
      ${b('toolFind','search','查找本机','small')}<small>只查询本机记录。选用前请核对来源。不会自动安装或修改系统路径。</small></div>`:''}</details>`;
};
async function change(data){
  const job=s.jobId;
  await post('tool_choice',{confirmation:s.job.confirmation,...data});
  if(s.jobId!==job||s.page!=='proposal')return;
  await refresh();
  toast(data.find?'已更新本机查找结果':data.id?'已为本轮选择，确认方案后生效':'已取消本轮选择');
}
A.toolFind=()=>change({command:$('#ws-command').value.trim(),find:true});
A.toolBind=el=>change({command:el.dataset.command,id:el.dataset.id});
})(Studio);
