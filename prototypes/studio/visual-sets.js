'use strict';
((S)=>{
const {$,$$,state:s,actions:A,forms:F,esc:e,button:b,icon:i,get,post,panel,close,toast}=S;
const current=()=>s.job?.visual_chat;
const local=()=>[s.scope||'',s.jobId].join('/');
const same=x=>x.address===local()&&x.token===current()?.token;
const index=(x,n)=>x.design.view_sets?.find(g=>g.number===Number(n));
const ready=()=>s.job?.gate==='design'&&s.job.status==='gate'&&current()?.visual&&!current().task;
const num=n=>'#'+String(n).padStart(2,'0');
const source=(art,n)=>art.cards.find(c=>c.number===Number(n));
const groupAttr=n=>`data-group="${e(n)}"`;
async function read(){
  const address=local(),token=current()?.token;
  const result=await get('design');
  if(local()!==address||token!==current()?.token||result.token!==token)
    throw Error('选稿已有更新，请核对当前图组。');
  return {...result,address};
}
function tools(v){
  return `<div class="vs-tools">
    ${b('vsSuggest','chat','主理人建议视图','small','title="先讨论张数和用途，只请求建议，不出图"')}
    ${b('vsCompose','add',v.picks?.length?'用参考图组一套':'自定图组','small quiet')}</div>`;
}
function notice(v){
  if(!ready()||!v?.view_plan?.length)return '';
  return `<section class="vs-notice"><div><b>视图计划 · ${v.view_plan.length} 张</b>
    <p>${e(v.view_plan.join('　/　'))}</p><small>未派发绘图，可以调整或复用原图。</small></div>
    ${b('vsPlan','edit','调整视图计划','small primary')}</section>`;
}
function adopted(v){
  const g=v?.view_sets?.adopted;
  return g?`<div class="vs-adopted"><b>${e(g.title)} · ${g.views.length} 个视图</b>
    ${b('vsOpen','panels','浏览整组','small',groupAttr(g.number))}</div>`:'';
}
function thumbnails(a,g,edit){
  return `<div class="vs-thumbs">${g.views.map((v,n)=>{
    const c=source(a,v.number),target=groupAttr(g.number)+` data-view-slot="${n}"`;
    return `<div class="vs-thumb">
      <button type="button" ${c?'data-action="vsOpen"':'disabled'} ${target} aria-label="${e('查看'+v.title)}">
        ${c?`<span class="vs-pic" data-va-thumb="${e(c.id)}"></span>`:`<span class="vs-pic vs-wait">${i('clock',22)}待补画</span>`}
        <b>${n===0?'<em>主</em>':''}${e(v.title)}</b>
        <small>${c?num(c.number)+(v.replaced?' · 由 '+num(v.replaced)+' 修改':''):'等待完成'}</small>
      </button>
      ${edit&&c?b('vsReplace','edit','单张重画','small quiet',target):''}
    </div>`;
  }).join('')}</div>`;
}
function gallery(x){
  const a=x.design,groups=a.view_sets;
  if(!groups?.length)return '';
  const selected=current()?.view_sets?.adopted?.number;
  const latest=groups.at(-1);
  const ordered=groups.slice().reverse();
  if(selected&&!ready())ordered.sort((left,right)=>Number(right.number===selected)-Number(left.number===selected));
  return `<section class="vs-board" aria-label="方案图组">
   <div class="between"><h2>方案图组 <small>${groups.length} 套</small></h2><small>每套可单独采用</small></div>
   ${ordered.map((g,k)=>{
     const done=g.views.filter(v=>v.number).length,all=done===g.views.length,attrs=groupAttr(g.number);
     const active=selected===g.number;
     return `<details class="vs-group" ${attrs} ${!k?'open':''}>
      <summary><span>图组 ${g.number}</span><b>${e(g.title)}</b>
        ${active?'<em>已采用</em>':g===latest?'<em>最新</em>':''}
        <small>${g.based_on?'由第 '+e(g.based_on)+' 组修改 · ':''}${done}/${g.views.length} 张</small></summary>
      ${g.brief?`<p>${e(g.brief)}</p>`:''}
      ${thumbnails(a,g,ready())}
      <div class="vs-actions">
       ${all&&ready()&&!active?b('vsPropose','check','采用整组','primary small',attrs):''}
       ${ready()?b('vsModify','edit','调整或补画','small',attrs):''}
       ${done?b('vsOpen','panels','浏览整组','small quiet',attrs):''}
       ${!all?'<small>可续画原批次，也可以另存一套。</small>':''}
      </div>
    </details>`;
   }).join('')}</section>`;
}
A.vsOpen=async el=>{
  const x=await read(),g=index(x,el.dataset.group);
  if(!g)throw Error('未找到这套图，请刷新。');
  const list=g.views.flatMap((v,j)=>{
    const c=source(x.design,v.number);
    return c?[{...c,slotIndex:j,title:g.title+' · '+v.title,summary:v.prompt||c.summary}]:[];
  });
  const at=list.findIndex(c=>c.slotIndex===Number(el.dataset.viewSlot));
  if(list.length)await S.visualDesk.openImage(list,Math.max(0,at),x.design.cards);
};
A.vsSuggest=async()=>{
  if(!ready())throw Error('请先进入视觉讨论。');
  const address=local(),box=$('#va-prompt')||$('#compose'),input=box?.value||'';
  const message='请根据项目目标先建议一套设计的视图、各张用途和张数，我调整后再出图。'+(input.trim()?'\n'+input.trim():'');
  const settings={...S.visualDesk.options(false),suggest_views:true,request_id:S.key()};
  await S.jobRequest('chat',{message,command:'visual',settings});
  if(address!==local())return;
  if(box&&box.value===input){box.value='';box.dispatchEvent(new Event('input'));}
  await S.refresh();
};
A.vsPropose=async el=>{
  const x=await read(),g=index(x,el.dataset.group);
  if(!ready()||!g)throw Error('请核对当前设计。');
  const result=await post('design',{op:'propose_views',token:x.token,group:g.number});
  if(local()!==x.address||!result.updated)return;
  await S.refresh();
  if(local()!==x.address||!current()?.proposed?.length)return;
  panel('确认整组采用',`<div class="diabody vs-confirm"><h2>${e(g.title)} · ${g.views.length} 个视图</h2>
    <p>第一张为主视图，其余图片会连同各自用途一起写入方案。更新完企划后仍需确认开发。</p>
    ${thumbnails(x.design,g,false)}
    <ol>${g.views.map(v=>`<li><b>${num(v.number)} · ${e(v.title)}</b> ${e(v.prompt)}</li>`).join('')}</ol>
    </div><div class="diafoot">${b('vsCancel','', '暂不采用','quiet',`data-token="${e(current().token)}"`)}${b('vsAdopt','check','确认采用整组','primary',`data-token="${e(current().token)}"`)}</div>`,{kind:'wide',symbol:'panels'});
  S.visualDesk.lazy($('#panel'),true);
};
A.vsCancel=async el=>{
  if(el.dataset.token!==current()?.token)throw Error('选择发生了变化，请重新核对。');
  close();await A.vaCancel();
};
A.vsAdopt=async el=>{
  if(el.dataset.token!==current()?.token)throw Error('选择发生了变化，请重新核对。');
  const address=local();
  await A.vaConfirm();
  if(local()===address&&el.isConnected)close();
};

function optionRow(a,v={}){
  const images=a.cards.filter(c=>c.image);
  const n=v.number||v.replace||'';
  return `<li class="vs-row"><div class="vs-number"></div>
    <div class="vs-inputs">
      <input class="vs-title" aria-label="视图名称" value="${e(v.title||'')}" placeholder="视图名称" maxlength="100" required>
      <select class="vs-source" aria-label="原图">
        <option value="">新画一张</option>
        ${images.map(c=>`<option value="${c.number}" ${c.number===n?'selected':''}>${num(c.number)} · ${e(c.title)}</option>`).join('')}
      </select>
      <label class="vs-redraw" ${!n?'hidden':''}><input type="checkbox" ${v.replace?'checked':''}>重画</label>
      <textarea rows="2" class="vs-prompt" aria-label="画面要求" maxlength="2000" placeholder="要呈现什么、哪些地方需要修改">${e(v.prompt||'')}</textarea>
    </div><div class="vs-controls">
      <button type="button" class="btn small quiet" data-move="up" title="上移一位">上移</button>
      <button type="button" class="btn small quiet" data-move="delete" title="移出图组，保留原图">移除</button>
    </div></li>`;
}
function getViews(form){
  return $$('.vs-row',form).map(li=>{
    const v={title:$('.vs-title',li).value.trim(),prompt:$('.vs-prompt',li).value.trim()};
    const n=Number($('.vs-source',li).value);
    if(n)v[$('.vs-redraw input',li).checked?'replace':'number']=n;
    return v;
  });
}
function update(form){
  const rows=$$('.vs-row',form);
  rows.forEach((li,k)=>{
    $('.vs-number',li).textContent=k?String(k+1):'主图';
    $('[data-move="up"]',li).disabled=k===0;
    $('[data-move="delete"]',li).disabled=rows.length===1;
    $('.vs-redraw',li).hidden=!$('.vs-source',li).value;
  });
  const reused=getViews(form).filter(v=>v.number).length,draws=rows.length-reused;
  $('.vs-summary',form).textContent=`共 ${rows.length} 张 · 复用 ${reused} 张 · ${draws?'绘制 '+draws+' 张，按张计费':'无需绘图'}`;
  $('#vsMake',form).textContent=draws?'确认绘制 '+draws+' 张':'保存为一套方案';
}
async function edit(el,mode){
  const x=await read(),a=x.design;
  if(!ready())throw Error('请先进入重新选稿或设计讨论。');
  const target=index(x,el.dataset.group);
  const draft=mode==='plan'?a.view_plan:target;
  if(mode!=='new'&&!draft)throw Error('图组已更新，请核对后再操作。');
  const picked=current().picks||[];
  const views=draft?.views.map(v=>({...v}))||picked.filter(v=>v.image).map(v=>({title:v.title,number:v.number,prompt:v.use}));
  if(mode==='replace'){
    const v=views[Number(el.dataset.viewSlot)];
    v.replace=v.number;delete v.number;
  }
  if(!views.length)views.push({});
  const refs=draft?.refs||picked.filter(p=>!p.image).map(p=>({number:p.number,use:p.use}));
  const choices=refs.filter(r=>source(a,r.number));
  const basedOn=target?.number||draft?.based_on;
  panel(mode==='replace'?'只重画选中的视图':target?'调整或补画':'视图计划',`<form class="vs-editor" data-form="viewSet">
    <div class="diabody">
      <div class="vs-intro"><label>方案名称<input name="title" value="${e(draft?.title||'')}" maxlength="100" placeholder="给这套设计起个名字"></label>
      <label>整组要求<textarea rows="2" name="brief" maxlength="4200" placeholder="共同的主题与目标">${e(draft?.brief||'')}</textarea></label></div>
      <label>需要统一的特征<textarea rows="2" name="keep" maxlength="1800" placeholder="明确需要延续的配色、身份或结构">${e(draft?.keep??a.keep??'')}</textarea></label>
      ${choices.length?`<fieldset class="vs-refs"><legend>额外参考</legend>${choices.map((r,n)=>`<label><input type="checkbox" data-ref="${n}" checked>${num(r.number)} ${e(r.use||source(a,r.number).title)}</label>`).join('')}</fieldset>`:''}
      <p>第一张决定整体方向。选已有图片可以复用，勾选「重画」会附上原图。保存新组会保留原稿。</p>
      <ol class="vs-rows">${views.map(v=>optionRow(a,v)).join('')}</ol>
      <button type="button" id="vsAdd" class="btn small">${i('add',15)} 添加视图</button>
    </div>
    <div class="diafoot"><span class="vs-summary" role="status"></span>${b('close','','取消','quiet')}
      <button type="submit" id="vsSave" class="btn">保存计划</button>
      <button type="submit" id="vsMake" class="btn primary">确认绘制</button>
    </div></form>`,{kind:'wide editing',symbol:'panels',sub:basedOn?'基于图组 '+basedOn+'，原组仍可随时查看':'可以删减、排序或复用项目内的图片'});
  const form=$('.vs-editor');
  form._visual={x,choices,basedOn};
  form.onchange=()=>update(form);
  form.onclick=event=>{
    const btn=event.target.closest('[data-move]');
    if(!btn)return;
    const li=btn.closest('li');
    if(btn.dataset.move==='up'&&li.previousElementSibling)li.parentElement.insertBefore(li,li.previousElementSibling);
    if(btn.dataset.move==='delete'&&$$('.vs-row',form).length>1)li.remove();
    update(form);
  };
  $('#vsAdd',form).onclick=()=>{
    $('.vs-rows',form).insertAdjacentHTML('beforeend',optionRow(a));update(form);
    $('.vs-row:last-child .vs-title',form).focus();
  };
  update(form);
  if(mode==='replace'){
    const target=$$('.vs-prompt',form)[Number(el.dataset.viewSlot)];
    target.focus();target.select();
  }
}
A.vsPlan=el=>edit(el,'plan');
A.vsModify=el=>edit(el,'modify');
A.vsReplace=el=>edit(el,'replace');
A.vsCompose=el=>edit(el,'new');
F.viewSet=async(data,form,button)=>{
  const {x,choices,basedOn}=form._visual;
  if(!same(x)||!ready())throw Error('当前稿件有变化，请核对后再提交。');
  const make=button?.id==='vsMake';
  const views=getViews(form),draws=views.filter(v=>!v.number).length;
  const refs=$$('[data-ref]:checked',form).map(input=>choices[Number(input.dataset.ref)]);
  const draft={title:data.title,brief:data.brief,keep:data.keep,views,refs,based_on:basedOn};
  const options=make&&draws?S.visualDesk.options(false):{};
  const result=await post('design',{op:make?'make_views':'save_views',...options,token:x.token,draft,draws});
  if(local()!==x.address)return;
  if(form.isConnected)close();
  await S.refresh();
  if(local()!==x.address)return;
  toast(!make?'计划已保存，尚未出图。':draws?'已安排绘制 '+draws+' 张。':'已保存图组 '+result.group+'，没有请求出图。');
  if(make&&s.page!=='atelier')S.jump('atelier');
};
S.viewSets={notice,gallery,tools,adopted};
})(Studio);
