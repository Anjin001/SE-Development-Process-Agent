'use strict';
((S)=>{
const {$,$$,esc:e,icon:i,button:b,state:s,actions:A,forms:F,get,post,panel,close,toast,jobLink}=S;
const vm=()=>s.job?.visual_chat;
const address=()=>[s.scope||'',s.jobId].join('/');
const draft=()=>'visual-draft-'+address();
const keyFor=(id)=>address()+':'+id;
const num=n=>'#'+String(n).padStart(2,'0');
const canChat=()=>s.job?.gate==='design'&&vm()?.visual;
const reading=()=>!!vm()?.task;
let current,filter='all',fileBusy=false,dispose=null;
const all=()=>current?.design.cards||[];
const card=n=>all().find(c=>c.number===Number(n));
const find=id=>all().find(c=>c.id===id);
const byNumber=(n,list=vm()?.picks||[])=>list.find(c=>c.number===Number(n));
const compact=refs=>refs.map(({number,use})=>({number,use}));
const imageCards=()=>all().filter(c=>c.image);
// New batches first, in the same numerical order as the steward's message.
// Keep independently added references and old ungrouped cards newest first.
function reviewOrder(cards){
  const sets=new Map();
  for(const card of cards){
    const key=card.batch?'batch-'+card.batch:card.id;
    if(!sets.has(key))sets.set(key,[]);
    sets.get(key).push(card);
  }
  return [...sets.values()].reverse().flatMap(list=>list.sort((a,b)=>a.number-b.number));
}
const fields=(extra={})=>({token:vm()?.token,...extra});
const allowed=()=>{if(!canChat()||fileBusy)throw Error(fileBusy?'正在保存参考图，请稍候。':'请在当前视觉讨论完成后再操作。');};
const still=(where)=>address()===where;
async function change(op,args={},redirect=false){
  const loc=address();
  const result=await post('design',{...fields(),op,...args});
  if(!still(loc))return;
  if(redirect)close();
  await S.refresh();
  return result;
}
function channel(){
  const service=$('#va-service');
  return service?.checked?{engine:'service',model:service.value,consent:true}:{};
}
function engine(){
  const v=vm();
  if(!v?.service)return '';
  return `<details class="va-service"><summary>可选绘图服务</summary>
   <label class="ds-permit"><input type="checkbox" id="va-service" value="${e(v.service)}">本次绘制使用 ${e(v.service)}。同意将本次提示词及参考图发给 OpenAI，按张另行计费。</label></details>`;
}
function attachButton(){
  return `<input type="file" multiple id="va-files" accept="image/png,image/jpeg,image/webp" hidden>
    ${b('vaAttach','add','添加参考图','small','title="可一次选择多张，也可在对话框粘贴"')}`;
}
function recommendation(v){
  if(!v.proposed?.length)return '';
  return `<div class="va-approval"><b>待确认${v.proposed_view_set?'图组 '+e(v.proposed_view_set):''} · 只更新企划</b>
    ${v.proposed.map((r,k)=>`<div>${k?'辅图':'主稿'}　${num(r.number)}　${e(r.use||r.title)}</div>`).join('')}
    ${b('vaConfirm','check','确认采用','small primary')} ${b('vaCancel','','暂不采用','small')}</div>`;
}
const hint='可以说“沿用这套，只替换第二张的背景”，或“把刚才保留的几张组成一套”。';
function progress(){
  const v=vm();
  if(!v?.task)return '';
  const paused=s.job.status==='paused',stop=v.stop===v.task;
  const d=v.drawing;
  const record=d?`<div class="vs-drawing" role="status"><b>第 ${d.number} 批 · ${e(d.title)}</b>
    <progress value="${d.received}" max="${d.count}"></progress>
    <small>已收到 ${d.received} / ${d.count} 张 · ${paused?'已暂停':stop?'正在暂停':d.issued?'等待第 '+(d.received+1)+' 张返回':'正在准备下一张'}</small></div>`:'';
  return record+`<div class="va-progress" role="status"><span>${paused?'已保存进度':stop?'收到暂停要求，等待当前请求结束':e(s.job.activity)}</span>
    ${paused?b('resume','play','继续','small'):stop||s.job.status!=='running'?'':b('vaStop','pause',v.remaining?'本张后暂停':'暂停','small')}</div>`;
}
function missing(){
  const ids=vm()?.incomplete||[];
  return canChat()&&ids.length?`<div class="va-recover">${ids.map(n=>b('vaResume','repeat','续画第 '+n+' 批','small',`data-id="${n}"`)).join('')}</div>`:'';
}
function selection(v){
  const adopted=v.adopted?.length,refs=adopted?v.adopted:v.previous;
  if(!refs?.length)return '';
  const main=refs[0],role=adopted?(v.inherited_from?'沿用 v'+v.inherited_from+' 主稿':'已采用主稿'):'前版主稿';
  return `<div class="va-baseline"><b>${e(role)} ${num(main.number)}</b> ${e(main.title)}
    ${main.sources?.length?`<small>创作参考 ${main.sources.map(num).join(' · ')}</small>`:''}
    ${refs.length>1?`<small>辅助稿 ${refs.slice(1).map(r=>num(r.number)).join(' · ')}</small>`:''}</div>`;
}
function strip(v){
  if(!v.picks.length)return '';
  return `<div class="va-chosen">${v.picks.map(m=>`<span title="${e(m.title+' '+m.use)}">${num(m.number)}
    ${canChat()?`<button type="button" data-action="vaPick" data-num="${m.number}" aria-label="移除参考 ${m.number}">${i('close',14)}</button>`:''}</span>`).join('')}
    ${canChat()?b('vaEdit','edit','分配用途','quiet small'):''}
    ${canChat()&&v.picks.length>1&&!v.proposed.length?b('vaGroup','panels','选主辅稿','quiet small'):''}</div>`;
}
function inspect(j){
  if(j.visual_chat?.total||j.visual_chat?.unlisted)return jobLink('atelier','查看美术稿','panels','btn');
  return j.settings?.studio?b('vaStart','panels','发起设计讨论'):'';
}
function back(j){
  const v=j?.visual_chat;
  if(!v?.reselect||j.gate!=='design'||j.status!=='gate'||v.task)return '';
  return b('vaBack','back','保留原方案，返回确认','primary small',`data-token="${e(v.token)}"`);
}
function home(j){
  const v=j.visual_chat;
  if(!v?.visual || !(canChat()||v.task))return '';
  const recent=reviewOrder(v.recent.filter(c=>c.image).reverse());
  return `<section class="decision va-home"><div class="between"><strong>${recent.length?'最新稿件 · '+v.total+' 份':'和主理人聊设计'}</strong>
    <div class="row wrap">${back(j)}${jobLink('atelier',v.total?'全部稿件':'视觉与技能','panels','btn small')}</div></div>
    ${selection(v)}${S.viewSets.approach(v)}
    ${S.viewSets.notice(v)}
    ${v.unlisted?`<p>候选列表里缺少 ${e(v.unlisted)} 张本轮存档原图。去「视觉与技能」找回，无需重新出图。</p>`:''}
    ${recent.length?`<div class="va-mini">${recent.map(c=>`<button type="button" data-action="vaOpen" data-card="${c.id}" title="${e(c.title)}"><span data-va-thumb="${c.id}"></span><b>${num(c.number)}</b></button>`).join('')}</div>`:v.unlisted?'':`<p>可以先讨论，也可以指定张数直接画。${e(hint)}</p>`}
    ${j.interface_revision||s.docs?.documents?.interface?b('readDoc','monitor',s.docs?.documents?.interface?.preview_pages===0?'查看视觉说明':'试用已有界面','small','data-kind="interface"'):''}
    ${strip(v)}${progress()}${missing()}${recommendation(v)}
    ${canChat()?`<div class="va-tools">${S.viewSets.tools(v)}${attachButton()}<small>${v.native?'Codex CLI · 按项目预算出图':'可导入图片，出图需支持绘图的执行器或服务'}</small></div>${engine()}`:''}
    </section>`;
}
function turn(m,k){
  if(m.role==='user')return `<div class="va-turn va-user">${e(m.text)}</div>`;
  return `<div class="va-turn markdown compact">${S.markdown(m.text,'visual-'+k).html}</div>`;
}
function chatBox(x){
  const a=x.design,v=vm(),busy=reading();
  const messages=(a.dialog||[]).slice(-8);
  if(busy&&a.task?.message&&messages.at(-1)?.text!==a.task.message&&!a.task.batch)messages.push({role:'user',text:a.task.message});
  const intro=v.native?'可以先聊这轮要验证什么。我能拟视图、比较原图、补画或组合已有稿件。明确要求绘制后才出图。':'可以讨论方向、选择已有稿件。要自动出图，请选用支持绘图的 Codex 或启用已配置的绘图服务。';
  return `<aside class="va-chat" aria-label="视觉对话">
    <div class="va-top"><img width="34" height="34" alt="" src="/desktop/mark.svg"><div><b>主理人</b>
    <small>${v.native?'Codex CLI':'项目执行器'} · ${busy?'正在处理':'视觉讨论'}</small></div>
    ${messages.length?b('vaHistory','history','全部对话','small quiet'):jobLink('home','项目对话','history','btn small quiet')}</div>
    <div class="va-thread" role="log" aria-live="polite">${messages.length?messages.map(turn).join(''):`<div class="va-turn">${a.cards.length?'已有 '+a.cards.length+' 份稿件。选中想保留的几张，或者直接告诉我编号和具体想法。':e(intro)}</div>
      <div class="va-tips"><small>试着这样说</small>
      ${['先画 3 种差异明显的方向','用两张参考的不同特点，再画 2 版','看原图对比一下，先不画'].map(t=>b('vaExample','chat',t,'small',`data-text="${e(t)}"`)).join('')}</div>`}</div>
    ${a.step==='choose'&&a.mode==='art'&&a.view_plan?'':S.viewSets.notice(v)}
    ${progress()}${missing()}${recommendation(v)}
    ${selection(v)}
    <div class="va-library">${canChat()?S.viewSets.tools(v):''}<div class="between"><b>当前参考 ${v.picks.length||''}</b>${canChat()?attachButton():''}</div>
      ${strip(v)||'<small>在卡片上点「参考」，也可以直接说方案号。</small>'}
      ${v.picks.length&&a.cards.at(-1)?.image&&!byNumber(a.cards.at(-1).number)?`<small class="va-newest">最新 ${num(a.cards.at(-1).number)} 尚未选作参考，输入“用最新一张”即可接着改。</small>`:''}
      ${a.keep?`<details class="va-keep"><summary>继续保留的特征</summary><p>${e(a.keep)}</p></details>`:''}
    </div>
    <form data-form="vaSend" class="va-write">
      <textarea id="va-prompt" name="text" rows="3" data-send required maxlength="20000" aria-label="和主理人聊设计" placeholder="${busy?'可以先写想法，当前请求结束后发送':e(hint)}"></textarea>
      ${canChat()?engine():''}
      <div class="va-tools"><small>${busy?'草稿自动保存':'出图按张计入预算'}</small>
        <button type="submit" id="va-ask" class="btn small" ${busy?'disabled':''}>只讨论</button>
        <button type="submit" class="btn small primary" ${busy?'disabled':''}>${i('send',15)} 发送</button></div>
    </form></aside>`;
}
function tile(c,a,open){
  const selected=byNumber(c.number),original=c.id===a.winner;
  const attr=`data-card="${e(c.id)}" data-num="${c.number}"`;
  const source=(c.refs||(c.parent?[{id:c.parent}]:[])).map(r=>a.cards.find(t=>t.id===r.id)).filter(Boolean);
  const extra=(c===a.cards.at(-1)?'最新 · ':'')+(c.batch?'第 '+c.batch+' 批 · 第 '+c.slot+' 张':c.image?.model==='本地导入'?'本地导入':'历史稿件');
  const origin=c.archived_number&&c.archived_number!==c.number?'原编号 '+num(c.archived_number)+' · ':'';
  return `<article data-entry="${c.id}" class="ds-card va-card ${selected?'va-selected':''} ${original?'ds-win':''}">
    <button type="button" data-action="vaOpen" ${attr} aria-label="查看方案 ${c.number} 大图" class="ds-stage" data-va-thumb="${c.id}"></button>
    <div class="va-caption"><div class="va-meta"><span>${num(c.number)}</span><small>${e(origin+(!original&&a.previous_choice===c.id?"前版主稿 · ":"")+extra)}</small>
      ${original?'<strong>已采用</strong>':''}${open?b('vaPick',selected?'check':'add',selected?'已参考':'参考','small '+(selected?'va-on':''),attr+` aria-pressed="${!!selected}"`):''}</div>
      <h2 title="${e(c.title)}">${e(c.title)}</h2><p title="${e(c.summary)}">${e(c.summary)}</p>
      ${source.length?`<small class="va-based">参考图 ${source.map(r=>num(r.number)).join(' · ')}</small>`:''}
      <div class="va-tools">${b('vaOpen','monitor','查看','small quiet',attr)}
      ${open?b('vaDevelop','edit','继续改','small',attr)+(original&&a.reselect?'':b('dsAdopt','check','采用','small',attr)):''}
      ${c.receipt?b('vaReceipt','document','出图记录','small quiet',attr):''}</div>
    </div></article>`;
}
function openPane(name){
  const desk=$('.va-layout');
  if(!desk)return;
  desk.dataset.view=name;
  sessionStorage['visual-pane-'+address()]=name;
  for(const tab of $$('.va-panes button',desk))tab.setAttribute('aria-pressed',String(tab.dataset.view===name));
  if(name==='chat'){
    const thread=$('.va-thread',desk);
    if(thread&&!thread.querySelector('.va-tips'))thread.scrollTop=thread.scrollHeight;
  }
}
A.vaPane=el=>{
  openPane(el.dataset.view);
  $('.va-layout')?.scrollIntoView({block:'nearest'});
};
function section(x,main,info){
  const art=x.design;
  if(!vm()?.visual||(!x.gate&&!reading())||(!canChat()&&!reading()))return main;
  const old=current;
  if(!old||old.job!==x.job||old.scope!==s.scope||art.cards.length>old.design.cards.length&&filter!=='all')filter='all';
  current=x;
  current.scope=s.scope;
  const batches=[...(art.batches||[])].reverse();
  const pictures=art.cards.filter(c=>c.image);
  const toolbar=art.cards.length?`<div class="va-toolbar">
    <div><button type="button" data-action="vaFilter" data-val="all">全部 ${art.cards.length}</button>
    <button type="button" data-action="vaFilter" data-val="picked">参考 ${vm().picks.length}</button></div>
    ${batches.length?`<select id="va-batch" aria-label="查看批次"><option value="all">所有批次</option>${batches.map(v=>`<option value="${v.number}">第 ${v.number} 批 · ${e(v.title)} (${v.cards.length}/${v.count})</option>`).join('')}<option value="history">历史与本地导入</option></select>`:''}
    ${pictures.length>=2?b('vaCompare','panels','并排对照','small'):''}</div>`:'';
  const pane=vm().proposed?.length||!art.cards.length||sessionStorage['visual-pane-'+address()]==='chat'?'chat':'cards';
  const tabs=art.cards.length?`<div class="va-panes" role="group" aria-label="选稿视图">
    ${b('vaPane','panels','稿件 '+art.cards.length,'small',`data-view="cards" aria-pressed="${pane==='cards'}"`)}
    ${b('vaPane','chat',reading()?'查看进度':'与主理人聊','small',`data-view="chat" aria-pressed="${pane==='chat'}"`)}
    </div>`:'';
  return `<div class="va-layout" data-view="${pane}">${tabs}<section class="va-feed">${toolbar}
    ${!art.cards.length&&art.step!=='choose'?`<div class="va-empty">${i('panels',31)}<h2>在这里比较设计稿</h2><p>导入自己的参考图，或直接告诉主理人先画什么。</p></div>`:''}
    ${main}${info||''}</section>${chatBox(x)}</div>`;
}
function filterCards(){
  const batch=$('#va-batch');
  if(batch)batch.value=filter==='picked'?'all':filter;
  for(const item of $$('[data-action="vaFilter"]'))item.setAttribute('aria-pressed',String(item.dataset.val===filter));
  let shown=0;
  for(const el of $$('.va-feed .ds-grid>.ds-card')){
    const c=find(el.dataset.entry);
    const show=filter==='all'||(c&&(filter==='picked'?byNumber(c.number):filter==='history'?!c.batch:String(c.batch)===filter));
    el.hidden=!show;if(show)shown++;
  }
  $('#va-zero')?.remove();
  if(!shown&&filter!=='all')$('.va-toolbar')?.insertAdjacentHTML('afterend',`<div id="va-zero" class="va-empty">当前筛选还没有稿件。${b('vaFilter','','显示全部','small','data-val="all"')}</div>`);
}
A.vaHistory=()=>{
  const history=[...(current?.design.dialog||[])].reverse();
  panel('视觉对话 · 最新在前',`<div class="diabody va-history">
    <input type="search" placeholder="查找要求、方案号或反馈" aria-label="查找视觉对话">
    <div class="va-history-rows"></div>
    ${b('vaOlder','history','查看更早的对话','small')}</div>`,{kind:'wide',symbol:'history'});
  const box=$('.va-history'),search=$('input',box),rows=$('.va-history-rows',box);
  const more=$('[data-action=vaOlder]',box);
  let limit=20;
  const render=()=>{
    const q=search.value.trim().toLocaleLowerCase();
    const matched=history.filter(m=>m.text.toLocaleLowerCase().includes(q));
    rows.innerHTML=matched.slice(0,limit).map((m,k)=>`<article>
       <strong>${m.role==='user'?'你':'主理人'}</strong>${turn(m,k)}</article>`).join('')||'<p>没有找到相关对话。</p>';
    more.hidden=matched.length<=limit;
  };
  A.vaOlder=()=>{limit+=20;render();};
  search.oninput=()=>{limit=20;render();};
  search.onkeydown=ev=>{
    if(ev.key==='Escape'&&!ev.isComposing){ev.preventDefault();close();}
  };
  render();
};
A.vaFilter=el=>{filter=el.dataset.val;filterCards();};
A.vaExample=el=>{const box=$('#va-prompt');box.value=el.dataset.text;box.dispatchEvent(new Event('input'));box.focus();};
A.vaCancel=()=>change('picks',{refs:compact(vm().picks)});
A.vaGroup=async()=>{
  allowed();
  const v=vm(),list=await loadCards();
  if(v.token!==vm()?.token)throw Error('参考有变动，请核对后再选。');
  panel('选择主稿与辅助参考',`<form data-form="vaGroup"><div class="diabody stack">
    <p>选一张决定整体方向，其余图片只保留你指定的部分。下一步可以核对，开发仍要单独确认。</p>
    ${v.picks.map((p,k)=>{
      const c=list.find(t=>t.number===p.number);
      return `<div class="va-group-item">
        <label><input type="radio" name="main" value="${p.number}" ${k===0?'checked':''}>
        ${c.image?`<span data-va-thumb="${c.id}"></span>`:''}
        <b>${num(c.number)} · ${e(c.title)}</b></label>
        <input name="use-${c.number}" aria-label="方案 ${c.number} 的用途" placeholder="希望保留的部分，例如排版或材质" maxlength="480" value="${e(p.use)}">
      </div>`;
    }).join('')}
    <input type="hidden" name="token" value="${v.token}">
    </div>${S.foot('核对选稿')}</form>`,{kind:'editing',symbol:'panels'});
  lazy($('#panel'),true);
};
F.vaGroup=async d=>{
  allowed();
  const refs=vm().picks.map(c=>({number:c.number,use:d['use-'+c.number]}));
  const main=refs.find(p=>p.number===Number(d.main));
  if(!main)throw Error('请选择主稿。');
  await change('propose_set',{token:d.token,refs:[main,...refs.filter(p=>p!==main)]},true);
};
A.vaEdit=()=>{
  const v=vm();
  panel('为每张参考图分配用途',`<form data-form="vaEdit"><div class="diabody stack">
   <p>也可以在对话里直接说想借用哪一部分。</p>
   ${v.picks.map(c=>`<label>${num(c.number)} · ${e(c.title)}<input maxlength="480" name="use-${c.number}" placeholder="例如，只参考配色" value="${e(c.use)}"></label>`).join('')}
   <label>下一次仍要保留的特征<textarea name="keep" rows="3" maxlength="1800">${e(v.keep||'')}</textarea></label>
   <input type="hidden" name="token" value="${v.token}"></div>${S.foot('保存参考')}</form>`,{kind:'editing',symbol:'edit'});
};
F.vaEdit=async d=>{
  allowed();
  await change('picks',{token:d.token,keep:d.keep,refs:vm().picks.map(c=>({number:c.number,use:d['use-'+c.number]}))},true);
};
A.vaPick=async el=>{
  allowed();const n=Number(el.dataset.num),refs=compact(vm().picks).filter(m=>m.number!==n);
  if(!byNumber(n))refs.push({number:n});
  await change('picks',{refs});
  const update=()=>{const t=$('#panel [data-action="vaPick"]');if(t)t.textContent=byNumber(t.dataset.num)?'移除参考':'加入参考';};
  update();
};
A.vaDevelop=async el=>{
  allowed();const n=Number(el.dataset.num),loc=address();
  if(!byNumber(n))await change('picks',{refs:[...compact(vm().picks),{number:n}]});
  if(!still(loc))return;
  close();
  openPane('chat');
  const box=$('#va-prompt')||$('#compose');
  if(box){if(!box.value.trim())box.value='以方案 '+n+' 为主，继续深化，';box.dispatchEvent(new Event('input'));box.focus();}
};
S.visualSelection=selection;
A.vaStop=()=>change('stop_batch',{task:vm().task});
A.vaResume=el=>change('resume_batch',{batch:Number(el.dataset.id),...channel()});
A.vaConfirm=()=>change('adopt_set',{refs:compact(vm().proposed)});
A.vaBack=async el=>{
  const loc=address(),from=s.page;
  if(fileBusy)throw Error('正在保存参考图，请稍候。');
  const result=await change('return_spec',{token:el.dataset.token});
  if(!result||!still(loc)||s.page!==from)return;
  toast('保留原企划和选稿，未重新生成。');
  s.docOpen=null;
  if(from==='proposal')await S.routeNow();
  else S.jump('proposal');
};
A.vaStart=async()=>{
  const loc=address();
  await change('open_visual',{confirmation:s.job.confirmation});
  if(still(loc)&&s.page==='home')$('#compose')?.focus();
  else if(still(loc)&&s.page==='proposal')S.jump('atelier');
};

async function asPng(file){
  if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>20000000)throw Error('请选择 20 MB 以内的 PNG、JPEG 或 WebP。');
  const img=await createImageBitmap(file);
  try{
    if(img.width*img.height>25000000)throw Error('图片超过 2500 万像素，请先缩小原图。');
    if(file.type==='image/png'&&file.size<=12000000){
      const reader=new FileReader();
      return await new Promise((resolve,reject)=>{
        reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=()=>reject(Error('图片读取失败'));reader.readAsDataURL(file);
      });
    }
    const canvas=document.createElement('canvas');
    canvas.width=img.width;canvas.height=img.height;
    canvas.getContext('2d').drawImage(img,0,0);
    const data=canvas.toDataURL('image/png').split(',')[1];
    if(!data||data.length>16000000)throw Error('转换后的 PNG 超过 12 MB，请先缩小图片。');
    return data;
  }finally{img.close();}
}
async function ingest(files){
  if(!files.length)return;
  allowed();const where=address(),job=s.jobId;
  let token=vm().token,done=0;
  fileBusy=true;
  try{
    for(const f of files){
      const data=await asPng(f);
      if(!still(where))break;
      const title=f.name.replace(/\.[^.]+$/,'').slice(0,54);
      const result=await S.request('/workspace/studio?design-reference',{job,data,title,token});
      token=result.token;done++;
    }
    if(still(where))toast('已处理 '+done+' 张图片，重复原图只保留一份。');
  }finally{
    fileBusy=false;
    if(still(where))await S.refresh();
  }
}
A.vaAttach=()=>$('#va-files')?.click();
function bindFiles(){
  const inp=$('#va-files');
  if(inp)inp.onchange=()=>{const list=[...inp.files];inp.value='';ingest(list).catch(S.messageError);};
  const area=$('#va-prompt')||$('#compose');
  if(!area)return;
  area.onpaste=event=>{
    const list=[...event.clipboardData.files].filter(f=>f.type.startsWith('image/'));
    if(canChat()&&list.length){event.preventDefault();ingest(list).catch(S.messageError);}
  };
  area.ondragover=event=>{if(canChat()&&event.dataTransfer.types.includes('Files'))event.preventDefault();};
  area.ondrop=event=>{
    if(canChat()&&event.dataTransfer.files.length){event.preventDefault();ingest([...event.dataTransfer.files]).catch(S.messageError);}
  };
}
function options(readonly){
  allowed();
  const config=readonly?{}:channel();
  if(!readonly&&$('#ds-skills'))Object.assign(config,S.designSkills());
  return fields(config);
}
F.vaSend=async({text},form,button)=>{
  const t=text.trim(),readonly=button?.id==='va-ask',where=address(),name=draft();
  if(!t)throw Error('先写下想讨论或修改的地方。');
  const opts=options(readonly);
  await S.jobRequest('chat',{message:t,command:readonly?'visual_ask':'visual',settings:{...opts,request_id:S.key()}});
  if(!still(where))return;
  if(sessionStorage[name]===text)delete sessionStorage[name];
  if(form.elements.text.value===text)form.elements.text.value='';
  await S.refresh();
};
async function loadCards(){
  if(s.page==='atelier'&&current?.job===s.jobId&&current.scope===s.scope)return current.design.cards;
  const where=address(),{design}=await get('design');
  if(!still(where))throw Error('请回到原项目。');
  return design.cards||[];
}
function assetButton(c){
  const attr=`data-num="${c.number}" data-card="${c.id}"`;
  return (canChat()?b('vaPick','pin',byNumber(c.number)?'移除参考':'加入参考','small',attr)+b('vaDevelop','edit','继续改','small',attr):'')+
     (c.receipt?b('vaReceipt','document','出图记录','small',attr):'');
}
function sourceLabels(c,list){
  const ids=c.refs|| (c.parent?[{id:c.parent}]:[]);
  const refs=ids.map(p=>({n:list.find(t=>t.id===p.id)?.number,use:p.use})).filter(v=>v.n);
  return refs.length?`<div class="va-origin"><b>参考来源</b> ${refs.map(r=>e(num(r.n)+(r.use?' '+r.use:''))).join('　')}</div>`:'';
}
async function openImage(list,at,source=list){
  const c=list[at];
  if(!c)return;
  const more=list.length>1;
  panel(num(c.number)+'　'+c.title,`<div class="diabody va-lightbox">
    <div class="va-display" data-card="${c.id}">读取原图…</div>
    <div class="va-tools">${more?b('vaPrev','back','上一张','small')+`<span>${at+1} / ${list.length}</span>`+b('vaNext','next','下一张','small'):''}
       <div class="va-push"></div>${assetButton(c)}<a hidden id="va-save" class="btn small">保存原图</a></div>
    <div class="va-desc"><p>${e(c.summary)}</p>${c.image?.description&&c.summary!==c.image.description?`<p>${e(c.image.description)}</p>`:''}
    ${c.locked?`<p><b>保留</b>　${e(c.locked)}</p>`:''}${sourceLabels(c,source)}</div>
    <div id="va-optional"></div></div>`,{kind:'ds-large',symbol:'panels'});
  const pane=$('.va-lightbox'),host=$('.va-display',pane);
  const flip=inc=>openImage(list,(at+inc+list.length)%list.length,source).catch(S.messageError);
  if(more){
    A.vaPrev=()=>flip(-1);A.vaNext=()=>flip(1);
    pane.tabIndex=-1;
    pane.onkeydown=ev=>{
      if(ev.key==='ArrowLeft'||ev.key==='ArrowRight'){ev.preventDefault();flip(ev.key==='ArrowLeft'?-1:1);}
    };
    pane.focus({preventScroll:true});
  }
  const model=await get('design',{card:c.id});
  if(!host.isConnected)return;
  const img=new Image();img.alt=c.title;img.src=model.image;host.replaceChildren(img);
  const dl=$('#va-save',pane);dl.href=model.image;dl.download='SE-Agent-'+c.number+'.png';dl.hidden=false;
  if(model.pages?.length)SEInterface.mount($('#va-optional',pane),model);
}
A.vaOpen=async el=>{
  const list=reviewOrder((await loadCards()).filter(c=>c.image));
  await openImage(list,list.findIndex(c=>c.id===el.dataset.card));
};
A.vaReceipt=async el=>{
  const loc=address(),r=await get('design',{receipt:el.dataset.card});
  if(!still(loc))return;
  panel('方案 '+num(el.dataset.num)+' · 出图记录',`<div class="diabody va-log">
    <h3>你的要求</h3><p>${e(r.request)}</p><h3>实际绘图提示词</h3><pre>${e(r.prompt)}</pre>
    ${r.instruction?`<details><summary>发给 CLI 的完整指令</summary><pre>${e(r.instruction)}</pre></details>`:''}
    <h3>来源核对</h3><p>${e(r.engine==='cli'?('Codex CLI · '+(r.model||'本机默认模型')):r.model)} · ${e(r.inputs.length)} 张原图
    ${r.tool_event?` · 绘图事件 #${e(r.tool_event)} · ${r.turn_complete?'会话完整':'从已完成的绘图工具恢复'}`:''}</p>
    <details><summary>展开图片摘要与会话记录</summary><pre>${e([r.node,r.thread,...r.inputs.map((x,k)=>'输入 '+(k+1)+'　'+x),'输出　'+r.sha].filter(Boolean).join('\n'))}</pre></details>
    </div>`,{kind:'wide',symbol:'document'});
};
A.vaCompare=async()=>{
  const list=reviewOrder((await loadCards()).filter(c=>c.image));
  const selected=vm().picks.map(p=>list.find(c=>c.number===p.number)).filter(Boolean);
  const choices=[...new Set([...selected,...list])].slice(0,2);
  if(choices.length<2)throw Error('需要至少两张有图的稿件。');
  panel('并排对照',`<div class="diabody"><div class="va-duo">${choices.map((c,k)=>`<section>
    <select aria-label="${k?'右侧方案':'左侧方案'}">${list.map(d=>`<option value="${d.id}" ${c===d?'selected':''}>${num(d.number)}　${e(d.title)}</option>`).join('')}</select>
    <button type="button" class="va-compare-img" data-action="vaOpen" data-card="${c.id}"></button><p></p></section>`).join('')}</div>
    <div class="va-tools">${canChat()?b('vaPair','pin','一起作为参考','primary'):''}${b('close','','返回选稿')}</div>
    </div>`,{kind:'ds-large',symbol:'panels'});
  for(const sel of $$('.va-duo select')){
    const stage=$('.va-compare-img',sel.parentNode);
    sel.onchange=async()=>{
      const c=list.find(o=>o.id===sel.value);
      stage.textContent='读取原图…';stage.dataset.card=c.id;
      $('p',sel.parentNode).textContent=c.summary;
      try{
        const m=await get('design',{card:c.id});
        if(!stage.isConnected||sel.value!==c.id)return;
        const img=new Image();img.src=m.image;img.alt=c.title;stage.replaceChildren(img);
      }catch(err){stage.textContent=err.message;}
    };sel.onchange();
  }
};
A.vaPair=async()=>{
  allowed();
  const refs=$$('.va-duo select').map(el=>find(el.value)?.number);
  if(new Set(refs).size!==2||refs.some(n=>!n))throw Error('请选择两份不同的方案。');
  await change('picks',{refs:refs.map(n=>({number:n,use:byNumber(n)?.use||''}))},true);
  $('#va-prompt')?.focus();
};

const snapshots=new Map();
let room=null;
function lazy(root,dialog=false){
  if(!dialog)dispose?.();
  const watcher=new AbortController(),queue=[],where=address();
  if(room!==where){snapshots.clear();room=where;}
  let loading=0;
  const paint=async node=>{
    if(!node.isConnected||!still(where))return;
    const id=node.dataset.vaThumb,k=keyFor(id);
    let preview=snapshots.get(k);
    if(!preview){
      const m=await get('design',{card:id},watcher.signal);
      if(!still(where)||!node.isConnected||!m.image)return;
      const raw=new Image();raw.src=m.image;await raw.decode();
      if(!still(where)||watcher.signal.aborted)return;
      const canvas=document.createElement('canvas'),scale=Math.min(1,940/Math.max(raw.width,raw.height));
      canvas.width=Math.max(1,Math.round(raw.width*scale));canvas.height=Math.max(1,Math.round(raw.height*scale));
      const ctx=canvas.getContext('2d');ctx.fillStyle='#f1f6ff';ctx.fillRect(0,0,canvas.width,canvas.height);
      ctx.drawImage(raw,0,0,canvas.width,canvas.height);
      preview=canvas.toDataURL('image/jpeg',.88);
      if(snapshots.size>=36)snapshots.delete(snapshots.keys().next().value);
      snapshots.set(k,preview);
    }
    const img=new Image();img.alt='方案缩略图';img.className='ds-image';img.src=preview;node.replaceChildren(img);
  };
  const pump=()=>{
    while(queue.length&&loading<2&&!watcher.signal.aborted){
      const node=queue.shift();loading++;
      paint(node).catch(err=>{if(!watcher.signal.aborted)node.textContent=err.message;}).finally(()=>{loading--;pump();});
    }
  };
  const io=new IntersectionObserver(items=>{
    for(const item of items)if(item.isIntersecting){
      io.unobserve(item.target);queue.push(item.target);
    }
    pump();
  },{rootMargin:'240px'});
  for(const node of $$('[data-va-thumb]',root))io.observe(node);
  const release=()=>{io.disconnect();watcher.abort();queue.length=0;};
  if(dialog){
    const observer=new MutationObserver(()=>{
      if(!root.querySelector('.va-group-item,.vs-editor,.vs-confirm')||root.hidden){
        observer.disconnect();release();
      }
    });
    observer.observe(root,{childList:true,attributes:true,attributeFilter:['hidden']});
  }else dispose=release;
}
function mount(root,restore){
  const field=$('#va-prompt',root);
  if(field){
    field.value=sessionStorage[draft()]||'';
    field.oninput=()=>{sessionStorage[draft()]=field.value;};
    if(restore){field.focus({preventScroll:true});field.setSelectionRange(...restore);}
    const thread=$('.va-thread',root);
    if(!thread.querySelector('.va-tips'))thread.scrollTop=thread.scrollHeight;
    filterCards();
    const batch=$('#va-batch');
    if(batch)batch.onchange=()=>{filter=batch.value;filterCards();};
  }
  bindFiles();
  lazy(root);
}
S.visualDesk={openImage,lazy,inspect,back,home,section,tile,mount,options,reviewOrder,active:canChat,busy:reading,dispose:()=>dispose?.()};
})(Studio);
