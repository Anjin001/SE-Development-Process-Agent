'use strict';
((S)=>{
const {$,$$,esc:e,button:b,icon:i,state:s,actions:A,views:V,forms:F,get,post,panel,close,toast,jobLink}=S;
const scopes={design:'提案',plan:'规划',develop:'开发',review:'评审'};
const prefs={balanced:'平衡 · 遇到分歧时询问',auto:'自主 · 自行判断普通审美',strict:'严格 · 成品视觉需要确认',manual:'人工指导 · 每个视觉节点都询问'};
let active;
const valid=x=>active===x&&x.job===s.jobId&&s.page==='atelier'&&$('#studio-design');
async function send(op,data={}){
  const x=active;
  if(!valid(x))throw Error('项目已切换');
  const reply=await post('design',{op,token:x.token,...data});
  if(!valid(x))throw Error('项目已切换，返回原项目查看结果。');
  if(reply.token)x.token=reply.token;
  return reply;
}
async function act(op,data){await send(op,data);close();await S.routeNow();}
const tag=t=>`<span class="ds-chip">${e(t)}</span>`;
const options=o=>Object.entries(o).map(([k,t])=>`<option value="${e(k)}">${e(t)}</option>`).join('');
const num=n=>String(n).padStart(2,'0');
function skill(v,on=false){
  const remote=v.origin!=='bundled';
  const suggested=remote?['design']:v.id==='release'?['review','plan']:['design','develop','review'];
  return `<article class="ds-skill" data-skill="${e(v.id)}">
    <label class="ds-headline"><input type="checkbox" class="ds-tick" ${on?'checked':''}><strong>${e(v.title)}</strong>
    ${tag(remote?'外部说明':on?'推荐':'内置')}</label>
    <p>${e(v.summary)} ${active.notes[v.sha]?tag('项目反馈 · '+active.notes[v.sha].feedback):''}</p><div class="ds-scope">${Object.entries(scopes).map(([id,label])=>`<label><input type="checkbox" value="${id}" ${suggested.includes(id)?'checked':''}>${label}</label>`).join('')}</div>
    <details ${remote?'open':''}><summary>查看来源和使用说明</summary>
    <small>${e(v.source)} ${e(v.path||'')} · ${e(v.sha.slice(0,12))}</small><pre>${e(v.content)}</pre>
    ${remote?`<label class="ds-permit"><input class="ds-consent" type="checkbox">允许在本轮所选阶段导入这份说明。不会安装脚本或依赖。</label>`:''}</details></article>`;
}
const results=list=>list.map(r=>`<div class="ds-remote"><div><b>${e(r.repo)}</b> ${tag(r.license)}<p>${e(r.summary)}</p></div>
   ${b('dsTree','folder','查看技能','small',`data-repo="${e(r.repo)}"`)}</div>`).join('')||'<p>未找到匹配项。可输入其他关键词或指定已知仓库。</p>';
function pick(x){
  const a=x.design,only=a.mode==='skills';
  const proposed=a.mode==='art'&&a.view_plan?.views?.length;
  return `${proposed?S.viewSets.checklist(a):''}${S.viewSets.approach(a)}<div class="ds-note"><strong>主理人的建议</strong><p>${e(a.reason)}</p>
    ${a.directions.length?`<ol>${a.directions.map(d=>`<li>${e(d)}</li>`).join('')}</ol>`:''}</div>
    ${proposed?`<details class="ds-public vs-methods"><summary>专业技能与来源 · 已推荐 ${a.recommended.length} 项</summary>`:''}
    <div class="ds-bar"><h2>本轮启用的专业方法</h2>${b('dsClear','','清空勾选','small')}</div>
    <section class="ds-grid" id="ds-skills">${x.skills.map(v=>skill(v,a.recommended.includes(v.id))).join('')}</section>
    ${a.remote.length?`<div class="ds-row">已保存的外部说明，需重新勾选授权 ${a.remote.map(v=>b('dsSaved','document',v.title,'small',`data-id="${e(v.id)}"`)).join('')}</div>`:''}
    <details class="ds-public" ${a.results.length?'open':''}><summary>查找外部 Skill ${a.results.length?' · '+a.results.length+' 个仓库':''}</summary>
    <p>搜索仅向 GitHub 发送输入的关键词。请核对来源、许可和原文，外部说明可能含不可信指令。只导入 SKILL.md，不运行安装脚本。</p>
    <div class="ds-row"><input id="ds-query" aria-label="公开技术关键词" maxlength="72" value="${e(a.query)}" placeholder="例如 UI design">
    ${b('dsSearch','search','搜索 GitHub','small')}</div>
    <div id="ds-results">${a.results.length?results(a.results):''}</div>
    <div class="ds-row"><input id="ds-repo" aria-label="GitHub 仓库" placeholder="所有者/仓库名">${b('dsTree','folder','按仓库查找','small')}</div>
    <div id="ds-files"></div></details>
    <details class="ds-public"><summary>从本地导入 SKILL.md</summary>
      <p>选择一份 UTF-8 文本，预览时仅保存到本项目。不会上传给 GitHub。确认启用后，所选模型会读到说明内容，请先移除私人信息。</p>
      <div class="ds-row"><input id="ds-local" type="file" accept=".md" aria-label="本地技能说明">
      ${b('dsLocal','document','预览本地说明','small')}</div></details>
    ${proposed?`</details><details class="ds-public"><summary>另外制作可点击的界面示意</summary>`:''}
    <div class="ds-options">
    ${only?'':`<label>可点击原型数量<select id="ds-count"><option value="2">2 份</option><option value="1">1 份</option><option value="custom">自定数量</option></select>
       <input id="ds-count-custom" type="number" value="3" min="1" step="1" aria-label="自定原型份数" hidden></label>
     ${proposed?'':`<label>主观美术判断<select id="ds-pref">${options(prefs)}</select></label>`}
     <label class="ds-wide">重点比较什么 <small>可选</small><textarea rows="2" id="ds-note" placeholder="写下希望对照的操作、状态或视觉差异。"></textarea></label>`}
    <div class="ds-row ds-wide">${b('dsGenerate','play',only?'采用所选技能':'生成交互原型','primary')}
    ${proposed?'':b('dsSkip','','全部跳过','quiet')}<small>${only?'仅当前项目，原有权限不变':'每份原型占用一次 CLI 调用，用于试用界面交互。'}</small></div></div>
    ${proposed?`</details><label>主观美术判断<select id="ds-pref">${options(prefs)}</select></label>`:''}`;
}
A.dsClear=()=>$$('.ds-tick').forEach(el=>el.checked=false);
A.dsSearch=async()=>{const r=await send('search',{query:$('#ds-query').value});$('#ds-results').innerHTML=results(r.results);};
A.dsTree=async el=>{
  const repo=el.dataset.repo||$('#ds-repo').value.trim();$('#ds-repo').value=repo;
  const {files}=await send('tree',{repo});
  $('#ds-files').innerHTML=files.map(f=>`<div class="ds-remote"><b>${e(f.path)}</b>${b('dsExternal','document','预览说明','small',`data-blob="${e(f.blob)}" data-path="${e(f.path)}" data-repo="${e(repo)}"`)}</div>`).join('')||'<p>未找到可导入的 SKILL.md。可继续使用内置能力。</p>';
};
A.dsLocal=async()=>{
  const file=$('#ds-local').files[0];
  if(!file||!file.name.toLowerCase().endsWith('.md')||file.size>96000)throw Error('请选择 96 KB 以内的 Markdown 文件。');
  let content;
  const x=active;
  try{content=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());}
  catch{throw Error('无法读取文件，请确认说明为 UTF-8 文本。');}
  if(valid(x))revealSkill(await send('local',{content}));
};
A.dsExternal=async el=>{
  const item=await send('preview',{repo:el.dataset.repo,path:el.dataset.path,blob:el.dataset.blob});
  revealSkill(item);
};
A.dsSaved=async el=>{
  const x=active, item=await get('design',{remote:el.dataset.id});
  if(valid(x))revealSkill(item);
};
function revealSkill(item){
  const find=()=>$('#ds-skills [data-skill="'+item.id+'"]');
  if(!find())$('#ds-skills').insertAdjacentHTML('beforeend',skill(item));
  find().scrollIntoView({block:'center'});
};
S.designSkills=()=>{
  const skills={},reviewed=[];
  for(const node of $$('#ds-skills [data-skill]')){
    if(!$('.ds-tick',node).checked)continue;
    const id=node.dataset.skill;
    if($('.ds-consent',node)&&!$('.ds-consent',node).checked)throw Error('请阅读所选外部技能的说明，再确认是否导入。');
    skills[id]=$$('.ds-scope input:checked',node).map(el=>el.value);
    if(!skills[id].length)throw Error('请选择该技能的使用阶段，或取消勾选。');
    if($('.ds-consent',node))reviewed.push(id);
  }
  return {skills,reviewed,preference:$('#ds-pref')?.value||'balanced'};
};
A.dsGenerate=async()=>{
  const field=$('#ds-count'),count=Number(field?.value==='custom'?$('#ds-count-custom').value:field?.value||1);
  if(!Number.isSafeInteger(count)||count<1)throw Error('请输入想看的原型份数。');
  await act('generate',{...S.designSkills(),count,note:$('#ds-note')?.value||''});
};
A.dsSkip=()=>act('skip');
const docNames={product:'产品企划书',technology:'技术规划',interface:'交互原型'};
const adopting=(a,j=s.job)=>a.step==='selected'&&!!a.winner&&j.stage==='confirm'&&!j.run_id;
function pickedTitle(a){
  const main=a.cards.find(c=>c.id===a.winner);
  return main?((a.inherited_from?'沿用 v'+a.inherited_from+' 主稿 #':'已采用 #')+num(main.number)+' · '+main.title):'视觉方向已选定';
}
function reviewProgress(a){
  const j=s.job,docs=s.docs?.documents||{},draft=s.docs?.drafting;
  const pending=s.docs?.pending||[],current=pending[0],ready=j.status==='gate'&&j.gate==='spec'&&!j.executor_conflict;
  const busy=j.status==='running',paused=j.status==='paused',stopping=j.status==='pausing',failed=j.status==='failed';
  const active=current&&docNames[current],stamp=draft?.started||j.activity_at;
  const after=pending.slice(1).map(k=>docNames[k]).filter(Boolean);
  const title=j.executor_conflict?'需要核对本轮执行器':ready?'企划已就绪，等你确认':failed?'执行中断，已保留进度':paused?'已暂停，进度已保存':
    stopping?'正在暂停，等待当前调用收尾':busy?(active?'正在'+(docs[current]?'修订':'编写')+active:j.activity||'正在整理方案'):S.statusLabel(j);
  const elapsed=stamp&&busy?'已用 '+S.duration(Math.max(0,Date.now()/1000-stamp)):'';
  const help=j.executor_conflict?'请先核对原绑定和当前模型。':ready?'请核对下方的文档。只有点击「确认方案并开发」后才会开工。':
    failed?(j.failure?.detail||j.error||j.failure?.title||'在项目概览查看中断原因并从检查点继续。'):
    paused?'可以从检查点继续，已保存的版本会保留。':stopping?'已发出的调用仍可能返回。暂停后可从检查点继续。':
    busy?(after.length?'接下来准备'+after.join('、')+'，完成后等你确认。':'完成后等你确认，不会自动开工。'):j.activity;
  let hint='';
  if(busy||stopping){
    const signals={tool:'开始调用工具',tool_done:'工具已返回',note:'主理人已回复',text:'收到正文',received:'本次调用已返回',interrupted:'本次调用中断，正在核对进度'};
    const recent=draft?.updated?new Date(draft.updated*1000).toLocaleTimeString('zh-CN',{hour12:false}):'';
    const report=draft?.characters?'已收到 '+S.num(draft.characters)+' 字符':signals[draft?.event];
    hint=s.docs?.live_unavailable?'暂时无法读取调用记录，正在重试读取':report?['最近回报 '+recent,report,draft.event==='tool_done'&&!draft.characters?'等待正文':''].filter(Boolean).join(' · '):
      draft?'已发出请求，等待执行器返回':'等待本次调用记录';
  }
  const files=Object.entries(docNames).filter(([id])=>docs[id]||pending.includes(id));
  const items=files.map(([id,name])=>{
    const waiting=pending.includes(id),now=id===current,doc=docs[id];
    const state=waiting?now&&busy?(doc?'修订中':'编写中'):doc?'待修订':'待生成':'已保存';
    const sub=doc&&!(waiting&&id==='interface')?' · '+(waiting?'上版 ':'修订 ')+doc.revision:'';
    const link=doc&&(!waiting||id!=='interface')||now&&!!draft?.characters&&id!=='interface';
    const icon=!waiting?'ok':now&&busy?'pulse':'clock';
    const inside=`${i(icon,16)}<span><b>${name}</b><small>${state}${e(sub)}</small></span>${link?i('next',14):''}`;
    const cls='ds-file '+(!waiting?'done':now&&busy?'writing':'later');
    return link?`<button type="button" class="${cls}" data-action="readDoc" data-kind="${id}">${inside}</button>`:`<div class="${cls}">${inside}</div>`;
  }).join('');
  const call=j.executor_conflict||failed?jobLink('home','查看原因并处理','alert','btn primary small'):paused&&!j.decision_wait?
    b('resume','play','从检查点继续','primary small'):ready?jobLink('proposal','阅读并确认方案','document','btn primary'):
    jobLink('home','项目概览','chat','btn small');
  const node=draft?.node||(current?'confirm:'+current:'');
  return `<div class="ds-progress ${ready?'finished':failed||j.executor_conflict?'error':''}">
    <div class="ds-bar"><div class="ds-row"><span class="ds-phase">${i(ready?'ok':busy?'pulse':failed?'alert':'info',18)}</span>
      <strong role="status">${e(title)}</strong><small>${e([S.label(j.bound_provider||j.execution_backend),elapsed].filter(Boolean).join(' · '))}</small></div>
      <div class="ds-row">${b('dsLogs','terminal','提示词与日志','small',`data-node="${e(node)}"`)}${call}</div></div>
    <p class="ds-next">${e(help)}</p>
    ${draft?.note?`<div class="ds-report"><b>主理人</b><span>${e(draft.note)}</span></div>`:''}
    ${hint?`<small class="ds-recent">${e(hint)} · 自动更新</small>`:''}
    ${items?`<div class="ds-files">${items}</div>`:''}
    </div>`;
}
A.dsLogs=el=>S.prompts({node:el.dataset.node||'',scope:'workflow',provider:s.job.bound_provider||s.job.execution_backend||undefined});
S.updateDesignProgress=()=>{
  const slot=$('#ds-progress');
  if(!slot||!active||!valid(active)||!adopting(active.design))return;
  const markup=reviewProgress(active.design);
  if(markup===slot.lastMarkup)return;
  const was=slot.contains(document.activeElement)?document.activeElement.dataset:null;
  slot.innerHTML=markup;slot.lastMarkup=markup;
  if(was?.action)$$('button',slot).find(n=>n.dataset.action===was.action&&n.dataset.kind===was.kind)?.focus({preventScroll:true});
};
function tile(c,a,sideBySide=false){
  if(c.image&&(S.visualDesk.active()||S.visualDesk.busy()))return S.visualDesk.tile(c,a,S.visualDesk.active());
  const parent=a.cards.find(t=>t.id===c.parent),winner=c.id===a.winner;
  const button=(id,icon,label,cls='small')=>b(id,icon,label,cls,`data-card="${e(c.id)}"`);
  const view=button('dsTry','monitor',c.image&&!c.pages?'查看原图':'查看与试用');
  return `<article class="ds-card ${winner?'ds-win':''}" data-entry="${e(c.id)}">
    ${sideBySide?`<div class="ds-bar ds-caption"><b>${c.image&&!c.pages?'已选美术原图':c.pages?'已选原型':'已选视觉方向'} · #${num(c.number)}</b>${view}</div>`:''}
    <div class="ds-stage" data-preview="${e(c.id)}">正在加载设计…</div>
    <div class="ds-pad"><div class="ds-bar"><span class="ds-id">方案 ${num(c.number)}${parent?'　· 参考方案 '+num(parent.number):''}</span>
      ${tag(winner?'已采用':a.adopted_set?.some(ref=>ref.id===c.id)?'辅助参考':c.image?'美术参考':c.pages?'可点击原型 · '+c.pages+' 个场景':'设计说明')}</div>
      <h2>${e(c.title)}</h2><p>${e(c.summary)}</p>
      ${c.locked?`<small>保留　${e(c.locked)}</small>`:''}
      ${c.image?`<p>${e(c.image.description)}</p><small>${e(c.image.model)}${c.image.usage?.total_tokens?' · '+e(c.image.usage.total_tokens)+' Token':''}</small>`:''}
      ${sideBySide?'':`<div class="ds-row">${view}
       ${active.gate==='design'?(S.visualDesk.active()?button('vaToggleText','pin',s.job.visual_chat?.picks?.some(r=>r.number===c.number)?'移除参考':'作为参考'):'')+button('dsChange','edit','改一版')+button('dsPicture','panels','参考图')+button('dsAdopt','check','采用','small primary'):''}</div>`}
    </div></article>`;
}
function afterSelection(a,list){
  const winner=list.find(c=>c.id===a.winner);
  if(!winner)return '';
  const refs=new Set([a.winner,...(a.adopted_set||[]).map(c=>c.id)]);
  const helpers=list.filter(c=>c!==winner&&refs.has(c.id)),others=list.filter(c=>!refs.has(c.id));
  const revision=s.docs?.documents?.interface?.revision;
  const preparing=s.docs?.pending?.includes('interface');
  const interactive=!!active.preview?.pages?.length&&!preparing;
  const companion=a.separate_preview||!winner.pages||revision!==a.revision;
  const preview=interactive&&companion?`<article class="ds-card ds-current-ui">
    <div class="ds-bar ds-caption"><b>交互原型 · 修订 ${revision}</b>${b('readDoc','monitor','打开界面试用','small primary','data-kind="interface"')}</div>
    <div class="ds-stage" id="ds-current-preview">正在加载当前原型…</div>
    <div class="ds-pad"><h2>试用关键操作</h2>
    <p>用示例数据核对操作流程和页面状态。图片可能是占位素材，视觉细节以选定稿为准。试用不会写入真实数据。</p></div>
    </article>`:'';
  const group=[tile(winner,a,!!preview),preview,...helpers.map(c=>tile(c,a))].filter(Boolean);
  return `<div class="ds-grid ds-current ${group.length===1?'ds-only':''}">${group.join('')}</div>
   ${others.length?`<details class="ds-public ds-rest"><summary>其他候选 · ${others.length} 份，未采用</summary>
    <div class="ds-grid">${others.map(c=>tile(c,a)).join('')}</div></details>`:''}`;
}
function gallery(a){
  const list=S.visualDesk.reviewOrder(a.cards);
  if(adopting(a))return afterSelection(a,list);
  return `<div class="ds-grid">${list.map(c=>tile(c,a)).join('')}</div>
    ${active.gate==='design'&&a.step==='compare'?`<div class="ds-options">
      <label class="ds-wide">需要补充可点击的交互原型？<input id="ds-more" placeholder="写下新的视觉想法，保持原有功能"></label>
       <div class="ds-wide ds-row">${b('dsMore','add','增加一个原型')}${b('dsSkip','',a.reselect?'保留原方案，返回确认':'不选稿，继续企划','quiet')}</div></div>`:''}`;
}
function info(a){
  if(!a.preference||!a.chosen?.length)return '';
  return `<details class="ds-public"><summary>${a.chosen.length} 项专业方法 · ${e(prefs[a.preference]||'')}</summary>
    ${a.chosen.map(v=>`<div class="ds-remote"><div><b>${e(v.title)}</b><p>${e(v.source)} · ${e(v.sha.slice(0,12))}</p>
      <span>${v.scope.map(k=>tag(scopes[k])).join(' ')}</span></div>
      ${a.step==='selected'?`<div class="ds-row"><small>${e(active.notes[v.sha]?.feedback||'本项目反馈')}</small>${['有帮助','干扰较多','清除'].map(label=>b('dsRate','',label,'small',`data-skill="${e(v.id)}" data-label="${label}"`)).join('')}</div>`:''}</div>`).join('')}</details>`;
}
A.dsRate=async el=>{
  const rating=el.dataset.label;
  await send('rate',{skill:el.dataset.skill,rating});
  $('small',el.parentNode).textContent=rating==='清除'?'本项目反馈':rating;
  toast('下次为本项目推荐技能时会参考反馈。');
};
function renderPreview(node,model,mini=false){
  if(!node?.isConnected)return;
  node.replaceChildren();
  if(model.image){
    const img=document.createElement('img');img.src=model.image;img.alt='美术参考图';img.className='ds-image';node.append(img);
    if(mini)return;
  }
  if(!model.pages.length){if(!mini||!model.image){const p=document.createElement('p');p.innerText=model.notes||'本版只有设计说明';node.append(p);}return;}
  const shell=document.createElement('div');node.append(shell);
  SEInterface.mount(shell,model);
  if(mini){
    shell.className='ds-mini';shell.inert=true;
    const resize=()=>{shell.style.transform='scale('+node.clientWidth/1100+')';};
    resize();const ro=new ResizeObserver(resize);ro.observe(node);active.watchers.push(ro);
  }
}
A.dsTry=async el=>{
  const x=active,c=el.dataset.card;
  const view=await get('design',{card:c});if(!valid(x))return;
  panel('试用方案 '+num(x.design.cards.find(t=>t.id===c).number),'<div id="ds-trial" class="diabody"></div>',{kind:'ds-large',symbol:'monitor'});
  renderPreview($('#ds-trial'),view);
};
A.dsChange=el=>{
  panel('从此稿生成变体',`<form data-form="dsChange"><div class="diabody stack">
    <input type="hidden" name="parent" value="${e(el.dataset.card)}"><label>保留的部分<textarea rows="2" name="locked" placeholder="例如保留信息顺序、色板和角色轮廓"></textarea></label>
    <label>本次修改<textarea rows="4" required name="note" placeholder="描述一个具体变化和期待效果"></textarea></label>
    <p>根据原型和文字方向生成独立版本。原稿与附件继续保留，图片像素不会自动重绘。</p></div>${S.foot('生成变体')}</form>`,{kind:'editing',symbol:'branch'});
};
F.dsChange=data=>act('generate',data);
A.dsMore=()=>act('generate',{count:1,note:$('#ds-more').value});
A.dsReselect=()=>act('reselect',{confirmation:s.job.confirmation});
A.vaToggleText=el=>A.vaPick({dataset:{num:active.design.cards.find(c=>c.id===el.dataset.card)?.number}});
A.dsAdopt=async el=>{await act('adopt',{card:el.dataset.card,...(active.design.step==='choose'?S.designSkills():{})});toast('已选稿，企划和规划完成后还可一起确认。');};
A.dsRetain=async el=>{await act('retain',{card:el.dataset.card,...(active.design.step==='choose'?S.designSkills():{})});toast('已沿用前版选稿，更新后等你确认企划。');};
A.dsPicture=el=>{
  const x=active,c=x.design.cards.find(t=>t.id===el.dataset.card);
  panel('为方案增加参考图',`<form data-form="dsPicture"><div class="diabody stack">
    <input type="hidden" name="parent" value="${e(c.id)}">
    <label>视觉要求或绘图提示词<textarea name="note" maxlength="3600" required rows="5">${e(c.title+'\n'+c.summary)}</textarea></label>
    <label>本地图片<input type="file" name="picture" accept="image/png,image/jpeg,image/webp"></label>
    <small>自动适配为 PNG 预览。保存为新候选，原稿和操作路径保持不变。</small>
    ${x.image_model?`<label class="ds-permit"><input type="checkbox" name="render">不选本地图片，用 ${e(x.image_model)} 向 OpenAI 发送以上文字生成一张图，可能产生额外费用。</label>`:
    '<small>可选绘图服务未配置。要按提示词生图，请配置 SE_AGENT_IMAGE_API_KEY 和对应的 SE_AGENT_IMAGE_MODEL 后重启。</small>'}
    </div>${S.foot('创建带图候选')}</form>`,{kind:'editing',symbol:'panels'});
};
async function thumbnail(file){
  if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>20000000)throw Error('请选择 20 MB 以内的 PNG、JPEG 或 WebP。');
  const image=await createImageBitmap(file);
  try{
    const canvas=document.createElement('canvas');let scale=Math.min(1,1600/Math.max(image.width,image.height));
    while(scale>0){
      canvas.width=Math.max(1,Math.round(image.width*scale));canvas.height=Math.max(1,Math.round(image.height*scale));
      const ctx=canvas.getContext('2d');ctx.drawImage(image,0,0,canvas.width,canvas.height);
      const value=canvas.toDataURL('image/png').split(',')[1];
      if(value&&value.length<900000)return value;
      if(Math.max(canvas.width,canvas.height)<300)throw Error('无法生成预览图。');
      scale*=.78;
    }
  }finally{image.close();}
}
F.dsPicture=async({parent,picture,note,render})=>{
  if(render&&picture.size)throw Error('请选择导入图片或在线生图中的一种。');
  if(!render&&!picture.size)throw Error('请先选择图片。');
  if(render)await act('render',{parent,note,consent:true});
  else await act('upload',{parent,note,data:await thumbnail(picture)});
};
function reviewPanel(x){
  if(!s.job.run_id)return '';
  const choices=(s.job.decisions_waiting||[]).filter(v=>v.visual);
  const nodes=(s.run?.nodes||[]).filter(n=>['done','failed'].includes(n.state));
  return `<section class="ds-judge">
    <div class="ds-bar"><h2>成品对照</h2>${b('dsRefresh','repeat','刷新实测','small')}</div>
    <p>视觉稿和实测来自不同阶段。只认可具体观感，不会改变检查结果。</p>
    <div class="ds-grid">
    <div><div class="ds-bar"><b>设计依据</b>${tag(x.design.winner?'选中稿':'企划附件')}</div><div id="ds-source"></div></div>
    <div><div class="ds-bar"><b>实际画面</b>${tag(x.shots.length+' 份截图')}</div>
      ${x.shots.length?`<select id="ds-shot" aria-label="实测截图">${x.shots.map((m,j)=>`<option value="${j}">${e(m.task)} · #${m.seq} · ${e(m.name)} · ${m.status==='passed'?'通过':'查看检查'}</option>`).join('')}</select>`:''}
      <div id="ds-result">${x.shots.length?'':'暂无已归档的运行截图。保留未实测状态。'}</div></div>
    </div>
    ${choices.map(c=>`<div class="ds-note"><b>${e(c.task)} · ${e(c.question)}</b>${b('decisions','people','决定或放行','small primary',`data-uid="${e(c.uid)}"`)}</div>`).join('')}
    ${nodes.length&&s.run?.active?`<div class="ds-row"><select id="ds-task" aria-label="选择需要评审的任务">${nodes.map(n=>`<option value="${e(n.id)}">${e(n.id+' '+n.title)}</option>`).join('')}</select>${b('dsAsk','people','发起美术评审','small')}</div>`:''}
    ${x.history.map(h=>`<details><summary>${e(h.task)} · ${e(h.visual.scene)} · ${e(h.visual.evidence?'实测 #'+h.visual.evidence.seq:'文字决定')}</summary><p>${e(h.resolution)}</p></details>`).join('')}
    </section>`;
}
A.dsRefresh=()=>S.routeNow();
A.dsAsk=()=>{
  const task=$('#ds-task').value;
  const opened=(s.job.decisions_waiting||[]).find(v=>v.task===task);
  if(opened)return S.openDiscussion(opened.uid);
  panel('发起美术评审',`<form data-form="dsAsk"><div class="diabody stack">
    <input type="hidden" name="task" value="${e(task)}">
    <label>画面或区域<input required name="scene" placeholder="首页 / 右侧工具区"></label>
    <label>需要评判的风格差异<textarea required rows="3" name="text"></textarea></label>
    <p>只讨论主观美术取舍，其他独立任务可以继续。</p></div>${S.foot('打开讨论')}</form>`,{kind:'editing',symbol:'people'});
};
F.dsAsk=async data=>{
  const item=await post('decision_open',{...data,kind:'visual',run:s.job.run_id});
  close();await S.refresh();await S.openDiscussion(item.uid);
};
async function showShot(node,m){
  if(!node||!m)return;
  const mark=node.dataset.request=String(m.seq)+m.name;
  node.innerText='正在核对记录…';
  try{
    const data=await get('design',{seq:m.seq,task:m.task,name:m.name});
    if(!node.isConnected||node.dataset.request!==mark)return;
    const img=document.createElement('img');img.src=data.image;img.className='ds-image';img.alt='实测 #'+m.seq;
    const caption=document.createElement('small');caption.innerText=`${m.attempt} · ${m.commit?.slice(0,9)||'未标提交'} · SHA256 ${m.sha.slice(0,12)}`;
    node.replaceChildren(img,caption);
  }catch(err){if(node.dataset.request===mark)node.innerText=err.message;}
}
async function baseline(node,x){
  if(!node)return;
  let model=x.preview;
  if(x.design.winner){
    const original=await get('design',{card:x.design.winner});
    model=model?{...model,image:original.image}:original;
  }
  if(model)renderPreview(node,model);else node.innerText='没有选定的参考稿，可在讨论中说明依据。';
  const current=new Map();
  for(const {visual:v} of x.history){
    if(v.outcome==='history')current.clear();
    if(v.outcome==='baseline')current.set(v.scene,v.anchor);
  }
  for(const [scene,ref] of current){
    if(!ref||!node.isConnected)continue;
    const box=document.createElement('details'),title=document.createElement('summary');
    title.textContent='已认可的局部基准 · '+scene;
    box.append(title);node.append(box);
    box.ontoggle=async()=>{
      if(!box.open||box.children.length>1||!node.isConnected)return;
      try{
        const data=await get('design',{anchor:scene});
        if(!box.isConnected||box.children.length>1)return;
        const img=document.createElement('img');img.className='ds-image';img.alt=scene;img.src=data.image;box.append(img);
      }catch(err){title.textContent=err.message;}
    };
  }
}
S.visualControls=()=>`<div class="ds-decision"><label>主观美术处理方式<select required name="visual_action" id="ds-outcome">
  <option value="">请选择</option><option value="accept">仅允许本次偏差</option><option value="baseline">以当前效果更新该处基准</option>
  <option value="revise">给出修改意见</option><option value="history">采用历史稿</option><option value="defer">本轮放行，留到后续优化</option></select></label>
  <div id="ds-links">正在加载对照资料…</div>
  <small>仅针对所述视觉差异。不会跳过功能、可操作性或数据验证。</small></div>`;
S.visualEvidence=async x=>{
  const host=$('#ds-links');
  try{
    const data=await get('design');
    if(!host?.isConnected)return;
    const shots=data.shots.filter(m=>m.task===x.task&&(!x.visual.commit||x.visual.commit===m.commit));
    x.shots=shots;
    const cards=data.design.cards||[];
    host.innerHTML=`<label id="ds-old" hidden>选择历史稿<select name="card">${cards.map(c=>`<option value="${e(c.id)}">${num(c.number)} · ${e(c.title)}</option>`).join('')}</select></label>
    <details ${shots.length?'open':''}><summary>视觉依据与实测 · ${shots.length} 份</summary>
    <div class="ds-grid"><div id="ds-before"></div><div>
    <select aria-label="关联实测" name="shot">${shots.map((m,i)=>`<option value="${i}">#${m.seq} · ${e(m.name)}</option>`).join('')}<option value="">仅文字说明</option></select>
    <div id="ds-after"></div></div></div></details>`;
    const outcome=$('#ds-outcome');
    $('option[value=history]',outcome).disabled=!cards.length;
    outcome.onchange=()=>{$('#ds-old').hidden=outcome.value!=='history';};
    outcome.onchange();
    const pick=$('select[name=shot]',host);
    pick.onchange=()=>{const n=$('#ds-after');if(!pick.value){n.dataset.request='';n.replaceChildren();}else showShot(n,shots[pick.value]);};
    pick.onchange();await baseline($('#ds-before'),data);
  }catch(err){host.innerText=err.message;}
};
function historyBar(x){
  const was=x.design.cards?.find(v=>v.id===x.design.previous_choice);
  if(x.gate==='design'&&x.unlisted)return `<section class="ds-note ds-recovery" aria-label="找回历史稿件">
   <div><b>本轮存档里还有 ${e(x.unlisted)} 张原图</b>
   <p>原图仍在本机，当前列表少了这些稿件。用选稿索引可找回原编号、说明和参考关系。${x.design.cards.length?'现有编号会保留，新恢复的稿件排在后面。':''}</p></div>
   ${b('dsRecover','history','找回历史稿件','primary')}</section>`;
  if(x.gate==='design'&&(x.design.inherited||was)&&!x.design.reselect)return `<div class="ds-note ds-recovery">
    <div><b>${was?'前版主稿 #'+num(was.number)+' · '+e(was.title):'前版候选已保留'}</b>
    <p>共 ${e(x.design.cards.length)} 份。${was?'可沿用原来选定的主辅稿和用途，也可以换稿。':''}企划另行确认。</p></div>
    ${was?b('dsRetain','check','沿用前版选稿','primary',`data-card="${e(was.id)}"`):''}</div>`;
  return '';
}
A.dsRecover=()=>{
  const x=active;
  if(!valid(x)||!x.unlisted)throw Error('请重新打开当前版本。');
  panel('找回历史稿件',`<form data-form="recoverGallery" class="dialogform">
   <div class="diabody formgrid">
    <p>本轮存有 ${e(x.unlisted)} 张尚未列出的原图。恢复只更新候选列表，不会调用模型、采用稿件或开始开发。</p>
    ${x.recoverable?b('dsRestoreLocal','history','从本机选稿记录找回','primary',`data-token="${e(x.token)}"`):''}
    <label>本轮选稿索引<input type="file" name="index" accept=".json,application/json" required></label>
    <small>选择 SE-Agent-visual-index.json。工作台会逐项核对本项目中的原图和说明。${x.design.cards.length?'已有编号不变，找回的稿件追加到末尾。':'原编号将按索引恢复。'}</small>
    <details><summary>没有索引时只找回图片</summary>
      <p>图片会得到新编号，无法恢复原来的名称和参考关系。有选稿索引时，请优先使用索引。</p>
      ${b('dsImagesOnly','history','只找回图片','small',`data-token="${e(x.token)}"`)}
    </details><input type="hidden" name="token" value="${e(x.token)}">
   </div><div class="dialogfoot">${b('close','','取消')}<button class="btn primary" type="submit">按索引找回</button></div>
   </form>`,{kind:'editing',symbol:'history'});
};
async function recoverGallery(token,data){
  if(!valid(active)||active.token!==token)throw Error('当前选稿已变化，请重新打开。');
  const result=await send('restore_history',{token,...data});

  close();await S.routeNow();toast('找回 '+result.images+' 张原图，等待你选稿。');
}
A.dsRestoreLocal=el=>recoverGallery(el.dataset.token,{checkpoint:true});
F.recoverGallery=async({index,token})=>{
  if(!index?.size||index.size>1000000)throw Error('请选择工作台导出的选稿索引文件。');
  let data;
  try{data=JSON.parse(await index.text());}catch(_){throw Error('无法读取选稿索引，请核对文件。');}
  await recoverGallery(token,{index:data});
};
A.dsImagesOnly=el=>recoverGallery(el.dataset.token,{images_only:true});
A.dsIndex=async()=>{
  const x=active;
  const data=await get('design',{export_index:'1'});
  if(!valid(x))return;
  const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
  const link=document.createElement('a');link.href=url;link.download='SE-Agent-visual-index.json';
  link.click();setTimeout(()=>URL.revokeObjectURL(url),15000);
};
V.atelier=async signal=>{
  const job=s.jobId,gen=s.generation;
  const data=await get('design',{},signal);
  if(signal?.aborted||gen!==s.generation||s.page!=='atelier'||s.jobId!==job)return;
  active?.watchers.forEach(ro=>ro.disconnect());
  const x=active={...data,job,watchers:[]},a=x.design;
  const choose=a.step==='choose'&&x.gate==='design',drawing=a.step==='drawing',waiting=x.gate==='design';
  const planning=choose&&a.mode==='art'&&a.view_plan?.views?.length;
  const step=choose?0:drawing||waiting?1:s.job.run_id?3:2;
  const live=S.visualDesk.active()||S.visualDesk.busy();
  const tracking=adopting(a);
  const title=tracking?pickedTitle(a):live?'视觉选稿':choose?'选择专业方法':drawing?'正在绘制候选':waiting?'比较同一场景的不同表达':s.job.run_id?'设计与实测':a.winner?'已采用的视觉方向':'确认视觉方向';
  const focused=document.activeElement?.id==='va-prompt'?[document.activeElement.selectionStart,document.activeElement.selectionEnd]:null;
  const main=S.viewSets.gallery(x)+(choose?(a.cards.length?gallery(a):'')+pick(x):reviewPanel(x)+(a.cards?gallery(a):''));
  const oldInfo=choose?'':info(a);
  const desk=live?S.visualDesk.section(x,main,oldInfo):oldInfo+main;
  $('#content').innerHTML=`<div class="page ds" id="studio-design">
    <div class="ds-bar"><div><div class="ds-id">第 ${e(s.job.phase)} 轮　/　视觉与技能</div><h1>${e(title)}</h1></div>
    <div class="ds-row">
      ${S.visualDesk.back(s.job)}
      ${a.cards?.length?b('dsIndex','history','导出选稿索引','small'):''}
      ${live&&(s.job.interface_revision||s.docs?.documents?.interface)?b('readDoc','monitor',s.docs?.documents?.interface?.preview_pages===0?'查看视觉说明':'试用已有界面','small','data-kind="interface"'):''}
      ${!tracking&&(!waiting||a.reselect)?jobLink('proposal',s.job.gate==='spec'?'阅读并确认方案':'查看企划','document','btn '+(s.job.gate==='spec'?'primary':'small')):''}
    </div></div>
    <div class="ds-steps">${[planning?'核对视图':'专业技能','比较候选','企划定稿','实测评审'].map((t,j)=>`<span class="${j===step?'current':j<step?'past':''}">${num(j+1)}　${t}</span>`).join('')}</div>
    ${historyBar(x)}${!choose?S.viewSets.approach(a):''}
    ${tracking?'<section id="ds-progress" aria-label="选稿后的进度"></section>':''}
    ${a.notice&&!live?`<p class="ds-note">${e(a.notice)}</p>`:''}
    ${x.gate==='spec'&&!a.cards?.length&&s.job.settings?.studio?`<div class="ds-note">想先试几种视觉方向？ ${b('vaStart','chat','发起设计讨论','small')}</div>`:''}
    ${x.gate==='spec'&&a.cards?.length?`<div class="ds-bar"><p>查看候选不影响当前企划。想换稿时再进入选稿。</p>${b('dsReselect','branch','重新选稿','small')}</div>`:''}
    ${drawing&&!live?`<p class="ds-note">${s.job.status==='running'?'主理人正在处理':'当前进度已保存'} · 已有 ${a.cards.length} 份，剩余 ${a.pending[0]?.remaining??a.pending.length} 份。${b('dsRefresh','repeat','更新','small')}</p>`:''}
    ${desk}
    ${!choose&&!a.cards?`<div class="ds-note"><b>${x.preview?'已有企划界面稿':'本轮还没有视觉提案'}</b><p>在项目概览与主理人讨论，企划确认前可以随时添加视觉稿。</p>${jobLink('home','查看主理人进度','chat','btn')}</div>`:''}
    </div>`;
  const count=$('#ds-count');if(count)count.onchange=()=>{$('#ds-count-custom').hidden=count.value!=='custom';};
  if(tracking)S.updateDesignProgress();
  if(live)S.visualDesk.mount($('#studio-design'),focused);
  else if(a.view_sets?.length)S.visualDesk.lazy($('#studio-design'));
  const shot=$('#ds-shot');
  if(shot){shot.onchange=()=>showShot($('#ds-result'),x.shots[shot.value]);shot.onchange();}
  await baseline($('#ds-source'),x);
  if(!valid(x))return;
  if($('#ds-current-preview'))renderPreview($('#ds-current-preview'),x.preview,true);
  const rest=$('#studio-design .ds-rest');
  if(rest)rest.addEventListener('toggle',()=>{if(rest.open&&valid(x))loadCards(rest);},{once:true});
  await loadCards($('#studio-design'));
  async function loadCards(host){
    for(const node of $$('[data-preview]',host)){
      if(!valid(x))return;
      if(node.closest('details:not([open])')||node.dataset.started)continue;
      node.dataset.started='yes';
      try{const m=await get('design',{card:node.dataset.preview},signal);if(valid(x))renderPreview(node,m,true);}
      catch(err){node.textContent=err.message;}
    }
  }
};
})(Studio);
